"""Multi-format parallel file downloader with atomic .part writes, Range resume, and validation."""

from __future__ import annotations

import os
import posixpath
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlparse

from .crawlers.base import HttpClient, LogCallback, normalize_url, safe_name
from .models import CrawlCandidate

MIN_BINARY_SIZE = 256
ZIP_CONTAINER_EXTS = {".zip", ".epub", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"}
TEXT_LIKE_EXTS = {".txt", ".md", ".csv", ".json", ".xml", ".tex", ".py", ".r"}

ProgressCallback = Callable[[str, int, int, str], None] | None
FileEventCallback = Callable[[str, Path, str], None] | None

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}


def _get_path_lock(path: Path) -> threading.Lock:
    key = str(path.resolve()).lower()
    with _PATH_LOCKS_GUARD:
        lk = _PATH_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _PATH_LOCKS[key] = lk
        return lk


def _parse_content_disposition_filename(header_val: str) -> str:
    if not header_val:
        return ""
    m_star = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')?([^;\r\n]+)", header_val)
    if m_star:
        return unquote(m_star.group(1).strip().strip('"').strip("'"))
    m_plain = re.search(r'filename\s*=\s*"([^"]+)"', header_val)
    if m_plain:
        return unquote(m_plain.group(1).strip())
    m_bare = re.search(r"filename\s*=\s*([^;\r\n]+)", header_val)
    if m_bare:
        return unquote(m_bare.group(1).strip().strip('"').strip("'"))
    return ""


def resolve_filename(url: str, content_disposition: str = "", content_type: str = "", default_ext: str = ".pdf") -> str:
    """Determine a clean Windows-safe filename from headers or URL."""
    cd_name = _parse_content_disposition_filename(content_disposition)
    raw_name = cd_name or unquote(posixpath.basename(urlparse(url).path))
    raw_name = safe_name(raw_name, max_len=140)
    if not raw_name or raw_name == "download":
        raw_name = "download"

    _, ext = posixpath.splitext(raw_name)
    if not ext:
        ctype = (content_type or "").lower()
        if "pdf" in ctype:
            raw_name += ".pdf"
        elif "epub" in ctype:
            raw_name += ".epub"
        elif "zip" in ctype:
            raw_name += ".zip"
        elif default_ext:
            raw_name += default_ext if default_ext.startswith(".") else f".{default_ext}"
    return raw_name


def is_valid_downloaded_file(path: Path, expected_ext: str | None = None) -> bool:
    """Validate downloaded file header/trailer and reject accidental HTML error pages."""
    try:
        if not path.is_file():
            return False
        size = path.stat().st_size
        if size == 0:
            return False

        ext = (expected_ext or path.suffix).lower()
        with path.open("rb") as f:
            head = f.read(512)
            head_low = head.lstrip().lower()

            if ext not in TEXT_LIKE_EXTS and (
                head_low.startswith(b"<!doctype html") or head_low.startswith(b"<html")
            ):
                return False

            if ext == ".pdf":
                if size < 1024 or b"%PDF-" not in head[:64]:
                    return False
                f.seek(max(0, size - 4096))
                tail = f.read()
                return b"%%EOF" in tail

            if ext in ZIP_CONTAINER_EXTS:
                return size >= MIN_BINARY_SIZE and head.startswith((b"PK\x03\x04", b"PK\x05\x06"))

            if ext == ".rar":
                return size >= MIN_BINARY_SIZE and head.startswith(b"Rar!")

            if ext == ".7z":
                return size >= MIN_BINARY_SIZE and head.startswith(b"7z\xbc\xaf\x27\x1c")

            if ext == ".djvu":
                return size >= MIN_BINARY_SIZE and head.startswith(b"AT&TFORM")

        return size > 0
    except Exception:
        return False


def _fit_path_length(folder: Path, filename: str, max_full_len: int = 245) -> Path:
    candidate = folder / filename
    if len(str(candidate)) <= max_full_len:
        return candidate
    stem, ext = os.path.splitext(filename)
    budget = max(12, max_full_len - len(str(folder)) - len(ext) - 2)
    return folder / f"{stem[:budget].rstrip(' .')}{ext}"


def download_file(
    url: str,
    folder: Path | str,
    client: HttpClient,
    *,
    flat_check_root: Path | None = None,
    log: LogCallback = None,
    cancel_event: threading.Event | None = None,
    progress_cb: ProgressCallback = None,
    file_event_cb: FileEventCallback = None,
) -> str:
    """Download one URL into folder with .part temp file, Range resume, and validation.

    Returns one of: 'downloaded', 'skipped', 'cancelled', 'failed'.
    """
    target_dir = Path(folder)
    target_dir.mkdir(parents=True, exist_ok=True)

    url_guess_name = resolve_filename(url)
    guess_path = _fit_path_length(target_dir, url_guess_name)
    path_lock = _get_path_lock(guess_path)
    with path_lock:
        if guess_path.exists():
            if is_valid_downloaded_file(guess_path):
                if log:
                    log(f"[skip] Already exists (valid): {guess_path.name}")
                if progress_cb is not None:
                    sz = guess_path.stat().st_size
                    progress_cb(guess_path.name, sz, sz, "skipped")
                if file_event_cb is not None:
                    file_event_cb(url, guess_path, "skipped")
                return "skipped"
            if log:
                log(f"[warn] Corrupt/incomplete local file, re-downloading: {guess_path.name}")
            guess_path.unlink(missing_ok=True)
        elif flat_check_root is not None and flat_check_root != target_dir:
            flat_path = _fit_path_length(Path(flat_check_root), url_guess_name)
            if flat_path.exists() and is_valid_downloaded_file(flat_path):
                if log:
                    log(f"[skip] Already exists in subject root (valid): {flat_path.name}")
                if progress_cb is not None:
                    sz = flat_path.stat().st_size
                    progress_cb(flat_path.name, sz, sz, "skipped")
                if file_event_cb is not None:
                    file_event_cb(url, flat_path, "skipped")
                return "skipped"

        part_path = Path(str(guess_path) + ".part")
        resume_offset = part_path.stat().st_size if part_path.exists() else 0
        req_headers = {"Range": f"bytes={resume_offset}-"} if resume_offset > 0 else None

        downloaded_bytes = 0
        total_bytes = 0
        final_path = guess_path

        try:
            resp = client.get(url, stream=True, headers=req_headers)
            if resp.status_code == 416 and resume_offset > 0:
                resp.close()
                part_path.unlink(missing_ok=True)
                resume_offset = 0
                resp = client.get(url, stream=True)
            resp.raise_for_status()

            cd = resp.headers.get("Content-Disposition", "")
            ctype = resp.headers.get("Content-Type", "").lower()
            resolved_name = resolve_filename(url, content_disposition=cd, content_type=ctype)
            final_path = _fit_path_length(target_dir, resolved_name)

            # If server returned a distinct filename via Content-Disposition and it already exists cleanly
            if final_path != guess_path:
                if final_path.exists() and is_valid_downloaded_file(final_path):
                    resp.close()
                    if log:
                        log(f"[skip] Already exists (valid): {final_path.name}")
                    if progress_cb is not None:
                        sz = final_path.stat().st_size
                        progress_cb(final_path.name, sz, sz, "skipped")
                    if file_event_cb is not None:
                        file_event_cb(url, final_path, "skipped")
                    return "skipped"
                if flat_check_root is not None and flat_check_root != target_dir:
                    flat_final = _fit_path_length(Path(flat_check_root), resolved_name)
                    if flat_final.exists() and is_valid_downloaded_file(flat_final):
                        resp.close()
                        if log:
                            log(f"[skip] Already exists in subject root (valid): {flat_final.name}")
                        if progress_cb is not None:
                            sz = flat_final.stat().st_size
                            progress_cb(flat_final.name, sz, sz, "skipped")
                        if file_event_cb is not None:
                            file_event_cb(url, flat_final, "skipped")
                        return "skipped"

            is_partial = resp.status_code == 206 and resume_offset > 0
            if not is_partial:
                resume_offset = 0
            if final_path != guess_path:
                new_part = Path(str(final_path) + ".part")
                if part_path.exists() and not is_partial:
                    part_path.unlink(missing_ok=True)
                part_path = new_part

            content_len = int(resp.headers.get("Content-Length", "0") or "0")
            total_bytes = (resume_offset + content_len) if (is_partial and content_len) else content_len
            downloaded_bytes = resume_offset
            last_report = 0.0

            # Reject HTML error/login responses immediately when targeting binary files
            ext = final_path.suffix.lower()
            if "text/html" in ctype and ext not in TEXT_LIKE_EXTS:
                resp.close()
                part_path.unlink(missing_ok=True)
                if log:
                    log(f"[error] Server returned HTML instead of {ext or 'file'}: {final_path.name}")
                if progress_cb is not None:
                    progress_cb(final_path.name, 0, total_bytes, "failed")
                return "failed"

            if log:
                size_hint = f" ({total_bytes // 1024} KB)" if total_bytes else ""
                resume_hint = f" [resuming @ {resume_offset // 1024} KB]" if is_partial else ""
                log(f"[down] Downloading: {final_path.name}{size_hint}{resume_hint}")

            mode = "ab" if is_partial else "wb"
            with part_path.open(mode) as fh:
                for chunk in resp.iter_content(chunk_size=64 * 1024):
                    if cancel_event is not None and cancel_event.is_set():
                        resp.close()
                        if log:
                            log(f"[cancel] Cancelled (partial saved for resume): {final_path.name}")
                        if progress_cb is not None:
                            progress_cb(final_path.name, downloaded_bytes, total_bytes or downloaded_bytes, "cancelled")
                        return "cancelled"
                    if not chunk:
                        continue
                    fh.write(chunk)
                    downloaded_bytes += len(chunk)
                    if progress_cb is not None:
                        now = time.monotonic()
                        if now - last_report >= 0.12 or (total_bytes and downloaded_bytes >= total_bytes):
                            last_report = now
                            progress_cb(final_path.name, downloaded_bytes, total_bytes or downloaded_bytes, "downloading")

            if not is_valid_downloaded_file(part_path, expected_ext=final_path.suffix):
                part_path.unlink(missing_ok=True)
                if log:
                    log(f"[error] Failed validation (corrupt or HTML page): {final_path.name}")
                if progress_cb is not None:
                    progress_cb(final_path.name, downloaded_bytes, total_bytes or downloaded_bytes, "failed")
                return "failed"

            if final_path.exists():
                final_path.unlink(missing_ok=True)
            part_path.replace(final_path)

            if log:
                sz_mb = downloaded_bytes / (1024 * 1024)
                log(f"[ok] Saved: {final_path.name} ({sz_mb:.2f} MB)")
            if progress_cb is not None:
                progress_cb(final_path.name, downloaded_bytes, total_bytes or downloaded_bytes, "downloaded")
            if file_event_cb is not None:
                file_event_cb(url, final_path, "downloaded")
            return "downloaded"

        except Exception as exc:
            if log:
                log(f"[error] Download failed ({final_path.name}): {exc}")
            if progress_cb is not None:
                progress_cb(final_path.name, downloaded_bytes, total_bytes, "failed")
            return "failed"


def candidate_target_dir(cand: CrawlCandidate, target_root: Path, preserve_tree: bool = True) -> Path:
    folder = Path(target_root)
    if preserve_tree:
        segments: list[str] = [safe_name(seg, max_len=65) for seg in cand.rel_path if seg]
        if cand.page_type != "direct" and cand.title:
            title_seg = safe_name(cand.title, max_len=65)
            if not segments or segments[-1].lower() != title_seg.lower():
                segments.append(title_seg)
        for seg in segments:
            candidate = folder / seg
            if len(str(candidate)) > 222:
                budget = max(12, 222 - len(str(folder)) - 2)
                seg = seg[:budget].rstrip(" .") or "sub"
            folder = folder / seg
    return folder


def candidate_course_root(cand: CrawlCandidate, target_root: Path) -> Path:
    """Return the course root for flat-file fallback checks (avoids colliding Block-1.pdf across courses)."""
    root = Path(target_root)
    if len(cand.rel_path) >= 2:
        return root / safe_name(cand.rel_path[0], max_len=65)
    return root


def find_legacy_dspace_copy(
    cand: CrawlCandidate,
    filename: str,
    target_root: Path,
    remembered_path: Path | None = None,
) -> Path | None:
    """Find an existing valid copy trapped inside a legacy 'DSpace JSPUI' folder under the same root."""
    if remembered_path is not None and remembered_path.exists():
        if "dspace jspui" in [p.lower() for p in remembered_path.parts] and is_valid_downloaded_file(remembered_path):
            try:
                if remembered_path.resolve().is_relative_to(Path(target_root).resolve()):
                    return remembered_path
            except OSError:
                pass
    course_root = candidate_course_root(cand, target_root)
    dspace_dir = course_root / "DSpace JSPUI"
    if dspace_dir.exists():
        title_seg = safe_name(cand.title, max_len=65) if cand.title else ""
        candidates_p = [
            _fit_path_length(dspace_dir / title_seg, filename) if title_seg else None,
            _fit_path_length(dspace_dir, filename),
        ]
        for p in candidates_p:
            if p is not None and p.exists() and is_valid_downloaded_file(p):
                return p
        for match in dspace_dir.rglob(filename):
            if match.is_file() and is_valid_downloaded_file(match):
                return match
    return None


def check_candidate_local_state(
    cand: CrawlCandidate,
    target_root: Path,
    *,
    preserve_tree: bool = True,
    deleted_urls: set[str] | None = None,
    remembered_by_url: dict[str, Path] | None = None,
) -> str:
    """Return local state label for preview UI."""
    dest_dir = candidate_target_dir(cand, target_root, preserve_tree=preserve_tree)
    course_root = candidate_course_root(cand, target_root)
    all_present = True
    any_deleted = False
    any_relocate = False
    any_elsewhere = False
    norm_deleted = {normalize_url(u) for u in (deleted_urls or set()) if u}

    for f_url in cand.file_urls:
        norm_u = normalize_url(f_url)
        if (deleted_urls and f_url in deleted_urls) or (norm_u in norm_deleted):
            any_deleted = True
        name = resolve_filename(f_url)
        p_nested = _fit_path_length(dest_dir, name)
        p_course_flat = _fit_path_length(course_root, name)
        p_root_flat = _fit_path_length(Path(target_root), name) if len(cand.rel_path) <= 1 else None
        if (
            (p_nested.exists() and is_valid_downloaded_file(p_nested))
            or (p_course_flat.exists() and is_valid_downloaded_file(p_course_flat))
            or (p_root_flat is not None and p_root_flat.exists() and is_valid_downloaded_file(p_root_flat))
        ):
            continue

        all_present = False
        rem_path = remembered_by_url.get(norm_u) if remembered_by_url else None
        if find_legacy_dspace_copy(cand, name, target_root, remembered_path=rem_path) is not None:
            any_relocate = True
        elif rem_path is not None and rem_path.exists() and is_valid_downloaded_file(rem_path):
            any_elsewhere = True

    if all_present:
        return "On Disk"
    if any_relocate:
        return "Relocate (DSpace -> Block)"
    if any_deleted:
        return "Deleted — Will Retry"
    if any_elsewhere:
        return "Saved Elsewhere"
    return "Yet to Download"


def download_candidates(
    candidates: list[CrawlCandidate],
    target_root: Path,
    client: HttpClient,
    *,
    preserve_tree: bool = True,
    workers: int = 4,
    delay: float = 0.25,
    cancel_event: threading.Event | None = None,
    log: LogCallback = None,
    progress_cb: ProgressCallback = None,
    counts_cb: Callable[[int, int, int], None] | None = None,
    file_event_cb: FileEventCallback = None,
    remembered_by_url: dict[str, Path] | None = None,
    relocate_cb: Callable[[Path, Path], None] | None = None,
) -> tuple[int, int, int]:
    """Download all selected CrawlCandidates in parallel under target_root."""
    jobs: list[tuple[CrawlCandidate, str, Path, Path]] = []
    seen_jobs: set[tuple[str, str]] = set()
    for cand in candidates:
        if not cand.selected:
            continue
        folder = candidate_target_dir(cand, target_root, preserve_tree=preserve_tree)
        flat_root = candidate_course_root(cand, target_root)
        for f_url in cand.file_urls:
            jk = (normalize_url(f_url), str(folder).lower())
            if jk in seen_jobs:
                continue
            seen_jobs.add(jk)
            jobs.append((cand, f_url, folder, flat_root))

    downloaded = 0
    skipped = 0
    failed = 0
    lock = threading.Lock()

    def _run_job(job: tuple[CrawlCandidate, str, Path, Path]) -> str:
        cand, f_url, dest_dir, flat_root = job
        if cancel_event is not None and cancel_event.is_set():
            return "cancelled"

        # Auto-relocate legacy DSpace JSPUI files into proper Block folders without re-downloading
        name = resolve_filename(f_url)
        target_p = _fit_path_length(dest_dir, name)
        if not target_p.exists():
            rem_path = remembered_by_url.get(normalize_url(f_url)) if remembered_by_url else None
            legacy_copy = find_legacy_dspace_copy(cand, name, target_root, remembered_path=rem_path)
            if legacy_copy is not None and legacy_copy.resolve() != target_p.resolve():
                lk = _get_path_lock(target_p)
                with lk:
                    if not target_p.exists() and legacy_copy.exists():
                        target_p.parent.mkdir(parents=True, exist_ok=True)
                        legacy_copy.replace(target_p)
                        if log:
                            log(f"[ok] Re-classified into block folder: {target_p.parent.name}/{target_p.name}")
                        if progress_cb is not None:
                            sz = target_p.stat().st_size
                            progress_cb(target_p.name, sz, sz, "downloaded")
                        if relocate_cb is not None:
                            relocate_cb(legacy_copy, target_p)
                        if file_event_cb is not None:
                            file_event_cb(f_url, target_p, "downloaded")
                        return "downloaded"

        res = download_file(
            f_url,
            dest_dir,
            client,
            flat_check_root=flat_root,
            log=log,
            cancel_event=cancel_event,
            progress_cb=progress_cb,
            file_event_cb=file_event_cb,
        )
        if delay > 0 and (cancel_event is None or not cancel_event.is_set()):
            time.sleep(delay)
        return res

    with ThreadPoolExecutor(max_workers=max(1, min(workers, 12)), thread_name_prefix="dl") as pool:
        futures = [pool.submit(_run_job, j) for j in jobs]
        for fut in as_completed(futures):
            res = fut.result()
            with lock:
                if res == "downloaded":
                    downloaded += 1
                elif res == "skipped":
                    skipped += 1
                elif res != "cancelled":
                    failed += 1
                d, s, f = downloaded, skipped, failed
            if counts_cb is not None:
                counts_cb(d, s, f)

    # Clean up any now-empty legacy DSpace JSPUI subdirectories under target_root
    if Path(target_root).exists():
        for dspace_dir in sorted(Path(target_root).rglob("DSpace JSPUI"), key=lambda p: len(p.parts), reverse=True):
            if dspace_dir.is_dir():
                for sub in sorted(dspace_dir.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                    if sub.is_dir():
                        try:
                            if not any(sub.iterdir()):
                                sub.rmdir()
                        except OSError:
                            pass
                try:
                    if not any(dspace_dir.iterdir()):
                        dspace_dir.rmdir()
                except OSError:
                    pass

    return downloaded, skipped, failed
