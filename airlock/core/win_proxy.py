"""Windows per-user Internet Settings proxy manager with atomic backup and recovery."""

from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes
import json
import logging
from pathlib import Path
import signal
import sys
import threading
from dataclasses import asdict, dataclass
from typing import Any, Callable, Optional

from airlock import config

logger = logging.getLogger("airlock.win_proxy")

INTERNET_SETTINGS_KEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
INTERNET_OPTION_SETTINGS_CHANGED = 39
INTERNET_OPTION_REFRESH = 37
DEFAULT_PROXY_OVERRIDE = "localhost;127.*;[::1];<local>"


@dataclass
class ProxySnapshot:
    proxy_enable: int = 0
    proxy_server: Optional[str] = None
    proxy_override: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProxySnapshot":
        return cls(
            proxy_enable=int(data.get("proxy_enable", 0)),
            proxy_server=data.get("proxy_server"),
            proxy_override=data.get("proxy_override"),
        )


def notify_wininet_proxy_changed() -> bool:
    """Broadcast WinINet options so browsers immediately reload HKCU proxy settings."""
    if sys.platform != "win32":
        return False
    try:
        wininet = ctypes.WinDLL("wininet", use_last_error=True)
        fn = wininet.InternetSetOptionW
        fn.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD]
        fn.restype = wintypes.BOOL
        ok1 = bool(fn(None, INTERNET_OPTION_SETTINGS_CHANGED, None, 0))
        ok2 = bool(fn(None, INTERNET_OPTION_REFRESH, None, 0))
        return ok1 and ok2
    except Exception as exc:  # pragma: no cover - defensive OS guard
        logger.warning("Failed to broadcast WinINet proxy refresh: %s", exc)
        return False


def generate_restore_network_bat(output_path: Path | str | None = None) -> Path:
    """Write standalone `restore_network.bat` emergency proxy reset utility."""
    target = Path(output_path) if output_path is not None else config.RESTORE_SCRIPT_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    content = (
        "@echo off\r\n"
        "echo [Airlock] Resetting Windows HKCU Internet Proxy settings (ProxyEnable=0)...\r\n"
        'reg add "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings" '
        "/v ProxyEnable /t REG_DWORD /d 0 /f\r\n"
        'reg delete "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings" '
        "/v ProxyServer /f >nul 2>&1\r\n"
        'powershell -NoProfile -ExecutionPolicy Bypass -Command "'
        "$sig = '[DllImport(\\\"wininet.dll\\\", SetLastError=true)] public static extern bool "
        "InternetSetOption(IntPtr h, int o, IntPtr b, int l);'; "
        "$t = Add-Type -MemberDefinition $sig -Name WinInet -Namespace AirlockRestore -PassThru; "
        "[void]$t::InternetSetOption([IntPtr]::Zero, 39, [IntPtr]::Zero, 0); "
        '[void]$t::InternetSetOption([IntPtr]::Zero, 37, [IntPtr]::Zero, 0)" >nul 2>&1\r\n'
        "echo [Airlock] Windows Internet proxy disabled successfully.\r\n"
    )
    target.write_text(content, encoding="utf-8")
    return target


class WinProxyManager:
    """Manages Windows `HKCU` proxy settings with crash-recovery backup and clean exit hooks."""

    def __init__(
        self,
        *,
        proxy_host: str = config.PROXY_HOST,
        proxy_port: int = config.PROXY_PORT,
        backup_path: Path | str | None = None,
        dry_run: bool = False,
    ) -> None:
        self.proxy_host = proxy_host
        self.proxy_port = proxy_port
        self.proxy_address = f"{proxy_host}:{proxy_port}"
        self.backup_path = (
            Path(backup_path) if backup_path is not None else config.PROXY_BACKUP_PATH
        )
        self.dry_run = dry_run or (sys.platform != "win32")
        self._lock = threading.RLock()
        self._enabled_by_airlock = False
        self._exit_handlers_installed = False
        self._simulated_state = ProxySnapshot(proxy_enable=0, proxy_server=None, proxy_override=None)

    @property
    def is_enabled(self) -> bool:
        with self._lock:
            return self._enabled_by_airlock

    def read_current_settings(self) -> ProxySnapshot:
        """Read current HKCU Internet Settings proxy values."""
        with self._lock:
            if self.dry_run:
                return ProxySnapshot(
                    proxy_enable=self._simulated_state.proxy_enable,
                    proxy_server=self._simulated_state.proxy_server,
                    proxy_override=self._simulated_state.proxy_override,
                )

            import winreg

            proxy_enable = 0
            proxy_server: Optional[str] = None
            proxy_override: Optional[str] = None
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, INTERNET_SETTINGS_KEY, 0, winreg.KEY_READ
                ) as key:
                    try:
                        val, _ = winreg.QueryValueEx(key, "ProxyEnable")
                        proxy_enable = int(val)
                    except FileNotFoundError:
                        proxy_enable = 0

                    try:
                        val, _ = winreg.QueryValueEx(key, "ProxyServer")
                        proxy_server = str(val)
                    except FileNotFoundError:
                        proxy_server = None

                    try:
                        val, _ = winreg.QueryValueEx(key, "ProxyOverride")
                        proxy_override = str(val)
                    except FileNotFoundError:
                        proxy_override = None
            except OSError as exc:
                logger.error("Unable to read HKCU Internet Settings: %s", exc)

            return ProxySnapshot(
                proxy_enable=proxy_enable,
                proxy_server=proxy_server,
                proxy_override=proxy_override,
            )

    def _write_settings(self, snapshot: ProxySnapshot) -> None:
        if self.dry_run:
            self._simulated_state = ProxySnapshot(
                proxy_enable=snapshot.proxy_enable,
                proxy_server=snapshot.proxy_server,
                proxy_override=snapshot.proxy_override,
            )
            return

        import winreg

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, INTERNET_SETTINGS_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, int(snapshot.proxy_enable))
            if snapshot.proxy_server is not None:
                winreg.SetValueEx(key, "ProxyServer", 0, winreg.REG_SZ, snapshot.proxy_server)
            else:
                try:
                    winreg.DeleteValue(key, "ProxyServer")
                except FileNotFoundError:
                    pass

            if snapshot.proxy_override is not None:
                winreg.SetValueEx(key, "ProxyOverride", 0, winreg.REG_SZ, snapshot.proxy_override)
            else:
                try:
                    winreg.DeleteValue(key, "ProxyOverride")
                except FileNotFoundError:
                    pass

        notify_wininet_proxy_changed()

    def _is_pointing_to_airlock(self, snapshot: ProxySnapshot) -> bool:
        if not snapshot.proxy_server:
            return False
        return self.proxy_address in snapshot.proxy_server

    def _load_backup(self) -> Optional[ProxySnapshot]:
        if not self.backup_path.exists():
            return None
        try:
            raw = json.loads(self.backup_path.read_text(encoding="utf-8"))
            snap = ProxySnapshot.from_dict(raw)
            # Guard against corrupted backup that captured Airlock's own proxy address.
            if self._is_pointing_to_airlock(snap):
                return ProxySnapshot(proxy_enable=0, proxy_server=None, proxy_override=snap.proxy_override)
            return snap
        except Exception as exc:
            logger.warning("Failed to parse proxy backup %s: %s", self.backup_path, exc)
            return None

    def _save_backup(self, snapshot: ProxySnapshot) -> None:
        self.backup_path.parent.mkdir(parents=True, exist_ok=True)
        self.backup_path.write_text(
            json.dumps(snapshot.to_dict(), indent=2), encoding="utf-8"
        )

    def recover_if_stale_on_startup(self) -> bool:
        """Detect leftover Airlock proxy settings from a hard crash and restore clean state."""
        with self._lock:
            current = self.read_current_settings()
            if current.proxy_enable == 1 and self._is_pointing_to_airlock(current):
                backup = self._load_backup() or ProxySnapshot(
                    proxy_enable=0, proxy_server=None, proxy_override=None
                )
                logger.warning(
                    "Detected stale Airlock proxy settings on startup; restoring previous settings."
                )
                self._write_settings(backup)
                self._enabled_by_airlock = False
                return True
            return False

    def enable(self) -> None:
        """Back up current user proxy settings (if not already enabled) and point HKCU to Airlock."""
        with self._lock:
            if self._enabled_by_airlock:
                return

            current = self.read_current_settings()
            if not self._is_pointing_to_airlock(current):
                self._save_backup(current)
            elif not self.backup_path.exists():
                self._save_backup(ProxySnapshot(proxy_enable=0, proxy_server=None, proxy_override=None))

            target = ProxySnapshot(
                proxy_enable=1,
                proxy_server=self.proxy_address,
                proxy_override=DEFAULT_PROXY_OVERRIDE,
            )
            self._write_settings(target)
            self._enabled_by_airlock = True
            logger.info("Enabled Windows system proxy -> %s", self.proxy_address)

    def enforce_active(self) -> bool:
        """Proxy Tamper Guard: verify HKCU proxy is active and immediately re-apply if disabled.

        Returns True if a tamper repair was required and re-applied, False if already intact.
        """
        with self._lock:
            if not self._enabled_by_airlock:
                self.enable()
                return False

            current = self.read_current_settings()
            if current.proxy_enable == 1 and self._is_pointing_to_airlock(current):
                return False

            logger.warning(
                "Proxy Tamper Guard: detected external proxy disable/change (ProxyEnable=%s, ProxyServer=%r); re-applying %s.",
                current.proxy_enable,
                current.proxy_server,
                self.proxy_address,
            )
            target = ProxySnapshot(
                proxy_enable=1,
                proxy_server=self.proxy_address,
                proxy_override=DEFAULT_PROXY_OVERRIDE,
            )
            self._write_settings(target)
            return True

    def restore(self) -> None:
        """Idempotently restore the user's pre-Airlock Windows proxy configuration."""
        with self._lock:
            current = self.read_current_settings()
            if not self._enabled_by_airlock and not (
                current.proxy_enable == 1 and self._is_pointing_to_airlock(current)
            ):
                return

            backup = self._load_backup() or ProxySnapshot(
                proxy_enable=0, proxy_server=None, proxy_override=None
            )
            try:
                self._write_settings(backup)
                logger.info("Restored original Windows proxy settings (ProxyEnable=%s).", backup.proxy_enable)
            except Exception as exc:
                logger.error("Failed to restore Windows proxy settings cleanly: %s", exc)
            finally:
                self._enabled_by_airlock = False

    def install_exit_handlers(
        self, extra_shutdown_callback: Optional[Callable[[], None]] = None
    ) -> None:
        """Register `atexit` and OS signal hooks to ensure proxy restoration on shutdown."""
        with self._lock:
            if self._exit_handlers_installed:
                return
            self._exit_handlers_installed = True

        atexit.register(self.restore)

        if threading.current_thread() is not threading.main_thread():
            return

        signals_to_hook = [signal.SIGINT, signal.SIGTERM]
        sigbreak = getattr(signal, "SIGBREAK", None)
        if sigbreak is not None:
            signals_to_hook.append(sigbreak)

        for sig in signals_to_hook:
            prev_handler = signal.getsignal(sig)

            def _make_handler(previous: Any) -> Callable[[int, Any], None]:
                def _handler(signum: int, frame: Any) -> None:
                    logger.info("Received signal %s; restoring Windows proxy settings.", signum)
                    self.restore()
                    if extra_shutdown_callback is not None:
                        try:
                            extra_shutdown_callback()
                        except Exception:
                            pass
                    if callable(previous) and previous not in (
                        signal.SIG_DFL,
                        signal.SIG_IGN,
                    ):
                        previous(signum, frame)
                    elif signum == signal.SIGINT:
                        raise KeyboardInterrupt

                return _handler

            try:
                signal.signal(sig, _make_handler(prev_handler))
            except (ValueError, OSError):
                pass
