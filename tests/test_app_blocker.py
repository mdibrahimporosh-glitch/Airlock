"""Safety and resilience unit tests for `airlock/core/app_blocker.py`."""

from __future__ import annotations

import os
from typing import Optional

import psutil
import pytest

from airlock.core.app_blocker import (
    PROTECTED_SYSTEM_PROCESSES,
    AppBlocker,
    evaluate_process_action,
)
from airlock.core.models import ListMode, TargetType
from airlock.core.web_blocker import ActiveListRule, BlockedActivityLog


class FakeProc:
    def __init__(
        self,
        pid: int,
        name: str,
        exe: Optional[str],
        ppid: int = 100,
        raise_on_terminate: Optional[Exception] = None,
    ) -> None:
        self.pid = pid
        self.info = {"pid": pid, "ppid": ppid, "name": name, "exe": exe}
        self.terminated = False
        self._raise_on_terminate = raise_on_terminate

    def terminate(self) -> None:
        if self._raise_on_terminate is not None:
            raise self._raise_on_terminate
        self.terminated = True


class BrokenProc:
    """Simulates a process that vanishes or denies access mid-inspection."""

    def __init__(self, exc: Exception) -> None:
        self.pid = 99999
        self._exc = exc

    @property
    def info(self) -> dict[str, object]:
        raise self._exc


def _make_app_rule(mode: ListMode, items: list[str], name: str = "Focus Apps") -> ActiveListRule:
    return ActiveListRule(
        source_type="quick_block",
        source_id=1,
        task_name="Deep Work",
        list_id=1,
        list_name=name,
        mode=mode,
        target_type=TargetType.APP,
        items=tuple(items),
        remaining_seconds=600.0,
    )


@pytest.mark.parametrize(
    ("proc_name", "exe_path"),
    [
        ("System", None),
        ("csrss.exe", r"C:\Windows\System32\csrss.exe"),
        ("lsass.exe", r"C:\Windows\System32\lsass.exe"),
        ("svchost.exe", r"C:\Windows\System32\svchost.exe"),
        ("winlogon.exe", r"C:\Windows\System32\winlogon.exe"),
        ("dwm.exe", r"C:\Windows\System32\dwm.exe"),
        ("explorer.exe", r"C:\Windows\explorer.exe"),
        ("powershell.exe", r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"),
        ("cmd.exe", r"C:\Windows\System32\cmd.exe"),
        ("python.exe", r"C:\Python314\python.exe"),
        ("OneDrive.exe", r"C:\Users\MSI\AppData\Local\Microsoft\OneDrive\OneDrive.exe"),
        ("MsMpEng.exe", r"C:\ProgramData\Microsoft\Windows Defender\Platform\MsMpEng.exe"),
    ],
)
def test_protected_system_processes_never_targeted_in_any_mode(
    proc_name: str, exe_path: Optional[str]
) -> None:
    assert proc_name.lower() in PROTECTED_SYSTEM_PROCESSES

    strict_whitelist = [_make_app_rule(ListMode.WHITELIST, ["code.exe"])]
    hostile_blocklist = [_make_app_rule(ListMode.BLOCKLIST, [proc_name.lower()])]

    assert (
        evaluate_process_action(
            pid=2222,
            name=proc_name,
            exe_path=exe_path,
            rules=strict_whitelist,
            protected_pids={os.getpid()},
        ).allowed
        is True
    )
    assert (
        evaluate_process_action(
            pid=2222,
            name=proc_name,
            exe_path=exe_path,
            rules=hostile_blocklist,
            protected_pids={os.getpid()},
        ).allowed
        is True
    )


def test_airlock_own_pid_and_parent_never_targeted() -> None:
    own_pid = os.getpid()
    parent_pid = os.getppid()
    fake_custom_airlock = FakeProc(
        pid=own_pid,
        name="airlock_daemon.exe",
        exe=r"C:\Airlock\airlock_daemon.exe",
        ppid=parent_pid,
    )
    fake_parent = FakeProc(
        pid=parent_pid,
        name="launcher_host.exe",
        exe=r"C:\Launcher\launcher_host.exe",
        ppid=1,
    )
    fake_child = FakeProc(
        pid=77777,
        name="worker_helper.exe",
        exe=r"C:\Airlock\worker_helper.exe",
        ppid=own_pid,
    )
    fake_game = FakeProc(
        pid=88888,
        name="steam.exe",
        exe=r"C:\Program Files (x86)\Steam\steam.exe",
        ppid=500,
    )

    blocker = AppBlocker(
        own_pid=own_pid,
        process_iter_fn=lambda: [
            fake_custom_airlock,
            fake_parent,
            fake_child,
            fake_game,
        ],
    )
    blocker.set_rules([_make_app_rule(ListMode.WHITELIST, ["code.exe"])])
    killed = blocker.scan_once()

    assert fake_custom_airlock.terminated is False
    assert fake_parent.terminated is False
    assert fake_child.terminated is False
    assert fake_game.terminated is True
    assert killed == ["steam.exe"]


def test_system32_and_syswow64_protection_semantics() -> None:
    # Unlisted System32 / SysWOW64 utility MUST NOT be killed in strict Whitelist mode!
    whitelist = [_make_app_rule(ListMode.WHITELIST, ["obsidian.exe"])]
    assert (
        evaluate_process_action(
            pid=4321,
            name="custom_win_tool.exe",
            exe_path=r"C:\Windows\System32\custom_win_tool.exe",
            rules=whitelist,
            protected_pids={999},
        ).allowed
        is True
    )
    assert (
        evaluate_process_action(
            pid=4322,
            name="legacy32.exe",
            exe_path=r"C:\Windows\SysWOW64\legacy32.exe",
            rules=whitelist,
            protected_pids={999},
        ).allowed
        is True
    )

    # However, if user EXPLICITLY blacklists a non-critical utility (e.g. notepad.exe) in Blocklist mode,
    # it can be blocked while critical System32 processes (svchost.exe) still remain protected!
    blocklist = [_make_app_rule(ListMode.BLOCKLIST, ["notepad.exe", "svchost.exe"])]
    assert (
        evaluate_process_action(
            pid=5001,
            name="notepad.exe",
            exe_path=r"C:\Windows\System32\notepad.exe",
            rules=blocklist,
            protected_pids={999},
        ).allowed
        is False
    )
    assert (
        evaluate_process_action(
            pid=5002,
            name="svchost.exe",
            exe_path=r"C:\Windows\System32\svchost.exe",
            rules=blocklist,
            protected_pids={999},
        ).allowed
        is True
    )


def test_psutil_exception_resilience_and_blocked_log() -> None:
    discord = FakeProc(
        pid=6100,
        name="Discord.exe",
        exe=r"C:\Users\MSI\AppData\Local\Discord\Discord.exe",
    )
    vanished_on_kill = FakeProc(
        pid=6101,
        name="Spotify.exe",
        exe=r"C:\Users\MSI\AppData\Roaming\Spotify\Spotify.exe",
        raise_on_terminate=psutil.NoSuchProcess(6101),
    )
    denied_on_kill = FakeProc(
        pid=6102,
        name="ElevatedGame.exe",
        exe=r"C:\Games\ElevatedGame.exe",
        raise_on_terminate=psutil.AccessDenied(6102),
    )

    procs = [
        BrokenProc(psutil.NoSuchProcess(9001)),
        BrokenProc(psutil.AccessDenied(9002)),
        BrokenProc(psutil.ZombieProcess(9003)),
        discord,
        vanished_on_kill,
        denied_on_kill,
    ]
    log = BlockedActivityLog()
    blocker = AppBlocker(blocked_log=log, process_iter_fn=lambda: procs)
    blocker.set_rules(
        [
            _make_app_rule(
                ListMode.BLOCKLIST,
                ["discord.exe", "spotify.exe", "elevatedgame.exe"],
            )
        ]
    )

    terminated = blocker.scan_once()
    assert terminated == ["discord.exe"]
    assert discord.terminated is True
    entries = log.list_recent()
    assert len(entries) == 1
    assert entries[0].target == "discord.exe"
    assert entries[0].target_type == TargetType.APP

    # Also verify running apps scanner ignores broken processes without crashing
    running = blocker.list_running_apps()
    names = [a.name for a in running]
    assert "discord.exe" in names
