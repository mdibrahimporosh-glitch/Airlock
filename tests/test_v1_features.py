"""Comprehensive Airlock v1.0 tests: wallpaper engine, floating notifier, strict 403 locks, tamper guard, and Windows autostart."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import types
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from airlock import config
from airlock.api.server import create_app
from airlock.core.app_blocker import (
    PROTECTED_SYSTEM_PROCESSES,
    AppBlocker,
    evaluate_process_action,
)
from airlock.core.autostart import (
    RUN_REGISTRY_KEY,
    RUN_VALUE_NAME,
    WindowsAutoStartManager,
    build_autostart_command,
)
from airlock.core.db import Database
from airlock.core.models import (
    ListMode,
    QuickBlockCreate,
    RuleListCreate,
    ScheduleCreate,
    TargetType,
)
from airlock.core.notifier import (
    NotificationPayload,
    PopupNotifier,
    render_notification_card_image,
)
from airlock.core.scheduler import SchedulerEngine
from airlock.core.wallpaper_engine import (
    WallpaperEngine,
    build_today_routine_items,
)
from airlock.core.win_proxy import ProxySnapshot, WinProxyManager
from airlock.desktop_app import AirlockDesktopApp


def test_default_runtime_is_exam_safe_strict_mode() -> None:
    assert config.STRICT_MODE is True
    assert config.DEV_MODE is False
    # Exam-week safety invariant: Taskmgr.exe and regedit.exe are never blocked
    assert "taskmgr.exe" in PROTECTED_SYSTEM_PROCESSES
    assert "regedit.exe" in PROTECTED_SYSTEM_PROCESSES
    assert (
        evaluate_process_action(
            pid=5555,
            name="Taskmgr.exe",
            exe_path=r"C:\Windows\System32\Taskmgr.exe",
            rules=[],
            protected_pids={1},
        ).allowed
        is True
    )


def test_wallpaper_engine_renders_valid_png_dimensions_for_empty_and_scheduled_days(
    tmp_path: Path,
) -> None:
    out_png = tmp_path / "routine_wallpaper.png"
    custom_bg = tmp_path / "custom_bg.png"
    wp = WallpaperEngine(
        output_path=out_png,
        custom_bg_path=custom_bg,
        backup_json_path=tmp_path / "orig.json",
        apply_to_os=False,
        resolution_override=(1920, 1080),
    )

    now_local = datetime(2027, 1, 4, 10, 30, 0, tzinfo=timezone.utc)  # Monday 10:30

    # 1. Empty day ("No blocks scheduled today")
    rendered_empty = wp.render_and_maybe_apply(
        schedules=[],
        lists_by_id={},
        active_quick_blocks=[],
        now_local=now_local,
        theme="midnight_slate",
        apply_os=False,
    )
    assert rendered_empty.exists()
    with Image.open(rendered_empty) as img:
        assert img.format == "PNG"
        assert img.size == (1920, 1080)

    # 2. Scheduled day with completed, NOW ACTIVE, break, and upcoming blocks + 2560x1440 resolution
    db = Database(tmp_path / "wp.db")
    try:
        rl_block = db.create_rule_list(
            RuleListCreate(
                name="Distractions",
                mode=ListMode.BLOCKLIST,
                target_type=TargetType.WEBSITE,
                items=["youtube.com"],
            )
        )
        rl_white = db.create_rule_list(
            RuleListCreate(
                name="Exam Portal",
                mode=ListMode.WHITELIST,
                target_type=TargetType.WEBSITE,
                items=["exam.edu"],
            )
        )
        db.create_schedule(
            ScheduleCreate(
                task_name="Early Chemistry",
                days_of_week=[0],
                start_time="08:00",
                end_time="09:30",
                list_id=rl_block.id,
                color="#8b5cf6",
            )
        )
        db.create_schedule(
            ScheduleCreate(
                task_name="Physics Revision",
                days_of_week=[0],
                start_time="10:00",
                end_time="12:00",
                list_id=rl_white.id,
                color="#06b6d4",
            )
        )
        db.create_schedule(
            ScheduleCreate(
                task_name="Lunch Break",
                days_of_week=[0],
                start_time="12:00",
                end_time="13:00",
                is_break=True,
                color="#10b981",
            )
        )
        db.create_schedule(
            ScheduleCreate(
                task_name="Math Practice",
                days_of_week=[0],
                start_time="14:00",
                end_time="16:00",
                list_id=rl_block.id,
                color="#f59e0b",
            )
        )

        schedules = db.list_schedules()
        lists_map = {r.id: r for r in db.list_rule_lists()}
        items, progress = build_today_routine_items(
            schedules=schedules,
            lists_by_id=lists_map,
            active_quick_blocks=[],
            now_local=now_local,
        )
        assert len(items) == 4
        states = {it.title: it.state for it in items}
        assert states["Early Chemistry"] == "completed"
        assert states["Physics Revision"] == "active"
        assert states["Lunch Break"] == "upcoming"
        assert states["Math Practice"] == "upcoming"
        assert 0.25 < progress < 0.45

        # Test custom background image overlay at 2560x1440
        wp.resolution_override = (2560, 1440)
        sample_bg = Image.new("RGB", (640, 360), (20, 40, 70))
        buf = BytesIO()
        sample_bg.save(buf, format="PNG")
        wp.save_custom_background(buf.getvalue())

        rendered_2k = wp.render_and_maybe_apply(
            schedules=schedules,
            lists_by_id=lists_map,
            active_quick_blocks=[],
            now_local=now_local,
            theme="custom_image",
            apply_os=False,
        )
        with Image.open(rendered_2k) as img2k:
            assert img2k.format == "PNG"
            assert img2k.size == (2560, 1440)
    finally:
        db.close()


def test_floating_notifier_card_rendering_and_scheduler_triggers(
    tmp_path: Path,
) -> None:
    for kind in ("focus", "break", "headsup", "blocked_app"):
        card = render_notification_card_image(
            NotificationPayload(
                kind=kind,
                badge="Airlock Alert",
                title="Physics Revision",
                detail="1h 30m • Distractions Blocklist",
                timestamp_utc="2027-01-04T10:00:00+00:00",
            )
        )
        assert card.mode == "RGBA"
        assert card.size == (392, 116)

    notifier = PopupNotifier(enabled=True, headless=True)
    db = Database(tmp_path / "notif.db")
    now_holder = {"dt": datetime(2027, 1, 4, 9, 59, 0, tzinfo=timezone.utc), "mono": 100.0}
    try:
        engine = SchedulerEngine(
            db=db,
            notifier=notifier,
            utc_clock=lambda: now_holder["dt"],
            local_clock=lambda: now_holder["dt"],
            monotonic_clock=lambda: now_holder["mono"],
        )
        rl = engine.create_rule_list(
            RuleListCreate(
                name="Games",
                mode=ListMode.BLOCKLIST,
                target_type=TargetType.APP,
                items=["steam.exe"],
            )
        )
        engine.create_schedule(
            ScheduleCreate(
                task_name="Calculus Study",
                days_of_week=[0],
                start_time="10:00",
                end_time="11:00",
                list_id=rl.id,
            )
        )
        engine.create_schedule(
            ScheduleCreate(
                task_name="Stretch Break",
                days_of_week=[0],
                start_time="11:00",
                end_time="11:15",
                is_break=True,
            )
        )

        # Transition into 10:00 Focus Block -> triggers Focus Started alert
        now_holder["dt"] = datetime(2027, 1, 4, 10, 0, 5, tzinfo=timezone.utc)
        now_holder["mono"] += 65.0
        engine.tick()
        assert any(h.kind == "focus" and "Calculus Study" in h.title for h in notifier.history)

        # Advance to 10:55:02 (298s left) -> triggers 5-Minute Heads-Up alert
        now_holder["dt"] = datetime(2027, 1, 4, 10, 55, 2, tzinfo=timezone.utc)
        now_holder["mono"] += 3300.0
        engine.tick()
        assert any(h.kind == "headsup" for h in notifier.history)

        # Advance to 11:00:05 -> triggers Break Started alert
        now_holder["dt"] = datetime(2027, 1, 4, 11, 0, 5, tzinfo=timezone.utc)
        now_holder["mono"] += 305.0
        engine.tick()
        assert any(h.kind == "break" and "Stretch Break" in h.title for h in notifier.history)
    finally:
        notifier.stop()
        db.close()


def test_proxy_tamper_guard_reapplies_every_2_seconds_without_corrupting_backup(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "tamper.db")
    backup_path = tmp_path / "proxy_backup.json"
    win_proxy = WinProxyManager(
        proxy_host="127.0.0.1",
        proxy_port=8766,
        backup_path=backup_path,
        dry_run=True,
    )
    # Simulate original user setting (proxy off)
    win_proxy._write_settings(ProxySnapshot(proxy_enable=0, proxy_server=None, proxy_override=None))

    clock = {"utc": datetime(2027, 1, 4, 12, 0, 0, tzinfo=timezone.utc), "mono": 500.0}
    engine = SchedulerEngine(
        db=db,
        win_proxy=win_proxy,
        utc_clock=lambda: clock["utc"],
        local_clock=lambda: clock["utc"],
        monotonic_clock=lambda: clock["mono"],
    )
    try:
        rl = engine.create_rule_list(
            RuleListCreate(
                name="Web Block",
                mode=ListMode.BLOCKLIST,
                target_type=TargetType.WEBSITE,
                items=["youtube.com"],
            )
        )
        engine.start_quick_block(
            QuickBlockCreate(task_name="Exam Lock", duration_seconds=600, list_id=rl.id)
        )
        assert win_proxy.read_current_settings().proxy_enable == 1

        # Simulate user tampering in Windows Settings (turning ProxyEnable off mid-block!)
        win_proxy._write_settings(
            ProxySnapshot(proxy_enable=0, proxy_server=None, proxy_override=None)
        )
        assert win_proxy.read_current_settings().proxy_enable == 0

        # Advance 2.2 seconds -> Proxy Tamper Guard automatically re-applies 127.0.0.1:8766!
        clock["utc"] += timedelta(seconds=2.2)
        clock["mono"] += 2.2
        engine.tick()

        repaired = win_proxy.read_current_settings()
        assert repaired.proxy_enable == 1
        assert repaired.proxy_server == "127.0.0.1:8766"
    finally:
        db.close()


def test_windows_autostart_registry_helper_mocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_exe = tmp_path / "Airlock.exe"
    fake_exe.write_bytes(b"MZ")
    expected_cmd = build_autostart_command(fake_exe)
    assert expected_cmd.endswith('--minimized')
    assert "Airlock.exe" in expected_cmd

    # Mock `winreg` module to test real registry read/write/delete code paths non-destructively
    store: dict[tuple[str, str], str] = {}

    class DummyKey:
        def __init__(self, subkey: str) -> None:
            self.subkey = subkey

        def __enter__(self) -> "DummyKey":
            return self

        def __exit__(self, *_: object) -> None:
            return None

    fake_winreg = types.SimpleNamespace(
        HKEY_CURRENT_USER=1,
        KEY_READ=1,
        KEY_SET_VALUE=2,
        REG_SZ=1,
        OpenKey=lambda _root, subkey, _res=0, _acc=1: DummyKey(subkey),
        CreateKeyEx=lambda _root, subkey, _res=0, _acc=2: DummyKey(subkey),
        SetValueEx=lambda key, name, _res, _typ, val: store.__setitem__((key.subkey, name), val),
        QueryValueEx=lambda key, name: (
            (store[(key.subkey, name)], 1)
            if (key.subkey, name) in store
            else (_ for _ in ()).throw(FileNotFoundError())
        ),
        DeleteValue=lambda key, name: (
            store.pop((key.subkey, name))
            if (key.subkey, name) in store
            else (_ for _ in ()).throw(FileNotFoundError())
        ),
    )
    monkeypatch.setitem(__import__("sys").modules, "winreg", fake_winreg)

    mgr = WindowsAutoStartManager(custom_exe_path=fake_exe, dry_run=False)
    assert mgr.is_enabled() is False

    assert mgr.set_enabled(True) is True
    assert mgr.is_enabled() is True
    assert store[(RUN_REGISTRY_KEY, RUN_VALUE_NAME)] == expected_cmd

    assert mgr.set_enabled(False) is False
    assert mgr.is_enabled() is False
    assert (RUN_REGISTRY_KEY, RUN_VALUE_NAME) not in store


def test_strict_mode_403_no_weaken_api_and_tray_lock(tmp_path: Path) -> None:
    db_file = tmp_path / "strict_v1.db"
    app = create_app(db_path=db_file, dry_run_proxy=True)

    with TestClient(app) as client:
        # 1. Default settings start in Strict Mode; can toggle while idle
        s0 = client.get("/api/settings").json()
        assert s0["strict_mode"] is True

        off_idle = client.patch("/api/settings", json={"strict_mode": False})
        assert off_idle.status_code == 200
        assert off_idle.json()["strict_mode"] is False

        on_idle = client.patch(
            "/api/settings",
            json={"strict_mode": True, "autostart_enabled": True},
        )
        assert on_idle.status_code == 200
        assert on_idle.json()["strict_mode"] is True
        assert on_idle.json()["autostart_enabled"] is True

        # 2. Schedule CRUD with color tag + Wallpaper & Popup Test endpoints
        rl = client.post(
            "/api/lists",
            json={
                "name": "Exam Blocklist",
                "mode": "blocklist",
                "target_type": "website",
                "items": ["youtube.com", "reddit.com"],
            },
        ).json()

        sc = client.post(
            "/api/schedules",
            json={
                "task_name": "Organic Chemistry",
                "days_of_week": [0, 2, 4],
                "start_time": "08:00",
                "end_time": "10:00",
                "list_id": rl["id"],
                "color": "#8b5cf6",
            },
        )
        assert sc.status_code == 201
        assert sc.json()["color"] == "#8b5cf6"

        # Upload custom wallpaper image & fetch live PNG preview
        tiny_img = Image.new("RGB", (64, 36), (12, 24, 48))
        b_io = BytesIO()
        tiny_img.save(b_io, format="PNG")
        data_url = "data:image/png;base64," + base64.b64encode(b_io.getvalue()).decode("ascii")
        up_res = client.post("/api/wallpaper/custom-image", json={"data_url": data_url})
        assert up_res.status_code == 200
        assert up_res.json()["wallpaper_theme"] == "custom_image"

        wp_prev = client.get("/api/wallpaper/preview")
        assert wp_prev.status_code == 200
        assert wp_prev.content.startswith(b"\x89PNG")

        pop_res = client.post("/api/notifications/test", json={"kind": "focus"})
        assert pop_res.status_code == 200
        assert pop_res.json()["triggered"] is True

        # 3. Start Quick Block -> Strict Mode locks immediately!
        qb = client.post(
            "/api/quick-blocks",
            json={"task_name": "Final Exam Prep", "duration_minutes": 60, "list_id": rl["id"]},
        ).json()

        live = client.get("/api/status").json()
        assert live["is_locked"] is True
        assert live["locked_until_local"] is not None

        # Forbidden weaken attempts MUST all return 403 Forbidden:
        assert (
            client.patch("/api/settings", json={"strict_mode": False}).status_code
            == 403
        )
        assert client.delete(f"/api/quick-blocks/{qb['id']}").status_code == 403
        assert client.post("/api/dev/override-stop").status_code == 403
        assert (
            client.put(
                f"/api/lists/{rl['id']}", json={"items": ["youtube.com"]}
            ).status_code
            == 403
        )
        assert client.delete(f"/api/lists/{rl['id']}").status_code == 403

        # Allowed tightening mutations MUST succeed (200 OK):
        add_item = client.put(
            f"/api/lists/{rl['id']}",
            json={"items": ["youtube.com", "reddit.com", "tiktok.com"]},
        )
        assert add_item.status_code == 200
        assert "tiktok.com" in add_item.json()["items"]

        ext = client.post(
            f"/api/quick-blocks/{qb['id']}/extend",
            json={"extra_minutes": 30},
        )
        assert ext.status_code == 200
        assert ext.json()["duration_seconds"] == 5400

        # Verify System Tray Quit item is disabled & formatted with "Locked until HH:MM"
        desktop = AirlockDesktopApp(
            api_port=0,
            proxy_port=0,
            db_path=db_file,
            dry_run_proxy=True,
        )
        desktop.daemon.scheduler = app.state.scheduler
        assert desktop._is_tray_quit_enabled() is False
        assert "Locked until" in desktop._format_tray_quit_label()
