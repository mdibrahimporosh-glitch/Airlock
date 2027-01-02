"""Central configuration and PyInstaller-aware path resolution for Airlock v1.0."""

from __future__ import annotations

import os
from pathlib import Path
import sys


def _parse_bool_env(var_name: str, default: bool) -> bool:
    raw = os.environ.get(var_name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _is_dir_writable(directory: Path) -> bool:
    """Return True if `directory` permits creating/writing runtime files."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".airlock_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def resolve_resource_dir() -> Path:
    """Return directory holding bundled read-only assets (`airlock/ui`, `assets/`).

    Supports both PyInstaller (`sys._MEIPASS`) and standard Python source execution.
    """
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resolve_runtime_base_dir() -> Path:
    """Return persistent writable directory for `data/`, `logs/`, and `restore_network.bat`.

    - In dev mode: repository root.
    - In frozen `Airlock.exe`: directory beside `Airlock.exe` if writable,
      falling back to `%LOCALAPPDATA%\\Airlock` if installed under a protected path.
    """
    override = os.environ.get("AIRLOCK_DATA_ROOT")
    if override:
        return Path(override).resolve()

    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if _is_dir_writable(exe_dir):
            return exe_dir
        local_appdata = Path(
            os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
        )
        return (local_appdata / "Airlock").resolve()

    return Path(__file__).resolve().parent.parent


IS_FROZEN: bool = bool(getattr(sys, "frozen", False))

# v1.0 Exam-Ready Defaults: Strict Mode ON by default (DEV_MODE = False).
# Can still be overridden via AIRLOCK_DEV_MODE=1 or toggled in UI Settings while idle.
if "AIRLOCK_DEV_MODE" in os.environ:
    DEV_MODE: bool = _parse_bool_env("AIRLOCK_DEV_MODE", False)
    STRICT_MODE: bool = not DEV_MODE
else:
    STRICT_MODE = _parse_bool_env("AIRLOCK_STRICT_MODE", True)
    DEV_MODE = not STRICT_MODE

# Local network bindings (loopback-only for security)
API_HOST: str = "127.0.0.1"
API_PORT: int = int(os.environ.get("AIRLOCK_API_PORT", "8765"))

PROXY_HOST: str = "127.0.0.1"
PROXY_PORT: int = int(os.environ.get("AIRLOCK_PROXY_PORT", "8766"))

# Bundled read-only resource paths (UI static files & icons)
PACKAGE_DIR: Path = Path(__file__).resolve().parent
RESOURCE_DIR: Path = resolve_resource_dir()
UI_DIR: Path = (
    RESOURCE_DIR / "airlock" / "ui" if IS_FROZEN else PACKAGE_DIR / "ui"
)
ASSETS_DIR: Path = RESOURCE_DIR / "assets"
ICON_ICO_PATH: Path = ASSETS_DIR / "airlock.ico"
ICON_PNG_PATH: Path = ASSETS_DIR / "airlock.png"


def resolve_bundled_custom_wallpaper(assets_dir: Path | None = None) -> Path | None:
    """Locate the bundled custom Earth wallpaper (`assets/custom_wallpaper.*`) if present."""
    base = assets_dir if assets_dir is not None else ASSETS_DIR
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        cand = base / f"custom_wallpaper{ext}"
        if cand.exists():
            return cand
    return None

# Persistent writable runtime paths (SQLite WAL DB, logs, wallpaper, backup, emergency bat)
BASE_DIR: Path = resolve_runtime_base_dir()
DATA_DIR: Path = BASE_DIR / "data"
LOG_DIR: Path = BASE_DIR / "logs"

DB_PATH: Path = DATA_DIR / "airlock.db"
PROXY_BACKUP_PATH: Path = DATA_DIR / "proxy_backup.json"
WALLPAPER_OUTPUT_PATH: Path = DATA_DIR / "routine_wallpaper.png"
WALLPAPER_CUSTOM_BG_PATH: Path = DATA_DIR / "custom_wallpaper_bg.png"
WALLPAPER_BACKUP_JSON_PATH: Path = DATA_DIR / "original_wallpaper.json"
LOG_PATH: Path = LOG_DIR / "airlock.log"
RESTORE_SCRIPT_PATH: Path = BASE_DIR / "restore_network.bat"

# Desktop Window parameters
WINDOW_TITLE: str = "Airlock"
WINDOW_DEFAULT_WIDTH: int = 1220
WINDOW_DEFAULT_HEIGHT: int = 800
WINDOW_MIN_WIDTH: int = 1050
WINDOW_MIN_HEIGHT: int = 700
WINDOW_BG_COLOR: str = "#000000"
SINGLE_INSTANCE_MUTEX_NAME: str = r"Local\AirlockDesktopSingleInstanceMutex_v1"

# Engine intervals (seconds)
APP_SCAN_INTERVAL_SEC: float = 1.5
SCHEDULER_TICK_INTERVAL_SEC: float = 1.0
PROXY_TAMPER_CHECK_INTERVAL_SEC: float = 2.0
QUICK_BLOCK_CHECKPOINT_INTERVAL_SEC: float = 5.0
NOTIFICATION_DURATION_SEC: float = 6.0

# SQLite concurrency parameters
SQLITE_TIMEOUT_SEC: float = 30.0
SQLITE_BUSY_TIMEOUT_MS: int = 30000

# Async proxy timeouts & buffer limits
PROXY_HEADER_TIMEOUT_SEC: float = 15.0
PROXY_CONNECT_TIMEOUT_SEC: float = 10.0
PROXY_IDLE_TIMEOUT_SEC: float = 120.0
PROXY_BUFFER_SIZE: int = 65536
PROXY_MAX_HEADER_BYTES: int = 65536

# Observability limits
BLOCKED_LOG_MAX_ENTRIES: int = 100
LOG_MAX_BYTES: int = 5 * 1024 * 1024  # 5 MiB
LOG_BACKUP_COUNT: int = 3


def ensure_runtime_dirs() -> None:
    """Create runtime data and log directories if they do not exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
