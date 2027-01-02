# Airlock Development Progress & Engineering Log

## Milestone 1: Core Stability First (Completed)
- [x] SQLite WAL persistence (`airlock/core/db.py`), strict Pydantic models (`airlock/core/models.py`), pure domain matcher (`airlock/core/domain_matcher.py`)
- [x] Async HTTP/HTTPS `CONNECT` forward proxy (`airlock/core/web_blocker.py`) & `HKCU` proxy manager (`airlock/core/win_proxy.py`) + `restore_network.bat`
- [x] Crash-safe 1.5s `psutil` process blocker (`airlock/core/app_blocker.py`) & 1.0s dual-clock scheduler (`airlock/core/scheduler.py`)

## Milestone 2: Native Windows Desktop App (`Airlock.exe`) & System Tray (Completed)
- [x] Native `pywebview` Edge WebView2 desktop window (`airlock/desktop_app.py`) with dark DWM titlebar (`1050x700` min), `pystray` System Tray, `X` minimize-to-tray, and Win32 Named Mutex Single-Instance Guard
- [x] Programmatic lock icons (`assets/airlock.ico`, `assets/airlock.png`), `/favicon.ico`, PyInstaller `--onedir --noconsole` packaging (`airlock.spec`, `build_exe.bat`), and `create_desktop_shortcut.vbs`

## Milestone 3: Airlock v1.0 (Exam-Ready Release — Backed Up on `origin/main`)
- [x] **Visual Weekly Scheduler & Modern Sidebar UI (`airlock/ui/`)**:
  - 5-tab sidebar desktop layout: *Dashboard & Quick Lock*, *Weekly Schedule (7-day `00:00`–`24:00` visual grid with live current-time line, modal editor, color tags, and cross-midnight rendering)*, *Blocklists & Whitelists*, *Wallpaper & Alerts*, and *Settings*
- [x] **Dynamic Routine Desktop Wallpaper Engine (`airlock/core/wallpaper_engine.py`)**:
  - Physical DPI-aware screen resolution detection (`GetDeviceCaps` `DESKTOPHORZRES`/`DESKTOPVERTZRES`), unobstructed left desktop icon area, right-hand translucent dark glass routine card, automatic `SystemParametersInfoW` updates, and original wallpaper backup/restore
- [x] **Sleek Floating Focus & Break Pop-up Alerts (`airlock/core/notifier.py`)**:
  - Non-activating borderless topmost Win32 `UpdateLayeredWindow` pre-multiplied BGRA cards on a dedicated daemon queue/thread (auto-dismiss in 6s or on click) for Focus Start, Break Start, 5-Minute Heads-Up, Blocked App Closed, and UI Test buttons
- [x] **Exam-Safe Strict Mode, Proxy Tamper Guard & Windows Auto-Start**:
  - Default `STRICT_MODE = True` (`DEV_MODE = False`), persisted in `app_settings` and toggleable ONLY while no block is active
  - Backend `403 Forbidden` No-Weaken lock enforcement while allowing tightening (adding blocked items or extending active Quick Blocks via `/api/quick-blocks/{id}/extend`)
  - Disabled System Tray `Quit Airlock` while locked, 2-second `WinProxyManager.enforce_active()` Proxy Tamper Guard, and `WindowsAutoStartManager` (`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`)
  - Verified `111 passed` pytest suite and backed up clean v1.0 release permanently to GitHub `origin/main`

## Milestone 4: Higgsfield Dark Halftone & Chamfered Tactile UI + Earth Routine Wallpaper (`feat/higgsfield-ui`)
- [x] **Higgsfield-Style Dark Neo-Brutalist / Cyber-Tactile Design System (`airlock/ui/`, `airlock/icon_assets.py`)**:
  - Pure OLED `#000000` canvas, `#0E0E11` / `#16161A` elevated cards, crisp `1px` `#26262C` 45° chamfered cut-corners (`top-right` & `bottom-left`), `#D9FF00` neon acid-lime primary CTAs with tactile 3D bottom bevel (`inset 0 -5px 0 #8EA600`), custom ultra-thin dark WebView2 scrollbars, matching `#09090B` DWM titlebar, and chamfered `#D9FF00` `.ico`/`.png` application icons
  - Idle-sleeping GPU-friendly full-bleed halftone dot-matrix `<canvas>` background reacting to cursor proximity (~110px radius) with `#D9FF00` lime & `#22D3EE` micro-sparkles
- [x] **Relatable 12-Hour AM/PM Time Everywhere**:
  - Human-friendly 12-hour AM/PM formatting (`12:00 AM`, `6:00 AM`, `2:00 PM`, `9:00 PM`) across the Weekly Schedule Y-axis time gutter (with `12H / 24H` toggle defaulting to `12H AM/PM`), schedule blocks, 12-hour AM/PM modal pickers, Dashboard release times (`Locked until 6:30 PM` / `Tue, Jan 5 at 10:00 PM`), Blocked Activity Log, Win32 Floating Pop-up Alerts, and Desktop Routine Wallpaper while preserving 24h internal DB/API compatibility
  - Automatic Weekly Schedule auto-scroll to the live current-time indicator line
- [x] **Effortless Quick Lock, Drag & Drop Everywhere & Interactive Schedule Tools**:
  - One-click chamfered duration chips (`30m`, `1h`, `2h`, `4h`, `Until Midnight`, `1 Day`, `3 Days`, `7 Days`), `Days / Hours / Mins` tactile stepper, `Until Date & Time` 12h picker, live preview sentence, Strict Mode > 6h chamfered confirmation modal, and Hero card glowing progress bar + instant `+15M` / `+1H` extend buttons
  - Native drag-and-drop of `.exe` files, `.lnk` Windows shortcuts (`[MS-SHLLINK]` binary + Squirrel `--processStart` target resolution via `resolve_lnk_bytes` and `/api/system/resolve-drop`), `.url` bookmarks, and browser URLs directly onto any Saved List card or Rule Editor, plus 1-click **Quick-Add Distraction Packs** (`Social Media`, `YouTube & Shorts`, `Gaming`, `News/Entertainment`) and searchable Running Apps picker
  - Interactive Weekly Schedule vertical click-and-drag painting (15m snap + live AM/PM tooltip), drag-to-move day/time, bottom-edge drag-to-resize, draggable top **Preset Chips** (`Deep Study`, `Revision`, `Mock Test`, `Break`), and 1-click **Copy Day to Week**
- [x] **Custom Earth Space Routine Wallpaper Overlay & Wallpaper Studio (`airlock/core/wallpaper_engine.py`)**:
  - Bundled `assets/custom_wallpaper.jpg` as default DPI-aware LANCZOS `cover`-fitted background keeping left desktop icons and the bottom-center Earth globe sharp and unobstructed
  - Right / Upper-Right (`~29%` width) semi-transparent dark chamfered glass routine panel (`rgba(10, 10, 14, 0.78)`, `#26262C` chamfered border, `#D9FF00` progress bar, glowing `#D9FF00` `NOW ACTIVE` card, dimmed completed blocks, 12-hour AM/PM times)
  - Wallpaper Studio UI with live miniature desktop monitor preview, drag-and-drop custom image uploader, glass opacity slider (`25%`–`95%`), `Right Panel` / `Top-Right Compact` toggle, and tactile `#D9FF00` `APPLY TO DESKTOP NOW` CTA
- [x] Verified full `pytest` suite (`116 passed`), rebuilt standalone `dist/Airlock/Airlock.exe`, smoke-tested `--verify-desktop`, and pushed `feat/higgsfield-ui` to GitHub
