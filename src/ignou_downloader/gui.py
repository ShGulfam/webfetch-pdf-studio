"""Modern Tkinter/ttk desktop GUI for IGNOU eGyanKosh & Multi-Site Book Downloader."""

from __future__ import annotations

import os
import re
import threading
import time
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __author__, __org__, __url__
from .crawlers import detect_language, is_hindi_text, is_valid_http_url, normalize_url
from .downloader import (
    candidate_target_dir,
    check_candidate_local_state,
    resolve_filename,
)
from .manager import DownloadManager
from .manifest import resolve_record_path
from .models import (
    BUILTIN_PRESETS,
    EXTENSION_GROUPS,
    AppSettings,
    CrawlCandidate,
    DownloadTask,
    normalize_extensions,
)
from .organizer import (
    OrganizeMove,
    apply_reorganization,
    build_task_target_dir,
    find_matching_tasks_for_path,
    plan_reorganization,
    summarize_library,
)
from .pdf_bundler import BundleFile, build_indexed_study_bundle, discover_bundle_files
from .pdf_tools import (
    clean_empty_folders,
    compress_pdf_for_ocr,
    find_broken_files,
    find_duplicate_files,
    find_hindi_pdfs,
    merge_pdfs_with_toc,
    natural_sort_key,
)

STATUS_COLORS = {
    "queued": ("#1e293b", "#94a3b8"),
    "downloaded": ("#14532d", "#86efac"),
    "pending": ("#422006", "#fde047"),
    "empty_no_url": ("#334155", "#cbd5e1"),
    "needs_retry": ("#7c2d12", "#fdba74"),
    "running": ("#1e3a5f", "#93c5fd"),
    "completed": ("#14532d", "#86efac"),
    "no-files": ("#422006", "#fde047"),
    "cancelled": ("#431407", "#fdba74"),
    "aborted": ("#431407", "#fdba74"),
    "failed": ("#450a0a", "#fca5a5"),
}

STATUS_COLORS_LIGHT = {
    "queued": ("#f1f5f9", "#475569"),
    "downloaded": ("#dcfce7", "#15803d"),
    "pending": ("#fef9c3", "#a16207"),
    "empty_no_url": ("#e2e8f0", "#334155"),
    "needs_retry": ("#ffedd5", "#c2410c"),
    "running": ("#dbeafe", "#1d4ed8"),
    "completed": ("#dcfce7", "#15803d"),
    "no-files": ("#fef9c3", "#a16207"),
    "cancelled": ("#ffedd5", "#c2410c"),
    "aborted": ("#ffedd5", "#c2410c"),
    "failed": ("#fee2e2", "#b91c1c"),
}

THEMES = {
    "dark": {
        "bg_root": "#0f172a",
        "bg_hdr": "#1e293b",
        "bg_card": "#1e293b",
        "bg_inner": "#0b1120",
        "border": "#334155",
        "fg_title": "#f1f5f9",
        "fg_text": "#cbd5e1",
        "fg_muted": "#94a3b8",
        "tree_bg": "#1e293b",
        "tree_fg": "#cbd5e1",
        "tree_hdr_bg": "#0f172a",
        "tree_hdr_fg": "#94a3b8",
        "entry_bg": "#0b1120",
        "entry_fg": "#e2e8f0",
        "ghost_bg": "#1e293b",
        "ghost_fg": "#cbd5e1",
        "secondary_bg": "#334155",
        "secondary_fg": "#e2e8f0",
        "tab_bg": "#1e293b",
        "tab_fg": "#94a3b8",
        "tab_sel_bg": "#0f172a",
        "tab_sel_fg": "#f1f5f9",
        "log_bg": "#0b1120",
        "log_fg": "#cbd5e1",
    },
    "light": {
        "bg_root": "#f1f5f9",
        "bg_hdr": "#ffffff",
        "bg_card": "#ffffff",
        "bg_inner": "#f8fafc",
        "border": "#cbd5e1",
        "fg_title": "#0f172a",
        "fg_text": "#1e293b",
        "fg_muted": "#475569",
        "tree_bg": "#ffffff",
        "tree_fg": "#0f172a",
        "tree_hdr_bg": "#e2e8f0",
        "tree_hdr_fg": "#334155",
        "entry_bg": "#ffffff",
        "entry_fg": "#0f172a",
        "ghost_bg": "#ffffff",
        "ghost_fg": "#334155",
        "secondary_bg": "#e2e8f0",
        "secondary_fg": "#1e293b",
        "tab_bg": "#e2e8f0",
        "tab_fg": "#475569",
        "tab_sel_bg": "#ffffff",
        "tab_sel_fg": "#0f172a",
        "log_bg": "#0f172a",
        "log_fg": "#f1f5f9",
    },
}


class DownloaderApp:
    _LOG_MAX_LINES = 5000

    def __init__(self, root: tk.Tk, manager: DownloadManager | None = None) -> None:
        self.root = root
        self.manager = manager or DownloadManager()
        self.root.title("IGNOU eGyanKosh & Multi-Site Book Downloader")
        self.root.geometry(f"{min(1180, root.winfo_screenwidth()-40)}x{min(760, root.winfo_screenheight()-90)}")
        self.root.minsize(1020, 640)

        self.cancel_event = threading.Event()
        self.worker_thread: threading.Thread | None = None
        self.task_states: dict[str, dict] = {}
        self.current_theme = self.manager.settings.theme if self.manager.settings.theme in THEMES else "dark"

        self.task_filter_var = tk.StringVar()
        self.task_degree_filter_var = tk.StringVar(value="All")
        self.task_sem_filter_var = tk.StringVar(value="All")
        self.task_state_filter_var = tk.StringVar(value="All")
        self.history_filter_var = tk.StringVar()
        self.registry_filter_var = tk.StringVar()
        self.registry_status_var = tk.StringVar(value="All")
        self.log_filter_var = tk.StringVar(value="All")
        self.tools_filter_var = tk.StringVar()
        self.tools_lang_var = tk.StringVar(value="All")
        self.merge_output_name_var = tk.StringVar(value="Combined_Study_Material.pdf")

        # Quick-add task form variables (blank degree/semester = auto-detect on eGyanKosh)
        self.subject_var = tk.StringVar()
        self.degree_var = tk.StringVar(value="")
        self.semester_var = tk.StringVar(value="")
        self.source_label_var = tk.StringVar()
        self.task_output_dir_var = tk.StringVar(value="")
        self.site_mode_var = tk.StringVar(value="auto")
        self.ext_preset_var = tk.StringVar(value="PDF Only")
        self.lang_var = tk.StringVar(value="all")
        self.scope_var = tk.StringVar(value="subpath")
        self.depth_var = tk.IntVar(value=5)
        self.include_pat_var = tk.StringVar()
        self.exclude_pat_var = tk.StringVar()
        self.prefer_blocks_var = tk.BooleanVar(value=True)
        self.preserve_tree_var = tk.BooleanVar(value=True)
        self.dest_preview_var = tk.StringVar()

        # Compression variables
        self.comp_dpi_var = tk.IntVar(value=150)
        self.comp_quality_var = tk.IntVar(value=65)
        self.comp_grayscale_var = tk.BooleanVar(value=True)

        # Organizer variables
        self.org_src_var = tk.StringVar()
        self.org_guide_var = tk.StringVar(
            value=str(self.manager.output_dir / "IGNOU" / "MSc DSA" / "MSCDSA-Programme-Guide-2026.pdf")
        )
        self.org_source_label_var = tk.StringVar(value="IGNOU")
        self._planned_moves: list[OrganizeMove] = []

        self.file_start_time = 0.0
        self.run_start_time = 0.0
        self.sort_task_col = ("subject", False)
        self.sort_hist_col = ("time", True)
        self._timers = {}
        self._pdf_index = None
        self._task_snapshot = None
        self._sync_on_open = True
        self._progress_lock = threading.Lock()
        self._latest_progress = None
        self._tasks_dirty = False
        self._pdf_generation = 0
        self._cards: set[tk.Frame] = set()
        self._tools_scan_token = 0

        self._build_ui()
        self.set_theme(self.current_theme, announce=False)
        self._update_dest_preview()
        self._tick_elapsed()
        self._flush_progress()
        self.nb.bind("<<NotebookTabChanged>>", self._on_tab)
        self.root.after_idle(self.url_text.focus_set)
        self.log(f"[ok] Library: {self.manager.output_dir}")

    def _on_tab(self, _event=None):
        tab = self.nb.select()
        if tab == str(self.tab_tasks):
            if self._sync_on_open:
                self.manager.sync_library_folders_to_tasks()
                self._sync_on_open = False
            self.refresh_task_list()
        elif tab == str(self.tab_history):
            self.refresh_history_list()
            self._refresh_registry_list()
        elif tab == str(self.tab_library):
            self._refresh_library_overview()
        elif tab == str(self.tab_tools) and self._pdf_index is None:
            self._refresh_tools_files()

    def _debounce(self, key, callback):
        if key in self._timers:
            self.root.after_cancel(self._timers.pop(key))
        def run():
            self._timers.pop(key, None)
            callback()
        self._timers[key] = self.root.after(160, run)

    # ---------- UI BUILD ----------
    def _build_ui(self) -> None:
        self.style = ttk.Style(self.root)
        try:
            self.style.theme_use("clam")
        except Exception:
            pass

        F = "Segoe UI"
        FB = "Segoe UI Semibold"
        self.style.configure("Accent.TButton", foreground="#ffffff", background="#1d4ed8", padding=(10, 5), borderwidth=0, font=(FB, 9))
        self.style.map("Accent.TButton", background=[("active", "#2563eb"), ("disabled", "#1e40af")])
        self.style.configure("Success.TButton", foreground="#ffffff", background="#14704b", padding=(10, 5), borderwidth=0, font=(FB, 9))
        self.style.map("Success.TButton", background=[("active", "#16a34a"), ("disabled", "#166534")])
        self.style.configure("Danger.TButton", foreground="#ffffff", background="#b91c1c", padding=(10, 5), borderwidth=0, font=(FB, 9))
        self.style.map("Danger.TButton", background=[("active", "#dc2626"), ("disabled", "#7f1d1d")])
        self.style.configure("Ghost.TButton", padding=(9, 5), borderwidth=0, relief="flat", font=(F, 9))
        self.style.configure("Secondary.TButton", padding=(10, 5), borderwidth=0, font=(F, 9))
        self.style.configure("TNotebook", borderwidth=0, tabmargins=(0, 4, 0, 0))
        self.style.configure("TNotebook.Tab", padding=(14, 8), font=(F, 10), expand=(0, 0, 0, 0))
        self.style.map("TNotebook.Tab", padding=[("selected", (14, 8))])
        self.style.layout("TNotebook.Tab", [
            ("Notebook.padding", {"sticky": "nswe", "children": [
                ("Notebook.focus", {"sticky": "nswe", "children": [
                    ("Notebook.label", {"sticky": "nswe"})
                ]})
            ]})
        ])
        self.style.configure("Treeview", rowheight=25, relief="flat", font=(F, 9))
        self.style.configure("Treeview.Heading", relief="flat", font=(FB, 9), padding=4)
        self.style.map("Treeview", background=[("selected", "#2563eb")], foreground=[("selected", "#ffffff")])
        self.style.configure("Horizontal.TProgressbar", background="#1d4ed8", troughcolor="#334155")
        try:
            self.style.layout("File.Horizontal.TProgressbar", self.style.layout("Horizontal.TProgressbar"))
        except Exception:
            pass
        self.style.configure("File.Horizontal.TProgressbar", background="#14704b", troughcolor="#334155")

        self.outer = tk.Frame(self.root)
        self.outer.pack(fill="both", expand=True)

        # Header
        self.hdr = tk.Frame(self.outer, height=48)
        self.hdr.pack(fill="x")
        self.hdr.pack_propagate(False)

        self.hdr_title = tk.Label(self.hdr, text="IGNOU Book Downloader", font=(FB, 13))
        self.hdr_title.pack(side="left", padx=18)
        self.action_buttons = []
        self.status_var = tk.StringVar(value="Ready")
        self.cancel_button = ttk.Button(self.hdr, text="Cancel", style="Danger.TButton", command=self.cancel_operation)
        self.status_lbl = tk.Label(self.hdr, textvariable=self.status_var, font=(F, 9), anchor="w", width=30)

        ttk.Button(self.hdr, text="Open library", style="Ghost.TButton", command=self.open_output_folder).pack(side="right", padx=(0, 16))
        self.theme_toggle_btn = ttk.Button(self.hdr, text="Light mode", style="Ghost.TButton", command=self.toggle_theme)
        self.theme_toggle_btn.pack(side="right", padx=6)
        self.elapsed_label = tk.Label(self.hdr, text="", font=(F, 9), padx=8)
        self.elapsed_label.pack(side="right")
        self.status_lbl.pack(side="left", fill="x", expand=True)

        # Notebook tabs
        self.nb = ttk.Notebook(self.outer)
        self.nb.pack(fill="both", expand=True)

        self.tab_dashboard = self._build_tab_dashboard()
        self.tab_tasks = self._build_tab_tasks()
        self.tab_library = self._build_tab_library()
        self.tab_tools = self._build_tab_tools()
        self.tab_history = self._build_tab_history()
        self.tab_logs = self._build_tab_logs()
        self.tab_settings = self._build_tab_settings()

        # Footer status bar
        self.sbar = tk.Frame(self.outer, height=24)
        self.sbar.pack(fill="x")
        self.sbar.pack_propagate(False)
        self.credit_lbl = tk.Label(
            self.sbar,
            text=f"Developed by {__org__}  •  {__author__}  •  nexliftech.space ↗",
            font=(F, 8, "bold"),
            anchor="w",
            cursor="hand2",
        )
        self.credit_lbl.pack(side="left", padx=10)
        self.credit_lbl.bind("<Button-1>", lambda _e: webbrowser.open_new_tab(__url__))
        self.output_path_var = tk.StringVar(value=f"Library: {self.manager.output_dir.resolve()}")
        self.sbar_lbl = tk.Label(self.sbar, textvariable=self.output_path_var, font=(F, 8), anchor="e")
        self.sbar_lbl.pack(side="right", padx=10)

    def _build_tab_dashboard(self) -> tk.Frame:
        tab = tk.Frame(self.nb)
        self.nb.add(tab, text="New")
        pad = tk.Frame(tab)
        pad.pack(fill="both", expand=True, padx=10, pady=8)

        # Progress card
        pc = self._make_card(pad)
        self.progress_card = pc
        pc_in = tk.Frame(pc)
        pc_in.pack(fill="x", padx=12, pady=8)

        r1 = tk.Frame(pc_in)
        r1.pack(fill="x")
        tk.Label(r1, text="Overall Progress", font=("Segoe UI Semibold", 9)).pack(side="left")
        self.overall_pct = tk.Label(r1, text="0%", fg="#60a5fa", font=("Segoe UI Semibold", 9))
        self.overall_pct.pack(side="right")
        self.overall_info = tk.Label(r1, text="0 / 0 tasks", font=("Segoe UI", 8))
        self.overall_info.pack(side="right", padx=8)
        self.overall_progress = ttk.Progressbar(pc_in, orient="horizontal", mode="determinate", style="Horizontal.TProgressbar")
        self.overall_progress.pack(fill="x", pady=(4, 6))

        ttk.Separator(pc_in, orient="horizontal").pack(fill="x", pady=(0, 6))
        r2 = tk.Frame(pc_in)
        r2.pack(fill="x")
        tk.Label(r2, text="Current Operation / File", font=("Segoe UI Semibold", 9)).pack(side="left")
        self.file_pct = tk.Label(r2, text="", fg="#4ade80", font=("Segoe UI Semibold", 9))
        self.file_pct.pack(side="right")
        self.current_file_progress = ttk.Progressbar(pc_in, orient="horizontal", mode="determinate", style="File.Horizontal.TProgressbar", maximum=1000)
        self.current_file_progress.pack(fill="x", pady=(4, 4))
        self.current_file_label = tk.Label(pc_in, text="— No file in progress —", font=("Segoe UI", 9), anchor="w")
        self.current_file_label.pack(fill="x")
        self.current_file_info = tk.Label(pc_in, text="", font=("Segoe UI", 8), anchor="w")
        self.current_file_info.pack(anchor="w")

        # Structured Quick Add Card
        qa = self._make_card(pad)
        self.download_card = qa
        qa.pack(fill="x", pady=(0, 10))
        qa_in = tk.Frame(qa)
        qa_in.pack(fill="x", padx=24, pady=20)
        tk.Label(qa_in, text="New download", font=("Segoe UI Semibold", 16)).pack(anchor="w")
        tk.Label(qa_in, text="Paste a link from eGyanKosh or another website.", font=("Segoe UI", 10)).pack(anchor="w", pady=(3, 10))
        self.url_text = tk.Text(qa_in, height=2, wrap="word", relief="flat", borderwidth=0,
                                highlightthickness=1, highlightcolor="#3985ed", padx=10, pady=8,
                                font=("Segoe UI", 11), undo=True, tabstyle="wordprocessor")
        self.url_text.pack(fill="x")
        def next_field(event):
            event.widget.tk_focusNext().focus_set()
            return "break"
        self.url_text.bind("<Tab>", next_field)
        def preview(_event):
            self.preview_dashboard_url()
            return "break"
        self.url_text.bind("<Control-Return>", preview)
        destination = tk.Frame(qa_in)
        destination.pack(fill="x", pady=(10, 14))
        ttk.Button(destination, text="Change folder", style="Ghost.TButton", command=self._browse_dashboard_output_dir).pack(side="right")
        ttk.Button(destination, text="Reset", style="Ghost.TButton", command=lambda: self.task_output_dir_var.set("")).pack(side="right", padx=6)
        tk.Label(destination, textvariable=self.dest_preview_var, anchor="w", font=("Segoe UI", 9)).pack(fill="x", expand=True)
        form = self.options = tk.Frame(qa_in)
        for col in (1, 3, 5):
            form.columnconfigure(col, weight=1)

        tk.Label(form, text="Subject / Book:").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(form, textvariable=self.subject_var).grid(row=0, column=1, sticky="ew", padx=(0, 10), pady=3)

        tk.Label(form, text="Degree / Category:").grid(row=0, column=2, sticky="w", padx=(0, 6), pady=3)
        deg_cb = ttk.Combobox(form, textvariable=self.degree_var, values=["", "MSc DSA", "BSc", "BCA", "MCA", "MSc AI", "General"])
        deg_cb.grid(row=0, column=3, sticky="ew", padx=(0, 10), pady=3)

        tk.Label(form, text="Semester / Subfolder:").grid(row=0, column=4, sticky="w", padx=(0, 6), pady=3)
        sem_cb = ttk.Combobox(form, textvariable=self.semester_var, values=["", "Semester 1", "Semester 2", "Semester 3", "Semester 4", "Botany", "1st Year", "2nd Year"])
        sem_cb.grid(row=0, column=5, sticky="ew", pady=3)

        tk.Label(form, text="Site Mode:").grid(row=1, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Combobox(form, textvariable=self.site_mode_var, values=["auto", "egyankosh", "generic_dir", "generic_site", "single_page"], state="readonly").grid(row=1, column=1, sticky="ew", padx=(0, 10), pady=3)

        tk.Label(form, text="File Types:").grid(row=1, column=2, sticky="w", padx=(0, 6), pady=3)
        ttk.Combobox(form, textvariable=self.ext_preset_var, values=list(EXTENSION_GROUPS.keys())).grid(row=1, column=3, sticky="ew", padx=(0, 10), pady=3)

        tk.Label(form, text="Language / Scope:").grid(row=1, column=4, sticky="w", padx=(0, 6), pady=3)
        ls_frame = tk.Frame(form)
        ls_frame.grid(row=1, column=5, sticky="ew", pady=3)
        ttk.Combobox(ls_frame, textvariable=self.lang_var, values=["all", "english", "hindi"], state="readonly", width=9).pack(side="left", padx=(0, 4))
        ttk.Combobox(ls_frame, textvariable=self.scope_var, values=["subpath", "domain", "external_files"], state="readonly", width=12).pack(side="left", padx=(0, 4))
        ttk.Spinbox(ls_frame, from_=0, to=12, textvariable=self.depth_var, width=4).pack(side="left")

        # Bind destination preview updates
        for v in (self.subject_var, self.degree_var, self.semester_var, self.source_label_var, self.task_output_dir_var):
            v.trace_add("write", lambda *_: self._update_dest_preview())
        self.url_text.bind("<<Modified>>", self._link_changed)

        qbr = tk.Frame(qa_in)
        qbr.pack(fill="x", pady=(4, 0))
        flags = tk.Frame(form)
        flags.grid(row=2, columnspan=6, sticky="w", pady=6)
        ttk.Checkbutton(flags, text="Prefer block PDFs", variable=self.prefer_blocks_var).pack(side="left")
        ttk.Checkbutton(flags, text="Keep folder tree", variable=self.preserve_tree_var).pack(side="left", padx=14)
        self.options_button = ttk.Button(qbr, text="Options", style="Ghost.TButton", command=self._toggle_options)
        self.options_button.pack(side="left")
        self.presets_button = ttk.Button(qbr, text="Course presets", style="Ghost.TButton", command=self._toggle_presets)
        self.presets_button.pack(side="left", padx=8)
        b_prev = ttk.Button(qbr, text="Preview files", style="Accent.TButton", command=self.preview_dashboard_url)
        b_prev.pack(side="right")
        b_dl = ttk.Button(qbr, text="Download now", style="Secondary.TButton", command=self.download_dashboard_url)
        b_dl.pack(side="right", padx=8)
        save = ttk.Button(qbr, text="Add to tasks", style="Ghost.TButton", command=self.add_task_from_dashboard)
        save.pack(side="right")
        self.action_buttons.append(save)
        self.form_actions = qbr
        self.action_buttons.extend([b_dl, b_prev])

        # Built-in Presets Card (fully themed!)
        ref = self._make_card(pad)
        self.presets = ref
        ref_in = tk.Frame(ref)
        ref_in.pack(fill="both", expand=True, padx=12, pady=8)

        rh = tk.Frame(ref_in)
        rh.pack(fill="x", pady=(0, 6))
        tk.Label(rh, text="📚 Quick IGNOU MSc DSA Presets", font=("Segoe UI Semibold", 10)).pack(side="left")
        ttk.Button(rh, text="➕ Add Selected Preset", style="Accent.TButton", command=self._add_selected_preset).pack(side="right")
        ttk.Button(rh, text="▶ Fill Form", style="Ghost.TButton", command=self._fill_selected_preset).pack(side="right", padx=(0, 6))

        self.preset_tree = ttk.Treeview(ref_in, columns=("degree", "semester", "subject", "url"), show="headings", height=6)
        for col, title, w in [
            ("degree", "Degree", 100),
            ("semester", "Semester", 110),
            ("subject", "Subject", 260),
            ("url", "Collection URL", 460),
        ]:
            self.preset_tree.heading(col, text=title)
            self.preset_tree.column(col, width=w, stretch=(col in ("subject", "url")))
        for p in BUILTIN_PRESETS:
            self.preset_tree.insert("", "end", values=(p["degree"], p["semester"], p["subject"], p["url"]))
        scroll = ttk.Scrollbar(ref_in, orient="vertical", command=self.preset_tree.yview)
        scroll.pack(side="right", fill="y")
        self.preset_tree.configure(yscrollcommand=scroll.set)
        self.preset_tree.pack(fill="both", expand=True)
        self.preset_tree.bind("<Double-1>", lambda _e: self._fill_selected_preset())

        return tab

    def _toggle_options(self):
        if self.options.winfo_manager():
            self.options.pack_forget()
            self.options_button.configure(text="Options")
        else:
            self.options.pack(fill="x", before=self.form_actions, pady=(0, 8))
            self.options_button.configure(text="Hide options")

    def _toggle_presets(self):
        if self.presets.winfo_manager():
            self.presets.pack_forget()
            self.presets_button.configure(text="Course presets")
        else:
            self.presets.pack(fill="both", expand=True)
            self.presets_button.configure(text="Hide presets")

    def _build_tab_tasks(self) -> tk.Frame:
        tab = tk.Frame(self.nb)
        self.nb.add(tab, text="Tasks")
        pad = tk.Frame(tab)
        pad.pack(fill="both", expand=True, padx=10, pady=8)

        card = self._make_card(pad)
        card.pack(fill="both", expand=True)

        top = tk.Frame(card)
        top.pack(fill="x", padx=10, pady=(8, 4))
        tk.Label(top, text="🔎 Search:", font=("Segoe UI Semibold", 9)).pack(side="left")
        ttk.Entry(top, textvariable=self.task_filter_var, width=18).pack(side="left", padx=(4, 10))
        self.task_filter_var.trace_add("write", lambda *_: self._debounce("tasks", lambda: self.refresh_task_list(cached=True)))

        tk.Label(top, text="Degree:", font=("Segoe UI Semibold", 9)).pack(side="left")
        self.task_degree_combo = ttk.Combobox(top, textvariable=self.task_degree_filter_var, values=["All"], state="readonly", width=11)
        self.task_degree_combo.pack(side="left", padx=(4, 10))
        self.task_degree_filter_var.trace_add("write", lambda *_: self._debounce("tasks", lambda: self.refresh_task_list(cached=True)))

        tk.Label(top, text="Semester:", font=("Segoe UI Semibold", 9)).pack(side="left")
        self.task_sem_combo = ttk.Combobox(top, textvariable=self.task_sem_filter_var, values=["All"], state="readonly", width=12)
        self.task_sem_combo.pack(side="left", padx=(4, 10))
        self.task_sem_filter_var.trace_add("write", lambda *_: self._debounce("tasks", lambda: self.refresh_task_list(cached=True)))

        tk.Label(top, text="Local State:", font=("Segoe UI Semibold", 9)).pack(side="left")
        ttk.Combobox(
            top,
            textvariable=self.task_state_filter_var,
            values=["All", "Yet to Download / Needs Retry", "Downloaded Only"],
            state="readonly",
            width=24,
        ).pack(side="left", padx=(4, 0))
        self.task_state_filter_var.trace_add("write", lambda *_: self._debounce("tasks", lambda: self.refresh_task_list(cached=True)))

        top2 = tk.Frame(card)
        top2.pack(fill="x", padx=10, pady=(2, 8))
        for label, command in [
            ("Download selected", self.download_selected), ("Preview", self.preview_selected_task),
            ("Edit", self._edit_selected_task_ui), ("Retry filtered", self.retry_filtered_pending),
            ("Retry pending", self.retry_pending_tasks), ("Sync folders", self._sync_folders_ui),
            ("Load presets", self._load_default_tasks), ("Remove", self.remove_selected),
        ]:
            style = "Accent.TButton" if label == "Download selected" else "Ghost.TButton"
            button = ttk.Button(top2, text=label, style=style, command=command)
            button.pack(side="left", padx=(0, 5))
            self.action_buttons.append(button)

        tree_wrap = tk.Frame(card)
        tree_wrap.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        cols = ("subject", "degree", "semester", "local_status", "target_folder", "mode", "url", "status", "found", "downloaded", "skipped", "failed")
        self.task_tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", selectmode="extended")
        headings = [
            ("subject", "Subject", 180, "w"),
            ("degree", "Degree", 80, "center"),
            ("semester", "Semester", 90, "center"),
            ("local_status", "Local Status", 150, "w"),
            ("target_folder", "Mapped Folder", 220, "w"),
            ("mode", "Mode", 75, "center"),
            ("url", "Source URL", 210, "w"),
            ("status", "Last Run", 85, "center"),
            ("found", "Found", 50, "center"),
            ("downloaded", "DL", 45, "center"),
            ("skipped", "Skip", 45, "center"),
            ("failed", "Fail", 45, "center"),
        ]
        for col, lbl, w, anc in headings:
            self.task_tree.heading(col, text=lbl, command=lambda c=col: self._sort_tree(self.task_tree, c, is_task=True))
            self.task_tree.column(col, width=w, anchor=anc, stretch=(col in ("subject", "target_folder", "url")))
        self.task_tree.bind("<Double-1>", lambda _e: self._edit_selected_task_ui())

        vs = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.task_tree.yview)
        hs = ttk.Scrollbar(tree_wrap, orient="horizontal", command=self.task_tree.xview)
        self.task_tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        self.task_tree.grid(row=0, column=0, sticky="nsew")
        vs.grid(row=0, column=1, sticky="ns")
        hs.grid(row=1, column=0, sticky="ew")
        tree_wrap.grid_rowconfigure(0, weight=1)
        tree_wrap.grid_columnconfigure(0, weight=1)
        return tab

    def _build_tab_library(self) -> tk.Frame:
        tab = tk.Frame(self.nb)
        self.nb.add(tab, text="Library")
        pad = tk.Frame(tab)
        pad.pack(fill="both", expand=True, padx=10, pady=8)

        # Top: Structured library tree
        lib_card = self._make_card(pad)
        lib_card.pack(fill="both", expand=True, pady=(0, 8))

        lh = tk.Frame(lib_card)
        lh.pack(fill="x", padx=10, pady=8)
        tk.Label(lh, text="📚 Structured Library Overview (BSc, MSc DSA Semesters, Other Sites)", font=("Segoe UI Semibold", 10)).pack(side="left")
        ttk.Button(lh, text="📂 Open Selected", style="Secondary.TButton", command=self._open_selected_library_folder).pack(side="right", padx=(4, 0))
        ttk.Button(lh, text="🔄 Refresh", style="Ghost.TButton", command=self._refresh_library_overview).pack(side="right")

        self.lib_tree = ttk.Treeview(lib_card, columns=("source", "degree", "section", "files", "size", "path"), show="headings", height=7)
        for col, lbl, w, anc in [
            ("source", "Source", 110, "w"),
            ("degree", "Degree / Site", 160, "w"),
            ("section", "Semester / Subject", 220, "w"),
            ("files", "Files", 80, "center"),
            ("size", "Size (MB)", 95, "center"),
            ("path", "Folder Path", 420, "w"),
        ]:
            self.lib_tree.heading(col, text=lbl)
            self.lib_tree.column(col, width=w, anchor=anc, stretch=(col in ("section", "path")))
        self.lib_tree.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.lib_tree.bind("<Double-1>", lambda _e: self._open_selected_library_folder())

        # Bottom: Re-organizer
        org_card = self._make_card(pad)
        org_card.pack(fill="both", expand=True)
        oh = tk.Frame(org_card)
        oh.pack(fill="x", padx=10, pady=8)
        tk.Label(oh, text="🧹 Auto-Classify & Sort Unsorted Folder into Library", font=("Segoe UI Semibold", 10)).pack(side="left")

        of = tk.Frame(org_card)
        of.pack(fill="x", padx=10)
        of.columnconfigure(1, weight=1)
        of.columnconfigure(4, weight=1)

        tk.Label(of, text="Source Folder:").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(of, textvariable=self.org_src_var).grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Button(of, text="Browse", style="Ghost.TButton", command=self._browse_org_src).grid(row=0, column=2, padx=(4, 12), pady=3)

        tk.Label(of, text="Guide PDF (opt):").grid(row=0, column=3, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(of, textvariable=self.org_guide_var).grid(row=0, column=4, sticky="ew", pady=3)
        ttk.Button(of, text="Browse", style="Ghost.TButton", command=self._browse_org_guide).grid(row=0, column=5, padx=(4, 0), pady=3)

        ob = tk.Frame(org_card)
        ob.pack(fill="x", padx=10, pady=6)
        tk.Label(ob, text="Target Source Folder:").pack(side="left")
        ttk.Combobox(ob, textvariable=self.org_source_label_var, values=["IGNOU", "Other_Sites"], width=14).pack(side="left", padx=6)
        ttk.Button(ob, text="✔ Apply Moves", style="Success.TButton", command=self._apply_organize_plan).pack(side="right")
        ttk.Button(ob, text="🔎 Preview Sort Plan", style="Accent.TButton", command=self._preview_organize_plan).pack(side="right", padx=(0, 6))

        self.org_tree = ttk.Treeview(org_card, columns=("file", "dest", "reason"), show="headings", height=6)
        for col, lbl, w in [("file", "Source File", 260), ("dest", "Planned Library Path", 480), ("reason", "Match Rule", 200)]:
            self.org_tree.heading(col, text=lbl)
            self.org_tree.column(col, width=w, stretch=True)
        self.org_tree.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        return tab

    def _build_tab_tools(self) -> tk.Frame:
        tab = tk.Frame(self.nb)
        self.nb.add(tab, text="PDF tools")
        pad = tk.Frame(tab)
        pad.pack(fill="both", expand=True, padx=10, pady=8)

        card = self._make_card(pad)
        card.pack(fill="both", expand=True, pady=(0, 8))

        top = tk.Frame(card)
        top.pack(fill="x", padx=10, pady=8)
        tk.Label(top, text="🔎 Search:", font=("Segoe UI Semibold", 9)).pack(side="left")
        ttk.Entry(top, textvariable=self.tools_filter_var, width=22).pack(side="left", padx=(6, 12))
        self.tools_filter_var.trace_add("write", lambda *_: self._debounce("pdf", self._filter_pdfs))

        tk.Label(top, text="Language:", font=("Segoe UI Semibold", 9)).pack(side="left")
        ttk.Combobox(top, textvariable=self.tools_lang_var, values=["All", "English", "Hindi"], state="readonly", width=10).pack(side="left", padx=(6, 12))
        self.tools_lang_var.trace_add("write", lambda *_: self._debounce("pdf", self._filter_pdfs))

        ttk.Button(top, text="🔄 Refresh Files", style="Ghost.TButton", command=self._refresh_tools_files).pack(side="left")
        self.tools_count_var = tk.StringVar(value="Scanning...")
        tk.Label(top, textvariable=self.tools_count_var, font=("Segoe UI", 9)).pack(side="right", padx=6)

        tf = tk.Frame(card)
        tf.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.tools_tree = ttk.Treeview(tf, columns=("filename", "folder", "lang", "size", "path"), show="headings", selectmode="extended")
        for col, lbl, w, anc in [
            ("filename", "Filename", 260, "w"),
            ("folder", "Degree / Semester / Subject", 320, "w"),
            ("lang", "Language", 85, "center"),
            ("size", "Size (MB)", 85, "center"),
            ("path", "Full Path", 340, "w"),
        ]:
            self.tools_tree.heading(col, text=lbl)
            self.tools_tree.column(col, width=w, anchor=anc, stretch=(col in ("filename", "folder", "path")))

        vs = ttk.Scrollbar(tf, orient="vertical", command=self.tools_tree.yview)
        hs = ttk.Scrollbar(tf, orient="horizontal", command=self.tools_tree.xview)
        self.tools_tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        self.tools_tree.grid(row=0, column=0, sticky="nsew")
        vs.grid(row=0, column=1, sticky="ns")
        hs.grid(row=1, column=0, sticky="ew")
        tf.grid_rowconfigure(0, weight=1)
        tf.grid_columnconfigure(0, weight=1)

        bot = ttk.Notebook(pad)
        bot.pack(fill="x", before=card, side="bottom")

        # Cleanup box
        cbox = self._make_card(bot)
        bot.add(cbox, text="Cleanup")
        cin = tk.Frame(cbox)
        cin.pack(fill="both", expand=True, padx=10, pady=8)
        cb = tk.Frame(cin)
        cb.pack(fill="x")
        ttk.Button(cb, text="Delete Selected", style="Danger.TButton", command=self._delete_selected_files).pack(side="left", padx=(0, 4))
        ttk.Button(cb, text="Delete Hindi", style="Danger.TButton", command=self._delete_hindi_files).pack(side="left", padx=(0, 4))
        ttk.Button(cb, text="Clean Corrupt", style="Ghost.TButton", command=self._delete_broken_files).pack(side="left", padx=(0, 4))
        ttk.Button(cb, text="Find Duplicates", style="Ghost.TButton", command=self._find_duplicates_ui).pack(side="left")

        # Merge & Professional Indexed Bundler box
        mbox = self._make_card(bot)
        bot.insert(0, mbox, text="Merge and bundle")
        min_f = tk.Frame(mbox)
        min_f.pack(fill="both", expand=True, padx=10, pady=8)
        mr = tk.Frame(min_f)
        mr.pack(fill="x")
        ttk.Entry(mr, textvariable=self.merge_output_name_var, width=20).pack(side="left", padx=(0, 6))
        ttk.Button(mr, text="Merge Selected", style="Ghost.TButton", command=self._merge_selected_pdfs).pack(side="left", padx=(0, 4))
        b_bnd = ttk.Button(mr, text="📚 Indexed Bundle Studio…", style="Accent.TButton", command=self._open_bundle_builder_modal)
        b_bnd.pack(side="left")
        self.action_buttons.append(b_bnd)

        # OCR Compression box
        comp_box = self._make_card(bot)
        bot.insert(1, comp_box, text="Compress")
        bot.select(mbox)
        comp_in = tk.Frame(comp_box)
        comp_in.pack(fill="both", expand=True, padx=10, pady=8)
        cr = tk.Frame(comp_in)
        cr.pack(fill="x")
        tk.Label(cr, text="DPI:").pack(side="left")
        ttk.Spinbox(cr, from_=72, to=300, textvariable=self.comp_dpi_var, width=5).pack(side="left", padx=(2, 6))
        tk.Label(cr, text="Q:").pack(side="left")
        ttk.Spinbox(cr, from_=20, to=95, textvariable=self.comp_quality_var, width=4).pack(side="left", padx=(2, 6))
        ttk.Checkbutton(cr, text="Gray", variable=self.comp_grayscale_var).pack(side="left", padx=(0, 6))
        ttk.Button(cr, text="Compress Selected", style="Success.TButton", command=self._compress_selected_pdfs).pack(side="left")


        return tab

    def _build_tab_history(self) -> tk.Frame:
        tab = tk.Frame(self.nb)
        self.nb.add(tab, text="History")
        pad = tk.Frame(tab)
        pad.pack(fill="both", expand=True, padx=10, pady=8)

        # Top: Remembered Downloaded Files Registry
        reg_card = self._make_card(pad)
        reg_card.pack(fill="both", expand=True, pady=(0, 8))

        rt = tk.Frame(reg_card)
        rt.pack(fill="x", padx=10, pady=8)
        tk.Label(rt, text="📦 Remembered Downloaded Files & Locations", font=("Segoe UI Semibold", 10)).pack(side="left", padx=(0, 12))
        tk.Label(rt, text="🔎", font=("Segoe UI", 9)).pack(side="left")
        ttk.Entry(rt, textvariable=self.registry_filter_var, width=24).pack(side="left", padx=(4, 8))
        self.registry_filter_var.trace_add("write", lambda *_: self._debounce("registry", self._refresh_registry_list))
        ttk.Combobox(rt, textvariable=self.registry_status_var, values=["All", "downloaded", "missing", "deleted"], state="readonly", width=12).pack(side="left", padx=(0, 8))
        self.registry_status_var.trace_add("write", lambda *_: self._debounce("registry", self._refresh_registry_list))
        self.registry_count_var = tk.StringVar(value="0 tracked")
        tk.Label(rt, textvariable=self.registry_count_var, font=("Segoe UI", 8)).pack(side="left", padx=6)

        ttk.Button(rt, text="📂 Open Location", style="Secondary.TButton", command=self._open_selected_registry_item).pack(side="right", padx=(4, 0))
        ttk.Button(rt, text="🔄 Sync & Verify Disk", style="Accent.TButton", command=self._sync_registry_ui).pack(side="right")

        rf = tk.Frame(reg_card)
        rf.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.registry_tree = ttk.Treeview(
            rf,
            columns=("file", "status", "size", "task", "location", "url", "updated"),
            show="headings",
            height=8,
        )
        for col, lbl, w, anc in [
            ("file", "File Name", 180, "w"),
            ("status", "Status", 90, "center"),
            ("size", "Size (MB)", 75, "center"),
            ("task", "Task / Subject", 170, "w"),
            ("location", "Saved Location on Disk", 320, "w"),
            ("url", "Source File URL", 210, "w"),
            ("updated", "Updated", 130, "w"),
        ]:
            self.registry_tree.heading(col, text=lbl)
            self.registry_tree.column(col, width=w, anchor=anc, stretch=(col in ("location", "url", "task")))
        rvs = ttk.Scrollbar(rf, orient="vertical", command=self.registry_tree.yview)
        rhs = ttk.Scrollbar(rf, orient="horizontal", command=self.registry_tree.xview)
        self.registry_tree.configure(yscrollcommand=rvs.set, xscrollcommand=rhs.set)
        self.registry_tree.grid(row=0, column=0, sticky="nsew")
        rvs.grid(row=0, column=1, sticky="ns")
        rhs.grid(row=1, column=0, sticky="ew")
        rf.grid_rowconfigure(0, weight=1)
        rf.grid_columnconfigure(0, weight=1)
        self.registry_tree.bind("<Double-1>", lambda _e: self._open_selected_registry_item())

        # Bottom: Run History Log
        card = self._make_card(pad)
        card.pack(fill="both", expand=True)

        top = tk.Frame(card)
        top.pack(fill="x", padx=10, pady=8)
        tk.Label(top, text="🕒 Download Run History", font=("Segoe UI Semibold", 10)).pack(side="left", padx=(0, 12))
        tk.Label(top, text="🔎 Search:", font=("Segoe UI Semibold", 9)).pack(side="left")
        ttk.Entry(top, textvariable=self.history_filter_var, width=32).pack(side="left", padx=6)
        self.history_filter_var.trace_add("write", lambda *_: self._debounce("history", self.refresh_history_list))

        tf = tk.Frame(card)
        tf.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.history_tree = ttk.Treeview(tf, columns=("time", "subject", "status", "count", "details"), show="headings", height=6)
        for col, lbl, w, anc in [
            ("time", "Timestamp", 160, "w"),
            ("subject", "Subject", 200, "w"),
            ("status", "Status", 100, "center"),
            ("count", "Downloaded", 90, "center"),
            ("details", "Details", 480, "w"),
        ]:
            self.history_tree.heading(col, text=lbl, command=lambda c=col: self._sort_tree(self.history_tree, c, is_task=False))
            self.history_tree.column(col, width=w, anchor=anc, stretch=(col == "details"))
        vs = ttk.Scrollbar(tf, orient="vertical", command=self.history_tree.yview)
        self.history_tree.configure(yscrollcommand=vs.set)
        self.history_tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")
        return tab

    def _build_tab_logs(self) -> tk.Frame:
        tab = tk.Frame(self.nb)
        self.nb.add(tab, text="Logs")
        pad = tk.Frame(tab)
        pad.pack(fill="both", expand=True, padx=10, pady=8)
        card = self._make_card(pad)
        card.pack(fill="both", expand=True)

        top = tk.Frame(card)
        top.pack(fill="x", padx=10, pady=8)
        tk.Label(top, text="Level:", font=("Segoe UI Semibold", 9)).pack(side="left")
        ttk.Combobox(top, textvariable=self.log_filter_var, values=["All", "ok", "down", "skip", "warn", "error", "cancel", "scan", "info"], state="readonly", width=10).pack(side="left", padx=6)
        self.log_filter_var.trace_add("write", lambda *_: self._apply_log_filter())
        self.log_line_var = tk.StringVar(value="0 lines")
        tk.Label(top, textvariable=self.log_line_var, font=("Segoe UI", 8)).pack(side="left", padx=8)
        self.log_autoscroll_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="Auto-scroll", variable=self.log_autoscroll_var).pack(side="left", padx=8)
        ttk.Button(top, text="📋 Copy All", style="Ghost.TButton", command=self._copy_log).pack(side="right", padx=(4, 0))
        ttk.Button(top, text="🗑 Clear", style="Ghost.TButton", command=self._clear_log).pack(side="right")

        lf = tk.Frame(card)
        lf.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.log_text = tk.Text(lf, wrap="word", relief="flat", borderwidth=0, font=("Consolas", 10), padx=10, pady=8)
        for tag, color in [
            ("time", "#64748b"),
            ("ok", "#4ade80"),
            ("down", "#60a5fa"),
            ("skip", "#c4b5fd"),
            ("warn", "#fbbf24"),
            ("error", "#f87171"),
            ("cancel", "#fb923c"),
            ("scan", "#22d3ee"),
            ("info", "#94a3b8"),
        ]:
            self.log_text.tag_configure(tag, foreground=color)
        self.log_text.configure(state="disabled")
        vs = ttk.Scrollbar(lf, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=vs.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")
        return tab

    def _build_tab_settings(self) -> tk.Frame:
        tab = tk.Frame(self.nb)
        self.nb.add(tab, text="Settings")
        pad = tk.Frame(tab)
        pad.pack(fill="both", expand=True, padx=10, pady=8)
        card = self._make_card(pad)
        card.pack(fill="x")
        card.columnconfigure(1, weight=1)

        s = self.manager.settings
        self.set_output_var = tk.StringVar(value=str(self.manager.output_dir.resolve()))
        self.set_delay_var = tk.DoubleVar(value=s.delay)
        self.set_crawl_workers_var = tk.IntVar(value=s.crawl_workers)
        self.set_dl_workers_var = tk.IntVar(value=s.download_workers)
        self.set_timeout_var = tk.IntVar(value=s.timeout)
        self.set_verify_ssl_var = tk.BooleanVar(value=s.verify_ssl)
        self.set_robots_var = tk.BooleanVar(value=s.respect_robots)

        tk.Label(card, text="Library Root Directory:", font=("Segoe UI Semibold", 9)).grid(row=0, column=0, sticky="w", padx=14, pady=8)
        odf = tk.Frame(card)
        odf.grid(row=0, column=1, sticky="ew", padx=14, pady=8)
        ttk.Entry(odf, textvariable=self.set_output_var).pack(side="left", fill="x", expand=True)
        ttk.Button(odf, text="Browse", style="Ghost.TButton", command=self._browse_output_dir).pack(side="left", padx=(6, 0))

        tk.Label(card, text="Delay Between Downloads (s):", font=("Segoe UI Semibold", 9)).grid(row=1, column=0, sticky="w", padx=14, pady=8)
        ttk.Spinbox(card, from_=0.0, to=10.0, increment=0.1, textvariable=self.set_delay_var, width=10).grid(row=1, column=1, sticky="w", padx=14, pady=8)

        tk.Label(card, text="Concurrent Crawl / Download Workers:", font=("Segoe UI Semibold", 9)).grid(row=2, column=0, sticky="w", padx=14, pady=8)
        wf = tk.Frame(card)
        wf.grid(row=2, column=1, sticky="w", padx=14, pady=8)
        ttk.Label(wf, text="Crawl:").pack(side="left")
        ttk.Spinbox(wf, from_=1, to=16, textvariable=self.set_crawl_workers_var, width=5).pack(side="left", padx=(4, 14))
        ttk.Label(wf, text="Download:").pack(side="left")
        ttk.Spinbox(wf, from_=1, to=12, textvariable=self.set_dl_workers_var, width=5).pack(side="left", padx=(4, 14))
        ttk.Label(wf, text="Timeout (s):").pack(side="left")
        ttk.Spinbox(wf, from_=5, to=120, textvariable=self.set_timeout_var, width=5).pack(side="left", padx=4)

        tk.Label(card, text="Network & Politeness:", font=("Segoe UI Semibold", 9)).grid(row=3, column=0, sticky="w", padx=14, pady=8)
        nf = tk.Frame(card)
        nf.grid(row=3, column=1, sticky="w", padx=14, pady=8)
        ttk.Checkbutton(nf, text="Verify SSL Certificates", variable=self.set_verify_ssl_var).pack(side="left", padx=(0, 16))
        ttk.Checkbutton(nf, text="Respect robots.txt on generic sites", variable=self.set_robots_var).pack(side="left")

        tk.Label(card, text="Appearance:", font=("Segoe UI Semibold", 9)).grid(row=4, column=0, sticky="w", padx=14, pady=8)
        ttk.Button(card, text="🌙 / ☀️ Toggle Dark / Light Theme", style="Ghost.TButton", command=self.toggle_theme).grid(row=4, column=1, sticky="w", padx=14, pady=8)

        ttk.Button(card, text="💾 Save & Apply Settings", style="Accent.TButton", command=self._save_settings_ui).grid(row=5, column=1, sticky="e", padx=14, pady=12)
        return tab

    def _make_card(self, parent: tk.Widget) -> tk.Frame:
        card = tk.Frame(parent, highlightthickness=1)
        self._cards.add(card)
        return card

    # ---------- THEMING ----------
    def toggle_theme(self) -> None:
        self.set_theme("light" if self.current_theme == "dark" else "dark")

    def set_theme(self, name: str, announce: bool = True) -> None:
        if name not in THEMES:
            return
        self.current_theme = name
        t = THEMES[name]
        self.theme_toggle_btn.configure(text="Light mode" if name == "dark" else "Dark mode")

        self.style.configure("TFrame", background=t["bg_root"])
        for style in ("TNotebook", "TNotebook.Tab", "Ghost.TButton", "Secondary.TButton"):
            color = t["bg_root"] if style.startswith("TNotebook") else t["bg_card"]
            self.style.configure(style, bordercolor=color, lightcolor=color, darkcolor=color)
        for style in ("Ghost.TButton", "Secondary.TButton"):
            self.style.map(style, background=[("active", t["tree_hdr_bg"])],
                           foreground=[("disabled", t["fg_muted"]), ("active", t["fg_title"])])
        self.style.map("TCombobox", fieldbackground=[("readonly", t["entry_bg"])],
                       foreground=[("readonly", t["entry_fg"])])
        self.style.configure("TLabel", background=t["bg_card"], foreground=t["fg_text"])

        self.style.configure("TLabel", background=t["bg_root"], foreground=t["fg_text"])
        self.style.configure("Ghost.TButton", foreground=t["ghost_fg"], background=t["ghost_bg"])
        self.style.configure("Secondary.TButton", foreground=t["secondary_fg"], background=t["secondary_bg"])
        self.style.configure("TNotebook", background=t["bg_root"])
        self.style.configure("TNotebook.Tab", background=t["bg_root"], foreground=t["tab_fg"])
        self.style.map("TNotebook.Tab", background=[("selected", t["bg_card"]), ("active", t["bg_card"])], foreground=[("selected", "#93c5fd" if name == "dark" else "#1d4ed8")])
        self.style.configure("Treeview", background=t["tree_bg"], fieldbackground=t["tree_bg"], foreground=t["tree_fg"], bordercolor=t["border"])
        self.style.configure("Treeview.Heading", background=t["tree_hdr_bg"], foreground=t["tree_hdr_fg"])
        self.style.configure("TEntry", fieldbackground=t["entry_bg"], foreground=t["entry_fg"], insertcolor=t["entry_fg"])
        self.style.configure("TCombobox", fieldbackground=t["entry_bg"], foreground=t["entry_fg"])
        self.style.configure("TSpinbox", fieldbackground=t["entry_bg"], foreground=t["entry_fg"])
        self.style.configure("TCheckbutton", background=t["bg_card"], foreground=t["fg_text"])

        self.root.configure(bg=t["bg_root"])

        def _walk(w: tk.Widget, inside_card: bool = False) -> None:
            cls = w.winfo_class()
            is_card = w in self._cards
            bg = t["bg_card"] if (inside_card or is_card) else t["bg_root"]
            if w in (self.hdr, self.sbar):
                bg = t["bg_hdr"]
            try:
                if cls == "Frame":
                    w.configure(bg=bg)
                    if is_card:
                        w.configure(highlightbackground=t["border"])
                elif cls == "Label":
                    parent_bg = t["bg_hdr"] if w.master in (self.hdr, self.sbar) else bg
                    w.configure(bg=parent_bg, fg=t["fg_title"] if w == self.hdr_title else t["fg_text"])
                    if w == self.credit_lbl:
                        w.configure(fg="#38bdf8" if name == "dark" else "#0369a1")
                elif cls == "Text":
                    if w == self.log_text:
                        w.configure(bg=t["log_bg"], fg=t["log_fg"], insertbackground=t["log_fg"])
                    else:
                        w.configure(bg=t["entry_bg"], fg=t["entry_fg"], insertbackground=t["entry_fg"], highlightbackground=t["border"])
            except Exception:
                pass
            for ch in w.winfo_children():
                _walk(ch, inside_card=(inside_card or is_card))

        _walk(self.outer)
        palette = STATUS_COLORS if name == "dark" else STATUS_COLORS_LIGHT
        for st, (bg, fg) in palette.items():
            if st in ("downloaded", "completed", "queued", "pending", "empty_no_url"):
                bg, fg = t["tree_bg"], t["tree_fg"]
            self.task_tree.tag_configure(st, background=bg, foreground=fg)
            self.history_tree.tag_configure(st, background=bg, foreground=fg)
            if hasattr(self, "registry_tree"):
                self.registry_tree.tag_configure(st, background=bg, foreground=fg)
        if hasattr(self, "registry_tree"):
            miss_col = STATUS_COLORS["needs_retry"] if name == "dark" else STATUS_COLORS_LIGHT["needs_retry"]
            self.registry_tree.tag_configure("missing", background=miss_col[0], foreground=miss_col[1])
            del_col = STATUS_COLORS["failed"] if name == "dark" else STATUS_COLORS_LIGHT["failed"]
            self.registry_tree.tag_configure("deleted", background=del_col[0], foreground=del_col[1])

        if announce:
            self.log(f"[ok] Theme switched to {name.upper()}")

    # ---------- FORM & TASK MANAGEMENT ----------
    def _browse_dashboard_output_dir(self) -> None:
        initial = self.task_output_dir_var.get().strip() or str(self.manager.output_dir.resolve())
        p = filedialog.askdirectory(initialdir=initial, title="Select Target Directory (Leave blank for Default)")
        if p:
            self.task_output_dir_var.set(p)

    def _build_dashboard_task(self, require_subject: bool = False) -> DownloadTask | None:
        subject = self.subject_var.get().strip()
        urls_raw = self.url_text.get("1.0", "end").strip()
        if require_subject and not subject:
            messagebox.showerror("Missing Subject", "Enter a Subject / Book title.", parent=self.root)
            return None
        urls = [u.strip() for u in re.split(r"[\r\n,;]+", urls_raw) if u.strip()]
        if not urls:
            messagebox.showerror("Missing URL", "Enter at least one valid URL.", parent=self.root)
            return None
        invalid = [u for u in urls if not is_valid_http_url(u)]
        if invalid:
            messagebox.showerror("Invalid URL", f"Invalid http(s) URL:\n{invalid[0]}", parent=self.root)
            return None

        try:
            depth = self.depth_var.get()
            if not 0 <= depth <= 12:
                raise ValueError
        except (ValueError, tk.TclError):
            if not self.options.winfo_manager():
                self._toggle_options()
            messagebox.showerror("Invalid depth", "Choose a crawl depth from 0 to 12.", parent=self.root)
            return None
        ext_key = self.ext_preset_var.get().strip()
        exts = EXTENSION_GROUPS.get(ext_key) or normalize_extensions(ext_key)
        if len(urls) > 1:
            messagebox.showinfo("Multiple links", "Use Add to tasks to queue multiple links, or enter one link to preview or download.", parent=self.root)
            return None
        return DownloadTask(
            subject=subject,
            url=urls[0],
            site_mode=self.site_mode_var.get(),
            source_label=self.source_label_var.get().strip(),
            degree=self.degree_var.get().strip(),
            semester=self.semester_var.get().strip(),
            lang=self.lang_var.get(),
            extensions=exts,
            scope=self.scope_var.get(),
            max_depth=depth,
            include_pattern=self.include_pat_var.get().strip(),
            exclude_pattern=self.exclude_pat_var.get().strip(),
            preserve_tree=bool(self.preserve_tree_var.get()),
            prefer_block_pdfs=bool(self.prefer_blocks_var.get()),
            output_dir=self.task_output_dir_var.get().strip(),
        )

    def _link_changed(self, _event):
        if self.url_text.edit_modified():
            self.url_text.edit_modified(False)
            self._update_dest_preview()

    def _update_dest_preview(self) -> None:
        urls_raw = self.url_text.get("1.0", "end").strip() if hasattr(self, "url_text") else ""
        first_url = next((u.strip() for u in re.split(r"[\r\n,;]+", urls_raw) if u.strip()), "https://egyankosh.ac.in/handle/123456789/...")
        out_override = self.task_output_dir_var.get().strip() if hasattr(self, "task_output_dir_var") else ""
        preview_task = DownloadTask(
            subject=self.subject_var.get().strip() or "<Auto / Subject>",
            url=first_url,
            source_label=self.source_label_var.get().strip(),
            degree=self.degree_var.get().strip(),
            semester=self.semester_var.get().strip(),
            output_dir=out_override,
        )
        try:
            dest = build_task_target_dir(self.manager.output_dir, preview_task)
        except ValueError:
            dest = self.manager.output_dir
        target = dest if urls_raw or out_override else self.manager.output_dir
        self.dest_preview_var.set(f"Save to   {target}")

    def _fill_selected_preset(self) -> None:
        sel = self.preset_tree.selection()
        if not sel:
            return
        deg, sem, subj, url = self.preset_tree.item(sel[0], "values")
        self.degree_var.set(deg)
        self.semester_var.set(sem)
        self.subject_var.set(subj)
        self.site_mode_var.set("egyankosh")
        if not self.options.winfo_manager():
            self._toggle_options()
        self.url_text.delete("1.0", "end")
        self.url_text.insert("1.0", url)
        self._update_dest_preview()

    def _add_selected_preset(self) -> None:
        sel = self.preset_tree.selection()
        if not sel:
            messagebox.showinfo("Select Preset", "Select a preset row first.", parent=self.root)
            return
        added = 0
        for item_id in sel:
            deg, sem, subj, url = self.preset_tree.item(item_id, "values")
            task = DownloadTask(subject=subj, url=url, degree=deg, semester=sem, source_label="IGNOU", site_mode="egyankosh")
            if self.manager.add_task(task):
                added += 1
        self.refresh_task_list()
        self.log(f"[ok] Added {added} preset task(s)")

    def add_task_from_dashboard(self) -> None:
        subject = self.subject_var.get().strip()
        urls_raw = self.url_text.get("1.0", "end").strip()
        if not subject:
            if not self.options.winfo_manager():
                self._toggle_options()
            messagebox.showerror("Missing Subject", "Enter a Subject / Book title.", parent=self.root)
            return
        urls = [u.strip() for u in re.split(r"[\r\n,;]+", urls_raw) if u.strip()]
        if not urls:
            messagebox.showerror("Missing URL", "Enter at least one valid URL.", parent=self.root)
            return
        invalid = [u for u in urls if not is_valid_http_url(u)]
        if invalid:
            messagebox.showerror("Invalid URL", f"Invalid http(s) URL:\n{invalid[0]}", parent=self.root)
            return

        try:
            depth = self.depth_var.get()
            if not 0 <= depth <= 12:
                raise ValueError
        except (ValueError, tk.TclError):
            if not self.options.winfo_manager():
                self._toggle_options()
            messagebox.showerror("Invalid depth", "Choose a crawl depth from 0 to 12.", parent=self.root)
            return None
        ext_key = self.ext_preset_var.get().strip()
        exts = EXTENSION_GROUPS.get(ext_key) or normalize_extensions(ext_key)

        added = 0
        for idx, url in enumerate(urls, 1):
            subj = subject if len(urls) == 1 else f"{subject} ({idx})"
            task = DownloadTask(
                subject=subj,
                url=url,
                site_mode=self.site_mode_var.get(),
                source_label=self.source_label_var.get().strip(),
                degree=self.degree_var.get().strip(),
                semester=self.semester_var.get().strip(),
                lang=self.lang_var.get(),
                extensions=exts,
                scope=self.scope_var.get(),
                max_depth=depth,
                include_pattern=self.include_pat_var.get().strip(),
                exclude_pattern=self.exclude_pat_var.get().strip(),
                preserve_tree=bool(self.preserve_tree_var.get()),
                prefer_block_pdfs=bool(self.prefer_blocks_var.get()),
                output_dir=self.task_output_dir_var.get().strip(),
            )
            if self.manager.add_task(task):
                added += 1
                self.log(f"[ok] Added task: {subj} ({task.degree}/{task.semester or '-'}) -> {url}")

        if added:
            self.subject_var.set("")
            self.url_text.delete("1.0", "end")
            self._update_dest_preview()
            self.nb.select(self.tab_tasks)
        else:
            self.status_var.set("Already in Tasks")

    def _load_default_tasks(self) -> None:
        added = self.manager.load_default_presets()
        self.refresh_task_list()
        messagebox.showinfo("Presets Loaded", f"Added/updated {added} MSc DSA task(s).", parent=self.root)

    def _sync_folders_ui(self) -> None:
        added = self.manager.sync_library_folders_to_tasks()
        self.refresh_task_list()
        self.log(f"[ok] Synced library folders into Tasks ({added} new folder task(s) mapped)")
        messagebox.showinfo(
            "Library Synced",
            f"Mapped {added} new folder(s) from {self.manager.output_dir}.\nCheck the 'Local Status' column to see Downloaded vs Empty / Needs Retry.",
            parent=self.root,
        )

    def _edit_selected_task_ui(self) -> None:
        sel = self.task_tree.selection()
        if not sel:
            messagebox.showinfo("Select Task", "Select a task row to edit or set its source URL.", parent=self.root)
            return
        idx = int(sel[0])
        tasks = self.manager.load_tasks()
        if 0 <= idx < len(tasks):
            self._open_edit_task_modal(idx, tasks[idx])

    def _open_edit_task_modal(self, task_idx: int, task: DownloadTask, run_after: bool = False) -> None:
        win = tk.Toplevel(self.root)
        win.title(f"Edit Task / Set Link — {task.subject}")
        win.geometry("640x345")
        t = THEMES[self.current_theme]
        win.configure(bg=t["bg_root"])
        win.grab_set()

        subj_v = tk.StringVar(value=task.subject)
        deg_v = tk.StringVar(value=task.degree)
        sem_v = tk.StringVar(value=task.semester)
        url_v = tk.StringVar(value=task.url)
        mode_v = tk.StringVar(value=task.site_mode)
        ext_v = tk.StringVar(value=",".join(task.extensions))
        out_v = tk.StringVar(value=task.output_dir)

        pad = tk.Frame(win, bg=t["bg_root"], padx=14, pady=12)
        pad.pack(fill="both", expand=True)
        pad.columnconfigure(1, weight=1)

        for r, (lbl, var) in enumerate([
            ("Subject:", subj_v),
            ("Degree:", deg_v),
            ("Semester:", sem_v),
            ("Source URL:", url_v),
            ("Extensions:", ext_v),
        ]):
            tk.Label(pad, text=lbl, bg=t["bg_root"], fg=t["fg_text"], font=("Segoe UI Semibold", 9)).grid(row=r, column=0, sticky="w", padx=(0, 8), pady=5)
            ttk.Entry(pad, textvariable=var).grid(row=r, column=1, sticky="ew", pady=5)

        tk.Label(pad, text="Site Mode:", bg=t["bg_root"], fg=t["fg_text"], font=("Segoe UI Semibold", 9)).grid(row=5, column=0, sticky="w", padx=(0, 8), pady=5)
        ttk.Combobox(pad, textvariable=mode_v, values=["auto", "egyankosh", "generic_dir", "generic_site", "single_page"], state="readonly").grid(row=5, column=1, sticky="ew", pady=5)

        tk.Label(pad, text="Output Dir (opt):", bg=t["bg_root"], fg=t["fg_text"], font=("Segoe UI Semibold", 9)).grid(row=6, column=0, sticky="w", padx=(0, 8), pady=5)
        of = tk.Frame(pad, bg=t["bg_root"])
        of.grid(row=6, column=1, sticky="ew", pady=5)
        ttk.Entry(of, textvariable=out_v).pack(side="left", fill="x", expand=True)
        ttk.Button(of, text="Browse…", style="Ghost.TButton", command=lambda: out_v.set(filedialog.askdirectory(parent=win) or out_v.get())).pack(side="left", padx=(6, 0))

        bf = tk.Frame(pad, bg=t["bg_root"])
        bf.grid(row=7, column=0, columnspan=2, sticky="e", pady=(14, 0))

        def _save() -> None:
            u = url_v.get().strip()
            if u and not is_valid_http_url(u):
                messagebox.showerror("Invalid URL", "Enter a valid http:// or https:// URL (or leave blank).", parent=win)
                return
            updated = DownloadTask(
                subject=subj_v.get().strip() or task.subject,
                url=u,
                site_mode=mode_v.get(),
                source_label=task.source_label,
                degree=deg_v.get().strip(),
                semester=sem_v.get().strip(),
                lang=task.lang,
                extensions=normalize_extensions(ext_v.get()),
                scope=task.scope,
                max_depth=task.max_depth,
                max_pages=task.max_pages,
                include_pattern=task.include_pattern,
                exclude_pattern=task.exclude_pattern,
                preserve_tree=task.preserve_tree,
                prefer_block_pdfs=task.prefer_block_pdfs,
                output_dir=out_v.get().strip(),
                added_at=task.added_at,
            )
            self.manager.update_task(task_idx, updated)
            win.destroy()
            self.refresh_task_list()
            self.log(f"[ok] Updated task '{updated.subject}' (URL={u or 'unset'})")
            if run_after and u:
                self._start_worker([(updated, None, False)])

        ttk.Button(bf, text="Cancel", style="Ghost.TButton", command=win.destroy).pack(side="right", padx=(6, 0))
        btn_lbl = "💾 Save & Download Now" if run_after else "💾 Save Task"
        ttk.Button(bf, text=btn_lbl, style="Accent.TButton", command=_save).pack(side="right")

    def remove_selected(self) -> None:
        sel = self.task_tree.selection()
        if not sel:
            messagebox.showinfo("No selection", "Select one or more tasks first.", parent=self.root)
            return
        if not messagebox.askyesno("Remove Tasks", f"Remove {len(sel)} selected task(s)? Saved files will stay on disk.", parent=self.root):
            return
        for idx in sorted((int(i) for i in sel), reverse=True):
            self.manager.remove_task(idx)
        self.task_tree.selection_remove(*sel)
        self.refresh_task_list()
        self.log(f"[warn] Removed {len(sel)} task(s)")

    def refresh_task_list(self, *, cached=False) -> None:
        if not cached or self._task_snapshot is None:
            self._task_snapshot = self.manager.get_all_task_statuses()
        task_statuses = self._task_snapshot
        filt = self.task_filter_var.get().strip().lower()
        deg_f = self.task_degree_filter_var.get().strip()
        sem_f = self.task_sem_filter_var.get().strip()
        st_f = self.task_state_filter_var.get().strip()

        old = set(self.task_tree.get_children())
        visible = set()

        # Refresh Degree & Semester dropdown options cleanly
        degrees = ["All"] + sorted({t.degree for t, _ in task_statuses if t.degree})
        sems = ["All"] + sorted({t.semester for t, _ in task_statuses if t.semester})
        if hasattr(self, "task_degree_combo"):
            self.task_degree_combo.configure(values=degrees)
        if hasattr(self, "task_sem_combo"):
            self.task_sem_combo.configure(values=sems)

        for idx, (t, loc) in enumerate(task_statuses):
            key = f"{t.subject}|{t.url}|{t.degree}|{t.semester}"
            st = self.task_states.get(key, {})
            run_status = st.get("status", "queued")
            found = st.get("found", "-")
            dl = st.get("downloaded", "-")
            skip = st.get("skipped", "-")
            fail = st.get("failed", "-")
            if deg_f and deg_f != "All" and t.degree != deg_f:
                continue
            if sem_f and sem_f != "All" and t.semester != sem_f:
                continue
            if st_f == "Yet to Download / Needs Retry" and loc.state == "downloaded":
                continue
            if st_f == "Downloaded Only" and loc.state != "downloaded":
                continue

            try:
                rel_folder = str(Path(loc.target_dir).relative_to(self.manager.output_dir))
            except ValueError:
                rel_folder = loc.target_dir

            row = (
                t.subject,
                t.degree or "-",
                t.semester or "-",
                loc.summary,
                rel_folder,
                t.site_mode,
                t.url or "(not set)",
                run_status,
                found,
                dl,
                skip,
                fail,
            )
            if filt and filt not in " ".join(str(x) for x in row).lower():
                continue

            tag = run_status if run_status in ("running", "failed", "cancelled") else loc.state
            iid = str(idx)
            visible.add(iid)
            if iid in old:
                if not cached and self.task_tree.item(iid, "values")[:3] != tuple(map(str, row[:3])):
                    self.task_tree.selection_remove(iid)
                self.task_tree.item(iid, values=row, tags=(tag,))
            else:
                self.task_tree.insert("", "end", iid=iid, values=row, tags=(tag,))
        if old - visible:
            self.task_tree.delete(*(old - visible))
        if visible - old and old:
            self.task_tree.set_children("", *sorted(visible, key=int))


    def refresh_history_list(self) -> None:
        filt = self.history_filter_var.get().strip().lower()
        self.history_tree.delete(*self.history_tree.get_children())
        for entry in reversed(self.manager.load_history()[-300:]):
            ts = entry.get("timestamp", "")
            try:
                if "T" in ts:
                    ts = datetime.fromisoformat(ts).astimezone().strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                pass
            status = entry.get("status", "")
            row = (ts, entry.get("subject", ""), status, entry.get("downloaded_count", "-"), entry.get("details", ""))
            if filt and filt not in " ".join(str(x) for x in row).lower():
                continue
            self.history_tree.insert("", "end", values=row, tags=(status,))

    def _sort_tree(self, tree: ttk.Treeview, col: str, *, is_task: bool) -> None:
        cur_col, cur_desc = self.sort_task_col if is_task else self.sort_hist_col
        desc = col == cur_col and not cur_desc
        if is_task:
            self.sort_task_col = (col, desc)
        else:
            self.sort_hist_col = (col, desc)
        items = [(tree.set(k, col), k) for k in tree.get_children("")]
        def _key(x):
            v = x[0]
            try:
                return (0, int(v) if v not in ("", "-") else -1)
            except ValueError:
                return (1, str(v).lower())
        items.sort(key=_key, reverse=desc)
        for idx, (_, k) in enumerate(items):
            tree.move(k, "", idx)

    # ---------- DOWNLOAD & PREVIEW FLOW ----------
    def download_selected(self) -> None:
        sel = self.task_tree.selection()
        if not sel:
            messagebox.showinfo("Select Task", "Select at least one task from the Tasks tab.", parent=self.root)
            return
        task_statuses = self.manager.get_all_task_statuses()
        chosen_pairs = [task_statuses[int(i)] for i in sel]
        missing_url = [(int(i), t) for i, (t, _) in zip(sel, chosen_pairs) if not t.url.strip()]
        if missing_url and len(chosen_pairs) == 1:
            idx, t = missing_url[0]
            self._open_edit_task_modal(idx, t, run_after=True)
            return
        ready = [(t, None, st.state == "needs_retry") for t, st in chosen_pairs if t.url.strip()]
        if missing_url:
            names = ", ".join(t.subject for _, t in missing_url)
            messagebox.showwarning("Missing URLs Skipped", f"No URL is set yet for:\n{names}\n\nUse 'Edit Task / Set URL' to add links for those folders.", parent=self.root)
        if ready:
            self._start_worker(ready)

    def retry_pending_tasks(self) -> None:
        task_statuses = self.manager.get_all_task_statuses()
        pending = [(t, st) for t, st in task_statuses if st.state in ("pending", "needs_retry", "empty_no_url")]
        if not pending:
            messagebox.showinfo("All Synced", "Every mapped task folder already has valid files downloaded!", parent=self.root)
            return
        self._launch_retry_batch(pending)

    def retry_filtered_pending(self) -> None:
        visible_idxs = [int(iid) for iid in self.task_tree.get_children("")]
        if not visible_idxs:
            messagebox.showinfo("No Tasks", "No tasks match the current filter.", parent=self.root)
            return
        task_statuses = self.manager.get_all_task_statuses()
        pending = [
            task_statuses[i]
            for i in visible_idxs
            if task_statuses[i][1].state in ("pending", "needs_retry", "empty_no_url")
        ]
        if not pending:
            messagebox.showinfo("Filtered Tasks Synced", "All filtered tasks already have downloaded files. Select specific rows and click 'Download / Retry Selected' to re-scan them.", parent=self.root)
            return
        self._launch_retry_batch(pending)

    def _launch_retry_batch(self, pending: list) -> None:
        with_url = [(t, None, st.state == "needs_retry") for t, st in pending if t.url.strip()]
        no_url = [t.subject for t, _ in pending if not t.url.strip()]
        if no_url:
            messagebox.showwarning(
                "Missing Source URL(s)",
                f"The following empty/pending folder(s) do not have a source URL yet:\n\n• "
                + "\n• ".join(no_url[:10])
                + "\n\nDouble-click a row in Tasks (or click 'Edit Task / Set URL') to paste its eGyanKosh/website link.",
                parent=self.root,
            )
        if with_url:
            self._start_worker(with_url)

    def download_all(self) -> None:
        self.retry_pending_tasks()

    def preview_dashboard_url(self) -> None:
        if self.worker_thread is not None and self.worker_thread.is_alive():
            messagebox.showinfo("Busy", "Wait for the current operation to finish or cancel it.", parent=self.root)
            return
        task = self._build_dashboard_task(require_subject=False)
        if task is None:
            return
        self.cancel_event.clear()
        self._set_running_ui(True, "Looking for files…")

        def _scan() -> None:
            try:
                cands = self.manager.scan_task(task, cancel_event=self.cancel_event, log=self._log_from_thread)
                if self.cancel_event.is_set():
                    return
                def _after() -> None:
                    # Reflect inferred metadata back into blank Dashboard fields
                    if not self.degree_var.get().strip() and task.degree:
                        self.degree_var.set(task.degree)
                    if not self.semester_var.get().strip() and task.semester:
                        self.semester_var.set(task.semester)
                    if not self.subject_var.get().strip() and task.subject:
                        self.subject_var.set(task.subject)
                    self._show_preview_modal(task, cands, from_dashboard=True)
                self._safe_update(_after)
            except Exception as exc:
                self._log_from_thread(f"[error] Preview failed: {exc}")
                self._safe_update(lambda exc=exc: messagebox.showerror("Scan Error", str(exc), parent=self.root))
            finally:
                self._safe_update(lambda: self._set_running_ui(False, "Ready"))

        self.worker_thread = threading.Thread(target=_scan, daemon=True)
        self.worker_thread.start()

    def download_dashboard_url(self) -> None:
        if self.worker_thread is not None and self.worker_thread.is_alive():
            messagebox.showinfo("Busy", "A download or scan is already running.", parent=self.root)
            return
        task = self._build_dashboard_task(require_subject=False)
        if task is None:
            return
        self._start_worker([(task, None, False)])

    def preview_selected_task(self) -> None:
        if self.worker_thread is not None and self.worker_thread.is_alive():
            messagebox.showinfo("Busy", "Wait for the current operation to finish or cancel it.", parent=self.root)
            return
        sel = self.task_tree.selection()
        if not sel:
            messagebox.showinfo("Select Task", "Select one task in the Tasks tab to preview discovered files.", parent=self.root)
            return
        idx = int(sel[0])
        tasks = self.manager.load_tasks()
        task = tasks[idx]
        if not task.url.strip():
            self._open_edit_task_modal(idx, task, run_after=False)
            return
        self.cancel_event.clear()
        self._set_running_ui(True, f"Scanning {task.subject}...")

        def _scan() -> None:
            try:
                cands = self.manager.scan_task(task, cancel_event=self.cancel_event, log=self._log_from_thread)
                if self.cancel_event.is_set():
                    return
                self._safe_update(lambda: self._show_preview_modal(task, cands, from_dashboard=False))
            except Exception as exc:
                self._log_from_thread(f"[error] Preview failed: {exc}")
                self._safe_update(lambda exc=exc: messagebox.showerror("Scan Error", str(exc), parent=self.root))
            finally:
                self._safe_update(lambda: self._set_running_ui(False, "Ready"))

        self.worker_thread = threading.Thread(target=_scan, daemon=True)
        self.worker_thread.start()

    def _show_preview_modal(self, task: DownloadTask, candidates: list[CrawlCandidate], *, from_dashboard: bool = False) -> None:
        if not candidates:
            messagebox.showinfo("No Files Found", f"No matching files were found for {task.subject or task.url}.", parent=self.root)
            return

        label_title = task.subject or f"{task.degree} {task.semester}".strip() or task.url
        win = tk.Toplevel(self.root)
        win.title(f"Preview Structure & Files — {label_title}")
        win.geometry("1040x610")
        t = THEMES[self.current_theme]
        win.configure(bg=t["bg_root"])

        out_base_var = tk.StringVar(value=task.output_dir.strip())
        summary_var = tk.StringVar()
        checked_state: list[bool] = [True] * len(candidates)

        # Top destination selector + summary bar
        hdr = tk.Frame(win, bg=t["bg_root"])
        hdr.pack(fill="x", padx=12, pady=(10, 4))
        tk.Label(hdr, text="Base Directory:", bg=t["bg_root"], fg=t["fg_text"], font=("Segoe UI Semibold", 9)).pack(side="left")
        out_ent = ttk.Entry(hdr, textvariable=out_base_var)
        out_ent.pack(side="left", fill="x", expand=True, padx=6)

        def _pick_dir() -> None:
            cur = out_base_var.get().strip() or str(self.manager.output_dir)
            d = filedialog.askdirectory(initialdir=cur, title="Select Save Base Directory", parent=win)
            if d:
                out_base_var.set(d)

        ttk.Button(hdr, text="Browse…", style="Ghost.TButton", command=_pick_dir).pack(side="left", padx=(0, 4))
        ttk.Button(hdr, text="Default Setting", style="Ghost.TButton", command=lambda: out_base_var.set("")).pack(side="left")

        tk.Label(win, textvariable=summary_var, bg=t["bg_root"], fg=t["fg_title"], font=("Segoe UI Semibold", 9)).pack(anchor="w", padx=12, pady=(2, 6))

        tf = tk.Frame(win, bg=t["bg_root"])
        tf.pack(fill="both", expand=True, padx=12, pady=4)
        tree = ttk.Treeview(
            tf,
            columns=("checked", "local_state", "dest_path", "type", "files", "remembered"),
            show="headings",
            selectmode="browse",
        )
        for col, lbl, w, anc in [
            ("checked", "Pick", 48, "center"),
            ("local_state", "Local Status", 165, "w"),
            ("dest_path", "Planned Structure / PDF File(s)", 430, "w"),
            ("type", "Type", 65, "center"),
            ("files", "Files", 50, "center"),
            ("remembered", "Remembered Location", 230, "w"),
        ]:
            tree.heading(col, text=lbl)
            tree.column(col, width=w, anchor=anc, stretch=(col in ("dest_path", "remembered")))
        vs = ttk.Scrollbar(tf, orient="vertical", command=tree.yview)
        hs = ttk.Scrollbar(tf, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vs.grid(row=0, column=1, sticky="ns")
        hs.grid(row=1, column=0, sticky="ew")
        tf.grid_rowconfigure(0, weight=1)
        tf.grid_columnconfigure(0, weight=1)

        remembered_map = self.manager.get_remembered_urls_map()
        states_cache: list[str] = []

        def _populate_rows(init_checks: bool = False) -> None:
            tree.delete(*tree.get_children())
            states_cache.clear()
            task.output_dir = out_base_var.get().strip()
            target_root = build_task_target_dir(self.manager.output_dir, task)
            deleted_urls = self.manager.get_deleted_urls_for_task(task)
            total_files = 0
            counts_by_st: dict[str, int] = {}

            for idx, c in enumerate(candidates):
                lstate = check_candidate_local_state(
                    c,
                    target_root,
                    preserve_tree=task.preserve_tree,
                    deleted_urls=deleted_urls,
                    remembered_by_url=remembered_map,
                )
                states_cache.append(lstate)
                counts_by_st[lstate] = counts_by_st.get(lstate, 0) + len(c.file_urls)
                total_files += len(c.file_urls)

                if init_checks:
                    checked_state[idx] = (lstate != "On Disk")

                dest_dir = candidate_target_dir(c, target_root, preserve_tree=task.preserve_tree)
                try:
                    rel_dir = str(dest_dir.relative_to(target_root)).replace("\\", "/")
                except ValueError:
                    rel_dir = str(dest_dir)
                fnames = ", ".join(resolve_filename(u) for u in c.file_urls[:2])
                if len(c.file_urls) > 2:
                    fnames += f" (+{len(c.file_urls) - 2})"
                planned_str = f"{rel_dir}/{fnames}" if rel_dir != "." else fnames

                rem_str = ""
                for u in c.file_urls:
                    rp = remembered_map.get(normalize_url(u))
                    if rp is not None:
                        rem_str = str(rp)
                        break

                mark = "☑" if checked_state[idx] else "☐"
                tree.insert("", "end", iid=str(idx), values=(mark, lstate, planned_str, c.page_type, len(c.file_urls), rem_str))

            if init_checks and not any(checked_state):
                # Everything is already on disk — leave unchecked or show clear message; user can click Select All if desired
                pass

            parts_s = "  •  ".join(f"{k}: {v}" for k, v in sorted(counts_by_st.items()))
            summary_var.set(f"Target: {target_root}   |   {len(candidates)} item(s), {total_files} file(s)   ({parts_s})")

        def _toggle_row(event=None) -> None:
            iid = tree.identify_row(event.y) if event is not None and hasattr(event, "y") else (tree.selection()[0] if tree.selection() else "")
            if not iid:
                return
            idx = int(iid)
            checked_state[idx] = not checked_state[idx]
            vals = list(tree.item(iid, "values"))
            vals[0] = "☑" if checked_state[idx] else "☐"
            tree.item(iid, values=vals)

        tree.bind("<Button-1>", _toggle_row)
        tree.bind("<space>", lambda _e: _toggle_row(None))
        out_base_var.trace_add("write", lambda *_: _populate_rows(init_checks=False))
        _populate_rows(init_checks=True)

        bf = tk.Frame(win, bg=t["bg_root"])
        bf.pack(fill="x", padx=12, pady=(6, 12))

        def _set_checks(pred) -> None:
            for idx in range(len(candidates)):
                checked_state[idx] = bool(pred(idx))
                vals = list(tree.item(str(idx), "values"))
                vals[0] = "☑" if checked_state[idx] else "☐"
                tree.item(str(idx), values=vals)

        def _save_task_only() -> None:
            task.output_dir = out_base_var.get().strip()
            if self.manager.add_task(task, require_url=True):
                self.refresh_task_list()
                self.log(f"[ok] Saved task: {task.subject or task.semester or task.url}")
                messagebox.showinfo("Task Saved", "Task added to Tasks.", parent=win)
            else:
                messagebox.showinfo("Already Exists", "A matching task is already saved.", parent=win)

        def _download_checked() -> None:
            task.output_dir = out_base_var.get().strip()
            for idx, c in enumerate(candidates):
                c.selected = checked_state[idx]
            if not any(c.selected for c in candidates):
                messagebox.showinfo("Nothing Checked", "Check at least one item (or click Select All) to download.", parent=win)
                return
            if from_dashboard and (task.subject or task.semester):
                self.manager.add_task(task, require_url=True)
                self.refresh_task_list()
            win.destroy()
            self._start_worker([(task, candidates, False)])

        ttk.Button(bf, text="Select Missing / Relocate", style="Ghost.TButton", command=lambda: _set_checks(lambda i: states_cache[i] != "On Disk")).pack(side="left", padx=(0, 6))
        ttk.Button(bf, text="Select All", style="Ghost.TButton", command=lambda: _set_checks(lambda _i: True)).pack(side="left", padx=(0, 6))
        ttk.Button(bf, text="Clear All", style="Ghost.TButton", command=lambda: _set_checks(lambda _i: False)).pack(side="left")
        if from_dashboard:
            ttk.Button(bf, text="💾 Save Task", style="Secondary.TButton", command=_save_task_only).pack(side="left", padx=(12, 0))
        ttk.Button(bf, text="Cancel", style="Ghost.TButton", command=win.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(bf, text="▶ Download Checked Items", style="Accent.TButton", command=_download_checked).pack(side="right")

    def cancel_operation(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            self.cancel_event.set()
            self.status_var.set("Cancelling…")
            self.log("[warn] Cancellation requested…")

    def _set_running_ui(self, running: bool, status_text: str) -> None:
        for b in self.action_buttons:
            b.configure(state="disabled" if running else "normal")
        if running:
            self.cancel_button.pack(side="right", padx=6, before=self.status_lbl)
        else:
            self.cancel_button.pack_forget()
            self.progress_card.pack_forget()
        self.status_var.set(status_text)
        if running:
            self.run_start_time = time.monotonic()

    def _start_worker(self, items: list) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            messagebox.showinfo("Busy", "A download or scan is already running.", parent=self.root)
            return
        self.cancel_event.clear()
        self._set_running_ui(True, "Downloading…")
        self.nb.select(self.tab_dashboard)
        self.progress_card.pack(fill="x", before=self.download_card, pady=(0, 10))
        self.worker_thread = threading.Thread(target=self._download_worker, args=(items,), daemon=True)
        self.worker_thread.start()

    def _download_worker(self, items: list) -> None:
        total = len(items)
        done = 0
        saved = failed = skipped = 0
        self._safe_update(lambda: (
            self.overall_progress.configure(maximum=max(total, 1), value=0),
            self.overall_pct.configure(text="0%"),
            self.overall_info.configure(text=f"0 / {total} tasks"),

        ))

        for entry in items:
            if self.cancel_event.is_set():
                break
            if isinstance(entry, tuple) and len(entry) == 3:
                task, pre_cands, retry_deleted_only = entry
            elif isinstance(entry, tuple):
                task, pre_cands = entry
                retry_deleted_only = False
            else:
                task, pre_cands, retry_deleted_only = entry, None, False
            try:
                outcome = {}
                def update_state(subject, url, **kw):
                    outcome.update(kw)
                    self._task_state_update(task, **kw)

                self.manager.run_task(
                    task,
                    candidates=pre_cands,
                    retry_deleted_only=retry_deleted_only,
                    log=self._log_from_thread,
                    cancel_event=self.cancel_event,
                    state_callback=update_state,
                    file_progress_cb=self._file_progress_from_thread,
                )
                saved += outcome.get("downloaded", 0)
                failed += outcome.get("failed", 0)
                skipped += outcome.get("skipped", 0)
            except Exception as exc:
                failed += 1
                self._log_from_thread(f"[error] Task error ({task.subject}): {exc}")
                self._log_from_thread(traceback.format_exc())
                self._task_state_update(task, status="failed")
            finally:
                done += 1
                pct = int(100 * done / total) if total else 0
                self._safe_update(lambda d=done, p=pct: (
                    self.overall_progress.configure(value=d),
                    self.overall_pct.configure(text=f"{p}%"),
                    self.overall_info.configure(text=f"{d} / {total} tasks"),
                ))

        prefix = "Cancelled. " if self.cancel_event.is_set() else ""
        summary = f"{prefix}{saved} saved, {skipped} skipped, {failed} failed"
        self._safe_update(lambda: self._finish_download(summary))

    def _finish_download(self, summary):
        self._set_running_ui(False, summary)
        self.current_file_label.configure(text="Waiting for file…")
        self.current_file_info.configure(text="")
        self.current_file_progress.configure(value=0)
        self.file_pct.configure(text="")
        self._refresh_tools_files()
        if self.nb.select() != str(self.tab_tools):
            self._on_tab()

    def _task_state_update(self, task: DownloadTask, **kw) -> None:
        key = f"{task.subject}|{task.url}|{task.degree}|{task.semester}"
        with self._progress_lock:
            self.task_states.setdefault(key, {}).update({k: v for k, v in kw.items() if v is not None})
            self._tasks_dirty = True

    def _file_progress_from_thread(self, filename: str, current: int, total: int, status_str: str) -> None:
        with self._progress_lock:
            self._latest_progress = (filename, current, total, status_str)

    def _flush_progress(self):
        with self._progress_lock:
            progress, self._latest_progress = self._latest_progress, None
            dirty, self._tasks_dirty = self._tasks_dirty, False
        if progress and self.progress_card.winfo_manager():
            self._update_file_progress(*progress)
        if dirty and self.nb.select() == str(self.tab_tasks):
            self.refresh_task_list(cached=True)
        self.root.after(125, self._flush_progress)

    def _update_file_progress(self, filename: str, current: int, total: int, status_str: str) -> None:
        tot = max(total, 1)
        pct_mille = int(1000 * min(max(current, 0), tot) / tot)
        self.current_file_progress.configure(value=pct_mille)
        self.current_file_label.configure(text=f"[{status_str}] {filename}")
        self.file_pct.configure(text=f"{pct_mille / 10:.0f}%")
        cur_kb = current / 1024
        tot_kb = tot / 1024
        size_str = f"{cur_kb/1024:.2f} / {tot_kb/1024:.2f} MB" if tot_kb > 1024 else f"{cur_kb:.0f} / {tot_kb:.0f} KB"
        if status_str == "downloading" and self.file_start_time == 0.0:
            self.file_start_time = time.monotonic()
        elif status_str != "downloading":
            self.file_start_time = 0.0
        if status_str == "downloading" and current > 0 and self.file_start_time > 0:
            el = max(time.monotonic() - self.file_start_time, 0.001)
            kbps = (current / 1024) / el
            sp = f"{kbps/1024:.2f} MB/s" if kbps > 1024 else f"{kbps:.0f} KB/s"
            eta = max(tot - current, 0) / max(current / el, 1)
            size_str += f"  •  {sp}  •  ETA {self._fmt_duration(eta)}"
        self.current_file_info.configure(text=size_str)

    # ---------- LIBRARY & ORGANIZER HELPERS ----------
    def _refresh_library_overview(self) -> None:
        self.lib_tree.delete(*self.lib_tree.get_children())
        for row in summarize_library(self.manager.output_dir):
            self.lib_tree.insert("", "end", values=(row["source"], row["degree"], row["section"], row["files"], f"{row['size_mb']:.2f}", row["path"]))

    def _open_selected_library_folder(self) -> None:
        sel = self.lib_tree.selection()
        if not sel:
            self.open_output_folder()
            return
        path = Path(self.lib_tree.item(sel[0], "values")[5])
        if path.exists() and hasattr(os, "startfile"):
            os.startfile(path)

    def _browse_org_src(self) -> None:
        p = filedialog.askdirectory(title="Select Unsorted Folder to Classify")
        if p:
            self.org_src_var.set(p)

    def _browse_org_guide(self) -> None:
        p = filedialog.askopenfilename(title="Select Programme Guide PDF", filetypes=[("PDF files", "*.pdf")])
        if p:
            self.org_guide_var.set(p)

    def _preview_organize_plan(self) -> None:
        src = Path(self.org_src_var.get().strip())
        if not src.exists():
            messagebox.showerror("Missing Folder", "Select an existing source folder first.", parent=self.root)
            return
        guide_raw = self.org_guide_var.get().strip()
        guide = Path(guide_raw) if guide_raw and Path(guide_raw).exists() else None
        self._planned_moves = plan_reorganization(src, self.manager.output_dir, guide_pdf=guide, default_source=self.org_source_label_var.get().strip() or "IGNOU")
        self.org_tree.delete(*self.org_tree.get_children())
        for mv in self._planned_moves[:500]:
            rel_dst = mv.dst.relative_to(self.manager.output_dir)
            self.org_tree.insert("", "end", values=(mv.src.name, str(rel_dst), mv.reason))
        self.log(f"[info] Organization preview: {len(self._planned_moves)} file(s) matched")

    def _apply_organize_plan(self) -> None:
        if not self._planned_moves:
            messagebox.showinfo("No Plan", "Run 'Preview Sort Plan' first.", parent=self.root)
            return
        if not messagebox.askyesno("Confirm Moves", f"Move {len(self._planned_moves)} file(s) into {self.manager.output_dir}?", parent=self.root):
            return
        done = apply_reorganization(self._planned_moves)
        for mv in self._planned_moves:
            self.manager.manifest.relocate_file(mv.src, mv.dst, self.manager.output_dir)
        clean_empty_folders(Path(self.org_src_var.get().strip()))
        self._planned_moves.clear()
        self.org_tree.delete(*self.org_tree.get_children())
        self._refresh_library_overview()
        self._refresh_registry_list()
        self._refresh_tools_files()
        self.log(f"[ok] Organized {done} file(s) into structured library")
        messagebox.showinfo("Complete", f"Moved {done} file(s).", parent=self.root)

    # ---------- PDF TOOLS & COMPRESS ----------
    def _refresh_tools_files(self) -> None:
        self._tools_scan_token += 1
        self._pdf_generation += 1
        self._pdf_index = None
        if self.nb.select() != str(self.tab_tools):
            return
        token = self._tools_scan_token
        self.tools_tree.delete(*self.tools_tree.get_children())
        self.tools_count_var.set("Reading library…")
        out_dir = self.manager.output_dir

        def scan():
            rows = []
            try:
                for path in out_dir.rglob("*.pdf"):
                    if token != self._tools_scan_token:
                        return
                    try:
                        size = path.stat().st_size
                    except OSError:
                        continue
                    folder = str(path.parent.relative_to(out_dir))
                    lang = detect_language(f"{path.name} {folder}")
                    row = (path.name, folder, lang, f"{size / 1048576:.2f}", str(path.absolute()))
                    rows.append((" ".join(row[:3]).casefold(), size, row))
                rows.sort(key=lambda item: natural_sort_key(Path(item[2][-1])))
            except OSError as exc:
                self._safe_update(lambda msg=str(exc): finish(None, msg))
                return
            self._safe_update(lambda: finish(rows))

        def finish(rows, error=""):
            if token != self._tools_scan_token:
                return
            self._pdf_index = rows
            if error:
                self.tools_count_var.set(f"Scan failed: {error}")
            else:
                self._filter_pdfs()

        threading.Thread(target=scan, daemon=True).start()

    def _filter_pdfs(self):
        if self._pdf_index is None:
            return
        self._pdf_generation += 1
        generation = self._pdf_generation
        query = self.tools_filter_var.get().strip().casefold()
        lang = self.tools_lang_var.get().casefold()
        self.tools_tree.delete(*self.tools_tree.get_children())
        matches = [item for item in self._pdf_index if query in item[0]
                   and (lang == "all" or item[2][2].casefold() == lang)]
        size = sum(item[1] for item in matches) / 1048576
        unit = "PDF" if len(matches) == 1 else "PDFs"
        self.tools_count_var.set(f"{len(matches):,} {unit} ({size:.1f} MB)")

        def insert_batch(start):
            if generation != self._pdf_generation:
                return
            for _, _, row in matches[start:start+100]:
                self.tools_tree.insert("", "end", values=row)
            if start + 100 < len(matches):
                self.root.after(5, insert_batch, start + 100)

        insert_batch(0)

    def _ask_delete_action_modal(self, paths: list[Path], title: str) -> str:
        """Warn the user about linked download tasks & retry behavior before deleting files.

        Returns one of: 'retry_now', 'mark_retry', 'cancel'.
        """
        tasks = self.manager.load_tasks()
        matched_tasks: dict[int, DownloadTask] = {}
        for p in paths:
            for idx, t in find_matching_tasks_for_path(p, tasks, self.manager.output_dir):
                matched_tasks[idx] = t

        linked = list(matched_tasks.values())
        retryable = [t for t in linked if t.url.strip()]

        win = tk.Toplevel(self.root)
        win.title(title)
        win.geometry("600x290")
        t = THEMES[self.current_theme]
        win.configure(bg=t["bg_root"])
        win.grab_set()

        pad = tk.Frame(win, bg=t["bg_root"], padx=16, pady=14)
        pad.pack(fill="both", expand=True)

        tk.Label(
            pad,
            text=f"⚠ Warning: Deleting {len(paths)} file(s)",
            bg=t["bg_root"],
            fg="#fbbf24",
            font=("Segoe UI Semibold", 11, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        if linked:
            lines = [f"• {tk_item.subject} ({tk_item.degree or '-'} / {tk_item.semester or '-'}) -> {tk_item.url or 'NO URL SET'}" for tk_item in linked[:5]]
            if len(linked) > 5:
                lines.append(f"• ... and {len(linked) - 5} more task(s)")
            msg = (
                "These file(s) map to tracked library task(s):\n"
                + "\n".join(lines)
                + "\n\nDeleting them marks the task as 'Needs Retry' so missing file(s) will be re-downloaded from the linked URL."
            )
        else:
            msg = (
                "No download task URL is currently mapped to this folder.\n"
                "If you delete these files permanently, you will need to add/link a source URL in Tasks to re-download them."
            )

        tk.Label(
            pad,
            text=msg,
            bg=t["bg_root"],
            fg=t["fg_text"],
            font=("Segoe UI", 9),
            justify="left",
            wraplength=560,
        ).pack(anchor="w", pady=(0, 14))

        choice = {"val": "cancel"}

        def _pick(val: str) -> None:
            choice["val"] = val
            win.destroy()

        bf = tk.Frame(pad, bg=t["bg_root"])
        bf.pack(side="bottom", fill="x")
        ttk.Button(bf, text="Cancel", style="Ghost.TButton", command=lambda: _pick("cancel")).pack(side="right", padx=(6, 0))
        ttk.Button(bf, text="🗑 Delete & Mark Needs Retry", style="Danger.TButton", command=lambda: _pick("mark_retry")).pack(side="right", padx=(6, 0))
        if retryable:
            ttk.Button(bf, text="🔄 Delete & Retry Download Now", style="Accent.TButton", command=lambda: _pick("retry_now")).pack(side="right")

        self.root.wait_window(win)
        return choice["val"]

    def _confirm_and_delete_files(self, paths: list[Path], title: str, clean_empty: bool = False) -> None:
        if not paths:
            return
        action = self._ask_delete_action_modal(paths, title)
        if action == "cancel":
            return

        deleted_paths: list[Path] = []
        for p in paths:
            try:
                if p.exists():
                    p.unlink()
                    deleted_paths.append(p)
            except OSError as exc:
                self.log(f"[error] Delete failed for {p.name}: {exc}")

        if clean_empty:
            clean_empty_folders(self.manager.output_dir)

        matched_tasks = self.manager.mark_files_deleted(deleted_paths)
        self._refresh_tools_files()
        self._refresh_library_overview()
        self._refresh_registry_list()
        self.refresh_task_list()
        self.log(f"[warn] Deleted {len(deleted_paths)} file(s); marked {len(matched_tasks)} mapped task(s) as Needs Retry")

        if action == "retry_now":
            retry_items = [(t, None, True) for _, t in matched_tasks if t.url.strip()]
            if retry_items:
                self._start_worker(retry_items)

    def _delete_selected_files(self) -> None:
        sel = self.tools_tree.selection()
        if not sel:
            messagebox.showinfo("No Selection", "Select one or more PDF files first.", parent=self.root)
            return
        paths = [Path(self.tools_tree.item(k, "values")[4]) for k in sel]
        self._confirm_and_delete_files(paths, "Confirm Delete Selected File(s)")

    def _delete_hindi_files(self) -> None:
        hindi = find_hindi_pdfs(self.manager.output_dir)
        if not hindi:
            messagebox.showinfo("None Found", "No Hindi PDF files found in library.", parent=self.root)
            return
        self._confirm_and_delete_files(hindi, "Delete Hindi PDF Files", clean_empty=True)

    def _delete_broken_files(self) -> None:
        broken = find_broken_files(self.manager.output_dir)
        if not broken:
            messagebox.showinfo("Clean", "No 0-byte or corrupt files found.", parent=self.root)
            return
        self._confirm_and_delete_files(broken, "Clean 0-Byte / Corrupt Files")

    def _find_duplicates_ui(self) -> None:
        self.log("[info] Scanning library for exact SHA-256 duplicates...")
        def _w() -> None:
            dups = find_duplicate_files(self.manager.output_dir)
            def _show() -> None:
                if not dups:
                    messagebox.showinfo("No Duplicates", "Zero exact duplicate files found in library.", parent=self.root)
                    return
                waste_mb = sum(d.stat().st_size for d, _ in dups if d.exists()) / (1024 * 1024)
                if messagebox.askyesno(
                    "Duplicates Found",
                    f"Found {len(dups)} exact duplicate file(s) (~{waste_mb:.1f} MB).\nDelete duplicate copies (keeping originals)?",
                    parent=self.root,
                ):
                    removed = 0
                    for d, _ in dups:
                        try:
                            d.unlink(missing_ok=True)
                            removed += 1
                        except OSError:
                            pass
                    self._refresh_tools_files()
                    self._refresh_library_overview()
                    self.log(f"[ok] Removed {removed} duplicate file(s)")
            self._safe_update(_show)
        threading.Thread(target=_w, daemon=True).start()

    # ---------- REGISTRY & BUNDLE STUDIO ----------
    def _refresh_registry_list(self) -> None:
        if not hasattr(self, "registry_tree"):
            return
        self.registry_tree.delete(*self.registry_tree.get_children())
        q = self.registry_filter_var.get().strip().lower()
        st_f = self.registry_status_var.get().strip().lower()
        entries = self.manager.load_manifest()
        shown = 0
        for idx, e in enumerate(reversed(entries)):
            st = str(e.get("status") or "downloaded").lower()
            if st_f != "all" and st != st_f:
                continue
            rp = resolve_record_path(e, self.manager.output_dir)
            fname = rp.name
            sz_mb = (e.get("file_size") or 0) / (1024 * 1024)
            tkey = str(e.get("task_key") or "").replace("|", " / ").strip(" /")
            url = str(e.get("file_url") or "")
            upd = str(e.get("updated_at") or "")
            try:
                if "T" in upd:
                    upd = datetime.fromisoformat(upd).astimezone().strftime("%Y-%m-%d %H:%M")
            except Exception:
                pass
            row = (fname, st, f"{sz_mb:.2f}", tkey or "-", str(rp), url or "(local disk)", upd)
            if q and q not in " ".join(str(x) for x in row).lower():
                continue
            self.registry_tree.insert("", "end", iid=str(idx), values=row, tags=(st,))
            shown += 1
        self.registry_count_var.set(f"{shown} / {len(entries)} tracked")

    def _sync_registry_ui(self) -> None:
        stats = self.manager.sync_manifest_with_disk()
        self._refresh_registry_list()
        self.refresh_task_list()
        self.log(f"[ok] Registry synced: {stats['total']} tracked ({stats['added']} indexed, {stats['missing']} missing)")
        messagebox.showinfo(
            "Registry Synced",
            f"Tracked files: {stats['total']}\nNewly indexed from disk: {stats['added']}\nMissing on disk: {stats['missing']}",
            parent=self.root,
        )

    def _open_selected_registry_item(self) -> None:
        sel = self.registry_tree.selection()
        if not sel:
            return
        p = Path(self.registry_tree.item(sel[0], "values")[4])
        target = p if p.exists() else p.parent
        if target.exists() and hasattr(os, "startfile"):
            os.startfile(target)

    def _open_bundle_builder_modal(self) -> None:
        if self.worker_thread is not None and self.worker_thread.is_alive():
            messagebox.showinfo("Busy", "Wait for the current operation to finish or cancel it.", parent=self.root)
            return

        win = tk.Toplevel(self.root)
        win.title("📚 Indexed Semester & Study Packet Bundle Studio")
        win.geometry("980x660")
        t = THEMES[self.current_theme]
        win.configure(bg=t["bg_root"])

        # Pre-select Semester 2 or library folder, or currently selected files in tools_tree
        sel_tools = [Path(self.tools_tree.item(k, "values")[4]) for k in self.tools_tree.selection()]
        default_sem2 = self.manager.output_dir / "IGNOU" / "MSc DSA" / "Semester 2"
        default_src = str(default_sem2 if default_sem2.exists() else self.manager.output_dir)

        src_dir_var = tk.StringVar(value=default_src)
        title_var = tk.StringVar(value="MSc DSA — Combined & Indexed Study Material")
        opt_var = tk.StringVar(value="balanced")
        max_mb_var = tk.StringVar(value="25")
        theory_var = tk.BooleanVar(value=True)
        labs_var = tk.BooleanVar(value=True)
        excl_hindi_var = tk.BooleanVar(value=True)
        notes_var = tk.BooleanVar(value=False)
        cov_var = tk.BooleanVar(value=True)
        toc_var = tk.BooleanVar(value=True)
        az_var = tk.BooleanVar(value=True)
        nav_var = tk.BooleanVar(value=True)

        default_guide_dir = self.manager.paths.app_dir / "deliverables" / "Guides"
        default_out = str((default_guide_dir if default_guide_dir.parent.exists() else self.manager.output_dir) / "Combined_Study_Material_Indexed.pdf")
        out_path_var = tk.StringVar(value=default_out)

        bundle_items: list[BundleFile] = []
        checked: list[bool] = []

        pad = tk.Frame(win, bg=t["bg_root"], padx=12, pady=10)
        pad.pack(fill="both", expand=True)

        top = tk.Frame(pad, bg=t["bg_root"])
        top.pack(fill="x", pady=(0, 6))
        top.columnconfigure(1, weight=1)

        tk.Label(top, text="Source Folder:", bg=t["bg_root"], fg=t["fg_text"], font=("Segoe UI Semibold", 9)).grid(row=0, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(top, textvariable=src_dir_var).grid(row=0, column=1, sticky="ew", pady=3)

        def _browse_src() -> None:
            d = filedialog.askdirectory(initialdir=src_dir_var.get() or str(self.manager.output_dir), title="Select Semester or Subject Folder", parent=win)
            if d:
                src_dir_var.set(d)
                _reload_files(use_selected=False)

        ttk.Button(top, text="Browse…", style="Ghost.TButton", command=_browse_src).grid(row=0, column=2, padx=(6, 4), pady=3)
        ttk.Button(top, text="🔄 Load Folder", style="Secondary.TButton", command=lambda: _reload_files(use_selected=False)).grid(row=0, column=3, pady=3)

        tk.Label(top, text="Document Title:", bg=t["bg_root"], fg=t["fg_text"], font=("Segoe UI Semibold", 9)).grid(row=1, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(top, textvariable=title_var).grid(row=1, column=1, columnspan=3, sticky="ew", pady=3)

        tk.Label(top, text="Output PDF:", bg=t["bg_root"], fg=t["fg_text"], font=("Segoe UI Semibold", 9)).grid(row=2, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(top, textvariable=out_path_var).grid(row=2, column=1, sticky="ew", pady=3)

        def _browse_out() -> None:
            p = filedialog.asksaveasfilename(
                title="Save Indexed Study Bundle",
                initialdir=str(Path(out_path_var.get()).parent),
                initialfile=Path(out_path_var.get()).name,
                defaultextension=".pdf",
                filetypes=[("PDF files", "*.pdf")],
                parent=win,
            )
            if p:
                out_path_var.set(p)

        ttk.Button(top, text="Save As…", style="Ghost.TButton", command=_browse_out).grid(row=2, column=2, padx=(6, 4), pady=3)
        ttk.Button(
            top,
            text="Deliverables",
            style="Ghost.TButton",
            command=lambda: out_path_var.set(str(self.manager.paths.app_dir / "deliverables" / "Guides" / Path(out_path_var.get() or "Bundle_Indexed.pdf").name)),
        ).grid(row=2, column=3, pady=3)

        # Scope & Index Options
        opts = tk.Frame(pad, bg=t["bg_root"])
        opts.pack(fill="x", pady=(2, 6))
        ttk.Checkbutton(opts, text="Theory Courses", variable=theory_var, command=lambda: _reload_files(use_selected=False)).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(opts, text="Practicals / Labs (MCSL-*)", variable=labs_var, command=lambda: _reload_files(use_selected=False)).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(opts, text="Exclude Hindi", variable=excl_hindi_var, command=lambda: _reload_files(use_selected=False)).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(opts, text="Include Notes / QBanks", variable=notes_var, command=lambda: _reload_files(use_selected=False)).pack(side="left", padx=(0, 12))

        tk.Label(opts, text="Optimize:", bg=t["bg_root"], fg=t["fg_text"]).pack(side="left")
        ttk.Combobox(opts, textvariable=opt_var, values=["balanced", "lossless", "compact", "ocr_raster"], state="readonly", width=11).pack(side="left", padx=(4, 10))
        tk.Label(opts, text="Max MB:", bg=t["bg_root"], fg=t["fg_text"]).pack(side="left")
        ttk.Entry(opts, textvariable=max_mb_var, width=5).pack(side="left", padx=(4, 0))

        idx_opts = tk.Frame(pad, bg=t["bg_root"])
        idx_opts.pack(fill="x", pady=(0, 6))
        ttk.Checkbutton(idx_opts, text="Front Master Cover", variable=cov_var).pack(side="left", padx=(0, 10))
        ttk.Checkbutton(idx_opts, text="Front Hierarchical TOC", variable=toc_var).pack(side="left", padx=(0, 10))
        ttk.Checkbutton(idx_opts, text="Back A-Z Topic Index", variable=az_var).pack(side="left", padx=(0, 10))
        ttk.Checkbutton(idx_opts, text="Per-Page Navigation Bar (Every Page)", variable=nav_var).pack(side="left")

        info_var = tk.StringVar()
        tk.Label(pad, textvariable=info_var, bg=t["bg_root"], fg=t["fg_muted"], font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 4))

        tf = tk.Frame(pad, bg=t["bg_root"])
        tf.pack(fill="both", expand=True)
        btree = ttk.Treeview(tf, columns=("pick", "course", "block", "item", "kind", "size"), show="headings", selectmode="browse")
        for col, lbl, w, anc in [
            ("pick", "Pick", 48, "center"),
            ("course", "Course / Subject", 250, "w"),
            ("block", "Block / Section", 220, "w"),
            ("item", "Unit / PDF File", 260, "w"),
            ("kind", "Type", 70, "center"),
            ("size", "MB", 65, "center"),
        ]:
            btree.heading(col, text=lbl)
            btree.column(col, width=w, anchor=anc, stretch=(col in ("course", "block", "item")))
        vs = ttk.Scrollbar(tf, orient="vertical", command=btree.yview)
        btree.configure(yscrollcommand=vs.set)
        btree.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")

        def _render_tree() -> None:
            btree.delete(*btree.get_children())
            tot_mb = 0.0
            picked_cnt = 0
            for idx, bf in enumerate(bundle_items):
                try:
                    mb = bf.path.stat().st_size / (1024 * 1024)
                except OSError:
                    mb = 0.0
                if checked[idx]:
                    tot_mb += mb
                    picked_cnt += 1
                mark = "☑" if checked[idx] else "☐"
                kind = "Lab" if bf.is_lab else "Theory"
                btree.insert("", "end", iid=str(idx), values=(mark, bf.course, bf.block or "-", f"{bf.display_name} ({bf.path.name})", kind, f"{mb:.2f}"))
            info_var.set(f"Selected {picked_cnt} / {len(bundle_items)} PDF(s) • Raw input size: {tot_mb:.2f} MB")

        def _reload_files(use_selected: bool = False) -> None:
            nonlocal bundle_items, checked
            srcs = sel_tools if (use_selected and len(sel_tools) >= 2) else [Path(src_dir_var.get().strip())]
            bundle_items = discover_bundle_files(
                srcs,
                include_theory=bool(theory_var.get()),
                include_labs=bool(labs_var.get()),
                exclude_hindi=bool(excl_hindi_var.get()),
                include_notes=bool(notes_var.get()),
            )
            checked = [True] * len(bundle_items)
            _render_tree()

        def _toggle(event=None) -> None:
            iid = btree.identify_row(event.y) if event is not None and hasattr(event, "y") else (btree.selection()[0] if btree.selection() else "")
            if not iid:
                return
            idx = int(iid)
            checked[idx] = not checked[idx]
            _render_tree()

        def _move(delta: int) -> None:
            sel = btree.selection()
            if not sel:
                return
            idx = int(sel[0])
            new_i = idx + delta
            if not (0 <= new_i < len(bundle_items)):
                return
            bundle_items[idx], bundle_items[new_i] = bundle_items[new_i], bundle_items[idx]
            checked[idx], checked[new_i] = checked[new_i], checked[idx]
            _render_tree()
            btree.selection_set(str(new_i))

        btree.bind("<Button-1>", _toggle)
        btree.bind("<space>", lambda _e: _toggle(None))
        _reload_files(use_selected=(len(sel_tools) >= 2))

        bf_bar = tk.Frame(pad, bg=t["bg_root"])
        bf_bar.pack(fill="x", pady=(8, 0))
        ttk.Button(bf_bar, text="Select All", style="Ghost.TButton", command=lambda: (checked.__setitem__(slice(None), [True] * len(checked)), _render_tree())).pack(side="left", padx=(0, 4))
        ttk.Button(bf_bar, text="Clear All", style="Ghost.TButton", command=lambda: (checked.__setitem__(slice(None), [False] * len(checked)), _render_tree())).pack(side="left", padx=(0, 8))
        ttk.Button(bf_bar, text="▲ Move Up", style="Ghost.TButton", command=lambda: _move(-1)).pack(side="left", padx=(0, 4))
        ttk.Button(bf_bar, text="▼ Move Down", style="Ghost.TButton", command=lambda: _move(1)).pack(side="left")

        def _run_bundle() -> None:
            chosen = [bf for bf, ok in zip(bundle_items, checked) if ok]
            if not chosen:
                messagebox.showinfo("No PDFs Selected", "Select at least one PDF file to bundle.", parent=win)
                return
            out_p = Path(out_path_var.get().strip())
            try:
                max_mb = float(max_mb_var.get().strip()) if max_mb_var.get().strip() else None
            except ValueError:
                max_mb = None

            b_title = title_var.get().strip() or out_p.stem.replace("_", " ")
            opt_mode = opt_var.get()
            inc_cov, inc_toc, inc_az, inc_nav = bool(cov_var.get()), bool(toc_var.get()), bool(az_var.get()), bool(nav_var.get())
            inc_labs_flag = any(x.is_lab for x in chosen)
            win.destroy()

            self.cancel_event.clear()
            self._set_running_ui(True, "Building Indexed Bundle…")

            def _w() -> None:
                try:
                    res = build_indexed_study_bundle(
                        chosen,
                        out_p,
                        title=b_title,
                        include_labs=inc_labs_flag,
                        include_front_cover=inc_cov,
                        include_front_toc=inc_toc,
                        include_back_index=inc_az,
                        include_page_nav=inc_nav,
                        optimize_mode=opt_mode,
                        target_max_mb=max_mb,
                        cancel_event=self.cancel_event,
                        progress_cb=lambda cur, tot, msg: self._file_progress_from_thread(msg, cur, tot, "bundling"),
                    )
                    summary = (
                        f"Indexed Bundle Created!\n\n"
                        f"File: {res.output_path}\n"
                        f"Courses: {res.course_count} | Files: {res.file_count} | Total Pages: {res.total_pages}\n"
                        f"Front Pages: {res.front_pages} | Content: {res.content_pages} | Back A-Z Index: {res.back_pages}\n"
                        f"Clickable Links: {res.link_count:,} | Topics Indexed: {res.index_entries}\n"
                        f"Size: {res.orig_bytes / (1024*1024):.2f} MB → {res.final_bytes / (1024*1024):.2f} MB ({res.reduction_pct:.1f}% saved)"
                    )
                    self._log_from_thread(f"[ok] Built indexed bundle ({res.total_pages} pgs, {res.final_bytes/(1024*1024):.2f} MB) -> {res.output_path}")
                    def _done_pop() -> None:
                        if messagebox.askyesno("Bundle Ready", summary + "\n\nOpen the PDF now?", parent=self.root):
                            if hasattr(os, "startfile"):
                                os.startfile(res.output_path)
                    self._safe_update(_done_pop)
                except Exception as exc:
                    self._log_from_thread(f"[error] Bundle failed: {exc}")
                    self._log_from_thread(traceback.format_exc())
                    self._safe_update(lambda exc=exc: messagebox.showerror("Bundle Failed", str(exc), parent=self.root))
                finally:
                    self._safe_update(lambda: (self._set_running_ui(False, "Ready"), self._refresh_tools_files()))

            self.worker_thread = threading.Thread(target=_w, daemon=True)
            self.worker_thread.start()

        ttk.Button(bf_bar, text="Cancel", style="Ghost.TButton", command=win.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(bf_bar, text="🚀 Build Indexed PDF Bundle", style="Accent.TButton", command=_run_bundle).pack(side="right")

    def _merge_selected_pdfs(self) -> None:
        sel = self.tools_tree.selection()
        if not sel:
            messagebox.showinfo("Select PDFs", "Select 2 or more PDF files from the list to merge.", parent=self.root)
            return
        paths = [self.tools_tree.item(k, "values")[4] for k in sel]
        out_name = self.merge_output_name_var.get().strip() or "Combined_Study_Material.pdf"
        if not out_name.lower().endswith(".pdf"):
            out_name += ".pdf"
        save_path = filedialog.asksaveasfilename(
            title="Save Merged PDF",
            initialdir=str(self.manager.output_dir),
            initialfile=out_name,
            defaultextension=".pdf",
            filetypes=[("PDF files", "*.pdf")],
        )
        if not save_path:
            return
        self.cancel_event.clear()
        self._set_running_ui(True, "Merging PDFs…")

        def _w() -> None:
            try:
                title = Path(save_path).stem.replace("_", " ")
                out_p, count, pages = merge_pdfs_with_toc(
                    paths,
                    save_path,
                    title=title,
                    cancel_event=self.cancel_event,
                    progress_cb=lambda cur, tot, nm: self._file_progress_from_thread(nm, cur, tot, "merging"),
                )
                self._log_from_thread(f"[ok] Merged {count} PDF(s) ({pages} pages) -> {out_p}")
                self._safe_update(lambda: messagebox.showinfo("Merge Complete", f"Merged {count} PDFs ({pages} pages):\n{out_p}", parent=self.root))
            except Exception as exc:
                self._log_from_thread(f"[error] Merge failed: {exc}")
                self._safe_update(lambda exc=exc: messagebox.showerror("Merge Failed", str(exc), parent=self.root))
            finally:
                self._safe_update(lambda: (self._set_running_ui(False, "Ready"), self._refresh_tools_files()))

        self.worker_thread = threading.Thread(target=_w, daemon=True)
        self.worker_thread.start()

    def _compress_selected_pdfs(self) -> None:
        sel = self.tools_tree.selection()
        if not sel:
            messagebox.showinfo("Select PDF", "Select one or more PDF files to compress.", parent=self.root)
            return
        paths = [Path(self.tools_tree.item(k, "values")[4]) for k in sel]
        dpi = int(self.comp_dpi_var.get())
        quality = int(self.comp_quality_var.get())
        gray = bool(self.comp_grayscale_var.get())

        self.cancel_event.clear()
        self._set_running_ui(True, "Compressing PDFs…")

        def _w() -> None:
            summaries = []
            try:
                for p in paths:
                    if self.cancel_event.is_set():
                        break
                    out_p, orig_b, comp_b, pct = compress_pdf_for_ocr(
                        p,
                        dpi=dpi,
                        quality=quality,
                        grayscale=gray,
                        cancel_event=self.cancel_event,
                        progress_cb=lambda cur, tot, nm: self._file_progress_from_thread(nm, cur, tot, "compressing"),
                    )
                    msg = f"{p.name}: {orig_b/(1024*1024):.2f} MB -> {comp_b/(1024*1024):.2f} MB ({pct:.1f}% saved)"
                    summaries.append(msg)
                    self._log_from_thread(f"[ok] Compressed -> {out_p.name} ({pct:.1f}% smaller)")
                if summaries:
                    self._safe_update(lambda: messagebox.showinfo("Compression Complete", "\n".join(summaries), parent=self.root))
            except Exception as exc:
                self._log_from_thread(f"[error] Compression failed: {exc}")
                self._safe_update(lambda exc=exc: messagebox.showerror("Compression Failed", str(exc), parent=self.root))
            finally:
                self._safe_update(lambda: (self._set_running_ui(False, "Ready"), self._refresh_tools_files()))

        self.worker_thread = threading.Thread(target=_w, daemon=True)
        self.worker_thread.start()

    # ---------- SETTINGS & LOGS ----------
    def _browse_output_dir(self) -> None:
        p = filedialog.askdirectory(initialdir=str(self.manager.output_dir.resolve()), title="Select Library Root Directory")
        if p:
            self.set_output_var.set(p)

    def _save_settings_ui(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            messagebox.showinfo("Busy", "Wait for the current operation to finish.", parent=self.root)
            return
        try:
            folder = self.set_output_var.get().strip()
            if not folder:
                raise ValueError("Choose a library folder.")
            out_dir = Path(folder).expanduser().resolve()
            cfg = AppSettings.from_dict({
                **self.manager.settings.to_dict(),
                "output_dir": str(out_dir), "delay": self.set_delay_var.get(),
                "crawl_workers": self.set_crawl_workers_var.get(),
                "download_workers": self.set_dl_workers_var.get(),
                "timeout": self.set_timeout_var.get(),
                "verify_ssl": self.set_verify_ssl_var.get(),
                "respect_robots": self.set_robots_var.get(), "theme": self.current_theme,
            })
            if not 0 <= cfg.delay <= 10 or cfg.delay != self.set_delay_var.get() or (
                cfg.crawl_workers, cfg.download_workers, cfg.timeout
            ) != (self.set_crawl_workers_var.get(), self.set_dl_workers_var.get(), self.set_timeout_var.get()):
                raise ValueError("Use 0–10 seconds delay, 1–16 crawlers, 1–12 downloads and 5–120 seconds timeout.")
            out_dir.mkdir(parents=True, exist_ok=True)
            self.manager.save_settings(cfg)
        except (tk.TclError, ValueError, OSError) as exc:
            messagebox.showerror("Settings not saved", str(exc), parent=self.root)
            return
        self.manager.output_dir = out_dir
        self.output_path_var.set(f"Library: {out_dir.resolve()}")
        self._update_dest_preview()
        self._sync_on_open = True
        self._task_snapshot = None
        self._refresh_tools_files()
        self.log(f"[ok] Settings saved (library={out_dir.resolve()}, delay={cfg.delay}s, ssl={cfg.verify_ssl})")
        messagebox.showinfo("Saved", "Settings saved.", parent=self.root)

    def log(self, message: str) -> None:
        m = re.match(r"^\[(\w+)\]\s*(.*)$", message)
        level, body = (m.group(1).lower(), m.group(2)) if m else ("info", message)
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        filt = self.log_filter_var.get()
        visible = filt == "All" or filt == level

        self.log_text.configure(state="normal")
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > self._LOG_MAX_LINES:
            self.log_text.delete("1.0", f"{lines - self._LOG_MAX_LINES + 200}.0")

        start_idx = self.log_text.index("end-1c")
        self.log_text.insert(tk.END, f"[{ts}] ")
        ts_end = self.log_text.index("end-1c")
        self.log_text.tag_add("time", start_idx, ts_end)

        lv_tag = level if level in ("ok", "down", "skip", "warn", "error", "cancel", "scan") else "info"
        self.log_text.insert(tk.END, f"[{level.upper():6s}] ")
        lv_end = self.log_text.index("end-1c")
        self.log_text.tag_add(lv_tag, ts_end, lv_end)
        self.log_text.insert(tk.END, body + "\n")
        if not visible:
            self.log_text.tag_add("hidden_by_filter", start_idx, self.log_text.index("end-1c"))
            self.log_text.tag_configure("hidden_by_filter", elide=True)
        if self.log_autoscroll_var.get():
            self.log_text.see(tk.END)
        self.log_text.configure(state="disabled")
        total_lines = int(self.log_text.index("end-1c").split(".")[0]) - 1
        self.log_line_var.set(f"{total_lines:,} lines")

    def _apply_log_filter(self) -> None:
        filt = self.log_filter_var.get()
        self.log_text.configure(state="normal")
        self.log_text.tag_configure("hidden_by_filter", elide=True)
        idx = "1.0"
        while True:
            match = self.log_text.search(r"^\[\d{2}:\d{2}:\d{2}(?:\.\d{3})?\]\s+\[(\w+)\s*\]", idx, stopindex="end", regexp=True)
            if not match:
                break
            line_end = self.log_text.index(f"{match} lineend+1c")
            whole = self.log_text.get(match, f"{match} lineend")
            lm = re.match(r"^\[\d{2}:\d{2}:\d{2}(?:\.\d{3})?\]\s+\[(\w+)\s*\]", whole)
            if lm:
                lv = lm.group(1).lower()
                if filt != "All" and filt != lv:
                    self.log_text.tag_add("hidden_by_filter", match, line_end)
                else:
                    self.log_text.tag_remove("hidden_by_filter", match, line_end)
            idx = self.log_text.index(f"{match}+1line")
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self.log_line_var.set("0 lines")

    def _copy_log(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(self.log_text.get("1.0", "end"))
        self.log("[ok] Log copied to clipboard")

    def _fmt_duration(self, seconds: float) -> str:
        s = int(max(0, seconds))
        h, r = divmod(s, 3600)
        m, s = divmod(r, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"

    def _tick_elapsed(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive() and self.run_start_time:
            self.elapsed_label.configure(text=f"{self._fmt_duration(time.monotonic() - self.run_start_time)}")
        else:
            self.elapsed_label.configure(text="")
        self.root.after(500, self._tick_elapsed)

    def _log_from_thread(self, msg: str) -> None:
        self._safe_update(lambda: self.log(msg))

    def _safe_update(self, cb) -> None:
        try:
            self.root.after(0, cb)
        except Exception:
            pass

    def open_output_folder(self) -> None:
        folder = self.manager.output_dir.resolve()
        folder.mkdir(parents=True, exist_ok=True)
        if hasattr(os, "startfile"):
            os.startfile(folder)
            self.log(f"[ok] Opened library: {folder}")


def launch_gui() -> None:
    from .single_instance import SingleInstanceGuard

    guard = SingleInstanceGuard("NexLifTech_IGNOUBookDownloader")
    if not guard.acquire_or_activate():
        return
    try:
        root = tk.Tk()
        DownloaderApp(root)
        guard.set_tk_window(root)
        root.mainloop()
    finally:
        guard.release()
