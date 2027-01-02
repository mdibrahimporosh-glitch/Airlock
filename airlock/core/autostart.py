"""Windows Startup Auto-Run helper (`HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run`)."""

from __future__ import annotations

import logging
from pathlib import Path
import sys
import threading
from typing import Optional

from airlock import config

logger = logging.getLogger("airlock.autostart")

RUN_REGISTRY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "Airlock"


def build_autostart_command(custom_exe_path: Optional[Path] = None) -> str:
    """Build the command registered under `HKCU\\...\\Run` (`"Airlock.exe" --minimized`)."""
    if custom_exe_path is not None:
        return f'"{custom_exe_path.resolve()}" --minimized'

    if config.IS_FROZEN:
        return f'"{Path(sys.executable).resolve()}" --minimized'

    # In dev mode, prefer built dist\Airlock\Airlock.exe if available; else pythonw + run_airlock.py
    dist_exe = config.PACKAGE_DIR.parent / "dist" / "Airlock" / "Airlock.exe"
    if dist_exe.exists():
        return f'"{dist_exe.resolve()}" --minimized'

    py_exe = Path(sys.executable).resolve()
    pythonw = py_exe.with_name("pythonw.exe")
    runner = pythonw if pythonw.exists() else py_exe
    script = (config.PACKAGE_DIR.parent / "run_airlock.py").resolve()
    return f'"{runner}" "{script}" --minimized'


class WindowsAutoStartManager:
    """Reads, registers, and unregisters `Airlock.exe --minimized` in `HKCU\\...\\Run`."""

    def __init__(
        self,
        *,
        value_name: str = RUN_VALUE_NAME,
        custom_exe_path: Optional[Path] = None,
        dry_run: bool = False,
    ) -> None:
        self.value_name = value_name
        self.custom_exe_path = custom_exe_path
        self.dry_run = dry_run or (sys.platform != "win32")
        self._lock = threading.RLock()
        self._simulated_value: Optional[str] = None

    def get_registered_command(self) -> Optional[str]:
        with self._lock:
            if self.dry_run:
                return self._simulated_value

            import winreg

            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, RUN_REGISTRY_KEY, 0, winreg.KEY_READ
                ) as key:
                    val, _ = winreg.QueryValueEx(key, self.value_name)
                    return str(val) if val else None
            except FileNotFoundError:
                return None
            except OSError as exc:
                logger.warning("Unable to read HKCU Run registry key: %s", exc)
                return None

    def is_enabled(self) -> bool:
        return bool(self.get_registered_command())

    def set_enabled(self, enabled: bool) -> bool:
        """Register or remove Airlock auto-run on Windows login."""
        with self._lock:
            cmd = build_autostart_command(self.custom_exe_path)
            if self.dry_run:
                self._simulated_value = cmd if enabled else None
                return enabled

            import winreg

            try:
                with winreg.CreateKeyEx(
                    winreg.HKEY_CURRENT_USER,
                    RUN_REGISTRY_KEY,
                    0,
                    winreg.KEY_SET_VALUE,
                ) as key:
                    if enabled:
                        winreg.SetValueEx(
                            key, self.value_name, 0, winreg.REG_SZ, cmd
                        )
                        logger.info("Registered Windows Startup Auto-Run: %s", cmd)
                    else:
                        try:
                            winreg.DeleteValue(key, self.value_name)
                            logger.info("Unregistered Windows Startup Auto-Run.")
                        except FileNotFoundError:
                            pass
                return self.is_enabled()
            except OSError as exc:
                logger.error("Failed to update HKCU Run auto-start: %s", exc)
                return self.is_enabled()
