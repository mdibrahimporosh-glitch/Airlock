# Airlock Architecture

**Airlock** is a strict, Cold Turkey-inspired desktop website and application blocker for Windows built with Python, `asyncio`, `psutil`, SQLite (WAL), and FastAPI. Its primary engineering goal is **crash-safe, leak-free, bypass-resistant core stability** with a strictly decoupled REST API and minimal web control panel.

---

## 1. Design Principles

1. **Core Decoupling**: All blocking, scheduling, persistence, and OS integration reside in `airlock/core/`. The REST layer (`airlock/api/`) and zero-build web UI (`airlock/ui/`) communicate strictly over documented interfaces and HTTP JSON endpoints so the UI can be completely replaced without touching core logic.
2. **Zero MITM / No Custom Root Certificates**: HTTPS blocking operates at the HTTP `CONNECT` tunnel layer on a local async forward proxy (`127.0.0.1:8766`). No TLS interception or root CA installation is performed.
3. **Fail-Safe Network & OS Hygiene**:
   - Windows `HKCU` Internet Settings proxy values are backed up to `data/proxy_backup.json` prior to enabling Airlock's proxy, restored automatically when no website rules are active or upon process exit (`atexit`, `SIGINT`, `SIGTERM`), and recoverable at startup if a prior session was hard-killed.
   - A standalone `restore_network.bat` emergency script is generated in the repository root.
   - Multi-layered process protection ensures critical Windows processes, `System32`/`SysWOW64` binaries, and Airlock's own process tree are never terminated—even in strict App Whitelist mode.
4. **Monotonic Restriction (Conjunction Model)**: Every active blocking rule acts as an independent gate in series. A domain or application is permitted if and only if **every** currently active rule permits it:
   - Multiple active **Blocklists** block the **union** of their items.
   - An active **Whitelist** permits **only** its listed items.
   - Combining an active **Whitelist** with a **Blocklist** permits only whitelisted items that are not in the blocklist.
   - Multiple active **Whitelists** permit only their **intersection**, ensuring a newly added block can never weaken an already-active whitelist.

---

## 2. Repository Structure

```text
Airlock/
├── ARCHITECTURE.md               # System design, concurrency, and safety specification
├── PROGRESS.md                   # Implementation log & engineering decisions
├── README.md                     # Quickstart, Airlock.exe guide, and emergency recovery
├── requirements.txt              # Runtime, desktop GUI, packaging, and test dependencies
├── airlock.spec                  # PyInstaller --onedir --noconsole build specification
├── build_exe.bat                 # Automated Airlock.exe build & asset staging script
├── create_desktop_shortcut.vbs   # One-click Desktop & Start Menu shortcut creator
├── restore_network.bat           # Emergency Windows Registry proxy reset script
├── run_airlock.py                # Unified entry point (Desktop GUI default, --headless CLI)
├── assets/
│   ├── airlock.ico               # Multi-resolution minimalist lock icon (EXE, window, favicon)
│   └── airlock.png               # 256x256 system tray lock icon
├── airlock/
│   ├── __init__.py
│   ├── config.py                 # PyInstaller _MEIPASS & writable path resolution + config
│   ├── desktop_app.py            # Native pywebview Edge WebView2 window, pystray, mutex guard
│   ├── icon_assets.py            # Programmatic Pillow high-DPI lock icon generator
│   ├── core/
│   │   ├── __init__.py
│   │   ├── models.py             # Strict Pydantic v2 validation & DTO schemas
│   │   ├── db.py                 # Thread-safe SQLite WAL persistence (lists, schedules, quick_blocks, app_settings)
│   │   ├── domain_matcher.py     # Pure hostname normalization & subdomain matching
│   │   ├── win_proxy.py          # Windows Registry HKCU proxy backup/toggle, 2s Tamper Guard & WinINet notify
│   │   ├── web_blocker.py        # Async HTTP/HTTPS CONNECT proxy + blocked activity ring buffer
│   │   ├── app_blocker.py        # Safe psutil 1.5s process monitor & terminator (protects Taskmgr/regedit/WebView2)
│   │   ├── scheduler.py          # 1s schedule/quick-block evaluator, Strict Mode 403 lock guard, wallpaper/alert triggers
│   │   ├── wallpaper_engine.py   # DPI-aware Pillow routine wallpaper renderer & Win32 SystemParametersInfoW applier
│   │   ├── notifier.py           # Non-activating Win32 UpdateLayeredWindow floating bottom-right notification cards
│   │   └── autostart.py          # HKCU\...\Run Startup Auto-Run helper (Airlock.exe --minimized)
│   ├── api/
│   │   ├── __init__.py
│   │   └── server.py             # FastAPI REST API, /favicon.ico, /api/desktop/focus, & UI mount
│   └── ui/
│       ├── index.html            # Zero-build functional dashboard
│       ├── styles.css            # Clean, minimal styling with DEV MODE banner
│       └── app.js                # Vanilla JS REST client
├── dist/Airlock/                 # Built standalone Windows desktop app (Airlock.exe)
├── data/                         # Runtime SQLite WAL DB (airlock.db) & proxy_backup.json
├── logs/                         # Rotating structured log output (airlock.log)
└── tests/                        # Automated pytest verification suite (111 tests)
    ├── test_domain_matcher.py
    ├── test_scheduler_and_rules.py
    ├── test_app_blocker.py
    ├── test_web_proxy.py
    ├── test_api_e2e.py
    ├── test_smoke_runtime.py
    ├── test_desktop_wrapper.py
    └── test_v1_features.py
```

---

## 3. Concurrency & Runtime Lifecycle

```mermaid
flowchart TD
    Entry["run_airlock.py (Main Asyncio Event Loop)"] --> DB["SQLite WAL Database (Thread-Local + Write RLock)"]
    Entry --> WinProxy["Windows Proxy Manager (winreg + WinINet + Backup)"]
    Entry --> Scheduler["Scheduler Loop (1.0s tick)"]
    Entry --> Proxy["Async Web Proxy (127.0.0.1:8766)"]
    Entry --> AppBlocker["App Blocker Loop (1.5s tick via psutil)"]
    Entry --> API["FastAPI / Uvicorn Server (127.0.0.1:8765)"]

    DB <--> Scheduler
    DB <--> API
    Scheduler -->|"Immutable EffectivePolicy"| Proxy
    Scheduler -->|"Immutable EffectivePolicy"| AppBlocker
    Scheduler -->|"Auto Enable / Restore"| WinProxy
    Proxy -->|"Push Blocked Event"| RingBuffer["In-Memory Ring Buffer (maxlen=100)"]
    AppBlocker -->|"Push Blocked Event"| RingBuffer
    RingBuffer --> API
```

### SQLite Concurrency Guarantees (`airlock/core/db.py`)
- Initialized with `PRAGMA journal_mode=WAL;`, `PRAGMA foreign_keys=ON;`, `PRAGMA synchronous=NORMAL;`, and `PRAGMA busy_timeout=30000;`.
- Uses per-thread cached `sqlite3.Connection` handles for lock-free concurrent WAL reads, paired with an explicit `threading.RLock` and `BEGIN IMMEDIATE` transactions for all writes to prevent SQLite deferred-upgrade deadlocks (`database is locked`).
- Tracks all opened thread connections for deterministic cleanup on shutdown (preventing Windows file-handle locking during teardown and tests).

---

## 4. Component Specifications

### 4.1 Domain Matcher (`airlock/core/domain_matcher.py`)
- **Normalization**: Strips URL schemes (`http://`, `https://`), credentials, paths, query strings, ports, leading wildcard prefixes (`*.`), leading/trailing dots, and lowercases ASCII/IDNA hostnames. Supports IPv4 and bracketed IPv6 (`[::1]:8765`).
- **Loopback Bypass**: Always implicitly permits `localhost`, `*.localhost`, `127.0.0.0/8` (including `127.0.0.1`), and `::1` so Airlock's API and UI remain reachable even under an empty Website Whitelist.
- **Boundary-Safe Matching**: Rule `youtube.com` (or `*.youtube.com`) matches `youtube.com` and any dot-separated subdomain (`www.youtube.com`, `m.youtube.com`), while strictly rejecting partial suffix collisions (`myyoutube.com`, `notyoutube.com`).

### 4.2 Async Web Blocker Proxy (`airlock/core/web_blocker.py`)
- Listens on `127.0.0.1:8766` via `asyncio.start_server`.
- **HTTP Requests**: Parses request line and `Host` header. If blocked, returns an HTTP `403 Forbidden` HTML block page displaying the blocked domain, active task/rule name, and remaining lock duration. If allowed, strips proxy-hop headers, forwards upstream, and streams bidirectional bytes.
- **HTTPS `CONNECT` Tunnels**: Parses `CONNECT host:port HTTP/1.1`. If blocked, immediately writes `HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n` and closes cleanly. If allowed, connects upstream with `PROXY_CONNECT_TIMEOUT_SEC`, sends `HTTP/1.1 200 Connection Established\r\n\r\n`, and relays full-duplex encrypted TCP streams.
- **Socket Safety**: Every stream read/write/close is guarded against `ConnectionResetError`, `BrokenPipeError`, ` ConnectionAbortedError`, `TimeoutError`, `asyncio.IncompleteReadError`, `asyncio.CancelledError`, and general `OSError`, ensuring half-closed sockets and client disconnects never leak descriptors or emit unhandled loop exceptions.

### 4.3 Application Process Blocker (`airlock/core/app_blocker.py`)
- Polls `psutil.process_iter(['pid', 'ppid', 'name', 'exe'])` every `1.5s`.
- **Safety Invariants**:
  1. Never targets Airlock's own PID, parent PID, or current Python interpreter hosting Airlock.
  2. Never targets `PROTECTED_SYSTEM_PROCESSES` (comprehensive set covering Windows kernel/session processes, shells, audio/network/display subsystems, security services, and terminal hosts).
  3. Never targets executables inside `C:\Windows\System32`, `C:\Windows\SysWOW64`, or `C:\Windows\WinSxS` unless an executable is **both** absent from `PROTECTED_SYSTEM_PROCESSES` **and** explicitly named by the user in an active `blocklist` (e.g., `notepad.exe` or `calc.exe`). In `whitelist` mode, all `C:\Windows\` system binaries are implicitly protected.
  4. Wraps every process inspection and `terminate()` call in `try/except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError)`.

### 4.4 Scheduler & No-Weaken Lock Engine (`airlock/core/scheduler.py`)
- Evaluates active rules every `1.0s`:
  - **Weekly Schedules**: Supports day-of-week sets (`0=Mon .. 6=Sun`), `HH:MM` start/end times, cross-midnight wrap-around windows (e.g., `23:00–02:00`, evaluated against both current day's start and previous day's spillover), and non-blocking `break` entries.
  - **Quick Timed Blocks**: Tracks countdowns using **both** UTC target time (`ends_at_utc`) and persisted monotonic elapsed time (`elapsed_seconds`), computing `remaining = max(0, min(utc_remaining, monotonic_remaining))` so neither sleep/hibernate nor backward clock drift leaves blocks stuck indefinitely.
- **No-Weaken Enforcement (`DEV_MODE = False`)**:
  - While any block is active and `DEV_MODE` is `False`, the backend rejects mutations that weaken active enforcement:
    - Stopping or deleting an active Quick Block (`423 Locked`).
    - Disabling, deleting, shortening, or converting an active Weekly Schedule into a break (`423 Locked`).
    - Deleting an active Rule List, flipping its mode/target type, removing items from an active Blocklist, or adding items to an active Whitelist (`423 Locked`).
  - Adding items to an active Blocklist, removing items from an active Whitelist, or starting additional blocks remains permitted (tightening only).
  - When `DEV_MODE = True`, an explicit Dev Override Stop endpoint (`/api/dev/override-stop`) and unlocked mutations remain available for safe local testing, accompanied by a prominent UI warning badge.
