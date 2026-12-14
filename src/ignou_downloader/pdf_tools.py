"""PDF merging (exact TOC + bookmarks), OCR compression, and library cleanup utilities."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Callable

from .crawlers.base import is_hindi_text
from .downloader import is_valid_downloaded_file
from .models import DEFAULT_BOOK_EXTENSIONS

ProgressStepCb = Callable[[int, int, str], None] | None
_SKIP_SCAN_DIRS = {"tmp", "latex", "__pycache__"}
_BOOK_CHECK_EXTS = set(DEFAULT_BOOK_EXTENSIONS) | {".rar", ".7z"}


def _is_ignored_scan_path(path: Path, root: Path) -> bool:
    try:
        rel_parts = path.relative_to(root).parts[:-1]
    except ValueError:
        rel_parts = path.parts[:-1]
    return any(part.startswith(".") or part.lower() in _SKIP_SCAN_DIRS for part in rel_parts)


def natural_sort_key(path: Path | str) -> list[int | str]:
    """Sort paths naturally so Unit-2 precedes Unit-10 and Unit12 follows Unit-11."""
    name = os.path.basename(str(path))
    norm = re.sub(r"([a-zA-Z])[\-_ ]*(\d)", r"\1 \2", name)
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", norm)]


def clean_empty_folders(root_dir: Path | str) -> int:
    """Recursively remove empty directories under root_dir."""
    root = Path(root_dir)
    if not root.exists():
        return 0
    removed = 0
    for d in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if d.is_dir():
            try:
                if not any(d.iterdir()):
                    d.rmdir()
                    removed += 1
            except OSError:
                pass
    return removed


def _walk_library_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if not d.startswith(".") and d.lower() not in _SKIP_SCAN_DIRS
        ]
        for fname in sorted(filenames):
            yield Path(dirpath) / fname


def find_broken_files(root_dir: Path | str) -> list[Path]:
    root = Path(root_dir)
    if not root.exists():
        return []
    broken: list[Path] = []
    for p in _walk_library_files(root):
        if p.name.endswith(".part"):
            continue
        if p.suffix.lower() not in _BOOK_CHECK_EXTS:
            continue
        if not is_valid_downloaded_file(p):
            broken.append(p)
    return broken


def find_hindi_pdfs(root_dir: Path | str) -> list[Path]:
    root = Path(root_dir)
    if not root.exists():
        return []
    return [
        p for p in _walk_library_files(root)
        if p.suffix.lower() == ".pdf"
        and (is_hindi_text(p.name) or is_hindi_text(str(p.parent)))
    ]


def find_duplicate_files(root_dir: Path | str) -> list[tuple[Path, Path]]:
    """Return list of (duplicate_path, original_path) pairs with identical content."""
    root = Path(root_dir)
    if not root.exists():
        return []

    by_size: dict[int, list[Path]] = {}
    for p in _walk_library_files(root):
        if not p.name.endswith(".part"):
            try:
                sz = p.stat().st_size
            except OSError:
                continue
            by_size.setdefault(sz, []).append(p)

    dups: list[tuple[Path, Path]] = []
    for sz, group in by_size.items():
        if len(group) < 2:
            continue
        seen_hashes: dict[str, Path] = {}
        for p in group:
            h = hashlib.sha256()
            try:
                with p.open("rb") as f:
                    for chunk in iter(lambda: f.read(1024 * 1024), b""):
                        h.update(chunk)
                digest = h.hexdigest()
            except OSError:
                continue
            if digest in seen_hashes:
                dups.append((p, seen_hashes[digest]))
            else:
                seen_hashes[digest] = p
    return dups


def _render_toc_pdf(
    entries: list[tuple[Path, str, int]],
    title: str,
    page_offset: int,
) -> Path:
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".pdf")
    tmp_path = Path(tmp.name)
    tmp.close()

    c = canvas.Canvas(str(tmp_path), pagesize=letter)
    width, height = letter

    def draw_header(cont: bool = False) -> None:
        c.setFont("Helvetica-Bold", 15)
        c.setFillColorRGB(0.06, 0.09, 0.16)
        hdr = f"{title} (cont.)" if cont else title
        c.drawString(40, height - 40, str(hdr)[:65])
        c.setFont("Helvetica-Bold", 10)
        c.setFillColorRGB(0.14, 0.38, 0.92)
        c.drawString(40, height - 58, "TABLE OF CONTENTS")
        c.setStrokeColorRGB(0.8, 0.85, 0.95)
        c.setLineWidth(1)
        c.line(40, height - 66, width - 40, height - 66)

    draw_header(False)
    y = height - 86
    c.setFont("Helvetica", 9)

    cur_page = 1 + page_offset
    for _, doc_title, n_pages in entries:
        if y < 45:
            c.showPage()
            draw_header(True)
            y = height - 86
            c.setFont("Helvetica", 9)

        short_title = doc_title if len(doc_title) <= 62 else doc_title[:59] + "..."
        c.setFillColorRGB(0.1, 0.15, 0.25)
        c.drawString(40, y, short_title)

        c.setFillColorRGB(0.3, 0.4, 0.5)
        c.drawRightString(width - 40, y, f"Page {cur_page}  ({n_pages} pgs)")
        cur_page += n_pages
        y -= 16

    c.save()
    return tmp_path


def merge_pdfs_with_toc(
    pdf_paths: list[Path | str],
    output_merged_path: Path | str,
    title: str = "Combined Study Material",
    progress_cb: ProgressStepCb = None,
    cancel_event: threading.Event | None = None,
) -> tuple[Path, int, int]:
    """Combine PDFs into one file with an exact page-numbered TOC cover and outline bookmarks."""
    from pypdf import PdfReader, PdfWriter

    entries: list[tuple[Path, str, int]] = []
    for raw in pdf_paths:
        p = Path(raw)
        if not p.exists():
            continue
        try:
            reader = PdfReader(str(p))
            n = len(reader.pages)
            if n > 0:
                entries.append((p, p.stem, n))
        except Exception:
            continue

    if not entries:
        raise ValueError("No valid non-empty PDF files were provided for merging.")

    # Pass 1: determine exact number of TOC pages so every listed page number is exact
    probe_toc = _render_toc_pdf(entries, title=title, page_offset=1)
    try:
        toc_pages_count = len(PdfReader(str(probe_toc)).pages)
    finally:
        probe_toc.unlink(missing_ok=True)

    # Pass 2: render final TOC with exact offset
    final_toc = _render_toc_pdf(entries, title=title, page_offset=toc_pages_count)
    writer = PdfWriter()
    try:
        toc_reader = PdfReader(str(final_toc))
        for page in toc_reader.pages:
            writer.add_page(page)
        current_writer_page = len(toc_reader.pages)
    finally:
        final_toc.unlink(missing_ok=True)

    total_docs = len(entries)
    for idx, (doc_path, doc_title, _) in enumerate(entries, 1):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("PDF merge cancelled by user")
        reader = PdfReader(str(doc_path))
        writer.add_outline_item(title=doc_title, page_number=current_writer_page)
        for page in reader.pages:
            writer.add_page(page)
            current_writer_page += 1
        if progress_cb is not None:
            progress_cb(idx, total_docs, doc_path.name)

    out_path = Path(output_merged_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_path.with_suffix(".pdf.part")
    with tmp_out.open("wb") as fh:
        writer.write(fh)
    if out_path.exists():
        out_path.unlink(missing_ok=True)
    tmp_out.replace(out_path)
    return out_path, len(entries), current_writer_page


def compress_pdf_for_ocr(
    input_path: Path | str,
    output_path: Path | str | None = None,
    *,
    dpi: int = 150,
    quality: int = 65,
    grayscale: bool = True,
    progress_cb: ProgressStepCb = None,
    cancel_event: threading.Event | None = None,
) -> tuple[Path, int, int, float]:
    """Downsample & JPEG-compress PDF pages while preserving OCR readability.

    Returns (output_path, original_bytes, compressed_bytes, reduction_percent).
    """
    import io
    import pymupdf
    from PIL import Image

    src_path = Path(input_path)
    if not src_path.exists():
        raise FileNotFoundError(f"Input PDF not found: {src_path}")

    if output_path is None:
        dst_path = src_path.with_name(f"{src_path.stem}_compressed.pdf")
    else:
        dst_path = Path(output_path)
    dst_path.parent.mkdir(parents=True, exist_ok=True)

    orig_bytes = src_path.stat().st_size
    tmp_out = dst_path.with_suffix(".pdf.part")

    src_doc = pymupdf.open(str(src_path))
    out_doc = pymupdf.open()
    try:
        total_pages = len(src_doc)
        zoom = max(50, dpi) / 72.0
        matrix = pymupdf.Matrix(zoom, zoom)
        cspace = pymupdf.csGRAY if grayscale else pymupdf.csRGB
        pil_mode = "L" if grayscale else "RGB"

        for idx in range(total_pages):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("PDF compression cancelled by user")
            page = src_doc[idx]
            pix = page.get_pixmap(matrix=matrix, colorspace=cspace, alpha=False)
            img = Image.frombytes(pil_mode, (pix.width, pix.height), pix.samples)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=max(10, min(95, quality)), optimize=True)
            new_page = out_doc.new_page(width=page.rect.width, height=page.rect.height)
            new_page.insert_image(new_page.rect, stream=buf.getvalue())
            if progress_cb is not None:
                progress_cb(idx + 1, total_pages, src_path.name)

        out_doc.save(str(tmp_out), garbage=4, deflate=True, clean=True)
    finally:
        out_doc.close()
        src_doc.close()

    if dst_path.exists():
        dst_path.unlink(missing_ok=True)
    tmp_out.replace(dst_path)

    comp_bytes = dst_path.stat().st_size
    reduction = ((1.0 - comp_bytes / orig_bytes) * 100.0) if orig_bytes > 0 else 0.0
    return dst_path, orig_bytes, comp_bytes, reduction
