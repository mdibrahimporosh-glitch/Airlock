"""1-second schedule & quick-block evaluation engine with Exam-Safe Strict Mode, Proxy Tamper Guard, Wallpaper sync, and Popup Alerts."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import threading
import time
from typing import Callable, Optional

from airlock import config
from airlock.core.app_blocker import AppBlocker
from airlock.core.autostart import WindowsAutoStartManager
from airlock.core.db import Database
from airlock.core.models import (
    ActiveRuleSummary,
    AppSettings,
    AppSettingsUpdate,
    ListMode,
    LiveStatus,
    QuickBlock,
    QuickBlockCreate,
    QuickBlockExtend,
    RuleList,
    RuleListCreate,
    RuleListUpdate,
    Schedule,
    ScheduleCreate,
    ScheduleUpdate,
    TargetType,
    format_dt_12h,
    format_hhmm_12h,
    normalize_list_items,
)
from airlock.core.notifier import PopupNotifier
from airlock.core.wallpaper_engine import WallpaperEngine
from airlock.core.web_blocker import ActiveListRule, WebBlockerProxy
from airlock.core.win_proxy import WinProxyManager

logger = logging.getLogger("airlock.scheduler")


class LockViolationError(PermissionError):
    """Raised when an API mutation attempts to weaken an active block in Strict Mode (`403 Forbidden`)."""


@dataclass
class _QuickBlockTracker:
    qb_id: int
    last_mono: float
    elapsed_mono: float
    last_checkpoint_mono: float


def _hhmm_to_seconds(hhmm: str) -> int:
    h_str, m_str = hhmm.split(":", 1)
    return int(h_str) * 3600 + int(m_str) * 60


def _schedule_duration_seconds(schedule: Schedule) -> int:
    s = _hhmm_to_seconds(schedule.start_time)
    e = _hhmm_to_seconds(schedule.end_time)
    if s < e:
        return e - s
    return (86400 - s) + e


def _format_minutes_brief(seconds: float) -> str:
    mins = max(1, int(round(seconds / 60.0)))
    hrs, rem_m = divmod(mins, 60)
    days, rem_h = divmod(hrs, 24)
    if days > 0 and rem_h > 0:
        return f"{days}d {rem_h}h"
    if days > 0:
        return f"{days}d"
    if hrs > 0 and rem_m > 0:
        return f"{hrs}h {rem_m}m"
    if hrs > 0:
        return f"{hrs}h"
    return f"{mins}m"


def evaluate_schedule_window(
    schedule: Schedule, now_local: datetime
) -> tuple[bool, Optional[float]]:
    """Evaluate if `schedule` is active at `now_local`, supporting midnight wrap-around."""
    if not schedule.enabled:
        return False, None

    start_sec = _hhmm_to_seconds(schedule.start_time)
    end_sec = _hhmm_to_seconds(schedule.end_time)
    now_sec = (
        now_local.hour * 3600
        + now_local.minute * 60
        + now_local.second
        + now_local.microsecond / 1_000_000.0
    )
    today = now_local.weekday()
    days = set(schedule.days_of_week)

    if start_sec < end_sec:
        if today in days and start_sec <= now_sec < end_sec:
            return True, max(0.0, float(end_sec) - now_sec)
        return False, None

    # Cross-midnight wrap-around (start_sec > end_sec, e.g., 23:00 -> 02:00)
    if now_sec >= start_sec and today in days:
        return True, max(0.0, (86400.0 - now_sec) + float(end_sec))

    yesterday = (today - 1) % 7
    if now_sec < end_sec and yesterday in days:
        return True, max(0.0, float(end_sec) - now_sec)

    return False, None


class SchedulerEngine:
    """Central policy coordinator, timer evaluator, wallpaper/notifier orchestrator, and Strict Mode guard."""

    def __init__(
        self,
        *,
        db: Database,
        web_blocker: Optional[WebBlockerProxy] = None,
        app_blocker: Optional[AppBlocker] = None,
        win_proxy: Optional[WinProxyManager] = None,
        wallpaper_engine: Optional[WallpaperEngine] = None,
        notifier: Optional[PopupNotifier] = None,
        autostart_manager: Optional[WindowsAutoStartManager] = None,
        tick_interval_sec: float = config.SCHEDULER_TICK_INTERVAL_SEC,
        dev_mode_override: Optional[bool] = None,
        utc_clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        local_clock: Callable[[], datetime] = lambda: datetime.now().astimezone(),
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.db = db
        self.web_blocker = web_blocker
        self.app_blocker = app_blocker
        self.win_proxy = win_proxy
        self.wallpaper_engine = wallpaper_engine
        self.notifier = notifier
        self.autostart_manager = autostart_manager
        self.tick_interval_sec = tick_interval_sec
        self._dev_mode_override = dev_mode_override
        self._utc_clock = utc_clock
        self._local_clock = local_clock
        self._monotonic_clock = monotonic_clock

        self._lock = threading.RLock()
        self._trackers: dict[int, _QuickBlockTracker] = {}
        self._latest_status: Optional[LiveStatus] = None
        self._latest_rules: tuple[ActiveListRule, ...] = ()

        self._last_tamper_check_mono: float = -999.0
        self._prev_wallpaper_sig: Optional[tuple[object, ...]] = None
        self._initialized_transitions: bool = False
        self._prev_active_schedule_ids: set[int] = set()
        self._headsup_sent: set[str] = set()

        self._task: Optional[asyncio.Task[None]] = None
        self._stop_event: Optional[asyncio.Event] = None

        # Sync notifier enabled flag from saved settings
        settings = self.db.get_settings()
        if self.notifier is not None:
            self.notifier.enabled = settings.alerts_enabled

        # Perform initial synchronous evaluation (triggers startup wallpaper sync if configured)
        self.tick()

    def get_settings(self) -> AppSettings:
        with self._lock:
            saved = self.db.get_settings()
            if self.autostart_manager is not None:
                reg_enabled = self.autostart_manager.is_enabled()
                if reg_enabled != saved.autostart_enabled:
                    saved = saved.model_copy(update={"autostart_enabled": reg_enabled})
            if self._dev_mode_override is not None:
                saved = saved.model_copy(
                    update={"strict_mode": not bool(self._dev_mode_override)}
                )
            return saved

    @property
    def strict_mode(self) -> bool:
        if self._dev_mode_override is not None:
            return not bool(self._dev_mode_override)
        return self.db.get_settings().strict_mode

    @property
    def dev_mode(self) -> bool:
        return not self.strict_mode

    def _find_next_upcoming_task_today(
        self, schedules: list[Schedule], now_local: datetime
    ) -> Optional[str]:
        today = now_local.weekday()
        now_sec = now_local.hour * 3600 + now_local.minute * 60 + now_local.second
        best: Optional[tuple[int, str]] = None
        for s in schedules:
            if not s.enabled or s.is_break or today not in s.days_of_week:
                continue
            st = _hhmm_to_seconds(s.start_time)
            if st > now_sec:
                if best is None or st < best[0]:
                    best = (st, s.task_name)
        return best[1] if best else None

    def refresh_wallpaper(self, *, force_apply_os: Optional[bool] = None) -> Optional[Path]:
        """Render the current routine wallpaper PNG and optionally apply to Windows desktop."""
        if self.wallpaper_engine is None:
            return None
        with self._lock:
            settings = self.db.get_settings()
            lists_by_id = {rl.id: rl for rl in self.db.list_rule_lists()}
            schedules = self.db.list_schedules()
            live_qbs = (
                self._latest_status.active_quick_blocks
                if self._latest_status is not None
                else self.db.list_active_quick_blocks()
            )
            should_apply = (
                force_apply_os if force_apply_os is not None else settings.wallpaper_enabled
            )
            try:
                return self.wallpaper_engine.render_and_maybe_apply(
                    schedules=schedules,
                    lists_by_id=lists_by_id,
                    active_quick_blocks=live_qbs,
                    now_local=self._local_clock(),
                    theme=settings.wallpaper_theme,
                    custom_image_path=settings.wallpaper_custom_image,
                    glass_opacity=settings.wallpaper_glass_opacity,
                    panel_position=settings.wallpaper_panel_position,
                    apply_os=should_apply,
                )
            except Exception as exc:
                logger.warning("Wallpaper refresh failed: %s", exc)
                return None

    def tick(self) -> LiveStatus:
        """Evaluate all schedules & quick blocks, run 2s Proxy Tamper Guard, fire alerts & wallpaper sync."""
        with self._lock:
            now_utc = self._utc_clock()
            now_local = self._local_clock()
            now_mono = self._monotonic_clock()

            settings = self.db.get_settings()
            lists_by_id: dict[int, RuleList] = {
                rl.id: rl for rl in self.db.list_rule_lists()
            }
            all_schedules = self.db.list_schedules()

            active_rules: list[ActiveListRule] = []
            rule_summaries: list[ActiveRuleSummary] = []
            current_tasks: list[str] = []
            active_break: Optional[str] = None
            active_schedule_ids: list[int] = []
            remaining_candidates: list[float] = []

            newly_activated_schedules: list[tuple[Schedule, Optional[float]]] = []

            # 1. Evaluate Weekly Schedules
            for sched in all_schedules:
                is_active, sched_rem = evaluate_schedule_window(sched, now_local)
                if not is_active:
                    continue

                active_schedule_ids.append(sched.id)
                if (
                    self._initialized_transitions
                    and sched.id not in self._prev_active_schedule_ids
                ):
                    newly_activated_schedules.append((sched, sched_rem))

                # 5-Minute Heads-Up alert check for active schedules/breaks > 5.5 minutes total
                if (
                    self.notifier is not None
                    and sched_rem is not None
                    and 285.0 <= sched_rem <= 300.5
                    and _schedule_duration_seconds(sched) >= 330
                ):
                    h_key = f"sched:{sched.id}:{now_local.date().isoformat()}"
                    if h_key not in self._headsup_sent:
                        self._headsup_sent.add(h_key)
                        self.notifier.notify_five_minute_headsup(
                            task_name=sched.task_name,
                            is_break=sched.is_break,
                            session_key=h_key,
                        )

                if sched.is_break:
                    if active_break is None:
                        active_break = sched.task_name
                    continue

                if sched.task_name not in current_tasks:
                    current_tasks.append(sched.task_name)
                if sched_rem is not None:
                    remaining_candidates.append(sched_rem)

                for lid in sched.list_ids:
                    rl = lists_by_id.get(lid)
                    if rl is None:
                        continue
                    compiled = ActiveListRule(
                        source_type="schedule",
                        source_id=sched.id,
                        task_name=sched.task_name,
                        list_id=rl.id,
                        list_name=rl.name,
                        mode=rl.mode,
                        target_type=rl.target_type,
                        items=tuple(rl.items),
                        remaining_seconds=sched_rem,
                    )
                    active_rules.append(compiled)
                    rule_summaries.append(
                        ActiveRuleSummary(
                            source_type="schedule",
                            source_id=sched.id,
                            task_name=sched.task_name,
                            list_id=rl.id,
                            list_name=rl.name,
                            mode=rl.mode,
                            target_type=rl.target_type,
                            item_count=len(rl.items),
                            remaining_seconds=sched_rem,
                        )
                    )

            # 2. Evaluate Quick Timed Blocks (Dual UTC + Monotonic tracking)
            db_active_qbs = self.db.list_active_quick_blocks()
            seen_qb_ids: set[int] = set()
            live_qbs: list[QuickBlock] = []

            for qb in db_active_qbs:
                seen_qb_ids.add(qb.id)
                tracker = self._trackers.get(qb.id)
                if tracker is None:
                    tracker = _QuickBlockTracker(
                        qb_id=qb.id,
                        last_mono=now_mono,
                        elapsed_mono=qb.elapsed_seconds,
                        last_checkpoint_mono=now_mono,
                    )
                    self._trackers[qb.id] = tracker
                else:
                    dt_mono = max(0.0, now_mono - tracker.last_mono)
                    tracker.elapsed_mono += dt_mono
                    tracker.last_mono = now_mono

                ends_dt = datetime.fromisoformat(qb.ends_at_utc)
                if ends_dt.tzinfo is None:
                    ends_dt = ends_dt.replace(tzinfo=timezone.utc)
                utc_rem = (ends_dt - now_utc).total_seconds()
                mono_rem = float(qb.duration_seconds) - tracker.elapsed_mono
                rem = max(0.0, min(utc_rem, mono_rem))

                if rem <= 0.0:
                    self.db.update_quick_block_progress(
                        qb.id,
                        elapsed_seconds=float(qb.duration_seconds),
                        active=False,
                    )
                    self._trackers.pop(qb.id, None)
                    logger.info("Quick block #%s (%s) expired cleanly.", qb.id, qb.task_name)
                    continue

                if (
                    now_mono - tracker.last_checkpoint_mono
                    >= config.QUICK_BLOCK_CHECKPOINT_INTERVAL_SEC
                ):
                    self.db.update_quick_block_progress(
                        qb.id, elapsed_seconds=tracker.elapsed_mono, active=True
                    )
                    tracker.last_checkpoint_mono = now_mono

                # 5-Minute Heads-Up alert check for Quick Blocks > 5.5 minutes total
                if (
                    self.notifier is not None
                    and 285.0 <= rem <= 300.5
                    and qb.duration_seconds >= 330
                ):
                    h_key = f"qb:{qb.id}"
                    if h_key not in self._headsup_sent:
                        self._headsup_sent.add(h_key)
                        self.notifier.notify_five_minute_headsup(
                            task_name=qb.task_name,
                            is_break=False,
                            session_key=h_key,
                        )

                hydrated_qb = qb.model_copy(
                    update={
                        "elapsed_seconds": round(tracker.elapsed_mono, 2),
                        "remaining_seconds": round(rem, 2),
                    }
                )
                live_qbs.append(hydrated_qb)
                if qb.task_name not in current_tasks:
                    current_tasks.append(qb.task_name)
                remaining_candidates.append(rem)

                for lid in qb.list_ids:
                    rl = lists_by_id.get(lid)
                    if rl is None:
                        continue
                    compiled = ActiveListRule(
                        source_type="quick_block",
                        source_id=qb.id,
                        task_name=qb.task_name,
                        list_id=rl.id,
                        list_name=rl.name,
                        mode=rl.mode,
                        target_type=rl.target_type,
                        items=tuple(rl.items),
                        remaining_seconds=rem,
                    )
                    active_rules.append(compiled)
                    rule_summaries.append(
                        ActiveRuleSummary(
                            source_type="quick_block",
                            source_id=qb.id,
                            task_name=qb.task_name,
                            list_id=rl.id,
                            list_name=rl.name,
                            mode=rl.mode,
                            target_type=rl.target_type,
                            item_count=len(rl.items),
                            remaining_seconds=round(rem, 2),
                        )
                    )

            for stale_id in list(self._trackers.keys()):
                if stale_id not in seen_qb_ids:
                    self._trackers.pop(stale_id, None)

            # 3. Push compiled policy & run 2-second Proxy Tamper Guard
            self._latest_rules = tuple(active_rules)
            web_active = any(r.target_type == TargetType.WEBSITE for r in active_rules)
            app_active = any(r.target_type == TargetType.APP for r in active_rules)
            blocking_active = len(active_rules) > 0

            if self.web_blocker is not None:
                self.web_blocker.set_rules(self._latest_rules)
            if self.app_blocker is not None:
                self.app_blocker.set_rules(self._latest_rules)
            if self.win_proxy is not None:
                if web_active:
                    if not self.win_proxy.is_enabled:
                        self.win_proxy.enable()
                        self._last_tamper_check_mono = now_mono
                    elif (
                        now_mono - self._last_tamper_check_mono
                        >= config.PROXY_TAMPER_CHECK_INTERVAL_SEC
                    ):
                        self.win_proxy.enforce_active()
                        self._last_tamper_check_mono = now_mono
                else:
                    self.win_proxy.restore()

            proxy_enabled = bool(self.win_proxy.is_enabled) if self.win_proxy else False
            proxy_addr = (
                self.win_proxy.proxy_address
                if self.win_proxy
                else f"{config.PROXY_HOST}:{config.PROXY_PORT}"
            )
            is_strict = self.strict_mode
            is_dev = not is_strict
            overall_remaining = (
                round(max(remaining_candidates), 2) if remaining_candidates else None
            )
            locked_until: Optional[str] = None
            if blocking_active and overall_remaining is not None:
                locked_until = format_dt_12h(
                    now_local + timedelta(seconds=overall_remaining),
                    reference_dt=now_local,
                )

            autostart_on = (
                self.autostart_manager.is_enabled()
                if self.autostart_manager is not None
                else settings.autostart_enabled
            )

            status = LiveStatus(
                strict_mode=is_strict,
                dev_mode=is_dev,
                is_locked=blocking_active and is_strict,
                locked_until_local=locked_until,
                blocking_active=blocking_active,
                web_blocking_active=web_active,
                app_blocking_active=app_active,
                proxy_enabled=proxy_enabled,
                proxy_address=proxy_addr,
                current_tasks=current_tasks,
                active_break=active_break,
                remaining_seconds=overall_remaining,
                active_rules=rule_summaries,
                active_quick_blocks=live_qbs,
                active_schedule_ids=active_schedule_ids,
                wallpaper_enabled=settings.wallpaper_enabled,
                autostart_enabled=autostart_on,
                alerts_enabled=settings.alerts_enabled,
            )
            self._latest_status = status

            # 4. Fire schedule transition pop-up notifications
            if self.notifier is not None and newly_activated_schedules:
                next_task = self._find_next_upcoming_task_today(all_schedules, now_local)
                for sched, sched_rem in newly_activated_schedules:
                    dur_lbl = _format_minutes_brief(
                        sched_rem if sched_rem is not None else _schedule_duration_seconds(sched)
                    )
                    win_12h = f"{format_hhmm_12h(sched.start_time)} – {format_hhmm_12h(sched.end_time)}"
                    if sched.is_break:
                        self.notifier.notify_break_started(
                            break_name=sched.task_name,
                            duration_label=f"{dur_lbl} • {win_12h}",
                            next_task=next_task,
                        )
                    else:
                        list_names = [
                            lists_by_id[lid].name
                            for lid in sched.list_ids
                            if lid in lists_by_id
                        ]
                        self.notifier.notify_focus_started(
                            task_name=sched.task_name,
                            duration_label=f"{win_12h} ({dur_lbl})",
                            rule_summary=", ".join(list_names) or "Focus Policy",
                        )

            self._prev_active_schedule_ids = set(active_schedule_ids)
            self._initialized_transitions = True

            # 5. Refresh desktop routine wallpaper on startup, block start/end, or break transition
            wallpaper_sig = (
                frozenset(active_schedule_ids),
                frozenset(qb.id for qb in live_qbs),
                active_break,
                now_local.date().isoformat(),
            )
            if wallpaper_sig != self._prev_wallpaper_sig:
                self._prev_wallpaper_sig = wallpaper_sig
                if self.wallpaper_engine is not None and settings.wallpaper_enabled:
                    self.refresh_wallpaper(force_apply_os=True)

            return status

    def get_status(self) -> LiveStatus:
        with self._lock:
            return self.tick()

    def get_active_rules(self) -> tuple[ActiveListRule, ...]:
        with self._lock:
            return self._latest_rules

    # ------------------------------------------------------------------
    # Guarded Mutations (Enforcing Cold Turkey / Exam-Safe Strict Locks)
    # ------------------------------------------------------------------

    def _active_list_ids(self) -> set[int]:
        self.tick()
        return {r.list_id for r in self._latest_rules}

    def update_settings(self, payload: AppSettingsUpdate) -> AppSettings:
        with self._lock:
            status = self.tick()
            current = self.db.get_settings()

            if (
                payload.strict_mode is False
                and self.strict_mode
                and status.blocking_active
            ):
                raise LockViolationError(
                    "Strict Mode cannot be disabled while a Focus Block is active."
                )

            new_autostart = (
                payload.autostart_enabled
                if payload.autostart_enabled is not None
                else current.autostart_enabled
            )
            if (
                payload.autostart_enabled is not None
                and self.autostart_manager is not None
            ):
                new_autostart = self.autostart_manager.set_enabled(
                    payload.autostart_enabled
                )

            next_custom_img: Optional[str]
            if payload.wallpaper_custom_image == "":
                next_custom_img = None
            elif payload.wallpaper_custom_image is not None:
                next_custom_img = payload.wallpaper_custom_image
            elif payload.wallpaper_theme == "earth_space":
                next_custom_img = None
            else:
                next_custom_img = current.wallpaper_custom_image

            merged = AppSettings(
                strict_mode=(
                    payload.strict_mode
                    if payload.strict_mode is not None
                    else current.strict_mode
                ),
                autostart_enabled=new_autostart,
                wallpaper_enabled=(
                    payload.wallpaper_enabled
                    if payload.wallpaper_enabled is not None
                    else current.wallpaper_enabled
                ),
                wallpaper_theme=(
                    payload.wallpaper_theme
                    if payload.wallpaper_theme is not None
                    else current.wallpaper_theme
                ),
                wallpaper_custom_image=next_custom_img,
                wallpaper_glass_opacity=(
                    payload.wallpaper_glass_opacity
                    if payload.wallpaper_glass_opacity is not None
                    else current.wallpaper_glass_opacity
                ),
                wallpaper_panel_position=(
                    payload.wallpaper_panel_position
                    if payload.wallpaper_panel_position is not None
                    else current.wallpaper_panel_position
                ),
                alerts_enabled=(
                    payload.alerts_enabled
                    if payload.alerts_enabled is not None
                    else current.alerts_enabled
                ),
            )
            saved = self.db.save_settings(merged)

            if self.notifier is not None:
                self.notifier.enabled = saved.alerts_enabled

            if self.wallpaper_engine is not None:
                if payload.wallpaper_enabled is False and current.wallpaper_enabled:
                    self.wallpaper_engine.restore_original_wallpaper()
                elif (
                    saved.wallpaper_enabled
                    and (
                        payload.wallpaper_enabled is True
                        or payload.wallpaper_theme is not None
                        or payload.wallpaper_custom_image is not None
                        or payload.wallpaper_glass_opacity is not None
                        or payload.wallpaper_panel_position is not None
                    )
                ):
                    self.refresh_wallpaper(force_apply_os=True)

            self.tick()
            return self.get_settings()

    def create_rule_list(self, payload: RuleListCreate) -> RuleList:
        with self._lock:
            created = self.db.create_rule_list(payload)
            self.tick()
            return created

    def update_rule_list(self, list_id: int, payload: RuleListUpdate) -> RuleList:
        with self._lock:
            current = self.db.get_rule_list(list_id)
            if self.strict_mode and list_id in self._active_list_ids():
                if payload.mode is not None and payload.mode != current.mode:
                    raise LockViolationError(
                        "Locked: cannot change mode (blocklist/whitelist) of an actively enforced list."
                    )
                if (
                    payload.target_type is not None
                    and payload.target_type != current.target_type
                ):
                    raise LockViolationError(
                        "Locked: cannot change target_type of an actively enforced list."
                    )
                if payload.items is not None:
                    candidate_items = set(
                        normalize_list_items(payload.items, current.target_type)
                    )
                    existing_items = set(current.items)
                    if current.mode == ListMode.BLOCKLIST:
                        removed = existing_items - candidate_items
                        if removed:
                            raise LockViolationError(
                                f"Locked: cannot remove items {sorted(removed)} from an active blocklist."
                            )
                    else:
                        added = candidate_items - existing_items
                        if added:
                            raise LockViolationError(
                                f"Locked: cannot add items {sorted(added)} to an active whitelist."
                            )

            updated = self.db.update_rule_list(list_id, payload)
            self.tick()
            self.refresh_wallpaper()
            return updated

    def delete_rule_list(self, list_id: int) -> None:
        with self._lock:
            if self.strict_mode and list_id in self._active_list_ids():
                raise LockViolationError(
                    "Locked: cannot delete a rule list while it is actively enforced."
                )
            self.db.delete_rule_list(list_id)
            self.tick()

    def create_schedule(self, payload: ScheduleCreate) -> Schedule:
        with self._lock:
            created = self.db.create_schedule(payload)
            self.tick()
            self.refresh_wallpaper()
            return created

    def update_schedule(self, schedule_id: int, payload: ScheduleUpdate) -> Schedule:
        with self._lock:
            current = self.db.get_schedule(schedule_id)
            now_local = self._local_clock()
            was_active, prev_rem = evaluate_schedule_window(current, now_local)

            if self.strict_mode and was_active and not current.is_break:
                if payload.enabled is False:
                    raise LockViolationError(
                        "Locked: cannot disable an actively running schedule."
                    )
                if payload.is_break is True:
                    raise LockViolationError(
                        "Locked: cannot convert an actively running schedule into a break."
                    )

                preview_days = current.days_of_week
                if payload.days_of_week is not None or payload.day_of_week is not None:
                    raw_days = list(payload.days_of_week or [])
                    if payload.day_of_week is not None:
                        raw_days.append(payload.day_of_week)
                    preview_days = sorted(set(raw_days))

                preview_lists = current.list_ids
                if payload.list_ids is not None or payload.list_id is not None:
                    merged: list[int] = []
                    if payload.list_id is not None:
                        merged.append(payload.list_id)
                    for lid in payload.list_ids or []:
                        if lid not in merged:
                            merged.append(lid)
                    preview_lists = merged

                missing_lists = set(current.list_ids) - set(preview_lists)
                if missing_lists:
                    raise LockViolationError(
                        "Locked: cannot remove rule lists from an actively running schedule."
                    )

                preview_sched = current.model_copy(
                    update={
                        "days_of_week": preview_days,
                        "start_time": (
                            payload.start_time
                            if payload.start_time is not None
                            else current.start_time
                        ),
                        "end_time": (
                            payload.end_time
                            if payload.end_time is not None
                            else current.end_time
                        ),
                        "list_ids": preview_lists,
                        "enabled": True,
                    }
                )
                still_active, new_rem = evaluate_schedule_window(preview_sched, now_local)
                if not still_active or (
                    prev_rem is not None
                    and new_rem is not None
                    and new_rem + 1.0 < prev_rem
                ):
                    raise LockViolationError(
                        "Locked: cannot shorten or deactivate an actively running schedule."
                    )

            updated = self.db.update_schedule(schedule_id, payload)
            self.tick()
            self.refresh_wallpaper()
            return updated

    def delete_schedule(self, schedule_id: int) -> None:
        with self._lock:
            current = self.db.get_schedule(schedule_id)
            was_active, _ = evaluate_schedule_window(current, self._local_clock())
            if self.strict_mode and was_active and not current.is_break:
                raise LockViolationError(
                    "Locked: cannot delete an actively running schedule."
                )
            self.db.delete_schedule(schedule_id)
            self.tick()
            self.refresh_wallpaper()

    def start_quick_block(self, payload: QuickBlockCreate) -> QuickBlock:
        with self._lock:
            assert payload.duration_seconds is not None
            now_utc = self._utc_clock()
            now_mono = self._monotonic_clock()
            ends_utc = now_utc + timedelta(seconds=payload.duration_seconds)
            qb = self.db.create_quick_block(
                task_name=payload.task_name,
                list_ids=payload.list_ids,
                duration_seconds=payload.duration_seconds,
                started_at_utc=now_utc.isoformat(),
                ends_at_utc=ends_utc.isoformat(),
            )
            self._trackers[qb.id] = _QuickBlockTracker(
                qb_id=qb.id,
                last_mono=now_mono,
                elapsed_mono=0.0,
                last_checkpoint_mono=now_mono,
            )
            status = self.tick()
            self.refresh_wallpaper()

            if self.notifier is not None:
                lists_by_id = {rl.id: rl for rl in self.db.list_rule_lists()}
                names = [lists_by_id[lid].name for lid in qb.list_ids if lid in lists_by_id]
                until_suffix = (
                    f" (Until {status.locked_until_local})"
                    if status.locked_until_local
                    else ""
                )
                self.notifier.notify_focus_started(
                    task_name=qb.task_name,
                    duration_label=f"{_format_minutes_brief(float(qb.duration_seconds))}{until_suffix}",
                    rule_summary=", ".join(names) or "Quick Focus Lock",
                )

            for live in status.active_quick_blocks:
                if live.id == qb.id:
                    return live
            return qb

    def extend_quick_block(self, qb_id: int, payload: QuickBlockExtend) -> QuickBlock:
        """Extend an active Quick Block's countdown (always permitted in Strict Mode)."""
        with self._lock:
            assert payload.extra_seconds is not None
            updated = self.db.extend_quick_block(qb_id, payload.extra_seconds)
            status = self.tick()
            self.refresh_wallpaper()
            for live in status.active_quick_blocks:
                if live.id == qb_id:
                    return live
            return updated

    def stop_quick_block(self, qb_id: int) -> None:
        with self._lock:
            if self.strict_mode:
                raise LockViolationError(
                    "Locked: active Quick Blocks cannot be stopped while Strict Mode is active."
                )
            self.db.deactivate_quick_block(qb_id)
            self._trackers.pop(qb_id, None)
            self.tick()
            self.refresh_wallpaper()

    def dev_override_stop(self) -> dict[str, int]:
        """Emergency Non-Strict override: stops all active quick blocks and disables active schedules."""
        with self._lock:
            if self.strict_mode:
                raise LockViolationError(
                    "Locked: Override Stop is disabled while Strict Mode is active."
                )
            stopped_qbs = self.db.deactivate_all_quick_blocks()
            self._trackers.clear()

            disabled_schedules = 0
            now_local = self._local_clock()
            for sched in self.db.list_schedules():
                is_active, _ = evaluate_schedule_window(sched, now_local)
                if is_active and not sched.is_break:
                    self.db.update_schedule(
                        sched.id, ScheduleUpdate(enabled=False)
                    )
                    disabled_schedules += 1

            self.tick()
            self.refresh_wallpaper()
            logger.warning(
                "OVERRIDE STOP executed: stopped %d quick block(s), disabled %d active schedule(s).",
                stopped_qbs,
                disabled_schedules,
            )
            return {
                "stopped_quick_blocks": stopped_qbs,
                "disabled_schedules": disabled_schedules,
            }

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop())
        logger.info("Airlock Scheduler started (tick=%.1fs).", self.tick_interval_sec)

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        with self._lock:
            for qb_id, tracker in list(self._trackers.items()):
                try:
                    self.db.update_quick_block_progress(
                        qb_id, elapsed_seconds=tracker.elapsed_mono, active=True
                    )
                except Exception:
                    pass
            if self.win_proxy is not None:
                self.win_proxy.restore()
            if self.notifier is not None:
                self.notifier.stop()
        logger.info("Airlock Scheduler stopped.")

    async def _run_loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                self.tick()
            except asyncio.CancelledError:
                break
            except Exception as exc:  # pragma: no cover
                logger.exception("Scheduler tick error: %s", exc)
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.tick_interval_sec
                )
            except (asyncio.TimeoutError, TimeoutError):
                continue
            except asyncio.CancelledError:
                break
