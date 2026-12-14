"""Professional semester & study packet PDF bundler with Front Cover/TOC, Back A-Z Index, and per-page navigation."""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

import pymupdf

from .crawlers.base import is_hindi_text
from .pdf_tools import natural_sort_key

ProgressStepCb = Callable[[int, int, str], None] | None

_SKIP_SCAN_DIRS = {"tmp", "latex", "__pycache__", "archive_merged", "7_assignments", "8_qpapers", ".git", ".venv", "deliverables"}
_SKIP_OUTPUT_MARKERS = ("_with_toc", "_indexed", "_bundle_", "_compressed")


def _is_study_note_pdf(filename: str) -> bool:
    """Identify generated study notes / question bank PDFs vs official IGNOU source PDFs."""
    low = filename.lower()
    return (
        low.startswith("notes_")
        or low.endswith("_notes.pdf")
        or "_question_bank" in low
        or "_study_notes" in low
    )

_BOILERPLATE_TOPICS = {
    "introduction",
    "objectives",
    "expected learning outcomes",
    "learning outcomes",
    "summary",
    "summery",
    "answers",
    "solutions",
    "solutions/answers",
    "answers/solutions",
    "references",
    "further readings",
    "references/further readings",
    "references / further readings",
    "check your progress",
    "terminal questions",
    "structure",
    "course introduction",
    "block introduction",
    "key words",
    "keywords",
    "glossary",
    "contents",
    "table of contents",
    "index",
}

_PRESERVE_ACRONYMS = {
    "AI", "ML", "NLP", "SQL", "R", "PCA", "SVM", "KNN", "DBSCAN", "ROC", "AUC",
    "API", "PDF", "ANOVA", "OLAP", "OLTP", "ETL", "EDA", "DBMS", "DFS", "BFS",
    "CPU", "GPU", "URL", "HTTP", "HTTPS", "JSON", "XML", "CSV", "HTML", "CSS",
    "OOP", "BST", "AVL", "DAG", "RNN", "CNN", "LSTM", "GAN", "LLM", "RAG",
    "IGNOU", "MSCDSA", "MCS", "MCSL", "MCSP", "BBYCT", "BBYCL", "IT", "OS",
    "AP", "GP", "HP", "SD", "IQR", "MSE", "RMSE", "MAE", "MLE", "MAP",
}

# Colors (RGB 0..1)
_COL_NAVY = (0.059, 0.090, 0.165)
_COL_ACCENT = (0.114, 0.306, 0.847)
_COL_ACCENT_LIGHT = (0.933, 0.961, 1.0)
_COL_ACCENT_BORDER = (0.576, 0.773, 0.992)
_COL_SURFACE = (0.945, 0.961, 0.976)
_COL_BORDER = (0.82, 0.86, 0.91)
_COL_TEXT = (0.08, 0.11, 0.18)
_COL_MUTED = (0.36, 0.42, 0.50)
_COL_WHITE = (1.0, 1.0, 1.0)


@dataclass
class BundleFile:
    path: Path
    course: str
    block: str
    unit: str
    is_lab: bool
    display_name: str
    page_count: int = 0


@dataclass
class ExtractedSection:
    title: str
    clean_topic: str
    level: int            # 3 = unit/section, 4 = subsection
    rel_page: int         # 0-based inside source file
    indexable: bool = True


@dataclass
class BundleResult:
    output_path: Path
    total_pages: int
    content_pages: int
    front_pages: int
    back_pages: int
    file_count: int
    course_count: int
    toc_entries: int
    index_entries: int
    link_count: int
    orig_bytes: int
    final_bytes: int
    reduction_pct: float


def _clean_course_label(raw: str) -> str:
    s = raw.strip()
    m = re.match(r"^\d+_(\d{3})\s+(.+)$", s)
    if m:
        return f"MCS-{m.group(1)} · {m.group(2).strip()}"
    m2 = re.match(r"^(MCSL?-\d{3})\s+(.+)$", s, re.I)
    if m2:
        return f"{m2.group(1).upper()} · {m2.group(2).strip()}"
    return s


def _smart_title_case(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", text).strip(" :-–—.")
    if not cleaned:
        return ""
    # Only title-case if text is mostly uppercase (>65% uppercase letters)
    letters = [c for c in cleaned if c.isalpha()]
    if letters and sum(1 for c in letters if c.isupper()) / len(letters) < 0.65:
        return cleaned

    out_words: list[str] = []
    small_words = {"and", "or", "of", "the", "in", "on", "to", "for", "with", "by", "from", "using", "a", "an", "as"}
    for i, w in enumerate(cleaned.split(" ")):
        bare = re.sub(r"[^A-Za-z0-9]", "", w).upper()
        if bare in _PRESERVE_ACRONYMS:
            out_words.append(w.upper())
        elif i > 0 and w.lower() in small_words:
            out_words.append(w.lower())
        else:
            out_words.append(w.capitalize())
    return " ".join(out_words)


def _strip_leading_section_num(title: str) -> str:
    s = re.sub(r"^(?:unit|block|chapter|section|session|experiment)\s*\d+\s*[:\-–.]?\s*", "", title, flags=re.I)
    s = re.sub(r"^\d+(?:\.\d+)*\s*[:\-–.]?\s*", "", s)
    return s.strip()


def _is_boilerplate_topic(topic: str) -> bool:
    low = re.sub(r"\s+", " ", topic.lower()).strip(" .:-–")
    if not low or len(low) < 3:
        return True
    if low in _BOILERPLATE_TOPICS:
        return True
    if any(low.startswith(b + " ") for b in ("solutions/answers to", "answers to check", "references/", "further reading")):
        return True
    if re.match(r"^(?:unit|block)[\s\-]*\d+$", low):
        return True
    return False


def _infer_hierarchy(pdf_path: Path, base_root: Path | None = None) -> tuple[str, str, str, bool]:
    """Infer (course, block, unit, is_lab) cleanly from a PDF path."""
    p = Path(pdf_path)
    parts = list(p.relative_to(base_root).parts) if (base_root and p.is_relative_to(base_root)) else list(p.parts[-4:])
    # Remove filename from parts
    dir_parts = [seg for seg in parts[:-1] if seg and seg.lower() not in ("dspace jspui",)]
    fname_stem = p.stem

    course = ""
    block = ""
    unit = ""

    for seg in dir_parts:
        low = seg.lower()
        if re.match(r"^block[\s\-_]*\d*", low):
            block = seg
        elif re.match(r"^unit[\s\-_]*\d*", low):
            unit = seg
        elif low not in ("ignou", "other_sites", "msc dsa", "bsc") and not low.startswith("semester"):
            course = _clean_course_label(seg)

    if not course:
        course = _clean_course_label(p.parent.name if p.parent.name else fname_stem)
    if not block and re.match(r"^block[\s\-_]*\d*", fname_stem, re.I):
        block = fname_stem
    if not unit and re.match(r"^unit[\s\-_]*\d*", fname_stem, re.I):
        unit = fname_stem

    hay = f"{course} {block} {unit} {fname_stem}".lower()
    is_lab = bool(re.search(r"\bmcsl[\-_ ]?\d+|\blab\b|\bpractical", hay))
    return course, block, unit, is_lab


def discover_bundle_files(
    inputs: list[Path | str],
    *,
    base_root: Path | None = None,
    include_theory: bool = True,
    include_labs: bool = True,
    exclude_hindi: bool = False,
    include_notes: bool = True,
) -> list[BundleFile]:
    """Discover, filter, and naturally order PDFs into Course -> Block -> Unit hierarchy."""
    raw_pdfs: list[Path] = []
    seen_resolved: set[str] = set()

    for raw in inputs:
        p = Path(raw)
        if not p.exists():
            continue
        if p.is_dir():
            for dirpath, dirnames, filenames in os.walk(p):
                dirnames[:] = sorted(
                    [d for d in dirnames if not d.startswith(".") and d.lower() not in _SKIP_SCAN_DIRS],
                    key=natural_sort_key,
                )
                for fname in sorted(filenames, key=natural_sort_key):
                    if not fname.lower().endswith(".pdf"):
                        continue
                    low_name = fname.lower()
                    if any(mk in low_name for mk in _SKIP_OUTPUT_MARKERS):
                        continue
                    fp = Path(dirpath) / fname
                    rk = str(fp.resolve()).lower()
                    if rk not in seen_resolved:
                        seen_resolved.add(rk)
                        raw_pdfs.append(fp)
        elif p.is_file() and p.suffix.lower() == ".pdf":
            rk = str(p.resolve()).lower()
            if rk not in seen_resolved:
                seen_resolved.add(rk)
                raw_pdfs.append(p)

    # Sort raw paths naturally before building BundleFiles
    if base_root is None and len(inputs) == 1 and Path(inputs[0]).is_dir():
        base_root = Path(inputs[0])

    items: list[BundleFile] = []
    for fp in raw_pdfs:
        if exclude_hindi and (is_hindi_text(fp.name) or is_hindi_text(str(fp.parent))):
            continue
        if not include_notes and _is_study_note_pdf(fp.name):
            continue
        course, block, unit, is_lab = _infer_hierarchy(fp, base_root=base_root)
        if is_lab and not include_labs:
            continue
        if not is_lab and not include_theory:
            continue
        display = unit or block or fp.stem
        if unit and block:
            display = f"{unit}"
        items.append(
            BundleFile(
                path=fp,
                course=course,
                block=block,
                unit=unit,
                is_lab=is_lab,
                display_name=display,
            )
        )

    items.sort(
        key=lambda bf: (
            1 if bf.is_lab else 0,
            natural_sort_key(bf.course),
            natural_sort_key(bf.block),
            natural_sort_key(bf.unit or bf.path.stem),
            natural_sort_key(bf.path.name),
        )
    )
    return items


def extract_pdf_sections(doc: pymupdf.Document, fallback_label: str = "") -> list[ExtractedSection]:
    """Extract clean unit/section headings from PDF outlines or IGNOU-style page text."""
    sections: list[ExtractedSection] = []
    outline = doc.get_toc(simple=True)
    if outline:
        seen_titles: set[tuple[str, int]] = set()
        for lvl, title, page_1 in outline:
            clean_t = _smart_title_case(title)
            if not clean_t:
                continue
            p0 = max(0, min(len(doc) - 1, int(page_1) - 1))
            key = (clean_t.lower(), p0)
            if key in seen_titles:
                continue
            seen_titles.add(key)
            topic = _smart_title_case(_strip_leading_section_num(clean_t)) or clean_t
            sections.append(
                ExtractedSection(
                    title=clean_t,
                    clean_topic=topic,
                    level=3 if lvl <= 2 else 4,
                    rel_page=p0,
                    indexable=not _is_boilerplate_topic(topic),
                )
            )
        return sections

    # Text-based structural heading extraction (handles multi-line IGNOU Unit & Section headers)
    seen_headings: set[str] = set()
    for pno in range(len(doc)):
        txt = doc[pno].get_text("text")
        if not txt.strip():
            continue
        raw_lines = [re.sub(r"\s+", " ", ln).strip() for ln in txt.splitlines() if ln.strip()]
        sec_lines = [ln for ln in raw_lines if re.match(r"^\d+\.\d+\s+[A-Za-z]", ln) and len(ln) < 90]
        unit_lines = [ln for ln in raw_lines if re.match(r"^UNIT\s+\d+\b", ln, re.I) and len(ln) < 90]

        is_structure_toc = len(sec_lines) >= 4 or ("structure" in txt.lower()[:320] and len(sec_lines) >= 2)
        is_block_overview = len(unit_lines) >= 2

        idx = 0
        while idx < len(raw_lines):
            line = raw_lines[idx]
            matched_unit = re.match(r"^(UNIT\s+\d+(?:\s*[:\-–]?\s*[A-Za-z0-9 ,\-&:()/]+)?)$", line, re.I)
            matched_sec = re.match(r"^(\d+\.\d+\s+[A-Z][A-Za-z0-9 ,\-&:()/]+)$", line)
            matched_lab = re.match(r"^((?:SESSION|EXPERIMENT|SECTION|CHAPTER|PART)\s+\d+(?:\s*[:\-–]?\s*[A-Za-z0-9 ,\-&:()/]+)?)$", line, re.I)

            cand = None
            lvl = 4
            if matched_unit and not is_block_overview and len(line) < 90:
                cand = line
                lvl = 3
            elif matched_sec and not is_structure_toc and len(line) < 90:
                cand = line
                lvl = 4
            elif matched_lab and not is_structure_toc and len(line) < 90:
                cand = line
                lvl = 3

            if cand:
                # Join trailing continuation line if heading ended mid-phrase (e.g. "... AND" / "... OF")
                if (
                    idx + 1 < len(raw_lines)
                    and re.search(r"\b(?:AND|OR|OF|THE|IN|ON|FOR|TO|USING|WITH)$", cand, re.I)
                    and len(raw_lines[idx + 1]) < 60
                    and not re.match(r"^\d+\.\d+\b|^UNIT\s+\d+", raw_lines[idx + 1], re.I)
                ):
                    cand = f"{cand} {raw_lines[idx + 1]}"
                    idx += 1

                pretty = _smart_title_case(cand)
                norm_k = re.sub(r"[^a-z0-9]+", "", pretty.lower())
                if norm_k and norm_k not in seen_headings:
                    seen_headings.add(norm_k)
                    topic = _smart_title_case(_strip_leading_section_num(pretty)) or pretty
                    is_boiler = _is_boilerplate_topic(topic)
                    if lvl >= 4 and is_boiler:
                        idx += 1
                        continue
                    sections.append(
                        ExtractedSection(
                            title=pretty,
                            clean_topic=topic,
                            level=lvl,
                            rel_page=pno,
                            indexable=not is_boiler,
                        )
                    )
            idx += 1

    return sections


def _truncate_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max(10, max_chars - 1)].rstrip() + "…"


def _draw_pill(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    label: str,
    *,
    target_page: int | None = None,
    links_out: list[tuple[int, pymupdf.Rect, int]] | None = None,
    fill: tuple[float, float, float] = _COL_ACCENT_LIGHT,
    border: tuple[float, float, float] = _COL_ACCENT_BORDER,
    text_color: tuple[float, float, float] = _COL_ACCENT,
    fontsize: float = 8.0,
    bold: bool = True,
) -> int:
    """Draw a bordered navigation pill and queue an internal GOTO link. Returns 1 if queued else 0."""
    shape = page.new_shape()
    shape.draw_rect(rect)
    shape.finish(color=border, fill=fill, width=0.6)
    shape.commit()

    font = "helv" if not bold else "hebo"
    tw = pymupdf.get_text_length(label, fontname=font, fontsize=fontsize)
    tx = rect.x0 + max(3.0, (rect.width - tw) / 2.0)
    ty = rect.y0 + (rect.height + fontsize * 0.72) / 2.0
    page.insert_text(
        pymupdf.Point(tx, ty),
        label,
        fontname=font,
        fontsize=fontsize,
        color=text_color,
    )
    if target_page is not None and links_out is not None:
        links_out.append((page.number, rect, int(target_page)))
        return 1
    return 0


def _draw_page_nav_bar(
    page: pymupdf.Page,
    *,
    cover_page: int | None,
    toc_page: int | None,
    index_page: int | None,
    prev_sec_page: int | None,
    next_sec_page: int | None,
    context_label: str,
    page_num_1: int,
    total_pages: int,
    links_out: list[tuple[int, pymupdf.Rect, int]] | None = None,
) -> int:
    """Stamp a compact, non-overlapping interactive navigation strip into the top margin."""
    r = page.rect
    scale = max(0.78, min(1.8, r.width / 595.0))
    y0 = r.y0 + 5.0 * scale
    h = 15.0 * scale
    y1 = y0 + h
    fs = 7.4 * scale
    x = r.x0 + 16.0 * scale
    links = 0

    bg_rect = pymupdf.Rect(r.x0 + 10.0 * scale, y0 - 1.5 * scale, r.x1 - 10.0 * scale, y1 + 1.5 * scale)
    shape = page.new_shape()
    shape.draw_rect(bg_rect)
    shape.finish(color=(0.88, 0.91, 0.96), fill=(0.975, 0.985, 1.0), width=0.4)
    shape.commit()

    def add_btn(lbl: str, target: int | None, w_pt: float) -> None:
        nonlocal x, links
        w = w_pt * scale
        rect = pymupdf.Rect(x, y0, x + w, y1)
        enabled = target is not None
        links += _draw_pill(
            page,
            rect,
            lbl,
            target_page=target,
            links_out=links_out,
            fill=_COL_ACCENT_LIGHT if enabled else _COL_SURFACE,
            border=_COL_ACCENT_BORDER if enabled else _COL_BORDER,
            text_color=_COL_ACCENT if enabled else _COL_MUTED,
            fontsize=fs,
            bold=True,
        )
        x += w + 4.0 * scale

    if cover_page is not None:
        add_btn("Cover", cover_page, 40.0)
    if toc_page is not None:
        add_btn("TOC", toc_page, 34.0)
    if index_page is not None:
        add_btn("A-Z Index", index_page, 54.0)
    if prev_sec_page is not None or next_sec_page is not None:
        add_btn("< Prev", prev_sec_page, 42.0)
        add_btn("Next >", next_sec_page, 42.0)

    right_lbl = f"{_truncate_text(context_label, 38)}  |  p. {page_num_1} / {total_pages}"
    tw = pymupdf.get_text_length(right_lbl, fontname="helv", fontsize=fs)
    rx = max(x + 6.0 * scale, r.x1 - 16.0 * scale - tw)
    page.insert_text(
        pymupdf.Point(rx, y0 + (h + fs * 0.72) / 2.0),
        right_lbl,
        fontname="helv",
        fontsize=fs,
        color=_COL_MUTED,
    )
    return links


def _render_cover_pages(
    doc: pymupdf.Document,
    *,
    title: str,
    subtitle: str,
    course_rows: list[dict],
    total_files: int,
    total_content_pages: int,
    total_pages: int,
    total_topics: int,
    toc_start: int,
    index_start: int | None,
    links_out: list[tuple[int, pymupdf.Rect, int]] | None = None,
) -> tuple[int, int]:
    """Render Front Master Cover & Course Quick-Jump Table. Returns (pages_added, links_queued)."""
    w, h = 595.0, 842.0
    pages_added = 0
    links = 0

    def new_cover_page(cont: bool = False) -> tuple[pymupdf.Page, float]:
        nonlocal pages_added
        pg = doc.new_page(width=w, height=h)
        pages_added += 1
        if not cont:
            sh = pg.new_shape()
            sh.draw_rect(pymupdf.Rect(0, 0, w, 128))
            sh.finish(color=_COL_NAVY, fill=_COL_NAVY)
            sh.commit()

            pg.insert_text(pymupdf.Point(36, 44), _truncate_text(title, 54), fontname="hebo", fontsize=19, color=_COL_WHITE)
            pg.insert_text(pymupdf.Point(36, 68), _truncate_text(subtitle, 78), fontname="helv", fontsize=10, color=(0.78, 0.85, 0.96))
            pg.insert_text(
                pymupdf.Point(36, 92),
                f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')}  |  Interactive Master Cover, Front TOC, Back A-Z Index & Page Navigation",
                fontname="helv",
                fontsize=8.2,
                color=(0.64, 0.74, 0.88),
            )

            cards = [
                ("Courses", str(len(course_rows))),
                ("Blocks / Files", str(total_files)),
                ("Total Pages", str(total_pages)),
                ("A-Z Topics", str(total_topics)),
            ]
            cx = 36.0
            cw = (w - 72.0 - 24.0) / 4.0
            for lbl, val in cards:
                r = pymupdf.Rect(cx, 142, cx + cw, 190)
                s2 = pg.new_shape()
                s2.draw_rect(r)
                s2.finish(color=_COL_BORDER, fill=_COL_SURFACE, width=0.6)
                s2.commit()
                pg.insert_text(pymupdf.Point(cx + 10, 160), lbl.upper(), fontname="hebo", fontsize=7.2, color=_COL_MUTED)
                pg.insert_text(pymupdf.Point(cx + 10, 180), val, fontname="hebo", fontsize=14, color=_COL_NAVY)
                cx += cw + 8.0

            nonlocal links
            links += _draw_pill(pg, pymupdf.Rect(36, 204, 224, 226), f"Full Table of Contents (p. {toc_start + 1}) ->", target_page=toc_start, links_out=links_out, fontsize=8.6)
            if index_start is not None:
                links += _draw_pill(pg, pymupdf.Rect(234, 204, 434, 226), f"Alphabetical A-Z Index (p. {index_start + 1}) ->", target_page=index_start, links_out=links_out, fontsize=8.6)

            pg.insert_text(pymupdf.Point(36, 254), "COURSE & SUBJECT MASTER QUICK-JUMP", fontname="hebo", fontsize=10.5, color=_COL_NAVY)
            sh2 = pg.new_shape()
            sh2.draw_rect(pymupdf.Rect(36, 262, w - 36, 282))
            sh2.finish(color=_COL_NAVY, fill=_COL_NAVY)
            sh2.commit()
            pg.insert_text(pymupdf.Point(44, 275), "COURSE / SUBJECT (CLICK TO OPEN)", fontname="hebo", fontsize=8, color=_COL_WHITE)
            pg.insert_text(pymupdf.Point(378, 275), "FILES", fontname="hebo", fontsize=8, color=_COL_WHITE)
            pg.insert_text(pymupdf.Point(430, 275), "TYPE", fontname="hebo", fontsize=8, color=_COL_WHITE)
            pg.insert_text(pymupdf.Point(482, 275), "PAGES", fontname="hebo", fontsize=8, color=_COL_WHITE)
            return pg, 290.0

        pg.insert_text(pymupdf.Point(36, 42), f"{_truncate_text(title, 52)} — Courses (cont.)", fontname="hebo", fontsize=12, color=_COL_NAVY)
        return pg, 64.0

    pg, y = new_cover_page(False)
    for idx, crow in enumerate(course_rows):
        if y > h - 55:
            pg, y = new_cover_page(True)
        row_rect = pymupdf.Rect(36, y, w - 36, y + 26)
        fill = _COL_WHITE if idx % 2 == 0 else (0.98, 0.99, 1.0)
        sh = pg.new_shape()
        sh.draw_rect(row_rect)
        sh.finish(color=_COL_BORDER, fill=fill, width=0.4)
        sh.commit()

        pg.insert_text(pymupdf.Point(44, y + 17), _truncate_text(crow["course"], 52), fontname="hebo", fontsize=9.2, color=_COL_ACCENT)
        pg.insert_text(pymupdf.Point(385, y + 17), str(crow["files"]), fontname="helv", fontsize=8.8, color=_COL_TEXT)
        pg.insert_text(pymupdf.Point(430, y + 17), "Lab" if crow["is_lab"] else "Theory", fontname="helv", fontsize=8.5, color=_COL_MUTED)
        p_range = f"pp. {crow['start_page'] + 1}-{crow['end_page'] + 1}"
        pg.insert_text(pymupdf.Point(482, y + 17), p_range, fontname="hebo", fontsize=8.5, color=_COL_ACCENT)

        if links_out is not None:
            links_out.append((pg.number, row_rect, int(crow["start_page"])))
            links += 1
        y += 28.0

    pg.insert_text(
        pymupdf.Point(36, h - 26),
        f"Click any row above to jump straight to that course  |  Content pages: {total_content_pages}",
        fontname="helv",
        fontsize=8,
        color=_COL_MUTED,
    )
    return pages_added, links


def _render_toc_pages(
    doc: pymupdf.Document,
    *,
    title: str,
    toc_rows: list[dict],
    cover_page: int | None,
    toc_start: int,
    index_start: int | None,
    links_out: list[tuple[int, pymupdf.Rect, int]] | None = None,
) -> tuple[int, int]:
    """Render hierarchical clickable Front Table of Contents. Returns (pages_added, links_queued)."""
    w, h = 595.0, 842.0
    pages_added = 0
    links = 0

    def new_toc_page(page_idx: int) -> tuple[pymupdf.Page, float]:
        nonlocal pages_added, links
        pg = doc.new_page(width=w, height=h)
        pages_added += 1

        sh = pg.new_shape()
        sh.draw_rect(pymupdf.Rect(36, 28, w - 36, 56))
        sh.finish(color=_COL_NAVY, fill=_COL_NAVY)
        sh.commit()
        pg.insert_text(pymupdf.Point(46, 46), f"TABLE OF CONTENTS — {_truncate_text(title, 48)}", fontname="hebo", fontsize=10.5, color=_COL_WHITE)

        x_btn = 36.0
        if cover_page is not None:
            links += _draw_pill(pg, pymupdf.Rect(x_btn, 62, x_btn + 72, 78), "Cover", target_page=cover_page, links_out=links_out, fontsize=7.8)
            x_btn += 78.0
        if index_start is not None:
            links += _draw_pill(pg, pymupdf.Rect(x_btn, 62, x_btn + 90, 78), "A-Z Index", target_page=index_start, links_out=links_out, fontsize=7.8)
        pg.insert_text(pymupdf.Point(w - 115, 73), f"TOC Page {page_idx}", fontname="helv", fontsize=8, color=_COL_MUTED)

        line_sh = pg.new_shape()
        line_sh.draw_line(pymupdf.Point(36, 84), pymupdf.Point(w - 36, 84))
        line_sh.finish(color=_COL_BORDER, width=0.8)
        line_sh.commit()
        return pg, 94.0

    pg, y = new_toc_page(1)
    for item in toc_rows:
        lvl = item["level"]
        row_h = 20.0 if lvl == 1 else (16.5 if lvl == 2 else 14.2)
        if y + row_h > h - 34:
            pg, y = new_toc_page(pages_added + 1)

        target_p = int(item["page"])
        p_label = f"p. {target_p + 1}"

        if lvl == 1:
            box = pymupdf.Rect(36, y, w - 36, y + row_h - 2)
            sh = pg.new_shape()
            sh.draw_rect(box)
            sh.finish(color=_COL_ACCENT_BORDER, fill=_COL_SURFACE, width=0.5)
            sh.commit()
            pg.insert_text(pymupdf.Point(42, y + 13), _truncate_text(item["label"], 64), fontname="hebo", fontsize=9.5, color=_COL_NAVY)
            pg.insert_text(pymupdf.Point(w - 78, y + 13), p_label, fontname="hebo", fontsize=8.5, color=_COL_ACCENT)
            if links_out is not None:
                links_out.append((pg.number, box, target_p))
                links += 1
        else:
            indent = 42.0 if lvl == 2 else (56.0 if lvl == 3 else 70.0)
            fs = 8.8 if lvl == 2 else (8.3 if lvl == 3 else 7.8)
            font = "hebo" if lvl == 2 else "helv"
            col = _COL_ACCENT if lvl <= 3 else _COL_TEXT
            max_ch = 68 if lvl == 2 else (64 if lvl == 3 else 60)

            pg.insert_text(pymupdf.Point(indent, y + 10.5), _truncate_text(item["label"], max_ch), fontname=font, fontsize=fs, color=col)
            pg.insert_text(pymupdf.Point(w - 76, y + 10.5), p_label, fontname="hebo", fontsize=7.8, color=_COL_ACCENT)
            hit_rect = pymupdf.Rect(indent - 2, y, w - 36, y + row_h - 1)
            if links_out is not None:
                links_out.append((pg.number, hit_rect, target_p))
                links += 1

        y += row_h

    return pages_added, links


def _render_back_index_pages(
    doc: pymupdf.Document,
    *,
    title: str,
    grouped_topics: list[tuple[str, list[dict]]],
    cover_page: int | None,
    toc_start: int | None,
    index_start: int,
    letter_page_map: dict[str, int] | None = None,
    links_out: list[tuple[int, pymupdf.Rect, int]] | None = None,
) -> tuple[int, int, dict[str, int]]:
    """Render Back Matter Alphabetical A-Z Index in crisp 2-column layout with clickable A-Z jump strip."""
    w, h = 595.0, 842.0
    pages_added = 0
    links = 0
    computed_letter_pages: dict[str, int] = {}
    col_w = 252.0
    col_xs = [36.0, 306.0]

    def new_idx_page(page_idx: int) -> tuple[pymupdf.Page, int, float]:
        nonlocal pages_added, links
        pg = doc.new_page(width=w, height=h)
        pages_added += 1

        sh = pg.new_shape()
        sh.draw_rect(pymupdf.Rect(36, 26, w - 36, 52))
        sh.finish(color=_COL_NAVY, fill=_COL_NAVY)
        sh.commit()
        pg.insert_text(pymupdf.Point(46, 43), f"ALPHABETICAL A-Z TOPIC INDEX — {_truncate_text(title, 42)}", fontname="hebo", fontsize=10, color=_COL_WHITE)

        x_btn = 36.0
        if cover_page is not None:
            links += _draw_pill(pg, pymupdf.Rect(x_btn, 57, x_btn + 66, 72), "Cover", target_page=cover_page, links_out=links_out, fontsize=7.5)
            x_btn += 72.0
        if toc_start is not None:
            links += _draw_pill(pg, pymupdf.Rect(x_btn, 57, x_btn + 76, 72), "Master TOC", target_page=toc_start, links_out=links_out, fontsize=7.5)
        pg.insert_text(pymupdf.Point(w - 115, 67), f"Index Page {page_idx}", fontname="helv", fontsize=7.8, color=_COL_MUTED)

        lx = 36.0
        lw = (w - 72.0) / 26.0
        for ch_ord in range(ord("A"), ord("Z") + 1):
            ch = chr(ch_ord)
            target_l = (letter_page_map or {}).get(ch)
            lr = pymupdf.Rect(lx, 77, lx + lw - 1.2, 92)
            links += _draw_pill(
                pg,
                lr,
                ch,
                target_page=target_l,
                links_out=links_out,
                fill=_COL_ACCENT_LIGHT if target_l is not None else _COL_SURFACE,
                border=_COL_ACCENT_BORDER if target_l is not None else _COL_BORDER,
                text_color=_COL_ACCENT if target_l is not None else _COL_MUTED,
                fontsize=7.0,
                bold=True,
            )
            lx += lw

        return pg, 0, 104.0

    pg, col_idx, y = new_idx_page(1)
    y_limit = h - 32.0

    def advance_slot(needed_h: float) -> None:
        nonlocal pg, col_idx, y
        if y + needed_h <= y_limit:
            return
        if col_idx == 0:
            col_idx = 1
            y = 104.0
        else:
            pg, col_idx, y = new_idx_page(pages_added + 1)

    for letter, items in grouped_topics:
        advance_slot(30.0)
        if letter not in computed_letter_pages:
            computed_letter_pages[letter] = index_start + (pages_added - 1)

        cx = col_xs[col_idx]
        hdr_rect = pymupdf.Rect(cx, y, cx + col_w, y + 15)
        sh = pg.new_shape()
        sh.draw_rect(hdr_rect)
        sh.finish(color=_COL_ACCENT_BORDER, fill=_COL_SURFACE, width=0.5)
        sh.commit()
        pg.insert_text(pymupdf.Point(cx + 6, y + 11.2), letter, fontname="hebo", fontsize=9.5, color=_COL_NAVY)
        y += 18.0

        for item in items:
            advance_slot(14.0)
            cx = col_xs[col_idx]
            topic_str = _truncate_text(item["topic"], 36)
            pages_list: list[int] = item["pages"][:3]
            pg.insert_text(pymupdf.Point(cx + 2, y + 9.5), topic_str, fontname="helv", fontsize=7.6, color=_COL_TEXT)

            px_right = cx + col_w
            for p0 in reversed(pages_list):
                plbl = f"{p0 + 1}"
                pw = max(20.0, pymupdf.get_text_length(plbl, fontname="hebo", fontsize=7.0) + 7.0)
                prect = pymupdf.Rect(px_right - pw, y + 0.5, px_right, y + 11.5)
                links += _draw_pill(pg, prect, plbl, target_page=p0, links_out=links_out, fontsize=6.8)
                px_right -= pw + 2.5

            trect = pymupdf.Rect(cx, y, px_right - 2, y + 12.0)
            if links_out is not None:
                links_out.append((pg.number, trect, int(pages_list[0])))
                links += 1
            y += 13.0

        y += 4.0

    return pages_added, links, computed_letter_pages


def _rasterize_content_page(src_page: pymupdf.Page, dst_doc: pymupdf.Document, dpi: int = 130, quality: int = 60, grayscale: bool = False) -> None:
    """Render a source page to JPEG-backed PDF page (compact fallback for heavy scanned manuals)."""
    import io
    from PIL import Image

    zoom = max(60, dpi) / 72.0
    mat = pymupdf.Matrix(zoom, zoom)
    cs = pymupdf.csGRAY if grayscale else pymupdf.csRGB
    pix = src_page.get_pixmap(matrix=mat, colorspace=cs, alpha=False)
    img = Image.frombytes("L" if grayscale else "RGB", (pix.width, pix.height), pix.samples)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=max(20, min(95, quality)), optimize=True)
    new_p = dst_doc.new_page(width=src_page.rect.width, height=src_page.rect.height)
    new_p.insert_image(new_p.rect, stream=buf.getvalue())


def build_indexed_study_bundle(
    inputs: list[Path | str] | list[BundleFile],
    output_path: Path | str,
    *,
    title: str = "Combined & Indexed Study Material",
    subtitle: str = "",
    include_theory: bool = True,
    include_labs: bool = True,
    exclude_hindi: bool = False,
    include_notes: bool = True,
    include_front_cover: bool = True,
    include_front_toc: bool = True,
    include_back_index: bool = True,
    include_page_nav: bool = True,
    optimize_mode: str = "balanced",     # lossless | balanced | compact | ocr_raster
    target_max_mb: float | None = None,
    progress_cb: ProgressStepCb = None,
    cancel_event: threading.Event | None = None,
) -> BundleResult:
    """Combine selected study materials into an optimized PDF with Front Cover/TOC, Back A-Z Index, Outlines & Per-Page Nav."""
    if inputs and isinstance(inputs[0], BundleFile):
        files = list(inputs)  # type: ignore[arg-type]
    else:
        files = discover_bundle_files(
            inputs,  # type: ignore[arg-type]
            include_theory=include_theory,
            include_labs=include_labs,
            exclude_hindi=exclude_hindi,
            include_notes=include_notes,
        )

    if not files:
        raise ValueError("No valid PDF files matched the bundle selection.")

    orig_bytes = 0
    per_file_sections: list[list[ExtractedSection]] = []
    valid_files: list[BundleFile] = []

    total_src = len(files)
    for idx, bf in enumerate(files, 1):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Bundle cancelled by user")
        try:
            src_doc = pymupdf.open(str(bf.path))
            n_pages = len(src_doc)
            if n_pages == 0:
                src_doc.close()
                continue
            bf.page_count = n_pages
            secs = extract_pdf_sections(src_doc, fallback_label=bf.display_name)
            src_doc.close()
            orig_bytes += bf.path.stat().st_size
            valid_files.append(bf)
            per_file_sections.append(secs)
            if progress_cb is not None:
                progress_cb(idx, total_src, f"Indexed {bf.path.name}")
        except Exception:
            continue

    if not valid_files:
        raise ValueError("None of the selected PDF files could be opened.")

    total_content_pages = sum(bf.page_count for bf in valid_files)

    def build_structures(content_offset: int):
        course_rows: list[dict] = []
        toc_rows: list[dict] = []
        topic_map: dict[str, list[int]] = {}
        page_contexts: list[str] = [""] * total_content_pages
        section_starts: list[int] = []
        content_outlines: list[list] = []

        cur_page = content_offset
        last_course = None
        last_block = None

        for bf, secs in zip(valid_files, per_file_sections):
            file_start = cur_page
            file_end = cur_page + bf.page_count - 1

            # Course grouping
            if bf.course != last_course:
                last_course = bf.course
                last_block = None
                section_starts.append(file_start)
                course_rows.append({
                    "course": bf.course,
                    "files": 0,
                    "is_lab": bf.is_lab,
                    "start_page": file_start,
                    "end_page": file_end,
                })
                toc_rows.append({"level": 1, "label": bf.course, "page": file_start})
                content_outlines.append([1, bf.course, file_start + 1])

            course_rows[-1]["files"] += 1
            course_rows[-1]["end_page"] = file_end

            # Block / Unit grouping
            if bf.block and bf.block != last_block and bf.block.lower() != bf.display_name.lower():
                last_block = bf.block
                toc_rows.append({"level": 2, "label": bf.block, "page": file_start})
                content_outlines.append([2, bf.block, file_start + 1])

            item_lvl = 2 if not bf.block or bf.block.lower() == bf.display_name.lower() else 3
            toc_rows.append({"level": item_lvl, "label": bf.display_name, "page": file_start})
            content_outlines.append([item_lvl, bf.display_name, file_start + 1])

            # Index the unit/block title itself if descriptive
            unit_topic = _smart_title_case(_strip_leading_section_num(bf.display_name))
            if unit_topic and not _is_boilerplate_topic(unit_topic):
                topic_map.setdefault(unit_topic, []).append(file_start)

            # Context label for every page in this file
            ctx_lbl = bf.course if not bf.block else f"{bf.course.split('·')[0].strip()} · {bf.block}"
            for rel_i in range(bf.page_count):
                page_contexts[file_start - content_offset + rel_i] = ctx_lbl

            # Internal headings & topics
            for sec in secs:
                abs_p = file_start + sec.rel_page
                sub_lvl = min(4, item_lvl + 1) if sec.level >= 4 else item_lvl
                toc_rows.append({"level": sub_lvl, "label": sec.title, "page": abs_p})
                if sec.level <= 3 or len(content_outlines) < 400:
                    content_outlines.append([sub_lvl, sec.title, abs_p + 1])
                if sec.indexable and sec.clean_topic:
                    topic_map.setdefault(sec.clean_topic, []).append(abs_p)

            cur_page += bf.page_count

        # Build sorted grouped A-Z index
        grouped: dict[str, list[dict]] = {}
        for t_name, p_list in sorted(topic_map.items(), key=lambda kv: kv[0].lower()):
            first_alpha = next((ch.upper() for ch in t_name if ch.isalpha()), "#")
            unique_pages = sorted(set(p_list))
            grouped.setdefault(first_alpha, []).append({"topic": t_name, "pages": unique_pages})
        grouped_list = sorted(grouped.items(), key=lambda kv: kv[0])

        return course_rows, toc_rows, grouped_list, page_contexts, sorted(set(section_starts)), content_outlines

    # Pass 1: Measure exact front cover + front TOC + back A-Z index page counts
    cover_pages = 0
    toc_pages = 0
    back_pages = 0
    letter_map: dict[str, int] = {}

    for _pass in range(2):
        front_total = cover_pages + toc_pages
        c_rows, t_rows, g_topics, _ctxs, _sstarts, _out = build_structures(front_total)
        probe = pymupdf.open()
        toc_s = cover_pages
        idx_s = (front_total + total_content_pages) if include_back_index else None

        new_cov = 0
        if include_front_cover:
            new_cov, _ = _render_cover_pages(
                probe,
                title=title,
                subtitle=subtitle or f"{len(c_rows)} Course(s) • {len(valid_files)} File(s) • Theory{' + Labs' if include_labs else ' Only'}",
                course_rows=c_rows,
                total_files=len(valid_files),
                total_content_pages=total_content_pages,
                total_pages=front_total + total_content_pages + back_pages,
                total_topics=sum(len(v) for _, v in g_topics),
                toc_start=toc_s if include_front_toc else 0,
                index_start=idx_s,
            )

        new_toc = 0
        if include_front_toc:
            new_toc, _ = _render_toc_pages(
                probe,
                title=title,
                toc_rows=t_rows,
                cover_page=0 if include_front_cover else None,
                toc_start=new_cov,
                index_start=idx_s,
            )

        new_back = 0
        new_lmap: dict[str, int] = {}
        if include_back_index and g_topics:
            new_back, _, new_lmap = _render_back_index_pages(
                probe,
                title=title,
                grouped_topics=g_topics,
                cover_page=0 if include_front_cover else None,
                toc_start=new_cov if include_front_toc else None,
                index_start=(new_cov + new_toc) + total_content_pages,
                letter_page_map=letter_map,
            )
        probe.close()

        converged = (new_cov == cover_pages and new_toc == toc_pages and new_back == back_pages and new_lmap == letter_map)
        cover_pages, toc_pages, back_pages, letter_map = new_cov, new_toc, new_back, new_lmap
        if converged:
            break

    # Pass 2: Assemble Final Document with Exact Offsets & Clickable Links
    front_total = cover_pages + toc_pages
    cover_idx = 0 if include_front_cover else None
    toc_start = cover_pages if include_front_toc else None
    index_start = (front_total + total_content_pages) if (include_back_index and back_pages > 0) else None
    grand_total_pages = front_total + total_content_pages + back_pages

    c_rows, t_rows, g_topics, page_contexts, section_starts, content_outlines = build_structures(front_total)

    out_doc = pymupdf.open()
    pending_links: list[tuple[int, pymupdf.Rect, int]] = []

    if include_front_cover:
        _render_cover_pages(
            out_doc,
            title=title,
            subtitle=subtitle or f"{len(c_rows)} Course(s) • {len(valid_files)} File(s) • Theory{' + Labs' if include_labs else ' Only'}",
            course_rows=c_rows,
            total_files=len(valid_files),
            total_content_pages=total_content_pages,
            total_pages=grand_total_pages,
            total_topics=sum(len(v) for _, v in g_topics),
            toc_start=toc_start if toc_start is not None else 0,
            index_start=index_start,
            links_out=pending_links,
        )

    if include_front_toc:
        _render_toc_pages(
            out_doc,
            title=title,
            toc_rows=t_rows,
            cover_page=cover_idx,
            toc_start=toc_start if toc_start is not None else 0,
            index_start=index_start,
            links_out=pending_links,
        )

    mode = (optimize_mode or "balanced").strip().lower()

    # Insert all content PDFs
    for idx, bf in enumerate(valid_files, 1):
        if cancel_event is not None and cancel_event.is_set():
            out_doc.close()
            raise InterruptedError("Bundle cancelled by user")
        src_doc = pymupdf.open(str(bf.path))
        if mode == "ocr_raster":
            for sp in src_doc:
                if cancel_event is not None and cancel_event.is_set():
                    src_doc.close()
                    out_doc.close()
                    raise InterruptedError("Bundle cancelled by user")
                _rasterize_content_page(sp, out_doc, dpi=130, quality=60, grayscale=False)
        else:
            out_doc.insert_pdf(src_doc)
        src_doc.close()
        if progress_cb is not None:
            progress_cb(idx, total_src, f"Merged {bf.path.name}")

    # Render Back A-Z Index
    if index_start is not None and g_topics:
        _render_back_index_pages(
            out_doc,
            title=title,
            grouped_topics=g_topics,
            cover_page=cover_idx,
            toc_start=toc_start,
            index_start=index_start,
            letter_page_map=letter_map,
            links_out=pending_links,
        )

    # Apply per-page navigation bar across every content page
    if include_page_nav:
        import bisect

        for rel_p in range(total_content_pages):
            if cancel_event is not None and cancel_event.is_set():
                out_doc.close()
                raise InterruptedError("Bundle cancelled by user")
            abs_p = front_total + rel_p
            # Find surrounding course starts for < Prev / Next > course buttons
            pos = bisect.bisect_right(section_starts, abs_p) - 1
            prev_s = section_starts[pos - 1] if pos > 0 else None
            next_s = section_starts[pos + 1] if (0 <= pos + 1 < len(section_starts)) else None
            _draw_page_nav_bar(
                out_doc[abs_p],
                cover_page=cover_idx,
                toc_page=toc_start,
                index_page=index_start,
                prev_sec_page=prev_s,
                next_sec_page=next_s,
                context_label=page_contexts[rel_p],
                page_num_1=abs_p + 1,
                total_pages=grand_total_pages,
                links_out=pending_links,
            )

    total_links = 0
    doc_len = len(out_doc)
    for src_p, rect, dst_p in pending_links:
        if 0 <= src_p < doc_len and 0 <= dst_p < doc_len:
            out_doc[src_p].insert_link(
                {"kind": pymupdf.LINK_GOTO, "from": rect, "page": int(dst_p), "to": pymupdf.Point(0, 0)}
            )
            total_links += 1

    # Set complete PDF Outline Bookmarks
    final_outline: list[list] = []
    if include_front_cover:
        final_outline.append([1, "Master Cover & Course Quick-Jump", 1])
    if include_front_toc and toc_start is not None:
        final_outline.append([1, "Table of Contents", toc_start + 1])
    final_outline.extend(content_outlines)
    if index_start is not None:
        final_outline.append([1, "Alphabetical A-Z Topic Index", index_start + 1])
        for ltr, lp in sorted(letter_map.items()):
            final_outline.append([2, f"Index — {ltr}", lp + 1])
    if final_outline:
        out_doc.set_toc(final_outline)

    # Optimize images while preserving selectable text
    if mode == "balanced":
        out_doc.rewrite_images(dpi_threshold=165, dpi_target=135, quality=70)
    elif mode == "compact":
        out_doc.rewrite_images(dpi_threshold=130, dpi_target=105, quality=55)

    out_p = Path(output_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_p.with_suffix(".pdf.part")
    out_doc.save(str(tmp_out), garbage=4, deflate=True, clean=True)

    # If user specified a target MB cap and file exceeds it, run one tighter image rewrite pass
    if target_max_mb and target_max_mb > 0 and tmp_out.stat().st_size > target_max_mb * 1024 * 1024:
        out_doc.rewrite_images(dpi_threshold=110, dpi_target=90, quality=46)
        out_doc.save(str(tmp_out), garbage=4, deflate=True, clean=True)

    out_doc.close()
    if out_p.exists():
        out_p.unlink(missing_ok=True)
    tmp_out.replace(out_p)

    final_bytes = out_p.stat().st_size
    reduction = ((1.0 - final_bytes / orig_bytes) * 100.0) if orig_bytes > 0 else 0.0
    return BundleResult(
        output_path=out_p,
        total_pages=grand_total_pages,
        content_pages=total_content_pages,
        front_pages=front_total,
        back_pages=back_pages,
        file_count=len(valid_files),
        course_count=len(c_rows),
        toc_entries=len(t_rows),
        index_entries=sum(len(v) for _, v in g_topics),
        link_count=total_links,
        orig_bytes=orig_bytes,
        final_bytes=final_bytes,
        reduction_pct=reduction,
    )
