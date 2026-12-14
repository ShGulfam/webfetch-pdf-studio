"""Specialized recursive crawler for IGNOU eGyanKosh (DSpace) repositories."""

from __future__ import annotations

import re
import threading
from collections import deque
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..models import CrawlCandidate, DownloadTask
from .base import (
    HttpClient,
    LogCallback,
    is_hindi_text,
    normalize_url,
    safe_name,
)

IGNORE_PATTERNS = (
    "/simple-search",
    "/discover",
    "/password-login",
    "/register",
    "/forgot",
    "/feedback",
    "/browse?type=",
    "/statistics",
    "locale-attribute=",
    "/xmlui/login",
)


IGNORED_GENERIC_TITLES = {
    "egyankosh",
    "home",
    "browse",
    "dspace",
    "dspace jspui",
    "search",
    "login",
}


def _is_ignorable_egyankosh(url: str, allow_search: bool = False) -> bool:
    low = url.lower()
    for pattern in IGNORE_PATTERNS:
        if allow_search and pattern in ("/simple-search", "/discover"):
            continue
        if pattern in low:
            return True
    return False


def classify_page_title(title: str) -> str:
    text = title.lower().strip()
    if re.match(r"^(?:unit|ikai|इकाई)[\s\-_:]*\d*\b", text):
        return "unit"
    if re.match(r"^(?:block|khand|खंड)[\s\-_:]*\d*\b", text):
        return "block"
    if re.search(r"\bunit[\s\-_]*\d+\b", text) or re.search(r"इकाई[\s\-_]*\d+", text):
        return "unit"
    if re.search(r"\bblock[\s\-_]*\d+\b", text) or re.search(r"खंड[\s\-_]*\d+", text):
        return "block"
    return "other"


def _clean_heading_text(el) -> str:
    """Extract heading text without DSpace <small> subtitles or statistics buttons."""
    parts: list[str] = []
    for node in el.descendants:
        if isinstance(node, str):
            parent_tags = {p.name for p in getattr(node, "parents", []) if getattr(p, "name", None)}
            if "small" in parent_tags or "a" in parent_tags:
                continue
            txt = node.strip()
            if txt:
                parts.append(txt)
    joined = re.sub(r"\s+", " ", " ".join(parts)).strip()
    joined = re.sub(r"\s+(?:Community|Collection)\s+home\s+page$", "", joined, flags=re.I).strip()
    return joined


def extract_title(soup: BeautifulSoup, page_url: str) -> str:
    """Extract clean item/collection/community title from a DSpace page."""
    for row in soup.find_all("tr"):
        cells = row.find_all(["td", "th"])
        if len(cells) >= 2:
            label = cells[0].get_text(" ", strip=True).lower().rstrip(":")
            if label in ("title", "dc.title"):
                val = cells[1].get_text(" ", strip=True)
                if val:
                    return val

    for sel in (
        "div.well h2",
        "h2.page-header",
        "h1.page-header",
        "div.panel-heading h2",
        "div.panel-heading h1",
        "#aspect_artifactbrowser_CommunityViewer h1",
        "#aspect_artifactbrowser_CollectionViewer h1",
        "main h2",
        "#content h2",
    ):
        el = soup.select_one(sel)
        if el:
            txt = _clean_heading_text(el)
            if txt and txt.lower() not in IGNORED_GENERIC_TITLES:
                return txt

    if soup.title:
        text = soup.title.get_text(" ", strip=True)
        if text.lower().startswith("egyankosh:"):
            text = text[len("egyankosh:") :].strip()
        if text and text.lower() not in IGNORED_GENERIC_TITLES:
            return text

    for sel in ("main h1", "#content h1", "h1"):
        el = soup.select_one(sel)
        if el:
            txt = _clean_heading_text(el) or el.get_text(" ", strip=True)
            if txt and txt.lower() not in IGNORED_GENERIC_TITLES:
                return txt
    return page_url


def extract_breadcrumbs(soup: BeautifulSoup) -> list[str]:
    """Return breadcrumb labels excluding top-level repository chrome."""
    crumbs: list[str] = []
    for sel in ("ol.breadcrumb li", ".breadcrumb li", ".trail li"):
        els = soup.select(sel)
        if els:
            for li in els:
                txt = li.get_text(" ", strip=True)
                if txt and txt.lower() not in ("egyankosh", "home", "ignou self learning material (slm)"):
                    crumbs.append(txt)
            break
    return crumbs


def infer_egyankosh_metadata(soup: BeautifulSoup, page_url: str) -> dict[str, str | bool]:
    """Infer degree, semester, subject, and container flag from an eGyanKosh page."""
    title = extract_title(soup, page_url)
    crumbs = extract_breadcrumbs(soup)
    all_text = " | ".join(crumbs + [title])

    degree = ""
    if re.search(r"\[MSCDSA\]|Data Science and Analytics", all_text, re.I):
        degree = "MSc DSA"
    elif re.search(r"\bBotany\b|BBY[CE]?[TL]-?\d{3}", all_text, re.I):
        degree = "BSc"
    else:
        br = re.search(r"\[([A-Z0-9\-]{2,14})\]", " ".join(crumbs))
        if br:
            degree = br.group(1)

    semester = ""
    for candidate_txt in reversed(crumbs + [title]):
        m_sem = re.search(r"\bsemester[\s\-_]*(IV|III|II|I|1|2|3|4)\b", candidate_txt, re.I)
        if m_sem:
            roman_map = {"i": "1", "ii": "2", "iii": "3", "iv": "4"}
            tok = m_sem.group(1).lower()
            semester = f"Semester {roman_map.get(tok, tok)}"
            break
    if not semester and degree == "BSc" and re.search(r"\bbotany\b", all_text, re.I):
        semester = "Botany"

    is_semester_container = bool(
        re.match(r"^\s*semester[\s\-_]*(?:IV|III|II|I|\d+)\s*$", title, re.I)
        or (
            soup.select_one("div.well h2 small") is not None
            and "community home page" in soup.select_one("div.well h2 small").get_text(" ", strip=True).lower()
            and re.search(r"\bsemester\b|\bmscdsa\b", title, re.I)
        )
    )

    subject = "" if is_semester_container else safe_name(title, max_len=80)
    return {
        "title": title,
        "degree": degree,
        "semester": semester,
        "subject": subject,
        "is_container": is_semester_container,
    }


def _extract_ancestor_urls(soup: BeautifulSoup, page_url: str) -> set[str]:
    """Collect breadcrumb / header / footer / sidebar / facet links to avoid crawling upward or sideways."""
    skip: set[str] = set()
    for selector in (
        "header",
        "nav:not(.pagination):not([aria-label*='pagination' i])",
        "footer",
        ".breadcrumb",
        "ol.breadcrumb",
        ".trail",
        "#ds-options",
        "#sidebar",
        ".sidebar",
        ".navbar",
        "#facets",
        ".facetsBox",
        "table.itemDisplayTable",
        "a.statisticsLink",
    ):
        for container in soup.select(selector):
            if container.name == "a" and container.has_attr("href"):
                skip.add(normalize_url(urljoin(page_url, container["href"])))
            else:
                for a in container.find_all("a", href=True):
                    skip.add(normalize_url(urljoin(page_url, a["href"])))

    # Legacy heuristic: skip the top navigation block around the "eGyanKosh" brand link
    for a in soup.find_all("a", href=True):
        if a.get_text(strip=True).lower() == "egyankosh":
            container = a.parent
            steps = 0
            while container is not None and len(container.find_all("a", href=True)) < 3 and steps < 6:
                container = container.parent
                steps += 1
            if container is not None:
                for lnk in container.find_all("a", href=True):
                    skip.add(normalize_url(urljoin(page_url, lnk["href"])))
    return skip


def _is_item_page(soup: BeautifulSoup) -> bool:
    if soup.select_one("#aspect_artifactbrowser_ItemViewer, table.itemDisplayTable") is not None:
        return True
    for hdr in soup.select("div.panel-heading"):
        if "files in this item" in hdr.get_text(" ", strip=True).lower():
            return True
    return False


def _find_content_links(soup: BeautifulSoup, page_url: str) -> list:
    """Prefer links inside DSpace content containers + pagination, excluding facets/metadata."""
    content_selectors = (
        "#aspect_artifactbrowser_CommunityViewer",
        "#aspect_artifactbrowser_CollectionViewer",
        "#aspect_artifactbrowser_ItemViewer",
        "#aspect_discovery_SimpleSearch",
        ".ds-artifact-list",
        ".discovery-result-results",
        "div.panel-primary div.panel-body",
        "div.list-group",
        "table.table:not(.itemDisplayTable)",
        "table.miscTable",
        "main",
        "#content",
    )
    anchors: list = []
    seen_ids: set[int] = set()

    for sel in content_selectors:
        for block in soup.select(sel):
            if block.find_parent(id="facets") or block.find_parent(class_="facetsBox"):
                continue
            for a in block.find_all("a", href=True):
                if a.find_parent(id="facets") or a.find_parent(class_="facetsBox") or a.find_parent("table", class_="itemDisplayTable"):
                    continue
                if id(a) not in seen_ids:
                    seen_ids.add(id(a))
                    anchors.append(a)

    for pag_sel in ("ul.pagination", "ul.pager", "div.browse_controls", "a[rel='next']"):
        for block in soup.select(pag_sel):
            if block.name == "a" and block.has_attr("href"):
                if id(block) not in seen_ids:
                    seen_ids.add(id(block))
                    anchors.append(block)
            else:
                for a in block.find_all("a", href=True):
                    if id(a) not in seen_ids:
                        seen_ids.add(id(a))
                        anchors.append(a)

    if anchors:
        return anchors
    return soup.find_all("a", href=True)


def _matches_extensions(url: str, extensions: list[str]) -> bool:
    low = urlparse(url).path.lower()
    if "/bitstream/" in low or "/retrieve/" in low:
        # Usually bitstreams end with .pdf (or extension); if no extension in path, still allow when .pdf is requested
        if "." not in low.rsplit("/", 1)[-1]:
            return ".pdf" in extensions
        return any(low.endswith(ext) for ext in extensions)
    return any(low.endswith(ext) for ext in extensions)


def _handle_key(url: str) -> str | None:
    m = re.search(r"/handle/([^/?#]+/[^/?#]+)", url, re.IGNORECASE)
    return m.group(1).lower() if m else None


def inspect_egyankosh_url(url: str, client: HttpClient) -> dict[str, str | bool]:
    """Fetch a single eGyanKosh URL and infer degree, semester, subject, and container status."""
    norm = normalize_url(url)
    resp = client.get(norm, stream=True)
    try:
        resp.raise_for_status()
        ctype = resp.headers.get("Content-Type", "").lower()
        if "html" not in ctype:
            fname = safe_name(urlparse(norm).path.rsplit("/", 1)[-1])
            return {"title": fname, "degree": "", "semester": "", "subject": fname, "is_container": False}
        html = resp.text
    finally:
        resp.close()
    soup = BeautifulSoup(html, "lxml")
    return infer_egyankosh_metadata(soup, norm)


def crawl_egyankosh(
    task: DownloadTask,
    client: HttpClient,
    *,
    workers: int = 6,
    cancel_event: threading.Event | None = None,
    log: LogCallback = None,
    metadata_out: dict[str, str | bool] | None = None,
) -> list[CrawlCandidate]:
    """Recursively crawl any IGNOU eGyanKosh community, collection, item, or search URL."""
    start_url = normalize_url(task.url)
    start_host = urlparse(start_url).netloc.lower()
    allow_search = ("/simple-search" in start_url.lower()) or ("/discover" in start_url.lower())
    extensions = [e.lower() for e in (task.extensions or [".pdf"])]

    include_re = re.compile(task.include_pattern, re.IGNORECASE) if task.include_pattern else None
    exclude_re = re.compile(task.exclude_pattern, re.IGNORECASE) if task.exclude_pattern else None

    visited: set[str] = {start_url}
    visited_lock = threading.Lock()
    found: list[CrawlCandidate] = []
    found_lock = threading.Lock()
    total_files = 0
    total_files_lock = threading.Lock()

    cond = threading.Condition()
    pending: deque[tuple[str, int, list[str], str]] = deque([(start_url, 0, [], "")])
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
                page_url, depth, rel_path, parent_url = pending.popleft()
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

                handle_id = page_url.rstrip("/").split("/")[-1]
                if log:
                    log(f"[scan] Crawling #{visit_num} (depth={depth}, queue≈{q_size}) handle={handle_id}")

                try:
                    resp = client.get(page_url, stream=True)
                    resp.raise_for_status()
                except Exception as exc:
                    if log:
                        log(f"[warn] Cannot open {page_url}: {exc}")
                    continue

                try:
                    ctype = resp.headers.get("Content-Type", "").lower()
                    if "html" not in ctype and _matches_extensions(page_url, extensions):
                        # Direct bitstream/PDF URL provided as start_url
                        fname = safe_name(urlparse(page_url).path.rsplit("/", 1)[-1])
                        with found_lock:
                            found.append(
                                CrawlCandidate(
                                    page_url=page_url,
                                    title=fname,
                                    file_urls=[page_url],
                                    page_type="direct",
                                    rel_path=rel_path,
                                    parent_url=parent_url,
                                    file_names=[fname],
                                )
                            )
                        continue
                    body = resp.text
                finally:
                    resp.close()

                soup = BeautifulSoup(body, "lxml")
                if depth == 0 and metadata_out is not None and not metadata_out:
                    metadata_out.update(infer_egyankosh_metadata(soup, page_url))

                title = extract_title(soup, page_url)
                skip_urls = _extract_ancestor_urls(soup, page_url)

                # Extract downloadable files (bitstreams + direct file links)
                raw_files: list[str] = []
                raw_file_names: list[str] = []
                seen_file_urls: set[str] = set()
                for a in soup.find_all("a", href=True):
                    full_u = normalize_url(urljoin(page_url, a["href"]))
                    if full_u in seen_file_urls:
                        continue
                    if "/bitstream/" in full_u.lower() or "/retrieve/" in full_u.lower() or _matches_extensions(full_u, extensions):
                        if not _matches_extensions(full_u, extensions):
                            continue
                        link_txt = a.get_text(" ", strip=True)
                        hay = f"{full_u} {link_txt} {title}"
                        if include_re and not include_re.search(hay):
                            continue
                        if exclude_re and exclude_re.search(hay):
                            continue
                        seen_file_urls.add(full_u)
                        raw_files.append(full_u)
                        raw_file_names.append(link_txt or urlparse(full_u).path.rsplit("/", 1)[-1])

                if raw_files:
                    with found_lock:
                        found.append(
                            CrawlCandidate(
                                page_url=page_url,
                                title=title,
                                file_urls=raw_files,
                                page_type=classify_page_title(title),
                                rel_path=list(rel_path),
                                parent_url=parent_url,
                                file_names=raw_file_names,
                            )
                        )
                    with total_files_lock:
                        total_files += len(raw_files)
                        tp = total_files
                    if log:
                        log(f"[scan] {len(raw_files)} file(s) in: {title[:65]}  [total: {tp}]")

                # Leaf Item pages never contain child collections/items (their links are only 'Appears in Collections')
                if depth >= task.max_depth or raw_files or _is_item_page(soup):
                    continue

                # Enqueue child communities/collections/items & pagination
                cur_handle = _handle_key(page_url)
                clean_title = safe_name(title, max_len=65)
                canonical_self = normalize_url(page_url.split("?", 1)[0])
                anchors = _find_content_links(soup, page_url)
                queued_here = 0

                for a in anchors:
                    href = normalize_url(urljoin(page_url, a["href"]))
                    if not href or href in skip_urls:
                        continue
                    parsed_href = urlparse(href)
                    if parsed_href.scheme not in ("http", "https"):
                        continue
                    if start_host and parsed_href.netloc.lower() != start_host:
                        continue
                    if _is_ignorable_egyankosh(href, allow_search=allow_search):
                        continue

                    link_text = a.get_text(" ", strip=True).lower()
                    pag_parent = a.find_parent(class_=re.compile(r"\b(pagination|pager|browse_controls)\b", re.I))
                    rel_attr = [str(r).lower() for r in (a.get("rel") or [])]
                    is_pagination = (
                        pag_parent is not None
                        or "next" in rel_attr
                        or "offset=" in href.lower()
                        or "rpp=" in href.lower()
                        or link_text in ("next", "next >", "next »", ">", "»", "previous", "<", "«", "< previous")
                    )

                    is_handle = "/handle/123456789/" in href.lower()
                    if not (is_handle or is_pagination):
                        continue

                    # Prevent crawling ancestor handle if someone linked parent collection
                    target_handle = _handle_key(href)
                    if is_handle and target_handle and target_handle == cur_handle and not is_pagination:
                        continue

                    # Maintain clean hierarchy path (avoid duplicating current page title or pagination depth)
                    if is_pagination:
                        next_rel = list(rel_path)
                        next_depth = depth
                        next_parent = parent_url
                    else:
                        next_depth = depth + 1
                        next_parent = canonical_self
                        if depth == 0:
                            next_rel = []
                        elif clean_title and (not rel_path or rel_path[-1] != clean_title):
                            next_rel = (list(rel_path) + [clean_title])[-6:]
                        else:
                            next_rel = list(rel_path)

                    with visited_lock:
                        if href in visited:
                            continue
                        visited.add(href)

                    with cond:
                        pending.append((href, next_depth, next_rel, next_parent))
                        queued_here += 1
                        cond.notify_all()

                if queued_here and log:
                    log(f"[scan] Queued {queued_here} sub-page(s) from: {title[:55]}")
            finally:
                with cond:
                    active_workers -= 1
                    cond.notify_all()

    n_workers = max(1, min(workers, 12))
    threads = [threading.Thread(target=worker, daemon=True, name=f"eg-crawl-{i}") for i in range(n_workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    if log:
        log(f"[scan] Crawl finished — {pages_crawled} page(s) visited, {total_files} file(s) found")
    return found


def filter_download_candidates(
    candidates: list[CrawlCandidate],
    prefer_block_pdfs: bool = True,
    log: LogCallback = None,
) -> list[CrawlCandidate]:
    """Skip redundant unit-level items ONLY inside block/collection groups that already have a block PDF."""
    if not prefer_block_pdfs:
        return candidates

    block_groups: set[str] = {
        (c.parent_url or "/".join(c.rel_path))
        for c in candidates
        if c.page_type == "block" and c.file_urls
    }
    if not block_groups:
        return candidates

    filtered: list[CrawlCandidate] = []
    skipped = 0
    for c in candidates:
        gkey = c.parent_url or "/".join(c.rel_path)
        if c.page_type == "unit" and gkey in block_groups:
            skipped += 1
            continue
        filtered.append(c)

    if skipped and log:
        log(f"[scan] Skipped {skipped} unit-level item(s) — block PDFs already cover those blocks")
    return filtered


def filter_language_candidates(
    candidates: list[CrawlCandidate],
    lang_pref: str = "all",
    log: LogCallback = None,
) -> list[CrawlCandidate]:
    """Filter crawled candidates by language preference ('all', 'english', 'hindi')."""
    pref = (lang_pref or "all").strip().lower()
    if pref in ("", "all"):
        return candidates

    filtered: list[CrawlCandidate] = []
    skipped = 0
    for cand in candidates:
        is_hin = is_hindi_text(cand.title) or is_hindi_text(cand.page_url)
        if pref == "english" and is_hin:
            skipped += 1
            continue
        if pref == "hindi" and not is_hin:
            skipped += 1
            continue
        filtered.append(cand)

    if skipped and log:
        log(f"[scan] Filtered out {skipped} item(s) not matching language '{pref}'")
    return filtered
