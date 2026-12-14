"""Persistent task queue, settings, history, and unified crawl/download orchestration."""

from __future__ import annotations

import json
import os
import tempfile
import uuid
import threading
from pathlib import Path
from typing import Callable

from .crawlers import (
    HttpClient,
    crawl_egyankosh,
    crawl_generic,
    detect_site_mode,
    filter_download_candidates,
    filter_language_candidates,
    inspect_egyankosh_url,
)
from .crawlers.base import LogCallback, normalize_url, safe_name
from .downloader import ProgressCallback, download_candidates, download_file
from .manifest import ManifestStore, resolve_record_path
from .models import (
    AppSettings,
    BUILTIN_PRESETS,
    CrawlCandidate,
    DownloadTask,
    TaskLocalStatus,
    utc_now_iso,
)
from .organizer import (
    KNOWN_COURSE_RULES,
    build_task_target_dir,
    discover_library_subject_tasks,
    find_matching_tasks_for_path,
    inspect_task_local_status,
    map_course_folder_name,
)
from .paths import AppPaths, get_default_paths
from .pdf_tools import natural_sort_key

_STALE_MSCDSA_BOTANY_HANDLES = {
    "/123456789/53529",
    "/123456789/76461",
    "/123456789/53530",
    "/123456789/76462",
    "/123456789/53531",
    "/123456789/76463",
    "/123456789/53532",
}

StateCallback = Callable[..., None] | None


_state_lock = threading.RLock()


def _replace_bytes(path: Path, content: bytes) -> None:
    """Commit a complete file on the same volume, retaining the old one on error."""
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _decode_state(data: bytes, kind):
    value = json.loads(data.decode("utf-8-sig"))
    if not isinstance(value, kind) or (kind is list and any(not isinstance(x, dict) for x in value)):
        raise ValueError("Unexpected state format")
    return value


def _read_state(path, kind, default):
    with _state_lock:
        backup = path.with_suffix(".json.bak")
        try:
            return _decode_state(path.read_bytes(), kind)
        except FileNotFoundError:
            if not backup.exists():
                return default
        except ValueError:
            pass
        try:
            return _decode_state(backup.read_bytes(), kind)
        except (ValueError, FileNotFoundError):
            return default


def _save_state(path, value):
    data = json.dumps(value, indent=2, allow_nan=False).encode("utf-8")
    with _state_lock:
        if path.exists():
            previous = path.read_bytes()
            if previous == data:
                return
            try:
                _decode_state(previous, type(value))
            except ValueError:
                backup = path.with_name(f"{path.name}.{uuid.uuid4().hex}.corrupt")
            else:
                backup = path.with_suffix(".json.bak")
            _replace_bytes(backup, previous)
        _replace_bytes(path, data)


class DownloadManager:
    """Coordinates persistent tasks, history, manifest, settings, crawling, and downloading."""

    def __init__(
        self,
        app_dir: Path | None = None,
        *,
        state_path: Path | str | None = None,
        history_path: Path | str | None = None,
        manifest_path: Path | str | None = None,
        settings_path: Path | str | None = None,
        output_dir: Path | str | None = None,
    ) -> None:
        self.paths: AppPaths = get_default_paths(app_dir)
        self.state_path = Path(state_path) if state_path else self.paths.tasks_file
        self.history_path = Path(history_path) if history_path else self.paths.history_file
        self.manifest_path = Path(manifest_path) if manifest_path else self.paths.manifest_file
        self.settings_path = Path(settings_path) if settings_path else self.paths.settings_file
        self.manifest = ManifestStore(self.manifest_path)
        self._manifest_lock = self.manifest._lock

        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.history_path.parent.mkdir(parents=True, exist_ok=True)
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)

        self.settings = self.load_settings()
        if output_dir is not None:
            self.output_dir = Path(output_dir)
        elif self.settings.output_dir:
            self.output_dir = Path(self.settings.output_dir)
        else:
            self.output_dir = self.paths.library_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.settings.output_dir = str(self.output_dir)

    # ---- Settings ----
    def load_settings(self) -> AppSettings:
        data = _read_state(self.settings_path, dict, None)
        if data is None:
            cfg = AppSettings(output_dir=str(self.paths.library_dir))
            if not self.settings_path.exists():
                self.save_settings(cfg)
            return cfg
        try:
            return AppSettings.from_dict(data)
        except (ValueError, TypeError):
            return AppSettings(output_dir=str(self.paths.library_dir))

    def save_settings(self, settings: AppSettings) -> None:
        _save_state(self.settings_path, settings.to_dict())
        self.settings = settings

    def make_http_client(self) -> HttpClient:
        return HttpClient(
            verify_ssl=self.settings.verify_ssl,
            timeout=self.settings.timeout,
            retries=self.settings.retries,
            delay=self.settings.delay,
            respect_robots=self.settings.respect_robots,
        )

    # ---- Tasks ----
    def load_tasks(self) -> list[DownloadTask]:
        raw = _read_state(self.state_path, list, None)
        if raw is None:
            if self.state_path.exists():
                return []
            tasks = [DownloadTask.from_dict(item) for item in BUILTIN_PRESETS]
            self.save_tasks(tasks)
            return tasks
        return [DownloadTask.from_dict(item) for item in raw]

    def save_tasks(self, tasks: list[DownloadTask]) -> None:
        _save_state(self.state_path, [t.to_dict() for t in tasks])

    def add_task(self, task: DownloadTask, require_url: bool = True) -> bool:
        if not task.subject.strip() or (require_url and not task.url.strip()):
            raise ValueError("Subject and URL are required.")
        tasks = self.load_tasks()
        if any(
            t.subject.lower() == task.subject.lower()
            and t.url.lower() == task.url.lower()
            and t.degree.lower() == task.degree.lower()
            and t.semester.lower() == task.semester.lower()
            for t in tasks
        ):
            return False
        tasks.append(task)
        self.save_tasks(tasks)
        return True

    def update_task(self, index: int, updated: DownloadTask) -> bool:
        tasks = self.load_tasks()
        if 0 <= index < len(tasks):
            tasks[index] = updated
            self.save_tasks(tasks)
            return True
        return False

    def remove_task(self, index: int) -> bool:
        tasks = self.load_tasks()
        if 0 <= index < len(tasks):
            del tasks[index]
            self.save_tasks(tasks)
            return True
        return False

    def load_default_presets(self) -> int:
        added = 0
        for preset in BUILTIN_PRESETS:
            t = DownloadTask.from_dict(preset)
            # Match by folder mapping (subject/degree/semester) so we don't duplicate existing folder tasks
            tasks = self.load_tasks()
            existing_idx = next(
                (
                    i
                    for i, ex in enumerate(tasks)
                    if ex.subject.lower() == t.subject.lower()
                    and ex.degree.lower() == t.degree.lower()
                    and ex.semester.lower() == t.semester.lower()
                ),
                None,
            )
            if existing_idx is None:
                self.add_task(t, require_url=False)
                added += 1
            else:
                cur_u = tasks[existing_idx].url.strip()
                is_stale_botany = any(h in cur_u for h in _STALE_MSCDSA_BOTANY_HANDLES)
                if (not cur_u or is_stale_botany) and t.url.strip():
                    tasks[existing_idx].url = t.url
                    self.save_tasks(tasks)
                    added += 1
        return added

    def sync_library_folders_to_tasks(self) -> int:
        """Discover subject folders under library/ and map any unlinked ones into tasks."""
        discovered = discover_library_subject_tasks(self.output_dir)
        preset_url_by_key = {
            (p["degree"].lower(), p["semester"].lower(), p["subject"].lower()): p["url"]
            for p in BUILTIN_PRESETS
        }
        tasks = self.load_tasks()
        existing_dirs = {
            str(build_task_target_dir(self.output_dir, t).resolve()).lower(): i
            for i, t in enumerate(tasks)
        }
        added = 0
        for d_task in discovered:
            target_key = str(build_task_target_dir(self.output_dir, d_task).resolve()).lower()
            if target_key in existing_dirs:
                continue
            preset_url = preset_url_by_key.get(
                (d_task.degree.lower(), d_task.semester.lower(), d_task.subject.lower()),
                "",
            )
            if preset_url:
                d_task.url = preset_url
            tasks.append(d_task)
            existing_dirs[target_key] = len(tasks) - 1
            added += 1
        if added:
            self.save_tasks(tasks)
        self.sync_manifest_with_disk()
        return added

    # ---- Manifest & Local Sync Tracking ----
    def load_manifest(self) -> list[dict]:
        return self.manifest.load(default_library_dir=self.output_dir)

    def save_manifest(self, entries: list[dict]) -> None:
        self.manifest.save(entries, default_library_dir=self.output_dir)

    def _norm_manifest_path(self, path: Path) -> str:
        rel_or_abs, _, _ = self.manifest.path_fields(path, self.output_dir)
        return rel_or_abs

    def record_manifest_file(
        self,
        file_url: str,
        local_path: Path,
        task_key: str,
        status: str,
        *,
        base_dir: Path | None = None,
        source_page_url: str = "",
        title: str = "",
        page_type: str = "",
    ) -> None:
        self.manifest.record_file(
            file_url=file_url,
            local_path=local_path,
            default_library_dir=self.output_dir,
            task_key=task_key,
            status=status,
            base_dir=base_dir,
            source_page_url=source_page_url,
            title=title,
            page_type=page_type,
        )

    def sync_manifest_with_disk(self) -> dict[str, int]:
        tasks = self.load_tasks()
        return self.manifest.sync_with_disk(self.output_dir, tasks, find_matching_tasks_for_path)

    def get_remembered_urls_map(self) -> dict[str, Path]:
        """Map normalized downloaded file URL -> existing valid local Path across remembered locations."""
        from .downloader import is_valid_downloaded_file

        remembered: dict[str, Path] = {}
        for e in self.load_manifest():
            if e.get("status") != "downloaded":
                continue
            u = e.get("norm_url") or (normalize_url(e["file_url"]) if e.get("file_url") else "")
            if not u:
                continue
            p = resolve_record_path(e, self.output_dir)
            if p.exists() and is_valid_downloaded_file(p):
                remembered[u] = p
        return remembered

    def mark_files_deleted(self, deleted_paths: list[Path]) -> list[tuple[int, DownloadTask]]:
        """Record deleted file paths in manifest and return matching owning tasks."""
        tasks = self.load_tasks()
        matched_map: dict[int, DownloadTask] = {}
        entries = self.load_manifest()
        by_abs = {
            str(resolve_record_path(e, self.output_dir).resolve()).lower(): i
            for i, e in enumerate(entries)
            if e.get("file_path") or e.get("abs_path")
        }

        for raw_p in deleted_paths:
            p = Path(raw_p)
            rel_or_abs, abs_posix, base_posix = self.manifest.path_fields(p, self.output_dir)
            matches = find_matching_tasks_for_path(p, tasks, self.output_dir)
            for idx, t in matches:
                matched_map[idx] = t
            t_key = (
                f"{matches[0][1].subject}|{matches[0][1].degree}|{matches[0][1].semester}"
                if matches
                else ""
            )
            idx_existing = by_abs.get(str(p.resolve()).lower())
            if idx_existing is not None:
                entries[idx_existing]["status"] = "deleted"
                entries[idx_existing]["updated_at"] = utc_now_iso()
                if t_key and not entries[idx_existing].get("task_key"):
                    entries[idx_existing]["task_key"] = t_key
            else:
                entries.append({
                    "file_path": rel_or_abs,
                    "abs_path": abs_posix,
                    "base_dir": base_posix,
                    "file_url": "",
                    "task_key": t_key,
                    "status": "deleted",
                    "updated_at": utc_now_iso(),
                })
                by_abs[str(p.resolve()).lower()] = len(entries) - 1

        self.save_manifest(entries)
        return sorted(matched_map.items(), key=lambda item: item[0])

    def get_deleted_entries_for_task(self, task: DownloadTask) -> list[dict]:
        target_dir = build_task_target_dir(self.output_dir, task).resolve()
        entries = self.load_manifest()
        out = []
        for e in entries:
            if e.get("status") not in ("deleted", "missing"):
                continue
            ep = resolve_record_path(e, self.output_dir)
            try:
                if ep.resolve().is_relative_to(target_dir):
                    out.append(e)
            except OSError:
                pass
        return out

    def get_deleted_urls_for_task(self, task: DownloadTask) -> set[str]:
        return {
            e["file_url"]
            for e in self.get_deleted_entries_for_task(task)
            if e.get("file_url")
        }

    def get_task_local_status(self, task: DownloadTask, manifest_entries: list[dict] | None = None) -> TaskLocalStatus:
        entries = manifest_entries if manifest_entries is not None else self.load_manifest()
        return inspect_task_local_status(self.output_dir, task, manifest_entries=entries)

    def get_all_task_statuses(self) -> list[tuple[DownloadTask, TaskLocalStatus]]:
        tasks = self.load_tasks()
        entries = self.load_manifest()
        return [(t, inspect_task_local_status(self.output_dir, t, manifest_entries=entries)) for t in tasks]

    # ---- History ----
    def load_history(self) -> list[dict]:
        return _read_state(self.history_path, list, [])

    def save_history(self, history: list[dict]) -> None:
        _save_state(self.history_path, history)

    def record_history(
        self,
        subject: str,
        url: str,
        status: str,
        downloaded_count: int,
        details: str = "",
    ) -> dict:
        with _state_lock:
            history = self.load_history()
            entry = {
                "timestamp": utc_now_iso(),
                "subject": subject,
                "url": url,
                "status": status,
                "downloaded_count": downloaded_count,
                "details": details,
            }
            history.append(entry)
            self.save_history(history)
        return entry

    # ---- Crawl & Download ----
    def inspect_url_metadata(self, url: str, site_mode: str = "auto") -> dict[str, str | bool]:
        """Inspect a URL to infer degree, semester, subject, and container status."""
        mode = detect_site_mode(url, site_mode)
        client = self.make_http_client()
        if mode == "egyankosh":
            meta = inspect_egyankosh_url(url, client)
            title = str(meta.get("title") or "")
            for pat, deg, sem, subj in KNOWN_COURSE_RULES:
                if pat.search(title):
                    if deg and not meta.get("degree"):
                        meta["degree"] = deg
                    if sem and not meta.get("semester"):
                        meta["semester"] = sem
                    if subj:
                        meta["subject"] = subj
                    break
            return meta

        resp = client.get(normalize_url(url), stream=True, check_robots=client.respect_robots)
        try:
            resp.raise_for_status()
            ctype = resp.headers.get("Content-Type", "").lower()
            if "html" not in ctype:
                slug = safe_name(url.rstrip("/").split("/")[-1] or "Download")
                return {"title": slug, "degree": "", "semester": "", "subject": slug, "is_container": False}
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(resp.text, "lxml")
            t = soup.title.get_text(" ", strip=True) if soup.title else ""
            subj = safe_name(t or url.rstrip("/").split("/")[-1] or "Download", max_len=80)
            return {"title": t, "degree": "", "semester": "", "subject": subj, "is_container": False}
        finally:
            resp.close()

    def apply_inferred_metadata(self, task: DownloadTask, meta: dict[str, str | bool]) -> None:
        """Populate empty task fields (or placeholder URL slugs) from inspected page metadata."""
        if not task.degree.strip() and meta.get("degree"):
            task.degree = str(meta["degree"])
        if not task.semester.strip() and meta.get("semester"):
            task.semester = str(meta["semester"])

        cur_subj = task.subject.strip()
        is_placeholder = not cur_subj or cur_subj.lower() in ("auto", "(auto)", "untitled") or cur_subj.isdigit()
        if is_placeholder:
            if meta.get("is_container") and task.semester.strip():
                task.subject = ""
            elif meta.get("subject"):
                task.subject = str(meta["subject"])
            elif meta.get("title"):
                task.subject = safe_name(str(meta["title"]), max_len=80)

    def scan_task(
        self,
        task: DownloadTask,
        *,
        cancel_event: threading.Event | None = None,
        log: LogCallback = None,
    ) -> list[CrawlCandidate]:
        client = self.make_http_client()
        mode = detect_site_mode(task.url, task.site_mode)
        if mode == "egyankosh":
            meta: dict[str, str | bool] = {}
            candidates = crawl_egyankosh(
                task,
                client,
                workers=self.settings.crawl_workers,
                cancel_event=cancel_event,
                log=log,
                metadata_out=meta,
            )
            if meta:
                self.apply_inferred_metadata(task, meta)

            candidates = filter_language_candidates(candidates, lang_pref=task.lang, log=log)
            candidates = filter_download_candidates(
                candidates,
                prefer_block_pdfs=task.prefer_block_pdfs,
                log=log,
            )

            # Map course-level folder segments cleanly onto canonical/existing folders when crawling a semester/container
            target_root = build_task_target_dir(self.output_dir, task)
            for c in candidates:
                if c.rel_path:
                    mapped_first = map_course_folder_name(c.rel_path[0], target_root)
                    if mapped_first != c.rel_path[0]:
                        c.rel_path[0] = mapped_first
        else:
            candidates = crawl_generic(
                task,
                client,
                workers=self.settings.crawl_workers,
                cancel_event=cancel_event,
                log=log,
            )
            candidates = filter_language_candidates(candidates, lang_pref=task.lang, log=log)

        candidates.sort(
            key=lambda c: (
                [natural_sort_key(seg) for seg in c.rel_path],
                natural_sort_key(c.title),
            )
        )
        return candidates

    def run_task(
        self,
        task: DownloadTask,
        *,
        candidates: list[CrawlCandidate] | None = None,
        retry_deleted_only: bool = False,
        log: LogCallback = None,
        cancel_event: threading.Event | None = None,
        state_callback: StateCallback = None,
        file_progress_cb: ProgressCallback = None,
    ) -> int:
        if state_callback is not None:
            state_callback(task.subject, task.url, status="running", found=0, downloaded=0, skipped=0, failed=0)

        if not task.url.strip() and candidates is None and not retry_deleted_only:
            raise ValueError(f"Task '{task.subject}' has no source URL set yet.")

        client = self.make_http_client()
        task_base_dir = Path(task.output_dir.strip()).expanduser() if task.output_dir.strip() else self.output_dir

        # Fast-path retry if deleted files already have known direct URLs in manifest
        if retry_deleted_only:
            target_root = build_task_target_dir(self.output_dir, task)
            target_root.mkdir(parents=True, exist_ok=True)
            task_key = f"{task.subject}|{task.degree}|{task.semester}"
            deleted_entries = self.get_deleted_entries_for_task(task)
            direct_items = [e for e in deleted_entries if e.get("file_url")]
            if direct_items and len(direct_items) == len(deleted_entries):
                if state_callback is not None:
                    state_callback(task.subject, task.url, status="running", found=len(direct_items), downloaded=0, skipped=0, failed=0)
                dl_cnt = 0
                skip_cnt = 0
                fail_cnt = 0

                def _retry_file_ev(file_url: str, local_path: Path, st: str, entry_ref: dict) -> None:
                    if st in ("downloaded", "skipped"):
                        self.record_manifest_file(
                            file_url,
                            local_path,
                            task_key,
                            "downloaded",
                            base_dir=task_base_dir,
                            source_page_url=entry_ref.get("source_page_url", ""),
                            title=entry_ref.get("title", ""),
                            page_type=entry_ref.get("page_type", ""),
                        )

                for entry in direct_items:
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    ep = resolve_record_path(entry, self.output_dir)
                    dest_folder = ep.parent
                    res = download_file(
                        entry["file_url"],
                        dest_folder,
                        client,
                        flat_check_root=target_root,
                        log=log,
                        cancel_event=cancel_event,
                        progress_cb=file_progress_cb,
                        file_event_cb=lambda fu, lp, st, er=entry: _retry_file_ev(fu, lp, st, er),
                    )
                    if res == "downloaded":
                        dl_cnt += 1
                    elif res == "skipped":
                        skip_cnt += 1
                    elif res != "cancelled":
                        fail_cnt += 1
                    if state_callback is not None:
                        state_callback(task.subject, task.url, status="running", found=len(direct_items), downloaded=dl_cnt, skipped=skip_cnt, failed=fail_cnt)
                status = "cancelled" if (cancel_event and cancel_event.is_set()) else ("failed" if fail_cnt else "completed")
                details = f"retry direct downloaded={dl_cnt}, skipped={skip_cnt}, failed={fail_cnt} -> {target_root}"
                self.record_history(task.subject, task.url, status, dl_cnt, details=details)
                if state_callback is not None:
                    state_callback(task.subject, task.url, status=status, found=len(direct_items), downloaded=dl_cnt, skipped=skip_cnt, failed=fail_cnt)
                return dl_cnt

        if not task.url.strip() and candidates is None:
            raise ValueError(f"Task '{task.subject}' has no source URL set yet.")

        if candidates is None:
            if log:
                log(f"[scan] Crawling: {task.subject or task.url}")
                log(f"[scan] URL: {task.url} (mode={detect_site_mode(task.url, task.site_mode)})")
            candidates = self.scan_task(task, cancel_event=cancel_event, log=log)

        if cancel_event is not None and cancel_event.is_set():
            self.record_history(task.subject, task.url, "aborted", 0, details="Cancelled during scan")
            if state_callback is not None:
                state_callback(task.subject, task.url, status="cancelled", found=0, downloaded=0, skipped=0, failed=0)
            return 0

        target_root = build_task_target_dir(self.output_dir, task)
        target_root.mkdir(parents=True, exist_ok=True)
        task_key = f"{task.subject}|{task.degree}|{task.semester}"

        selected_cands = [c for c in candidates if c.selected]
        found_count = sum(len(c.file_urls) for c in selected_cands)

        cand_by_url: dict[str, CrawlCandidate] = {}
        for c in selected_cands:
            for fu in c.file_urls:
                cand_by_url[normalize_url(fu)] = c

        def _on_file_event(file_url: str, local_path: Path, st: str) -> None:
            if st in ("downloaded", "skipped"):
                c = cand_by_url.get(normalize_url(file_url))
                self.record_manifest_file(
                    file_url,
                    local_path,
                    task_key,
                    "downloaded",
                    base_dir=task_base_dir,
                    source_page_url=c.page_url if c else "",
                    title=c.title if c else "",
                    page_type=c.page_type if c else "",
                )

        def _on_relocate(old_p: Path, new_p: Path) -> None:
            self.manifest.relocate_file(old_p, new_p, self.output_dir, base_dir=task_base_dir)

        if log:
            log(f"[ok] Scan complete: {len(selected_cands)} item(s), {found_count} file(s) queued -> {target_root}")

        if state_callback is not None:
            state_callback(task.subject, task.url, status="running", found=found_count, downloaded=0, skipped=0, failed=0)

        def _counts_cb(d: int, s: int, f: int) -> None:
            if state_callback is not None:
                state_callback(task.subject, task.url, status="running", found=found_count, downloaded=d, skipped=s, failed=f)

        downloaded, skipped, failed = download_candidates(
            selected_cands,
            target_root,
            client,
            preserve_tree=task.preserve_tree,
            workers=self.settings.download_workers,
            delay=self.settings.delay,
            cancel_event=cancel_event,
            log=log,
            progress_cb=file_progress_cb,
            counts_cb=_counts_cb,
            file_event_cb=_on_file_event,
            remembered_by_url=self.get_remembered_urls_map(),
            relocate_cb=_on_relocate,
        )

        # Clear stale deleted/missing markers if file now exists on disk
        if downloaded > 0 or skipped > 0:
            entries = self.load_manifest()
            changed = False
            for e in entries:
                if e.get("status") in ("deleted", "missing"):
                    ep = resolve_record_path(e, self.output_dir)
                    if ep.exists():
                        e["status"] = "downloaded"
                        changed = True
            if changed:
                self.save_manifest(entries)

        cancelled = cancel_event is not None and cancel_event.is_set()
        if cancelled:
            status = "cancelled"
        elif failed:
            status = "failed"
        elif downloaded or skipped:
            status = "completed"
        else:
            status = "no-files"

        details = f"downloaded={downloaded}, skipped={skipped}, failed={failed} -> {target_root}"
        self.record_history(task.subject, task.url, status, downloaded, details=details)
        if state_callback is not None:
            state_callback(
                task.subject,
                task.url,
                status=status,
                found=found_count,
                downloaded=downloaded,
                skipped=skipped,
                failed=failed,
            )
        return downloaded
