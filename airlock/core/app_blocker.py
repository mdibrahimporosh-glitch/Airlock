"""Crash-safe `psutil` process monitor and application blocker for Windows."""

from __future__ import annotations

import asyncio
import logging
import ntpath
import os
import threading
from typing import Callable, Iterable, Optional, Sequence

import psutil

from airlock import config
from airlock.core.models import ListMode, RunningAppInfo, TargetType, normalize_app_name
from airlock.core.notifier import PopupNotifier
from airlock.core.web_blocker import ActiveListRule, BlockedActivityLog, RuleDecision

logger = logging.getLogger("airlock.app_blocker")

# Comprehensive set of critical Windows kernel, session, shell, security, driver,
# console, and sync processes that Airlock MUST NEVER terminate under any mode.
PROTECTED_SYSTEM_PROCESSES: frozenset[str] = frozenset(
    name.lower()
    for name in {
        # Kernel & pseudo-processes
        "system",
        "system idle process",
        "idle",
        "registry",
        "secure system",
        "memory compression",
        # Session, logon, service control, RPC, core subsystems
        "smss.exe",
        "csrss.exe",
        "wininit.exe",
        "winlogon.exe",
        "services.exe",
        "lsass.exe",
        "lsaiso.exe",
        "svchost.exe",
        "fontdrvhost.exe",
        "dwm.exe",
        "sihost.exe",
        "taskhostw.exe",
        "dllhost.exe",
        "conhost.exe",
        "drvinst.exe",
        "spoolsv.exe",
        "audiodg.exe",
        "dashost.exe",
        "wmiprvse.exe",
        "wudfhost.exe",
        "unsecapp.exe",
        "vds.exe",
        "vssvc.exe",
        "msiexec.exe",
        "trustedinstaller.exe",
        "tiworker.exe",
        "wuauclt.exe",
        "usoclient.exe",
        "mousocoreworker.exe",
        "lsm.exe",
        "sppsvc.exe",
        # Windows Shell, Desktop, UWP host, Input, Settings
        "explorer.exe",
        "userinit.exe",
        "logonui.exe",
        "lockapp.exe",
        "runtimebroker.exe",
        "applicationframehost.exe",
        "shellexperiencehost.exe",
        "startmenuexperiencehost.exe",
        "searchhost.exe",
        "searchindexer.exe",
        "searchapp.exe",
        "searchprotocolhost.exe",
        "searchfilterhost.exe",
        "textinputhost.exe",
        "ctfmon.exe",
        "backgroundtaskhost.exe",
        "systemsettings.exe",
        "systemsettingsbroker.exe",
        "taskmgr.exe",
        "regedit.exe",
        "mmc.exe",
        "consent.exe",
        "werfault.exe",
        "wermgr.exe",
        "widgets.exe",
        "widgetservice.exe",
        "phoneexperiencehost.exe",
        "crossdeviceservice.exe",
        # Windows Security, Defender, Firewall, SmartScreen
        "msmpeng.exe",
        "nissrv.exe",
        "securityhealthservice.exe",
        "securityhealthsystray.exe",
        "mpcmdrun.exe",
        "mpdefendercoreservice.exe",
        "smartscreen.exe",
        "sgrmbroker.exe",
        "aggregatorhost.exe",
        # Graphics, Audio, Network & Hardware service daemons
        "wlanext.exe",
        "nvcontainer.exe",
        "nvdisplay.container.exe",
        "igfxcuiservice.exe",
        "igfxem.exe",
        "atiesrxx.exe",
        "atieclxx.exe",
        "rtkauduservice64.exe",
        # Terminals, shells, Python host & OneDrive sync
        "cmd.exe",
        "powershell.exe",
        "pwsh.exe",
        "windowsterminal.exe",
        "openconsole.exe",
        "python.exe",
        "pythonw.exe",
        "py.exe",
        "airlock.exe",
        "msedgewebview2.exe",
        "onedrive.exe",
        "filecoauth.exe",
    }
)


def _compute_windows_dir_prefixes() -> tuple[str, ...]:
    win_root = ntpath.normpath(os.environ.get("SystemRoot", r"C:\Windows")).lower().rstrip("\\")
    sys32 = f"{win_root}\\system32"
    syswow64 = f"{win_root}\\syswow64"
    winsxs = f"{win_root}\\winsxs"
    sysapps = f"{win_root}\\systemapps"
    immersive = f"{win_root}\\immersivecontrolpanel"
    return (
        win_root,
        sys32,
        syswow64,
        winsxs,
        sysapps,
        immersive,
        r"c:\windows",
        r"c:\windows\system32",
        r"c:\windows\syswow64",
        r"c:\windows\winsxs",
        r"c:\program files\windows defender",
        r"c:\programdata\microsoft\windows defender",
    )


_WINDOWS_ROOTS = _compute_windows_dir_prefixes()


def _is_under_directory(exe_norm: str, dir_prefix: str) -> bool:
    return exe_norm == dir_prefix or exe_norm.startswith(dir_prefix + "\\")


def is_system32_or_syswow64_path(exe_path: Optional[str]) -> bool:
    """Return True if `exe_path` resides in `System32`, `SysWOW64`, or `WinSxS`."""
    if not exe_path:
        return False
    norm = ntpath.normpath(exe_path).lower()
    win_root = ntpath.normpath(os.environ.get("SystemRoot", r"C:\Windows")).lower().rstrip("\\")
    protected_subdirs = (
        f"{win_root}\\system32",
        f"{win_root}\\syswow64",
        f"{win_root}\\winsxs",
        r"c:\windows\system32",
        r"c:\windows\syswow64",
        r"c:\windows\winsxs",
    )
    return any(_is_under_directory(norm, p) for p in protected_subdirs)


def is_windows_os_path(exe_path: Optional[str]) -> bool:
    """Return True if `exe_path` resides anywhere under `C:\\Windows` or Defender directories."""
    if not exe_path:
        return False
    norm = ntpath.normpath(exe_path).lower()
    return any(_is_under_directory(norm, root) for root in _WINDOWS_ROOTS)


def collect_self_protected_pids(own_pid: Optional[int] = None) -> set[int]:
    """Return Airlock's own PID, parent PID, and reachable ancestor PIDs."""
    base_pid = own_pid if own_pid is not None else os.getpid()
    protected: set[int] = {0, 4, base_pid}
    try:
        ppid = os.getppid()
        if ppid > 0:
            protected.add(ppid)
    except OSError:
        pass

    try:
        proc = psutil.Process(base_pid)
        for parent in proc.parents():
            protected.add(parent.pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
        pass
    return protected


def evaluate_process_action(
    *,
    pid: int,
    name: Optional[str],
    exe_path: Optional[str],
    rules: Sequence[ActiveListRule],
    protected_pids: set[int],
) -> RuleDecision:
    """Pure safety + policy evaluator deciding whether a process may continue running.

    Safety invariants enforced unconditionally before rule matching:
    1. PIDs <= 4 or in `protected_pids` (Airlock & parent chain) are NEVER blocked.
    2. `PROTECTED_SYSTEM_PROCESSES` are NEVER blocked in either mode.
    3. `System32` / `SysWOW64` processes are NEVER blocked unless explicitly named
       by the user in an active `BLOCKLIST` (and still not in `PROTECTED_SYSTEM_PROCESSES`).
    4. In `WHITELIST` mode, any `C:\\Windows\\` OS binary or process with unreadable
       kernel/service path is implicitly protected to keep Windows stable.
    """
    if pid <= 4 or pid in protected_pids:
        return RuleDecision(allowed=True)

    raw_name = (name or "").strip().lower()
    if not raw_name and exe_path:
        raw_name = ntpath.basename(exe_path).strip().lower()
    if not raw_name:
        return RuleDecision(allowed=True)

    if raw_name in PROTECTED_SYSTEM_PROCESSES:
        return RuleDecision(allowed=True)

    norm_name = normalize_app_name(raw_name) or raw_name
    if norm_name in PROTECTED_SYSTEM_PROCESSES:
        return RuleDecision(allowed=True)

    app_rules = [r for r in rules if r.target_type == TargetType.APP]
    if not app_rules:
        return RuleDecision(allowed=True)

    in_sys32 = is_system32_or_syswow64_path(exe_path)
    in_windows = is_windows_os_path(exe_path)

    # 1. Check active App Blocklists (union).
    # Note: System32/SysWOW64 non-critical apps (e.g. notepad.exe) are ONLY matched here
    # when explicitly listed in an active blocklist and NOT in PROTECTED_SYSTEM_PROCESSES.
    for rule in app_rules:
        if rule.mode == ListMode.BLOCKLIST and norm_name in rule.items:
            return RuleDecision(
                allowed=False,
                reason=f"Blocked by app blocklist '{rule.list_name}'",
                task_name=rule.task_name,
                list_name=rule.list_name,
                remaining_seconds=rule.remaining_seconds,
            )

    # 2. Check active App Whitelists (conjunction).
    # Critical safety: Never kill System32/SysWOW64/Windows OS processes or inaccessible
    # elevated service processes merely because they aren't in a user app whitelist.
    whitelists = [r for r in app_rules if r.mode == ListMode.WHITELIST]
    if whitelists:
        if in_sys32 or in_windows or not exe_path:
            return RuleDecision(allowed=True)
        for rule in whitelists:
            if norm_name not in rule.items:
                return RuleDecision(
                    allowed=False,
                    reason=f"Not permitted by active app whitelist '{rule.list_name}'",
                    task_name=rule.task_name,
                    list_name=rule.list_name,
                    remaining_seconds=rule.remaining_seconds,
                )

    return RuleDecision(allowed=True)


class AppBlocker:
    """Monitors running processes via `psutil` every 1.5s and terminates disallowed apps."""

    def __init__(
        self,
        *,
        blocked_log: Optional[BlockedActivityLog] = None,
        scan_interval_sec: float = config.APP_SCAN_INTERVAL_SEC,
        own_pid: Optional[int] = None,
        process_iter_fn: Optional[Callable[[], Iterable[Any]]] = None,
        notifier: Optional[PopupNotifier] = None,
    ) -> None:
        self.blocked_log = blocked_log if blocked_log is not None else BlockedActivityLog()
        self.scan_interval_sec = scan_interval_sec
        self._own_pid = own_pid if own_pid is not None else os.getpid()
        self._protected_pids = collect_self_protected_pids(self._own_pid)
        self._process_iter_fn = process_iter_fn
        self.notifier = notifier

        self._rules_lock = threading.Lock()
        self._rules: tuple[ActiveListRule, ...] = ()
        self._task: Optional[asyncio.Task[None]] = None
        self._stop_event: Optional[asyncio.Event] = None

    @property
    def protected_pids(self) -> set[int]:
        return set(self._protected_pids)

    def set_rules(self, rules: Sequence[ActiveListRule]) -> None:
        app_only = tuple(r for r in rules if r.target_type == TargetType.APP)
        with self._rules_lock:
            self._rules = app_only

    def get_rules(self) -> tuple[ActiveListRule, ...]:
        with self._rules_lock:
            return self._rules

    def _iter_processes(self) -> Iterable[Any]:
        if self._process_iter_fn is not None:
            return self._process_iter_fn()
        return psutil.process_iter(["pid", "ppid", "name", "exe"])

    def scan_once(self) -> list[str]:
        """Perform one crash-safe process scan, terminating disallowed apps.

        Returns a list of terminated normalized `.exe` names.
        """
        rules = self.get_rules()
        if not rules:
            return []

        terminated: list[str] = []
        logged_this_tick: set[str] = set()

        try:
            iterator = self._iter_processes()
        except (psutil.Error, OSError):
            return []

        # Refresh live child/descendant PIDs (e.g., WebView2 renderer tree)
        live_protected_pids = set(self._protected_pids)
        try:
            own_proc = psutil.Process(self._own_pid)
            for child in own_proc.children(recursive=True):
                live_protected_pids.add(child.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            pass

        for proc in iterator:
            try:
                info = getattr(proc, "info", None)
                if isinstance(info, dict):
                    pid = int(info.get("pid") or proc.pid)
                    ppid = info.get("ppid")
                    name = info.get("name")
                    exe_path = info.get("exe")
                else:
                    pid = int(proc.pid)
                    ppid = proc.ppid()
                    name = proc.name()
                    exe_path = proc.exe()

                # Also protect direct child helper processes of Airlock itself if any.
                if ppid == self._own_pid:
                    continue

                decision = evaluate_process_action(
                    pid=pid,
                    name=name,
                    exe_path=exe_path,
                    rules=rules,
                    protected_pids=live_protected_pids,
                )
                if decision.allowed:
                    continue

                target_name = normalize_app_name(name or "") or (name or f"pid:{pid}").lower()
                proc.terminate()
                terminated.append(target_name)
                logger.info(
                    "Terminated blocked process %s (PID=%s) [%s]",
                    target_name,
                    pid,
                    decision.reason,
                )
                if target_name not in logged_this_tick:
                    logged_this_tick.add(target_name)
                    self.blocked_log.record(
                        target_type=TargetType.APP,
                        target=target_name,
                        reason=decision.reason,
                        active_task=decision.task_name,
                    )
                    if self.notifier is not None:
                        rem_min = (
                            max(1, int(round(decision.remaining_seconds / 60.0)))
                            if decision.remaining_seconds is not None
                            else None
                        )
                        self.notifier.notify_blocked_app_closed(
                            app_name=target_name,
                            task_name=decision.task_name or "Active Focus Block",
                            remaining_minutes=rem_min,
                        )
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
                continue

        return terminated

    def list_running_apps(self, include_protected: bool = False) -> list[RunningAppInfo]:
        """Return deduplicated currently running `.exe` applications for the UI app picker."""
        grouped: dict[str, dict[str, Any]] = {}
        try:
            iterator = self._iter_processes()
        except (psutil.Error, OSError):
            return []

        # Refresh live child/descendant PIDs (e.g., WebView2 renderer tree)
        live_protected_pids = set(self._protected_pids)
        try:
            own_proc = psutil.Process(self._own_pid)
            for child in own_proc.children(recursive=True):
                live_protected_pids.add(child.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            pass

        for proc in iterator:
            try:
                info = getattr(proc, "info", None)
                if isinstance(info, dict):
                    pid = int(info.get("pid") or proc.pid)
                    name = info.get("name") or ""
                    exe_path = info.get("exe") or ""
                else:
                    pid = int(proc.pid)
                    name = proc.name() or ""
                    exe_path = proc.exe() or ""

                norm_name = normalize_app_name(name)
                if not norm_name:
                    continue

                is_prot = (
                    pid <= 4
                    or pid in live_protected_pids
                    or norm_name in PROTECTED_SYSTEM_PROCESSES
                    or is_windows_os_path(exe_path)
                    or not exe_path
                )
                if is_prot and not include_protected:
                    continue

                entry = grouped.get(norm_name)
                if entry is None:
                    grouped[norm_name] = {
                        "name": norm_name,
                        "exe_path": exe_path,
                        "pids": [pid],
                        "is_protected": is_prot,
                    }
                else:
                    entry["pids"].append(pid)
                    if not entry["exe_path"] and exe_path:
                        entry["exe_path"] = exe_path
                    if is_prot:
                        entry["is_protected"] = True
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
                continue

        result = [
            RunningAppInfo(
                name=v["name"],
                exe_path=v["exe_path"],
                pids=sorted(v["pids"]),
                is_protected=bool(v["is_protected"]),
            )
            for v in grouped.values()
        ]
        result.sort(key=lambda item: item.name)
        return result

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop())
        logger.info("Airlock App Blocker started (interval=%.1fs).", self.scan_interval_sec)

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        logger.info("Airlock App Blocker stopped.")

    async def _run_loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                await asyncio.to_thread(self.scan_once)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # pragma: no cover
                logger.exception("AppBlocker scan error: %s", exc)
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.scan_interval_sec
                )
            except (asyncio.TimeoutError, TimeoutError):
                continue
            except asyncio.CancelledError:
                break
