"""Dynamic Routine Desktop Wallpaper Engine for Airlock (`Pillow` + Win32 `SystemParametersInfoW`)."""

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
from airlock.core.models import (
    ListMode,
    QuickBlock,
    RuleList,
    Schedule,
    format_dt_12h,
    format_hhmm_12h,
)

logger = logging.getLogger("airlock.wallpaper")

SPI_SETDESKWALLPAPER = 20
SPI_GETDESKWALLPAPER = 0x0073
SPIF_UPDATEINIFILE = 0x01
SPIF_SENDWININICHANGE = 0x02

DESKTOPHORZRES = 118
DESKTOPVERTZRES = 117

LIME_RGB = (217, 255, 0)       # #D9FF00
CYAN_RGB = (34, 211, 238)      # #22D3EE
EMERALD_RGB = (52, 211, 153)   # #34D399
CRIMSON_RGB = (255, 59, 92)    # #FF3B5C
BORDER_RGB = (38, 38, 44)      # #26262C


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


def _load_font(
    size: int, *, bold: bool = False, mono: bool = False
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    win_root = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"
    candidates: list[Path] = []
    if mono:
        candidates.extend(
            [win_root / "consolab.ttf" if bold else win_root / "consola.ttf"]
        )
    if bold:
        candidates.extend(
            [
                win_root / "segoeuib.ttf",
                win_root / "seguisb.ttf",
                win_root / "arialbd.ttf",
            ]
        )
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


def _hex_to_rgb(
    hex_color: str, fallback: tuple[int, int, int] = LIME_RGB
) -> tuple[int, int, int]:
    try:
        rgb = ImageColor.getrgb(hex_color)
        return (int(rgb[0]), int(rgb[1]), int(rgb[2]))
    except ValueError:
        return fallback


def _chamfer_pts(
    x1: int, y1: int, x2: int, y2: int, cut: int
) -> list[tuple[int, int]]:
    """Return 6-point polygon with 45-degree chamfered top-right and bottom-left corners."""
    c = max(2, min(cut, (x2 - x1) // 3, (y2 - y1) // 3))
    return [
        (x1, y1),
        (x2 - c, y1),
        (x2, y1 + c),
        (x2, y2),
        (x1 + c, y2),
        (x1, y2 - c),
    ]


def _draw_chamfer_box(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    *,
    cut: int,
    fill: tuple[int, int, int, int],
    outline: Optional[tuple[int, int, int, int]] = None,
    width: int = 1,
) -> list[tuple[int, int]]:
    pts = _chamfer_pts(box[0], box[1], box[2], box[3], cut)
    draw.polygon(pts, fill=fill)
    if outline is not None and width >= 1:
        draw.line(pts + [pts[0]], fill=outline, width=width, joint="curve")
    return pts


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
    """Compile today's chronological Focus Blocks & Breaks (12h AM/PM) + daily completion ratio."""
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
            start_lbl = format_dt_12h(start_dt, reference_dt=now_local)
            end_lbl = format_dt_12h(end_dt, reference_dt=now_local)
            range_label = f"{start_lbl} – {end_lbl}"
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
                accent_hex="#d9ff00",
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
        default_accent = "#22d3ee" if sched.is_break else "#d9ff00"
        accent = (
            default_accent
            if not sched.color or sched.color.lower() in ("#3b82f6", "#10b981")
            else sched.color
        )
        start_12h = format_hhmm_12h(sched.start_time)
        end_12h = format_hhmm_12h(sched.end_time)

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
                    time_range=f"{start_12h} – {end_12h}",
                    badge=badge,
                    state=state,
                    accent_hex=accent,
                    sort_minutes=float(start_m),
                    total_minutes=dur,
                    completed_minutes=done,
                )
            )
        else:
            # Cross-midnight schedule (e.g. 11:00 PM -> 2:00 AM)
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
                        time_range=f"12:00 AM – {end_12h}",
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
                        time_range=f"{start_12h} – {end_12h}",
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


def _resolve_background_source(
    theme: str,
    custom_image_path: Optional[Path],
) -> Optional[Path]:
    bundled_earth = config.resolve_bundled_custom_wallpaper()
    if theme == "earth_space":
        return bundled_earth
    if theme == "custom_image":
        if custom_image_path and custom_image_path.exists():
            return custom_image_path
        return bundled_earth
    return None


def _render_theme_background(
    width: int,
    height: int,
    theme: str,
    custom_image_path: Optional[Path],
) -> Image.Image:
    bg_source = _resolve_background_source(theme, custom_image_path)
    if bg_source is not None and bg_source.exists():
        try:
            with Image.open(bg_source) as src:
                # Smart cover fit centered (0.5, 0.5) with LANCZOS keeps bottom-center Earth crisp
                fitted = ImageOps.fit(
                    src.convert("RGB"),
                    (width, height),
                    method=Image.Resampling.LANCZOS,
                    centering=(0.5, 0.5),
                )
            return fitted.convert("RGBA")
        except Exception as exc:
            logger.warning(
                "Failed to load custom wallpaper background %s: %s", bg_source, exc
            )

    palettes: dict[str, tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]] = {
        "midnight_slate": ((5, 7, 12), (12, 16, 26), (217, 255, 0)),
        "deep_obsidian": ((0, 0, 0), (10, 10, 14), (217, 255, 0)),
        "nordic_indigo": ((8, 12, 26), (18, 26, 48), (34, 211, 238)),
        "emerald_focus": ((4, 12, 12), (9, 24, 22), (52, 211, 153)),
    }
    top_rgb, bot_rgb, glow_rgb = palettes.get(theme, palettes["deep_obsidian"])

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

    glow_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    g_draw = ImageDraw.Draw(glow_layer)
    cx = int(width * 0.83)
    cy = int(height * 0.30)
    rx = int(width * 0.20)
    ry = int(height * 0.26)
    g_draw.ellipse(
        [cx - rx, cy - ry, cx + rx, cy + ry],
        fill=(glow_rgb[0], glow_rgb[1], glow_rgb[2], 22),
    )
    glow_layer = glow_layer.filter(
        ImageFilter.GaussianBlur(radius=max(24, width // 26))
    )
    base = Image.alpha_composite(base, glow_layer)
    return base


def _truncate_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> str:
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
    theme: str = "custom_image",
    custom_image_path: Optional[Path] = None,
    glass_opacity: float = 0.78,
    panel_position: str = "right_panel",
) -> Image.Image:
    """Render Earth/dark desktop wallpaper with chamfered right-side dark glass routine overlay (~29% width)."""
    width = max(800, int(resolution[0]))
    height = max(600, int(resolution[1]))
    scale = height / 1080.0
    is_compact = panel_position == "top_right"

    canvas = _render_theme_background(width, height, theme, custom_image_path)
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    items, progress_ratio = build_today_routine_items(
        schedules=schedules,
        lists_by_id=lists_by_id,
        active_quick_blocks=active_quick_blocks,
        now_local=now_local,
    )

    # Right / Upper-Right panel (~29% width -> keeps left desktop icons AND bottom-center Earth clear)
    margin_right = int(38 * scale)
    margin_top = int(36 * scale)
    margin_bottom = int(76 * scale)
    panel_w = int(width * 0.29)
    panel_x1 = width - margin_right - panel_w
    panel_x2 = width - margin_right
    panel_y1 = margin_top

    header_block_h = int(146 * scale)
    card_h = int((58 if is_compact else 66) * scale)
    card_gap = int((8 if is_compact else 10) * scale)
    bottom_pad = int(22 * scale)

    max_y2_limit = (
        int(height * 0.56) if is_compact else (height - margin_bottom)
    )
    avail_for_cards = max(
        card_h * 2,
        (max_y2_limit - bottom_pad) - (panel_y1 + header_block_h),
    )
    max_cards = max(2 if is_compact else 3, avail_for_cards // (card_h + card_gap))
    if is_compact:
        max_cards = min(max_cards, 4)

    visible_items = list(items)
    hidden_count = 0
    if len(visible_items) > max_cards:
        first_focus_idx = next(
            (
                idx
                for idx, it in enumerate(visible_items)
                if it.state in ("active", "upcoming")
            ),
            max(0, len(visible_items) - max_cards),
        )
        start_idx = max(0, min(first_focus_idx - 1, len(visible_items) - max_cards))
        hidden_count = len(visible_items) - max_cards
        visible_items = visible_items[start_idx : start_idx + max_cards]

    if not visible_items:
        cards_region_h = int(118 * scale)
    else:
        cards_region_h = (
            len(visible_items) * card_h
            + max(0, len(visible_items) - 1) * card_gap
            + (int(22 * scale) if hidden_count > 0 else 0)
        )

    desired_y2 = panel_y1 + header_block_h + cards_region_h + bottom_pad
    if is_compact:
        panel_y2 = min(max_y2_limit, desired_y2)
    else:
        min_right_panel_h = int(330 * scale)
        panel_y2 = min(
            max_y2_limit,
            max(panel_y1 + min_right_panel_h, desired_y2),
        )

    clamped_opacity = max(0.25, min(0.98, float(glass_opacity)))
    panel_alpha = int(round(clamped_opacity * 255))
    panel_cut = int(20 * scale)

    # Semi-transparent dark chamfered glass panel: rgba(10, 10, 14, opacity) + 1px #26262C border
    _draw_chamfer_box(
        draw,
        (panel_x1, panel_y1, panel_x2, panel_y2),
        cut=panel_cut,
        fill=(10, 10, 14, panel_alpha),
        outline=(BORDER_RGB[0], BORDER_RGB[1], BORDER_RGB[2], 235),
        width=max(1, int(round(1.2 * scale))),
    )

    # Subtle Higgsfield tactical neon-lime corner ticks on top-left & bottom-right
    tick_len = int(14 * scale)
    tick_col = (LIME_RGB[0], LIME_RGB[1], LIME_RGB[2], 210)
    draw.line(
        [(panel_x1, panel_y1 + tick_len), (panel_x1, panel_y1), (panel_x1 + tick_len, panel_y1)],
        fill=tick_col,
        width=max(1, int(2 * scale)),
    )
    draw.line(
        [(panel_x2 - tick_len, panel_y2), (panel_x2, panel_y2), (panel_x2, panel_y2 - tick_len)],
        fill=tick_col,
        width=max(1, int(2 * scale)),
    )

    f_kicker = _load_font(int(11 * scale), bold=True)
    f_date = _load_font(int(24 * scale), bold=True)
    f_meta = _load_font(int(12.5 * scale), bold=False)
    f_card_title = _load_font(int(15 * scale), bold=True)
    f_card_time = _load_font(int(12.5 * scale), mono=True, bold=True)
    f_badge = _load_font(int(10.5 * scale), bold=True)

    pad_x = int(24 * scale)
    cursor_y = panel_y1 + int(22 * scale)
    inner_left = panel_x1 + pad_x
    inner_right = panel_x2 - pad_x
    inner_w = inner_right - inner_left

    # Header Kicker & Today's Date/Day
    draw.text(
        (inner_left, cursor_y),
        "AIRLOCK  //  DAILY ROUTINE",
        font=f_kicker,
        fill=(LIME_RGB[0], LIME_RGB[1], LIME_RGB[2], 245),
    )
    now_clock_12h = format_hhmm_12h(f"{now_local.hour:02d}:{now_local.minute:02d}")
    clk_w = int(draw.textlength(now_clock_12h, font=f_badge))
    draw.text(
        (inner_right - clk_w, cursor_y),
        now_clock_12h,
        font=f_badge,
        fill=(161, 161, 170, 220),
    )
    cursor_y += int(19 * scale)

    date_label = f"{now_local.strftime('%A, %b')} {now_local.day:02d}"
    draw.text(
        (inner_left, cursor_y),
        date_label,
        font=f_date,
        fill=(250, 250, 250, 255),
    )
    cursor_y += int(36 * scale)

    # #D9FF00 Daily Progress Bar Section
    pct = int(round(progress_ratio * 100))
    prog_caption = (
        f"DAILY PROGRESS  •  {len(items)} BLOCK{'S' if len(items) != 1 else ''}"
        if items
        else "DAY PROGRESS"
    )
    draw.text(
        (inner_left, cursor_y),
        prog_caption,
        font=f_badge,
        fill=(161, 161, 170, 225),
    )
    pct_str = f"{pct}%"
    pct_w = int(draw.textlength(pct_str, font=f_card_time))
    draw.text(
        (inner_right - pct_w, cursor_y - int(1 * scale)),
        pct_str,
        font=f_card_time,
        fill=(LIME_RGB[0], LIME_RGB[1], LIME_RGB[2], 255),
    )
    cursor_y += int(19 * scale)

    bar_h = max(5, int(7 * scale))
    draw.rectangle(
        [inner_left, cursor_y, inner_right, cursor_y + bar_h],
        fill=(28, 28, 34, 240),
    )
    fill_w = int(inner_w * progress_ratio)
    if fill_w > 0:
        draw.rectangle(
            [inner_left, cursor_y, inner_left + max(4, fill_w), cursor_y + bar_h],
            fill=(LIME_RGB[0], LIME_RGB[1], LIME_RGB[2], 255),
        )
    cursor_y += bar_h + int(16 * scale)

    draw.line(
        [(inner_left, cursor_y), (inner_right, cursor_y)],
        fill=(BORDER_RGB[0], BORDER_RGB[1], BORDER_RGB[2], 210),
        width=1,
    )
    cursor_y += int(14 * scale)

    # Empty Day State
    if not visible_items:
        empty_h = int(106 * scale)
        _draw_chamfer_box(
            draw,
            (inner_left, cursor_y, inner_right, cursor_y + empty_h),
            cut=int(10 * scale),
            fill=(18, 18, 22, 195),
            outline=(BORDER_RGB[0], BORDER_RGB[1], BORDER_RGB[2], 210),
            width=1,
        )
        msg1 = "NO BLOCKS SCHEDULED TODAY"
        msg2 = "Paint blocks in Weekly Schedule or start a Quick Lock"
        w1 = int(draw.textlength(msg1, font=f_badge))
        w2 = int(draw.textlength(msg2, font=f_meta))
        draw.text(
            (inner_left + (inner_w - w1) // 2, cursor_y + int(32 * scale)),
            msg1,
            font=f_badge,
            fill=(LIME_RGB[0], LIME_RGB[1], LIME_RGB[2], 235),
        )
        draw.text(
            (inner_left + (inner_w - w2) // 2, cursor_y + int(56 * scale)),
            msg2,
            font=f_meta,
            fill=(161, 161, 170, 220),
        )
        return Image.alpha_composite(canvas, overlay).convert("RGB")

    glow_overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow_overlay)

    for item in visible_items:
        c_top = cursor_y
        c_bot = c_top + card_h
        c_cut = int(10 * scale)

        if item.state == "active":
            active_rgb = LIME_RGB if item.badge != "BREAK" else CYAN_RGB
            glow_pad = int(6 * scale)
            _draw_chamfer_box(
                glow_draw,
                (
                    inner_left - glow_pad,
                    c_top - glow_pad,
                    inner_right + glow_pad,
                    c_bot + glow_pad,
                ),
                cut=c_cut + glow_pad // 2,
                fill=(active_rgb[0], active_rgb[1], active_rgb[2], 58),
            )
            bg_rgba = (22, 24, 18, 238)
            border_rgba = (active_rgb[0], active_rgb[1], active_rgb[2], 255)
            border_w = max(2, int(2 * scale))
            title_rgba = (255, 255, 255, 255)
            time_rgba = (active_rgb[0], active_rgb[1], active_rgb[2], 245)
            stripe_rgb = active_rgb
            stripe_alpha = 255
        elif item.state == "completed":
            stripe_rgb = _hex_to_rgb(item.accent_hex, BORDER_RGB)
            bg_rgba = (15, 15, 19, 132)
            border_rgba = (BORDER_RGB[0], BORDER_RGB[1], BORDER_RGB[2], 130)
            border_w = 1
            title_rgba = (113, 113, 122, 175)
            time_rgba = (113, 113, 122, 165)
            stripe_alpha = 95
        else:  # upcoming
            stripe_rgb = (
                CYAN_RGB
                if item.badge == "BREAK"
                else _hex_to_rgb(item.accent_hex, LIME_RGB)
            )
            bg_rgba = (20, 20, 25, 212)
            border_rgba = (BORDER_RGB[0], BORDER_RGB[1], BORDER_RGB[2], 225)
            border_w = 1
            title_rgba = (244, 244, 245, 248)
            time_rgba = (161, 161, 170, 238)
            stripe_alpha = 230

        _draw_chamfer_box(
            draw,
            (inner_left, c_top, inner_right, c_bot),
            cut=c_cut,
            fill=bg_rgba,
            outline=border_rgba,
            width=border_w,
        )

        # Glowing left accent edge bar
        stripe_w = max(3, int(4 * scale))
        stripe_pad = int(9 * scale)
        draw.rectangle(
            [
                inner_left + int(9 * scale),
                c_top + stripe_pad,
                inner_left + int(9 * scale) + stripe_w,
                c_bot - stripe_pad,
            ],
            fill=(stripe_rgb[0], stripe_rgb[1], stripe_rgb[2], stripe_alpha),
        )

        text_x = inner_left + int(22 * scale)

        # Right-side chamfered pill badge (NOW ACTIVE in #D9FF00, or BREAK / WHITELIST / BLOCKLIST)
        badge_text = "NOW ACTIVE" if item.state == "active" else item.badge
        if item.state == "active":
            pill_rgb = LIME_RGB if item.badge != "BREAK" else CYAN_RGB
            b_bg = (pill_rgb[0], pill_rgb[1], pill_rgb[2], 248)
            b_fg = (9, 9, 11, 255)
        elif item.badge == "BREAK":
            b_bg = (34, 211, 238, 34 if item.state == "completed" else 54)
            b_fg = (34, 211, 238, 150 if item.state == "completed" else 245)
        elif item.badge == "WHITELIST":
            b_bg = (52, 211, 153, 34 if item.state == "completed" else 54)
            b_fg = (52, 211, 153, 150 if item.state == "completed" else 245)
        else:
            b_bg = (255, 59, 92, 32 if item.state == "completed" else 52)
            b_fg = (255, 92, 119, 150 if item.state == "completed" else 245)

        bw = int(draw.textlength(badge_text, font=f_badge)) + int(16 * scale)
        bh = int(19 * scale)
        bx2 = inner_right - int(11 * scale)
        bx1 = bx2 - bw
        by1 = c_top + int((8 if is_compact else 10) * scale)
        _draw_chamfer_box(
            draw,
            (bx1, by1, bx2, by1 + bh),
            cut=int(5 * scale),
            fill=b_bg,
        )
        draw.text(
            (bx1 + int(8 * scale), by1 + int(2.5 * scale)),
            badge_text,
            font=f_badge,
            fill=b_fg,
        )

        # Task Title
        max_title_w = max(80, (bx1 - int(10 * scale)) - text_x)
        clean_title = _truncate_text(draw, item.title, f_card_title, max_title_w)
        draw.text(
            (text_x, c_top + int((8 if is_compact else 10) * scale)),
            clean_title,
            font=f_card_title,
            fill=title_rgba,
        )

        # 12-Hour AM/PM Time Range + status tag
        sub_label = item.time_range
        if item.state == "active":
            sub_label = f"{item.time_range}  •  {item.badge}"
        elif item.state == "completed":
            sub_label = f"{item.time_range}  •  DONE"
        draw.text(
            (text_x, c_top + int((32 if is_compact else 37) * scale)),
            sub_label,
            font=f_card_time,
            fill=time_rgba,
        )

        cursor_y = c_bot + card_gap

    if hidden_count > 0 and cursor_y + int(14 * scale) < panel_y2:
        draw.text(
            (inner_left, cursor_y),
            f"+ {hidden_count} MORE BLOCK{'S' if hidden_count != 1 else ''} TODAY",
            font=f_badge,
            fill=(161, 161, 170, 200),
        )

    glow_overlay = glow_overlay.filter(
        ImageFilter.GaussianBlur(radius=max(6, int(10 * scale)))
    )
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

    def reset_to_bundled_earth(self) -> Optional[Path]:
        """Clear user-uploaded custom wallpaper override so bundled Earth Space wallpaper is active."""
        with self._lock:
            try:
                self.custom_bg_path.unlink(missing_ok=True)
            except OSError:
                pass
            return config.resolve_bundled_custom_wallpaper()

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
        theme: str = "custom_image",
        custom_image_path: Optional[str] = None,
        glass_opacity: float = 0.78,
        panel_position: str = "right_panel",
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
            else:
                custom_path = config.resolve_bundled_custom_wallpaper()

            image = render_routine_wallpaper(
                schedules=schedules,
                lists_by_id=lists_by_id,
                active_quick_blocks=active_quick_blocks,
                now_local=now_local,
                resolution=res,
                theme=theme,
                custom_image_path=custom_path,
                glass_opacity=glass_opacity,
                panel_position=panel_position,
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
                    logger.info(
                        "Applied Airlock routine desktop wallpaper (%dx%d).",
                        res[0],
                        res[1],
                    )
                else:
                    logger.warning(
                        "SystemParametersInfoW returned False for %s", abs_path
                    )

            return self.output_path
