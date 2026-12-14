"""Download screen, search and state recovery regression checks."""

import gc
import tkinter as tk
from pathlib import Path

import pytest

from ignou_downloader.gui import DownloaderApp
from ignou_downloader.manager import DownloadManager
from ignou_downloader.models import DownloadTask


def test_interrupted_queue_save(tmp_path, monkeypatch):
    mgr = DownloadManager(tmp_path)
    mgr.save_tasks([DownloadTask(subject="Existing", url="https://example.org/")])
    original = mgr.state_path.read_bytes()
    replace = Path.replace

    def fail_commit(path, target):
        if target == mgr.state_path:
            raise OSError("disk full")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", fail_commit)
    with pytest.raises(OSError, match="disk full"):
        mgr.save_tasks([])
    assert mgr.state_path.read_bytes() == original
    assert mgr.state_path.with_suffix(".json.bak").read_bytes() == original


def test_corrupt_history_preserved(tmp_path):
    mgr = DownloadManager(tmp_path)
    mgr.save_history([{"subject": "First"}])
    mgr.save_history([{"subject": "Second"}])
    mgr.history_path.write_bytes(b'[{')
    assert mgr.load_history() == [{"subject": "First"}]
    mgr.record_history("Third", "", "completed", 1)
    assert next(mgr.history_path.parent.glob("*.corrupt")).read_bytes() == b'[{'
    assert [item["subject"] for item in mgr.load_history()] == ["First", "Third"]


@pytest.fixture
def ui(tmp_path):
    # Collect old Tk variables before the next interpreter is created.
    gc.collect()
    root = tk.Tk()
    root.withdraw()
    try:
        app = DownloaderApp(root, DownloadManager(tmp_path))
        root.update()
        yield app
    finally:
        for timer in root.tk.splitlist(root.tk.call('after', 'info')):
            root.after_cancel(timer)
        root.destroy()


def test_download_screen_and_cancel(ui, monkeypatch):
    assert not ui.options.winfo_manager() and not ui.presets.winfo_manager()
    assert ui._tools_scan_token == 0 and ui._task_snapshot is None
    ui._toggle_options()
    ui._toggle_presets()
    ui._set_running_ui(True, "Scanning")
    assert ui.cancel_button.winfo_manager() == "pack"
    ui._set_running_ui(False, "Ready")
    assert not ui.cancel_button.winfo_manager()
    ui.url_text.insert("1.0", "https://example.org/a\nhttps://example.org/b")
    messages = []
    monkeypatch.setattr("ignou_downloader.gui.messagebox.showinfo", lambda *a, **kw: messages.append(a))
    assert ui._build_dashboard_task() is None and messages
    ui.subject_var.set("Books")
    ui.add_task_from_dashboard()
    ui.root.update()
    assert len([t for t in ui.manager.load_tasks() if t.subject.startswith("Books")]) == 2


def test_cached_filter_and_progress(ui, monkeypatch):
    ui.refresh_task_list()
    monkeypatch.setattr(ui.manager, "get_all_task_statuses", lambda: pytest.fail("disk rescan"))
    ui.task_filter_var.set("Semester")
    ui.refresh_task_list(cached=True)
    ui._pdf_index = [(f"book {i}", 1024, (str(i), ".", "English", "0", str(i))) for i in range(10000)]
    ui.tools_filter_var.set("book 9999")
    ui._filter_pdfs()
    assert len(ui.tools_tree.get_children()) == 1
    assert ui._tools_scan_token == 0
    for i in range(1000):
        ui._file_progress_from_thread("file", i, 1000, "downloading")
    assert ui._latest_progress[1] == 999


def test_download_summary(ui, monkeypatch):
    def run(task, **kw):
        kw["state_callback"](task.subject, task.url, downloaded=4, skipped=1, failed=2)

    monkeypatch.setattr(ui.manager, "run_task", run)
    monkeypatch.setattr(ui, "_safe_update", lambda fn: fn())
    ui._download_worker([DownloadTask(subject="Test", url="https://example.org")])
    assert ui.status_var.get() == "4 saved, 1 skipped, 2 failed"
    assert ui._pdf_index is None

