"""Thread-safe SQLite database layer running in WAL mode."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from airlock import config
from airlock.core.models import (
    AppSettings,
    ListMode,
    QuickBlock,
    RuleList,
    RuleListCreate,
    RuleListUpdate,
    Schedule,
    ScheduleCreate,
    ScheduleUpdate,
    TargetType,
    normalize_list_items,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class EntityNotFoundError(LookupError):
    """Raised when a requested database entity does not exist."""


class EntityConflictError(ValueError):
    """Raised on duplicate names or active-reference deletion conflicts."""


class Database:
    """Thread-safe SQLite persistence with WAL journal mode and write serialization."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else config.DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self._conn_registry_lock = threading.Lock()
        self._connections: list[sqlite3.Connection] = []
        self._closed = False
        self._init_schema()

    def _get_conn(self) -> sqlite3.Connection:
        if self._closed:
            raise RuntimeError("Database has already been closed.")
        conn: Optional[sqlite3.Connection] = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=config.SQLITE_TIMEOUT_SEC,
                isolation_level=None,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute(f"PRAGMA busy_timeout={config.SQLITE_BUSY_TIMEOUT_MS};")
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            self._local.conn = conn
            with self._conn_registry_lock:
                self._connections.append(conn)
        return conn

    @contextmanager
    def _write_tx(self) -> Iterator[sqlite3.Connection]:
        """Acquire the write lock and execute an atomic `BEGIN IMMEDIATE` transaction."""
        with self._write_lock:
            conn = self._get_conn()
            conn.execute("BEGIN IMMEDIATE;")
            try:
                yield conn
                conn.execute("COMMIT;")
            except BaseException:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise

    def _init_schema(self) -> None:
        with self._write_tx() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rule_lists (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    mode TEXT NOT NULL CHECK(mode IN ('blocklist', 'whitelist')),
                    target_type TEXT NOT NULL CHECK(target_type IN ('website', 'app')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rule_list_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    list_id INTEGER NOT NULL REFERENCES rule_lists(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    value TEXT NOT NULL,
                    UNIQUE(list_id, value)
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_rule_list_items_list_id ON rule_list_items(list_id, position);"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schedules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_name TEXT NOT NULL,
                    days_json TEXT NOT NULL,
                    start_time TEXT NOT NULL,
                    end_time TEXT NOT NULL,
                    is_break INTEGER NOT NULL DEFAULT 0,
                    color TEXT NOT NULL DEFAULT '#3b82f6',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );
                """
            )
            # Backward-compatible migration if `schedules` existed prior to v1.0 `color` column
            sched_cols = {
                str(r["name"]).lower()
                for r in conn.execute("PRAGMA table_info(schedules);").fetchall()
            }
            if "color" not in sched_cols:
                conn.execute(
                    "ALTER TABLE schedules ADD COLUMN color TEXT NOT NULL DEFAULT '#3b82f6';"
                )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schedule_lists (
                    schedule_id INTEGER NOT NULL REFERENCES schedules(id) ON DELETE CASCADE,
                    list_id INTEGER NOT NULL REFERENCES rule_lists(id) ON DELETE RESTRICT,
                    position INTEGER NOT NULL,
                    PRIMARY KEY (schedule_id, list_id)
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS quick_blocks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_name TEXT NOT NULL,
                    duration_seconds INTEGER NOT NULL,
                    started_at_utc TEXT NOT NULL,
                    ends_at_utc TEXT NOT NULL,
                    elapsed_seconds REAL NOT NULL DEFAULT 0.0,
                    active INTEGER NOT NULL DEFAULT 1
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS quick_block_lists (
                    quick_block_id INTEGER NOT NULL REFERENCES quick_blocks(id) ON DELETE CASCADE,
                    list_id INTEGER NOT NULL REFERENCES rule_lists(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    PRIMARY KEY (quick_block_id, list_id)
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                );
                """
            )

    def get_journal_mode(self) -> str:
        row = self._get_conn().execute("PRAGMA journal_mode;").fetchone()
        return str(row[0]).lower() if row else ""

    def get_foreign_keys_enabled(self) -> bool:
        row = self._get_conn().execute("PRAGMA foreign_keys;").fetchone()
        return bool(row[0]) if row else False

    def close(self) -> None:
        """Close all thread-local SQLite connections cleanly (releases Windows WAL file handles)."""
        with self._write_lock:
            self._closed = True
            with self._conn_registry_lock:
                conns = list(self._connections)
                self._connections.clear()
            for conn in conns:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            if hasattr(self._local, "conn"):
                self._local.conn = None

    # ------------------------------------------------------------------
    # Persistent App Settings
    # ------------------------------------------------------------------

    def get_settings(self) -> AppSettings:
        conn = self._get_conn()
        rows = conn.execute("SELECT key, value_json FROM app_settings;").fetchall()
        raw_map: dict[str, Any] = {}
        for r in rows:
            try:
                raw_map[str(r["key"])] = json.loads(str(r["value_json"]))
            except ValueError:
                continue

        default_strict = not bool(config.DEV_MODE)
        default_theme = (
            "custom_image"
            if config.resolve_bundled_custom_wallpaper() is not None
            else "midnight_slate"
        )
        raw_opacity = raw_map.get("wallpaper_glass_opacity", 0.78)
        try:
            opacity_val = max(0.25, min(0.98, float(raw_opacity)))
        except (TypeError, ValueError):
            opacity_val = 0.78

        pos_val = str(raw_map.get("wallpaper_panel_position", "right_panel")).strip().lower()
        if pos_val not in ("right_panel", "top_right"):
            pos_val = "right_panel"

        return AppSettings(
            strict_mode=bool(raw_map.get("strict_mode", default_strict)),
            autostart_enabled=bool(raw_map.get("autostart_enabled", False)),
            wallpaper_enabled=bool(raw_map.get("wallpaper_enabled", True)),
            wallpaper_theme=str(raw_map.get("wallpaper_theme", default_theme)),
            wallpaper_custom_image=raw_map.get("wallpaper_custom_image"),
            wallpaper_glass_opacity=opacity_val,
            wallpaper_panel_position=pos_val,  # type: ignore[arg-type]
            alerts_enabled=bool(raw_map.get("alerts_enabled", True)),
        )

    def save_settings(self, settings: AppSettings) -> AppSettings:
        data = settings.model_dump()
        with self._write_tx() as conn:
            for k, v in data.items():
                conn.execute(
                    """
                    INSERT INTO app_settings (key, value_json)
                    VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json;
                    """,
                    (k, json.dumps(v)),
                )
        return self.get_settings()

    # ------------------------------------------------------------------
    # Rule Lists CRUD
    # ------------------------------------------------------------------

    def _hydrate_rule_list(self, conn: sqlite3.Connection, row: sqlite3.Row) -> RuleList:
        item_rows = conn.execute(
            "SELECT value FROM rule_list_items WHERE list_id = ? ORDER BY position ASC;",
            (row["id"],),
        ).fetchall()
        return RuleList(
            id=int(row["id"]),
            name=str(row["name"]),
            mode=ListMode(str(row["mode"])),
            target_type=TargetType(str(row["target_type"])),
            items=[str(r["value"]) for r in item_rows],
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def list_rule_lists(self) -> list[RuleList]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM rule_lists ORDER BY id ASC;").fetchall()
        return [self._hydrate_rule_list(conn, r) for r in rows]

    def get_rule_list(self, list_id: int) -> RuleList:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM rule_lists WHERE id = ?;", (list_id,)).fetchone()
        if row is None:
            raise EntityNotFoundError(f"Rule list {list_id} not found.")
        return self._hydrate_rule_list(conn, row)

    def create_rule_list(self, payload: RuleListCreate) -> RuleList:
        now = _utc_now_iso()
        try:
            with self._write_tx() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO rule_lists (name, mode, target_type, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?);
                    """,
                    (payload.name, payload.mode.value, payload.target_type.value, now, now),
                )
                list_id = int(cur.lastrowid)
                for idx, val in enumerate(payload.items):
                    conn.execute(
                        "INSERT INTO rule_list_items (list_id, position, value) VALUES (?, ?, ?);",
                        (list_id, idx, val),
                    )
                row = conn.execute("SELECT * FROM rule_lists WHERE id = ?;", (list_id,)).fetchone()
                assert row is not None
                return self._hydrate_rule_list(conn, row)
        except sqlite3.IntegrityError as exc:
            raise EntityConflictError(f"A rule list named {payload.name!r} already exists.") from exc

    def update_rule_list(self, list_id: int, payload: RuleListUpdate) -> RuleList:
        try:
            with self._write_tx() as conn:
                row = conn.execute("SELECT * FROM rule_lists WHERE id = ?;", (list_id,)).fetchone()
                if row is None:
                    raise EntityNotFoundError(f"Rule list {list_id} not found.")

                current = self._hydrate_rule_list(conn, row)
                new_name = payload.name if payload.name is not None else current.name
                new_mode = payload.mode if payload.mode is not None else current.mode
                new_target_type = (
                    payload.target_type if payload.target_type is not None else current.target_type
                )
                raw_items = payload.items if payload.items is not None else current.items
                normalized_items = normalize_list_items(raw_items, new_target_type)
                now = _utc_now_iso()

                conn.execute(
                    """
                    UPDATE rule_lists
                    SET name = ?, mode = ?, target_type = ?, updated_at = ?
                    WHERE id = ?;
                    """,
                    (new_name, new_mode.value, new_target_type.value, now, list_id),
                )
                conn.execute("DELETE FROM rule_list_items WHERE list_id = ?;", (list_id,))
                for idx, val in enumerate(normalized_items):
                    conn.execute(
                        "INSERT INTO rule_list_items (list_id, position, value) VALUES (?, ?, ?);",
                        (list_id, idx, val),
                    )
                updated_row = conn.execute(
                    "SELECT * FROM rule_lists WHERE id = ?;", (list_id,)
                ).fetchone()
                assert updated_row is not None
                return self._hydrate_rule_list(conn, updated_row)
        except sqlite3.IntegrityError as exc:
            raise EntityConflictError(
                f"Cannot update rule list {list_id}: duplicate list name."
            ) from exc

    def delete_rule_list(self, list_id: int) -> None:
        with self._write_tx() as conn:
            row = conn.execute("SELECT id, name FROM rule_lists WHERE id = ?;", (list_id,)).fetchone()
            if row is None:
                raise EntityNotFoundError(f"Rule list {list_id} not found.")

            active_qb = conn.execute(
                """
                SELECT qb.task_name FROM quick_blocks qb
                JOIN quick_block_lists qbl ON qbl.quick_block_id = qb.id
                WHERE qbl.list_id = ? AND qb.active = 1
                LIMIT 1;
                """,
                (list_id,),
            ).fetchone()
            if active_qb is not None:
                raise EntityConflictError(
                    f"Cannot delete list {row['name']!r}: referenced by active quick block {active_qb['task_name']!r}."
                )

            sched_ref = conn.execute(
                """
                SELECT s.task_name FROM schedules s
                JOIN schedule_lists sl ON sl.schedule_id = s.id
                WHERE sl.list_id = ?
                LIMIT 1;
                """,
                (list_id,),
            ).fetchone()
            if sched_ref is not None:
                raise EntityConflictError(
                    f"Cannot delete list {row['name']!r}: referenced by schedule {sched_ref['task_name']!r}."
                )

            conn.execute("DELETE FROM rule_lists WHERE id = ?;", (list_id,))

    # ------------------------------------------------------------------
    # Weekly Schedules CRUD
    # ------------------------------------------------------------------

    def _ensure_lists_exist(self, conn: sqlite3.Connection, list_ids: list[int]) -> None:
        for lid in list_ids:
            exists = conn.execute("SELECT 1 FROM rule_lists WHERE id = ?;", (lid,)).fetchone()
            if exists is None:
                raise EntityNotFoundError(f"Referenced rule list {lid} does not exist.")

    def _hydrate_schedule(self, conn: sqlite3.Connection, row: sqlite3.Row) -> Schedule:
        list_rows = conn.execute(
            "SELECT list_id FROM schedule_lists WHERE schedule_id = ? ORDER BY position ASC;",
            (row["id"],),
        ).fetchall()
        list_ids = [int(r["list_id"]) for r in list_rows]
        is_break = bool(row["is_break"])
        row_keys = row.keys()
        color_val = str(row["color"]) if "color" in row_keys and row["color"] else "#3b82f6"
        return Schedule(
            id=int(row["id"]),
            task_name=str(row["task_name"]),
            days_of_week=json.loads(str(row["days_json"])),
            start_time=str(row["start_time"]),
            end_time=str(row["end_time"]),
            is_break=is_break,
            list_id=list_ids[0] if list_ids and not is_break else None,
            list_ids=[] if is_break else list_ids,
            color=color_val,
            enabled=bool(row["enabled"]),
            created_at=str(row["created_at"]),
        )

    def list_schedules(self) -> list[Schedule]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM schedules ORDER BY start_time ASC, id ASC;").fetchall()
        return [self._hydrate_schedule(conn, r) for r in rows]

    def get_schedule(self, schedule_id: int) -> Schedule:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM schedules WHERE id = ?;", (schedule_id,)).fetchone()
        if row is None:
            raise EntityNotFoundError(f"Schedule {schedule_id} not found.")
        return self._hydrate_schedule(conn, row)

    def create_schedule(self, payload: ScheduleCreate) -> Schedule:
        now = _utc_now_iso()
        with self._write_tx() as conn:
            if not payload.is_break:
                self._ensure_lists_exist(conn, payload.list_ids)
            cur = conn.execute(
                """
                INSERT INTO schedules (task_name, days_json, start_time, end_time, is_break, color, enabled, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    payload.task_name,
                    json.dumps(payload.days_of_week),
                    payload.start_time,
                    payload.end_time,
                    1 if payload.is_break else 0,
                    payload.color,
                    1 if payload.enabled else 0,
                    now,
                ),
            )
            schedule_id = int(cur.lastrowid)
            if not payload.is_break:
                for idx, lid in enumerate(payload.list_ids):
                    conn.execute(
                        "INSERT INTO schedule_lists (schedule_id, list_id, position) VALUES (?, ?, ?);",
                        (schedule_id, lid, idx),
                    )
            row = conn.execute("SELECT * FROM schedules WHERE id = ?;", (schedule_id,)).fetchone()
            assert row is not None
            return self._hydrate_schedule(conn, row)

    def update_schedule(self, schedule_id: int, payload: ScheduleUpdate) -> Schedule:
        with self._write_tx() as conn:
            row = conn.execute("SELECT * FROM schedules WHERE id = ?;", (schedule_id,)).fetchone()
            if row is None:
                raise EntityNotFoundError(f"Schedule {schedule_id} not found.")
            current = self._hydrate_schedule(conn, row)

            days: list[int]
            if payload.days_of_week is not None or payload.day_of_week is not None:
                raw_days = list(payload.days_of_week or [])
                if payload.day_of_week is not None:
                    raw_days.append(payload.day_of_week)
                days = raw_days
            else:
                days = current.days_of_week

            new_is_break = payload.is_break if payload.is_break is not None else current.is_break
            if new_is_break:
                new_list_ids: list[int] = []
            elif payload.list_ids is not None or payload.list_id is not None:
                merged: list[int] = []
                if payload.list_id is not None:
                    merged.append(payload.list_id)
                for lid in payload.list_ids or []:
                    if lid not in merged:
                        merged.append(lid)
                new_list_ids = merged
            else:
                new_list_ids = current.list_ids

            validated = ScheduleCreate(
                task_name=payload.task_name if payload.task_name is not None else current.task_name,
                days_of_week=days,
                start_time=payload.start_time if payload.start_time is not None else current.start_time,
                end_time=payload.end_time if payload.end_time is not None else current.end_time,
                is_break=new_is_break,
                list_ids=new_list_ids,
                color=payload.color if payload.color is not None else current.color,
                enabled=payload.enabled if payload.enabled is not None else current.enabled,
            )

            if not validated.is_break:
                self._ensure_lists_exist(conn, validated.list_ids)

            conn.execute(
                """
                UPDATE schedules
                SET task_name = ?, days_json = ?, start_time = ?, end_time = ?, is_break = ?, color = ?, enabled = ?
                WHERE id = ?;
                """,
                (
                    validated.task_name,
                    json.dumps(validated.days_of_week),
                    validated.start_time,
                    validated.end_time,
                    1 if validated.is_break else 0,
                    validated.color,
                    1 if validated.enabled else 0,
                    schedule_id,
                ),
            )
            conn.execute("DELETE FROM schedule_lists WHERE schedule_id = ?;", (schedule_id,))
            if not validated.is_break:
                for idx, lid in enumerate(validated.list_ids):
                    conn.execute(
                        "INSERT INTO schedule_lists (schedule_id, list_id, position) VALUES (?, ?, ?);",
                        (schedule_id, lid, idx),
                    )
            updated_row = conn.execute(
                "SELECT * FROM schedules WHERE id = ?;", (schedule_id,)
            ).fetchone()
            assert updated_row is not None
            return self._hydrate_schedule(conn, updated_row)

    def delete_schedule(self, schedule_id: int) -> None:
        with self._write_tx() as conn:
            cur = conn.execute("DELETE FROM schedules WHERE id = ?;", (schedule_id,))
            if cur.rowcount == 0:
                raise EntityNotFoundError(f"Schedule {schedule_id} not found.")

    # ------------------------------------------------------------------
    # Quick Timed Blocks CRUD
    # ------------------------------------------------------------------

    def _hydrate_quick_block(self, conn: sqlite3.Connection, row: sqlite3.Row) -> QuickBlock:
        list_rows = conn.execute(
            "SELECT list_id FROM quick_block_lists WHERE quick_block_id = ? ORDER BY position ASC;",
            (row["id"],),
        ).fetchall()
        list_ids = [int(r["list_id"]) for r in list_rows]
        duration = int(row["duration_seconds"])
        elapsed = float(row["elapsed_seconds"])
        return QuickBlock(
            id=int(row["id"]),
            task_name=str(row["task_name"]),
            list_id=list_ids[0] if list_ids else None,
            list_ids=list_ids,
            duration_seconds=duration,
            started_at_utc=str(row["started_at_utc"]),
            ends_at_utc=str(row["ends_at_utc"]),
            elapsed_seconds=elapsed,
            remaining_seconds=max(0.0, float(duration) - elapsed) if row["active"] else 0.0,
            active=bool(row["active"]),
        )

    def create_quick_block(
        self,
        *,
        task_name: str,
        list_ids: list[int],
        duration_seconds: int,
        started_at_utc: str,
        ends_at_utc: str,
    ) -> QuickBlock:
        with self._write_tx() as conn:
            self._ensure_lists_exist(conn, list_ids)
            cur = conn.execute(
                """
                INSERT INTO quick_blocks (task_name, duration_seconds, started_at_utc, ends_at_utc, elapsed_seconds, active)
                VALUES (?, ?, ?, ?, 0.0, 1);
                """,
                (task_name, duration_seconds, started_at_utc, ends_at_utc),
            )
            qb_id = int(cur.lastrowid)
            for idx, lid in enumerate(list_ids):
                conn.execute(
                    "INSERT INTO quick_block_lists (quick_block_id, list_id, position) VALUES (?, ?, ?);",
                    (qb_id, lid, idx),
                )
            row = conn.execute("SELECT * FROM quick_blocks WHERE id = ?;", (qb_id,)).fetchone()
            assert row is not None
            return self._hydrate_quick_block(conn, row)

    def extend_quick_block(self, qb_id: int, extra_seconds: int) -> QuickBlock:
        """Extend an active Quick Block's duration and UTC target timestamp (tightening only)."""
        if extra_seconds <= 0:
            raise ValueError("extra_seconds must be positive.")
        with self._write_tx() as conn:
            row = conn.execute("SELECT * FROM quick_blocks WHERE id = ?;", (qb_id,)).fetchone()
            if row is None:
                raise EntityNotFoundError(f"Quick block {qb_id} not found.")
            if not row["active"]:
                raise EntityConflictError(f"Quick block {qb_id} is no longer active.")

            new_duration = int(row["duration_seconds"]) + int(extra_seconds)
            ends_dt = datetime.fromisoformat(str(row["ends_at_utc"]))
            if ends_dt.tzinfo is None:
                ends_dt = ends_dt.replace(tzinfo=timezone.utc)
            new_ends = (ends_dt + timedelta(seconds=extra_seconds)).isoformat()

            conn.execute(
                "UPDATE quick_blocks SET duration_seconds = ?, ends_at_utc = ? WHERE id = ?;",
                (new_duration, new_ends, qb_id),
            )
            updated = conn.execute("SELECT * FROM quick_blocks WHERE id = ?;", (qb_id,)).fetchone()
            assert updated is not None
            return self._hydrate_quick_block(conn, updated)

    def list_active_quick_blocks(self) -> list[QuickBlock]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM quick_blocks WHERE active = 1 ORDER BY id ASC;"
        ).fetchall()
        return [self._hydrate_quick_block(conn, r) for r in rows]

    def get_quick_block(self, qb_id: int) -> QuickBlock:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM quick_blocks WHERE id = ?;", (qb_id,)).fetchone()
        if row is None:
            raise EntityNotFoundError(f"Quick block {qb_id} not found.")
        return self._hydrate_quick_block(conn, row)

    def update_quick_block_progress(
        self, qb_id: int, *, elapsed_seconds: float, active: bool
    ) -> None:
        with self._write_tx() as conn:
            conn.execute(
                "UPDATE quick_blocks SET elapsed_seconds = ?, active = ? WHERE id = ?;",
                (float(elapsed_seconds), 1 if active else 0, qb_id),
            )

    def deactivate_all_quick_blocks(self) -> int:
        with self._write_tx() as conn:
            cur = conn.execute("UPDATE quick_blocks SET active = 0 WHERE active = 1;")
            return int(cur.rowcount)

    def deactivate_quick_block(self, qb_id: int) -> None:
        with self._write_tx() as conn:
            cur = conn.execute("UPDATE quick_blocks SET active = 0 WHERE id = ?;", (qb_id,))
            if cur.rowcount == 0:
                raise EntityNotFoundError(f"Quick block {qb_id} not found.")
