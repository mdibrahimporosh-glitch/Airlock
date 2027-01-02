"""Dynamic Routine Desktop Wallpaper Engine for Airlock v1.0 (`Pillow` + Win32 `SystemParametersInfoW`)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import sys
import threading
from typing import Mapping, Optional, Sequence

from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageFont, ImageOps

from airlock import config
from airlock.core.models import ListMode, QuickBlock, RuleList, Schedule

logger = logging.getLogger("airlock.wallpaper")

SPI_SETDESKWALLPAPER = 20
SPI_GETDESKWALLPAPER = 0x0073
SPIF_UPDATEINIFILE = 0x01
SPIF_SENDWININICHANGE = 0x02

DESKTOPHORZRES = 118
DESKTOPVERTZRES = 117


@dataclass(frozen=True)
class RoutineWallpaperItem:
    title: str
    time_range: str
    badge: str          # "BLOCKLIST" | "WHITELIST" | "BREAK" | "QUICK LOCK"
    state: str          # "active" | "completed" | "upcoming"
    accent_hex: str
    sort_minutes: float
    total_minutes: float
    completed_minutes: float


def detect_screen_resolution() -> tuple[int, int]:
    """Detect the primary display's true physical DPI-aware pixel resolution on Windows."""
    if sys.platform == "win32":
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
            hdc = user32.GetDC(0)
            if hdc:
                try:
                    phys_w = int(gdi32.GetDeviceCaps(hdc, DESKTOPHORZRES))
                    phys_h = int(gdi32.GetDeviceCaps(hdc, DESKTOPVERTZRES))
                    if phys_w >= 800 and phys_h >= 600:
                        return phys_w, phys_h
                finally:
                    user32.ReleaseDC(0, hdc)

            w = int(user32.GetSystemMetrics(0))
            h = int(user32.GetSystemMetrics(1))
            if w >= 800 and h >= 600:
                return w, h
        except Exception as exc:
            logger.debug("Fallback screen resolution due to error: %s", exc)

    return (1920, 1080)


def _load_font(size: int, *, bold: bool = False, mono: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    win_root = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"
    candidates: list[Path] = []
    if mono:
        candidates.extend([win_root / "consolab.ttf" if bold else win_root / "consola.ttf"])
    if bold:
        candidates.extend([win_root / "segoeuib.ttf", win_root / "seguisb.ttf", win_root / "arialbd.ttf"])
    else:
        candidates.extend([win_root / "segoeui.ttf", win_root / "arial.ttf"])

    for path in candidates:
        if path.exists():
            try:
                return ImageFont.truetype(str(path), size=max(10, size))
            except OSError:
                continue

    try:
        return ImageFont.load_default(size=max(10, size))
    except TypeError:
        return ImageFont.load_default()


def _hhmm_to_min(hhmm: str) -> int:
    h, m = hhmm.split(":", 1)
    return int(h) * 60 + int(m)


def _hex_to_rgb(hex_color: str, fallback: tuple[int, int, int] = (56, 189, 248)) -> tuple[int, int, int]:
    try:
        rgb = ImageColor.getrgb(hex_color)
        return (int(rgb[0]), int(rgb[1]), int(rgb[2]))
    except ValueError:
        return fallback


def _resolve_schedule_badge(sched: Schedule, lists_by_id: Mapping[int, RuleList]) -> str:
    if sched.is_break:
        return "BREAK"
    modes = {
        lists_by_id[lid].mode
        for lid in sched.list_ids
        if lid in lists_by_id
    }
    if ListMode.WHITELIST in modes:
        return "WHITELIST"
    return "BLOCKLIST"


def build_today_routine_items(
    *,
    schedules: Sequence[Schedule],
    lists_by_id: Mapping[int, RuleList],
    active_quick_blocks: Sequence[QuickBlock],
    now_local: datetime,
) -> tuple[list[RoutineWallpaperItem], float]:
    """Compile today's chronological Focus Blocks & Breaks + daily completion ratio (0.0..1.0)."""
    now_min = now_local.hour * 60 + now_local.minute + now_local.second / 60.0
    today = now_local.weekday()
    yesterday = (today - 1) % 7

    items: list[RoutineWallpaperItem] = []

    # 1. Include any currently running Quick Timed Blocks
    for qb in active_quick_blocks:
        if not qb.active:
            continue
        modes = {lists_by_id[lid].mode for lid in qb.list_ids if lid in lists_by_id}
        badge = "WHITELIST" if ListMode.WHITELIST in modes else "BLOCKLIST"
        total_m = max(1.0, qb.duration_seconds / 60.0)
        rem_m = max(0.0, qb.remaining_seconds / 60.0)
        done_m = max(0.0, min(total_m, total_m - rem_m))

        try:
            start_dt = datetime.fromisoformat(qb.started_at_utc).astimezone(now_local.tzinfo)
            end_dt = datetime.fromisoformat(qb.ends_at_utc).astimezone(now_local.tzinfo)
            range_label = f"{start_dt.strftime('%H:%M')} – {end_dt.strftime('%H:%M')}"
            sort_m = start_dt.hour * 60 + start_dt.minute
        except Exception:
            range_label = f"Quick Lock ({int(round(rem_m))}m left)"
            sort_m = now_min

        items.append(
            RoutineWallpaperItem(
                title=qb.task_name,
                time_range=range_label,
                badge=badge,
                state="active",
                accent_hex="#38bdf8",
                sort_minutes=float(sort_m) - 0.5,
                total_minutes=total_m,
                completed_minutes=done_m,
            )
        )

    # 2. Include today's Weekly Schedules (plus yesterday's post-midnight spillover)
    for sched in schedules:
        if not sched.enabled:
            continue
        start_m = _hhmm_to_min(sched.start_time)
        end_m = _hhmm_to_min(sched.end_time)
        badge = _resolve_schedule_badge(sched, lists_by_id)
        accent = sched.color or ("#10b981" if sched.is_break else "#3b82f6")

        if start_m < end_m:
            if today not in sched.days_of_week:
                continue
            dur = float(end_m - start_m)
            if now_min < start_m:
                state = "upcoming"
                done = 0.0
            elif now_min < end_m:
                state = "active"
                done = now_min - start_m
            else:
                state = "completed"
                done = dur

            items.append(
                RoutineWallpaperItem(
                    title=sched.task_name,
                    time_range=f"{sched.start_time} – {sched.end_time}",
                    badge=badge,
                    state=state,
                    accent_hex=accent,
                    sort_minutes=float(start_m),
                    total_minutes=dur,
                    completed_minutes=done,
                )
            )
        else:
            # Cross-midnight schedule (e.g. 23:00 -> 02:00)
            if yesterday in sched.days_of_week and end_m > 0:
                dur_morning = float(end_m)
                if now_min < end_m:
                    state = "active"
                    done = now_min
                else:
                    state = "completed"
                    done = dur_morning
                items.append(
                    RoutineWallpaperItem(
                        title=sched.task_name,
                        time_range=f"00:00 – {sched.end_time}",
                        badge=badge,
                        state=state,
                        accent_hex=accent,
                        sort_minutes=0.0,
                        total_minutes=dur_morning,
                        completed_minutes=done,
                    )
                )

            if today in sched.days_of_week:
                dur_evening = float(1440 - start_m)
                if now_min < start_m:
                    state = "upcoming"
                    done = 0.0
                else:
                    state = "active"
                    done = now_min - start_m
                items.append(
                    RoutineWallpaperItem(
                        title=sched.task_name,
                        time_range=f"{sched.start_time} – {sched.end_time}",
                        badge=badge,
                        state=state,
                        accent_hex=accent,
                        sort_minutes=float(start_m),
                        total_minutes=dur_evening,
                        completed_minutes=done,
                    )
                )

    items.sort(key=lambda x: (x.sort_minutes, 0 if x.state == "active" else 1))

    if items:
        tot = sum(i.total_minutes for i in items)
        comp = sum(i.completed_minutes for i in items)
        progress = max(0.0, min(1.0, comp / tot)) if tot > 0 else 0.0
    else:
        progress = max(0.0, min(1.0, now_min / 1440.0))

    return items, progress


def _render_theme_background(
    width: int,
    height: int,
    theme: str,
    custom_image_path: Optional[Path],
) -> Image.Image:
    if theme == "custom_image" and custom_image_path and custom_image_path.exists():
        try:
            with Image.open(custom_image_path) as src:
                fitted = ImageOps.fit(
                    src.convert("RGB"),
                    (width, height),
                    method=Image.Resampling.LANCZOS,
                )
            return fitted.convert("RGBA")
        except Exception as exc:
            logger.warning("Failed to load custom wallpaper background %s: %s", custom_image_path, exc)

    palettes: dict[str, tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]] = {
        "midnight_slate": ((7, 11, 22), (15, 23, 42), (37, 99, 235)),
        "deep_obsidian": ((5, 6, 9), (14, 17, 24), (56, 189, 248)),
        "nordic_indigo": ((10, 15, 34), (24, 34, 62), (129, 140, 248)),
        "emerald_focus": ((5, 16, 15), (11, 31, 29), (16, 185, 129)),
    }
    top_rgb, bot_rgb, glow_rgb = palettes.get(theme, palettes["midnight_slate"])

    # Fast smooth vertical gradient via small strip resized with bilinear interpolation
    grad = Image.new("RGB", (2, 256))
    g_px = grad.load()
    assert g_px is not None
    for y in range(256):
        t = y / 255.0
        r = int(top_rgb[0] + (bot_rgb[0] - top_rgb[0]) * t)
        g = int(top_rgb[1] + (bot_rgb[1] - top_rgb[1]) * t)
        b = int(top_rgb[2] + (bot_rgb[2] - top_rgb[2]) * t)
        g_px[0, y] = (r, g, b)
        g_px[1, y] = (r, g, b)

    base = grad.resize((width, height), Image.Resampling.BILINEAR).convert("RGBA")

    # Subtle ambient glow behind the right routine panel + minimalist dot grid
    glow_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    g_draw = ImageDraw.Draw(glow_layer)
    cx = int(width * 0.80)
    cy = int(height * 0.36)
    rx = int(width * 0.24)
    ry = int(height * 0.32)
    g_draw.ellipse(
        [cx - rx, cy - ry, cx + rx, cy + ry],
        fill=(glow_rgb[0], glow_rgb[1], glow_rgb[2], 32),
    )
    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=max(24, width // 28)))
    base = Image.alpha_composite(base, glow_layer)
    return base


def _truncate_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int) -> str:
    if draw.textlength(text, font=font) <= max_width:
        return text
    trimmed = text
    while len(trimmed) > 3 and draw.textlength(trimmed + "…", font=font) > max_width:
        trimmed = trimmed[:-1]
    return trimmed + "…"


def render_routine_wallpaper(
    *,
    schedules: Sequence[Schedule],
    lists_by_id: Mapping[int, RuleList],
    active_quick_blocks: Sequence[QuickBlock],
    now_local: datetime,
    resolution: tuple[int, int] = (1920, 1080),
    theme: str = "midnight_slate",
    custom_image_path: Optional[Path] = None,
) -> Image.Image:
    """Render a crisp dark-mode routine desktop wallpaper with right-hand glass panel (~33% width)."""
    width = max(800, int(resolution[0]))
    height = max(600, int(resolution[1]))
    scale = height / 1080.0

    canvas = _render_theme_background(width, height, theme, custom_image_path)
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Right-hand routine panel (~32.5% width, leaving left ~65% clear for desktop icons)
    margin_right = int(38 * scale)
    margin_top = int(38 * scale)
    margin_bottom = int(68 * scale)  # clears Windows taskbar comfortably
    panel_w = int(width * 0.325)
    panel_x1 = width - margin_right - panel_w
    panel_y1 = margin_top
    panel_x2 = width - margin_right
    panel_y2 = height - margin_bottom
    panel_radius = int(22 * scale)

    # Translucent dark glass panel
    draw.rounded_rectangle(
        [panel_x1, panel_y1, panel_x2, panel_y2],
        radius=panel_radius,
        fill=(13, 20, 36, 224),
        outline=(148, 163, 184, 58),
        width=max(1, int(1.5 * scale)),
    )

    f_kicker = _load_font(int(12 * scale), bold=True)
    f_date = _load_font(int(26 * scale), bold=True)
    f_meta = _load_font(int(13 * scale), bold=False)
    f_card_title = _load_font(int(16 * scale), bold=True)
    f_card_time = _load_font(int(13 * scale), mono=True, bold=True)
    f_badge = _load_font(int(11 * scale), bold=True)

    pad_x = int(26 * scale)
    cursor_y = panel_y1 + int(24 * scale)
    inner_left = panel_x1 + pad_x
    inner_right = panel_x2 - pad_x
    inner_w = inner_right - inner_left

    # Header Kicker & Date
    draw.text(
        (inner_left, cursor_y),
        "AIRLOCK  •  DAILY ROUTINE",
        font=f_kicker,
        fill=(56, 189, 248, 235),
    )
    cursor_y += int(20 * scale)

    date_label = now_local.strftime("%A, %b %d")
    draw.text(
        (inner_left, cursor_y),
        date_label,
        font=f_date,
        fill=(248, 250, 252, 255),
    )
    cursor_y += int(38 * scale)

    items, progress_ratio = build_today_routine_items(
        schedules=schedules,
        lists_by_id=lists_by_id,
        active_quick_blocks=active_quick_blocks,
        now_local=now_local,
    )

    # Progress Bar Section
    pct = int(round(progress_ratio * 100))
    prog_caption = (
        f"Routine Progress ({len(items)} block{'s' if len(items) != 1 else ''})"
        if items
        else "Day Progress"
    )
    draw.text((inner_left, cursor_y), prog_caption, font=f_meta, fill=(148, 163, 184, 230))
    pct_str = f"{pct}%"
    pct_w = int(draw.textlength(pct_str, font=f_card_time))
    draw.text((inner_right - pct_w, cursor_y), pct_str, font=f_card_time, fill=(226, 232, 240, 255))
    cursor_y += int(22 * scale)

    bar_h = max(6, int(8 * scale))
    draw.rounded_rectangle(
        [inner_left, cursor_y, inner_right, cursor_y + bar_h],
        radius=bar_h // 2,
        fill=(30, 41, 59, 240),
    )
    fill_w = int(inner_w * progress_ratio)
    if fill_w > bar_h:
        draw.rounded_rectangle(
            [inner_left, cursor_y, inner_left + fill_w, cursor_y + bar_h],
            radius=bar_h // 2,
            fill=(56, 189, 248, 255),
        )
    cursor_y += bar_h + int(18 * scale)

    # Divider line
    draw.line([(inner_left, cursor_y), (inner_right, cursor_y)], fill=(51, 65, 85, 160), width=1)
    cursor_y += int(16 * scale)

    # Empty State
    if not items:
        empty_h = int(128 * scale)
        draw.rounded_rectangle(
            [inner_left, cursor_y, inner_right, cursor_y + empty_h],
            radius=int(14 * scale),
            fill=(22, 32, 54, 195),
            outline=(71, 85, 105, 110),
            width=1,
        )
        msg1 = "No blocks scheduled today"
        msg2 = "Add study blocks in Weekly Schedule"
        w1 = int(draw.textlength(msg1, font=f_card_title))
        w2 = int(draw.textlength(msg2, font=f_meta))
        draw.text(
            (inner_left + (inner_w - w1) // 2, cursor_y + int(38 * scale)),
            msg1,
            font=f_card_title,
            fill=(226, 232, 240, 245),
        )
        draw.text(
            (inner_left + (inner_w - w2) // 2, cursor_y + int(68 * scale)),
            msg2,
            font=f_meta,
            fill=(148, 163, 184, 215),
        )
        return Image.alpha_composite(canvas, overlay).convert("RGB")

    # Schedule Cards List (auto-window around active/upcoming blocks if many items)
    avail_h = (panel_y2 - int(22 * scale)) - cursor_y
    card_h = int(68 * scale)
    card_gap = int(10 * scale)
    max_cards = max(3, avail_h // (card_h + card_gap))

    visible_items = list(items)
    hidden_count = 0
    if len(visible_items) > max_cards:
        # Prioritize active + upcoming blocks while keeping context
        first_focus_idx = next(
            (idx for idx, it in enumerate(visible_items) if it.state in ("active", "upcoming")),
            max(0, len(visible_items) - max_cards),
        )
        start_idx = max(0, min(first_focus_idx - 1, len(visible_items) - max_cards))
        hidden_count = len(visible_items) - max_cards
        visible_items = visible_items[start_idx : start_idx + max_cards]

    glow_overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow_overlay)

    for item in visible_items:
        c_top = cursor_y
        c_bot = c_top + card_h
        c_rad = int(12 * scale)
        accent_rgb = _hex_to_rgb(item.accent_hex)

        if item.state == "active":
            # Soft outer glow halo around NOW ACTIVE block
            glow_pad = int(6 * scale)
            glow_draw.rounded_rectangle(
                [
                    inner_left - glow_pad,
                    c_top - glow_pad,
                    inner_right + glow_pad,
                    c_bot + glow_pad,
                ],
                radius=c_rad + glow_pad,
                fill=(accent_rgb[0], accent_rgb[1], accent_rgb[2], 65),
            )
            bg_rgba = (25, 39, 68, 245)
            border_rgba = (accent_rgb[0], accent_rgb[1], accent_rgb[2], 255)
            border_w = max(2, int(2.2 * scale))
            title_rgba = (255, 255, 255, 255)
            time_rgba = (186, 230, 253, 255)
            stripe_alpha = 255
        elif item.state == "completed":
            bg_rgba = (17, 25, 42, 145)
            border_rgba = (51, 65, 85, 95)
            border_w = 1
            title_rgba = (148, 163, 184, 155)
            time_rgba = (100, 116, 139, 155)
            stripe_alpha = 110
        else:  # upcoming
            bg_rgba = (22, 33, 56, 215)
            border_rgba = (71, 85, 105, 155)
            border_w = 1
            title_rgba = (241, 245, 249, 248)
            time_rgba = (148, 163, 184, 235)
            stripe_alpha = 225

        draw.rounded_rectangle(
            [inner_left, c_top, inner_right, c_bot],
            radius=c_rad,
            fill=bg_rgba,
            outline=border_rgba,
            width=border_w,
        )

        # Left vertical color tag bar
        stripe_w = max(4, int(5 * scale))
        stripe_pad = int(10 * scale)
        draw.rounded_rectangle(
            [
                inner_left + int(10 * scale),
                c_top + stripe_pad,
                inner_left + int(10 * scale) + stripe_w,
                c_bot - stripe_pad,
            ],
            radius=stripe_w // 2,
            fill=(accent_rgb[0], accent_rgb[1], accent_rgb[2], stripe_alpha),
        )

        text_x = inner_left + int(24 * scale)

        # Right-side badges (NOW ACTIVE / DONE + BLOCKLIST / WHITELIST / BREAK)
        badge_text = "NOW ACTIVE" if item.state == "active" else item.badge
        if item.state == "active":
            b_bg = (accent_rgb[0], accent_rgb[1], accent_rgb[2], 235)
            b_fg = (10, 15, 28, 255)
        elif item.badge == "BREAK":
            b_bg = (16, 185, 129, 45 if item.state == "completed" else 65)
            b_fg = (110, 231, 183, 160 if item.state == "completed" else 245)
        elif item.badge == "WHITELIST":
            b_bg = (56, 189, 248, 40 if item.state == "completed" else 60)
            b_fg = (125, 211, 252, 160 if item.state == "completed" else 245)
        else:
            b_bg = (239, 68, 68, 40 if item.state == "completed" else 65)
            b_fg = (252, 165, 165, 160 if item.state == "completed" else 245)

        bw = int(draw.textlength(badge_text, font=f_badge)) + int(16 * scale)
        bh = int(20 * scale)
        bx2 = inner_right - int(12 * scale)
        bx1 = bx2 - bw
        by1 = c_top + int(11 * scale)
        draw.rounded_rectangle([bx1, by1, bx2, by1 + bh], radius=bh // 2, fill=b_bg)
        draw.text(
            (bx1 + int(8 * scale), by1 + int(3 * scale)),
            badge_text,
            font=f_badge,
            fill=b_fg,
        )

        # Task Title
        max_title_w = max(80, (bx1 - int(10 * scale)) - text_x)
        clean_title = _truncate_text(draw, item.title, f_card_title, max_title_w)
        draw.text((text_x, c_top + int(11 * scale)), clean_title, font=f_card_title, fill=title_rgba)

        # Time Range + secondary mode tag when active
        sub_label = item.time_range
        if item.state == "active":
            sub_label = f"{item.time_range}  •  {item.badge}"
        elif item.state == "completed":
            sub_label = f"{item.time_range}  •  COMPLETED"
        draw.text((text_x, c_top + int(38 * scale)), sub_label, font=f_card_time, fill=time_rgba)

        cursor_y = c_bot + card_gap

    if hidden_count > 0 and cursor_y + int(16 * scale) < panel_y2:
        draw.text(
            (inner_left, cursor_y),
            f"+ {hidden_count} additional block{'s' if hidden_count != 1 else ''} today",
            font=f_meta,
            fill=(148, 163, 184, 195),
        )

    glow_overlay = glow_overlay.filter(ImageFilter.GaussianBlur(radius=max(6, int(10 * scale))))
    composed = Image.alpha_composite(canvas, glow_overlay)
    composed = Image.alpha_composite(composed, overlay)
    return composed.convert("RGB")


class WallpaperEngine:
    """Renders and applies Airlock's dynamic routine wallpaper safely on Windows."""

    def __init__(
        self,
        *,
        output_path: Optional[Path] = None,
        custom_bg_path: Optional[Path] = None,
        backup_json_path: Optional[Path] = None,
        apply_to_os: bool = True,
        resolution_override: Optional[tuple[int, int]] = None,
    ) -> None:
        self.output_path = (
            Path(output_path) if output_path is not None else config.WALLPAPER_OUTPUT_PATH
        )
        self.custom_bg_path = (
            Path(custom_bg_path)
            if custom_bg_path is not None
            else config.WALLPAPER_CUSTOM_BG_PATH
        )
        self.backup_json_path = (
            Path(backup_json_path)
            if backup_json_path is not None
            else config.WALLPAPER_BACKUP_JSON_PATH
        )
        self.apply_to_os = apply_to_os and (sys.platform == "win32")
        self.resolution_override = resolution_override
        self._lock = threading.RLock()

    def get_resolution(self) -> tuple[int, int]:
        if self.resolution_override is not None:
            return self.resolution_override
        return detect_screen_resolution()

    def save_custom_background(self, image_bytes: bytes) -> Path:
        """Validate uploaded image bytes with Pillow and store persistently."""
        from io import BytesIO

        with self._lock:
            self.custom_bg_path.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(BytesIO(image_bytes)) as img:
                rgb = img.convert("RGB")
                tmp_path = self.custom_bg_path.with_suffix(".tmp.png")
                rgb.save(str(tmp_path), format="PNG")
                os.replace(str(tmp_path), str(self.custom_bg_path))
            return self.custom_bg_path

    def _backup_original_os_wallpaper_once(self) -> None:
        if not self.apply_to_os:
            return
        try:
            buf = ctypes.create_unicode_buffer(520)
            ctypes.windll.user32.SystemParametersInfoW(
                SPI_GETDESKWALLPAPER, 512, buf, 0
            )
            current = buf.value.strip()
            if not current:
                return
            if Path(current).resolve() == self.output_path.resolve():
                return
            if not self.backup_json_path.exists():
                self.backup_json_path.parent.mkdir(parents=True, exist_ok=True)
                self.backup_json_path.write_text(
                    json.dumps({"original_wallpaper": current}, indent=2),
                    encoding="utf-8",
                )
        except Exception as exc:
            logger.debug("Could not back up original wallpaper path: %s", exc)

    def restore_original_wallpaper(self) -> bool:
        """Restore the user's pre-Airlock Windows desktop wallpaper if backed up."""
        with self._lock:
            if not self.backup_json_path.exists():
                return False
            try:
                data = json.loads(self.backup_json_path.read_text(encoding="utf-8"))
                orig = str(data.get("original_wallpaper") or "").strip()
                if not orig or not Path(orig).exists():
                    return False
                if self.apply_to_os:
                    ok = bool(
                        ctypes.windll.user32.SystemParametersInfoW(
                            SPI_SETDESKWALLPAPER,
                            0,
                            str(Path(orig).resolve()),
                            SPIF_UPDATEINIFILE | SPIF_SENDWININICHANGE,
                        )
                    )
                    return ok
                return True
            except Exception as exc:
                logger.warning("Failed to restore original wallpaper: %s", exc)
                return False

    def render_and_maybe_apply(
        self,
        *,
        schedules: Sequence[Schedule],
        lists_by_id: Mapping[int, RuleList],
        active_quick_blocks: Sequence[QuickBlock],
        now_local: datetime,
        theme: str = "midnight_slate",
        custom_image_path: Optional[str] = None,
        apply_os: bool = True,
    ) -> Path:
        """Render `routine_wallpaper.png` atomically and optionally apply via Win32."""
        with self._lock:
            self.output_path.parent.mkdir(parents=True, exist_ok=True)
            res = self.get_resolution()
            custom_path: Optional[Path] = None
            if custom_image_path:
                cand = Path(custom_image_path)
                if cand.exists():
                    custom_path = cand
            elif self.custom_bg_path.exists():
                custom_path = self.custom_bg_path

            image = render_routine_wallpaper(
                schedules=schedules,
                lists_by_id=lists_by_id,
                active_quick_blocks=active_quick_blocks,
                now_local=now_local,
                resolution=res,
                theme=theme,
                custom_image_path=custom_path,
            )

            tmp_out = self.output_path.with_suffix(".tmp.png")
            image.save(str(tmp_out), format="PNG")
            os.replace(str(tmp_out), str(self.output_path))

            if apply_os and self.apply_to_os:
                self._backup_original_os_wallpaper_once()
                abs_path = str(self.output_path.resolve())
                ok = bool(
                    ctypes.windll.user32.SystemParametersInfoW(
                        SPI_SETDESKWALLPAPER,
                        0,
                        abs_path,
                        SPIF_UPDATEINIFILE | SPIF_SENDWININICHANGE,
                    )
                )
                if ok:
                    logger.info("Applied Airlock routine desktop wallpaper (%dx%d).", res[0], res[1])
                else:
                    logger.warning("SystemParametersInfoW returned False for %s", abs_path)

            return self.output_path
