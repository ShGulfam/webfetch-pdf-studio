"""Application path resolution for both source runs and frozen PyInstaller executables."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppPaths:
    app_dir: Path
    data_dir: Path
    library_dir: Path
    tasks_file: Path
    history_file: Path
    manifest_file: Path
    settings_file: Path
    profiles_file: Path


def get_app_dir() -> Path:
    """Resolve the persistent root directory where data/ and library/ live.

    When running from source, this is the repository root (parent of src/).
    When running as a frozen PyInstaller executable, this is the directory
    containing the .exe (or its parent if launched directly from dist/).
    """
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if exe_dir.name.lower() == "dist" and (
            (exe_dir.parent / "data").exists() or (exe_dir.parent / "library").exists()
        ):
            return exe_dir.parent
        return exe_dir
    return Path(__file__).resolve().parents[2]


def get_default_paths(app_dir: Path | None = None) -> AppPaths:
    """Return canonical directory and state file paths under app_dir."""
    root = Path(app_dir).resolve() if app_dir is not None else get_app_dir()
    data_dir = root / "data"
    library_dir = root / "library"
    return AppPaths(
        app_dir=root,
        data_dir=data_dir,
        library_dir=library_dir,
        tasks_file=data_dir / "download_tasks.json",
        history_file=data_dir / "download_history.json",
        manifest_file=data_dir / "download_manifest.json",
        settings_file=data_dir / "settings.json",
        profiles_file=data_dir / "site_profiles.json",
    )
