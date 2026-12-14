"""Core data models for tasks, crawl candidates, settings, and catalog presets."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


DEFAULT_BOOK_EXTENSIONS = [
    ".pdf",
    ".epub",
    ".djvu",
    ".mobi",
    ".azw3",
    ".docx",
    ".doc",
    ".pptx",
    ".ppt",
    ".xlsx",
    ".txt",
    ".zip",
]

EXTENSION_GROUPS: dict[str, list[str]] = {
    "PDF Only": [".pdf"],
    "All Books & Docs": [".pdf", ".epub", ".djvu", ".mobi", ".azw3", ".docx", ".doc", ".txt"],
    "Books + Slides + Sheets": [".pdf", ".epub", ".djvu", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".txt"],
    "Books + Archives": DEFAULT_BOOK_EXTENSIONS,
}

# Built-in IGNOU MSc DSA presets (verified live eGyanKosh handles)
BUILTIN_PRESETS: list[dict[str, str]] = [
    {
        "source_label": "IGNOU",
        "degree": "MSc DSA",
        "semester": "Semester 1",
        "subject": "1_061 Mathematical Foundations",
        "url": "https://egyankosh.ac.in/handle/123456789/121379",
    },
    {
        "source_label": "IGNOU",
        "degree": "MSc DSA",
        "semester": "Semester 1",
        "subject": "2_062 intro to Data Science",
        "url": "https://egyankosh.ac.in/handle/123456789/120483",
    },
    {
        "source_label": "IGNOU",
        "degree": "MSc DSA",
        "semester": "Semester 1",
        "subject": "3_063 Data Structures using Python",
        "url": "https://egyankosh.ac.in/handle/123456789/121563",
    },
    {
        "source_label": "IGNOU",
        "degree": "MSc DSA",
        "semester": "Semester 1",
        "subject": "4_207 DBMS",
        "url": "https://egyankosh.ac.in/handle/123456789/118710",
    },
    {
        "source_label": "IGNOU",
        "degree": "MSc DSA",
        "semester": "Semester 1",
        "subject": "5_MCSL-064 Data Structures Using Python Lab",
        "url": "https://egyankosh.ac.in/handle/123456789/123283",
    },
    {
        "source_label": "IGNOU",
        "degree": "MSc DSA",
        "semester": "Semester 1",
        "subject": "6_MCSL-065 Data Science Lab",
        "url": "https://egyankosh.ac.in/handle/123456789/120481",
    },
    {
        "source_label": "IGNOU",
        "degree": "MSc DSA",
        "semester": "Semester 2",
        "subject": "1_066 Mathematical Foundations 2",
        "url": "https://egyankosh.ac.in/handle/123456789/125376",
    },
    {
        "source_label": "IGNOU",
        "degree": "MSc DSA",
        "semester": "Semester 2",
        "subject": "2_067 Data Wrangling&Visualisation",
        "url": "https://egyankosh.ac.in/handle/123456789/126103",
    },
    {
        "source_label": "IGNOU",
        "degree": "MSc DSA",
        "semester": "Semester 2",
        "subject": "3_068 Predictive Data Analysis",
        "url": "https://egyankosh.ac.in/handle/123456789/124544",
    },
    {
        "source_label": "IGNOU",
        "degree": "MSc DSA",
        "semester": "Semester 2",
        "subject": "4_224 AI&ML",
        "url": "https://egyankosh.ac.in/handle/123456789/118716",
    },
    {
        "source_label": "IGNOU",
        "degree": "MSc DSA",
        "semester": "Semester 2",
        "subject": "MCSL-069 Artificial Intelligence & Machine Learning Lab",
        "url": "https://egyankosh.ac.in/handle/123456789/125294",
    },
    {
        "source_label": "IGNOU",
        "degree": "MSc DSA",
        "semester": "Semester 2",
        "subject": "MCSL-070 Data Analysis Lab",
        "url": "https://egyankosh.ac.in/handle/123456789/125374",
    },
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_extensions(exts: list[str] | str | None) -> list[str]:
    if not exts:
        return [".pdf"]
    if isinstance(exts, str):
        raw = [p.strip().lower() for p in exts.replace(";", ",").split(",") if p.strip()]
    else:
        raw = [str(p).strip().lower() for p in exts if str(p).strip()]
    out: list[str] = []
    for ext in raw:
        if not ext.startswith("."):
            ext = "." + ext
        if ext not in out:
            out.append(ext)
    return out or [".pdf"]


@dataclass
class DownloadTask:
    subject: str
    url: str
    site_mode: str = "auto"          # auto | egyankosh | generic_dir | generic_site | single_page
    source_label: str = ""           # e.g. IGNOU, Other_Sites, MIT_OCW
    degree: str = ""                 # e.g. MSc_DSA, BSc_Botany, BCA
    semester: str = ""               # e.g. Sem-I, Sem-II, 1st_Year
    lang: str = "all"                # all | english | hindi
    extensions: list[str] = field(default_factory=lambda: [".pdf"])
    scope: str = "subpath"           # subpath | domain | external_files
    max_depth: int = 5
    max_pages: int = 500
    include_pattern: str = ""
    exclude_pattern: str = ""
    preserve_tree: bool = True
    prefer_block_pdfs: bool = True
    output_dir: str = ""
    added_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "DownloadTask":
        return cls(
            subject=str(raw.get("subject", "Untitled")).strip() or "Untitled",
            url=str(raw.get("url", "")).strip(),
            site_mode=str(raw.get("site_mode", "auto") or "auto").lower(),
            source_label=str(raw.get("source_label", "") or "").strip(),
            degree=str(raw.get("degree", "") or "").strip(),
            semester=str(raw.get("semester", "") or "").strip(),
            lang=str(raw.get("lang", "all") or "all").lower(),
            extensions=normalize_extensions(raw.get("extensions", [".pdf"])),
            scope=str(raw.get("scope", "subpath") or "subpath").lower(),
            max_depth=max(0, int(raw.get("max_depth", 5))),
            max_pages=max(1, int(raw.get("max_pages", 500))),
            include_pattern=str(raw.get("include_pattern", "") or "").strip(),
            exclude_pattern=str(raw.get("exclude_pattern", "") or "").strip(),
            preserve_tree=bool(raw.get("preserve_tree", True)),
            prefer_block_pdfs=bool(raw.get("prefer_block_pdfs", True)),
            output_dir=str(raw.get("output_dir", "") or "").strip(),
            added_at=str(raw.get("added_at", "") or utc_now_iso()),
        )


@dataclass
class CrawlCandidate:
    page_url: str
    title: str
    file_urls: list[str]
    page_type: str = "other"         # block | unit | directory | page | direct | other
    rel_path: list[str] = field(default_factory=list)
    selected: bool = True
    parent_url: str = ""
    file_names: list[str] = field(default_factory=list)


@dataclass
class TaskLocalStatus:
    target_dir: str
    valid_files: int
    partial_files: int
    broken_files: int
    deleted_files: int
    state: str          # downloaded | pending | needs_retry | empty_no_url
    summary: str


@dataclass
class AppSettings:
    output_dir: str = ""
    delay: float = 0.3
    crawl_workers: int = 6
    download_workers: int = 4
    timeout: int = 25
    retries: int = 3
    verify_ssl: bool = False
    respect_robots: bool = True
    theme: str = "dark"
    default_extensions: list[str] = field(default_factory=lambda: [".pdf", ".epub", ".docx", ".djvu", ".zip"])

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AppSettings":
        return cls(
            output_dir=str(raw.get("output_dir", "") or "").strip(),
            delay=max(0.0, float(raw.get("delay", 0.3))),
            crawl_workers=max(1, min(16, int(raw.get("crawl_workers", 6)))),
            download_workers=max(1, min(12, int(raw.get("download_workers", 4)))),
            timeout=max(5, min(120, int(raw.get("timeout", 25)))),
            retries=max(0, min(8, int(raw.get("retries", 3)))),
            verify_ssl=bool(raw.get("verify_ssl", False)),
            respect_robots=bool(raw.get("respect_robots", True)),
            theme=str(raw.get("theme", "dark") or "dark").lower(),
            default_extensions=normalize_extensions(raw.get("default_extensions", [".pdf", ".epub", ".docx", ".djvu", ".zip"])),
        )
