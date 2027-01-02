"""Unified entry point for Airlock (Native Desktop App by default, `--headless` for CLI server)."""

from __future__ import annotations

import os
import sys


def _ensure_valid_stdio() -> None:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


_ensure_valid_stdio()

import argparse
import asyncio
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

import httpx
import uvicorn

from airlock import config
from airlock.api.server import create_app
from airlock.core.app_blocker import AppBlocker
from airlock.core.db import Database
from airlock.core.scheduler import SchedulerEngine
from airlock.core.web_blocker import BlockedActivityLog, WebBlockerProxy
from airlock.core.win_proxy import WinProxyManager, generate_restore_network_bat


def configure_logging(log_path: Optional[Path] = None) -> logging.Logger:
    """Configure structured console + rotating file logging (`logs/airlock.log`)."""
    _ensure_valid_stdio()
    config.ensure_runtime_dirs()
    target_log = log_path if log_path is not None else config.LOG_PATH
    target_log.parent.mkdir(parents=True, exist_ok=True)

    fmt = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)-22s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger("airlock")
    root.setLevel(logging.INFO)
    for h in list(root.handlers):
        try:
            h.close()
        except Exception:
            pass
    root.handlers.clear()

    file_handler = RotatingFileHandler(
        filename=str(target_log),
        maxBytes=config.LOG_MAX_BYTES,
        backupCount=config.LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    if not config.IS_FROZEN and sys.stdout is not None:
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setFormatter(fmt)
        root.addHandler(console_handler)

    return root


async def run_daemon(
    *,
    api_host: str = config.API_HOST,
    api_port: int = config.API_PORT,
    proxy_host: str = config.PROXY_HOST,
    proxy_port: int = config.PROXY_PORT,
    db_path: Optional[Path] = None,
    dry_run_proxy: bool = False,
    verify_mode: bool = False,
) -> int:
    """Start all Airlock subsystems on a single asyncio loop (headless mode) and shut down cleanly."""
    logger = configure_logging()
    config.ensure_runtime_dirs()

    if not config.RESTORE_SCRIPT_PATH.exists():
        generate_restore_network_bat(config.RESTORE_SCRIPT_PATH)

    logger.info(
        "Starting Airlock (DEV_MODE=%s, API=%s:%d, Proxy=%s:%d, Verify=%s)",
        config.DEV_MODE,
        api_host,
        api_port,
        proxy_host,
        proxy_port,
        verify_mode,
    )

    db = Database(db_path=db_path)
    blocked_log = BlockedActivityLog()
    win_proxy = WinProxyManager(
        proxy_host=proxy_host,
        proxy_port=proxy_port,
        dry_run=dry_run_proxy,
    )
    win_proxy.install_exit_handlers()
    win_proxy.recover_if_stale_on_startup()

    web_blocker = WebBlockerProxy(
        host=proxy_host,
        port=proxy_port,
        blocked_log=blocked_log,
    )
    app_blocker = AppBlocker(blocked_log=blocked_log)
    scheduler = SchedulerEngine(
        db=db,
        web_blocker=web_blocker,
        app_blocker=app_blocker,
        win_proxy=win_proxy,
    )

    fastapi_app = create_app(
        db=db,
        scheduler=scheduler,
        app_blocker=app_blocker,
        web_blocker=web_blocker,
        win_proxy=win_proxy,
        blocked_log=blocked_log,
    )

    uv_config = uvicorn.Config(
        app=fastapi_app,
        host=api_host,
        port=api_port,
        log_config=None,
        log_level="warning" if verify_mode else "info",
        access_log=not verify_mode,
    )
    uv_server = uvicorn.Server(uv_config)
    uv_task: Optional[asyncio.Task[None]] = None

    exit_code = 0
    try:
        await web_blocker.start()
        if web_blocker.bound_port != proxy_port:
            win_proxy.proxy_port = web_blocker.bound_port
            win_proxy.proxy_address = f"{proxy_host}:{web_blocker.bound_port}"

        await app_blocker.start()
        await scheduler.start()

        uv_task = asyncio.create_task(uv_server.serve())

        if verify_mode:
            exit_code = await _execute_smoke_verification(
                uv_server=uv_server,
                api_host=api_host,
                api_port=api_port,
                proxy_host=proxy_host,
                proxy_port=web_blocker.bound_port,
                logger=logger,
            )
            uv_server.should_exit = True

        await uv_task
    except KeyboardInterrupt:
        logger.info("KeyboardInterrupt received; initiating graceful shutdown.")
    except Exception as exc:
        logger.exception("Fatal daemon error: %s", exc)
        exit_code = 1
    finally:
        logger.info("Shutting down Airlock subsystems...")
        uv_server.should_exit = True
        if uv_task is not None and not uv_task.done():
            try:
                await asyncio.wait_for(uv_task, timeout=5.0)
            except (asyncio.TimeoutError, TimeoutError, asyncio.CancelledError):
                uv_task.cancel()
                await asyncio.gather(uv_task, return_exceptions=True)

        await scheduler.stop()
        await app_blocker.stop()
        await web_blocker.stop()
        win_proxy.restore()
        db.close()
        logger.info("Airlock shutdown complete (Windows proxy restored).")
        for handler in list(logger.handlers):
            try:
                handler.flush()
                handler.close()
            except Exception:
                pass
            logger.removeHandler(handler)

    return exit_code


async def _execute_smoke_verification(
    *,
    uv_server: uvicorn.Server,
    api_host: str,
    api_port: int,
    proxy_host: str,
    proxy_port: int,
    logger: logging.Logger,
) -> int:
    """Wait for Uvicorn & Proxy readiness, run live HTTP checks, and trigger clean exit."""
    for _ in range(50):
        if uv_server.started:
            break
        await asyncio.sleep(0.1)
    else:
        logger.error("Verification failed: API server did not start within 5s.")
        return 1

    actual_api_port = api_port
    if uv_server.servers and uv_server.servers[0].sockets:
        actual_api_port = int(uv_server.servers[0].sockets[0].getsockname()[1])

    base_url = f"http://{api_host}:{actual_api_port}"
    async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
        health = await client.get(f"{base_url}/api/health")
        if health.status_code != 200 or health.json().get("status") != "ok":
            logger.error("Verification failed: /api/health returned %s", health.status_code)
            return 1

        status_resp = await client.get(f"{base_url}/api/status")
        if status_resp.status_code != 200:
            logger.error("Verification failed: /api/status returned %s", status_resp.status_code)
            return 1

        ui_resp = await client.get(f"{base_url}/")
        if ui_resp.status_code != 200 or "AIRLOCK" not in ui_resp.text:
            logger.error("Verification failed: Dashboard UI did not render cleanly.")
            return 1

        fav_resp = await client.get(f"{base_url}/favicon.ico")
        if fav_resp.status_code not in (200, 204):
            logger.error("Verification failed: /favicon.ico returned %s", fav_resp.status_code)
            return 1

    async with httpx.AsyncClient(
        proxy=f"http://{proxy_host}:{proxy_port}", timeout=5.0, trust_env=False
    ) as proxy_client:
        self_check = await proxy_client.get(f"http://{proxy_host}:{proxy_port}/")
        if self_check.status_code != 200:
            logger.error("Verification failed: Proxy self-check returned %s", self_check.status_code)
            return 1

    logger.info(
        "Verification PASSED: API (%s:%d), UI, Favicon, DB (WAL), and Proxy (%s:%d) verified.",
        api_host,
        actual_api_port,
        proxy_host,
        proxy_port,
    )
    return 0


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Airlock Windows Website & App Blocker")
    parser.add_argument("--api-host", default=config.API_HOST)
    parser.add_argument("--api-port", type=int, default=config.API_PORT)
    parser.add_argument("--proxy-host", default=config.PROXY_HOST)
    parser.add_argument("--proxy-port", type=int, default=config.PROXY_PORT)
    parser.add_argument(
        "--db-path",
        type=Path,
        default=None,
        help="Optional custom SQLite database file path.",
    )
    parser.add_argument(
        "--dry-run-proxy",
        action="store_true",
        help="Simulate Windows HKCU Registry proxy updates without modifying OS settings.",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run background daemon and local web API without opening the native desktop window.",
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Start silently minimized in the Windows System Tray (used by Windows Auto-Start).",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Run automated headless startup, self-check, and graceful shutdown verification.",
    )
    parser.add_argument(
        "--verify-desktop",
        action="store_true",
        help="Run automated native WebView2 desktop window & system tray verification.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    if args.verify or args.headless:
        return asyncio.run(
            run_daemon(
                api_host=args.api_host,
                api_port=args.api_port,
                proxy_host=args.proxy_host,
                proxy_port=args.proxy_port,
                db_path=args.db_path,
                dry_run_proxy=args.dry_run_proxy,
                verify_mode=args.verify,
            )
        )

    from airlock.desktop_app import AirlockDesktopApp, SingleInstanceGuard, configure_desktop_logging, notify_existing_instance_to_focus

    logger = configure_desktop_logging()
    mutex_name = (
        f"{config.SINGLE_INSTANCE_MUTEX_NAME}_Verify_{os.getpid()}"
        if args.verify_desktop and args.api_port == 0
        else config.SINGLE_INSTANCE_MUTEX_NAME
    )
    guard = SingleInstanceGuard(mutex_name=mutex_name)
    if not guard.acquire():
        logger.info("Airlock is already running; focusing existing desktop window.")
        notify_existing_instance_to_focus(
            api_host=args.api_host,
            api_port=args.api_port,
            window_title=config.WINDOW_TITLE,
        )
        return 0

    try:
        app = AirlockDesktopApp(
            api_host=args.api_host,
            api_port=args.api_port,
            proxy_host=args.proxy_host,
            proxy_port=args.proxy_port,
            db_path=args.db_path,
            dry_run_proxy=args.dry_run_proxy,
            start_minimized=args.minimized,
            verify_desktop=args.verify_desktop,
        )
        return app.run()
    finally:
        guard.release()


if __name__ == "__main__":
    raise SystemExit(main())
