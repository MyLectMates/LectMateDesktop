# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller one-file spec for LectMate Desktop.

Build from the repository root with ``build.ps1`` (or ``pyinstaller --clean
--noconfirm LectMate.spec``).  The executable is windowed, ships its Qt theme
and icon at the same relative paths used by a source checkout, and bundles the
runtime data required by sounddevice, websockets, requests and certifi.
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH)

datas = [
    (str(ROOT / "lectmate" / "ui" / "theme.qss"), "lectmate/ui"),
    (str(ROOT / "assets" / "lectmate.ico"), "assets"),
]
binaries = []
hiddenimports = [
    "sounddevice",
    "_sounddevice_data",
    "websockets",
    "websockets.asyncio",
    "websockets.asyncio.client",
    "websockets.asyncio.connection",
    "websockets.sync",
    "websockets.sync.client",
    "requests",
    "certifi",
    "mutagen",
    "PySide6.QtMultimedia",
]
hiddenimports += collect_submodules("mutagen")

# PortAudio ships as binaries inside _sounddevice_data; collect_all() keeps the
# package data and the platform DLLs together.
package_datas, package_binaries, package_hiddenimports = collect_all("_sounddevice_data")
datas += package_datas
binaries += package_binaries
hiddenimports += package_hiddenimports

# certifi needs its CA bundle on disk.  requests/websockets only contribute
# metadata and type markers; their runtime modules are imported normally.
for package in ("certifi", "requests", "websockets"):
    datas += collect_data_files(package)

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tests", "scripts", "pytest", "_pytest", "pytest_asyncio"],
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
    name="LectMate",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "lectmate.ico"),
)
