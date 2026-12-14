"""Command-line interface for IGNOU eGyanKosh & Multi-Site Book Downloader."""

from __future__ import annotations

import argparse
from pathlib import Path

from .crawlers.base import detect_site_mode, normalize_url
from .downloader import candidate_target_dir, check_candidate_local_state, resolve_filename
from .manager import DownloadManager
from .manifest import resolve_record_path
from .models import DownloadTask, normalize_extensions
from .organizer import apply_reorganization, build_task_target_dir, plan_reorganization
from .pdf_bundler import build_indexed_study_bundle
from .pdf_tools import compress_pdf_for_ocr, merge_pdfs_with_toc


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ignou-downloader",
        description="Download books and study materials from IGNOU eGyanKosh and other websites, organize by degree/semester, merge, and compress PDFs.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("gui", help="Launch the desktop GUI")

    def _add_crawl_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("urls", nargs="+", help="One or more collection, directory, or website URLs")
        p.add_argument("--subject", default="", help="Subject folder name (auto-detected from URL if omitted)")
        p.add_argument("--degree", default="", help="Degree folder name (auto-detected on eGyanKosh if omitted)")
        p.add_argument("--semester", default="", help="Semester or sub-category (auto-detected on eGyanKosh if omitted)")
        p.add_argument("--source", default="", help="Source label override (e.g. 'IGNOU' or site name)")
        p.add_argument(
            "--mode",
            default="auto",
            choices=["auto", "egyankosh", "generic_dir", "generic_site", "single_page"],
            help="Crawler mode",
        )
        p.add_argument("--ext", default=".pdf", help="Comma-separated file extensions (e.g. .pdf,.epub,.docx)")
        p.add_argument("--scope", default="subpath", choices=["subpath", "domain", "external_files"], help="Crawl scope for generic sites")
        p.add_argument("--max-depth", type=int, default=5, help="Maximum crawl depth")
        p.add_argument("--max-pages", type=int, default=500, help="Maximum pages to visit per task")
        p.add_argument("--lang", default="all", choices=["all", "english", "hindi"], help="Language filter")
        p.add_argument("--include", default="", help="Regex filter that matched files must satisfy")
        p.add_argument("--exclude", default="", help="Regex filter to exclude matching URLs/titles")
        p.add_argument("--all-units", action="store_true", help="Keep unit PDFs even when block PDFs exist")
        p.add_argument("--flat", action="store_true", help="Do not preserve remote subfolder tree")
        p.add_argument("--output-dir", default=None, help="Override library root folder (defaults to settings)")
        p.add_argument("--verify-ssl", action="store_true", help="Enable strict SSL certificate verification")

    dl_p = sub.add_parser("download", help="Crawl and download materials from one or more URLs")
    _add_crawl_args(dl_p)

    scan_p = sub.add_parser("scan", help="Preview downloadable PDFs and exact target structure without downloading")
    _add_crawl_args(scan_p)

    org_p = sub.add_parser("organize", help="Organize an existing folder into structured Degree/Semester/Subject layout")
    org_p.add_argument("--src", required=True, help="Source folder containing files to classify")
    org_p.add_argument("--dst", default=None, help="Target library root (defaults to ./library)")
    org_p.add_argument("--guide", default=None, help="Optional Programme Guide PDF path")
    org_p.add_argument("--source-label", default="IGNOU", help="Top-level source folder name")
    org_p.add_argument("--copy", action="store_true", help="Copy files instead of moving them")
    org_p.add_argument("--apply", action="store_true", help="Apply moves (omit for dry-run preview)")

    merge_p = sub.add_parser("merge", help="Merge multiple PDFs with visual Table of Contents & bookmarks")
    merge_p.add_argument("inputs", nargs="+", help="Input PDF files (or directories)")
    merge_p.add_argument("-o", "--output", required=True, help="Output merged PDF path")
    merge_p.add_argument("--title", default="Combined Study Material", help="Document title on TOC cover")

    bundle_p = sub.add_parser("bundle", help="Build a professionally indexed & optimized semester/study bundle PDF (Front Cover/TOC, Back A-Z Index & Page Nav)")
    bundle_p.add_argument("inputs", nargs="+", help="Input PDF files and/or semester/course directories")
    bundle_p.add_argument("-o", "--output", required=True, help="Output indexed bundle PDF path")
    bundle_p.add_argument("--title", default="Combined & Indexed Study Material", help="Master cover and TOC title")
    bundle_p.add_argument("--theory-only", action="store_true", help="Include theory courses only (exclude Lab / MCSL-* files)")
    bundle_p.add_argument("--labs-only", action="store_true", help="Include practical/lab files only")
    bundle_p.add_argument("--exclude-hindi", action="store_true", help="Skip Hindi-medium PDFs")
    bundle_p.add_argument("--exclude-notes", action="store_true", help="Exclude generated study notes & question banks (bundle official blocks/manuals only)")
    bundle_p.add_argument("--optimize", default="balanced", choices=["lossless", "balanced", "compact", "ocr_raster"], help="Optimization preset")
    bundle_p.add_argument("--max-mb", type=float, default=None, help="Optional target maximum size in MB (e.g. 25)")
    bundle_p.add_argument("--no-page-nav", action="store_true", help="Disable per-page top navigation bar")

    comp_p = sub.add_parser("compress", help="Compress a PDF for OCR-friendly reading")
    comp_p.add_argument("input", help="Input PDF path")
    comp_p.add_argument("-o", "--output", default=None, help="Output PDF path")
    comp_p.add_argument("--dpi", type=int, default=150, help="Render DPI")
    comp_p.add_argument("--quality", type=int, default=65, help="JPEG quality (10-95)")
    comp_p.add_argument("--color", action="store_true", help="Keep RGB color instead of grayscale")

    sync_p = sub.add_parser("sync", help="Sync library folders & manifest with disk and show status")
    sync_p.add_argument("--output-dir", default=None, help="Override library root folder")

    reg_p = sub.add_parser("registry", help="List remembered downloaded files and their saved locations")
    reg_p.add_argument("--status", default="all", choices=["all", "downloaded", "missing", "deleted"], help="Filter by status")
    reg_p.add_argument("--filter", default="", help="Substring filter on path, URL, or task")
    reg_p.add_argument("--output-dir", default=None, help="Override library root folder")

    retry_p = sub.add_parser("retry", help="Retry pending or missing tasks filtered by degree, semester, or subject")
    retry_p.add_argument("--degree", default="", help="Filter by degree (e.g. 'MSc DSA', 'BSc')")
    retry_p.add_argument("--semester", default="", help="Filter by semester (e.g. 'Semester 2')")
    retry_p.add_argument("--subject", default="", help="Filter by subject substring")
    retry_p.add_argument("--include-complete", action="store_true", help="Also re-run tasks that already have files on disk")
    retry_p.add_argument("--output-dir", default=None, help="Override library root folder")

    return parser


def _tasks_from_args(args: argparse.Namespace) -> list[DownloadTask]:
    exts = normalize_extensions(args.ext)
    tasks: list[DownloadTask] = []
    for idx, url in enumerate(args.urls, 1):
        subj = args.subject.strip()
        mode = detect_site_mode(url, args.mode)
        if not subj and mode != "egyankosh":
            slug = url.rstrip("/").split("/")[-1] or f"Collection_{idx}"
            subj = slug if len(args.urls) == 1 else f"{slug}_{idx}"
        tasks.append(
            DownloadTask(
                subject=subj,
                url=url,
                site_mode=args.mode,
                source_label=args.source,
                degree=args.degree,
                semester=args.semester,
                lang=args.lang,
                extensions=exts,
                scope=args.scope,
                max_depth=args.max_depth,
                max_pages=args.max_pages,
                include_pattern=args.include,
                exclude_pattern=args.exclude,
                preserve_tree=not args.flat,
                prefer_block_pdfs=not args.all_units,
                output_dir=str(args.output_dir or ""),
            )
        )
    return tasks


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command is None or args.command == "gui":
        from .gui import launch_gui
        launch_gui()
        return 0

    if args.command in ("download", "scan"):
        mgr = DownloadManager(output_dir=args.output_dir)
        if args.verify_ssl:
            mgr.settings.verify_ssl = True
        rem_map = mgr.get_remembered_urls_map()
        for task in _tasks_from_args(args):
            if args.command == "scan":
                cands = mgr.scan_task(task, log=print)
                target_root = build_task_target_dir(mgr.output_dir, task)
                del_urls = mgr.get_deleted_urls_for_task(task)
                total = sum(len(c.file_urls) for c in cands)
                label = task.subject or f"{task.degree} / {task.semester}".strip(" /") or task.url
                print(f"\n=== Preview: {label} ===")
                print(f"Target Root : {target_root}")
                print(f"Items/Files : {len(cands)} item(s), {total} file(s)")
                state_counts: dict[str, int] = {}
                for c in cands:
                    st = check_candidate_local_state(
                        c,
                        target_root,
                        preserve_tree=task.preserve_tree,
                        deleted_urls=del_urls,
                        remembered_by_url=rem_map,
                    )
                    state_counts[st] = state_counts.get(st, 0) + len(c.file_urls)
                    dest_dir = candidate_target_dir(c, target_root, preserve_tree=task.preserve_tree)
                    try:
                        rel_dir = str(dest_dir.relative_to(target_root)).replace("\\", "/")
                    except ValueError:
                        rel_dir = str(dest_dir)
                    for u in c.file_urls:
                        fname = resolve_filename(u)
                        rem_p = rem_map.get(normalize_url(u))
                        extra = f"  (remembered at: {rem_p})" if rem_p and st in ("Saved Elsewhere", "Relocate (DSpace -> Block)") else ""
                        print(f"  [{st:<25}] [{c.page_type:<5}] {rel_dir}/{fname}{extra}")
                if state_counts:
                    summary_str = " | ".join(f"{k}: {v}" for k, v in sorted(state_counts.items()))
                    print(f"Summary     : {summary_str}")
            else:
                mgr.run_task(task, log=print)
        return 0

    if args.command == "organize":
        mgr = DownloadManager(output_dir=args.dst)
        guide = Path(args.guide) if args.guide else None
        moves = plan_reorganization(
            Path(args.src),
            mgr.output_dir,
            guide_pdf=guide,
            default_source=args.source_label,
        )
        print(f"Planned {len(moves)} file(s) from {args.src} -> {mgr.output_dir}")
        for mv in moves[:30]:
            print(f"  {mv.src.name} -> {mv.dst.relative_to(mgr.output_dir)}  ({mv.reason})")
        if len(moves) > 30:
            print(f"  ... and {len(moves) - 30} more")
        if args.apply:
            done = apply_reorganization(moves, copy_only=args.copy)
            if not args.copy:
                for mv in moves:
                    mgr.manifest.relocate_file(mv.src, mv.dst, mgr.output_dir)
            print(f"Applied {done} file operation(s).")
        else:
            print("Dry run only. Re-run with --apply to execute.")
        return 0

    if args.command == "merge":
        pdfs: list[Path] = []
        for raw in args.inputs:
            p = Path(raw)
            if p.is_dir():
                pdfs.extend(sorted(p.rglob("*.pdf")))
            elif p.is_file():
                pdfs.append(p)
        out_path, count, pages = merge_pdfs_with_toc(pdfs, args.output, title=args.title)
        print(f"Merged {count} PDF(s) ({pages} pages) -> {out_path}")
        return 0

    if args.command == "bundle":
        include_theory = not args.labs_only
        include_labs = not args.theory_only
        res = build_indexed_study_bundle(
            args.inputs,
            args.output,
            title=args.title,
            include_theory=include_theory,
            include_labs=include_labs,
            exclude_hindi=args.exclude_hindi,
            include_notes=not args.exclude_notes,
            include_page_nav=not args.no_page_nav,
            optimize_mode=args.optimize,
            target_max_mb=args.max_mb,
            progress_cb=lambda cur, tot, msg: print(f"[{cur}/{tot}] {msg}", end="\r"),
        )
        print(
            f"\nBundle created: {res.output_path}\n"
            f"  Courses: {res.course_count} | Files: {res.file_count} | "
            f"Pages: {res.total_pages} (Front={res.front_pages}, Content={res.content_pages}, Back Index={res.back_pages})\n"
            f"  TOC entries: {res.toc_entries} | A-Z Index topics: {res.index_entries} | Clickable links: {res.link_count}\n"
            f"  Size: {res.orig_bytes / (1024*1024):.2f} MB -> {res.final_bytes / (1024*1024):.2f} MB ({res.reduction_pct:.1f}% saved)"
        )
        return 0

    if args.command == "compress":
        out_path, orig_b, comp_b, pct = compress_pdf_for_ocr(
            args.input,
            args.output,
            dpi=args.dpi,
            quality=args.quality,
            grayscale=not args.color,
            progress_cb=lambda cur, tot, name: print(f"Compressing {name}: {cur}/{tot}", end="\r"),
        )
        print(
            f"\nCompressed {orig_b / (1024*1024):.2f} MB -> {comp_b / (1024*1024):.2f} MB "
            f"({pct:.1f}% reduction): {out_path}"
        )
        return 0

    if args.command == "sync":
        mgr = DownloadManager(output_dir=args.output_dir)
        added = mgr.sync_library_folders_to_tasks()
        sync_stats = mgr.sync_manifest_with_disk()
        print(
            f"Synced library folders (added {added} new task(s)) | "
            f"Registry: {sync_stats['total']} tracked ({sync_stats['added']} newly indexed, {sync_stats['missing']} missing)"
        )
        for t, st in mgr.get_all_task_statuses():
            rel = Path(st.target_dir).relative_to(mgr.output_dir) if Path(st.target_dir).is_relative_to(mgr.output_dir) else st.target_dir
            print(f"  [{st.summary:<28}] {t.degree or '-':<8} | {t.semester or '-':<10} | {t.subject:<42} -> {rel}")
        return 0

    if args.command == "registry":
        mgr = DownloadManager(output_dir=args.output_dir)
        mgr.sync_manifest_with_disk()
        entries = mgr.load_manifest()
        q = args.filter.strip().lower()
        shown = 0
        for e in entries:
            st = e.get("status", "")
            if args.status != "all" and st != args.status:
                continue
            resolved = resolve_record_path(e, mgr.output_dir)
            hay = f"{resolved} {e.get('file_url', '')} {e.get('task_key', '')}".lower()
            if q and q not in hay:
                continue
            sz_mb = (e.get("file_size") or 0) / (1024 * 1024)
            print(f"[{st:<10}] {sz_mb:6.2f} MB | {resolved}  (url={e.get('file_url') or 'local'})")
            shown += 1
        print(f"Total shown: {shown} record(s)")
        return 0

    if args.command == "retry":
        mgr = DownloadManager(output_dir=args.output_dir)
        mgr.sync_library_folders_to_tasks()
        for t, st in mgr.get_all_task_statuses():
            if args.degree and args.degree.lower() not in t.degree.lower():
                continue
            if args.semester and args.semester.lower() not in t.semester.lower():
                continue
            if args.subject and args.subject.lower() not in t.subject.lower():
                continue
            if not args.include_complete and st.state == "downloaded":
                continue
            if not t.url.strip():
                print(f"[skip] {t.subject} ({st.summary}) has no URL set yet.")
                continue
            mgr.run_task(t, retry_deleted_only=(st.state == "needs_retry"), log=print)
        return 0

    return 0
