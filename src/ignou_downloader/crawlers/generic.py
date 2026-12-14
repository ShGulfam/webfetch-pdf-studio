"""Generic directory-index and recursive website crawler for books and study materials."""

from __future__ import annotations

import posixpath
import re
import threading
import xml.etree.ElementTree as ET
from collections import deque
from urllib.parse import unquote, urljoin, urlparse

from bs4 import BeautifulSoup

from ..models import CrawlCandidate, DownloadTask
from .base import HttpClient, LogCallback, normalize_url, safe_name

NON_HTML_SKIP_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".bmp",
    ".css", ".js", ".mjs", ".woff", ".woff2", ".ttf", ".eot",
    ".mp3", ".mp4", ".avi", ".mkv", ".mov", ".wav",
}


def _url_ext(url: str) -> str:
    path = urlparse(url).path
    base = posixpath.basename(path.rstrip("/"))
    if "." not in base:
        return ""
    return "." + base.rsplit(".", 1)[-1].lower()


def _base_dir_prefix(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path or "/"
    if path.endswith("/"):
        return path
    last = path.rsplit("/", 1)[-1]
    if "." in last:
        parent = path.rsplit("/", 1)[0]
        return (parent or "") + "/"
    return path + "/"


def _is_directory_listing(soup: BeautifulSoup) -> bool:
    title = soup.title.get_text(" ", strip=True).lower() if soup.title else ""
    if title.startswith("index of "):
        return True
    h1 = soup.find("h1")
    if h1 and h1.get_text(" ", strip=True).lower().startswith("index of "):
        return True
    return False


def _same_root_domain(host_a: str, host_b: str) -> bool:
    a = host_a.lower().split(":")[0]
    b = host_b.lower().split(":")[0]
    if a == b:
        return True
    if a.startswith("www."):
        a = a[4:]
    if b.startswith("www."):
        b = b[4:]
    return a == b


def _in_crawl_scope(target_url: str, start_url: str, start_prefix: str, scope: str) -> bool:
    tp = urlparse(target_url)
    sp = urlparse(start_url)
    if tp.scheme not in ("http", "https"):
        return False
    if not _same_root_domain(tp.netloc, sp.netloc):
        return False
    if scope == "subpath":
        tpath = tp.path or "/"
        # Allow exact start page without trailing slash or anything under start_prefix
        return tpath.startswith(start_prefix) or (tpath.rstrip("/") == start_prefix.rstrip("/"))
    return True


def _rel_path_from_url(page_url: str, start_prefix: str) -> list[str]:
    path = urlparse(page_url).path or "/"
    if path.startswith(start_prefix):
        sub = path[len(start_prefix) :]
    else:
        sub = path.lstrip("/")
    parts = [safe_name(unquote(p), max_len=65) for p in sub.split("/") if p]
    if parts and "." in parts[-1]:
        parts = parts[:-1]
    return [p for p in parts if p]


def _is_apache_sort_or_parent(href_raw: str, link_text: str) -> bool:
    low_raw = href_raw.strip()
    low_txt = link_text.strip().lower()
    if low_txt in ("parent directory", "name", "last modified", "size", "description", "../"):
        return True
    if low_raw.startswith("?") or re.match(r"^\?[CNMSD]=[AD];", low_raw):
        return True
    if low_raw in ("../", "./", "/", "#"):
        return True
    return False


def _parse_sitemap(xml_text: str, base_url: str) -> tuple[list[str], list[str]]:
    """Return (nested_sitemaps, page_urls) from a sitemap XML."""
    sitemaps: list[str] = []
    pages: list[str] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return sitemaps, pages

    for elem in root.iter():
        tag = elem.tag.split("}")[-1].lower()
        if tag == "loc" and elem.text:
            u = normalize_url(urljoin(base_url, elem.text.strip()))
            if u.lower().endswith(".xml"):
                sitemaps.append(u)
            else:
                pages.append(u)
    return sitemaps, pages


def crawl_generic(
    task: DownloadTask,
    client: HttpClient,
    *,
    workers: int = 6,
    cancel_event: threading.Event | None = None,
    log: LogCallback = None,
) -> list[CrawlCandidate]:
    """Crawl any website, open directory listing, sitemap, or page for books and documents."""
    raw_start = normalize_url(task.url)
    extensions = [e.lower() for e in (task.extensions or [".pdf"])]
    scope = (task.scope or "subpath").lower()
    mode = (task.site_mode or "generic_site").lower()
    single_page_only = mode == "single_page"

    include_re = re.compile(task.include_pattern, re.IGNORECASE) if task.include_pattern else None
    exclude_re = re.compile(task.exclude_pattern, re.IGNORECASE) if task.exclude_pattern else None

    def matches_target_ext(url: str, ctype: str = "") -> bool:
        ext = _url_ext(url)
        if ext and ext in extensions:
            return True
        if ctype:
            if "pdf" in ctype and ".pdf" in extensions:
                return True
            if "epub" in ctype and ".epub" in extensions:
                return True
        return False

    def file_allowed(url: str, context_text: str = "") -> bool:
        hay = f"{url} {context_text}"
        if include_re and not include_re.search(hay):
            return False
        if exclude_re and exclude_re.search(hay):
            return False
        return True

    # Probe start_url first to resolve redirects and detect direct file / sitemap / prefix
    if log:
        log(f"[scan] Probing starting URL: {raw_start}")
    try:
        first_resp = client.get(raw_start, stream=True, check_robots=client.respect_robots)
        first_resp.raise_for_status()
    except Exception as exc:
        if log:
            log(f"[error] Could not open {raw_start}: {exc}")
        return []

    start_url = normalize_url(first_resp.url or raw_start)
    first_ctype = first_resp.headers.get("Content-Type", "").lower()

    if "html" not in first_ctype and "xml" not in first_ctype:
        first_resp.close()
        fname = safe_name(unquote(posixpath.basename(urlparse(start_url).path)) or task.subject)
        return [
            CrawlCandidate(
                page_url=start_url,
                title=fname,
                file_urls=[start_url],
                page_type="direct",
                rel_path=[],
            )
        ]

    first_body = first_resp.text
    first_resp.close()

    start_prefix = _base_dir_prefix(start_url)
    visited: set[str] = {start_url}
    visited_lock = threading.Lock()
    found: list[CrawlCandidate] = []
    found_lock = threading.Lock()
    seen_files: set[str] = set()
    seen_files_lock = threading.Lock()
    total_files = 0

    cond = threading.Condition()
    pending: deque[tuple[str, int, str | None]] = deque([(start_url, 0, first_body)])
    active_workers = 0
    pages_crawled = 0

    def is_cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    def worker() -> None:
        nonlocal active_workers, total_files, pages_crawled
        while True:
            with cond:
                while not pending and active_workers > 0 and not is_cancelled():
                    cond.wait(timeout=0.2)
                if is_cancelled() or (not pending and active_workers == 0):
                    return
                page_url, depth, cached_body = pending.popleft()
                if pages_crawled >= task.max_pages:
                    cond.notify_all()
                    return
                pages_crawled += 1
                visit_num = pages_crawled
                q_size = len(pending)
                active_workers += 1

            try:
                if is_cancelled():
                    continue

                if cached_body is not None:
                    body = cached_body
                    ctype = first_ctype
                    effective_url = page_url
                else:
                    if log:
                        log(f"[scan] Visiting #{visit_num} (depth={depth}, queue≈{q_size}): {page_url}")
                    try:
                        resp = client.get(page_url, stream=True, check_robots=client.respect_robots)
                        resp.raise_for_status()
                    except Exception as exc:
                        if log:
                            log(f"[warn] Skipped {page_url}: {exc}")
                        continue
                    try:
                        effective_url = normalize_url(resp.url or page_url)
                        ctype = resp.headers.get("Content-Type", "").lower()
                        if "html" not in ctype and "xml" not in ctype:
                            if matches_target_ext(effective_url, ctype) and file_allowed(effective_url):
                                with seen_files_lock:
                                    is_new = effective_url not in seen_files
                                    if is_new:
                                        seen_files.add(effective_url)
                                if is_new:
                                    rel_p = _rel_path_from_url(effective_url, start_prefix)
                                    fname = safe_name(posixpath.basename(urlparse(effective_url).path))
                                    with found_lock:
                                        found.append(
                                            CrawlCandidate(
                                                page_url=effective_url,
                                                title=fname,
                                                file_urls=[effective_url],
                                                page_type="direct",
                                                rel_path=rel_p,
                                                file_names=[fname],
                                            )
                                        )
                                        total_files += 1
                            continue
                        body = resp.text
                    finally:
                        resp.close()

                # Handle XML sitemaps cleanly
                if "xml" in ctype or effective_url.lower().endswith(".xml"):
                    sub_sitemaps, sm_pages = _parse_sitemap(body, effective_url)
                    for target_u in sub_sitemaps + sm_pages:
                        if _url_ext(target_u) in extensions and file_allowed(target_u):
                            with seen_files_lock:
                                if target_u not in seen_files:
                                    seen_files.add(target_u)
                                    with found_lock:
                                        found.append(
                                            CrawlCandidate(
                                                page_url=effective_url,
                                                title="Sitemap Files",
                                                file_urls=[target_u],
                                                page_type="page",
                                                rel_path=_rel_path_from_url(target_u, start_prefix),
                                            )
                                        )
                                        total_files += 1
                        elif not single_page_only and depth < task.max_depth and _in_crawl_scope(target_u, start_url, start_prefix, scope):
                            with visited_lock:
                                if target_u not in visited:
                                    visited.add(target_u)
                                    with cond:
                                        pending.append((target_u, depth + 1, None))
                                        cond.notify_all()
                    continue

                soup = BeautifulSoup(body, "lxml")
                is_dir_index = _is_directory_listing(soup)
                title = (
                    soup.title.get_text(" ", strip=True)
                    if soup.title and soup.title.get_text(strip=True)
                    else safe_name(unquote(posixpath.basename(urlparse(effective_url).path.rstrip("/"))) or task.subject)
                )

                # Collect candidate file links from <a>, <iframe/embed/object>
                link_pairs: list[tuple[str, str, str]] = []
                for a in soup.find_all("a", href=True):
                    raw_href = a["href"]
                    txt = a.get_text(" ", strip=True)
                    if is_dir_index and _is_apache_sort_or_parent(raw_href, txt):
                        continue
                    abs_url = normalize_url(urljoin(effective_url, raw_href))
                    link_pairs.append((raw_href, abs_url, txt))

                for tag_name, attr in (("iframe", "src"), ("embed", "src"), ("object", "data")):
                    for el in soup.find_all(tag_name):
                        raw_src = el.get(attr)
                        if raw_src:
                            abs_url = normalize_url(urljoin(effective_url, raw_src))
                            link_pairs.append((raw_src, abs_url, ""))

                page_files: list[str] = []
                child_pages: list[str] = []

                for raw_href, abs_url, link_txt in link_pairs:
                    parsed = urlparse(abs_url)
                    if parsed.scheme not in ("http", "https"):
                        continue

                    ext = _url_ext(abs_url)
                    if ext in extensions:
                        if scope != "external_files" and not _same_root_domain(parsed.netloc, urlparse(start_url).netloc):
                            # In subpath or domain mode, still allow direct files on same root domain; skip unrelated external ads/social
                            if mode != "single_page":
                                continue
                        if not file_allowed(abs_url, f"{link_txt} {title}"):
                            continue
                        with seen_files_lock:
                            if abs_url not in seen_files:
                                seen_files.add(abs_url)
                                page_files.append(abs_url)
                        continue

                    if single_page_only or depth >= task.max_depth:
                        continue
                    if ext in NON_HTML_SKIP_EXTS:
                        continue
                    if mode == "generic_dir" and is_dir_index and not raw_href.endswith("/"):
                        # In an Apache/Nginx index, only recurse into directory links ending in '/'
                        continue
                    if not _in_crawl_scope(abs_url, start_url, start_prefix, scope):
                        continue
                    if exclude_re and exclude_re.search(f"{abs_url} {link_txt}"):
                        continue

                    child_pages.append(abs_url)

                if page_files:
                    rel_p = _rel_path_from_url(effective_url, start_prefix)
                    if not rel_p and not is_dir_index and depth > 0:
                        rel_p = [safe_name(title, max_len=65)]
                    with found_lock:
                        found.append(
                            CrawlCandidate(
                                page_url=effective_url,
                                title=title,
                                file_urls=page_files,
                                page_type="directory" if is_dir_index else "page",
                                rel_path=rel_p,
                            )
                        )
                        total_files += len(page_files)
                        tp = total_files
                    if log:
                        log(f"[scan] Found {len(page_files)} file(s) at: {title[:65]}  [total: {tp}]")

                if child_pages:
                    queued_here = 0
                    for ch in child_pages:
                        with visited_lock:
                            if ch in visited:
                                continue
                            visited.add(ch)
                        with cond:
                            pending.append((ch, depth + 1, None))
                            queued_here += 1
                            cond.notify_all()
                    if queued_here and log:
                        log(f"[scan] Queued {queued_here} sub-page(s) from: {effective_url[:65]}")
            finally:
                with cond:
                    active_workers -= 1
                    cond.notify_all()

    n_workers = max(1, min(workers, 10))
    threads = [threading.Thread(target=worker, daemon=True, name=f"gen-crawl-{i}") for i in range(n_workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    if log:
        log(f"[scan] Generic crawl finished — {pages_crawled} page(s) visited, {total_files} file(s) found")
    return found
