"""Clean, atomic persistent download manifest & location tracker."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from .crawlers.base import normalize_url
from .downloader import is_valid_downloaded_file
from .models import DEFAULT_BOOK_EXTENSIONS, DownloadTask, utc_now_iso

_BOOK_EXTS = set(DEFAULT_BOOK_EXTENSIONS) | {".rar", ".7z"}
_SKIP_WALK_DIRS = {"tmp", "latex", "__pycache__", "archive_merged", ".git", ".venv", "deliverables"}


def _to_posix(path: Path | str) -> str:
    return str(path).replace("\\", "/")


def resolve_record_path(entry: dict[str, Any], default_library_dir: Path) -> Path:
    """Resolve the on-disk path of a manifest record across default or custom output directories."""
    abs_raw = str(entry.get("abs_path") or "").strip()
    base_raw = str(entry.get("base_dir") or "").strip()
    rel_raw = str(entry.get("file_path") or "").strip()

    if abs_raw:
        abs_p = Path(abs_raw)
        if abs_p.exists():
            return abs_p
    if base_raw and rel_raw:
        rel_p = Path(rel_raw)
        if rel_p.is_absolute():
            return rel_p
        candidate = Path(base_raw) / rel_p
        if candidate.exists() or not abs_raw:
            return candidate
    if rel_raw:
        rel_p = Path(rel_raw)
        if rel_p.is_absolute():
            return rel_p
        return Path(default_library_dir) / rel_p
    if abs_raw:
        return Path(abs_raw)
    return Path(default_library_dir)


class ManifestStore:
    """Thread-safe, atomic JSON store remembering downloaded files, URLs, and locations."""

    VERSION = 2

    def __init__(self, manifest_path: Path | str) -> None:
        self.manifest_path = Path(manifest_path)
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _normalize_entry(self, raw: dict[str, Any], default_library_dir: Path | None = None) -> dict[str, Any]:
        file_path = _to_posix(str(raw.get("file_path") or "").strip())
        abs_path = _to_posix(str(raw.get("abs_path") or "").strip())
        base_dir = _to_posix(str(raw.get("base_dir") or "").strip())

        if not abs_path and file_path:
            p = Path(file_path)
            if p.is_absolute():
                abs_path = _to_posix(p)
            elif base_dir:
                abs_path = _to_posix(Path(base_dir) / p)
            elif default_library_dir is not None:
                abs_path = _to_posix(Path(default_library_dir) / p)

        if not base_dir and default_library_dir is not None and file_path and not Path(file_path).is_absolute():
            base_dir = _to_posix(Path(default_library_dir).resolve())

        file_url = str(raw.get("file_url") or "").strip()
        norm_url = normalize_url(file_url) if file_url else ""
        updated = str(raw.get("updated_at") or utc_now_iso())
        return {
            "file_path": file_path,
            "abs_path": abs_path,
            "base_dir": base_dir,
            "file_url": file_url,
            "norm_url": norm_url,
            "source_page_url": str(raw.get("source_page_url") or "").strip(),
            "title": str(raw.get("title") or "").strip(),
            "page_type": str(raw.get("page_type") or "").strip(),
            "task_key": str(raw.get("task_key") or "").strip(),
            "file_size": int(raw.get("file_size") or 0),
            "status": str(raw.get("status") or "downloaded").strip().lower(),
            "downloaded_at": str(raw.get("downloaded_at") or updated),
            "updated_at": updated,
        }

    def _read_raw_unlocked(self, default_library_dir: Path | None = None) -> list[dict[str, Any]]:
        if not self.manifest_path.exists():
            return []
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        if isinstance(data, dict):
            raw_list = data.get("records", [])
        elif isinstance(data, list):
            raw_list = data
        else:
            return []
        return [
            self._normalize_entry(item, default_library_dir=default_library_dir)
            for item in raw_list
            if isinstance(item, dict)
        ]

    def _write_raw_unlocked(self, entries: list[dict[str, Any]]) -> None:
        payload = {
            "version": self.VERSION,
            "updated_at": utc_now_iso(),
            "records": entries,
        }
        tmp_path = self.manifest_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp_path.replace(self.manifest_path)

    def load(self, default_library_dir: Path | None = None) -> list[dict[str, Any]]:
        with self._lock:
            return self._read_raw_unlocked(default_library_dir=default_library_dir)

    def save(self, entries: list[dict[str, Any]], default_library_dir: Path | None = None) -> None:
        with self._lock:
            norm = [self._normalize_entry(e, default_library_dir=default_library_dir) for e in entries]
            self._write_raw_unlocked(norm)

    def path_fields(self, local_path: Path, default_library_dir: Path, base_dir: Path | None = None) -> tuple[str, str, str]:
        """Return (file_path_rel_or_abs, abs_path_posix, base_dir_posix)."""
        resolved = Path(local_path).resolve()
        lib_resolved = Path(default_library_dir).resolve()
        base_resolved = Path(base_dir).resolve() if base_dir is not None else lib_resolved

        if resolved.is_relative_to(base_resolved):
            rel = _to_posix(resolved.relative_to(base_resolved))
            return rel, _to_posix(resolved), _to_posix(base_resolved)
        if resolved.is_relative_to(lib_resolved):
            rel = _to_posix(resolved.relative_to(lib_resolved))
            return rel, _to_posix(resolved), _to_posix(lib_resolved)
        return _to_posix(resolved), _to_posix(resolved), _to_posix(resolved.parent)

    def record_file(
        self,
        *,
        file_url: str,
        local_path: Path,
        default_library_dir: Path,
        task_key: str,
        status: str,
        base_dir: Path | None = None,
        source_page_url: str = "",
        title: str = "",
        page_type: str = "",
    ) -> None:
        rel_or_abs, abs_posix, base_posix = self.path_fields(local_path, default_library_dir, base_dir=base_dir)
        norm_u = normalize_url(file_url) if file_url else ""
        try:
            fsize = Path(local_path).stat().st_size if Path(local_path).exists() else 0
        except OSError:
            fsize = 0
        now = utc_now_iso()

        with self._lock:
            entries = self._read_raw_unlocked(default_library_dir=default_library_dir)
            found_idx = next(
                (
                    i
                    for i, e in enumerate(entries)
                    if (e.get("abs_path", "").lower() == abs_posix.lower())
                    or (e.get("file_path", "").lower() == rel_or_abs.lower() and e.get("base_dir", "").lower() in ("", base_posix.lower()))
                ),
                None,
            )

            existing = entries[found_idx] if found_idx is not None else {}
            record = self._normalize_entry(
                {
                    "file_path": rel_or_abs,
                    "abs_path": abs_posix,
                    "base_dir": base_posix,
                    "file_url": file_url or existing.get("file_url", ""),
                    "source_page_url": source_page_url or existing.get("source_page_url", ""),
                    "title": title or existing.get("title", ""),
                    "page_type": page_type or existing.get("page_type", ""),
                    "task_key": task_key or existing.get("task_key", ""),
                    "file_size": fsize or existing.get("file_size", 0),
                    "status": status,
                    "downloaded_at": existing.get("downloaded_at") or now,
                    "updated_at": now,
                },
                default_library_dir=default_library_dir,
            )

            if found_idx is None:
                entries.append(record)
            else:
                entries[found_idx] = record

            # If a file was re-downloaded or relocated into a clean location, prune stale deleted/missing records for the exact same URL in the same base_dir
            if status == "downloaded" and norm_u:
                entries = [
                    e
                    for idx, e in enumerate(entries)
                    if idx == (found_idx if found_idx is not None else len(entries) - 1)
                    or not (
                        e.get("norm_url") == norm_u
                        and e.get("base_dir", "").lower() == base_posix.lower()
                        and e.get("status") in ("deleted", "missing")
                        and not resolve_record_path(e, default_library_dir).exists()
                    )
                ]

            self._write_raw_unlocked(entries)

    def relocate_file(
        self,
        old_path: Path,
        new_path: Path,
        default_library_dir: Path,
        base_dir: Path | None = None,
    ) -> None:
        old_abs = _to_posix(Path(old_path).resolve()).lower()
        rel_or_abs, abs_posix, base_posix = self.path_fields(new_path, default_library_dir, base_dir=base_dir)
        now = utc_now_iso()
        with self._lock:
            entries = self._read_raw_unlocked(default_library_dir=default_library_dir)
            changed = False
            for e in entries:
                ep = _to_posix(resolve_record_path(e, default_library_dir).resolve()).lower()
                if ep == old_abs or e.get("abs_path", "").lower() == old_abs:
                    e["file_path"] = rel_or_abs
                    e["abs_path"] = abs_posix
                    e["base_dir"] = base_posix
                    e["status"] = "downloaded"
                    e["updated_at"] = now
                    changed = True
            if changed:
                self._write_raw_unlocked(entries)

    def find_valid_by_url(
        self,
        file_url: str,
        default_library_dir: Path,
    ) -> tuple[dict[str, Any], Path] | None:
        """Return (record, path) if file_url is remembered in manifest and still valid on disk."""
        norm_u = normalize_url(file_url)
        if not norm_u:
            return None
        for e in self.load(default_library_dir=default_library_dir):
            if e.get("status") != "downloaded":
                continue
            if e.get("norm_url") == norm_u or e.get("file_url") == file_url:
                p = resolve_record_path(e, default_library_dir)
                if p.exists() and is_valid_downloaded_file(p):
                    return e, p
        return None

    def sync_with_disk(
        self,
        default_library_dir: Path,
        tasks: list[DownloadTask],
        find_task_fn,
    ) -> dict[str, int]:
        """Reconcile manifest records against disk and register pre-existing library books."""
        lib_dir = Path(default_library_dir).resolve()
        now = utc_now_iso()
        added = 0
        updated = 0
        missing = 0

        with self._lock:
            entries = self._read_raw_unlocked(default_library_dir=lib_dir)
            by_abs: dict[str, int] = {}
            for idx, e in enumerate(entries):
                rp = resolve_record_path(e, lib_dir)
                try:
                    key = _to_posix(rp.resolve()).lower()
                except OSError:
                    key = _to_posix(rp).lower()
                by_abs[key] = idx

                exists = rp.exists() and rp.is_file()
                st = e.get("status", "")
                if st == "downloaded" and not exists:
                    e["status"] = "missing"
                    e["updated_at"] = now
                    missing += 1
                    updated += 1
                elif st in ("missing", "deleted") and exists and is_valid_downloaded_file(rp):
                    e["status"] = "downloaded"
                    e["file_size"] = rp.stat().st_size
                    e["updated_at"] = now
                    updated += 1
                elif st == "downloaded" and exists and not e.get("file_size"):
                    try:
                        e["file_size"] = rp.stat().st_size
                        updated += 1
                    except OSError:
                        pass

            if lib_dir.exists():
                for dirpath, dirnames, filenames in os.walk(lib_dir):
                    dirnames[:] = [
                        d for d in dirnames
                        if not d.startswith(".") and d.lower() not in _SKIP_WALK_DIRS
                    ]
                    for fname in sorted(filenames):
                        p = Path(dirpath) / fname
                        if p.name.endswith(".part") or p.suffix.lower() not in _BOOK_EXTS:
                            continue
                        if not is_valid_downloaded_file(p):
                            continue
                        key = _to_posix(p.resolve()).lower()
                        if key in by_abs:
                            continue
                        matches = find_task_fn(p, tasks, lib_dir)
                        t_key = (
                            f"{matches[0][1].subject}|{matches[0][1].degree}|{matches[0][1].semester}"
                            if matches
                            else ""
                        )
                        rel_or_abs, abs_posix, base_posix = self.path_fields(p, lib_dir, base_dir=lib_dir)
                        try:
                            fsize = p.stat().st_size
                        except OSError:
                            fsize = 0
                        entries.append(
                            self._normalize_entry(
                                {
                                    "file_path": rel_or_abs,
                                    "abs_path": abs_posix,
                                    "base_dir": base_posix,
                                    "file_url": "",
                                    "source_page_url": "",
                                    "title": p.stem,
                                    "page_type": "local",
                                    "task_key": t_key,
                                    "file_size": fsize,
                                    "status": "downloaded",
                                    "downloaded_at": now,
                                    "updated_at": now,
                                },
                                default_library_dir=lib_dir,
                            )
                        )
                        by_abs[key] = len(entries) - 1
                        added += 1

            if added or updated:
                self._write_raw_unlocked(entries)

        return {"added": added, "updated": updated, "missing": missing, "total": len(entries)}
