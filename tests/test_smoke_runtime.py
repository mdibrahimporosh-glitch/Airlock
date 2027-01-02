"""Runtime smoke tests for `run_airlock.py` and non-destructive Windows `winreg` read."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

from airlock.core.win_proxy import ProxySnapshot, WinProxyManager
import run_airlock


def test_real_windows_registry_proxy_read_non_destructive(tmp_path: Path) -> None:
    """Verify real `winreg` HKCU Internet Settings read executes cleanly on Windows."""
    mgr = WinProxyManager(
        backup_path=tmp_path / "backup.json",
        dry_run=(sys.platform != "win32"),
    )
    snap = mgr.read_current_settings()
    assert isinstance(snap, ProxySnapshot)
    assert snap.proxy_enable in (0, 1)


def test_run_airlock_verify_mode_clean_startup_and_shutdown(tmp_path: Path) -> None:
    """Launch `run_airlock.main` in `--verify` mode and confirm exit code 0 and WAL DB init."""
    temp_db = tmp_path / "smoke.db"
    rc = run_airlock.main(
        [
            "--verify",
            "--api-port",
            "0",
            "--proxy-port",
            "0",
            "--db-path",
            str(temp_db),
            "--dry-run-proxy",
        ]
    )
    assert rc == 0
    assert temp_db.exists()
