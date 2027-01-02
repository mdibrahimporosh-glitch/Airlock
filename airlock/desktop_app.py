"""Native Windows desktop wrapper for Airlock (`pywebview` + `pystray` + Single-Instance Guard)."""

from __future__ import annotations

import os
import sys


def _ensure_valid_stdio() -> None:
    """Guard against `sys.stdout`/`sys.stderr` being `None` in PyInstaller `--noconsole` builds."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


_ensure_valid_stdio()

import argparse
import asyncio
import ctypes
from ctypes import wintypes
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import threading
import time
from typing import Any, Optional
import urllib.error
import urllib.request

from PIL import Image
import pystray
import uvicorn
import webview

from airlock import config
from airlock.api.server import create_app
from airlock.core.app_blocker import AppBlocker
from airlock.core.autostart import WindowsAutoStartManager
from airlock.core.db import Database
from airlock.core.models import LiveStatus
from airlock.core.notifier import PopupNotifier
from airlock.core.scheduler import SchedulerEngine
from airlock.core.wallpaper_engine import WallpaperEngine
from airlock.core.web_blocker import BlockedActivityLog, WebBlockerProxy
from airlock.core.win_proxy import WinProxyManager, generate_restore_network_bat
from airlock.icon_assets import build_lock_icon_image, ensure_icon_assets

ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9

DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36

# Win32 COLORREF uses 0x00BBGGRR byte order: #09090B -> R=0x09, G=0x09, B=0x0B
COLORREF_DARK_SLATE = 0x000B0909
COLORREF_LIGHT_TEXT = 0x00FAFAFA


def configure_desktop_logging(log_path: Optional[Path] = None) -> logging.Logger:
    """Configure rotating file logging (plus console handler only when a real console exists)."""
    _ensure_valid_stdio()
    config.ensure_runtime_dirs()
    target_log = log_path if log_path is not None else config.LOG_PATH
    target_log.parent.mkdir(parents=True, exist_ok=True)

    fmt = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)-22s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger("airlock")
    root.setLevel(logging.INFO)
    for h in list(root.handlers):
        try:
            h.close()
        except Exception:
            pass
    root.handlers.clear()

    file_handler = RotatingFileHandler(
        filename=str(target_log),
        maxBytes=config.LOG_MAX_BYTES,
        backupCount=config.LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    if not config.IS_FROZEN and sys.stdout is not None:
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(fmt)
        root.addHandler(console)

    return root


class SingleInstanceGuard:
    """Win32 Named Mutex single-instance lock with existing-window focus wakeup."""

    def __init__(self, mutex_name: str = config.SINGLE_INSTANCE_MUTEX_NAME) -> None:
        self.mutex_name = mutex_name
        self._handle: Optional[int] = None
        self.already_running: bool = False

    def acquire(self) -> bool:
        """Return True if this process owns the primary instance lock; False if already running."""
        if sys.platform != "win32":
            return True

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_mutex = kernel32.CreateMutexW
        create_mutex.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        create_mutex.restype = wintypes.HANDLE

        handle = create_mutex(None, False, self.mutex_name)
        last_err = ctypes.get_last_error()
        if not handle:
            return True

        self._handle = int(handle)
        if last_err == ERROR_ALREADY_EXISTS:
            self.already_running = True
            return False
        return True

    def release(self) -> None:
        if sys.platform == "win32" and self._handle:
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel32.CloseHandle.restype = wintypes.BOOL
                kernel32.CloseHandle(wintypes.HANDLE(self._handle))
            except OSError:
                pass
            finally:
                self._handle = None


def notify_existing_instance_to_focus(
    api_host: str = config.API_HOST,
    api_port: int = config.API_PORT,
    window_title: str = config.WINDOW_TITLE,
) -> bool:
    """Wake up an already-running Airlock instance (even if hidden in the System Tray)."""
    focused = False

    # 1. Local IPC request bypassing any system HTTP proxy
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        url=f"http://{api_host}:{api_port}/api/desktop/focus",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=1.5) as resp:
            if resp.status == 200:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                focused = bool(payload.get("focused", False))
    except (urllib.error.URLError, OSError, ValueError):
        pass

    # 2. Direct Win32 window restore & foreground activation fallback
    if sys.platform == "win32":
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
            user32.FindWindowW.restype = wintypes.HWND
            hwnd = user32.FindWindowW(None, window_title)
            if hwnd:
                user32.ShowWindow(hwnd, SW_RESTORE)
                user32.SetForegroundWindow(hwnd)
                focused = True
        except OSError:
            pass

    return focused


def _extract_hwnd(window: webview.Window) -> Optional[int]:
    native = getattr(window, "native", None)
    if native is None:
        return None
    try:
        handle_obj = getattr(native, "Handle", None)
        if handle_obj is None:
            return None
        if hasattr(handle_obj, "ToInt64"):
            return int(handle_obj.ToInt64())
        if hasattr(handle_obj, "ToInt32"):
            return int(handle_obj.ToInt32())
        return int(handle_obj)
    except Exception:
        return None


def apply_dark_titlebar(window: webview.Window) -> None:
    """Force sleek dark Windows 10/11 titlebar (`#0f172a`) regardless of OS light/dark mode."""
    if sys.platform != "win32":
        return

    native = getattr(window, "native", None)
    if native is not None:
        try:
            native.is_dark_theme = lambda: True
        except Exception:
            pass

    hwnd = _extract_hwnd(window)
    if not hwnd:
        return

    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        set_attr = dwmapi.DwmSetWindowAttribute
        set_attr.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        set_attr.restype = ctypes.c_long

        dark_flag = ctypes.c_int(1)
        rc = set_attr(
            wintypes.HWND(hwnd),
            DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(dark_flag),
            ctypes.sizeof(dark_flag),
        )
        if rc != 0:
            set_attr(
                wintypes.HWND(hwnd),
                DWMWA_USE_IMMERSIVE_DARK_MODE_OLD,
                ctypes.byref(dark_flag),
                ctypes.sizeof(dark_flag),
            )

        caption_color = ctypes.c_int(COLORREF_DARK_SLATE)
        text_color = ctypes.c_int(COLORREF_LIGHT_TEXT)
        set_attr(
            wintypes.HWND(hwnd),
            DWMWA_CAPTION_COLOR,
            ctypes.byref(caption_color),
            ctypes.sizeof(caption_color),
        )
        set_attr(
            wintypes.HWND(hwnd),
            DWMWA_TEXT_COLOR,
            ctypes.byref(text_color),
            ctypes.sizeof(text_color),
        )
    except Exception:
        pass


class BackgroundDaemonRunner:
    """Runs Airlock's asyncio core (DB, Proxy, AppBlocker, Scheduler, FastAPI) on a worker thread."""

    def __init__(
        self,
        *,
        api_host: str = config.API_HOST,
        api_port: int = config.API_PORT,
        proxy_host: str = config.PROXY_HOST,
        proxy_port: int = config.PROXY_PORT,
        db_path: Optional[Path] = None,
        dry_run_proxy: bool = False,
        verify_mode: bool = False,
        desktop_focus_callback: Optional[Any] = None,
    ) -> None:
        self.api_host = api_host
        self.api_port = api_port
        self.proxy_host = proxy_host
        self.proxy_port = proxy_port
        self.db_path = db_path
        self.dry_run_proxy = dry_run_proxy
        self.verify_mode = verify_mode
        self.desktop_focus_callback = desktop_focus_callback

        self.bound_api_port: int = api_port
        self.bound_proxy_port: int = proxy_port

        self.win_proxy = WinProxyManager(
            proxy_host=proxy_host,
            proxy_port=proxy_port,
            dry_run=dry_run_proxy,
        )
        self.scheduler: Optional[SchedulerEngine] = None
        self._uv_server: Optional[uvicorn.Server] = None
        self._thread: Optional[threading.Thread] = None
        self._ready_event = threading.Event()
        self._startup_error: Optional[BaseException] = None

    def start(self, timeout: float = 12.0) -> None:
        # Install exit/signal handlers on the main thread before spawning background thread.
        self.win_proxy.install_exit_handlers()
        self.win_proxy.recover_if_stale_on_startup()

        self._thread = threading.Thread(
            target=self._thread_entry,
            name="AirlockCoreDaemon",
            daemon=False,
        )
        self._thread.start()
        if not self._ready_event.wait(timeout=timeout):
            raise RuntimeError("Timed out waiting for Airlock background daemon to start.")
        if self._startup_error is not None:
            raise RuntimeError(
                f"Airlock background daemon failed to start: {self._startup_error}"
            ) from self._startup_error

    def get_status(self) -> Optional[LiveStatus]:
        if self.scheduler is None:
            return None
        try:
            return self.scheduler.get_status()
        except Exception:
            return None

    def stop(self, timeout: float = 8.0) -> None:
        if self._uv_server is not None:
            self._uv_server.should_exit = True
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self.win_proxy.restore()

    def _thread_entry(self) -> None:
        try:
            asyncio.run(self._async_main())
        except BaseException as exc:
            self._startup_error = exc
            self._ready_event.set()

    async def _async_main(self) -> None:
        logger = logging.getLogger("airlock.desktop")
        db = Database(db_path=self.db_path)
        blocked_log = BlockedActivityLog()
        notifier = PopupNotifier(headless=self.verify_mode)
        wallpaper_engine = WallpaperEngine(
            apply_to_os=(not self.dry_run_proxy and not self.verify_mode)
        )
        autostart_mgr = WindowsAutoStartManager(dry_run=self.dry_run_proxy)
        web_blocker = WebBlockerProxy(
            host=self.proxy_host,
            port=self.proxy_port,
            blocked_log=blocked_log,
        )
        app_blocker = AppBlocker(blocked_log=blocked_log, notifier=notifier)

        uv_task: Optional[asyncio.Task[None]] = None
        scheduler: Optional[SchedulerEngine] = None
        try:
            await web_blocker.start()
            self.bound_proxy_port = web_blocker.bound_port
            if self.bound_proxy_port != self.proxy_port:
                self.win_proxy.proxy_port = self.bound_proxy_port
                self.win_proxy.proxy_address = f"{self.proxy_host}:{self.bound_proxy_port}"

            scheduler = SchedulerEngine(
                db=db,
                web_blocker=web_blocker,
                app_blocker=app_blocker,
                win_proxy=self.win_proxy,
                wallpaper_engine=wallpaper_engine,
                notifier=notifier,
                autostart_manager=autostart_mgr,
            )
            self.scheduler = scheduler

            fastapi_app = create_app(
                db=db,
                scheduler=scheduler,
                app_blocker=app_blocker,
                web_blocker=web_blocker,
                win_proxy=self.win_proxy,
                wallpaper_engine=wallpaper_engine,
                notifier=notifier,
                autostart_manager=autostart_mgr,
                blocked_log=blocked_log,
                desktop_focus_callback=self.desktop_focus_callback,
            )

            uv_config = uvicorn.Config(
                app=fastapi_app,
                host=self.api_host,
                port=self.api_port,
                log_config=None,
                log_level="warning",
                access_log=False,
            )
            uv_server = uvicorn.Server(uv_config)
            # Background thread cannot install OS signal handlers; main thread owns signals.
            uv_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
            self._uv_server = uv_server

            await app_blocker.start()
            await scheduler.start()

            uv_task = asyncio.create_task(uv_server.serve())
            for _ in range(100):
                if uv_server.started:
                    break
                if uv_task.done():
                    exc = uv_task.exception()
                    if exc is not None:
                        raise exc
                    break
                await asyncio.sleep(0.05)

            if uv_server.servers and uv_server.servers[0].sockets:
                self.bound_api_port = int(
                    uv_server.servers[0].sockets[0].getsockname()[1]
                )

            logger.info(
                "Background daemon ready (API=%s:%d, Proxy=%s:%d)",
                self.api_host,
                self.bound_api_port,
                self.proxy_host,
                self.bound_proxy_port,
            )
            self._ready_event.set()
            await uv_task
        except BaseException as exc:
            self._startup_error = exc
            self._ready_event.set()
            logger.exception("Background daemon crashed: %s", exc)
        finally:
            if uv_task is not None and not uv_task.done():
                uv_server.should_exit = True
                try:
                    await asyncio.wait_for(uv_task, timeout=4.0)
                except (asyncio.TimeoutError, TimeoutError, asyncio.CancelledError):
                    uv_task.cancel()
                    await asyncio.gather(uv_task, return_exceptions=True)

            if scheduler is not None:
                await scheduler.stop()
            await app_blocker.stop()
            await web_blocker.stop()
            self.win_proxy.restore()
            db.close()
            logger.info("Background daemon shut down cleanly.")


class AirlockDesktopApp:
    """Coordinates the native `pywebview` window, `pystray` System Tray, and daemon lifecycle."""

    def __init__(
        self,
        *,
        api_host: str = config.API_HOST,
        api_port: int = config.API_PORT,
        proxy_host: str = config.PROXY_HOST,
        proxy_port: int = config.PROXY_PORT,
        db_path: Optional[Path] = None,
        dry_run_proxy: bool = False,
        start_minimized: bool = False,
        verify_desktop: bool = False,
    ) -> None:
        self.api_host = api_host
        self.api_port = api_port
        self.proxy_host = proxy_host
        self.proxy_port = proxy_port
        self.db_path = db_path
        self.dry_run_proxy = dry_run_proxy
        self.start_minimized = start_minimized
        self.verify_desktop = verify_desktop

        self.logger = logging.getLogger("airlock.desktop")
        self.window: Optional[webview.Window] = None
        self.tray_icon: Optional[pystray.Icon] = None
        self._quitting = False
        self._hidden_to_tray = start_minimized
        self._notified_tray_hint = False
        self.verify_passed = False

        self.daemon = BackgroundDaemonRunner(
            api_host=api_host,
            api_port=api_port,
            proxy_host=proxy_host,
            proxy_port=proxy_port,
            db_path=db_path,
            dry_run_proxy=dry_run_proxy,
            verify_mode=verify_desktop,
            desktop_focus_callback=self.focus_window,
        )

    @property
    def is_hidden_to_tray(self) -> bool:
        return self._hidden_to_tray

    def _load_tray_image(self) -> Image.Image:
        if config.ICON_PNG_PATH.exists():
            try:
                return Image.open(str(config.ICON_PNG_PATH)).convert("RGBA")
            except Exception:
                pass
        return build_lock_icon_image(64)

    def _format_tray_status(self, _item: Any = None) -> str:
        st = self.daemon.get_status()
        if st is not None and st.blocking_active:
            if self.tray_icon is not None and st.is_locked and st.locked_until_local:
                self.tray_icon.title = f"Airlock — Locked until {st.locked_until_local}"
            if st.current_tasks:
                return f"Status: Active ({st.current_tasks[0]})"
            return "Status: Active"
        if self.tray_icon is not None:
            self.tray_icon.title = "Airlock — Focus & Website/App Blocker"
        return "Status: Idle"

    def _format_tray_quit_label(self, _item: Any = None) -> str:
        st = self.daemon.get_status()
        if st is not None and st.is_locked:
            until = st.locked_until_local or "timer ends"
            return f"Quit Airlock (Locked until {until})"
        return "Quit Airlock"

    def _is_tray_quit_enabled(self, _item: Any = None) -> bool:
        allowed, _ = self.can_quit_now()
        return allowed

    def _start_system_tray(self) -> None:
        menu = pystray.Menu(
            pystray.MenuItem("Open Airlock", self._on_tray_open, default=True),
            pystray.MenuItem(self._format_tray_status, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                self._format_tray_quit_label,
                self._on_tray_quit,
                enabled=self._is_tray_quit_enabled,
            ),
        )
        self.tray_icon = pystray.Icon(
            "Airlock",
            self._load_tray_image(),
            "Airlock — Focus & Website/App Blocker",
            menu,
        )
        self.tray_icon.run_detached()
        self.logger.info("System tray icon initialized.")

    def _stop_system_tray(self) -> None:
        icon = self.tray_icon
        self.tray_icon = None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass

    def hide_to_tray(self) -> None:
        win = self.window
        if win is None or self._quitting:
            return
        try:
            win.hide()
            self._hidden_to_tray = True
            self.logger.info("Window minimized/hidden to Windows System Tray.")
            if not self._notified_tray_hint and not self.verify_desktop and self.tray_icon:
                self._notified_tray_hint = True
                try:
                    self.tray_icon.notify(
                        "Airlock continues running in the System Tray.",
                        "Airlock Active in Tray",
                    )
                except Exception:
                    pass
        except Exception as exc:
            self.logger.warning("Failed to hide window to tray: %s", exc)

    def focus_window(self) -> bool:
        """Restore Airlock from the System Tray or minimized state and bring it to front."""
        win = self.window
        if win is None or self._quitting:
            return False
        try:
            win.show()
            win.restore()
            self._hidden_to_tray = False

            hwnd = _extract_hwnd(win)
            if sys.platform == "win32" and hwnd:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.ShowWindow(wintypes.HWND(hwnd), SW_RESTORE)
                user32.SetForegroundWindow(wintypes.HWND(hwnd))

            native = getattr(win, "native", None)
            if native is not None and hasattr(native, "Activate"):
                try:
                    # Marshal Activate safely if invoked from non-GUI thread
                    if getattr(native, "InvokeRequired", False):
                        pass
                    else:
                        native.Activate()
                except Exception:
                    pass
            self.logger.info("Airlock desktop window restored and focused.")
            return True
        except Exception as exc:
            self.logger.warning("Failed to focus desktop window: %s", exc)
            return False

    def _on_window_shown(self) -> None:
        if self.window is not None:
            apply_dark_titlebar(self.window)

    def _on_window_closing(self) -> bool:
        """Intercept the titlebar `X` button to hide Airlock to System Tray instead of exiting."""
        if self._quitting:
            return True
        threading.Timer(0.02, self.hide_to_tray).start()
        return False

    def _on_tray_open(self, _icon: Any = None, _item: Any = None) -> None:
        self.focus_window()

    def can_quit_now(self) -> tuple[bool, str]:
        """Check whether quitting Airlock is permitted under current `DEV_MODE` / lock rules."""
        st = self.daemon.get_status()
        if st is not None and st.is_locked:
            return (
                False,
                "Active strict block is locked (DEV_MODE=False). Wait for timer expiration.",
            )
        return True, ""

    def _on_tray_quit(self, _icon: Any = None, _item: Any = None) -> None:
        allowed, reason = self.can_quit_now()
        if not allowed:
            self.logger.warning("Blocked Quit Airlock attempt from tray: %s", reason)
            if self.tray_icon is not None and not self.verify_desktop:
                try:
                    self.tray_icon.notify(reason, "Airlock Strict Lock Active")
                except Exception:
                    pass
            self.focus_window()
            return
        self.quit_application()

    def quit_application(self) -> None:
        """Shut down tray, destroy native window, stop daemon, and restore proxy settings."""
        if self._quitting:
            return
        self._quitting = True
        self.logger.info("Initiating full Airlock desktop exit...")
        self._stop_system_tray()
        win = self.window
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    def _run_automated_desktop_verification(self) -> None:
        """End-to-end automated check of native WebView2 DOM, tray hide/focus, and clean exit."""
        try:
            assert self.window is not None
            if not self.window.events.loaded.wait(15.0):
                self.logger.error("DESKTOP_VERIFY_FAILED: WebView2 page did not load within 15s.")
                return

            apply_dark_titlebar(self.window)
            dom_probe = self.window.evaluate_js(
                """
                (function() {
                    var title = document.title || '';
                    var h1 = document.querySelector('h1') ? document.querySelector('h1').innerText : '';
                    var canvas = document.getElementById('halftone-canvas');
                    var hasCanvas = !!(canvas && canvas.width > 0 && canvas.height > 0);
                    var gutter = document.getElementById('cal-time-gutter');
                    var has12h = !!(gutter && gutter.innerText.indexOf('12:00 AM') !== -1);
                    return [title, h1, hasCanvas ? 'CANVAS_OK' : 'NO_CANVAS', has12h ? '12H_OK' : 'NO_12H'].join('|');
                })()
                """
            )
            self.logger.info("Desktop WebView2 DOM probe result: %s", dom_probe)
            if (
                not isinstance(dom_probe, str)
                or "AIRLOCK" not in dom_probe.upper()
                or "CANVAS_OK" not in dom_probe
                or "12H_OK" not in dom_probe
            ):
                self.logger.error("DESKTOP_VERIFY_FAILED: Unexpected DOM probe %r", dom_probe)
                return

            # Test clicking 'X' -> must return False (cancel close) and hide to tray!
            close_result = self._on_window_closing()
            if close_result is not False:
                self.logger.error("DESKTOP_VERIFY_FAILED: X close handler did not cancel destroy.")
                return

            time.sleep(0.35)
            if not self.is_hidden_to_tray:
                self.logger.error("DESKTOP_VERIFY_FAILED: Window did not transition to hidden tray state.")
                return

            # Test Single-Instance focus IPC waking the window back from tray!
            woke = notify_existing_instance_to_focus(
                api_host=self.api_host,
                api_port=self.daemon.bound_api_port,
                window_title=config.WINDOW_TITLE,
            )
            time.sleep(0.25)
            if not woke or self.is_hidden_to_tray:
                self.logger.error("DESKTOP_VERIFY_FAILED: Focus IPC failed to restore hidden tray window.")
                return

            # Test favicon & dynamic wallpaper preview endpoints
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(
                f"http://{self.api_host}:{self.daemon.bound_api_port}/favicon.ico",
                timeout=3.0,
            ) as fav_resp:
                if fav_resp.status != 200:
                    self.logger.error(
                        "DESKTOP_VERIFY_FAILED: /favicon.ico returned %s", fav_resp.status
                    )
                    return

            with opener.open(
                f"http://{self.api_host}:{self.daemon.bound_api_port}/api/wallpaper/preview",
                timeout=8.0,
            ) as wp_resp:
                wp_bytes = wp_resp.read()
                if wp_resp.status != 200 or not wp_bytes.startswith(b"\x89PNG"):
                    self.logger.error(
                        "DESKTOP_VERIFY_FAILED: /api/wallpaper/preview invalid PNG (%s)",
                        wp_resp.status,
                    )
                    return

            self.verify_passed = True
            self.logger.info("DESKTOP_VERIFY_PASSED: Native window, tray, focus IPC, wallpaper PNG, and favicon verified.")
        except Exception as exc:
            self.logger.exception("DESKTOP_VERIFY_FAILED with exception: %s", exc)
        finally:
            self.quit_application()

    def run(self) -> int:
        if not config.RESTORE_SCRIPT_PATH.exists():
            generate_restore_network_bat(config.RESTORE_SCRIPT_PATH)

        if not config.IS_FROZEN and (
            not config.ICON_ICO_PATH.exists() or not config.ICON_PNG_PATH.exists()
        ):
            ensure_icon_assets()

        self.daemon.start()
        try:
            self._start_system_tray()
            dashboard_url = f"http://{self.api_host}:{self.daemon.bound_api_port}/"

            self.window = webview.create_window(
                title=config.WINDOW_TITLE,
                url=dashboard_url,
                width=config.WINDOW_DEFAULT_WIDTH,
                height=config.WINDOW_DEFAULT_HEIGHT,
                min_size=(config.WINDOW_MIN_WIDTH, config.WINDOW_MIN_HEIGHT),
                background_color=config.WINDOW_BG_COLOR,
                hidden=self.start_minimized,
                text_select=True,
            )
            assert self.window is not None
            self.window.events.shown += self._on_window_shown
            self.window.events.closing += self._on_window_closing

            webview_storage = config.DATA_DIR / "webview_profile"
            webview_storage.mkdir(parents=True, exist_ok=True)
            icon_arg = str(config.ICON_ICO_PATH) if config.ICON_ICO_PATH.exists() else None

            start_fn = (
                self._run_automated_desktop_verification if self.verify_desktop else None
            )
            webview.start(
                func=start_fn,
                gui="edgechromium",
                debug=False,
                private_mode=False,
                storage_path=str(webview_storage),
                icon=icon_arg,
            )
        finally:
            self._stop_system_tray()
            self.daemon.stop()

        if self.verify_desktop:
            return 0 if self.verify_passed else 1
        return 0


def parse_desktop_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Airlock Native Windows Desktop Application")
    parser.add_argument("--api-host", default=config.API_HOST)
    parser.add_argument("--api-port", type=int, default=config.API_PORT)
    parser.add_argument("--proxy-host", default=config.PROXY_HOST)
    parser.add_argument("--proxy-port", type=int, default=config.PROXY_PORT)
    parser.add_argument("--db-path", type=Path, default=None)
    parser.add_argument("--dry-run-proxy", action="store_true")
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Start silently minimized in the Windows System Tray (used by Windows Auto-Start).",
    )
    parser.add_argument(
        "--verify-desktop",
        action="store_true",
        help="Launch native WebView2 window + tray, verify DOM/tray/focus IPC, and exit cleanly.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    _ensure_valid_stdio()
    args = parse_desktop_args(argv)
    logger = configure_desktop_logging()

    mutex_name = (
        f"{config.SINGLE_INSTANCE_MUTEX_NAME}_Verify_{os.getpid()}"
        if args.verify_desktop and args.api_port == 0
        else config.SINGLE_INSTANCE_MUTEX_NAME
    )
    guard = SingleInstanceGuard(mutex_name=mutex_name)
    if not guard.acquire():
        logger.info("Airlock is already running; focusing existing desktop window.")
        notify_existing_instance_to_focus(
            api_host=args.api_host,
            api_port=args.api_port,
            window_title=config.WINDOW_TITLE,
        )
        return 0

    try:
        app = AirlockDesktopApp(
            api_host=args.api_host,
            api_port=args.api_port,
            proxy_host=args.proxy_host,
            proxy_port=args.proxy_port,
            db_path=args.db_path,
            dry_run_proxy=args.dry_run_proxy,
            start_minimized=args.minimized,
            verify_desktop=args.verify_desktop,
        )
        return app.run()
    except Exception as exc:
        logger.exception("Fatal error in Airlock desktop app: %s", exc)
        return 1
    finally:
        guard.release()


if __name__ == "__main__":
    raise SystemExit(main())
