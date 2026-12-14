"""Launcher script for both source execution and PyInstaller frozen executable."""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure src/ is importable when invoked directly as `python run.py`
_ROOT = Path(__file__).resolve().parent
_SRC = _ROOT / "src"
if _SRC.exists() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from ignou_downloader.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
