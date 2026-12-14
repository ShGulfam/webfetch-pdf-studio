# WebFetch & PDF Batch Studio (Universal URL & eGyanKosh Downloader)

Modular desktop GUI and CLI application in Python to crawl, download, organize, merge, and OCR-compress PDFs and study books from **any website URL, Apache/Nginx open directory, sitemap, or IGNOU eGyanKosh**, built by **Sheikh Gulfam** ([NexLifTech](https://nexliftech.space/)).

## Features

1. **Multi-Site & Open-Directory Crawler**: Fetches `.pdf`, `.epub`, `.djvu`, `.docx`, `.pptx`, `.zip`, and study archives from any website path (`subpath` / `domain` / `external_files` scopes) or sitemaps, respecting `robots.txt`.
2. **eGyanKosh Deep Descendant Crawler**: Crawls communities, collections, paginated listings, and item pages strictly downward (never looping back into parent breadcrumbs), with Block-vs-Unit filtering and language filters.
3. **Resume & Integrity Verification**: Writes safely via `.part` temporary files, supports HTTP `Range` resume, verifies file magic bytes (`%PDF-`, `PK`), and rejects HTML error/login pages.
4. **Structured Library Organization & Folder Re-Organizer**: Organizes files cleanly by Source / Degree / Semester / Subject.
5. **PDF Merger & OCR Compressor**: Merges multiple PDFs with an auto-generated page-numbered Table of Contents + bookmarks, and compresses scanned documents using PyMuPDF.

## Run From Source (CLI & GUI)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Launch Desktop GUI
.\.venv\Scripts\python.exe run.py

# CLI Scan / Download / Merge / Compress
.\.venv\Scripts\python.exe run.py scan "https://example.org/books/" --ext .pdf,.epub
.\.venv\Scripts\python.exe run.py download "https://egyankosh.ac.in/handle/123456789/53529"
.\.venv\Scripts\python.exe run.py merge part1.pdf part2.pdf -o merged.pdf --title "Course Pack"
.\.venv\Scripts\python.exe run.py compress input.pdf --dpi 150 --quality 65
```

## Run Unit Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

## Build Standalone Windows Executable Locally

Compiled binaries are not tracked in Git history (`build_exe.ps1` and `IGNOU_Book_Downloader.spec` are included so any developer can build the portable `.exe` cleanly from source):

```powershell
.\build_exe.ps1
```
