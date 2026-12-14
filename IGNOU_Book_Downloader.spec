# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files

certifi_datas = collect_data_files("certifi")

a = Analysis(
    ["run.py"],
    pathex=["src"],
    binaries=[],
    datas=certifi_datas,
    hiddenimports=[
        "lxml._elementpath",
        "pymupdf",
        "PIL._tkinter_finder",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "onnxruntime",
        "numpy",
        "networkx",
        "pymupdf_layout",
        "pymupdf4llm",
        "pytest",
        "matplotlib",
        "scipy",
        "pandas",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="IGNOU_Book_Downloader",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
