"""Tests for SQLite WAL concurrency, rule engine combinations, schedules, quick blocks, and No-Weaken locks."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from airlock.core.db import Database
from airlock.core.models import (
    ListMode,
    QuickBlockCreate,
    RuleListCreate,
    RuleListUpdate,
    ScheduleCreate,
    ScheduleUpdate,
    TargetType,
)
from airlock.core.scheduler import (
    LockViolationError,
    SchedulerEngine,
    evaluate_schedule_window,
)
from airlock.core.web_blocker import WebBlockerProxy, evaluate_website_rules
from airlock.core.win_proxy import (
    ProxySnapshot,
    WinProxyManager,
    generate_restore_network_bat,
)


class FakeClock:
    def __init__(self, start_local: datetime) -> None:
        self.now_local = start_local
        self.now_utc = start_local.astimezone(timezone.utc)
        self.mono = 1000.0

    def advance(
        self,
        *,
        seconds: float = 0.0,
        utc_drift_seconds: float = 0.0,
        mono_seconds: float | None = None,
    ) -> None:
        self.now_local += timedelta(seconds=seconds + utc_drift_seconds)
        self.now_utc += timedelta(seconds=seconds + utc_drift_seconds)
        self.mono += seconds if mono_seconds is None else mono_seconds


def test_sqlite_wal_mode_and_concurrent_thread_safety(tmp_path: Path) -> None:
    db = Database(tmp_path / "concurrent.db")
    try:
        assert db.get_journal_mode() == "wal"
        assert db.get_foreign_keys_enabled() is True

        errors: list[Exception] = []

        def worker(worker_id: int) -> None:
            try:
                for i in range(20):
                    created = db.create_rule_list(
                        RuleListCreate(
                            name=f"list-{worker_id}-{i}",
                            mode=ListMode.BLOCKLIST,
                            target_type=TargetType.WEBSITE,
                            items=[f"site{worker_id}-{i}.com"],
                        )
                    )
                    _ = db.list_rule_lists()
                    db.update_rule_list(
                        created.id,
                        RuleListUpdate(items=[f"site{worker_id}-{i}.com", "extra.com"]),
                    )
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = [pool.submit(worker, w) for w in range(10)]
            for f in futures:
                f.result()

        assert errors == []
        assert len(db.list_rule_lists()) == 200
    finally:
        db.close()


def test_rule_combination_blocklists_whitelists_and_localhost(tmp_path: Path) -> None:
    db = Database(tmp_path / "rules.db")
    proxy = WebBlockerProxy(port=0)
    win_proxy = WinProxyManager(backup_path=tmp_path / "backup.json", dry_run=True)
    clock = FakeClock(datetime(2027, 1, 4, 10, 0, 0, tzinfo=timezone.utc))  # Monday = 0
    sched_engine = SchedulerEngine(
        db=db,
        web_blocker=proxy,
        win_proxy=win_proxy,
        dev_mode_override=True,
        utc_clock=lambda: clock.now_utc,
        local_clock=lambda: clock.now_local,
        monotonic_clock=lambda: clock.mono,
    )
    try:
        bl1 = sched_engine.create_rule_list(
            RuleListCreate(
                name="Social",
                mode=ListMode.BLOCKLIST,
                target_type=TargetType.WEBSITE,
                items=["youtube.com", "reddit.com"],
            )
        )
        bl2 = sched_engine.create_rule_list(
            RuleListCreate(
                name="News",
                mode=ListMode.BLOCKLIST,
                target_type=TargetType.WEBSITE,
                items=["cnn.com"],
            )
        )

        # Overlapping schedules enforcing two blocklists => union blocked
        sched_engine.create_schedule(
            ScheduleCreate(
                task_name="Morning Focus A",
                days_of_week=[0],
                start_time="09:00",
                end_time="12:00",
                list_ids=[bl1.id],
            )
        )
        sched_engine.create_schedule(
            ScheduleCreate(
                task_name="Morning Focus B",
                days_of_week=[0],
                start_time="09:30",
                end_time="11:30",
                list_ids=[bl2.id],
            )
        )
        # Overlapping scheduled break does NOT weaken active blocking schedules
        sched_engine.create_schedule(
            ScheduleCreate(
                task_name="Coffee Break Label",
                days_of_week=[0],
                start_time="09:45",
                end_time="10:15",
                is_break=True,
            )
        )

        status = sched_engine.tick()
        assert status.blocking_active is True
        assert status.proxy_enabled is True
        assert status.active_break == "Coffee Break Label"
        assert proxy.evaluate_domain("www.youtube.com").allowed is False
        assert proxy.evaluate_domain("cnn.com").allowed is False
        assert proxy.evaluate_domain("docs.python.org").allowed is True

        # Now add a Whitelist Quick Block => ONLY whitelisted sites (minus blocklisted) pass
        wl = sched_engine.create_rule_list(
            RuleListCreate(
                name="Docs & Reddit Sub",
                mode=ListMode.WHITELIST,
                target_type=TargetType.WEBSITE,
                items=["docs.python.org", "reddit.com"],
            )
        )
        sched_engine.start_quick_block(
            QuickBlockCreate(task_name="Ultra Focus", duration_seconds=600, list_id=wl.id)
        )

        assert proxy.evaluate_domain("docs.python.org").allowed is True
        # reddit.com is in whitelist, BUT blocked by active Social blocklist!
        assert proxy.evaluate_domain("reddit.com").allowed is False
        assert proxy.evaluate_domain("github.com").allowed is False
        # Loopback ALWAYS allowed even under strict whitelist!
        assert proxy.evaluate_domain("localhost").allowed is True
        assert proxy.evaluate_domain("127.0.0.1").allowed is True
        assert proxy.evaluate_domain("::1").allowed is True
    finally:
        db.close()


def test_midnight_wraparound_schedule_evaluation(tmp_path: Path) -> None:
    db = Database(tmp_path / "midnight.db")
    try:
        rl = db.create_rule_list(
            RuleListCreate(
                name="Night Sleep",
                mode=ListMode.BLOCKLIST,
                target_type=TargetType.WEBSITE,
                items=["youtube.com"],
            )
        )
        # Friday (weekday=4) and Sunday (weekday=6), 23:00 -> 02:00
        sched = db.create_schedule(
            ScheduleCreate(
                task_name="Sleep Wind-down",
                days_of_week=[4, 6],
                start_time="23:00",
                end_time="02:00",
                list_id=rl.id,
            )
        )

        # Friday 22:59 -> inactive
        active, _ = evaluate_schedule_window(
            sched, datetime(2027, 1, 1, 22, 59, 0, tzinfo=timezone.utc)
        )
        assert active is False

        # Friday 23:30 -> active (2h30m remaining = 9000s)
        active, rem = evaluate_schedule_window(
            sched, datetime(2027, 1, 1, 23, 30, 0, tzinfo=timezone.utc)
        )
        assert active is True
        assert rem == pytest.approx(9000.0)

        # Saturday 01:15 (spillover from Friday!) -> active (45m remaining = 2700s)
        active, rem = evaluate_schedule_window(
            sched, datetime(2027, 1, 2, 1, 15, 0, tzinfo=timezone.utc)
        )
        assert active is True
        assert rem == pytest.approx(2700.0)

        # Saturday 02:00 -> inactive (end boundary)
        active, _ = evaluate_schedule_window(
            sched, datetime(2027, 1, 2, 2, 0, 0, tzinfo=timezone.utc)
        )
        assert active is False

        # Sunday 01:00 (Saturday was NOT scheduled) -> inactive
        active, _ = evaluate_schedule_window(
            sched, datetime(2027, 1, 3, 1, 0, 0, tzinfo=timezone.utc)
        )
        assert active is False

        # Monday 01:00 (spillover from Sunday weekday=6 -> weekday=0!) -> active
        active, rem = evaluate_schedule_window(
            sched, datetime(2027, 1, 4, 1, 0, 0, tzinfo=timezone.utc)
        )
        assert active is True
        assert rem == pytest.approx(3600.0)
    finally:
        db.close()


def test_quick_block_dual_clock_sleep_and_clock_drift_expiration(tmp_path: Path) -> None:
    db = Database(tmp_path / "quickblock.db")
    win_proxy = WinProxyManager(backup_path=tmp_path / "proxy_backup.json", dry_run=True)
    # Pre-seed an existing corporate proxy to verify full restore after expiration
    win_proxy._write_settings(
        ProxySnapshot(proxy_enable=1, proxy_server="10.10.0.5:8080", proxy_override="<local>")
    )
    clock = FakeClock(datetime(2027, 1, 5, 14, 0, 0, tzinfo=timezone.utc))
    engine = SchedulerEngine(
        db=db,
        win_proxy=win_proxy,
        dev_mode_override=False,
        utc_clock=lambda: clock.now_utc,
        local_clock=lambda: clock.now_local,
        monotonic_clock=lambda: clock.mono,
    )
    try:
        rl = engine.create_rule_list(
            RuleListCreate(
                name="Temp Block",
                mode=ListMode.BLOCKLIST,
                target_type=TargetType.WEBSITE,
                items=["x.com"],
            )
        )

        # Case 1: Hibernate/Sleep where UTC jumps 600s forward while monotonic clock froze (only +1s)
        qb1 = engine.start_quick_block(
            QuickBlockCreate(task_name="Hibernate Test", duration_seconds=300, list_id=rl.id)
        )
        assert qb1.active is True
        assert win_proxy.is_enabled is True
        assert win_proxy.read_current_settings().proxy_server == win_proxy.proxy_address

        clock.advance(seconds=1.0, utc_drift_seconds=600.0, mono_seconds=1.0)
        st = engine.tick()
        assert st.blocking_active is False
        assert win_proxy.is_enabled is False
        # Verified original corporate proxy restored!
        restored = win_proxy.read_current_settings()
        assert restored.proxy_enable == 1
        assert restored.proxy_server == "10.10.0.5:8080"

        # Case 2: User/NTP shifts wall clock BACKWARD by 1 hour, monotonic still expires after 120s
        qb2 = engine.start_quick_block(
            QuickBlockCreate(task_name="Clock Drift Test", duration_seconds=120, list_id=rl.id)
        )
        assert qb2.active is True
        clock.advance(seconds=125.0, utc_drift_seconds=-3600.0, mono_seconds=125.0)
        st2 = engine.tick()
        assert st2.blocking_active is False
    finally:
        db.close()


def test_win_proxy_crash_recovery_and_restore_bat(tmp_path: Path) -> None:
    backup_file = tmp_path / "proxy_backup.json"
    bat_file = tmp_path / "restore_network.bat"
    generated = generate_restore_network_bat(bat_file)
    assert generated.exists()
    bat_text = generated.read_text(encoding="utf-8")
    assert "ProxyEnable" in bat_text and "/d 0" in bat_text

    mgr = WinProxyManager(
        proxy_host="127.0.0.1",
        proxy_port=8766,
        backup_path=backup_file,
        dry_run=True,
    )
    mgr.enable()
    assert mgr.read_current_settings().proxy_enable == 1

    # Simulate power loss: instantiate a fresh manager while registry still points to 127.0.0.1:8766
    crashed_mgr = WinProxyManager(
        proxy_host="127.0.0.1",
        proxy_port=8766,
        backup_path=backup_file,
        dry_run=True,
    )
    crashed_mgr._write_settings(
        ProxySnapshot(proxy_enable=1, proxy_server="127.0.0.1:8766", proxy_override="<local>")
    )
    recovered = crashed_mgr.recover_if_stale_on_startup()
    assert recovered is True
    assert crashed_mgr.read_current_settings().proxy_enable == 0


def test_no_weaken_enforcement_when_dev_mode_false(tmp_path: Path) -> None:
    db = Database(tmp_path / "noweaken.db")
    clock = FakeClock(datetime(2027, 1, 4, 10, 0, 0, tzinfo=timezone.utc))  # Monday 10:00
    engine = SchedulerEngine(
        db=db,
        dev_mode_override=False,
        utc_clock=lambda: clock.now_utc,
        local_clock=lambda: clock.now_local,
        monotonic_clock=lambda: clock.mono,
    )
    try:
        bl = engine.create_rule_list(
            RuleListCreate(
                name="Strict Blocklist",
                mode=ListMode.BLOCKLIST,
                target_type=TargetType.WEBSITE,
                items=["youtube.com", "reddit.com"],
            )
        )
        wl = engine.create_rule_list(
            RuleListCreate(
                name="Strict Whitelist",
                mode=ListMode.WHITELIST,
                target_type=TargetType.WEBSITE,
                items=["docs.python.org", "github.com"],
            )
        )

        sched = engine.create_schedule(
            ScheduleCreate(
                task_name="Locked Work Window",
                days_of_week=[0],
                start_time="09:00",
                end_time="17:00",
                list_id=bl.id,
            )
        )
        qb = engine.start_quick_block(
            QuickBlockCreate(task_name="Locked Sprint", duration_seconds=900, list_id=wl.id)
        )

        status = engine.get_status()
        assert status.is_locked is True

        # 1. Stopping quick block or Dev Override Stop MUST fail
        with pytest.raises(LockViolationError):
            engine.stop_quick_block(qb.id)
        with pytest.raises(LockViolationError):
            engine.dev_override_stop()

        # 2. Removing an item from active blocklist MUST fail, but ADDING an item SUCCEEDS (tightening)
        with pytest.raises(LockViolationError):
            engine.update_rule_list(bl.id, RuleListUpdate(items=["youtube.com"]))
        tightened_bl = engine.update_rule_list(
            bl.id, RuleListUpdate(items=["youtube.com", "reddit.com", "tiktok.com"])
        )
        assert "tiktok.com" in tightened_bl.items

        # 3. Adding an item to active whitelist MUST fail, but REMOVING an item SUCCEEDS (tightening)
        with pytest.raises(LockViolationError):
            engine.update_rule_list(
                wl.id,
                RuleListUpdate(items=["docs.python.org", "github.com", "youtube.com"]),
            )
        tightened_wl = engine.update_rule_list(
            wl.id, RuleListUpdate(items=["docs.python.org"])
        )
        assert tightened_wl.items == ["docs.python.org"]

        # 4. Flipping mode or deleting active lists MUST fail
        with pytest.raises(LockViolationError):
            engine.update_rule_list(bl.id, RuleListUpdate(mode=ListMode.WHITELIST))
        with pytest.raises(LockViolationError):
            engine.delete_rule_list(bl.id)

        # 5. Disabling, deleting, shortening, or converting active schedule to break MUST fail
        with pytest.raises(LockViolationError):
            engine.update_schedule(sched.id, ScheduleUpdate(enabled=False))
        with pytest.raises(LockViolationError):
            engine.update_schedule(sched.id, ScheduleUpdate(is_break=True))
        with pytest.raises(LockViolationError):
            engine.update_schedule(sched.id, ScheduleUpdate(end_time="11:00"))
        with pytest.raises(LockViolationError):
            engine.delete_schedule(sched.id)
    finally:
        db.close()
