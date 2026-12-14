"""Integration tests for eGyanKosh crawler, generic site/directory crawler, and downloader."""

from __future__ import annotations

import functools
import http.server
import socketserver
import threading
import zipfile
from pathlib import Path

from ignou_downloader.crawlers import (
    HttpClient,
    crawl_egyankosh,
    crawl_generic,
    filter_download_candidates,
    filter_language_candidates,
)
from ignou_downloader.downloader import check_candidate_local_state, download_candidates, download_file, is_valid_downloaded_file
from ignou_downloader.manager import DownloadManager
from ignou_downloader.models import DownloadTask


def _make_valid_pdf_bytes(title: str = "Test") -> bytes:
    body = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >> endobj\n"
    )
    # Pad beyond 1024 bytes minimum PDF size check
    pad = (f"% {title} " * 120).encode("ascii") + b"\n"
    tail = b"xref\n0 4\n0000000000 65535 f \ntrailer << /Size 4 /Root 1 0 R >>\nstartxref\n9\n%%EOF\n"
    return body + pad + tail


def _make_valid_epub_bytes() -> bytes:
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("OEBPS/chapter1.xhtml", "<html><body>Hello Book" + ("!" * 300) + "</body></html>")
    return buf.getvalue()


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def _serve_fixtures(tmp_path: Path):
    web_root = tmp_path / "web"
    (web_root / "handle" / "123456789" / "100").mkdir(parents=True)
    (web_root / "handle" / "123456789" / "101").mkdir(parents=True)
    (web_root / "handle" / "123456789" / "102").mkdir(parents=True)
    (web_root / "handle" / "123456789" / "103").mkdir(parents=True)
    (web_root / "handle" / "123456789" / "parent99").mkdir(parents=True)
    (web_root / "bitstream" / "123456789" / "101").mkdir(parents=True)
    (web_root / "bitstream" / "123456789" / "102").mkdir(parents=True)
    (web_root / "bitstream" / "123456789" / "103").mkdir(parents=True)
    (web_root / "dirbooks" / "sub").mkdir(parents=True)

    pdf_bytes = _make_valid_pdf_bytes("Block1")
    epub_bytes = _make_valid_epub_bytes()

    (web_root / "bitstream" / "123456789" / "101" / "Block-1.pdf").write_bytes(pdf_bytes)
    (web_root / "bitstream" / "123456789" / "102" / "Unit-1.pdf").write_bytes(pdf_bytes)
    (web_root / "bitstream" / "123456789" / "103" / "Hindi-Block.pdf").write_bytes(pdf_bytes)

    # eGyanKosh parent community page (must NOT be crawled upward!)
    (web_root / "handle" / "123456789" / "parent99" / "index.html").write_text(
        "<html><title>Unrelated Root</title><body><a href='/bitstream/123456789/999/should_not_crawl.pdf'>Bad</a></body></html>",
        encoding="utf-8",
    )

    # eGyanKosh collection page 100
    (web_root / "handle" / "123456789" / "100" / "index.html").write_text(
        """
        <html>
          <head><title>eGyanKosh: MCS-061 Test Course</title></head>
          <body>
            <ol class="breadcrumb">
              <li><a href="/handle/123456789/parent99">Parent Community</a></li>
            </ol>
            <main>
              <div class="ds-artifact-list">
                <a href="/handle/123456789/101/index.html">Block-1 Sets</a>
                <a href="/handle/123456789/102/index.html">Unit-1 Intro</a>
                <a href="/handle/123456789/103/index.html">Block-2 (Hindi)</a>
              </div>
            </main>
          </body>
        </html>
        """,
        encoding="utf-8",
    )
    (web_root / "handle" / "123456789" / "101" / "index.html").write_text(
        """
        <html><head><title>Block-1 Sets</title></head><body>
          <main><a href="/bitstream/123456789/101/Block-1.pdf">Block-1.pdf</a></main>
        </body></html>
        """,
        encoding="utf-8",
    )
    (web_root / "handle" / "123456789" / "102" / "index.html").write_text(
        """
        <html><head><title>Unit-1 Intro</title></head><body>
          <main><a href="/bitstream/123456789/102/Unit-1.pdf">Unit-1.pdf</a></main>
        </body></html>
        """,
        encoding="utf-8",
    )
    (web_root / "handle" / "123456789" / "103" / "index.html").write_text(
        """
        <html><head><title>Block-2 Hindi Medium</title></head><body>
          <main><a href="/bitstream/123456789/103/Hindi-Block.pdf">Hindi-Block.pdf</a></main>
        </body></html>
        """,
        encoding="utf-8",
    )

    # Generic open directory / books site
    (web_root / "dirbooks" / "book1.pdf").write_bytes(pdf_bytes)
    (web_root / "dirbooks" / "sub" / "book2.epub").write_bytes(epub_bytes)
    (web_root / "dirbooks" / "sub" / "corrupt.pdf").write_bytes(b"<html><body>Not a PDF</body></html>")
    (web_root / "dirbooks" / "index.html").write_text(
        """
        <html><head><title>Index of /dirbooks/</title></head>
        <body>
          <h1>Index of /dirbooks/</h1>
          <a href="../">Parent Directory</a>
          <a href="?C=N;O=D">Name</a>
          <a href="book1.pdf">book1.pdf</a>
          <a href="sub/">sub/</a>
        </body></html>
        """,
        encoding="utf-8",
    )
    (web_root / "dirbooks" / "sub" / "index.html").write_text(
        """
        <html><head><title>Index of /dirbooks/sub/</title></head>
        <body>
          <h1>Index of /dirbooks/sub/</h1>
          <a href="../">Parent Directory</a>
          <a href="book2.epub">book2.epub</a>
          <a href="corrupt.pdf">corrupt.pdf</a>
        </body></html>
        """,
        encoding="utf-8",
    )

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(web_root))
    server = _ThreadedHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_egyankosh_crawler_scoping_and_filters(tmp_path: Path) -> None:
    server, base_url = _serve_fixtures(tmp_path)
    try:
        client = HttpClient(respect_robots=False, delay=0.0)
        task = DownloadTask(
            subject="MCS-061 Test",
            url=f"{base_url}/handle/123456789/100/index.html",
            site_mode="egyankosh",
            lang="english",
            prefer_block_pdfs=True,
        )
        cands = crawl_egyankosh(task, client, workers=2)
        titles = {c.title for c in cands}
        assert "Unrelated Root" not in titles
        assert "Block-1 Sets" in titles

        cands = filter_download_candidates(cands, prefer_block_pdfs=True)
        assert all(c.page_type != "unit" for c in cands)

        cands = filter_language_candidates(cands, lang_pref="english")
        assert all("Hindi" not in c.title for c in cands)
        assert len(cands) == 1

        dest = tmp_path / "out"
        dl, skip, fail = download_candidates(cands, dest, client, delay=0.0)
        assert (dl, skip, fail) == (1, 0, 0)
        # Re-run skips already downloaded valid PDF
        dl2, skip2, fail2 = download_candidates(cands, dest, client, delay=0.0)
        assert (dl2, skip2, fail2) == (0, 1, 0)
    finally:
        server.shutdown()


def test_generic_directory_crawler_multi_format_and_html_rejection(tmp_path: Path) -> None:
    server, base_url = _serve_fixtures(tmp_path)
    try:
        client = HttpClient(respect_robots=False, delay=0.0)
        task = DownloadTask(
            subject="General Books",
            url=f"{base_url}/dirbooks/",
            site_mode="generic_dir",
            extensions=[".pdf", ".epub"],
            scope="subpath",
            max_depth=4,
        )
        cands = crawl_generic(task, client, workers=2)
        found_urls = {u for c in cands for u in c.file_urls}
        assert any(u.endswith("/book1.pdf") for u in found_urls)
        assert any(u.endswith("/sub/book2.epub") for u in found_urls)

        dest = tmp_path / "gen_out"
        dl, skip, fail = download_candidates(cands, dest, client, delay=0.0)
        # book1.pdf + book2.epub succeed; corrupt.pdf (HTML payload) fails validation cleanly!
        assert dl == 2
        assert fail == 1
        pdfs = list(dest.rglob("book1.pdf"))
        epubs = list(dest.rglob("book2.epub"))
        assert len(pdfs) == 1 and is_valid_downloaded_file(pdfs[0], ".pdf")
        assert len(epubs) == 1 and is_valid_downloaded_file(epubs[0], ".epub")
        assert not list(dest.rglob("corrupt.pdf"))
    finally:
        server.shutdown()


def test_cancel_during_download_leaves_no_corrupt_final_file(tmp_path: Path) -> None:
    server, base_url = _serve_fixtures(tmp_path)
    try:
        client = HttpClient(respect_robots=False, delay=0.0)
        ev = threading.Event()
        ev.set()
        res = download_file(f"{base_url}/dirbooks/book1.pdf", tmp_path / "cancel_out", client, cancel_event=ev)
        assert res == "cancelled"
        assert not (tmp_path / "cancel_out" / "book1.pdf").exists()
    finally:
        server.shutdown()


def test_delete_marks_needs_retry_and_redownloads_from_link(tmp_path: Path) -> None:
    server, base_url = _serve_fixtures(tmp_path)
    try:
        app_root = tmp_path / "app"
        mgr = DownloadManager(app_dir=app_root)
        mgr.settings.delay = 0.0
        mgr.save_settings(mgr.settings)

        task = DownloadTask(
            subject="MCS-061 Test",
            url=f"{base_url}/handle/123456789/100/index.html",
            source_label="IGNOU",
            degree="MSc DSA",
            semester="Semester 1",
            site_mode="egyankosh",
            lang="english",
        )
        mgr.save_tasks([task])

        # Initial download
        dl_count = mgr.run_task(task)
        assert dl_count == 1
        st_ok = mgr.get_task_local_status(task)
        assert st_ok.state == "downloaded"
        assert st_ok.valid_files == 1

        # Preview should mark existing item as 'On Disk'
        cands = mgr.scan_task(task)
        assert len(cands) == 1
        from ignou_downloader.organizer import build_task_target_dir
        target_root = build_task_target_dir(mgr.output_dir, task)
        assert check_candidate_local_state(cands[0], target_root, preserve_tree=True) == "On Disk"

        # Simulate deleting the downloaded PDF via the app
        saved_pdfs = list(target_root.rglob("*.pdf"))
        assert len(saved_pdfs) == 1
        saved_pdfs[0].unlink()
        matched = mgr.mark_files_deleted(saved_pdfs)
        assert len(matched) == 1

        st_deleted = mgr.get_task_local_status(task)
        assert st_deleted.state == "needs_retry"
        assert st_deleted.deleted_files == 1

        # Retry directly from recorded manifest URL
        retried = mgr.run_task(task, retry_deleted_only=True)
        assert retried == 1
        assert saved_pdfs[0].exists()
        st_restored = mgr.get_task_local_status(task)
        assert st_restored.state == "downloaded"
        assert st_restored.deleted_files == 0
    finally:
        server.shutdown()


def test_jspui_block_classification_per_block_unit_filter_and_relocation(tmp_path: Path) -> None:
    from ignou_downloader.crawlers.egyankosh import classify_page_title, extract_title
    from bs4 import BeautifulSoup

    # 1. Title classification must not confuse "Unit-1 Building Block" as "block"
    assert classify_page_title("Unit-1 Building Block Diagram") == "unit"
    assert classify_page_title("Unit12 Graphs for Regression") == "unit"
    assert classify_page_title("Block-1 Data Wrangling-I") == "block"

    # 2. DSpace JSPUI heading extraction must ignore "DSpace JSPUI" h1 and strip "<small>Collection home page</small>"
    jspui_html = """
    <html><head><title>eGyanKosh: Block-1 Data Wrangling-I</title></head>
    <body><main>
      <h1>DSpace <small>JSPUI</small></h1>
      <div class="well"><h2>Block-1 Data Wrangling-I <small>Collection home page</small>
        <a class="statisticsLink" href="/handle/123456789/201/statistics">stats</a></h2></div>
    </main></body></html>
    """
    assert extract_title(BeautifulSoup(jspui_html, "lxml"), "https://example/201") == "Block-1 Data Wrangling-I"

    # 3. Serve realistic Semester -> Course -> Block -> Unit hierarchy (one Block-PDF course + one Unit-only course)
    web_root = tmp_path / "web2"
    for h_id in ("sem2", "c1", "c1b1", "c1b1_item", "c1u1", "c2", "c2b1", "c2b2", "c2u1", "c2u2"):
        (web_root / "handle" / "123456789" / h_id).mkdir(parents=True)
    for b_id in ("c1b1_item", "c1u1", "c2u1", "c2u2"):
        (web_root / "bitstream" / "123456789" / b_id).mkdir(parents=True)

    pdf_bytes = _make_valid_pdf_bytes("JSPUI")
    (web_root / "bitstream" / "123456789" / "c1b1_item" / "Block-1.pdf").write_bytes(pdf_bytes)
    (web_root / "bitstream" / "123456789" / "c1u1" / "Unit-1.pdf").write_bytes(pdf_bytes)
    (web_root / "bitstream" / "123456789" / "c2u1" / "Unit-1.pdf").write_bytes(pdf_bytes)
    (web_root / "bitstream" / "123456789" / "c2u2" / "Unit-2.pdf").write_bytes(pdf_bytes)

    (web_root / "handle" / "123456789" / "sem2" / "index.html").write_text(
        """<html><head><title>eGyanKosh: Semester-II</title></head><body><main>
        <h1>DSpace <small>JSPUI</small></h1>
        <div class="well"><h2>Semester-II <small>Community home page</small></h2></div>
        <div class="list-group">
          <a href="/handle/123456789/c1/index.html">MCS-066 Math</a>
          <a href="/handle/123456789/c2/index.html">MCS-067 Data Wrangling</a>
        </div></main></body></html>""",
        encoding="utf-8",
    )
    (web_root / "handle" / "123456789" / "c1" / "index.html").write_text(
        """<html><head><title>eGyanKosh: MCS-066 Math</title></head><body><main>
        <h1>DSpace <small>JSPUI</small></h1>
        <div class="well"><h2>MCS-066 Math <small>Community home page</small></h2></div>
        <div class="list-group"><a href="/handle/123456789/c1b1/index.html">Block-1 Stats</a></div></main></body></html>""",
        encoding="utf-8",
    )
    (web_root / "handle" / "123456789" / "c1b1" / "index.html").write_text(
        """<html><head><title>eGyanKosh: Block-1 Stats</title></head><body><main>
        <h1>DSpace <small>JSPUI</small></h1>
        <div class="well"><h2>Block-1 Stats <small>Collection home page</small></h2></div>
        <table class="table">
          <a href="/handle/123456789/c1b1_item/index.html">Block-1 Stats</a>
          <a href="/handle/123456789/c1u1/index.html">Unit-1 Intro</a>
        </table></main></body></html>""",
        encoding="utf-8",
    )
    (web_root / "handle" / "123456789" / "c2" / "index.html").write_text(
        """<html><head><title>eGyanKosh: MCS-067 Data Wrangling</title></head><body><main>
        <h1>DSpace <small>JSPUI</small></h1>
        <div class="well"><h2>MCS-067 Data Wrangling <small>Community home page</small></h2></div>
        <div class="list-group">
          <a href="/handle/123456789/c2b1/index.html">Block-1 Wrangling-I</a>
          <a href="/handle/123456789/c2b2/index.html">Block-2 Wrangling-II</a>
        </div></main></body></html>""",
        encoding="utf-8",
    )
    (web_root / "handle" / "123456789" / "c2b1" / "index.html").write_text(
        """<html><head><title>eGyanKosh: Block-1 Wrangling-I</title></head><body><main>
        <h1>DSpace <small>JSPUI</small></h1>
        <div class="well"><h2>Block-1 Wrangling-I <small>Collection home page</small></h2></div>
        <table class="table"><a href="/handle/123456789/c2u1/index.html">Unit-1 Profiling</a></table></main></body></html>""",
        encoding="utf-8",
    )
    (web_root / "handle" / "123456789" / "c2b2" / "index.html").write_text(
        """<html><head><title>eGyanKosh: Block-2 Wrangling-II</title></head><body><main>
        <h1>DSpace <small>JSPUI</small></h1>
        <div class="well"><h2>Block-2 Wrangling-II <small>Collection home page</small></h2></div>
        <table class="table"><a href="/handle/123456789/c2u2/index.html">Unit-2 Reshaping</a></table></main></body></html>""",
        encoding="utf-8",
    )
    for item_id, title, pdf_name, col_id in [
        ("c1b1_item", "Block-1 Stats", "Block-1.pdf", "c1b1"),
        ("c1u1", "Unit-1 Intro", "Unit-1.pdf", "c1b1"),
        ("c2u1", "Unit-1 Profiling", "Unit-1.pdf", "c2b1"),
        ("c2u2", "Unit-2 Reshaping", "Unit-2.pdf", "c2b2"),
    ]:
        (web_root / "handle" / "123456789" / item_id / "index.html").write_text(
            f"""<html><head><title>eGyanKosh: {title}</title></head><body><main>
            <h1>DSpace <small>JSPUI</small></h1>
            <table class="table itemDisplayTable">
              <tr><td>Title:</td><td>{title}</td></tr>
              <tr><td>Appears in Collections:</td><td><a href="/handle/123456789/{col_id}/index.html">Parent</a></td></tr>
            </table>
            <div class="panel"><div class="panel-heading">Files in This Item:</div>
            <table class="table panel-body"><a href="/bitstream/123456789/{item_id}/{pdf_name}">{pdf_name}</a></table></div>
            </main></body></html>""",
            encoding="utf-8",
        )

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(web_root))
    srv = _ThreadedHTTPServer(("127.0.0.1", 0), handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        base_u = f"http://127.0.0.1:{srv.server_address[1]}"
        custom_out = tmp_path / "custom_save"
        mgr = DownloadManager(app_dir=tmp_path / "app2")
        mgr.settings.delay = 0.0
        mgr.save_settings(mgr.settings)

        task = DownloadTask(
            subject="Semester-II",
            url=f"{base_u}/handle/123456789/sem2/index.html",
            degree="MSc DSA",
            semester="Semester 2",
            site_mode="egyankosh",
            prefer_block_pdfs=True,
            output_dir=str(custom_out),
        )
        cands = mgr.scan_task(task)
        # MCS-066 keeps Block-1 Stats (skipping c1u1); MCS-067 keeps BOTH Unit-1 & Unit-2 inside Block-1 & Block-2!
        assert len(cands) == 3
        rel_paths = [c.rel_path for c in cands]
        assert ["1_066 Mathematical Foundations 2", "Block-1 Stats"] in rel_paths
        assert ["2_067 Data Wrangling&Visualisation", "Block-1 Wrangling-I"] in rel_paths
        assert ["2_067 Data Wrangling&Visualisation", "Block-2 Wrangling-II"] in rel_paths

        dl = mgr.run_task(task, candidates=cands)
        assert dl == 3
        u1_matches = list(custom_out.rglob("Unit-1.pdf"))
        u2_matches = list(custom_out.rglob("Unit-2.pdf"))
        assert len(u1_matches) == 1
        assert len(u2_matches) == 1
        assert "Block-1 Wrangling-I" in u1_matches[0].parts
        assert "Block-2 Wrangling-II" in u2_matches[0].parts
        assert "DSpace JSPUI" not in str(u1_matches[0])

        # Manifest remembers custom directory locations accurately!
        rem = mgr.get_remembered_urls_map()
        assert len(rem) == 3
        assert all(p.exists() and str(custom_out) in str(p) for p in rem.values())

        # Verify legacy DSpace JSPUI copy is cleanly relocated into Block folder without re-downloading
        sem_root = custom_out / "IGNOU" / "MSc DSA" / "Semester 2"
        legacy_dir = sem_root / "2_067 Data Wrangling&Visualisation" / "DSpace JSPUI" / "Unit-1 Profiling"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        legacy_file = legacy_dir / "Unit-1.pdf"
        u1_matches[0].replace(legacy_file)
        mgr.manifest.relocate_file(u1_matches[0], legacy_file, mgr.output_dir, base_dir=custom_out)
        assert check_candidate_local_state(
            next(c for c in cands if "Unit-1" in c.title),
            sem_root,
            preserve_tree=True,
            remembered_by_url=mgr.get_remembered_urls_map(),
        ) == "Relocate (DSpace -> Block)"

        reloc_dl = mgr.run_task(task, candidates=cands)
        assert reloc_dl == 1
        assert not legacy_file.exists()
        assert len(list(custom_out.rglob("Unit-1.pdf"))) == 1
    finally:
        srv.shutdown()
