# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification for Airlock v1.0 standalone Windows desktop app (`--onedir --noconsole`)."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

project_root = Path(SPECPATH).resolve()

datas = [
    (str(project_root / "airlock" / "ui"), "airlock/ui"),
    (str(project_root / "assets"), "assets"),
]
binaries = []
hiddenimports = [
    "airlock",
    "airlock.config",
    "airlock.desktop_app",
    "airlock.icon_assets",
    "airlock.api.server",
    "airlock.core.app_blocker",
    "airlock.core.autostart",
    "airlock.core.db",
    "airlock.core.domain_matcher",
    "airlock.core.models",
    "airlock.core.notifier",
    "airlock.core.scheduler",
    "airlock.core.wallpaper_engine",
    "airlock.core.web_blocker",
    "airlock.core.win_proxy",
    "anyio._backends._asyncio",
    "h11",
    "httpx",
    "psutil",
    "PIL.IcoImagePlugin",
    "PIL.PngImagePlugin",
    "PIL.JpegImagePlugin",
    "PIL.WebPImagePlugin",
    "PIL.ImageColor",
    "PIL.ImageFilter",
    "PIL.ImageFont",
    "PIL.ImageOps",
]

for pkg in ("webview", "pythonnet", "clr_loader"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

for mod in ("pystray", "uvicorn"):
    hiddenimports += collect_submodules(mod)

excludes = [
    "altair",
    "matplotlib",
    "numpy",
    "pandas",
    "pyarrow",
    "pydeck",
    "pytest",
    "scipy",
    "selenium",
    "streamlit",
    "tkinter",
    "yt_dlp",
]

a = Analysis(
    [str(project_root / "run_airlock.py")],
    pathex=[str(project_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Airlock",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(project_root / "assets" / "airlock.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Airlock",
)
