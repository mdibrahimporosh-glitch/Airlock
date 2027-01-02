"""Sleek borderless floating dark-mode notification cards (`Pillow` + Win32 Layered Window)."""

from __future__ import annotations

from collections import deque
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import queue
import sys
import threading
import time
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

from airlock import config
from airlock.core.models import format_hhmm_12h

logger = logging.getLogger("airlock.notifier")

# Win32 constants for topmost non-activating alpha-blended toast card
WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

SW_SHOWNOACTIVATE = 4
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
SPI_GETWORKAREA = 0x0030

WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_CLOSE = 0x0010
PM_REMOVE = 0x0001


@dataclass(frozen=True)
class NotificationPayload:
    kind: str       # "focus" | "break" | "headsup" | "blocked_app"
    badge: str
    title: str
    detail: str
    timestamp_utc: str


def _load_toast_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    win_fonts = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"
    names = ["segoeuib.ttf", "seguisb.ttf", "arialbd.ttf"] if bold else ["segoeui.ttf", "arial.ttf"]
    for name in names:
        fp = win_fonts / name
        if fp.exists():
            try:
                return ImageFont.truetype(str(fp), size=max(10, size))
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=max(10, size))
    except TypeError:
        return ImageFont.load_default()


def _trim_line(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_w: int) -> str:
    if draw.textlength(text, font=font) <= max_w:
        return text
    s = text
    while len(s) > 3 and draw.textlength(s + "…", font=font) > max_w:
        s = s[:-1]
    return s + "…"


def render_notification_card_image(
    payload: NotificationPayload,
    *,
    width: int = 392,
    height: int = 116,
) -> Image.Image:
    """Render an anti-aliased RGBA Higgsfield-style chamfered dark floating notification card."""
    accents: dict[str, tuple[int, int, int]] = {
        "focus": (217, 255, 0),         # Neon Acid-Lime #D9FF00
        "break": (34, 211, 238),        # Electric Cyan #22D3EE
        "headsup": (255, 176, 32),      # Amber #FFB020
        "blocked_app": (255, 59, 92),   # Crimson #FF3B5C
    }
    accent = accents.get(payload.kind, accents["focus"])

    scale = 2
    cw, ch = width * scale, height * scale
    img = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Outer 45-degree chamfered card body (top-right and bottom-left cut corners)
    pad = 4 * scale
    cut = 16 * scale
    x1, y1, x2, y2 = pad, pad, cw - pad, ch - pad
    pts = [
        (x1, y1),
        (x2 - cut, y1),
        (x2, y1 + cut),
        (x2, y2),
        (x1 + cut, y2),
        (x1, y2 - cut),
    ]
    draw.polygon(pts, fill=(14, 14, 17, 248))
    draw.line(
        pts + [pts[0]],
        fill=(accent[0], accent[1], accent[2], 225),
        width=2 * scale,
        joint="curve",
    )

    # Left vertical tactile glow bar
    stripe_x = pad + 13 * scale
    draw.rectangle(
        [stripe_x, pad + 14 * scale, stripe_x + 4 * scale, ch - pad - 18 * scale],
        fill=(accent[0], accent[1], accent[2], 255),
    )

    f_badge = _load_toast_font(11 * scale, bold=True)
    f_title = _load_toast_font(16 * scale, bold=True)
    f_detail = _load_toast_font(12.5 * scale, bold=False)
    f_hint = _load_toast_font(10.5 * scale, bold=True)

    tx = stripe_x + 15 * scale
    max_tw = (cw - pad - 18 * scale) - tx

    # Top badge + 12-hour AM/PM local clock stamp
    draw.text(
        (tx, pad + 13 * scale),
        payload.badge.upper(),
        font=f_badge,
        fill=(accent[0], accent[1], accent[2], 255),
    )
    try:
        local_dt = datetime.fromisoformat(payload.timestamp_utc).astimezone()
    except Exception:
        local_dt = datetime.now().astimezone()
    clock_12h = format_hhmm_12h(f"{local_dt.hour:02d}:{local_dt.minute:02d}")
    hint = f"{clock_12h}  •  DISMISS"
    hw = int(draw.textlength(hint, font=f_hint))
    draw.text(
        (cw - pad - 18 * scale - hw, pad + 14 * scale),
        hint,
        font=f_hint,
        fill=(161, 161, 170, 215),
    )

    # Main Title
    draw.text(
        (tx, pad + 35 * scale),
        _trim_line(draw, payload.title, f_title, max_tw),
        font=f_title,
        fill=(250, 250, 250, 255),
    )

    # Detail Line
    draw.text(
        (tx, pad + 64 * scale),
        _trim_line(draw, payload.detail, f_detail, max_tw),
        font=f_detail,
        fill=(212, 212, 216, 240),
    )

    return img.resize((width, height), Image.Resampling.LANCZOS)


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def _display_win32_layered_toast(
    img: Image.Image,
    duration_sec: float,
    stop_event: threading.Event,
) -> None:
    """Display an RGBA `img` as a bottom-right borderless click-dismissible Win32 layered card."""
    if sys.platform != "win32":
        return

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    WNDPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    user32.DefWindowProcW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t

    dismissed = {"clicked": False}

    def _wnd_proc(
        hwnd: int, msg: int, wparam: int, lparam: int
    ) -> int:
        if msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_CLOSE):
            dismissed["clicked"] = True
            return 0
        return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    wnd_proc_cb = WNDPROC(_wnd_proc)
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    hinst = kernel32.GetModuleHandleW(None)
    cls_name = f"AirlockFloatingToast_{threading.get_ident()}"

    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.lpfnWndProc = wnd_proc_cb
    wc.hInstance = hinst
    wc.lpszClassName = cls_name
    user32.RegisterClassExW(ctypes.byref(wc))

    work_rect = wintypes.RECT()
    if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(work_rect), 0):
        work_right = int(work_rect.right)
        work_bottom = int(work_rect.bottom)
    else:
        work_right = int(user32.GetSystemMetrics(0))
        work_bottom = int(user32.GetSystemMetrics(1)) - 48

    w, h = img.size
    pos_x = max(16, work_right - w - 20)
    pos_y = max(16, work_bottom - h - 20)

    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND

    ex_style = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    hwnd = user32.CreateWindowExW(
        ex_style,
        cls_name,
        "Airlock Notification",
        WS_POPUP,
        pos_x,
        pos_y,
        w,
        h,
        None,
        None,
        hinst,
        None,
    )
    if not hwnd:
        return

    screen_dc = user32.GetDC(None)
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    hbmp = None
    old_bmp = None
    try:
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB

        bits_ptr = ctypes.c_void_p()
        gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC,
            ctypes.POINTER(_BITMAPINFO),
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
            wintypes.HANDLE,
            wintypes.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        hbmp = gdi32.CreateDIBSection(
            mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0
        )
        if not hbmp or not bits_ptr.value:
            return

        # Pillow "BGRa" outputs pre-multiplied BGRA bytes matching Win32 AC_SRC_ALPHA
        bgra_bytes = img.convert("RGBA").tobytes("raw", "BGRa")
        ctypes.memmove(bits_ptr.value, bgra_bytes, len(bgra_bytes))

        old_bmp = gdi32.SelectObject(mem_dc, hbmp)

        pt_dst = _POINT(pos_x, pos_y)
        pt_src = _POINT(0, 0)
        sz = _SIZE(w, h)
        blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)

        user32.UpdateLayeredWindow(
            hwnd,
            screen_dc,
            ctypes.byref(pt_dst),
            ctypes.byref(sz),
            mem_dc,
            ctypes.byref(pt_src),
            0,
            ctypes.byref(blend),
            ULW_ALPHA,
        )
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)

        msg = wintypes.MSG()
        deadline = time.monotonic() + max(0.5, duration_sec)
        while (
            time.monotonic() < deadline
            and not dismissed["clicked"]
            and not stop_event.is_set()
        ):
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            time.sleep(0.03)
    finally:
        if old_bmp and mem_dc:
            gdi32.SelectObject(mem_dc, old_bmp)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        if screen_dc:
            user32.ReleaseDC(None, screen_dc)
        user32.DestroyWindow(hwnd)
        user32.UnregisterClassW(cls_name, hinst)


class PopupNotifier:
    """Thread-safe non-blocking floating notification dispatcher for Airlock."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        headless: bool = False,
        duration_sec: float = config.NOTIFICATION_DURATION_SEC,
    ) -> None:
        self.enabled = enabled
        self.headless = headless or (sys.platform != "win32")
        self.duration_sec = duration_sec

        self._queue: queue.Queue[Optional[NotificationPayload]] = queue.Queue(maxsize=32)
        self._history: deque[NotificationPayload] = deque(maxlen=50)
        self._rate_limit_map: dict[str, float] = {}
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._worker: Optional[threading.Thread] = None

        if not self.headless:
            self._worker = threading.Thread(
                target=self._worker_loop,
                name="AirlockPopupToastThread",
                daemon=True,
            )
            self._worker.start()

    @property
    def history(self) -> list[NotificationPayload]:
        with self._lock:
            return list(self._history)

    def stop(self) -> None:
        self._stop_event.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._worker is not None and self._worker.is_alive():
            self._worker.join(timeout=1.5)

    def enqueue(
        self,
        *,
        kind: str,
        badge: str,
        title: str,
        detail: str,
        dedupe_key: Optional[str] = None,
        cooldown_sec: float = 0.0,
        force: bool = False,
    ) -> Optional[NotificationPayload]:
        if not self.enabled and not force:
            return None

        now_mono = time.monotonic()
        with self._lock:
            if dedupe_key and cooldown_sec > 0:
                prev = self._rate_limit_map.get(dedupe_key)
                if prev is not None and (now_mono - prev) < cooldown_sec:
                    return None
                self._rate_limit_map[dedupe_key] = now_mono

            payload = NotificationPayload(
                kind=kind,
                badge=badge,
                title=title,
                detail=detail,
                timestamp_utc=datetime.now(timezone.utc).isoformat(),
            )
            self._history.appendleft(payload)

        if not self.headless:
            try:
                self._queue.put_nowait(payload)
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._queue.put_nowait(payload)
                except queue.Full:
                    pass
        return payload

    # ------------------------------------------------------------------
    # High-Level Domain Alert Triggers
    # ------------------------------------------------------------------

    def notify_focus_started(
        self,
        *,
        task_name: str,
        duration_label: str,
        rule_summary: str,
        force: bool = False,
    ) -> Optional[NotificationPayload]:
        return self.enqueue(
            kind="focus",
            badge="Focus Block Active",
            title=task_name,
            detail=f"{duration_label}  •  {rule_summary}",
            force=force,
        )

    def notify_break_started(
        self,
        *,
        break_name: str,
        duration_label: str,
        next_task: Optional[str] = None,
        force: bool = False,
    ) -> Optional[NotificationPayload]:
        nxt = f"Next: {next_task}" if next_task else "Recharge & step away from screen"
        return self.enqueue(
            kind="break",
            badge="Break Time!",
            title=f"{break_name} ({duration_label})",
            detail=nxt,
            force=force,
        )

    def notify_five_minute_headsup(
        self,
        *,
        task_name: str,
        is_break: bool,
        session_key: str,
    ) -> Optional[NotificationPayload]:
        label = "Break ends in 5 minutes" if is_break else "Focus block ends in 5 minutes"
        return self.enqueue(
            kind="headsup",
            badge="5-Minute Heads-Up",
            title=task_name,
            detail=label,
            dedupe_key=f"headsup:{session_key}",
            cooldown_sec=360.0,
        )

    def notify_blocked_app_closed(
        self,
        *,
        app_name: str,
        task_name: str,
        remaining_minutes: Optional[int],
    ) -> Optional[NotificationPayload]:
        rem_txt = (
            f"{max(1, remaining_minutes)} min remaining"
            if remaining_minutes is not None
            else "Active schedule"
        )
        return self.enqueue(
            kind="blocked_app",
            badge="Blocked App Closed",
            title=f"Closed {app_name}",
            detail=f"During {task_name} — {rem_txt}",
            dedupe_key=f"app:{app_name}",
            cooldown_sec=8.0,
        )

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                payload = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if payload is None or self._stop_event.is_set():
                break
            try:
                card_img = render_notification_card_image(payload)
                _display_win32_layered_toast(
                    card_img,
                    duration_sec=self.duration_sec,
                    stop_event=self._stop_event,
                )
            except Exception as exc:
                logger.debug("Floating popup toast render skipped: %s", exc)
