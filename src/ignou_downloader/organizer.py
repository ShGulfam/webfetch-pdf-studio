"""Structured library layout, Programme Guide classifier, and local folder organizer."""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from .crawlers.base import infer_source_label, safe_name
from .downloader import is_valid_downloaded_file
from .models import DEFAULT_BOOK_EXTENSIONS, DownloadTask, TaskLocalStatus

_BOOK_EXTS = set(DEFAULT_BOOK_EXTENSIONS) | {".rar", ".7z"}
_TASK_SCAN_SKIP_DIRS = {"tmp", "latex", "__pycache__", "archive_merged", "deliverables"}
_SEMESTER_HELPER_DIRS = {"7_assignments", "8_qpapers", "latex", "tmp", "deliverables"}

# Known IGNOU course patterns -> (Degree, Semester, Subject Folder Name)
KNOWN_COURSE_RULES: list[tuple[re.Pattern[str], str, str, str]] = [
    (re.compile(r"(?<![0-9a-z])mcs[\-_ ]?0?61(?![0-9a-z])", re.I), "MSc DSA", "Semester 1", "1_061 Mathematical Foundations"),
    (re.compile(r"(?<![0-9a-z])mcs[\-_ ]?0?62(?![0-9a-z])", re.I), "MSc DSA", "Semester 1", "2_062 intro to Data Science"),
    (re.compile(r"(?<![0-9a-z])mcs[\-_ ]?0?63(?![0-9a-z])", re.I), "MSc DSA", "Semester 1", "3_063 Data Structures using Python"),
    (re.compile(r"(?<![0-9a-z])mcs[\-_ ]?207(?![0-9a-z])", re.I), "MSc DSA", "Semester 1", "4_207 DBMS"),
    (re.compile(r"(?<![0-9a-z])mcsl[\-_ ]?0?64(?![0-9a-z])", re.I), "MSc DSA", "Semester 1", "5_MCSL-064 Data Structures Using Python Lab"),
    (re.compile(r"(?<![0-9a-z])mcsl[\-_ ]?0?65(?![0-9a-z])", re.I), "MSc DSA", "Semester 1", "6_MCSL-065 Data Science Lab"),
    (re.compile(r"(?<![0-9a-z])mcs[\-_ ]?0?66(?![0-9a-z])", re.I), "MSc DSA", "Semester 2", "1_066 Mathematical Foundations 2"),
    (re.compile(r"(?<![0-9a-z])mcs[\-_ ]?0?67(?![0-9a-z])", re.I), "MSc DSA", "Semester 2", "2_067 Data Wrangling&Visualisation"),
    (re.compile(r"(?<![0-9a-z])mcs[\-_ ]?0?68(?![0-9a-z])", re.I), "MSc DSA", "Semester 2", "3_068 Predictive Data Analysis"),
    (re.compile(r"(?<![0-9a-z])mcs[\-_ ]?224(?![0-9a-z])", re.I), "MSc DSA", "Semester 2", "4_224 AI&ML"),
    (re.compile(r"(?<![0-9a-z])mcsl[\-_ ]?0?69(?![0-9a-z])", re.I), "MSc DSA", "Semester 2", "MCSL-069 Artificial Intelligence & Machine Learning Lab"),
    (re.compile(r"(?<![0-9a-z])mcsl[\-_ ]?0?70(?![0-9a-z])", re.I), "MSc DSA", "Semester 2", "MCSL-070 Data Analysis Lab"),
    (re.compile(r"(?<![0-9a-z])mcs[\-_ ]?0?71(?![0-9a-z])", re.I), "MSc DSA", "Semester 3", "1_071 Big Data Analytics"),
    (re.compile(r"(?<![0-9a-z])mcs[\-_ ]?0?72(?![0-9a-z])", re.I), "MSc DSA", "Semester 3", "2_072 Deep Learning"),
    (re.compile(r"(?<![0-9a-z])mcs[\-_ ]?0?73(?![0-9a-z])", re.I), "MSc DSA", "Semester 3", "3_073 Soft Computing"),
    (re.compile(r"(?<![0-9a-z])mcs[\-_ ]?0?74(?![0-9a-z])", re.I), "MSc DSA", "Semester 3", "4_074 Cloud Computing"),
    (re.compile(r"(?<![0-9a-z])mcsl[\-_ ]?0?75(?![0-9a-z])", re.I), "MSc DSA", "Semester 3", "5_MCSL-075 Big Data Analytics Lab"),
    (re.compile(r"(?<![0-9a-z])mcsl[\-_ ]?0?76(?![0-9a-z])", re.I), "MSc DSA", "Semester 3", "6_MCSL-076 Deep Learning Lab"),
    (re.compile(r"(?<![0-9a-z])mcs[\-_ ]?0?77(?![0-9a-z])", re.I), "MSc DSA", "Semester 4", "1_077 Natural Language Processing"),
    (re.compile(r"(?<![0-9a-z])mcs[\-_ ]?0?78(?![0-9a-z])", re.I), "MSc DSA", "Semester 4", "2_078 Data Security"),
    (re.compile(r"(?<![0-9a-z])mcsp[\-_ ]?0?79(?![0-9a-z])", re.I), "MSc DSA", "Semester 4", "3_MCSP-079 Project Work"),
    (re.compile(r"(?<![0-9a-z])mscdsa(?![0-9a-z])", re.I), "MSc DSA", "", ""),
    (re.compile(r"(?<![0-9a-z])bby[ce]?[tl][\-_ ]?1\d{2}(?![0-9a-z])", re.I), "BSc", "Botany", ""),
    (re.compile(r"(?<![0-9a-z])botany(?![0-9a-z])", re.I), "BSc", "Botany", ""),
]


def normalize_semester_label(semester: str) -> str:
    raw = (semester or "").strip()
    if not raw:
        return ""
    low = re.sub(r"\s+", " ", raw.lower().replace("_", " ").replace("-", " ")).strip()
    mapping = {
        "sem 1": "Semester 1",
        "sem i": "Semester 1",
        "semester 1": "Semester 1",
        "semester i": "Semester 1",
        "semester one": "Semester 1",
        "sem 2": "Semester 2",
        "sem ii": "Semester 2",
        "semester 2": "Semester 2",
        "semester ii": "Semester 2",
        "semester two": "Semester 2",
        "sem 3": "Semester 3",
        "sem iii": "Semester 3",
        "semester 3": "Semester 3",
        "semester iii": "Semester 3",
        "semester three": "Semester 3",
        "sem 4": "Semester 4",
        "sem iv": "Semester 4",
        "semester 4": "Semester 4",
        "semester iv": "Semester 4",
        "semester four": "Semester 4",
    }
    return mapping.get(low, safe_name(raw, max_len=50))


def build_task_target_dir(library_root: Path, task: DownloadTask) -> Path:
    """Build structured destination path:

    <root>/<Source>/<Degree>/<Semester>/<Subject>
    (uses task.output_dir if given, otherwise library_root; skips empty/redundant segments).
    """
    base_root = Path(task.output_dir.strip()).expanduser() if task.output_dir.strip() else Path(library_root)

    if task.source_label.strip().upper() == "IGNOU" or not task.url.strip():
        source = safe_name(task.source_label or "IGNOU", max_len=60)
    else:
        source = infer_source_label(task.url, task.source_label)

    parts: list[str] = []
    if source.upper() == "IGNOU":
        parts.append("IGNOU")
    else:
        parts.extend(["Other_Sites", source])

    if task.degree.strip():
        parts.append(safe_name(task.degree, max_len=60))
    sem = normalize_semester_label(task.semester)
    if sem:
        parts.append(sem)

    subj_raw = task.subject.strip()
    if subj_raw and subj_raw.lower() not in ("auto", "(auto)"):
        subj_norm_sem = normalize_semester_label(subj_raw)
        if not (sem and subj_norm_sem == sem):
            parts.append(safe_name(subj_raw, max_len=80))

    out = base_root
    for seg in parts:
        out = out / seg
    return out


def map_course_folder_name(raw_name: str, existing_parent: Path | None = None) -> str:
    """Map a crawled course title (e.g. 'MCS-067 ...') to canonical/existing local folder name."""
    cleaned = safe_name(raw_name, max_len=65)
    for pat, _deg, _sem, subj in KNOWN_COURSE_RULES:
        if subj and pat.search(raw_name):
            return subj

    if existing_parent is not None and existing_parent.exists():
        code_m = re.search(r"\b([a-z]{2,5}[\-_ ]?\d{2,4})\b", raw_name, re.I)
        if code_m:
            code_norm = re.sub(r"[\-_ ]+", "", code_m.group(1)).lower()
            for child in existing_parent.iterdir():
                if child.is_dir():
                    c_norm = re.sub(r"[\-_ ]+", "", child.name).lower()
                    if code_norm in c_norm:
                        return child.name
    return cleaned


def _is_ignored_task_subpath(path: Path, root: Path) -> bool:
    try:
        rel_parts = path.relative_to(root).parts[:-1]
    except ValueError:
        rel_parts = path.parts[:-1]
    return any(part.startswith(".") or part.lower() in _TASK_SCAN_SKIP_DIRS for part in rel_parts)


def inspect_task_local_status(
    library_root: Path,
    task: DownloadTask,
    manifest_entries: list[dict] | None = None,
) -> TaskLocalStatus:
    """Inspect disk folder + manifest to classify task as downloaded, pending, or needs_retry."""
    target_dir = build_task_target_dir(library_root, task)
    valid_files = 0
    partial_files = 0
    broken_files = 0

    if target_dir.exists():
        for dirpath, dirnames, filenames in os.walk(target_dir):
            dirnames[:] = [
                d for d in dirnames
                if not d.startswith(".") and d.lower() not in _TASK_SCAN_SKIP_DIRS
            ]
            for fname in filenames:
                p = Path(dirpath) / fname
                if p.name.endswith(".part"):
                    partial_files += 1
                    continue
                if p.suffix.lower() not in _BOOK_EXTS:
                    continue
                if is_valid_downloaded_file(p):
                    valid_files += 1
                else:
                    broken_files += 1

    deleted_files = 0
    if manifest_entries:
        base_root = Path(task.output_dir.strip()).expanduser() if task.output_dir.strip() else Path(library_root)
        try:
            target_resolved = target_dir.resolve()
        except OSError:
            target_resolved = target_dir
        for entry in manifest_entries:
            abs_raw = str(entry.get("abs_path") or "").strip()
            base_raw = str(entry.get("base_dir") or "").strip()
            raw_p = str(entry.get("file_path") or "").strip()
            if not (abs_raw or raw_p):
                continue
            if abs_raw:
                ep = Path(abs_raw)
            else:
                ep = Path(raw_p)
                if not ep.is_absolute():
                    ep = (Path(base_raw) if base_raw else base_root).resolve() / ep
            try:
                is_under = ep.resolve().is_relative_to(target_resolved)
            except OSError:
                is_under = str(ep).lower().startswith(str(target_resolved).lower())
            if not is_under:
                continue
            st_val = entry.get("status")
            if st_val in ("deleted", "missing") or (st_val == "downloaded" and not ep.exists()):
                deleted_files += 1

    retry_count = deleted_files + broken_files + partial_files
    has_url = bool(task.url.strip())

    if retry_count > 0:
        state = "needs_retry"
        summary = f"Needs Retry ({retry_count} missing/incomplete)"
    elif valid_files == 0:
        if has_url:
            state = "pending"
            summary = "Yet to Download (Empty)"
        else:
            state = "empty_no_url"
            summary = "Empty (Set URL)"
    else:
        state = "downloaded"
        summary = f"Downloaded ({valid_files} files)" if has_url else f"Downloaded ({valid_files}, No URL)"

    return TaskLocalStatus(
        target_dir=str(target_dir),
        valid_files=valid_files,
        partial_files=partial_files,
        broken_files=broken_files,
        deleted_files=deleted_files,
        state=state,
        summary=summary,
    )


def find_matching_tasks_for_path(
    file_path: Path,
    tasks: list[DownloadTask],
    library_root: Path,
) -> list[tuple[int, DownloadTask]]:
    """Find all tasks whose mapped target folder encloses file_path."""
    matches: list[tuple[int, DownloadTask]] = []
    try:
        resolved_file = Path(file_path).resolve()
    except OSError:
        resolved_file = Path(file_path)

    for idx, t in enumerate(tasks):
        t_dir = build_task_target_dir(library_root, t)
        try:
            resolved_dir = t_dir.resolve()
            if resolved_file.is_relative_to(resolved_dir):
                matches.append((idx, t))
        except (OSError, ValueError):
            pass
    return matches


def discover_library_subject_tasks(library_root: Path) -> list[DownloadTask]:
    """Scan structured library/IGNOU and library/Other_Sites folders into DownloadTask templates."""
    root = Path(library_root)
    discovered: list[DownloadTask] = []

    ignou_dir = root / "IGNOU"
    if ignou_dir.exists():
        for degree_dir in sorted(p for p in ignou_dir.iterdir() if p.is_dir()):
            degree_name = degree_dir.name
            for sub in sorted(p for p in degree_dir.iterdir() if p.is_dir()):
                sub_low = sub.name.lower()
                if sub_low.startswith("semester"):
                    for subj in sorted(p for p in sub.iterdir() if p.is_dir()):
                        if subj.name.lower() in _SEMESTER_HELPER_DIRS:
                            continue
                        discovered.append(
                            DownloadTask(
                                subject=subj.name,
                                url="",
                                source_label="IGNOU",
                                degree=degree_name,
                                semester=sub.name,
                                site_mode="egyankosh",
                            )
                        )
                else:
                    discovered.append(
                        DownloadTask(
                            subject=sub.name,
                            url="",
                            source_label="IGNOU",
                            degree=degree_name,
                            semester="",
                            site_mode="egyankosh",
                        )
                    )

    other_dir = root / "Other_Sites"
    if other_dir.exists():
        for site_dir in sorted(p for p in other_dir.iterdir() if p.is_dir()):
            for degree_dir in sorted(p for p in site_dir.iterdir() if p.is_dir()):
                for subj_or_sem in sorted(p for p in degree_dir.iterdir() if p.is_dir()):
                    if subj_or_sem.name.lower().startswith("semester"):
                        for subj in sorted(p for p in subj_or_sem.iterdir() if p.is_dir()):
                            discovered.append(
                                DownloadTask(
                                    subject=subj.name,
                                    url="",
                                    source_label=site_dir.name,
                                    degree=degree_dir.name,
                                    semester=subj_or_sem.name,
                                    site_mode="generic_site",
                                )
                            )
                    else:
                        discovered.append(
                            DownloadTask(
                                subject=subj_or_sem.name,
                                url="",
                                source_label=site_dir.name,
                                degree=degree_dir.name,
                                semester="",
                                site_mode="generic_site",
                            )
                        )
    return discovered


@dataclass
class OrganizeMove:
    src: Path
    dst: Path
    reason: str


def _extract_pdf_preview_text(path: Path, max_pages: int = 2) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        chunks = []
        for page in reader.pages[:max_pages]:
            chunks.append(page.extract_text() or "")
        return "\n".join(chunks)
    except Exception:
        return ""


def parse_programme_guide_codes(guide_path: Path | None) -> dict[str, tuple[str, str]]:
    """Extract course code -> (semester, title) hints from an IGNOU Programme Guide PDF."""
    if not guide_path or not guide_path.exists():
        return {}
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(guide_path))
        text = "\n".join((p.extract_text() or "") for p in reader.pages[:25])
    except Exception:
        return {}

    found: dict[str, tuple[str, str]] = {}
    current_sem = ""
    for line in text.splitlines():
        sem_m = re.search(r"\bsemester\s*(I|II|III|IV|1|2|3|4)\b", line, re.I)
        if sem_m:
            current_sem = normalize_semester_label(f"Semester {sem_m.group(1)}")
        code_m = re.search(r"\b([A-Z]{3,5}-\d{3})\b\s+([A-Za-z0-9 &,\-]{4,60})", line)
        if code_m:
            code = code_m.group(1).upper()
            title = safe_name(code_m.group(2).strip(), max_len=60)
            if code not in found:
                found[code] = (current_sem, title)
    return found


def classify_file_path(
    file_path: Path,
    src_root: Path,
    guide_map: dict[str, tuple[str, str]] | None = None,
    default_source: str = "IGNOU",
) -> tuple[Path, str]:
    """Infer structured relative destination path under library root for a file."""
    rel = file_path.relative_to(src_root)
    hay = f"{rel} {file_path.name}"

    for pat, degree, sem, subj in KNOWN_COURSE_RULES:
        if pat.search(hay):
            parts = [default_source, degree]
            if sem:
                parts.append(sem)
            if subj:
                parts.append(subj)
            else:
                # Keep original parent folder when rule only matches degree/subject group
                if len(rel.parts) > 1:
                    parts.append(safe_name(rel.parts[-2], max_len=75))
            return Path(*parts) / file_path.name, f"matched rule {pat.pattern}"

    if guide_map:
        preview = hay
        if file_path.suffix.lower() == ".pdf":
            preview = hay + " " + _extract_pdf_preview_text(file_path, max_pages=1)
        for code, (sem, title) in guide_map.items():
            if code in preview.upper():
                parts = [default_source, "MSc DSA"]
                if sem:
                    parts.append(sem)
                parts.append(f"{code} {title}")
                return Path(*parts) / file_path.name, f"matched guide code {code}"

    # Fallback: preserve existing relative folder structure under Uncategorized
    fallback = Path(default_source) / "General" / rel
    return fallback, "fallback (uncategorized)"


def plan_reorganization(
    src_dir: Path,
    library_root: Path,
    guide_pdf: Path | None = None,
    default_source: str = "IGNOU",
) -> list[OrganizeMove]:
    """Generate a dry-run reorganization move list from src_dir into structured library_root."""
    src_dir = Path(src_dir).resolve()
    library_root = Path(library_root).resolve()
    guide_map = parse_programme_guide_codes(guide_pdf)

    moves: list[OrganizeMove] = []
    for p in sorted(src_dir.rglob("*")):
        if not p.is_file():
            continue
        if p.name.endswith(".part"):
            continue
        rel_dst, reason = classify_file_path(p, src_dir, guide_map=guide_map, default_source=default_source)
        dst = library_root / rel_dst
        if dst.resolve() == p.resolve():
            continue
        moves.append(OrganizeMove(src=p, dst=dst, reason=reason))
    return moves


def apply_reorganization(moves: list[OrganizeMove], copy_only: bool = False) -> int:
    """Execute planned file moves/copies safely without overwriting distinct files."""
    count = 0
    for mv in moves:
        mv.dst.parent.mkdir(parents=True, exist_ok=True)
        target = mv.dst
        if target.exists():
            # Skip exact same size duplicate or avoid clobbering
            if target.stat().st_size == mv.src.stat().st_size:
                if not copy_only:
                    mv.src.unlink()
                count += 1
                continue
            target = target.with_name(f"{target.stem}_dup{target.suffix}")
        if copy_only:
            shutil.copy2(str(mv.src), str(target))
        else:
            shutil.move(str(mv.src), str(target))
        count += 1
    return count


def summarize_library(library_root: Path) -> list[dict[str, str | int | float]]:
    """Summarize the structured library by Source -> Degree -> Semester/Subject."""
    root = Path(library_root)
    if not root.exists():
        return []
    rows: list[dict[str, str | int | float]] = []
    for source_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for degree_dir in sorted(p for p in source_dir.iterdir() if p.is_dir()):
            subdirs = [p for p in degree_dir.iterdir() if p.is_dir()]
            if not subdirs:
                files = [f for f in degree_dir.rglob("*") if f.is_file()]
                size_mb = sum(f.stat().st_size for f in files) / (1024 * 1024)
                rows.append({
                    "source": source_dir.name,
                    "degree": degree_dir.name,
                    "section": "-",
                    "files": len(files),
                    "size_mb": round(size_mb, 2),
                    "path": str(degree_dir),
                })
                continue
            for sec in sorted(subdirs):
                files = [f for f in sec.rglob("*") if f.is_file()]
                size_mb = sum(f.stat().st_size for f in files) / (1024 * 1024)
                rows.append({
                    "source": source_dir.name,
                    "degree": degree_dir.name,
                    "section": sec.name,
                    "files": len(files),
                    "size_mb": round(size_mb, 2),
                    "path": str(sec),
                })
    return rows
