# Airlock v1.0 — Exam-Ready Release

**Airlock** is a strict, Cold Turkey-inspired standalone Windows desktop website and application blocker built for daily study & exam-week reliability.

It runs as a native dark-mode Windows desktop application (`Airlock.exe`) powered by Edge WebView2 (`pywebview`) with a Google Calendar-style visual weekly scheduler, a dynamic desktop routine wallpaper engine (`Pillow` + Win32), floating borderless focus/break pop-up alerts, System Tray integration (`pystray`), exam-safe **Strict Mode** (`403` No-Weaken enforcement + 2-second Proxy Tamper Guard), an async local HTTP/HTTPS forward proxy (`127.0.0.1:8766`, zero custom root certificates), a low-overhead `psutil` process blocker, and SQLite WAL persistence.

---

## Quick Launch — Standalone Windows App (`Airlock.exe`)

A ready-to-run standalone build (no terminal window, no browser tab) is packaged at:

```text
dist\Airlock\Airlock.exe
```

1. **Double-click `dist\Airlock\Airlock.exe`** to open Airlock (or double-click **`create_desktop_shortcut.vbs`** to add **Airlock** shortcuts to your Desktop and Start Menu).
2. **Minimize to System Tray**: Clicking the window's `X` button hides Airlock to the Windows System Tray so active locks stay enforced.
3. **Rebuild `Airlock.exe` from Source**:
   ```powershell
   .\build_exe.bat
   ```

---

## Key v1.0 Features

- **Visual 7-Day Weekly Scheduler (`Mon`–`Sun`, `00:00`–`24:00`)**:
  - Interactive hourly calendar grid with a live current-time horizontal indicator line across today's column.
  - Click any time slot (or `+ Add Block`) to create or edit **Focus Blocks** (Website/App Blocklists or Whitelists) or **Break Time** slots with custom color tags and cross-midnight support (`23:00`–`02:00`).
- **Dynamic Routine Desktop Wallpaper Engine**:
  - Renders a crisp DPI-aware dark wallpaper placing today's chronological routine on a translucent glass **right-hand panel (~33% width)** so desktop icons on the left remain completely unobstructed.
  - Highlights the currently active block (`NOW ACTIVE` + glowing border), dims completed blocks, shows daily progress, supports dark presets or custom uploaded background images, and updates automatically via `SystemParametersInfoW` on boot, schedule edits, and block/break transitions.
- **Floating Focus & Break Pop-up Cards**:
  - Non-activating borderless Win32 layered dark cards at the bottom-right corner (auto-dismiss in 6s or on click) for **Focus Block Started**, **Break Started**, **5-Minute Heads-Up**, and **Blocked App Closed**, plus instant test buttons in UI Settings.
- **Exam-Safe Strict Mode & Proxy Tamper Guard**:
  - Enabled by default (`STRICT_MODE = True`, `DEV_MODE = False`); can only be toggled in **Settings** when **no** block is currently active.
  - While locked, FastAPI enforces `403 Forbidden` against stopping, deleting, shortening, or disabling active blocks, removing items from active blocklists, or disabling Strict Mode, while allowing tightening (adding blocked items or `+15m`/`+30m`/`+1h` lock extensions).
  - System Tray **Quit Airlock** is disabled while locked (`Locked until HH:MM`), and **Proxy Tamper Guard** verifies Windows `HKCU` proxy settings every 2 seconds and immediately re-applies them if manually disabled.
  - **Windows Startup Auto-Run**: Toggle in Settings registers `Airlock.exe --minimized` under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` to boot straight into the System Tray and refresh today's routine wallpaper.
  - **Exam-Week Safety Boundary**: `Taskmgr.exe` and `regedit.exe` remain protected against accidental PC lockouts, and `restore_network.bat` is bundled right beside `Airlock.exe`.

---

## Run from Python Source (3 Steps)

```powershell
# 1. Install dependencies
python -m pip install -r requirements.txt

# 2. Launch native desktop app (or pass --headless for server-only mode on http://127.0.0.1:8765)
python run_airlock.py

# 3. Emergency proxy reset (if PC loses power mid-block)
.\restore_network.bat
```

---

## Automated Testing & Verification

```powershell
# Run the full automated pytest suite
python -m pytest -v

# Run standalone Airlock.exe native WebView2 + Tray + Wallpaper smoke test
.\dist\Airlock\Airlock.exe --verify-desktop
```

See [ARCHITECTURE.md](./ARCHITECTURE.md) and [PROGRESS.md](./PROGRESS.md) for system design and engineering logs.
