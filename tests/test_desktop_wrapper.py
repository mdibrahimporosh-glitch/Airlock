"""Unit and integration tests for the native desktop wrapper, icons, single-instance guard, and PyInstaller paths."""

from __future__ import annotations

import os
from pathlib import Path
import sys

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from airlock import config
from airlock.api.server import create_app
from airlock.core.app_blocker import PROTECTED_SYSTEM_PROCESSES, evaluate_process_action
from airlock.core.db import Database
from airlock.core.models import ListMode, QuickBlockCreate, RuleListCreate, TargetType
from airlock.core.scheduler import SchedulerEngine
from airlock.core.web_blocker import ActiveListRule
from airlock.desktop_app import AirlockDesktopApp, SingleInstanceGuard
from airlock.icon_assets import ensure_icon_assets


def test_icon_assets_and_favicon_served_without_404(tmp_path: Path) -> None:
    ico_path, png_path = ensure_icon_assets(tmp_path / "assets")
    assert ico_path.exists() and ico_path.stat().st_size > 100
    assert png_path.exists() and png_path.stat().st_size > 100

    with Image.open(png_path) as png_img:
        assert png_img.size == (256, 256)

    # Also ensure repo's primary assets/airlock.ico is served at /favicon.ico with 200 OK
    ensure_icon_assets()
    app = create_app(db_path=tmp_path / "fav.db", dry_run_proxy=True)
    with TestClient(app) as client:
        resp = client.get("/favicon.ico")
        assert resp.status_code == 200
        assert "icon" in resp.headers.get("content-type", "")


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 Named Mutex test")
def test_single_instance_win32_mutex_guard() -> None:
    mutex_name = f"Local\\AirlockTestMutex_{os.getpid()}"
    g1 = SingleInstanceGuard(mutex_name=mutex_name)
    g2 = SingleInstanceGuard(mutex_name=mutex_name)
    try:
        assert g1.acquire() is True
        assert g1.already_running is False

        assert g2.acquire() is False
        assert g2.already_running is True
    finally:
        g2.release()
        g1.release()

    # Once released, acquiring again must succeed
    g3 = SingleInstanceGuard(mutex_name=mutex_name)
    try:
        assert g3.acquire() is True
    finally:
        g3.release()


def test_desktop_focus_ipc_endpoint(tmp_path: Path) -> None:
    called = {"count": 0}

    def fake_focus() -> bool:
        called["count"] += 1
        return True

    app = create_app(
        db_path=tmp_path / "focus.db",
        dry_run_proxy=True,
        desktop_focus_callback=fake_focus,
    )
    with TestClient(app) as client:
        res = client.post("/api/desktop/focus")
        assert res.status_code == 200
        assert res.json() == {"focused": True}
        assert called["count"] == 1


def test_tray_quit_respects_dev_mode_and_strict_lock(tmp_path: Path) -> None:
    db = Database(tmp_path / "tray_lock.db")
    try:
        strict_sched = SchedulerEngine(db=db, dev_mode_override=False)
        rl = strict_sched.create_rule_list(
            RuleListCreate(
                name="Focus",
                mode=ListMode.BLOCKLIST,
                target_type=TargetType.WEBSITE,
                items=["youtube.com"],
            )
        )

        desktop = AirlockDesktopApp(
            api_port=0,
            proxy_port=0,
            db_path=tmp_path / "tray_lock.db",
            dry_run_proxy=True,
        )
        desktop.daemon.scheduler = strict_sched

        # Idle in strict mode -> Quit permitted
        allowed_idle, _ = desktop.can_quit_now()
        assert allowed_idle is True

        # Active block in strict mode (DEV_MODE=False) -> Quit BLOCKED!
        strict_sched.start_quick_block(
            QuickBlockCreate(task_name="Locked Session", duration_seconds=600, list_id=rl.id)
        )
        allowed_locked, reason = desktop.can_quit_now()
        assert allowed_locked is False
        assert "DEV_MODE=False" in reason

        # In DEV_MODE=True -> Quit permitted even while block is active
        dev_sched = SchedulerEngine(db=db, dev_mode_override=True)
        desktop.daemon.scheduler = dev_sched
        allowed_dev, _ = desktop.can_quit_now()
        assert allowed_dev is True
    finally:
        db.close()


def test_webview2_and_airlock_exe_protected_in_strict_app_whitelist() -> None:
    assert "airlock.exe" in PROTECTED_SYSTEM_PROCESSES
    assert "msedgewebview2.exe" in PROTECTED_SYSTEM_PROCESSES

    strict_whitelist = [
        ActiveListRule(
            source_type="quick_block",
            source_id=1,
            task_name="Strict Coding",
            list_id=1,
            list_name="Only Editor",
            mode=ListMode.WHITELIST,
            target_type=TargetType.APP,
            items=("code.exe",),
            remaining_seconds=600.0,
        )
    ]
    assert (
        evaluate_process_action(
            pid=9123,
            name="msedgewebview2.exe",
            exe_path=r"C:\Program Files (x86)\Microsoft\EdgeWebView\Application\130.0\msedgewebview2.exe",
            rules=strict_whitelist,
            protected_pids={100},
        ).allowed
        is True
    )
    assert (
        evaluate_process_action(
            pid=9124,
            name="Airlock.exe",
            exe_path=r"C:\Airlock\dist\Airlock\Airlock.exe",
            rules=strict_whitelist,
            protected_pids={100},
        ).allowed
        is True
    )


def test_pyinstaller_meipass_and_writable_runtime_dir_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_dist = tmp_path / "dist" / "Airlock"
    fake_internal = fake_dist / "_internal"
    fake_internal.mkdir(parents=True)
    fake_exe = fake_dist / "Airlock.exe"
    fake_exe.write_bytes(b"MZ")

    monkeypatch.delenv("AIRLOCK_DATA_ROOT", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_internal), raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe), raising=False)

    assert config.resolve_resource_dir() == fake_internal.resolve()
    assert config.resolve_runtime_base_dir() == fake_dist.resolve()

    # Simulate read-only Program Files directory -> falls back to %LOCALAPPDATA%\Airlock
    fake_localappdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_localappdata))
    monkeypatch.setattr(config, "_is_dir_writable", lambda _p: False)
    assert config.resolve_runtime_base_dir() == (fake_localappdata / "Airlock").resolve()
