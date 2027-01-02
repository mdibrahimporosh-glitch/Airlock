"""FastAPI REST API and decoupled static UI server on `127.0.0.1:8765` (Airlock v1.0)."""

from __future__ import annotations

import base64
from contextlib import asynccontextmanager
from pathlib import Path
import re
from typing import Any, AsyncIterator, Callable, Optional

from fastapi import FastAPI, Query, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from airlock import config
from airlock.core.app_blocker import AppBlocker
from airlock.core.autostart import WindowsAutoStartManager, build_autostart_command
from airlock.core.db import Database, EntityConflictError, EntityNotFoundError
from airlock.core.domain_matcher import normalize_pattern
from airlock.core.models import (
    AppSettings,
    AppSettingsUpdate,
    BlockedEntry,
    ListMode,
    LiveStatus,
    NotificationTestRequest,
    QuickBlock,
    QuickBlockCreate,
    QuickBlockExtend,
    RuleList,
    RuleListCreate,
    RuleListUpdate,
    RunningAppInfo,
    Schedule,
    ScheduleCreate,
    ScheduleUpdate,
    TargetType,
    normalize_app_name,
    resolve_lnk_bytes,
    resolve_lnk_file,
)
from airlock.core.notifier import PopupNotifier
from airlock.core.scheduler import LockViolationError, SchedulerEngine
from airlock.core.wallpaper_engine import WallpaperEngine
from airlock.core.web_blocker import BlockedActivityLog, WebBlockerProxy
from airlock.core.win_proxy import WinProxyManager

APP_VERSION = "1.0.0"


class CustomWallpaperUpload(BaseModel):
    data_url: str


class DroppedFilePayload(BaseModel):
    filename: str
    content_base64: Optional[str] = None


class ResolveDropRequest(BaseModel):
    target_type: Optional[TargetType] = None
    files: list[DroppedFilePayload] = Field(default_factory=list)
    texts: list[str] = Field(default_factory=list)


_URL_SHORTCUT_RE = re.compile(r"^URL\s*=\s*(.+)$", re.IGNORECASE | re.MULTILINE)


def _resolve_dropped_payload(req: ResolveDropRequest) -> dict[str, Any]:
    """Resolve dropped `.lnk` shortcuts, `.exe` files, `.url` bookmarks, URLs, and plain text."""
    apps: list[str] = []
    websites: list[str] = []
    seen_apps: set[str] = set()
    seen_webs: set[str] = set()

    def _add_app(val: str) -> None:
        if val and val not in seen_apps:
            seen_apps.add(val)
            apps.append(val)

    def _add_web(val: str) -> None:
        if val and val not in seen_webs:
            seen_webs.add(val)
            websites.append(val)

    for f in req.files:
        fname = (f.filename or "").strip()
        lower = fname.lower()
        raw_bytes = b""
        if f.content_base64:
            b64_txt = f.content_base64.strip()
            if "," in b64_txt and b64_txt.startswith("data:"):
                b64_txt = b64_txt.split(",", 1)[1]
            try:
                raw_bytes = base64.b64decode(b64_txt, validate=False)
            except Exception:
                raw_bytes = b""

        if lower.endswith(".lnk"):
            exe = resolve_lnk_bytes(raw_bytes, fallback_filename=fname)
            if exe:
                _add_app(exe)
        elif lower.endswith(".exe"):
            exe = normalize_app_name(fname)
            if exe:
                _add_app(exe)
        elif lower.endswith(".url") and raw_bytes:
            txt = raw_bytes.decode("utf-8", errors="ignore")
            m = _URL_SHORTCUT_RE.search(txt)
            if m:
                dom = normalize_pattern(m.group(1).strip())
                if dom:
                    _add_web(dom)
        elif raw_bytes and len(raw_bytes) < 65536:
            # Plain text file dropped containing domains or .exe names
            req.texts.append(raw_bytes.decode("utf-8", errors="ignore"))

    for chunk in req.texts:
        for line in re.split(r"[\r\n,;]+", chunk or ""):
            token = line.strip().strip('"').strip("'")
            if not token or token.startswith("#"):
                continue
            if token.lower().startswith("file:///"):
                local_p = token[8:].replace("/", "\\")
                token = local_p

            if token.lower().endswith(".lnk"):
                exe = resolve_lnk_file(token)
                if not exe:
                    stem = Path(token).stem.strip()
                    exe = normalize_app_name(f"{stem}.exe")
                if exe:
                    _add_app(exe)
                continue

            if token.lower().endswith(".exe") or ("\\" in token and "." not in Path(token).name):
                exe = normalize_app_name(token)
                if exe:
                    _add_app(exe)
                continue

            # Check if URL or valid domain pattern (requires a dot or scheme for unambiguous web match)
            if "://" in token or "." in token:
                dom = normalize_pattern(token)
                if dom and ("." in dom or dom == "localhost"):
                    _add_web(dom)
                    continue

            # Bare identifier fallback when target_type is explicitly APP (e.g., "discord" -> "discord.exe")
            if req.target_type == TargetType.APP:
                exe = normalize_app_name(token)
                if exe:
                    _add_app(exe)

    if req.target_type == TargetType.APP:
        chosen = apps
        detected = TargetType.APP.value
    elif req.target_type == TargetType.WEBSITE:
        chosen = websites
        detected = TargetType.WEBSITE.value
    elif apps and not websites:
        chosen = apps
        detected = TargetType.APP.value
    else:
        chosen = websites if websites else apps
        detected = TargetType.WEBSITE.value if websites else TargetType.APP.value

    return {
        "items": chosen,
        "apps": apps,
        "websites": websites,
        "detected_target_type": detected,
    }


def create_app(
    *,
    db: Optional[Database] = None,
    scheduler: Optional[SchedulerEngine] = None,
    app_blocker: Optional[AppBlocker] = None,
    web_blocker: Optional[WebBlockerProxy] = None,
    win_proxy: Optional[WinProxyManager] = None,
    wallpaper_engine: Optional[WallpaperEngine] = None,
    notifier: Optional[PopupNotifier] = None,
    autostart_manager: Optional[WindowsAutoStartManager] = None,
    blocked_log: Optional[BlockedActivityLog] = None,
    db_path: Optional[Path | str] = None,
    dry_run_proxy: bool = False,
    dev_mode_override: Optional[bool] = None,
    desktop_focus_callback: Optional[Callable[[], bool]] = None,
) -> FastAPI:
    """Construct a FastAPI application wired to Airlock's v1.0 core engine."""
    owns_db = db is None
    runtime_db = db if db is not None else Database(db_path=db_path)
    runtime_log = blocked_log if blocked_log is not None else BlockedActivityLog()

    scoped_dir = (
        Path(db_path).resolve().parent if db_path is not None else None
    )
    default_backup_path = scoped_dir / "proxy_backup.json" if scoped_dir else None
    default_wp_out = scoped_dir / "routine_wallpaper.png" if scoped_dir else None
    default_wp_bg = scoped_dir / "custom_wallpaper_bg.png" if scoped_dir else None
    default_wp_bak = scoped_dir / "original_wallpaper.json" if scoped_dir else None

    runtime_win_proxy = (
        win_proxy
        if win_proxy is not None
        else WinProxyManager(
            backup_path=default_backup_path,
            dry_run=dry_run_proxy,
        )
    )
    runtime_notifier = (
        notifier
        if notifier is not None
        else PopupNotifier(headless=dry_run_proxy)
    )
    runtime_wallpaper = (
        wallpaper_engine
        if wallpaper_engine is not None
        else WallpaperEngine(
            output_path=default_wp_out,
            custom_bg_path=default_wp_bg,
            backup_json_path=default_wp_bak,
            apply_to_os=(not dry_run_proxy),
        )
    )
    runtime_autostart = (
        autostart_manager
        if autostart_manager is not None
        else WindowsAutoStartManager(dry_run=dry_run_proxy)
    )
    runtime_web_blocker = (
        web_blocker
        if web_blocker is not None
        else WebBlockerProxy(blocked_log=runtime_log)
    )
    runtime_app_blocker = (
        app_blocker
        if app_blocker is not None
        else AppBlocker(blocked_log=runtime_log, notifier=runtime_notifier)
    )
    runtime_scheduler = (
        scheduler
        if scheduler is not None
        else SchedulerEngine(
            db=runtime_db,
            web_blocker=runtime_web_blocker,
            app_blocker=runtime_app_blocker,
            win_proxy=runtime_win_proxy,
            wallpaper_engine=runtime_wallpaper,
            notifier=runtime_notifier,
            autostart_manager=runtime_autostart,
            dev_mode_override=dev_mode_override,
        )
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if owns_db:
                if dry_run_proxy:
                    runtime_win_proxy.restore()
                runtime_notifier.stop()
                runtime_db.close()

    app = FastAPI(
        title="Airlock v1.0 Control API",
        description="Local REST API for Airlock Desktop Website & Application Blocker.",
        version=APP_VERSION,
        lifespan=lifespan,
    )

    app.state.db = runtime_db
    app.state.scheduler = runtime_scheduler
    app.state.app_blocker = runtime_app_blocker
    app.state.web_blocker = runtime_web_blocker
    app.state.win_proxy = runtime_win_proxy
    app.state.wallpaper_engine = runtime_wallpaper
    app.state.notifier = runtime_notifier
    app.state.autostart_manager = runtime_autostart
    app.state.blocked_log = runtime_log
    app.state.desktop_focus_callback = desktop_focus_callback

    # ------------------------------------------------------------------
    # Structured Domain Exception Handlers
    # ------------------------------------------------------------------

    @app.exception_handler(EntityNotFoundError)
    async def _handle_not_found(_req: Request, exc: EntityNotFoundError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": str(exc)},
        )

    @app.exception_handler(EntityConflictError)
    async def _handle_conflict(_req: Request, exc: EntityConflictError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": str(exc)},
        )

    @app.exception_handler(LockViolationError)
    async def _handle_locked(_req: Request, exc: LockViolationError) -> JSONResponse:
        # Deliverable 4: Strict Mode No-Weaken enforcement returns 403 Forbidden
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"detail": str(exc)},
        )

    @app.exception_handler(ValueError)
    async def _handle_value_error(_req: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={"detail": str(exc)},
        )

    # ------------------------------------------------------------------
    # Health, Desktop Focus, Favicon & Live Status
    # ------------------------------------------------------------------

    @app.get("/api/health", tags=["System"])
    async def get_health() -> dict[str, str]:
        return {"status": "ok", "version": APP_VERSION}

    @app.post("/api/desktop/focus", tags=["System"])
    async def focus_desktop_window() -> dict[str, bool]:
        cb = getattr(app.state, "desktop_focus_callback", None)
        if callable(cb):
            return {"focused": bool(cb())}
        return {"focused": False}

    @app.get("/favicon.ico", include_in_schema=False)
    async def serve_favicon() -> Response:
        ico_path = config.ICON_ICO_PATH
        if ico_path.exists():
            return FileResponse(
                str(ico_path),
                media_type="image/x-icon",
                headers={"Cache-Control": "public, max-age=86400"},
            )
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/api/status", response_model=LiveStatus, tags=["Status"])
    async def get_live_status() -> LiveStatus:
        return runtime_scheduler.get_status()

    @app.get("/api/system/info", tags=["System"])
    async def get_system_info() -> dict[str, Any]:
        res = runtime_wallpaper.get_resolution()
        return {
            "version": APP_VERSION,
            "is_frozen": config.IS_FROZEN,
            "db_path": str(runtime_db.db_path),
            "log_path": str(config.LOG_PATH),
            "restore_script_path": str(config.RESTORE_SCRIPT_PATH),
            "wallpaper_path": str(runtime_wallpaper.output_path),
            "proxy_address": runtime_win_proxy.proxy_address,
            "proxy_tamper_guard_interval_sec": config.PROXY_TAMPER_CHECK_INTERVAL_SEC,
            "autostart_command": build_autostart_command(),
            "screen_resolution": f"{res[0]}x{res[1]}",
            "bundled_earth_available": config.resolve_bundled_custom_wallpaper() is not None,
            "safety_note": "Taskmgr.exe and regedit.exe remain protected and unblocked in v1.0 for exam-week PC safety.",
        }

    # ------------------------------------------------------------------
    # Settings & Auto-Start
    # ------------------------------------------------------------------

    @app.get("/api/settings", response_model=AppSettings, tags=["Settings"])
    async def get_settings() -> AppSettings:
        return runtime_scheduler.get_settings()

    @app.put("/api/settings", response_model=AppSettings, tags=["Settings"])
    @app.patch("/api/settings", response_model=AppSettings, tags=["Settings"])
    async def update_settings(payload: AppSettingsUpdate) -> AppSettings:
        return runtime_scheduler.update_settings(payload)

    # ------------------------------------------------------------------
    # Dynamic Routine Wallpaper & Floating Pop-up Alerts
    # ------------------------------------------------------------------

    @app.get("/api/wallpaper/preview", tags=["Wallpaper"])
    async def preview_wallpaper() -> Response:
        out_path = runtime_scheduler.refresh_wallpaper(force_apply_os=False)
        if out_path is None or not out_path.exists():
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content={"detail": "Unable to render wallpaper preview."},
            )
        return FileResponse(
            str(out_path),
            media_type="image/png",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @app.post("/api/wallpaper/apply", tags=["Wallpaper"])
    async def apply_wallpaper_now() -> dict[str, Any]:
        out_path = runtime_scheduler.refresh_wallpaper(force_apply_os=True)
        res = runtime_wallpaper.get_resolution()
        return {
            "applied": out_path is not None and out_path.exists(),
            "path": str(out_path) if out_path else "",
            "resolution": [res[0], res[1]],
        }

    @app.post("/api/wallpaper/restore", tags=["Wallpaper"])
    async def restore_original_wallpaper() -> dict[str, bool]:
        restored = runtime_wallpaper.restore_original_wallpaper()
        return {"restored": restored}

    @app.post("/api/wallpaper/reset-earth", tags=["Wallpaper"])
    async def reset_to_earth_wallpaper() -> AppSettings:
        runtime_wallpaper.reset_to_bundled_earth()
        return runtime_scheduler.update_settings(
            AppSettingsUpdate(
                wallpaper_theme="custom_image",
                wallpaper_custom_image="",
            )
        )

    @app.post("/api/wallpaper/custom-image", tags=["Wallpaper"])
    async def upload_custom_wallpaper_bg(payload: CustomWallpaperUpload) -> AppSettings:
        raw = payload.data_url.strip()
        if "," in raw and raw.startswith("data:"):
            raw = raw.split(",", 1)[1]
        try:
            image_bytes = base64.b64decode(raw, validate=False)
        except Exception as exc:
            raise ValueError("Invalid base64 image data.") from exc
        if len(image_bytes) < 32 or len(image_bytes) > 25 * 1024 * 1024:
            raise ValueError("Image size must be between 32 bytes and 25 MB.")
        saved_bg = runtime_wallpaper.save_custom_background(image_bytes)
        return runtime_scheduler.update_settings(
            AppSettingsUpdate(
                wallpaper_theme="custom_image",
                wallpaper_custom_image=str(saved_bg),
            )
        )

    @app.post("/api/notifications/test", tags=["Notifications"])
    async def test_popup_notification(payload: NotificationTestRequest) -> dict[str, Any]:
        if payload.kind == "break":
            sent = runtime_notifier.notify_break_started(
                break_name="Break Time!",
                duration_label="15m",
                next_task="Physics Revision",
                force=True,
            )
        else:
            sent = runtime_notifier.notify_focus_started(
                task_name="Physics Revision",
                duration_label="1h 30m",
                rule_summary="Distractions Blocklist",
                force=True,
            )
        return {"triggered": sent is not None, "kind": payload.kind}

    # ------------------------------------------------------------------
    # Rule Lists CRUD
    # ------------------------------------------------------------------

    @app.get("/api/lists", response_model=list[RuleList], tags=["Lists"])
    async def list_rule_lists(
        target_type: Optional[TargetType] = Query(default=None),
        mode: Optional[ListMode] = Query(default=None),
    ) -> list[RuleList]:
        items = runtime_db.list_rule_lists()
        if target_type is not None:
            items = [i for i in items if i.target_type == target_type]
        if mode is not None:
            items = [i for i in items if i.mode == mode]
        return items

    @app.post(
        "/api/lists",
        response_model=RuleList,
        status_code=status.HTTP_201_CREATED,
        tags=["Lists"],
    )
    async def create_rule_list(payload: RuleListCreate) -> RuleList:
        return runtime_scheduler.create_rule_list(payload)

    @app.get("/api/lists/{list_id}", response_model=RuleList, tags=["Lists"])
    async def get_rule_list(list_id: int) -> RuleList:
        return runtime_db.get_rule_list(list_id)

    @app.put("/api/lists/{list_id}", response_model=RuleList, tags=["Lists"])
    @app.patch("/api/lists/{list_id}", response_model=RuleList, tags=["Lists"])
    async def update_rule_list(list_id: int, payload: RuleListUpdate) -> RuleList:
        return runtime_scheduler.update_rule_list(list_id, payload)

    @app.delete("/api/lists/{list_id}", tags=["Lists"])
    async def delete_rule_list(list_id: int) -> dict[str, int]:
        runtime_scheduler.delete_rule_list(list_id)
        return {"deleted": list_id}

    # ------------------------------------------------------------------
    # Weekly Schedules CRUD
    # ------------------------------------------------------------------

    @app.get("/api/schedules", response_model=list[Schedule], tags=["Schedules"])
    async def list_schedules() -> list[Schedule]:
        return runtime_db.list_schedules()

    @app.post(
        "/api/schedules",
        response_model=Schedule,
        status_code=status.HTTP_201_CREATED,
        tags=["Schedules"],
    )
    async def create_schedule(payload: ScheduleCreate) -> Schedule:
        return runtime_scheduler.create_schedule(payload)

    @app.get("/api/schedules/{schedule_id}", response_model=Schedule, tags=["Schedules"])
    async def get_schedule(schedule_id: int) -> Schedule:
        return runtime_db.get_schedule(schedule_id)

    @app.put("/api/schedules/{schedule_id}", response_model=Schedule, tags=["Schedules"])
    @app.patch("/api/schedules/{schedule_id}", response_model=Schedule, tags=["Schedules"])
    async def update_schedule(schedule_id: int, payload: ScheduleUpdate) -> Schedule:
        return runtime_scheduler.update_schedule(schedule_id, payload)

    @app.delete("/api/schedules/{schedule_id}", tags=["Schedules"])
    async def delete_schedule(schedule_id: int) -> dict[str, int]:
        runtime_scheduler.delete_schedule(schedule_id)
        return {"deleted": schedule_id}

    # ------------------------------------------------------------------
    # Quick Timed Blocks & Override
    # ------------------------------------------------------------------

    @app.get("/api/quick-blocks", response_model=list[QuickBlock], tags=["Quick Blocks"])
    async def list_active_quick_blocks() -> list[QuickBlock]:
        return runtime_scheduler.get_status().active_quick_blocks

    @app.post(
        "/api/quick-blocks",
        response_model=QuickBlock,
        status_code=status.HTTP_201_CREATED,
        tags=["Quick Blocks"],
    )
    async def start_quick_block(payload: QuickBlockCreate) -> QuickBlock:
        return runtime_scheduler.start_quick_block(payload)

    @app.post(
        "/api/quick-blocks/{qb_id}/extend",
        response_model=QuickBlock,
        tags=["Quick Blocks"],
    )
    async def extend_quick_block(qb_id: int, payload: QuickBlockExtend) -> QuickBlock:
        return runtime_scheduler.extend_quick_block(qb_id, payload)

    @app.delete("/api/quick-blocks/{qb_id}", tags=["Quick Blocks"])
    async def stop_quick_block(qb_id: int) -> dict[str, int]:
        runtime_scheduler.stop_quick_block(qb_id)
        return {"stopped": qb_id}

    @app.post("/api/dev/override-stop", tags=["Dev Mode"])
    async def dev_override_stop() -> dict[str, int]:
        return runtime_scheduler.dev_override_stop()

    # ------------------------------------------------------------------
    # Running Apps Scanner & Live Blocked Activity Log
    # ------------------------------------------------------------------

    @app.get(
        "/api/system/running-apps",
        response_model=list[RunningAppInfo],
        tags=["System"],
    )
    async def get_running_apps(
        include_protected: bool = Query(default=False),
    ) -> list[RunningAppInfo]:
        return runtime_app_blocker.list_running_apps(
            include_protected=include_protected
        )

    @app.post("/api/system/resolve-drop", tags=["System"])
    async def resolve_dropped_items(payload: ResolveDropRequest) -> dict[str, Any]:
        return _resolve_dropped_payload(payload)

    @app.get(
        "/api/logs/blocked",
        response_model=list[BlockedEntry],
        tags=["Observability"],
    )
    async def get_blocked_logs(
        limit: int = Query(default=100, ge=1, le=config.BLOCKED_LOG_MAX_ENTRIES),
    ) -> list[BlockedEntry]:
        return runtime_log.list_recent(limit=limit)

    @app.delete("/api/logs/blocked", tags=["Observability"])
    async def clear_blocked_logs() -> dict[str, bool]:
        runtime_log.clear()
        return {"cleared": True}

    # ------------------------------------------------------------------
    # Decoupled Static UI Hosting
    # ------------------------------------------------------------------

    ui_dir = config.UI_DIR
    if ui_dir.exists():
        app.mount("/ui", StaticFiles(directory=str(ui_dir)), name="ui")

    @app.get("/", include_in_schema=False)
    async def serve_dashboard() -> Response:
        index_file = ui_dir / "index.html"
        if index_file.exists():
            return FileResponse(
                str(index_file),
                headers={"Cache-Control": "no-cache"},
            )
        return JSONResponse({"message": "Airlock API running. UI assets not found."})

    return app
