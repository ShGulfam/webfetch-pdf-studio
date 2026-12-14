"""Unit tests for organizer classification, PDF merge/TOC, OCR compression, manager, and GUI."""

from __future__ import annotations

from pathlib import Path
import tkinter as tk

from pypdf import PdfReader
from reportlab.pdfgen import canvas

from ignou_downloader.cli import main as cli_main
from ignou_downloader.gui import DownloaderApp
from ignou_downloader.manager import DownloadManager
from ignou_downloader.models import DownloadTask
from ignou_downloader.paths import get_app_dir
from ignou_downloader.organizer import (
    apply_reorganization,
    build_task_target_dir,
    normalize_semester_label,
    plan_reorganization,
    summarize_library,
)
from ignou_downloader.pdf_tools import (
    compress_pdf_for_ocr,
    find_broken_files,
    find_duplicate_files,
    merge_pdfs_with_toc,
    natural_sort_key,
)


def _create_sample_pdf(path: Path, pages: int = 2, text_prefix: str = "Page") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(path))
    for i in range(1, pages + 1):
        c.setFont("Helvetica", 18)
        c.drawString(72, 700, f"{text_prefix} #{i} " + ("content " * 8))
        c.showPage()
    c.save()
    return path


def test_structured_target_paths_and_reorganization(tmp_path: Path) -> None:
    lib = tmp_path / "library"
    t1 = DownloadTask(
        subject="MCS-061 Mathematical Foundations",
        url="https://egyankosh.ac.in/handle/123456789/53529",
        degree="MSc DSA",
        semester="sem-1",
    )
    t2 = DownloadTask(
        subject="Linear Algebra",
        url="https://ocw.mit.edu/courses/18-06/",
        degree="BSc",
        semester="",
    )
    assert build_task_target_dir(lib, t1) == lib / "IGNOU" / "MSc DSA" / "Semester 1" / "MCS-061 Mathematical Foundations"
    assert build_task_target_dir(lib, t2) == lib / "Other_Sites" / "ocw.mit.edu" / "BSc" / "Linear Algebra"
    assert normalize_semester_label("sem ii") == "Semester 2"

    # Organizer classifies files cleanly
    messy = tmp_path / "unsorted"
    _create_sample_pdf(messy / "MCS-061_Block1.pdf")
    _create_sample_pdf(messy / "BBYCT-131_Algae.pdf")
    moves = plan_reorganization(messy, lib)
    assert len(moves) == 2
    applied = apply_reorganization(moves)
    assert applied == 2
    assert (lib / "IGNOU" / "MSc DSA" / "Semester 1" / "1_061 Mathematical Foundations" / "MCS-061_Block1.pdf").exists()
    assert (lib / "IGNOU" / "BSc" / "Botany" / "BBYCT-131_Algae.pdf").exists()
    summary = summarize_library(lib)
    assert len(summary) >= 2


def test_sync_library_folders_detects_empty_and_downloaded(tmp_path: Path) -> None:
    mgr = DownloadManager(app_dir=tmp_path)
    mgr.save_tasks([])
    _create_sample_pdf(mgr.output_dir / "IGNOU" / "MSc DSA" / "Semester 1" / "1_061 Mathematical Foundations" / "Block-1.pdf")
    _create_sample_pdf(mgr.output_dir / "IGNOU" / "MSc DSA" / "Semester 1" / "deliverables" / "Circulars" / "DateSheet.pdf")
    _create_sample_pdf(mgr.output_dir / "IGNOU" / "MSc DSA" / "Semester 1" / "latex" / "MCS-061" / "MCS-061_Block1_Notes.pdf")
    (mgr.output_dir / "IGNOU" / "MSc DSA" / "Semester 3" / "1_071 Big Data Analytics").mkdir(parents=True)

    added = mgr.sync_library_folders_to_tasks()
    assert added == 2
    statuses = {t.subject: st for t, st in mgr.get_all_task_statuses()}
    assert "deliverables" not in statuses
    assert "latex" not in statuses
    assert statuses["1_061 Mathematical Foundations"].state == "downloaded"
    assert statuses["1_061 Mathematical Foundations"].valid_files == 1
    assert statuses["1_071 Big Data Analytics"].state == "empty_no_url"
    assert statuses["1_071 Big Data Analytics"].valid_files == 0


def test_pdf_merge_exact_toc_and_ocr_compress(tmp_path: Path) -> None:
    # Create 30 tiny PDFs (>1 TOC page!) to verify exact multi-page TOC calculation
    pdfs = [_create_sample_pdf(tmp_path / "in" / f"Unit-{i}.pdf", pages=2, text_prefix=f"Unit {i}") for i in range(1, 31)]
    pdfs.sort(key=natural_sort_key)
    assert pdfs[1].name == "Unit-2.pdf"
    assert pdfs[9].name == "Unit-10.pdf"

    merged = tmp_path / "merged.pdf"
    out_p, count, total_pages = merge_pdfs_with_toc(pdfs, merged, title="Test Merged")
    assert count == 30
    reader = PdfReader(str(out_p))
    # 30 * 2 = 60 content pages + exact TOC pages (should be 1 or 2 pages; 30 items at 16pt fit ~40/page -> 1 TOC page -> 61 pages!)
    assert total_pages == len(reader.pages)
    assert total_pages > 60
    assert len(reader.outline) == 30

    comp_p, orig_b, comp_b, _pct = compress_pdf_for_ocr(out_p, tmp_path / "merged_comp.pdf", dpi=100, quality=50)
    assert comp_p.exists()
    assert comp_b > 0 and orig_b > 0
    assert len(PdfReader(str(comp_p)).pages) == total_pages


def test_indexed_study_bundle_front_back_nav_and_theory_vs_labs(tmp_path: Path) -> None:
    import pymupdf
    from ignou_downloader.pdf_bundler import build_indexed_study_bundle, discover_bundle_files

    sem_dir = tmp_path / "IGNOU" / "MSc DSA" / "Semester 2"
    _create_sample_pdf(sem_dir / "1_066 Mathematical Foundations 2" / "Block-1.pdf", pages=3, text_prefix="1.2 Variance Analysis")
    _create_sample_pdf(sem_dir / "2_067 Data Wrangling&Visualisation" / "Block-1 Data Wrangling-I" / "Unit-1 Profiling" / "Unit-1.pdf", pages=2, text_prefix="1.3 Data Cleaning")
    _create_sample_pdf(sem_dir / "2_067 Data Wrangling&Visualisation" / "Block-4" / "Unit12 Regression" / "Unit-12.pdf", pages=2, text_prefix="12.2 Ridge Regression")
    _create_sample_pdf(sem_dir / "MCSL-069 AI Lab" / "MCSL-069.pdf", pages=2, text_prefix="Session 1 Search Lab")
    _create_sample_pdf(sem_dir / "1_066 Mathematical Foundations 2" / "notes_mcs 066.pdf", pages=1, text_prefix="Notes")
    _create_sample_pdf(sem_dir / "1_066 Mathematical Foundations 2" / "MCS-066_Complete_Practice_Question_Bank.pdf", pages=1, text_prefix="QBank")
    _create_sample_pdf(sem_dir / "deliverables" / "Circulars" / "DateSheet.pdf", pages=1, text_prefix="Datesheet")

    theory_only = discover_bundle_files([sem_dir], include_theory=True, include_labs=False, include_notes=False)
    assert len(theory_only) == 3
    assert all(not b.is_lab for b in theory_only)

    all_with_notes = discover_bundle_files([sem_dir], include_theory=True, include_labs=True, include_notes=True)
    assert len(all_with_notes) == 6
    assert all("deliverables" not in b.path.parts for b in all_with_notes)

    all_files = discover_bundle_files([sem_dir], include_theory=True, include_labs=True, include_notes=False)
    assert len(all_files) == 4
    assert all_files[-1].is_lab is True

    out_bundle = tmp_path / "Sem2_Indexed.pdf"
    res = build_indexed_study_bundle(
        [sem_dir],
        out_bundle,
        title="MSc DSA Semester 2 Bundle",
        include_theory=True,
        include_labs=True,
        include_notes=False,
        optimize_mode="lossless",
    )
    assert out_bundle.exists()
    assert res.file_count == 4
    assert res.course_count == 3
    assert res.front_pages >= 2
    assert res.back_pages >= 1
    assert res.link_count > 10

    doc = pymupdf.open(str(out_bundle))
    assert len(doc) == res.total_pages
    assert len(doc.get_toc()) >= 4
    # Every GOTO link across Cover, TOC, Content Nav, and Back A-Z Index must target a valid page
    for pno in range(len(doc)):
        for lnk in doc[pno].get_links():
            if lnk.get("kind") == pymupdf.LINK_GOTO:
                assert 0 <= lnk.get("page", -1) < len(doc)
    doc.close()

    # CLI bundle command works cleanly too
    cli_out = tmp_path / "cli_bundle.pdf"
    assert cli_main(["bundle", str(sem_dir), "-o", str(cli_out), "--theory-only", "--exclude-notes", "--optimize", "lossless"]) == 0
    assert cli_out.exists()


def test_broken_and_duplicate_detection_ignores_dot_and_tmp_dirs(tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    p1 = _create_sample_pdf(lib / "IGNOU" / "a.pdf")
    p2 = _create_sample_pdf(lib / "IGNOU" / "sub" / "a_copy.pdf")
    # Write identical bytes to guarantee duplicate
    p2.write_bytes(p1.read_bytes())

    bad_pdf = lib / "IGNOU" / "broken.pdf"
    bad_pdf.write_bytes(b"corrupt")

    # Hidden work dir & tmp Python __init__.py must be ignored!
    (lib / "IGNOU" / ".work_unit1").mkdir(parents=True)
    (lib / "IGNOU" / ".work_unit1" / "zero.pdf").write_bytes(b"")
    (lib / "IGNOU" / "tmp").mkdir(parents=True)
    (lib / "IGNOU" / "tmp" / "__init__.py").write_bytes(b"")

    broken = find_broken_files(lib)
    assert broken == [bad_pdf]
    dups = find_duplicate_files(lib)
    assert len(dups) == 1


def test_manager_and_gui_smoke(tmp_path: Path) -> None:
    mgr = DownloadManager(app_dir=tmp_path)
    tasks = mgr.load_tasks()
    assert len(tasks) >= 1

    root = tk.Tk()
    root.withdraw()
    try:
        app = DownloaderApp(root, manager=mgr)
        assert "NexLifTech (Next Life Technologies)" in app.credit_lbl.cget("text")
        assert "Sheikh Gulfam" in app.credit_lbl.cget("text")
        app.toggle_theme()
        app.toggle_theme()
        app.subject_var.set("Test Subject")
        app.url_text.insert("1.0", "https://example.org/books/")
        app.add_task_from_dashboard()
        assert any(t.subject == "Test Subject" for t in mgr.load_tasks())
        app._refresh_registry_list()
        assert hasattr(app, "registry_tree")
    finally:
        root.destroy()


def test_cli_merge_and_compress_and_paths(tmp_path: Path) -> None:
    p1 = _create_sample_pdf(tmp_path / "c1.pdf", pages=1, text_prefix="One")
    p2 = _create_sample_pdf(tmp_path / "c2.pdf", pages=1, text_prefix="Two")
    merged = tmp_path / "cli_merged.pdf"
    comp = tmp_path / "cli_comp.pdf"
    assert cli_main(["merge", str(p1), str(p2), "-o", str(merged), "--title", "CLI Test"]) == 0
    assert merged.exists()
    assert cli_main(["compress", str(merged), "-o", str(comp), "--dpi", "100", "--quality", "55"]) == 0
    assert comp.exists()
    assert get_app_dir().exists()


def test_single_instance_guard_signals_primary(tmp_path: Path) -> None:
    import os
    import threading
    import time
    from ignou_downloader.single_instance import SingleInstanceGuard

    uid = f"TestIGNOU_{os.getpid()}_{time.time_ns()}"
    g1 = SingleInstanceGuard(uid, lock_dir=tmp_path)
    g2 = SingleInstanceGuard(uid, lock_dir=tmp_path)
    evt = threading.Event()
    try:
        assert g1.acquire_or_activate() is True
        g1._activate_cb = evt.set
        assert g2.acquire_or_activate() is False
        assert evt.wait(timeout=2.0) is True
    finally:
        g2.release()
        g1.release()
