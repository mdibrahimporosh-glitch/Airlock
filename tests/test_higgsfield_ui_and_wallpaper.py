"""Tests for Higgsfield UI assets, 12h AM/PM formatting, `.lnk` shortcut resolution, multi-day locks, and Earth wallpaper overlay."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from pathlib import Path
import struct

from fastapi.testclient import TestClient
from PIL import Image, ImageOps
import pytest

from airlock import config
from airlock.api.server import create_app
from airlock.core.db import Database
from airlock.core.models import (
    ListMode,
    QuickBlockCreate,
    RuleListCreate,
    ScheduleCreate,
    TargetType,
    format_dt_12h,
    format_hhmm_12h,
    normalize_app_name,
    resolve_lnk_bytes,
    resolve_lnk_file,
)
from airlock.core.scheduler import SchedulerEngine
from airlock.core.wallpaper_engine import (
    WallpaperEngine,
    build_today_routine_items,
)


def _build_synthetic_lnk(
    local_base_path: str,
    *,
    arguments: str = "",
    unicode_strings: bool = True,
) -> bytes:
    """Build a valid `[MS-SHLLINK]` binary shortcut for deterministic unit testing."""
    flags = 0x00000002  # HasLinkInfo
    if arguments:
        flags |= 0x00000020  # HasArguments
    if unicode_strings:
        flags |= 0x00000080  # IsUnicode

    header = bytearray(76)
    struct.pack_into("<I", header, 0, 0x0000004C)
    header[4:20] = bytes.fromhex("0114020000000000c000000000000046")
    struct.pack_into("<I", header, 0x14, flags)

    # LinkInfo block (VolumeIDAndLocalBasePath = 0x1, header size = 28)
    ansi_path = local_base_path.encode("cp1252") + b"\x00"
    empty_suffix = b"\x00"
    vol_id = struct.pack("<IIII", 16, 3, 0x12345678, 16) + b"\x00"
    li_hdr_size = 28
    vol_offset = li_hdr_size
    base_offset = vol_offset + len(vol_id)
    suffix_offset = base_offset + len(ansi_path)
    li_total_size = suffix_offset + len(empty_suffix)

    link_info = (
        struct.pack(
            "<IIIIIII",
            li_total_size,
            li_hdr_size,
            0x00000001,
            vol_offset,
            base_offset,
            0,
            suffix_offset,
        )
        + vol_id
        + ansi_path
        + empty_suffix
    )

    str_data = b""
    if arguments:
        encoded = (
            arguments.encode("utf-16le")
            if unicode_strings
            else arguments.encode("cp1252")
        )
        str_data = struct.pack("<H", len(arguments)) + encoded

    return bytes(header) + link_info + str_data


def test_12_hour_ampm_time_formatting_and_live_status(tmp_path: Path) -> None:
    assert format_hhmm_12h("00:00") == "12:00 AM"
    assert format_hhmm_12h("00:15") == "12:15 AM"
    assert format_hhmm_12h("06:00") == "6:00 AM"
    assert format_hhmm_12h("11:59") == "11:59 AM"
    assert format_hhmm_12h("12:00") == "12:00 PM"
    assert format_hhmm_12h("13:00") == "1:00 PM"
    assert format_hhmm_12h("14:30") == "2:30 PM"
    assert format_hhmm_12h("21:00") == "9:00 PM"
    assert format_hhmm_12h("24:00") == "12:00 AM"

    ref = datetime(2027, 1, 2, 14, 0, 0, tzinfo=timezone.utc)
    same_day = datetime(2027, 1, 2, 18, 30, 0, tzinfo=timezone.utc)
    future_day = datetime(2027, 1, 5, 22, 0, 0, tzinfo=timezone.utc)  # Tue, Jan 5
    assert format_dt_12h(same_day, reference_dt=ref) == "6:30 PM"
    assert format_dt_12h(future_day, reference_dt=ref) == "Tue, Jan 5 at 10:00 PM"

    # Verify LiveStatus.locked_until_local and Wallpaper routine items use 12h AM/PM
    db = Database(tmp_path / "ampm.db")
    try:
        engine = SchedulerEngine(
            db=db,
            utc_clock=lambda: ref,
            local_clock=lambda: ref,
            monotonic_clock=lambda: 500.0,
        )
        rl = engine.create_rule_list(
            RuleListCreate(
                name="Socials",
                mode=ListMode.BLOCKLIST,
                target_type=TargetType.WEBSITE,
                items=["youtube.com"],
            )
        )
        sched = engine.create_schedule(
            ScheduleCreate(
                task_name="Afternoon Physics",
                days_of_week=[5],  # Saturday Jan 2, 2027
                start_time="14:00",
                end_time="16:30",
                list_id=rl.id,
            )
        )
        st = engine.get_status()
        assert st.is_locked is True
        assert st.locked_until_local == "4:30 PM"

        items, _ = build_today_routine_items(
            schedules=[sched],
            lists_by_id={rl.id: rl},
            active_quick_blocks=[],
            now_local=ref,
        )
        assert len(items) == 1
        assert items[0].time_range == "2:00 PM – 4:30 PM"
    finally:
        db.close()


def test_lnk_shortcut_resolution_and_resolve_drop_api(tmp_path: Path) -> None:
    # 1. Standard direct .exe shortcut
    steam_lnk = _build_synthetic_lnk(r"C:\Program Files (x86)\Steam\Steam.exe")
    assert resolve_lnk_bytes(steam_lnk, fallback_filename="Steam.lnk") == "steam.exe"

    lnk_path = tmp_path / "Steam.lnk"
    lnk_path.write_bytes(steam_lnk)
    assert resolve_lnk_file(lnk_path) == "steam.exe"
    assert normalize_app_name(str(lnk_path)) == "steam.exe"

    # 2. Squirrel / Electron shortcut (Update.exe --processStart Discord.exe)
    discord_lnk = _build_synthetic_lnk(
        r"C:\Users\Student\AppData\Local\Discord\Update.exe",
        arguments="--processStart Discord.exe",
    )
    assert resolve_lnk_bytes(discord_lnk, fallback_filename="Discord.lnk") == "discord.exe"

    # 3. End-to-end /api/system/resolve-drop with .lnk base64, .url shortcut, and dropped URLs
    app = create_app(db_path=tmp_path / "drop.db", dry_run_proxy=True)
    with TestClient(app) as client:
        url_shortcut = b"[InternetShortcut]\r\nURL=https://www.youtube.com/shorts/xyz\r\n"
        res = client.post(
            "/api/system/resolve-drop",
            json={
                "files": [
                    {
                        "filename": "Discord.lnk",
                        "content_base64": base64.b64encode(discord_lnk).decode("ascii"),
                    },
                    {
                        "filename": "SteamClient.exe",
                        "content_base64": None,
                    },
                    {
                        "filename": "YouTube.url",
                        "content_base64": base64.b64encode(url_shortcut).decode("ascii"),
                    },
                ],
                "texts": ["https://old.reddit.com/r/studytips", "instagram.com"],
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["apps"] == ["discord.exe", "steamclient.exe"]
        assert body["websites"] == ["www.youtube.com", "old.reddit.com", "instagram.com"]


def test_multiday_quick_lock_duration_and_strict_extensions(tmp_path: Path) -> None:
    db_file = tmp_path / "multiday.db"
    app = create_app(db_path=db_file, dry_run_proxy=True)
    with TestClient(app) as client:
        rl = client.post(
            "/api/lists",
            json={
                "name": "Exam Week Blocklist",
                "mode": "blocklist",
                "target_type": "website",
                "items": ["tiktok.com", "youtube.com"],
            },
        ).json()

        # 3 Days = 4320 minutes = 259,200 seconds
        qb = client.post(
            "/api/quick-blocks",
            json={
                "task_name": "3-Day Finals Marathon",
                "duration_minutes": 4320,
                "list_id": rl["id"],
            },
        )
        assert qb.status_code == 201
        qb_data = qb.json()
        assert qb_data["duration_seconds"] == 259200

        status = client.get("/api/status").json()
        assert status["is_locked"] is True
        assert " at " in status["locked_until_local"]
        assert ("AM" in status["locked_until_local"]) or ("PM" in status["locked_until_local"])

        # Stopping early in Strict Mode -> 403 Forbidden; Extending +1h -> 200 OK
        assert client.delete(f"/api/quick-blocks/{qb_data['id']}").status_code == 403
        ext = client.post(
            f"/api/quick-blocks/{qb_data['id']}/extend",
            json={"extra_minutes": 60},
        )
        assert ext.status_code == 200
        assert ext.json()["duration_seconds"] == 259200 + 3600


def test_earth_custom_wallpaper_composition_and_studio_controls(tmp_path: Path) -> None:
    bundled_earth = config.resolve_bundled_custom_wallpaper()
    assert bundled_earth is not None and bundled_earth.exists()
    assert bundled_earth.name.startswith("custom_wallpaper.")

    out_png = tmp_path / "earth_routine.png"
    wp = WallpaperEngine(
        output_path=out_png,
        custom_bg_path=tmp_path / "uploaded_bg.png",
        backup_json_path=tmp_path / "orig_wp.json",
        apply_to_os=False,
        resolution_override=(1920, 1080),
    )

    db = Database(tmp_path / "earth.db")
    try:
        rl = db.create_rule_list(
            RuleListCreate(
                name="Focus Web",
                mode=ListMode.BLOCKLIST,
                target_type=TargetType.WEBSITE,
                items=["youtube.com"],
            )
        )
        sched = db.create_schedule(
            ScheduleCreate(
                task_name="Quantum Mechanics",
                days_of_week=[5],
                start_time="13:00",
                end_time="15:30",
                list_id=rl.id,
                color="#d9ff00",
            )
        )
        now_local = datetime(2027, 1, 2, 14, 15, 0, tzinfo=timezone.utc)

        # Render default Earth wallpaper with right-side chamfered glass panel
        rendered = wp.render_and_maybe_apply(
            schedules=[sched],
            lists_by_id={rl.id: rl},
            active_quick_blocks=[],
            now_local=now_local,
            theme="custom_image",
            glass_opacity=0.78,
            panel_position="right_panel",
            apply_os=False,
        )
        assert rendered.exists()

        with Image.open(bundled_earth) as raw_earth:
            expected_bg = ImageOps.fit(
                raw_earth.convert("RGB"),
                (1920, 1080),
                method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.5),
            )

        with Image.open(rendered) as out_img:
            assert out_img.size == (1920, 1080)
            # 1. Left desktop icon region (x=120, y=300) is completely unobstructed!
            assert out_img.getpixel((120, 300)) == expected_bg.getpixel((120, 300))
            # 2. Bottom-center Earth globe (x=960, y=850) is completely sharp & unobstructed!
            assert out_img.getpixel((960, 850)) == expected_bg.getpixel((960, 850))
            # 3. Upper-right panel region (x=1620, y=120) carries the rendered routine glass panel
            assert out_img.getpixel((1620, 120)) != expected_bg.getpixel((1620, 120))

        # Also test Top-Right Compact mode & API studio endpoints
        rendered_compact = wp.render_and_maybe_apply(
            schedules=[sched],
            lists_by_id={rl.id: rl},
            active_quick_blocks=[],
            now_local=now_local,
            theme="earth_space",
            glass_opacity=0.65,
            panel_position="top_right",
            apply_os=False,
        )
        with Image.open(rendered_compact) as comp_img:
            assert comp_img.size == (1920, 1080)
    finally:
        db.close()

    # Verify Wallpaper Studio API settings & reset-earth endpoint
    app = create_app(db_path=tmp_path / "studio_api.db", dry_run_proxy=True)
    with TestClient(app) as client:
        patched = client.patch(
            "/api/settings",
            json={
                "wallpaper_glass_opacity": 0.84,
                "wallpaper_panel_position": "top_right",
            },
        )
        assert patched.status_code == 200
        assert patched.json()["wallpaper_glass_opacity"] == pytest.approx(0.84)
        assert patched.json()["wallpaper_panel_position"] == "top_right"

        reset_res = client.post("/api/wallpaper/reset-earth")
        assert reset_res.status_code == 200
        assert reset_res.json()["wallpaper_theme"] == "custom_image"


def test_higgsfield_ui_assets_served_with_all_tactile_tokens(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "ui_tokens.db", dry_run_proxy=True)
    with TestClient(app) as client:
        html = client.get("/").text
        assert 'id="halftone-canvas"' in html
        assert "Until Midnight" in html
        assert "APPLY TO DESKTOP NOW" in html
        assert "COPY DAY TO WEEK" in html

        css = client.get("/ui/styles.css").text
        assert "#000000" in css
        assert "#D9FF00" in css
        assert "inset 0 -5px 0" in css
        assert "::-webkit-scrollbar" in css

        js = client.get("/ui/app.js").text
        assert "formatHhmm12h" in js
        assert "initHalftoneCanvas" in js
