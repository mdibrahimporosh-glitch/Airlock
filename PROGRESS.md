# Airlock Development Progress & Engineering Log

## Milestone 1: Core Stability First (Completed)
- [x] SQLite WAL persistence (`airlock/core/db.py`), strict Pydantic models (`airlock/core/models.py`), pure domain matcher (`airlock/core/domain_matcher.py`)
- [x] Async HTTP/HTTPS `CONNECT` forward proxy (`airlock/core/web_blocker.py`) & `HKCU` proxy manager (`airlock/core/win_proxy.py`) + `restore_network.bat`
- [x] Crash-safe 1.5s `psutil` process blocker (`airlock/core/app_blocker.py`) & 1.0s dual-clock scheduler (`airlock/core/scheduler.py`)

## Milestone 2: Native Windows Desktop App (`Airlock.exe`) & System Tray (Completed)
- [x] Native `pywebview` Edge WebView2 desktop window (`airlock/desktop_app.py`) with dark DWM titlebar (`1050x700` min), `pystray` System Tray, `X` minimize-to-tray, and Win32 Named Mutex Single-Instance Guard
- [x] Programmatic lock icons (`assets/airlock.ico`, `assets/airlock.png`), `/favicon.ico`, PyInstaller `--onedir --noconsole` packaging (`airlock.spec`, `build_exe.bat`), and `create_desktop_shortcut.vbs`

## Milestone 3: Airlock v1.0 (Exam-Ready Release)
- [x] **Visual Weekly Scheduler & Modern Sidebar UI (`airlock/ui/`)**:
  - 5-tab sidebar desktop layout: *Dashboard & Quick Lock*, *Weekly Schedule (7-day `00:00`–`24:00` visual grid with live current-time line, modal editor, color tags, and cross-midnight rendering)*, *Blocklists & Whitelists*, *Wallpaper & Alerts*, and *Settings*
- [x] **Dynamic Routine Desktop Wallpaper Engine (`airlock/core/wallpaper_engine.py`)**:
  - Physical DPI-aware screen resolution detection (`GetDeviceCaps` `DESKTOPHORZRES`/`DESKTOPVERTZRES`), unobstructed left ~65% desktop icon area, right-hand ~33% translucent dark glass routine card (`NOW ACTIVE` glow border, dimmed completed blocks, progress bar, empty-day card, dark themes + custom background upload), automatic `SystemParametersInfoW` updates, and original wallpaper backup/restore
- [x] **Sleek Floating Focus & Break Pop-up Alerts (`airlock/core/notifier.py`)**:
  - Non-activating borderless topmost Win32 `UpdateLayeredWindow` pre-multiplied BGRA cards on a dedicated daemon queue/thread (auto-dismiss in 6s or on click) for Focus Start, Break Start, 5-Minute Heads-Up, Blocked App Closed, and UI Test buttons
- [x] **Exam-Safe Strict Mode, Proxy Tamper Guard & Windows Auto-Start**:
  - Switched default runtime to `STRICT_MODE = True` (`DEV_MODE = False`), persisted in `app_settings` table and toggleable ONLY while no block is active
  - Backend `403 Forbidden` No-Weaken lock enforcement while allowing tightening (adding blocked items or extending active Quick Blocks via `/api/quick-blocks/{id}/extend`)
  - Disabled System Tray `Quit Airlock` while locked (`Locked until HH:MM`)
  - 2-second `WinProxyManager.enforce_active()` Proxy Tamper Guard preserving pre-block `proxy_backup.json`
  - `WindowsAutoStartManager` (`airlock/core/autostart.py`) managing `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` -> `"...\Airlock.exe" --minimized`
  - Preserved `Taskmgr.exe` & `regedit.exe` protection in `PROTECTED_SYSTEM_PROCESSES` for exam-week PC safety
- [x] Run full `pytest` verification suite (`111 passed, 0 warnings`), rebuild `dist/Airlock/Airlock.exe` v1.0, and execute standalone `.exe` smoke verification
