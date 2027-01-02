"use strict";

const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const DAY_FULL = [
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
  "Sunday",
];
const MONTH_SHORT = [
  "Jan", "Feb", "Mar", "Apr", "May", "Jun",
  "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
];
const WEEKDAY_JS_SHORT = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

const HOUR_HEIGHT = 52; // Matches CSS --hour-height: 52px

const DISTRACTION_PACKS = {
  social: {
    name: "Social Media Pack",
    target_type: "website",
    mode: "blocklist",
    items: [
      "instagram.com",
      "tiktok.com",
      "x.com",
      "twitter.com",
      "facebook.com",
      "reddit.com",
      "threads.net",
      "snapchat.com",
      "pinterest.com",
    ],
  },
  youtube: {
    name: "YouTube & Streaming Pack",
    target_type: "website",
    mode: "blocklist",
    items: [
      "youtube.com",
      "youtu.be",
      "twitch.tv",
      "netflix.com",
      "primevideo.com",
      "disneyplus.com",
    ],
  },
  gaming: {
    name: "Gaming Launchers Pack",
    target_type: "app",
    mode: "blocklist",
    items: [
      "steam.exe",
      "epicgameslauncher.exe",
      "riotclientservices.exe",
      "valorant.exe",
      "javaw.exe",
      "robloxplayerbeta.exe",
      "battle.net.exe",
      "discord.exe",
    ],
  },
  news: {
    name: "News & Entertainment Pack",
    target_type: "website",
    mode: "blocklist",
    items: [
      "reddit.com",
      "9gag.com",
      "buzzfeed.com",
      "tmz.com",
      "dailymail.co.uk",
      "cnn.com",
      "bbc.com",
      "espn.com",
    ],
  },
};

const state = {
  activeView: "dashboard",
  use24Hour: localStorage.getItem("airlock_use_24h") === "true" ? true : false, // Default 12H AM/PM!
  lists: [],
  schedules: [],
  settings: null,
  status: null,
  runningApps: [],
  alertTimer: null,
  calendarScrolledOnce: false,
  calInteraction: null,
  lastSchedulesSig: "",
  pendingStrictLockPayload: null,
  opacityDebounceTimer: null,
};

// ------------------------------------------------------------------
// Utility & Relatable 12-Hour AM/PM Time Helpers
// ------------------------------------------------------------------

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function getTodayPythonWeekday() {
  return (new Date().getDay() + 6) % 7;
}

function hhmmToMinutes(hhmm) {
  const [h, m] = String(hhmm || "00:00").split(":").map(Number);
  return (h || 0) * 60 + (m || 0);
}

function minutesToHhmm(mins) {
  const rounded = Math.round(mins);
  if (rounded >= 1440) return "23:59";
  const clamped = ((rounded % 1440) + 1440) % 1440;
  const h = Math.floor(clamped / 60);
  const m = clamped % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}

function snapMinutes15(mins) {
  return Math.max(0, Math.min(1440, Math.round(mins / 15) * 15));
}

function formatHhmm12h(hhmm) {
  const clean = String(hhmm || "00:00").trim();
  if (clean === "24:00") return "12:00 AM";
  const parts = clean.split(":");
  const h24 = (Number(parts[0]) || 0) % 24;
  const min = Number(parts[1]) || 0;
  const ampm = h24 < 12 ? "AM" : "PM";
  const h12 = h24 % 12 || 12;
  return `${h12}:${String(min).padStart(2, "0")} ${ampm}`;
}

function formatTimeDisplay(hhmm, force12h = false) {
  if (force12h || !state.use24Hour) {
    return formatHhmm12h(hhmm);
  }
  return String(hhmm || "00:00");
}

function formatDateObj12h(dt, includeDateAlways = false) {
  const h24 = dt.getHours();
  const min = dt.getMinutes();
  const timeStr = formatTimeDisplay(
    `${String(h24).padStart(2, "0")}:${String(min).padStart(2, "0")}`
  );
  const now = new Date();
  const sameDay =
    dt.getFullYear() === now.getFullYear() &&
    dt.getMonth() === now.getMonth() &&
    dt.getDate() === now.getDate();

  if (!includeDateAlways && sameDay) {
    return `Today at ${timeStr}`;
  }
  const wd = WEEKDAY_JS_SHORT[dt.getDay()];
  const mo = MONTH_SHORT[dt.getMonth()];
  return `${wd}, ${mo} ${dt.getDate()} at ${timeStr}`;
}

function formatDuration(seconds) {
  if (seconds === null || seconds === undefined) return "--:--";
  const s = Math.max(0, Math.round(Number(seconds)));
  const days = Math.floor(s / 86400);
  const hrs = Math.floor((s % 86400) / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const secs = s % 60;
  const pad = (n) => String(n).padStart(2, "0");
  if (days > 0) {
    return `${days}d ${pad(hrs)}:${pad(mins)}:${pad(secs)}`;
  }
  return hrs > 0
    ? `${pad(hrs)}:${pad(mins)}:${pad(secs)}`
    : `${pad(mins)}:${pad(secs)}`;
}

function formatMinutesBrief(totalMins) {
  const m = Math.max(1, Math.round(totalMins));
  const days = Math.floor(m / 1440);
  const hrs = Math.floor((m % 1440) / 60);
  const mins = m % 60;
  const parts = [];
  if (days > 0) parts.push(`${days}d`);
  if (hrs > 0) parts.push(`${hrs}h`);
  if (mins > 0 || parts.length === 0) parts.push(`${mins}m`);
  return parts.join(" ");
}

function showAlert(message, isError = false) {
  const box = document.getElementById("alert-box");
  box.textContent = message;
  box.className = `toast-bar ${isError ? "toast-error" : "toast-ok"}`;
  if (state.alertTimer) clearTimeout(state.alertTimer);
  state.alertTimer = setTimeout(() => {
    box.className = "toast-bar hidden";
  }, 5500);
}

async function apiRequest(path, options = {}) {
  const opts = {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  };
  const resp = await fetch(path, opts);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    let msg = data.detail || `Request failed (${resp.status})`;
    if (Array.isArray(msg)) {
      msg = msg.map((e) => e.msg || JSON.stringify(e)).join("; ");
    }
    throw new Error(msg);
  }
  return data;
}

// ------------------------------------------------------------------
// Subtle Interactive Halftone Dot-Matrix Canvas Background
// ------------------------------------------------------------------

function initHalftoneCanvas() {
  const canvas = document.getElementById("halftone-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  const SPACING = 22;
  const INTERACT_RADIUS = 112;
  let width = 0;
  let height = 0;
  let dpr = 1;
  let dots = [];
  let pointer = { x: -9999, y: -9999, active: false, energy: 0 };
  let rafId = null;

  function insideShieldMotif(nx, ny) {
    // Minimalist geometric halftone shield motif centered slightly right of workspace
    const dx = (nx - 0.58) / 0.24;
    const dy = (ny - 0.48) / 0.34;
    const dist = Math.hypot(dx, dy);
    if (dist > 1.0) return 0;
    const ring = Math.abs(dist - 0.72) < 0.09 ? 0.065 : 0;
    const core = dist < 0.42 ? 0.045 * (1 - dist / 0.42) : 0;
    return ring + core;
  }

  function rebuildGrid() {
    dpr = Math.min(2, window.devicePixelRatio || 1);
    width = window.innerWidth;
    height = window.innerHeight;
    canvas.width = Math.floor(width * dpr);
    canvas.height = Math.floor(height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    dots = [];
    for (let y = SPACING / 2; y < height; y += SPACING) {
      for (let x = SPACING / 2; x < width; x += SPACING) {
        const motif = insideShieldMotif(x / Math.max(1, width), y / Math.max(1, height));
        const seed = ((x * 37 + y * 17) % 100) / 100;
        dots.push({
          x,
          y,
          baseAlpha: 0.045 + motif,
          baseR: motif > 0.03 ? 1.35 : 1.0,
          isCyanSparkle: seed > 0.86,
          phase: seed * Math.PI * 2,
        });
      }
    }
    drawFrame(performance.now());
  }

  function drawFrame(now) {
    ctx.clearRect(0, 0, width, height);
    const rSq = INTERACT_RADIUS * INTERACT_RADIUS;
    const hasEnergy = pointer.energy > 0.01;

    for (let i = 0; i < dots.length; i++) {
      const d = dots[i];
      let boost = 0;
      if (hasEnergy) {
        const dx = d.x - pointer.x;
        const dy = d.y - pointer.y;
        const distSq = dx * dx + dy * dy;
        if (distSq < rSq) {
          const t = 1 - Math.sqrt(distSq) / INTERACT_RADIUS;
          const shimmer = 0.82 + 0.18 * Math.sin(now * 0.008 + d.phase);
          boost = t * t * pointer.energy * shimmer;
        }
      }

      if (boost > 0.025) {
        const radius = d.baseR + boost * 1.45;
        const alpha = Math.min(0.62, d.baseAlpha + boost * 0.48);
        ctx.fillStyle = d.isCyanSparkle
          ? `rgba(34, 211, 238, ${(alpha * 0.85).toFixed(3)})`
          : `rgba(217, 255, 0, ${alpha.toFixed(3)})`;
        ctx.beginPath();
        ctx.arc(d.x, d.y, radius, 0, Math.PI * 2);
        ctx.fill();
      } else {
        ctx.fillStyle = `rgba(255, 255, 255, ${d.baseAlpha.toFixed(3)})`;
        ctx.fillRect(d.x - d.baseR * 0.5, d.y - d.baseR * 0.5, d.baseR, d.baseR);
      }
    }

    pointer.energy *= 0.93;
    if (pointer.energy > 0.012) {
      rafId = requestAnimationFrame(drawFrame);
    } else {
      pointer.energy = 0;
      rafId = null;
    }
  }

  window.addEventListener("resize", rebuildGrid);
  window.addEventListener(
    "mousemove",
    (ev) => {
      pointer.x = ev.clientX;
      pointer.y = ev.clientY;
      pointer.energy = 1.0;
      if (!rafId) {
        rafId = requestAnimationFrame(drawFrame);
      }
    },
    { passive: true }
  );

  rebuildGrid();
}

// ------------------------------------------------------------------
// 12-Hour AM/PM Select Widget Wiring
// ------------------------------------------------------------------

function init12hSelectControls(hourSelId, minSelId, ampmGroupId, onChangeCb) {
  const hourSel = document.getElementById(hourSelId);
  const minSel = document.getElementById(minSelId);
  const ampmGroup = document.getElementById(ampmGroupId);
  if (!hourSel || !minSel || !ampmGroup) return;

  const hoursHtml = [];
  for (let h = 1; h <= 12; h++) {
    hoursHtml.push(`<option value="${h}">${h}</option>`);
  }
  hourSel.innerHTML = hoursHtml.join("");

  const minsHtml = [];
  for (let m = 0; m < 60; m += 5) {
    const mm = String(m).padStart(2, "0");
    minsHtml.push(`<option value="${mm}">${mm}</option>`);
  }
  minSel.innerHTML = minsHtml.join("");

  hourSel.addEventListener("change", onChangeCb);
  minSel.addEventListener("change", onChangeCb);
  ampmGroup.querySelectorAll(".ampm-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      ampmGroup.querySelectorAll(".ampm-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      onChangeCb();
    });
  });
}

function set12hControlFromHhmm(hourSelId, minSelId, ampmGroupId, hhmm) {
  const hourSel = document.getElementById(hourSelId);
  const minSel = document.getElementById(minSelId);
  const ampmGroup = document.getElementById(ampmGroupId);
  if (!hourSel || !minSel || !ampmGroup) return;

  const [rawH, rawM] = String(hhmm || "09:00").split(":").map(Number);
  const h24 = (rawH || 0) % 24;
  const m = rawM || 0;
  const ampm = h24 < 12 ? "AM" : "PM";
  const h12 = h24 % 12 || 12;
  const mmStr = String(m).padStart(2, "0");

  if (!Array.from(minSel.options).some((opt) => opt.value === mmStr)) {
    const customOpt = document.createElement("option");
    customOpt.value = mmStr;
    customOpt.textContent = mmStr;
    minSel.appendChild(customOpt);
  }

  hourSel.value = String(h12);
  minSel.value = mmStr;
  ampmGroup.querySelectorAll(".ampm-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.ampm === ampm);
  });
}

function readHhmmFrom12hControl(hourSelId, minSelId, ampmGroupId) {
  const hourSel = document.getElementById(hourSelId);
  const minSel = document.getElementById(minSelId);
  const ampmGroup = document.getElementById(ampmGroupId);
  const h12 = Number(hourSel?.value || 9);
  const m = Number(minSel?.value || 0);
  const activeBtn = ampmGroup?.querySelector(".ampm-btn.active");
  const ampm = activeBtn ? activeBtn.dataset.ampm : "AM";

  let h24 = h12 % 12;
  if (ampm === "PM") h24 += 12;
  return `${String(h24).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}

function syncTimeFormatButtons() {
  const labelFull = state.use24Hour ? "24H CLOCK" : "12H AM/PM";
  const labelShort = state.use24Hour ? "24H" : "12H";
  const tb = document.getElementById("btn-time-fmt-toolbar");
  const gb = document.getElementById("btn-cal-gutter-toggle");
  const sb = document.getElementById("btn-settings-time-fmt");
  if (tb) tb.textContent = labelFull;
  if (gb) gb.textContent = labelShort;
  if (sb) sb.textContent = labelFull;
}

function toggleTimeFormat() {
  state.use24Hour = !state.use24Hour;
  localStorage.setItem("airlock_use_24h", state.use24Hour ? "true" : "false");
  syncTimeFormatButtons();
  renderCalendarTimeGutter();
  renderWeeklyCalendar(true);
  updateQuickBlockPreview();
  updateSidebarClock();
  if (state.status) renderStatus(state.status);
}

function updateSidebarClock() {
  const el = document.getElementById("sidebar-clock-12h");
  if (!el) return;
  const now = new Date();
  const hhmm = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
  el.textContent = formatTimeDisplay(hhmm);
}

// ------------------------------------------------------------------
// Navigation & Auto-Scroll to Current Time Line
// ------------------------------------------------------------------

function autoScrollCalendarToCurrentTime() {
  const scroller = document.getElementById("calendar-scroll");
  if (!scroller) return;
  const now = new Date();
  const nowHours = now.getHours() + now.getMinutes() / 60;
  // Keep current time line comfortably visible (or show 7:00 AM view if very early night)
  const anchorHour = nowHours < 5 ? Math.max(0, nowHours - 1) : Math.max(6.5, nowHours - 2.5);
  scroller.scrollTop = Math.max(0, Math.round(anchorHour * HOUR_HEIGHT));
}

function switchView(viewName) {
  state.activeView = viewName;
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });
  document.querySelectorAll(".view-section").forEach((sec) => {
    sec.classList.toggle("hidden", sec.id !== `view-${viewName}`);
  });

  if (viewName === "schedule") {
    renderCalendarTimeGutter();
    renderWeeklyCalendar(true);
    requestAnimationFrame(() => {
      if (!state.calendarScrolledOnce) {
        state.calendarScrolledOnce = true;
        autoScrollCalendarToCurrentTime();
      }
    });
  } else if (viewName === "wallpaper") {
    reloadWallpaperPreview();
  } else if (viewName === "settings") {
    loadSystemDiagnostics();
  }
}

// ------------------------------------------------------------------
// Status, Hero Progress, Sidebar & Lock-Aware Rendering
// ------------------------------------------------------------------

function activeEnforcedListIds() {
  if (!state.status || !state.status.active_rules) return new Set();
  return new Set(state.status.active_rules.map((r) => r.list_id));
}

function isScheduleLockedNow(sched) {
  if (!state.status || !state.status.is_locked || sched.is_break) return false;
  return (state.status.active_schedule_ids || []).includes(sched.id);
}

function computeHeroProgress(status) {
  if (!status || !status.blocking_active) {
    return { pct: 0, label: status && status.active_break ? "BREAK ACTIVE" : "STANDBY" };
  }
  const qbs = status.active_quick_blocks || [];
  if (qbs.length > 0) {
    let totalDur = 0;
    let totalRem = 0;
    for (const qb of qbs) {
      totalDur += Math.max(1, Number(qb.duration_seconds || 1));
      totalRem += Math.max(0, Number(qb.remaining_seconds || 0));
    }
    const ratio = Math.max(0, Math.min(1, (totalDur - totalRem) / totalDur));
    return { pct: Math.round(ratio * 100), label: "FOCUS LOCK PROGRESS" };
  }
  const activeIds = new Set(status.active_schedule_ids || []);
  const activeSched = state.schedules.find((s) => activeIds.has(s.id) && !s.is_break);
  if (activeSched && status.remaining_seconds != null) {
    const sSec = hhmmToMinutes(activeSched.start_time) * 60;
    const eSec = hhmmToMinutes(activeSched.end_time) * 60;
    const durSec = sSec < eSec ? eSec - sSec : 86400 - sSec + eSec;
    if (durSec > 0) {
      const ratio = Math.max(0, Math.min(1, (durSec - status.remaining_seconds) / durSec));
      return { pct: Math.round(ratio * 100), label: "SCHEDULE BLOCK PROGRESS" };
    }
  }
  return { pct: 100, label: "ENFORCING POLICY" };
}

function renderStatus(status) {
  state.status = status;
  updateSidebarClock();

  const isStrict = Boolean(status.strict_mode);
  const isLocked = Boolean(status.is_locked);

  // Top Banners
  document.getElementById("lock-banner").classList.toggle("hidden", !isLocked);
  document.getElementById("dev-banner").classList.toggle("hidden", isStrict);
  if (isLocked) {
    const until = status.locked_until_local
      ? `Locked until ${status.locked_until_local}`
      : "Strict Lock Active";
    document.getElementById("lock-until-pill").textContent = until;
  }

  // Sidebar Mini Card
  const dot = document.getElementById("sidebar-dot");
  const sideState = document.getElementById("sidebar-state-label");
  const sideTask = document.getElementById("sidebar-task-label");
  const sideTimer = document.getElementById("sidebar-timer-label");

  if (status.blocking_active) {
    dot.className = `status-dot ${isLocked ? "dot-locked" : "dot-active"}`;
    sideState.textContent = isLocked ? "STRICT LOCKED" : "BLOCKING ACTIVE";
    sideTask.textContent =
      status.current_tasks && status.current_tasks.length > 0
        ? status.current_tasks.join(", ")
        : "Focus Session";
    sideTimer.textContent = formatDuration(status.remaining_seconds);
  } else {
    dot.className = "status-dot dot-idle";
    sideState.textContent = isStrict ? "STRICT READY" : "ENGINE IDLE";
    sideTask.textContent = status.active_break
      ? `Break: ${status.active_break}`
      : "No active focus block";
    sideTimer.textContent = "--:--";
  }

  // Dashboard Header Pills
  const pillEngine = document.getElementById("pill-engine");
  pillEngine.textContent = status.blocking_active ? "ENGINE: BLOCKING" : "ENGINE: IDLE";
  pillEngine.className = `pill ${status.blocking_active ? "pill-active" : "pill-idle"}`;

  const pillProxy = document.getElementById("pill-proxy");
  pillProxy.textContent = status.proxy_enabled
    ? `PROXY: ON (${status.proxy_address})`
    : "PROXY: OFF";
  pillProxy.className = `pill ${status.proxy_enabled ? "pill-active" : "pill-idle"}`;

  const pillStrict = document.getElementById("pill-strict");
  pillStrict.innerHTML = isStrict
    ? "&#128274; STRICT MODE: ON"
    : "STRICT MODE: OFF";
  pillStrict.className = `pill ${isLocked ? "pill-locked" : isStrict ? "pill-active" : "pill-idle"}`;

  // Hero Focus Card
  const heroCard = document.getElementById("hero-focus-card");
  heroCard.classList.toggle("is-blocking", Boolean(status.blocking_active && !isLocked));
  heroCard.classList.toggle("is-strict-locked", isLocked);

  document.getElementById("hero-state-kicker").textContent = isLocked
    ? "STRICT LOCK ENGAGED"
    : status.blocking_active
    ? "ACTIVE FOCUS SESSION"
    : status.active_break
    ? "RECHARGE WINDOW"
    : "SESSION TELEMETRY";

  document.getElementById("stat-tasks").textContent =
    status.current_tasks && status.current_tasks.length > 0
      ? status.current_tasks.join(" • ")
      : status.active_break
      ? `Break Time: ${status.active_break}`
      : "No Active Focus Block";

  document.getElementById("stat-countdown").textContent = formatDuration(
    status.remaining_seconds
  );

  document.getElementById("stat-break").textContent = status.active_break
    ? `Scheduled Break Active: ${status.active_break}`
    : status.blocking_active
    ? status.locked_until_local
      ? `Locked until ${status.locked_until_local} — distracting sites & apps intercepted`
      : "Distracting websites and apps are actively intercepted"
    : "Pick a Quick Lock duration chip or paint blocks in Weekly Schedule";

  const prog = computeHeroProgress(status);
  document.getElementById("hero-progress-fill").style.width = `${prog.pct}%`;
  document.getElementById("hero-progress-label").textContent = prog.label;
  document.getElementById("hero-progress-pct").textContent = `${prog.pct}%`;

  const qbs = status.active_quick_blocks || [];
  const heroExtBar = document.getElementById("hero-extend-bar");
  heroExtBar.classList.toggle("hidden", qbs.length === 0);

  document.getElementById("stat-proxy").textContent = status.proxy_enabled
    ? `ON (${status.proxy_address})`
    : "OFF (Standby)";

  document.getElementById("stat-locked-until").textContent = status.blocking_active
    ? status.locked_until_local
      ? `Locked until ${status.locked_until_local}`
      : "Until Schedule Ends"
    : "Unlocked";

  const strictToggle = document.getElementById("toggle-strict-mode");
  if (strictToggle) {
    strictToggle.checked = isStrict;
    strictToggle.disabled = Boolean(isStrict && status.blocking_active);
  }

  renderActiveRulesAndQuickBlocks(status);
}

function renderActiveRulesAndQuickBlocks(status) {
  const container = document.getElementById("active-rules-list");
  const qbs = status.active_quick_blocks || [];
  const rules = status.active_rules || [];

  if (qbs.length === 0 && rules.length === 0) {
    container.className = "empty-note";
    container.textContent = "No active blocking rules right now.";
    return;
  }

  const cards = [];

  for (const qb of qbs) {
    let endLabel = "";
    try {
      endLabel = ` • Until ${formatDateObj12h(new Date(qb.ends_at_utc)).replace(/^Today at /, "")}`;
    } catch (_) {
      endLabel = "";
    }
    const stopBtn = status.strict_mode
      ? `<button type="button" class="btn btn-secondary btn-xs" disabled title="Strict Mode active">&#128274; LOCKED</button>`
      : `<button type="button" class="btn btn-danger btn-xs" onclick="stopQuickBlock(${qb.id})">STOP</button>`;

    cards.push(`
      <div class="chamfer-box item-card">
        <div class="item-card-top">
          <div>
            <span class="badge badge-lime">QUICK LOCK</span>
            <strong>${escapeHtml(qb.task_name)}</strong>
            <span class="mono" style="margin-left:6px;color:#D9FF00">${formatDuration(qb.remaining_seconds)}${escapeHtml(endLabel)}</span>
          </div>
          <div class="btn-row">
            <button type="button" class="btn btn-secondary btn-xs mono" onclick="extendQuickBlock(${qb.id}, 15)">+15M</button>
            <button type="button" class="btn btn-secondary btn-xs mono" onclick="extendQuickBlock(${qb.id}, 60)">+1H</button>
            ${stopBtn}
          </div>
        </div>
      </div>
    `);
  }

  for (const r of rules) {
    cards.push(`
      <div class="chamfer-box item-card">
        <div class="item-card-top">
          <div>
            <span class="badge badge-${escapeHtml(r.target_type)}">${escapeHtml(r.target_type)}</span>
            <span class="badge badge-${escapeHtml(r.mode)}">${escapeHtml(r.mode)}</span>
            <strong>${escapeHtml(r.list_name)}</strong>
            <span class="empty-note">(${r.item_count} items)</span>
          </div>
          <span class="mono" style="color:#D9FF00">${formatDuration(r.remaining_seconds)}</span>
        </div>
        <div class="item-preview">Enforced by ${escapeHtml(r.task_name)} [${escapeHtml(r.source_type)}]</div>
      </div>
    `);
  }

  container.className = "list-stack";
  container.innerHTML = cards.join("");
}

// ------------------------------------------------------------------
// Effortless Quick Lock ("How Long / How Many Days?")
// ------------------------------------------------------------------

function getMinutesUntilMidnight() {
  const now = new Date();
  const midnight = new Date(now);
  midnight.setHours(24, 0, 0, 0);
  const diffMin = Math.ceil((midnight.getTime() - now.getTime()) / 60000);
  return Math.max(5, diffMin);
}

function setQuickLockTotalMinutes(totalMins, source = "stepper") {
  const clamped = Math.max(1, Math.min(30 * 1440, Math.round(totalMins)));
  document.getElementById("qb-minutes").value = String(clamped);

  const days = Math.floor(clamped / 1440);
  const hours = Math.floor((clamped % 1440) / 60);
  const mins = clamped % 60;

  if (source !== "dhm_input") {
    document.getElementById("qb-days").value = String(days);
    document.getElementById("qb-hours").value = String(hours);
    document.getElementById("qb-mins").value = String(mins);
  }

  if (source !== "until_picker") {
    syncUntilPickerFromMinutes(clamped);
  }

  if (source !== "chip") {
    document.querySelectorAll(".qb-preset").forEach((b) => {
      const bMin = Number(b.dataset.min || 0);
      b.classList.toggle("active-preset", bMin > 0 && bMin === clamped);
    });
  }

  document.getElementById("qb-total-badge").textContent = formatMinutesBrief(clamped).toUpperCase();
  updateQuickBlockPreview();
}

function syncUntilPickerFromMinutes(totalMins) {
  const target = new Date(Date.now() + totalMins * 60000);
  const yyyy = target.getFullYear();
  const mm = String(target.getMonth() + 1).padStart(2, "0");
  const dd = String(target.getDate()).padStart(2, "0");
  const dateInput = document.getElementById("qb-until-date");
  if (dateInput) {
    dateInput.value = `${yyyy}-${mm}-${dd}`;
  }
  const snappedMin = Math.min(55, Math.round(target.getMinutes() / 5) * 5);
  const hhmm = `${String(target.getHours()).padStart(2, "0")}:${String(snappedMin).padStart(2, "0")}`;
  set12hControlFromHhmm("qb-until-hour", "qb-until-min", "qb-until-ampm-group", hhmm);
}

function syncMinutesFromUntilPicker() {
  const dateVal = document.getElementById("qb-until-date").value;
  if (!dateVal) return;
  const hhmm = readHhmmFrom12hControl(
    "qb-until-hour",
    "qb-until-min",
    "qb-until-ampm-group"
  );
  const [y, mo, d] = dateVal.split("-").map(Number);
  const [h, mi] = hhmm.split(":").map(Number);
  const target = new Date(y, (mo || 1) - 1, d || 1, h || 0, mi || 0, 0, 0);
  let diffMins = Math.round((target.getTime() - Date.now()) / 60000);
  if (diffMins < 1) {
    diffMins = 5;
  }
  setQuickLockTotalMinutes(diffMins, "until_picker");
}

function readMinutesFromDhmInputs() {
  const d = Math.max(0, Math.min(30, Number(document.getElementById("qb-days").value) || 0));
  const h = Math.max(0, Math.min(23, Number(document.getElementById("qb-hours").value) || 0));
  const m = Math.max(0, Math.min(59, Number(document.getElementById("qb-mins").value) || 0));
  const total = Math.max(1, d * 1440 + h * 60 + m);
  setQuickLockTotalMinutes(total, "dhm_input");
}

function updateQuickBlockPreview() {
  const previewEl = document.getElementById("qb-live-preview");
  if (!previewEl) return;

  const totalMins = Math.max(1, Number(document.getElementById("qb-minutes").value) || 60);
  const checkedIds = Array.from(
    document.querySelectorAll('#qb-lists-checkboxes input[type="checkbox"]:checked')
  ).map((cb) => Number(cb.value));

  const selectedLists = state.lists.filter((rl) => checkedIds.includes(rl.id));
  const targetDt = new Date(Date.now() + totalMins * 60000);
  const releaseStr = formatDateObj12h(targetDt, true);
  const briefDur = formatMinutesBrief(totalMins);

  if (selectedLists.length === 0) {
    previewEl.innerHTML = `Select a Blocklist/Whitelist above &mdash; unlocks <strong>${escapeHtml(releaseStr)}</strong> (${escapeHtml(briefDur)}).`;
    return;
  }

  const hasWhitelist = selectedLists.some((l) => l.mode === "whitelist");
  const verb = hasWhitelist ? "Enforces" : "Blocks";
  const names = selectedLists.map((l) => l.name).join(" & ");
  previewEl.innerHTML = `${verb} <strong>${escapeHtml(names)}</strong> until <strong>${escapeHtml(releaseStr)}</strong> <span class="mono">(${escapeHtml(briefDur)})</span>`;
}

async function executeQuickBlockLaunch(payload) {
  try {
    await apiRequest("/api/quick-blocks", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    showAlert(
      `Engaged Focus Lock "${payload.task_name}" (${formatMinutesBrief(payload.duration_minutes)}).`
    );
    await refreshLiveState();
  } catch (err) {
    showAlert(err.message, true);
  }
}

// ------------------------------------------------------------------
// Interactive 7-Day Weekly Calendar Grid (12H AM/PM, Paint, Move, Resize, Drop)
// ------------------------------------------------------------------

function renderCalendarTimeGutter() {
  const gutter = document.getElementById("cal-time-gutter");
  if (!gutter) return;
  const hoursHtml = [];
  for (let h = 0; h < 24; h++) {
    const hhmm = `${String(h).padStart(2, "0")}:00`;
    hoursHtml.push(
      `<div class="cal-hour-label mono">${escapeHtml(formatTimeDisplay(hhmm))}</div>`
    );
  }
  gutter.innerHTML = hoursHtml.join("");
  syncTimeFormatButtons();
}

function buildDaySegmentsForDay(dayIdx) {
  const segments = [];
  for (const sc of state.schedules) {
    const startMin = hhmmToMinutes(sc.start_time);
    const endMin = hhmmToMinutes(sc.end_time);
    const fullRange = `${formatTimeDisplay(sc.start_time)} – ${formatTimeDisplay(sc.end_time)}`;

    if (startMin < endMin) {
      if (sc.days_of_week.includes(dayIdx)) {
        segments.push({
          schedule: sc,
          dayIdx,
          startMin,
          endMin,
          isSpillover: false,
          labelRange: fullRange,
        });
      }
    } else {
      if (sc.days_of_week.includes(dayIdx)) {
        segments.push({
          schedule: sc,
          dayIdx,
          startMin,
          endMin: 1440,
          isSpillover: false,
          labelRange: fullRange,
        });
      }
      const prevDay = (dayIdx + 6) % 7;
      if (sc.days_of_week.includes(prevDay) && endMin > 0) {
        segments.push({
          schedule: sc,
          dayIdx,
          startMin: 0,
          endMin,
          isSpillover: true,
          labelRange: `${formatTimeDisplay("00:00")} – ${formatTimeDisplay(sc.end_time)}`,
        });
      }
    }
  }

  segments.sort((a, b) => a.startMin - b.startMin || b.endMin - a.endMin);

  const lanesEnd = [];
  for (const seg of segments) {
    let placedLane = -1;
    for (let i = 0; i < lanesEnd.length; i++) {
      if (lanesEnd[i] <= seg.startMin) {
        placedLane = i;
        lanesEnd[i] = seg.endMin;
        break;
      }
    }
    if (placedLane === -1) {
      placedLane = lanesEnd.length;
      lanesEnd.push(seg.endMin);
    }
    seg.lane = placedLane;
  }
  const totalLanes = Math.max(1, lanesEnd.length);
  for (const seg of segments) {
    seg.totalLanes = totalLanes;
  }
  return segments;
}

function computeSchedulesSignature() {
  const lockedKey = state.status
    ? `${state.status.is_locked}:${(state.status.active_schedule_ids || []).join(",")}`
    : "";
  return (
    `${state.use24Hour}|${lockedKey}|` +
    JSON.stringify(state.schedules)
  );
}

function updateNowIndicatorInPlace() {
  const line = document.querySelector("#cal-columns .now-indicator-line");
  if (!line) return;
  const now = new Date();
  const nowMin = now.getHours() * 60 + now.getMinutes();
  const nowTopPx = (nowMin / 60) * HOUR_HEIGHT;
  line.style.top = `${nowTopPx}px`;
  const tag = line.querySelector(".now-indicator-tag");
  if (tag) {
    const hhmm = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
    tag.textContent = `NOW ${formatTimeDisplay(hhmm)}`;
  }
}

function showCalTooltip(x, y, text) {
  const tip = document.getElementById("cal-drag-tooltip");
  if (!tip) return;
  tip.textContent = text;
  tip.style.left = `${Math.min(window.innerWidth - 230, x + 14)}px`;
  tip.style.top = `${Math.max(12, y - 34)}px`;
  tip.classList.remove("hidden");
}

function hideCalTooltip() {
  const tip = document.getElementById("cal-drag-tooltip");
  if (tip) tip.classList.add("hidden");
}

function renderWeeklyCalendar(force = false) {
  if (state.calInteraction) return; // Never overwrite DOM mid-drag/paint!

  const sig = computeSchedulesSignature();
  if (!force && sig === state.lastSchedulesSig) {
    updateNowIndicatorInPlace();
    return;
  }
  state.lastSchedulesSig = sig;

  const todayIdx = getTodayPythonWeekday();
  const headerEl = document.getElementById("cal-days-header");
  headerEl.innerHTML = DAY_FULL.map((name, idx) => {
    const cls = idx === todayIdx ? "cal-day-header is-today" : "cal-day-header";
    const suffix = idx === todayIdx ? " • TODAY" : "";
    return `<div class="${cls}">${escapeHtml(name.slice(0, 3))}${suffix}</div>`;
  }).join("");

  const colsEl = document.getElementById("cal-columns");
  const now = new Date();
  const nowMin = now.getHours() * 60 + now.getMinutes();
  const nowTopPx = (nowMin / 60) * HOUR_HEIGHT;
  const nowClock = formatTimeDisplay(
    `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`
  );

  const colsHtml = [];
  for (let dayIdx = 0; dayIdx < 7; dayIdx++) {
    const isToday = dayIdx === todayIdx;
    const segments = buildDaySegmentsForDay(dayIdx);

    const eventsHtml = segments
      .map((seg) => {
        const sc = seg.schedule;
        const topPx = (seg.startMin / 60) * HOUR_HEIGHT;
        const heightPx = Math.max(
          24,
          ((seg.endMin - seg.startMin) / 60) * HOUR_HEIGHT - 2
        );
        const widthPct = 96 / seg.totalLanes;
        const leftPct = 2 + seg.lane * widthPct;
        const rawColor = sc.color || (sc.is_break ? "#34d399" : "#d9ff00");
        const isLightAccent =
          rawColor.toLowerCase() === "#d9ff00" ||
          rawColor.toLowerCase() === "#22d3ee" ||
          rawColor.toLowerCase() === "#34d399";
        const bgTint = isLightAccent ? "#181C12" : `${rawColor}33`;
        const locked = isScheduleLockedNow(sc);
        const lockedIcon = locked ? "&#128274; " : "";
        const breakIcon = sc.is_break ? "&#9749; " : "";
        const disabledCls = sc.enabled ? "" : "is-disabled";
        const resizeHandle = !seg.isSpillover
          ? `<div class="cal-event-resize" data-resize-id="${sc.id}" title="Drag bottom edge to resize end time"></div>`
          : "";

        return `
          <div
            class="cal-event ${disabledCls}"
            data-sched-id="${sc.id}"
            data-day-idx="${dayIdx}"
            data-spillover="${seg.isSpillover ? "1" : "0"}"
            style="top:${topPx}px;height:${heightPx}px;left:${leftPct}%;width:${widthPct - 1}%;background:${escapeHtml(bgTint)};border-left-color:${escapeHtml(rawColor)};box-shadow:inset 0 0 0 1px ${escapeHtml(rawColor)}55;"
            title="${escapeHtml(sc.task_name)} (${escapeHtml(seg.labelRange)})"
          >
            <div class="cal-event-title" style="color:${isLightAccent ? escapeHtml(rawColor) : "#FAFAFA"}">${lockedIcon}${breakIcon}${escapeHtml(sc.task_name)}</div>
            <div class="cal-event-time mono">${escapeHtml(seg.labelRange)}</div>
            ${resizeHandle}
          </div>
        `;
      })
      .join("");

    const nowLineHtml = isToday
      ? `<div class="now-indicator-line" style="top:${nowTopPx}px"><span class="now-indicator-tag mono">NOW ${escapeHtml(nowClock)}</span></div>`
      : "";

    colsHtml.push(`
      <div class="cal-day-col ${isToday ? "is-today" : ""}" data-day="${dayIdx}">
        ${nowLineHtml}
        ${eventsHtml}
      </div>
    `);
  }
  colsEl.innerHTML = colsHtml.join("");

  bindCalendarColumnInteractions(colsEl);
}

function getColumnMinuteAtClientY(colEl, clientY) {
  const rect = colEl.getBoundingClientRect();
  const relY = Math.max(0, Math.min(rect.height, clientY - rect.top));
  return (relY / HOUR_HEIGHT) * 60;
}

function findDayColumnAtClientX(clientX) {
  const cols = document.querySelectorAll("#cal-columns .cal-day-col");
  for (const col of cols) {
    const r = col.getBoundingClientRect();
    if (clientX >= r.left && clientX <= r.right) {
      return col;
    }
  }
  return null;
}

function bindCalendarColumnInteractions(colsEl) {
  // 1. Resize bottom edge OR Drag existing schedule block OR Click to edit
  colsEl.querySelectorAll(".cal-event").forEach((eventEl) => {
    eventEl.addEventListener("mousedown", (ev) => {
      if (ev.button !== 0) return;
      ev.stopPropagation();

      const schedId = Number(eventEl.dataset.schedId);
      const originDay = Number(eventEl.dataset.dayIdx);
      const isSpillover = eventEl.dataset.spillover === "1";
      const sc = state.schedules.find((s) => s.id === schedId);
      if (!sc) return;

      const isResize = Boolean(ev.target.closest(".cal-event-resize"));
      const locked = isScheduleLockedNow(sc);

      if (isSpillover) {
        openScheduleModalForEdit(schedId);
        return;
      }

      const origStart = hhmmToMinutes(sc.start_time);
      const rawEnd = hhmmToMinutes(sc.end_time);
      const origEnd = rawEnd > origStart ? rawEnd : 1440;
      const duration = Math.max(15, origEnd - origStart);

      state.calInteraction = {
        mode: isResize ? "resize" : "move",
        sched: sc,
        locked,
        originDay,
        targetDay: originDay,
        startClientX: ev.clientX,
        startClientY: ev.clientY,
        moved: false,
        origStart,
        origEnd,
        newStart: origStart,
        newEnd: origEnd,
        duration,
        el: eventEl,
      };
    });
  });

  // 2. Click-and-drag vertically on empty day column to paint a new Focus Block + Preset Chip Drop
  colsEl.querySelectorAll(".cal-day-col").forEach((col) => {
    col.addEventListener("mousedown", (ev) => {
      if (ev.button !== 0 || ev.target.closest(".cal-event")) return;
      const day = Number(col.dataset.day);
      const anchorMin = snapMinutes15(getColumnMinuteAtClientY(col, ev.clientY));

      const ghost = document.createElement("div");
      ghost.className = "cal-paint-ghost mono";
      col.appendChild(ghost);

      state.calInteraction = {
        mode: "paint",
        col,
        day,
        startClientY: ev.clientY,
        moved: false,
        anchorMin,
        startMin: anchorMin,
        endMin: Math.min(1440, anchorMin + 60),
        ghost,
      };
    });

    // Drag & Drop Preset Chips onto any day column
    col.addEventListener("dragover", (ev) => {
      if (!ev.dataTransfer.types.includes("application/x-airlock-preset")) return;
      ev.preventDefault();
      ev.dataTransfer.dropEffect = "copy";
      col.classList.add("is-drop-target");
      const startMin = Math.min(
        1410,
        snapMinutes15(getColumnMinuteAtClientY(col, ev.clientY))
      );
      const startStr = formatTimeDisplay(minutesToHhmm(startMin));
      const dayName = DAY_NAMES[Number(col.dataset.day)];
      showCalTooltip(ev.clientX, ev.clientY, `DROP ON ${dayName.toUpperCase()} @ ${startStr}`);
    });

    col.addEventListener("dragleave", () => {
      col.classList.remove("is-drop-target");
      hideCalTooltip();
    });

    col.addEventListener("drop", async (ev) => {
      col.classList.remove("is-drop-target");
      hideCalTooltip();
      const rawPreset = ev.dataTransfer.getData("application/x-airlock-preset");
      if (!rawPreset) return;
      ev.preventDefault();
      try {
        const preset = JSON.parse(rawPreset);
        const day = Number(col.dataset.day);
        const startMin = Math.min(
          1410,
          snapMinutes15(getColumnMinuteAtClientY(col, ev.clientY))
        );
        const endMin = Math.min(1439, startMin + Number(preset.duration || 60));
        await handlePresetDropOnCalendar(
          preset,
          day,
          minutesToHhmm(startMin),
          minutesToHhmm(endMin)
        );
      } catch (err) {
        showAlert(err.message, true);
      }
    });
  });
}

async function handlePresetDropOnCalendar(preset, dayIdx, startTime, endTime) {
  const isBreak = Boolean(preset.is_break);
  if (!isBreak && state.lists.length === 0) {
    // Open pre-filled modal so user knows to create/select a list
    openScheduleModalForCreate(dayIdx, startTime, endTime, preset);
    showAlert("Create a Blocklist first, or switch Block Mode to Break Time.", true);
    return;
  }

  const defaultListIds = isBreak ? [] : [state.lists[0].id];
  await apiRequest("/api/schedules", {
    method: "POST",
    body: JSON.stringify({
      task_name: preset.title,
      is_break: isBreak,
      days_of_week: [dayIdx],
      start_time: startTime,
      end_time: endTime,
      list_ids: defaultListIds,
      color: preset.color || (isBreak ? "#34d399" : "#d9ff00"),
      enabled: true,
    }),
  });
  showAlert(
    `Scheduled "${preset.title}" on ${DAY_NAMES[dayIdx]} (${formatTimeDisplay(startTime)} – ${formatTimeDisplay(endTime)}).`
  );
  await refreshAllStaticData();
  await refreshLiveState();
}

function initGlobalCalendarPointerHandlers() {
  window.addEventListener("mousemove", (ev) => {
    const ia = state.calInteraction;
    if (!ia) return;

    if (ia.mode === "paint") {
      if (Math.abs(ev.clientY - ia.startClientY) > 6) {
        ia.moved = true;
      }
      const curMin = snapMinutes15(getColumnMinuteAtClientY(ia.col, ev.clientY));
      ia.startMin = Math.min(ia.anchorMin, curMin);
      ia.endMin = Math.max(ia.anchorMin, curMin);
      if (ia.endMin - ia.startMin < 15) {
        ia.endMin = Math.min(1440, ia.startMin + 30);
      }

      const topPx = (ia.startMin / 60) * HOUR_HEIGHT;
      const hPx = Math.max(18, ((ia.endMin - ia.startMin) / 60) * HOUR_HEIGHT);
      ia.ghost.style.top = `${topPx}px`;
      ia.ghost.style.height = `${hPx}px`;

      const sStr = formatTimeDisplay(minutesToHhmm(ia.startMin));
      const eStr = formatTimeDisplay(minutesToHhmm(ia.endMin));
      const durStr = formatMinutesBrief(ia.endMin - ia.startMin);
      ia.ghost.textContent = `${sStr} – ${eStr}`;
      showCalTooltip(ev.clientX, ev.clientY, `${DAY_NAMES[ia.day]} • ${sStr} – ${eStr} (${durStr})`);
      return;
    }

    if (
      Math.abs(ev.clientY - ia.startClientY) > 5 ||
      Math.abs(ev.clientX - ia.startClientX) > 5
    ) {
      ia.moved = true;
      ia.el.classList.add("is-dragging");
    }
    if (!ia.moved) return;

    const deltaMin = snapMinutes15(((ev.clientY - ia.startClientY) / HOUR_HEIGHT) * 60 + 720) - 720;

    if (ia.mode === "resize") {
      const minAllowedEnd = ia.locked
        ? Math.max(ia.origStart + 15, ia.origEnd)
        : ia.origStart + 15;
      ia.newEnd = Math.max(minAllowedEnd, Math.min(1439, ia.origEnd + deltaMin));
      const hPx = Math.max(22, ((ia.newEnd - ia.origStart) / 60) * HOUR_HEIGHT - 2);
      ia.el.style.height = `${hPx}px`;
      const sStr = formatTimeDisplay(minutesToHhmm(ia.origStart));
      const eStr = formatTimeDisplay(minutesToHhmm(ia.newEnd));
      const timeEl = ia.el.querySelector(".cal-event-time");
      if (timeEl) timeEl.textContent = `${sStr} – ${eStr}`;
      showCalTooltip(
        ev.clientX,
        ev.clientY,
        `RESIZE: ${sStr} – ${eStr} (${formatMinutesBrief(ia.newEnd - ia.origStart)})`
      );
    } else if (ia.mode === "move") {
      if (ia.locked) {
        showCalTooltip(ev.clientX, ev.clientY, "STRICT LOCKED — Click to extend End Time");
        return;
      }
      ia.newStart = Math.max(0, Math.min(1439 - ia.duration, ia.origStart + deltaMin));
      ia.newEnd = Math.min(1439, ia.newStart + ia.duration);

      const hoveredCol = findDayColumnAtClientX(ev.clientX);
      if (hoveredCol) {
        ia.targetDay = Number(hoveredCol.dataset.day);
        if (ia.el.parentElement !== hoveredCol) {
          hoveredCol.appendChild(ia.el);
        }
      }

      ia.el.style.top = `${(ia.newStart / 60) * HOUR_HEIGHT}px`;
      const sStr = formatTimeDisplay(minutesToHhmm(ia.newStart));
      const eStr = formatTimeDisplay(minutesToHhmm(ia.newEnd));
      const timeEl = ia.el.querySelector(".cal-event-time");
      if (timeEl) timeEl.textContent = `${sStr} – ${eStr}`;
      showCalTooltip(
        ev.clientX,
        ev.clientY,
        `${DAY_NAMES[ia.targetDay].toUpperCase()} • ${sStr} – ${eStr}`
      );
    }
  });

  window.addEventListener("mouseup", async () => {
    const ia = state.calInteraction;
    if (!ia) return;
    state.calInteraction = null;
    hideCalTooltip();

    if (ia.mode === "paint") {
      ia.ghost.remove();
      if (!ia.moved) {
        const startH = Math.min(23, Math.floor(ia.anchorMin / 60));
        const sTime = `${String(startH).padStart(2, "0")}:00`;
        const eTime = startH === 23 ? "23:59" : `${String(startH + 1).padStart(2, "0")}:00`;
        openScheduleModalForCreate(ia.day, sTime, eTime);
      } else {
        openScheduleModalForCreate(
          ia.day,
          minutesToHhmm(ia.startMin),
          minutesToHhmm(ia.endMin)
        );
      }
      return;
    }

    ia.el.classList.remove("is-dragging");
    if (!ia.moved) {
      openScheduleModalForEdit(ia.sched.id);
      return;
    }

    if (ia.mode === "move" && ia.locked) {
      renderWeeklyCalendar(true);
      showAlert("Active Focus Block cannot be moved while Strict Mode is locked.", true);
      return;
    }

    const updatedDays = new Set(ia.sched.days_of_week);
    if (ia.mode === "move" && ia.targetDay !== ia.originDay) {
      updatedDays.delete(ia.originDay);
      updatedDays.add(ia.targetDay);
    }

    const nextStart = minutesToHhmm(ia.newStart);
    const nextEnd = minutesToHhmm(ia.newEnd);
    if (
      nextStart === ia.sched.start_time &&
      nextEnd === ia.sched.end_time &&
      ia.targetDay === ia.originDay
    ) {
      renderWeeklyCalendar(true);
      return;
    }

    try {
      await apiRequest(`/api/schedules/${ia.sched.id}`, {
        method: "PUT",
        body: JSON.stringify({
          days_of_week: Array.from(updatedDays).sort(),
          start_time: nextStart,
          end_time: nextEnd,
        }),
      });
      showAlert(
        `Updated "${ia.sched.task_name}" to ${formatTimeDisplay(nextStart)} – ${formatTimeDisplay(nextEnd)}.`
      );
      await refreshAllStaticData();
      await refreshLiveState();
    } catch (err) {
      showAlert(err.message, true);
      renderWeeklyCalendar(true);
    }
  });
}

async function copyDayToWeek() {
  const srcDay = Number(document.getElementById("copy-source-day").value);
  const scope = document.getElementById("copy-target-scope").value;
  const targetDays =
    scope === "weekdays"
      ? Array.from(new Set([0, 1, 2, 3, 4, srcDay])).sort()
      : [0, 1, 2, 3, 4, 5, 6];

  const matching = state.schedules.filter((s) => s.days_of_week.includes(srcDay));
  if (matching.length === 0) {
    showAlert(`No blocks scheduled on ${DAY_FULL[srcDay]} to copy yet.`, true);
    return;
  }

  try {
    for (const sc of matching) {
      const mergedDays = Array.from(new Set([...sc.days_of_week, ...targetDays])).sort();
      await apiRequest(`/api/schedules/${sc.id}`, {
        method: "PUT",
        body: JSON.stringify({ days_of_week: mergedDays }),
      });
    }
    showAlert(
      `Copied ${matching.length} block(s) from ${DAY_FULL[srcDay]} across ${scope === "weekdays" ? "Mon–Fri" : "all 7 days"}.`
    );
    await refreshAllStaticData();
    await refreshLiveState();
  } catch (err) {
    showAlert(err.message, true);
  }
}

// ------------------------------------------------------------------
// Schedule Modal Controls (with 12-Hour AM/PM Sync)
// ------------------------------------------------------------------

function syncScheduleModalHiddenTimesAndSummary() {
  const startHhmm = readHhmmFrom12hControl(
    "sched-start-hour",
    "sched-start-min",
    "sched-start-ampm"
  );
  const endHhmm = readHhmmFrom12hControl(
    "sched-end-hour",
    "sched-end-min",
    "sched-end-ampm"
  );
  document.getElementById("sched-start").value = startHhmm;
  document.getElementById("sched-end").value = endHhmm;

  const sMin = hhmmToMinutes(startHhmm);
  const eMin = hhmmToMinutes(endHhmm);
  const durMin = sMin < eMin ? eMin - sMin : 1440 - sMin + eMin;
  const wrapTag = sMin > eMin ? " • Overnight Wrap" : "";
  const summaryEl = document.getElementById("sched-time-summary");
  if (summaryEl) {
    summaryEl.textContent =
      sMin === eMin
        ? "Start Time and End Time must differ"
        : `${formatHhmm12h(startHhmm)} – ${formatHhmm12h(endHhmm)} (${formatMinutesBrief(durMin)})${wrapTag}`;
  }
}

function setScheduleModalMode(isBreak) {
  document.getElementById("sched-is-break").value = isBreak ? "true" : "false";
  document.getElementById("btn-mode-focus").classList.toggle("active", !isBreak);
  document.getElementById("btn-mode-break").classList.toggle("active", isBreak);
  document.getElementById("sched-lists-field").classList.toggle("hidden", isBreak);
}

function setScheduleModalColor(hex) {
  const clean = (hex || "#d9ff00").toLowerCase();
  document.getElementById("sched-color").value = clean;
  document.querySelectorAll("#sched-color-swatches .swatch").forEach((sw) => {
    sw.classList.toggle("selected", sw.dataset.color === clean);
  });
}

function openScheduleModalForCreate(
  defaultDay = getTodayPythonWeekday(),
  startTime = "09:00",
  endTime = "11:00",
  preset = null
) {
  document.getElementById("sched-modal-title").textContent = "Add Schedule Block";
  document.getElementById("sched-edit-id").value = "";
  document.getElementById("sched-task").value = preset ? preset.title : "";
  document.getElementById("sched-enabled").checked = true;
  document.getElementById("sched-enabled").disabled = false;
  document.getElementById("btn-mode-break").disabled = false;
  document.getElementById("sched-lock-notice").classList.add("hidden");
  document.getElementById("btn-delete-sched").classList.add("hidden");

  const isBreak = preset ? Boolean(preset.is_break) : false;
  setScheduleModalMode(isBreak);
  setScheduleModalColor(preset ? preset.color : isBreak ? "#34d399" : "#d9ff00");

  set12hControlFromHhmm("sched-start-hour", "sched-start-min", "sched-start-ampm", startTime);
  set12hControlFromHhmm("sched-end-hour", "sched-end-min", "sched-end-ampm", endTime);
  syncScheduleModalHiddenTimesAndSummary();

  document
    .querySelectorAll('#sched-days input[type="checkbox"]')
    .forEach((cb) => {
      cb.checked = Number(cb.value) === defaultDay;
    });

  renderListSelectors();
  document.getElementById("schedule-modal").classList.remove("hidden");
}

function openScheduleModalForEdit(scheduleId) {
  const sc = state.schedules.find((s) => s.id === scheduleId);
  if (!sc) return;

  const locked = isScheduleLockedNow(sc);
  document.getElementById("sched-modal-title").textContent = locked
    ? `Edit Active Block #${sc.id} (Strict Lock)`
    : `Edit Schedule Block #${sc.id}`;
  document.getElementById("sched-edit-id").value = String(sc.id);
  document.getElementById("sched-task").value = sc.task_name;
  document.getElementById("sched-enabled").checked = sc.enabled;
  document.getElementById("sched-enabled").disabled = locked;
  document.getElementById("btn-mode-break").disabled = locked;

  document.getElementById("sched-lock-notice").classList.toggle("hidden", !locked);

  const delBtn = document.getElementById("btn-delete-sched");
  delBtn.classList.remove("hidden");
  delBtn.disabled = locked;
  delBtn.innerHTML = locked ? "&#128274; LOCKED" : "DELETE BLOCK";

  setScheduleModalMode(sc.is_break);
  setScheduleModalColor(sc.color || (sc.is_break ? "#34d399" : "#d9ff00"));

  set12hControlFromHhmm("sched-start-hour", "sched-start-min", "sched-start-ampm", sc.start_time);
  set12hControlFromHhmm("sched-end-hour", "sched-end-min", "sched-end-ampm", sc.end_time);
  syncScheduleModalHiddenTimesAndSummary();

  document
    .querySelectorAll('#sched-days input[type="checkbox"]')
    .forEach((cb) => {
      cb.checked = sc.days_of_week.includes(Number(cb.value));
    });

  renderListSelectors(sc.list_ids);
  document.getElementById("schedule-modal").classList.remove("hidden");
}

function closeScheduleModal() {
  document.getElementById("schedule-modal").classList.add("hidden");
}

// ------------------------------------------------------------------
// Drag & Drop Lists, .lnk Resolution, Distraction Packs & Running Apps
// ------------------------------------------------------------------

function arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

async function resolveDataTransferItems(dataTransfer, targetType = null) {
  const filesPayload = [];
  const textsPayload = [];

  const appChip = dataTransfer.getData("application/x-airlock-app");
  if (appChip) {
    textsPayload.push(appChip);
  }
  const uriList = dataTransfer.getData("text/uri-list");
  if (uriList) {
    textsPayload.push(uriList);
  }
  const plainText = dataTransfer.getData("text/plain");
  if (plainText) {
    textsPayload.push(plainText);
  }

  const fileList = Array.from(dataTransfer.files || []);
  for (const file of fileList) {
    const lower = (file.name || "").toLowerCase();
    // For .lnk, .url, and small text files we read raw bytes; for huge .exe binaries we only need filename!
    if (
      (lower.endsWith(".lnk") || lower.endsWith(".url") || lower.endsWith(".txt")) &&
      file.size <= 5 * 1024 * 1024
    ) {
      const buf = await file.arrayBuffer();
      filesPayload.push({
        filename: file.name,
        content_base64: arrayBufferToBase64(buf),
      });
    } else {
      filesPayload.push({
        filename: file.name,
        content_base64: null,
      });
    }
  }

  return apiRequest("/api/system/resolve-drop", {
    method: "POST",
    body: JSON.stringify({
      target_type: targetType,
      files: filesPayload,
      texts: textsPayload,
    }),
  });
}

function wireDropSurface(element, onDropCallback) {
  let dragDepth = 0;
  element.addEventListener("dragenter", (ev) => {
    if (ev.dataTransfer.types.includes("application/x-airlock-preset")) return;
    ev.preventDefault();
    dragDepth++;
    element.classList.add("is-drag-over");
  });
  element.addEventListener("dragover", (ev) => {
    if (ev.dataTransfer.types.includes("application/x-airlock-preset")) return;
    ev.preventDefault();
    ev.dataTransfer.dropEffect = "copy";
  });
  element.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) {
      element.classList.remove("is-drag-over");
    }
  });
  element.addEventListener("drop", async (ev) => {
    if (ev.dataTransfer.types.includes("application/x-airlock-preset")) return;
    ev.preventDefault();
    dragDepth = 0;
    element.classList.remove("is-drag-over");
    await onDropCallback(ev);
  });
}

async function deployDistractionPack(packKey) {
  const pack = DISTRACTION_PACKS[packKey];
  if (!pack) return;

  try {
    const existing = state.lists.find(
      (rl) =>
        rl.name.toLowerCase() === pack.name.toLowerCase() &&
        rl.target_type === pack.target_type
    );
    if (existing) {
      const merged = Array.from(new Set([...existing.items, ...pack.items]));
      await apiRequest(`/api/lists/${existing.id}`, {
        method: "PUT",
        body: JSON.stringify({ items: merged }),
      });
      showAlert(`Updated "${existing.name}" (${merged.length} items).`);
    } else {
      await apiRequest("/api/lists", {
        method: "POST",
        body: JSON.stringify({
          name: pack.name,
          mode: pack.mode,
          target_type: pack.target_type,
          items: pack.items,
        }),
      });
      showAlert(`Deployed "${pack.name}" (${pack.items.length} items ready to lock).`);
    }
    await refreshAllStaticData();
    await refreshLiveState();
  } catch (err) {
    showAlert(err.message, true);
  }
}

function renderListSelectors(forceSchedIds = null) {
  const qbBox = document.getElementById("qb-lists-checkboxes");
  const schedBox = document.getElementById("sched-lists-checkboxes");

  for (const [box, forced] of [
    [qbBox, null],
    [schedBox, forceSchedIds],
  ]) {
    if (!box) continue;
    const prevChecked = forced
      ? new Set(forced)
      : new Set(
          Array.from(
            box.querySelectorAll('input[type="checkbox"]:checked')
          ).map((el) => Number(el.value))
        );

    if (state.lists.length === 0) {
      box.className = "chamfer-box checkbox-box empty-note";
      box.textContent = "No rule lists yet — deploy a 1-click Distraction Pack in Lists & Packs.";
      continue;
    }

    box.className = "chamfer-box checkbox-box";
    box.innerHTML = state.lists
      .map((rl, index) => {
        const checked =
          prevChecked.has(rl.id) ||
          (!forced && prevChecked.size === 0 && index === 0)
            ? "checked"
            : "";
        return `
          <label class="cb-row">
            <input type="checkbox" value="${rl.id}" ${checked}>
            <span class="badge badge-${escapeHtml(rl.target_type)}">${escapeHtml(rl.target_type)}</span>
            <span class="badge badge-${escapeHtml(rl.mode)}">${escapeHtml(rl.mode)}</span>
            <span>${escapeHtml(rl.name)} (${rl.items.length})</span>
          </label>
        `;
      })
      .join("");
  }

  qbBox.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
    cb.addEventListener("change", updateQuickBlockPreview);
  });
  updateQuickBlockPreview();
}

function renderSavedLists() {
  const container = document.getElementById("saved-lists-container");
  if (state.lists.length === 0) {
    container.className = "list-stack empty-note";
    container.textContent = "No lists created yet. Click a Quick-Add Distraction Pack above!";
    return;
  }

  const lockedIds = activeEnforcedListIds();
  const isStrict = Boolean(state.status && state.status.strict_mode);

  container.className = "list-stack";
  container.innerHTML = state.lists
    .map((rl) => {
      const isListLocked = isStrict && lockedIds.has(rl.id);
      const lockBadge = isListLocked
        ? `<span class="badge badge-locked">&#128274; ACTIVE LOCK</span>`
        : "";
      const preview =
        rl.items.length > 0 ? rl.items.join(", ") : "(Empty list — drop items here)";
      const delBtn = isListLocked
        ? `<button type="button" class="btn btn-secondary btn-xs" disabled title="Active in Strict Mode">&#128274; LOCKED</button>`
        : `<button type="button" class="btn btn-danger btn-xs" onclick="deleteList(${rl.id})">DELETE</button>`;
      const dropHint =
        rl.target_type === "app"
          ? "DROP .EXE OR .LNK SHORTCUT TO ADD"
          : "DROP BROWSER URL OR DOMAIN TO ADD";

      return `
        <div class="chamfer-box item-card drop-target-list" data-list-id="${rl.id}">
          <div class="drop-glow-overlay">
            <div class="drop-glow-inner">
              <strong>${dropHint}</strong>
              <span>Adding directly to ${escapeHtml(rl.name)}</span>
            </div>
          </div>
          <div class="item-card-top">
            <div>
              ${lockBadge}
              <span class="badge badge-${escapeHtml(rl.target_type)}">${escapeHtml(rl.target_type)}</span>
              <span class="badge badge-${escapeHtml(rl.mode)}">${escapeHtml(rl.mode)}</span>
              <strong>${escapeHtml(rl.name)}</strong>
              <span class="empty-note">(${rl.items.length})</span>
            </div>
            <div class="btn-row">
              <button type="button" class="btn btn-secondary btn-xs" onclick="beginEditList(${rl.id})">${isListLocked ? "ADD ITEMS" : "EDIT"}</button>
              ${delBtn}
            </div>
          </div>
          <div class="item-preview mono">${escapeHtml(preview)}</div>
        </div>
      `;
    })
    .join("");

  // Make every Saved List card a live Drag & Drop target!
  container.querySelectorAll(".drop-target-list").forEach((cardEl) => {
    const listId = Number(cardEl.dataset.listId);
    const rl = state.lists.find((x) => x.id === listId);
    if (!rl) return;

    wireDropSurface(cardEl, async (ev) => {
      try {
        const resolved = await resolveDataTransferItems(
          ev.dataTransfer,
          rl.target_type
        );
        const incoming = resolved.items || [];
        if (incoming.length === 0) {
          showAlert(
            rl.target_type === "app"
              ? `Drop a .exe or .lnk shortcut onto "${rl.name}" (App list).`
              : `Drop a website URL or domain onto "${rl.name}" (Website list).`,
            true
          );
          return;
        }
        const merged = Array.from(new Set([...rl.items, ...incoming]));
        await apiRequest(`/api/lists/${rl.id}`, {
          method: "PUT",
          body: JSON.stringify({ items: merged }),
        });
        showAlert(`Added ${incoming.join(", ")} to "${rl.name}".`);
        await refreshAllStaticData();
        await refreshLiveState();
      } catch (err) {
        showAlert(err.message, true);
      }
    });
  });
}

function renderRunningAppsList() {
  const listEl = document.getElementById("running-apps-list");
  const query = (document.getElementById("running-apps-search")?.value || "")
    .trim()
    .toLowerCase();

  const filtered = state.runningApps.filter(
    (app) =>
      !query ||
      app.name.toLowerCase().includes(query) ||
      (app.exe_path && app.exe_path.toLowerCase().includes(query))
  );

  if (filtered.length === 0) {
    listEl.innerHTML = `<span class="empty-note">No matching running .exe apps.</span>`;
    return;
  }

  listEl.innerHTML = filtered
    .map(
      (app) =>
        `<button type="button" draggable="true" data-exe="${escapeHtml(app.name)}" class="btn btn-secondary btn-xs mono running-app-chip" title="${escapeHtml(app.exe_path)} — Click or drag onto any App list" onclick="appendAppToTextarea('${escapeHtml(app.name)}')">+ ${escapeHtml(app.name)}</button>`
    )
    .join("");

  listEl.querySelectorAll(".running-app-chip").forEach((chip) => {
    chip.addEventListener("dragstart", (ev) => {
      ev.dataTransfer.setData("application/x-airlock-app", chip.dataset.exe);
      ev.dataTransfer.setData("text/plain", chip.dataset.exe);
      ev.dataTransfer.effectAllowed = "copy";
    });
  });
}

async function scanRunningApps() {
  const panel = document.getElementById("running-apps-panel");
  const listEl = document.getElementById("running-apps-list");
  panel.classList.remove("hidden");
  listEl.textContent = "Scanning running processes...";
  try {
    state.runningApps = await apiRequest("/api/system/running-apps");
    renderRunningAppsList();
  } catch (err) {
    listEl.textContent = `Error: ${err.message}`;
  }
}

// ------------------------------------------------------------------
// Logs, Wallpaper Studio & Settings Rendering
// ------------------------------------------------------------------

function renderBlockedLogs(entries) {
  const tbody = document.getElementById("blocked-logs-tbody");
  if (!entries || entries.length === 0) {
    tbody.innerHTML =
      '<tr><td colspan="5" class="empty-cell">No blocked websites or apps recorded yet.</td></tr>';
    return;
  }

  tbody.innerHTML = entries
    .map((e) => {
      const dt = new Date(e.timestamp_utc);
      const localTime = dt.toLocaleTimeString([], {
        hour: "numeric",
        minute: "2-digit",
        second: "2-digit",
        hour12: !state.use24Hour,
      });
      return `
        <tr>
          <td class="mono">${escapeHtml(localTime)}</td>
          <td><span class="badge badge-${escapeHtml(e.target_type)}">${escapeHtml(e.target_type)}</span></td>
          <td class="mono" style="color:#D9FF00">${escapeHtml(e.target)}</td>
          <td>${escapeHtml(e.active_task)}</td>
          <td>${escapeHtml(e.reason)}</td>
        </tr>
      `;
    })
    .join("");
}

function renderSettingsControls(settings) {
  state.settings = settings;
  document.getElementById("toggle-wallpaper-enabled").checked = Boolean(
    settings.wallpaper_enabled
  );
  document.getElementById("select-wallpaper-theme").value =
    settings.wallpaper_theme || "custom_image";
  document.getElementById("toggle-alerts-enabled").checked = Boolean(
    settings.alerts_enabled
  );
  document.getElementById("toggle-autostart").checked = Boolean(
    settings.autostart_enabled
  );

  const opacityPct = Math.round((Number(settings.wallpaper_glass_opacity ?? 0.78)) * 100);
  const opSlider = document.getElementById("slider-wp-opacity");
  const opLabel = document.getElementById("wp-opacity-val");
  if (opSlider) opSlider.value = String(opacityPct);
  if (opLabel) opLabel.textContent = `${opacityPct}%`;

  const pos = settings.wallpaper_panel_position || "right_panel";
  document.querySelectorAll("#wp-pos-group .pos-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.pos === pos);
  });

  const strictToggle = document.getElementById("toggle-strict-mode");
  strictToggle.checked = Boolean(settings.strict_mode);
  if (state.status) {
    strictToggle.disabled = Boolean(
      settings.strict_mode && state.status.blocking_active
    );
  }
}

function reloadWallpaperPreview() {
  const img = document.getElementById("wallpaper-preview-img");
  if (img) {
    img.src = `/api/wallpaper/preview?t=${Date.now()}`;
  }
}

async function uploadCustomWallpaperFile(file) {
  if (!file || !file.type.startsWith("image/")) {
    showAlert("Please drop or select a PNG, JPG, or WEBP image file.", true);
    return;
  }
  const reader = new FileReader();
  reader.onload = async () => {
    try {
      const updated = await apiRequest("/api/wallpaper/custom-image", {
        method: "POST",
        body: JSON.stringify({ data_url: String(reader.result) }),
      });
      renderSettingsControls(updated);
      reloadWallpaperPreview();
      showAlert("Loaded custom wallpaper background into routine composition.");
    } catch (err) {
      showAlert(err.message, true);
    }
  };
  reader.readAsDataURL(file);
}

async function loadSystemDiagnostics() {
  const box = document.getElementById("settings-sysinfo");
  try {
    const info = await apiRequest("/api/system/info");
    box.innerHTML = `
      <div class="sysinfo-item"><strong>Version:</strong> Airlock v${escapeHtml(info.version)} (${info.is_frozen ? "Standalone .exe" : "Python Source"})</div>
      <div class="sysinfo-item"><strong>Physical Display DPI Resolution:</strong> <span class="mono" style="color:#D9FF00">${escapeHtml(info.screen_resolution)}</span></div>
      <div class="sysinfo-item"><strong>Bundled Earth Space Asset:</strong> <span class="mono">${info.bundled_earth_available ? "READY (assets/custom_wallpaper.jpg)" : "Custom / Gradient"}</span></div>
      <div class="sysinfo-item"><strong>Local Proxy &amp; Tamper Guard:</strong> <span class="mono">${escapeHtml(info.proxy_address)}</span> (enforced every ${escapeHtml(info.proxy_tamper_guard_interval_sec)}s)</div>
      <div class="sysinfo-item"><strong>Auto-Start Command:</strong> <span class="mono">${escapeHtml(info.autostart_command)}</span></div>
      <div class="sysinfo-item"><strong>SQLite WAL Database:</strong> <span class="mono">${escapeHtml(info.db_path)}</span></div>
      <div class="sysinfo-item"><strong>Emergency Proxy Reset Script:</strong> <span class="mono">${escapeHtml(info.restore_script_path)}</span></div>
      <div class="sysinfo-item" style="color:#34D399"><strong>Exam-Week Safety Boundary:</strong> ${escapeHtml(info.safety_note)}</div>
    `;
  } catch (err) {
    box.textContent = `Unable to load diagnostics: ${err.message}`;
  }
}

// ------------------------------------------------------------------
// Data Polling & Global Window Actions
// ------------------------------------------------------------------

let lastSavedListsSig = "";

async function refreshAllStaticData() {
  const [lists, schedules, settings] = await Promise.all([
    apiRequest("/api/lists"),
    apiRequest("/api/schedules"),
    apiRequest("/api/settings"),
  ]);
  state.lists = lists;
  state.schedules = schedules;
  renderSettingsControls(settings);
  lastSavedListsSig = "";
  renderSavedLists();
  renderListSelectors();
  if (state.activeView === "schedule") {
    renderWeeklyCalendar(true);
  }
}

async function refreshLiveState() {
  try {
    const [status, logs] = await Promise.all([
      apiRequest("/api/status"),
      apiRequest("/api/logs/blocked?limit=100"),
    ]);
    renderStatus(status);
    renderBlockedLogs(logs);

    // Only rebuild Saved Lists DOM if lock status or lists actually changed (preserves active drag-over!)
    const listsSig = `${status.strict_mode}|${Array.from(activeEnforcedListIds()).join(",")}|${state.lists.length}`;
    if (listsSig !== lastSavedListsSig) {
      lastSavedListsSig = listsSig;
      renderSavedLists();
    }

    if (state.activeView === "schedule") {
      renderWeeklyCalendar(false);
    }
  } catch (err) {
    console.error("Live poll error:", err);
  }
}

function updateListTargetPlaceholders() {
  const target = document.getElementById("list-target").value;
  const label = document.getElementById("list-items-label");
  const textarea = document.getElementById("list-items");
  if (target === "app") {
    label.textContent = "Executable Names (one .exe per line — or drop .lnk shortcuts)";
    textarea.placeholder = "discord.exe\nsteam.exe\nspotify.exe";
  } else {
    label.textContent = "Domains (one per line — or drop browser URLs)";
    textarea.placeholder = "youtube.com\nreddit.com\ninstagram.com";
  }
}

window.beginEditList = function beginEditList(listId) {
  const rl = state.lists.find((x) => x.id === listId);
  if (!rl) return;
  switchView("lists");

  const isLocked =
    Boolean(state.status && state.status.strict_mode) &&
    activeEnforcedListIds().has(rl.id);

  document.getElementById("list-form-heading").textContent = isLocked
    ? `Tighten Locked List: ${rl.name}`
    : `Edit List: ${rl.name}`;
  document.getElementById("list-lock-hint").classList.toggle("hidden", !isLocked);
  document.getElementById("list-edit-id").value = String(rl.id);
  document.getElementById("list-name").value = rl.name;
  document.getElementById("list-target").value = rl.target_type;
  document.getElementById("list-target").disabled = isLocked;
  document.getElementById("list-mode").value = rl.mode;
  document.getElementById("list-mode").disabled = isLocked;
  updateListTargetPlaceholders();
  document.getElementById("list-items").value = rl.items.join("\n");
  document.getElementById("btn-save-list").textContent = "SAVE CHANGES";
  document.getElementById("btn-cancel-edit-list").classList.remove("hidden");
};

function resetListForm() {
  document.getElementById("list-form-heading").textContent = "Create Rule List";
  document.getElementById("list-lock-hint").classList.add("hidden");
  document.getElementById("list-edit-id").value = "";
  document.getElementById("list-name").value = "";
  document.getElementById("list-items").value = "";
  document.getElementById("list-target").disabled = false;
  document.getElementById("list-mode").disabled = false;
  document.getElementById("btn-save-list").textContent = "CREATE LIST";
  document.getElementById("btn-cancel-edit-list").classList.add("hidden");
}

window.deleteList = async function deleteList(listId) {
  try {
    await apiRequest(`/api/lists/${listId}`, { method: "DELETE" });
    showAlert("Rule list deleted.");
    await refreshAllStaticData();
    await refreshLiveState();
  } catch (err) {
    showAlert(err.message, true);
  }
};

window.extendQuickBlock = async function extendQuickBlock(qbId, extraMinutes) {
  try {
    await apiRequest(`/api/quick-blocks/${qbId}/extend`, {
      method: "POST",
      body: JSON.stringify({ extra_minutes: extraMinutes }),
    });
    showAlert(`Extended Focus Lock by +${formatMinutesBrief(extraMinutes)}.`);
    await refreshLiveState();
  } catch (err) {
    showAlert(err.message, true);
  }
};

window.stopQuickBlock = async function stopQuickBlock(qbId) {
  try {
    await apiRequest(`/api/quick-blocks/${qbId}`, { method: "DELETE" });
    showAlert("Quick block stopped.");
    await refreshLiveState();
  } catch (err) {
    showAlert(err.message, true);
  }
};

window.appendAppToTextarea = function appendAppToTextarea(exeName) {
  const targetSelect = document.getElementById("list-target");
  if (!targetSelect.disabled && targetSelect.value !== "app") {
    targetSelect.value = "app";
    updateListTargetPlaceholders();
  }
  const textarea = document.getElementById("list-items");
  const existing = textarea.value
    .split(/\r?\n/)
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean);
  if (!existing.includes(exeName.toLowerCase())) {
    textarea.value = existing.concat([exeName.toLowerCase()]).join("\n");
    showAlert(`Added ${exeName.toLowerCase()} to editor.`);
  }
};

async function patchSettings(partial, successMsg) {
  try {
    const updated = await apiRequest("/api/settings", {
      method: "PATCH",
      body: JSON.stringify(partial),
    });
    renderSettingsControls(updated);
    if (successMsg) showAlert(successMsg);
    await refreshLiveState();
    if (state.activeView === "wallpaper") reloadWallpaperPreview();
  } catch (err) {
    showAlert(err.message, true);
    await refreshAllStaticData();
  }
}

async function triggerTestPopup(kind) {
  try {
    await apiRequest("/api/notifications/test", {
      method: "POST",
      body: JSON.stringify({ kind }),
    });
    showAlert(
      `Triggered ${kind === "break" ? "Break" : "Focus"} floating notification card (bottom-right).`
    );
  } catch (err) {
    showAlert(err.message, true);
  }
}

// ------------------------------------------------------------------
// Boot & Event Wiring
// ------------------------------------------------------------------

document.addEventListener("DOMContentLoaded", async () => {
  initHalftoneCanvas();
  initGlobalCalendarPointerHandlers();

  // Initialize 12-Hour AM/PM Select Pickers
  init12hSelectControls(
    "sched-start-hour",
    "sched-start-min",
    "sched-start-ampm",
    syncScheduleModalHiddenTimesAndSummary
  );
  init12hSelectControls(
    "sched-end-hour",
    "sched-end-min",
    "sched-end-ampm",
    syncScheduleModalHiddenTimesAndSummary
  );
  init12hSelectControls(
    "qb-until-hour",
    "qb-until-min",
    "qb-until-ampm-group",
    syncMinutesFromUntilPicker
  );

  renderCalendarTimeGutter();
  updateSidebarClock();

  // Default Copy Day source to Today
  const copySrc = document.getElementById("copy-source-day");
  if (copySrc) copySrc.value = String(getTodayPythonWeekday());

  // Sidebar navigation & shortcuts
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });
  document
    .getElementById("btn-jump-lists")
    .addEventListener("click", () => switchView("lists"));

  // Time Format Toggles (12H AM/PM <-> 24H)
  document
    .getElementById("btn-cal-gutter-toggle")
    .addEventListener("click", toggleTimeFormat);
  document
    .getElementById("btn-time-fmt-toolbar")
    .addEventListener("click", toggleTimeFormat);
  document
    .getElementById("btn-settings-time-fmt")
    .addEventListener("click", toggleTimeFormat);

  // Hero Instant +15m / +1h Extend Buttons
  document.getElementById("btn-hero-ext-15").addEventListener("click", async () => {
    const qbs = (state.status && state.status.active_quick_blocks) || [];
    if (qbs.length > 0) await window.extendQuickBlock(qbs[0].id, 15);
  });
  document.getElementById("btn-hero-ext-60").addEventListener("click", async () => {
    const qbs = (state.status && state.status.active_quick_blocks) || [];
    if (qbs.length > 0) await window.extendQuickBlock(qbs[0].id, 60);
  });

  // Quick Lock Duration Chips, DHM Stepper & Until Date/Time Picker
  document.querySelectorAll(".qb-preset").forEach((btn) => {
    btn.addEventListener("click", () => {
      document
        .querySelectorAll(".qb-preset")
        .forEach((b) => b.classList.remove("active-preset"));
      btn.classList.add("active-preset");
      const mins =
        btn.dataset.chip === "midnight"
          ? getMinutesUntilMidnight()
          : Number(btn.dataset.min || 60);
      setQuickLockTotalMinutes(mins, "chip");
    });
  });

  document.querySelectorAll(".step-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const unit = btn.dataset.unit;
      const delta = Number(btn.dataset.delta || 0);
      const curTotal = Number(document.getElementById("qb-minutes").value) || 60;
      const factor = unit === "days" ? 1440 : unit === "hours" ? 60 : 1;
      setQuickLockTotalMinutes(Math.max(5, curTotal + delta * factor), "stepper");
    });
  });

  ["qb-days", "qb-hours", "qb-mins"].forEach((id) => {
    document.getElementById(id).addEventListener("input", readMinutesFromDhmInputs);
  });

  document
    .getElementById("btn-toggle-until-picker")
    .addEventListener("click", () => {
      document.getElementById("qb-until-panel").classList.toggle("hidden");
    });

  document
    .getElementById("qb-until-date")
    .addEventListener("change", syncMinutesFromUntilPicker);

  syncUntilPickerFromMinutes(60);

  // Quick Lock Form Submit + Strict Mode > 6h Confirmation Modal
  document
    .getElementById("form-quick-block")
    .addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const task_name = document.getElementById("qb-task").value.trim();
      const duration_minutes = Math.max(
        1,
        Number(document.getElementById("qb-minutes").value) || 60
      );
      const list_ids = Array.from(
        document.querySelectorAll(
          '#qb-lists-checkboxes input[type="checkbox"]:checked'
        )
      ).map((cb) => Number(cb.value));

      if (list_ids.length === 0) {
        showAlert("Select at least one Blocklist or Whitelist first.", true);
        return;
      }

      const payload = { task_name, duration_minutes, list_ids };
      const isStrict = Boolean(state.status && state.status.strict_mode);

      if (isStrict && duration_minutes > 360) {
        // Trigger chamfered Strict Mode > 6h confirmation modal
        state.pendingStrictLockPayload = payload;
        const unlockDt = new Date(Date.now() + duration_minutes * 60000);
        const listNames = state.lists
          .filter((l) => list_ids.includes(l.id))
          .map((l) => l.name)
          .join(", ");
        document.getElementById("strict-confirm-summary").innerHTML = `
          <div>SESSION: <strong>${escapeHtml(task_name)}</strong></div>
          <div>DURATION: <strong>${escapeHtml(formatMinutesBrief(duration_minutes))}</strong></div>
          <div>UNLOCKS AT: <strong>${escapeHtml(formatDateObj12h(unlockDt, true))}</strong></div>
          <div>POLICIES: ${escapeHtml(listNames)}</div>
        `;
        document.getElementById("strict-confirm-modal").classList.remove("hidden");
        return;
      }

      await executeQuickBlockLaunch(payload);
    });

  document
    .getElementById("btn-cancel-strict-confirm")
    .addEventListener("click", () => {
      state.pendingStrictLockPayload = null;
      document.getElementById("strict-confirm-modal").classList.add("hidden");
    });

  document
    .getElementById("btn-proceed-strict-confirm")
    .addEventListener("click", async () => {
      const payload = state.pendingStrictLockPayload;
      state.pendingStrictLockPayload = null;
      document.getElementById("strict-confirm-modal").classList.add("hidden");
      if (payload) {
        await executeQuickBlockLaunch(payload);
      }
    });

  // Draggable Weekly Schedule Preset Chips & Copy Day to Week
  document.querySelectorAll(".preset-chip").forEach((chip) => {
    const buildPresetObj = () => ({
      title: chip.dataset.presetTitle,
      duration: Number(chip.dataset.presetDur || 60),
      is_break: chip.dataset.presetBreak === "true",
      color: chip.dataset.presetColor || "#d9ff00",
    });

    chip.addEventListener("dragstart", (ev) => {
      const json = JSON.stringify(buildPresetObj());
      ev.dataTransfer.setData("application/x-airlock-preset", json);
      ev.dataTransfer.effectAllowed = "copy";
    });

    chip.addEventListener("click", () => {
      const p = buildPresetObj();
      const nowH = Math.min(22, Math.max(7, new Date().getHours() + 1));
      const startMin = nowH * 60;
      const endMin = Math.min(1439, startMin + p.duration);
      openScheduleModalForCreate(
        getTodayPythonWeekday(),
        minutesToHhmm(startMin),
        minutesToHhmm(endMin),
        p
      );
    });
  });

  document
    .getElementById("btn-copy-day-week")
    .addEventListener("click", copyDayToWeek);

  // Quick-Add Distraction Packs
  document.querySelectorAll(".pack-card").forEach((card) => {
    card.addEventListener("click", () => deployDistractionPack(card.dataset.pack));
  });

  // Rule List Editor Form + Drag & Drop Surface + Searchable Running Apps
  document
    .getElementById("list-target")
    .addEventListener("change", updateListTargetPlaceholders);
  document
    .getElementById("btn-cancel-edit-list")
    .addEventListener("click", resetListForm);
  document
    .getElementById("btn-scan-apps")
    .addEventListener("click", scanRunningApps);
  document
    .getElementById("running-apps-search")
    .addEventListener("input", renderRunningAppsList);
  document.getElementById("btn-close-apps").addEventListener("click", () => {
    document.getElementById("running-apps-panel").classList.add("hidden");
  });

  wireDropSurface(document.getElementById("editor-drop-card"), async (ev) => {
    try {
      const targetSel = document.getElementById("list-target");
      const textarea = document.getElementById("list-items");
      const currentItems = textarea.value
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean);

      // If editor is unlocked and empty, auto-detect whether user dropped .lnk/.exe vs URLs!
      const requestedType =
        !targetSel.disabled && currentItems.length === 0 ? null : targetSel.value;

      const resolved = await resolveDataTransferItems(
        ev.dataTransfer,
        requestedType
      );
      if (
        !targetSel.disabled &&
        currentItems.length === 0 &&
        resolved.detected_target_type
      ) {
        targetSel.value = resolved.detected_target_type;
        updateListTargetPlaceholders();
      }

      const incoming =
        targetSel.value === "app"
          ? resolved.apps || []
          : resolved.websites || [];

      if (incoming.length === 0) {
        showAlert(
          `No valid ${targetSel.value === "app" ? ".exe / .lnk shortcut" : "website domain / URL"} detected in drop.`,
          true
        );
        return;
      }

      const merged = Array.from(new Set([...currentItems, ...incoming]));
      textarea.value = merged.join("\n");
      showAlert(`Resolved & added: ${incoming.join(", ")}`);
    } catch (err) {
      showAlert(err.message, true);
    }
  });

  document
    .getElementById("form-rule-list")
    .addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const editId = document.getElementById("list-edit-id").value;
      const name = document.getElementById("list-name").value.trim();
      const target_type = document.getElementById("list-target").value;
      const mode = document.getElementById("list-mode").value;
      const items = document
        .getElementById("list-items")
        .value.split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean);

      try {
        if (editId) {
          await apiRequest(`/api/lists/${editId}`, {
            method: "PUT",
            body: JSON.stringify({ name, target_type, mode, items }),
          });
          showAlert(`Saved rule list "${name}".`);
        } else {
          await apiRequest("/api/lists", {
            method: "POST",
            body: JSON.stringify({ name, target_type, mode, items }),
          });
          showAlert(`Created rule list "${name}".`);
        }
        resetListForm();
        await refreshAllStaticData();
        await refreshLiveState();
      } catch (err) {
        showAlert(err.message, true);
      }
    });

  // Schedule Modal Events
  document
    .getElementById("btn-open-add-schedule")
    .addEventListener("click", () => openScheduleModalForCreate());
  document
    .getElementById("btn-close-sched-modal")
    .addEventListener("click", closeScheduleModal);
  document
    .getElementById("btn-cancel-sched")
    .addEventListener("click", closeScheduleModal);

  document.getElementById("btn-mode-focus").addEventListener("click", () => {
    setScheduleModalMode(false);
    if (document.getElementById("sched-color").value === "#34d399") {
      setScheduleModalColor("#d9ff00");
    }
  });
  document.getElementById("btn-mode-break").addEventListener("click", () => {
    setScheduleModalMode(true);
    setScheduleModalColor("#34d399");
  });

  document.querySelectorAll("#sched-color-swatches .swatch").forEach((sw) => {
    sw.addEventListener("click", () => setScheduleModalColor(sw.dataset.color));
  });

  document.querySelectorAll(".sched-day-preset").forEach((btn) => {
    btn.addEventListener("click", () => {
      const preset = btn.dataset.preset;
      document
        .querySelectorAll('#sched-days input[type="checkbox"]')
        .forEach((cb) => {
          const day = Number(cb.value);
          cb.checked = preset === "all" ? true : day <= 4;
        });
    });
  });

  document
    .getElementById("form-schedule")
    .addEventListener("submit", async (ev) => {
      ev.preventDefault();
      syncScheduleModalHiddenTimesAndSummary();
      const editId = document.getElementById("sched-edit-id").value;
      const task_name = document.getElementById("sched-task").value.trim();
      const is_break =
        document.getElementById("sched-is-break").value === "true";
      const start_time = document.getElementById("sched-start").value;
      const end_time = document.getElementById("sched-end").value;
      const color = document.getElementById("sched-color").value;
      const enabled = document.getElementById("sched-enabled").checked;
      const days_of_week = Array.from(
        document.querySelectorAll('#sched-days input[type="checkbox"]:checked')
      ).map((cb) => Number(cb.value));
      const list_ids = is_break
        ? []
        : Array.from(
            document.querySelectorAll(
              '#sched-lists-checkboxes input[type="checkbox"]:checked'
            )
          ).map((cb) => Number(cb.value));

      try {
        const body = {
          task_name,
          is_break,
          days_of_week,
          start_time,
          end_time,
          list_ids,
          color,
          enabled,
        };
        if (editId) {
          await apiRequest(`/api/schedules/${editId}`, {
            method: "PUT",
            body: JSON.stringify(body),
          });
          showAlert(`Updated schedule block "${task_name}".`);
        } else {
          await apiRequest("/api/schedules", {
            method: "POST",
            body: JSON.stringify(body),
          });
          showAlert(`Added schedule block "${task_name}".`);
        }
        closeScheduleModal();
        await refreshAllStaticData();
        await refreshLiveState();
      } catch (err) {
        showAlert(err.message, true);
      }
    });

  document
    .getElementById("btn-delete-sched")
    .addEventListener("click", async () => {
      const editId = document.getElementById("sched-edit-id").value;
      if (!editId) return;
      try {
        await apiRequest(`/api/schedules/${editId}`, { method: "DELETE" });
        showAlert("Deleted schedule block.");
        closeScheduleModal();
        await refreshAllStaticData();
        await refreshLiveState();
      } catch (err) {
        showAlert(err.message, true);
      }
    });

  // Wallpaper Studio & Alerts Controls
  document
    .getElementById("toggle-wallpaper-enabled")
    .addEventListener("change", (ev) =>
      patchSettings(
        { wallpaper_enabled: ev.target.checked },
        `Auto-Wallpaper ${ev.target.checked ? "enabled" : "disabled"}.`
      )
    );

  document
    .getElementById("select-wallpaper-theme")
    .addEventListener("change", (ev) =>
      patchSettings(
        { wallpaper_theme: ev.target.value },
        `Wallpaper background set to ${ev.target.value}.`
      )
    );

  document
    .getElementById("btn-reset-earth-wp")
    .addEventListener("click", async () => {
      try {
        const updated = await apiRequest("/api/wallpaper/reset-earth", {
          method: "POST",
        });
        renderSettingsControls(updated);
        reloadWallpaperPreview();
        showAlert("Restored bundled Earth Space background with routine overlay.");
      } catch (err) {
        showAlert(err.message, true);
      }
    });

  const wpDropzone = document.getElementById("wp-dropzone");
  const wpFileInput = document.getElementById("input-custom-wallpaper");
  wpDropzone.addEventListener("click", () => wpFileInput.click());
  wpDropzone.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      wpFileInput.click();
    }
  });
  wpFileInput.addEventListener("change", (ev) => {
    const file = ev.target.files && ev.target.files[0];
    if (file) uploadCustomWallpaperFile(file);
  });
  wireDropSurface(wpDropzone, async (ev) => {
    const file = ev.dataTransfer.files && ev.dataTransfer.files[0];
    if (file) await uploadCustomWallpaperFile(file);
  });

  document
    .getElementById("slider-wp-opacity")
    .addEventListener("input", (ev) => {
      const pct = Number(ev.target.value);
      document.getElementById("wp-opacity-val").textContent = `${pct}%`;
      if (state.opacityDebounceTimer) clearTimeout(state.opacityDebounceTimer);
      state.opacityDebounceTimer = setTimeout(() => {
        patchSettings({ wallpaper_glass_opacity: Number((pct / 100).toFixed(2)) });
      }, 220);
    });

  document.querySelectorAll("#wp-pos-group .pos-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const pos = btn.dataset.pos;
      document
        .querySelectorAll("#wp-pos-group .pos-btn")
        .forEach((b) => b.classList.toggle("active", b.dataset.pos === pos));
      patchSettings(
        { wallpaper_panel_position: pos },
        `Routine overlay anchored to ${pos === "top_right" ? "Top-Right Compact" : "Right Panel"}.`
      );
    });
  });

  document
    .getElementById("btn-apply-wallpaper")
    .addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/wallpaper/apply", { method: "POST" });
        reloadWallpaperPreview();
        showAlert(
          `Applied routine wallpaper to desktop (${res.resolution[0]}x${res.resolution[1]}).`
        );
      } catch (err) {
        showAlert(err.message, true);
      }
    });

  document
    .getElementById("btn-restore-wallpaper")
    .addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/wallpaper/restore", {
          method: "POST",
        });
        showAlert(
          res.restored
            ? "Restored original pre-Airlock Windows desktop wallpaper."
            : "No previous original wallpaper backup recorded yet."
        );
      } catch (err) {
        showAlert(err.message, true);
      }
    });

  document
    .getElementById("btn-reload-wp-preview")
    .addEventListener("click", reloadWallpaperPreview);

  document
    .getElementById("toggle-alerts-enabled")
    .addEventListener("change", (ev) =>
      patchSettings(
        { alerts_enabled: ev.target.checked },
        `Floating pop-up alerts ${ev.target.checked ? "enabled" : "disabled"}.`
      )
    );

  document.querySelectorAll(".btn-test-focus-popup").forEach((btn) => {
    btn.addEventListener("click", () => triggerTestPopup("focus"));
  });
  document.querySelectorAll(".btn-test-break-popup").forEach((btn) => {
    btn.addEventListener("click", () => triggerTestPopup("break"));
  });

  // Settings Toggles
  document
    .getElementById("toggle-strict-mode")
    .addEventListener("change", (ev) =>
      patchSettings(
        { strict_mode: ev.target.checked },
        `Strict Mode ${ev.target.checked ? "ENABLED (Exam-Safe Lock Ready)" : "DISABLED"}.`
      )
    );

  document
    .getElementById("toggle-autostart")
    .addEventListener("change", (ev) =>
      patchSettings(
        { autostart_enabled: ev.target.checked },
        `Windows Startup Auto-Run ${ev.target.checked ? "enabled" : "disabled"}.`
      )
    );

  // Override Stop & Logs
  document
    .getElementById("btn-dev-override")
    .addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/dev/override-stop", {
          method: "POST",
        });
        showAlert(
          `Stopped ${res.stopped_quick_blocks} quick block(s) and disabled ${res.disabled_schedules} active schedule(s).`
        );
        await refreshAllStaticData();
        await refreshLiveState();
      } catch (err) {
        showAlert(err.message, true);
      }
    });

  document
    .getElementById("btn-refresh-status")
    .addEventListener("click", refreshLiveState);
  document
    .getElementById("btn-refresh-logs")
    .addEventListener("click", refreshLiveState);
  document
    .getElementById("btn-clear-logs")
    .addEventListener("click", async () => {
      await apiRequest("/api/logs/blocked", { method: "DELETE" });
      await refreshLiveState();
    });

  await refreshAllStaticData();
  await refreshLiveState();
  setInterval(refreshLiveState, 1500);
});
