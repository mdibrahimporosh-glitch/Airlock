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
const HOUR_HEIGHT = 48;

const state = {
  activeView: "dashboard",
  lists: [],
  schedules: [],
  settings: null,
  status: null,
  alertTimer: null,
  calendarScrolledOnce: false,
};

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function getTodayPythonWeekday() {
  // JS getDay(): 0=Sun..6=Sat -> Python weekday(): 0=Mon..6=Sun
  return (new Date().getDay() + 6) % 7;
}

function hhmmToMinutes(hhmm) {
  const [h, m] = String(hhmm || "00:00").split(":").map(Number);
  return (h || 0) * 60 + (m || 0);
}

function minutesToHhmm(mins) {
  const clamped = ((Math.round(mins) % 1440) + 1440) % 1440;
  const h = Math.floor(clamped / 60);
  const m = clamped % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}

function formatDuration(seconds) {
  if (seconds === null || seconds === undefined) return "--:--";
  const s = Math.max(0, Math.round(Number(seconds)));
  const hrs = Math.floor(s / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const secs = s % 60;
  const pad = (n) => String(n).padStart(2, "0");
  return hrs > 0
    ? `${hrs}:${pad(mins)}:${pad(secs)}`
    : `${pad(mins)}:${pad(secs)}`;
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
// Navigation
// ------------------------------------------------------------------

function switchView(viewName) {
  state.activeView = viewName;
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });
  document.querySelectorAll(".view-section").forEach((sec) => {
    sec.classList.toggle("hidden", sec.id !== `view-${viewName}`);
  });

  if (viewName === "schedule") {
    renderWeeklyCalendar();
    if (!state.calendarScrolledOnce) {
      state.calendarScrolledOnce = true;
      const scroller = document.getElementById("calendar-scroll");
      const targetHour = Math.max(0, new Date().getHours() - 2);
      scroller.scrollTop = targetHour * HOUR_HEIGHT;
    }
  } else if (viewName === "wallpaper") {
    reloadWallpaperPreview();
  } else if (viewName === "settings") {
    loadSystemDiagnostics();
  }
}

// ------------------------------------------------------------------
// Status, Sidebar & Lock-Aware Rendering
// ------------------------------------------------------------------

function activeEnforcedListIds() {
  if (!state.status || !state.status.active_rules) return new Set();
  return new Set(state.status.active_rules.map((r) => r.list_id));
}

function isScheduleLockedNow(sched) {
  if (!state.status || !state.status.is_locked || sched.is_break) return false;
  return (state.status.active_schedule_ids || []).includes(sched.id);
}

function renderStatus(status) {
  state.status = status;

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
    sideState.textContent = isLocked ? "Strict Lock Active" : "Blocking Active";
    sideTask.textContent =
      status.current_tasks && status.current_tasks.length > 0
        ? status.current_tasks.join(", ")
        : "Focus Session";
    sideTimer.textContent = formatDuration(status.remaining_seconds);
  } else {
    dot.className = "status-dot dot-idle";
    sideState.textContent = isStrict ? "Strict Ready" : "Engine Idle";
    sideTask.textContent = status.active_break
      ? `Break: ${status.active_break}`
      : "No active focus block";
    sideTimer.textContent = "--:--";
  }

  // Dashboard Header Pills
  const pillEngine = document.getElementById("pill-engine");
  pillEngine.textContent = status.blocking_active ? "Engine: BLOCKING" : "Engine: IDLE";
  pillEngine.className = `pill ${status.blocking_active ? "pill-active" : "pill-idle"}`;

  const pillProxy = document.getElementById("pill-proxy");
  pillProxy.textContent = status.proxy_enabled
    ? `Proxy: ON (${status.proxy_address})`
    : "Proxy: OFF";
  pillProxy.className = `pill ${status.proxy_enabled ? "pill-active" : "pill-idle"}`;

  const pillStrict = document.getElementById("pill-strict");
  pillStrict.innerHTML = isStrict
    ? "&#128274; Strict Mode: ON"
    : "Strict Mode: OFF";
  pillStrict.className = `pill ${isLocked ? "pill-locked" : isStrict ? "pill-active" : "pill-idle"}`;

  // Hero Countdown Card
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
    ? "Distracting websites and apps are actively blocked"
    : "Start a Quick Lock or add blocks in Weekly Schedule";

  document.getElementById("stat-proxy").textContent = status.proxy_enabled
    ? `ON (${status.proxy_address})`
    : "OFF (Standby)";

  document.getElementById("stat-locked-until").textContent = isLocked
    ? status.locked_until_local || "Until Schedule Ends"
    : "Unlocked";

  // Settings Strict Mode toggle guard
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
    const stopBtn = status.strict_mode
      ? `<button type="button" class="btn btn-secondary btn-xs" disabled title="Strict Mode active">&#128274; Locked</button>`
      : `<button type="button" class="btn btn-danger btn-xs" onclick="stopQuickBlock(${qb.id})">Stop</button>`;

    cards.push(`
      <div class="item-card">
        <div class="item-card-top">
          <div>
            <span class="badge badge-website">Quick Lock</span>
            <strong>${escapeHtml(qb.task_name)}</strong>
            <span class="mono" style="margin-left:6px;color:#38bdf8">${formatDuration(qb.remaining_seconds)}</span>
          </div>
          <div class="btn-row">
            <button type="button" class="btn btn-secondary btn-xs" onclick="extendQuickBlock(${qb.id}, 15)">+15m</button>
            <button type="button" class="btn btn-secondary btn-xs" onclick="extendQuickBlock(${qb.id}, 30)">+30m</button>
            <button type="button" class="btn btn-secondary btn-xs" onclick="extendQuickBlock(${qb.id}, 60)">+1h</button>
            ${stopBtn}
          </div>
        </div>
      </div>
    `);
  }

  for (const r of rules) {
    cards.push(`
      <div class="item-card">
        <div class="item-card-top">
          <div>
            <span class="badge badge-${escapeHtml(r.target_type)}">${escapeHtml(r.target_type)}</span>
            <span class="badge badge-${escapeHtml(r.mode)}">${escapeHtml(r.mode)}</span>
            <strong>${escapeHtml(r.list_name)}</strong>
            <span class="empty-note">(${r.item_count} items)</span>
          </div>
          <span class="mono">${formatDuration(r.remaining_seconds)}</span>
        </div>
        <div class="item-preview">Enforced by ${escapeHtml(r.task_name)} [${escapeHtml(r.source_type)}]</div>
      </div>
    `);
  }

  container.className = "list-stack";
  container.innerHTML = cards.join("");
}

// ------------------------------------------------------------------
// Visual 7-Day Weekly Calendar Grid
// ------------------------------------------------------------------

function initCalendarSkeleton() {
  const gutter = document.getElementById("cal-time-gutter");
  const hoursHtml = [];
  for (let h = 0; h < 24; h++) {
    hoursHtml.push(
      `<div class="cal-hour-label mono">${String(h).padStart(2, "0")}:00</div>`
    );
  }
  gutter.innerHTML = hoursHtml.join("");
}

function buildDaySegmentsForDay(dayIdx) {
  const segments = [];
  for (const sc of state.schedules) {
    const startMin = hhmmToMinutes(sc.start_time);
    const endMin = hhmmToMinutes(sc.end_time);

    if (startMin < endMin) {
      if (sc.days_of_week.includes(dayIdx)) {
        segments.push({
          schedule: sc,
          startMin,
          endMin,
          labelRange: `${sc.start_time} – ${sc.end_time}`,
        });
      }
    } else {
      // Cross-midnight wrap-around (e.g. 23:00 -> 02:00)
      if (sc.days_of_week.includes(dayIdx)) {
        segments.push({
          schedule: sc,
          startMin,
          endMin: 1440,
          labelRange: `${sc.start_time} – ${sc.end_time}`,
        });
      }
      const prevDay = (dayIdx + 6) % 7;
      if (sc.days_of_week.includes(prevDay) && endMin > 0) {
        segments.push({
          schedule: sc,
          startMin: 0,
          endMin,
          labelRange: `00:00 – ${sc.end_time}`,
        });
      }
    }
  }

  segments.sort((a, b) => a.startMin - b.startMin || b.endMin - a.endMin);

  // Simple overlap lane assignment for clean side-by-side rendering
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

function renderWeeklyCalendar() {
  const todayIdx = getTodayPythonWeekday();
  const headerEl = document.getElementById("cal-days-header");
  headerEl.innerHTML = DAY_FULL.map((name, idx) => {
    const cls = idx === todayIdx ? "cal-day-header is-today" : "cal-day-header";
    const suffix = idx === todayIdx ? " • Today" : "";
    return `<div class="${cls}">${escapeHtml(name.slice(0, 3))}${suffix}</div>`;
  }).join("");

  const colsEl = document.getElementById("cal-columns");
  const now = new Date();
  const nowMin = now.getHours() * 60 + now.getMinutes();
  const nowTopPx = (nowMin / 60) * HOUR_HEIGHT;

  const colsHtml = [];
  for (let dayIdx = 0; dayIdx < 7; dayIdx++) {
    const isToday = dayIdx === todayIdx;
    const segments = buildDaySegmentsForDay(dayIdx);

    const eventsHtml = segments
      .map((seg) => {
        const sc = seg.schedule;
        const topPx = (seg.startMin / 60) * HOUR_HEIGHT;
        const heightPx = Math.max(
          22,
          ((seg.endMin - seg.startMin) / 60) * HOUR_HEIGHT - 2
        );
        const widthPct = 96 / seg.totalLanes;
        const leftPct = 2 + seg.lane * widthPct;
        const color = sc.color || (sc.is_break ? "#10b981" : "#3b82f6");
        const lockedIcon = isScheduleLockedNow(sc) ? "&#128274; " : "";
        const breakIcon = sc.is_break ? "&#9749; " : "";
        const disabledCls = sc.enabled ? "" : "is-disabled";

        return `
          <div
            class="cal-event ${disabledCls}"
            data-sched-id="${sc.id}"
            style="top:${topPx}px;height:${heightPx}px;left:${leftPct}%;width:${widthPct - 1}%;background:${escapeHtml(color)}cc;border-left-color:${escapeHtml(color)};"
            title="${escapeHtml(sc.task_name)} (${escapeHtml(seg.labelRange)})"
          >
            <div class="cal-event-title">${lockedIcon}${breakIcon}${escapeHtml(sc.task_name)}</div>
            <div class="cal-event-time mono">${escapeHtml(seg.labelRange)}</div>
          </div>
        `;
      })
      .join("");

    const nowLineHtml = isToday
      ? `<div class="now-indicator-line" style="top:${nowTopPx}px"></div>`
      : "";

    colsHtml.push(`
      <div class="cal-day-col ${isToday ? "is-today" : ""}" data-day="${dayIdx}">
        ${nowLineHtml}
        ${eventsHtml}
      </div>
    `);
  }
  colsEl.innerHTML = colsHtml.join("");

  // Bind click handlers for events and empty slots
  colsEl.querySelectorAll(".cal-event").forEach((el) => {
    el.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const id = Number(el.dataset.schedId);
      openScheduleModalForEdit(id);
    });
  });

  colsEl.querySelectorAll(".cal-day-col").forEach((col) => {
    col.addEventListener("click", (ev) => {
      const rect = col.getBoundingClientRect();
      const clickY = ev.clientY - rect.top;
      const startHour = Math.max(0, Math.min(23, Math.floor(clickY / HOUR_HEIGHT)));
      const endHour = (startHour + 1) % 24;
      const day = Number(col.dataset.day);
      openScheduleModalForCreate(
        day,
        `${String(startHour).padStart(2, "0")}:00`,
        endHour === 0 ? "23:59" : `${String(endHour).padStart(2, "0")}:00`
      );
    });
  });
}

// ------------------------------------------------------------------
// Schedule Modal Controls
// ------------------------------------------------------------------

function setScheduleModalMode(isBreak) {
  document.getElementById("sched-is-break").value = isBreak ? "true" : "false";
  document.getElementById("btn-mode-focus").classList.toggle("active", !isBreak);
  document.getElementById("btn-mode-break").classList.toggle("active", isBreak);
  document.getElementById("sched-lists-field").classList.toggle("hidden", isBreak);
}

function setScheduleModalColor(hex) {
  const clean = (hex || "#3b82f6").toLowerCase();
  document.getElementById("sched-color").value = clean;
  document.querySelectorAll("#sched-color-swatches .swatch").forEach((sw) => {
    sw.classList.toggle("selected", sw.dataset.color === clean);
  });
}

function openScheduleModalForCreate(
  defaultDay = getTodayPythonWeekday(),
  startTime = "09:00",
  endTime = "11:00"
) {
  document.getElementById("sched-modal-title").textContent = "Add Schedule Block";
  document.getElementById("sched-edit-id").value = "";
  document.getElementById("sched-task").value = "";
  document.getElementById("sched-start").value = startTime;
  document.getElementById("sched-end").value = endTime;
  document.getElementById("sched-enabled").checked = true;
  document.getElementById("sched-enabled").disabled = false;
  document.getElementById("btn-mode-break").disabled = false;
  document.getElementById("sched-lock-notice").classList.add("hidden");
  document.getElementById("btn-delete-sched").classList.add("hidden");

  setScheduleModalMode(false);
  setScheduleModalColor("#3b82f6");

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
  document.getElementById("sched-start").value = sc.start_time;
  document.getElementById("sched-end").value = sc.end_time;
  document.getElementById("sched-enabled").checked = sc.enabled;
  document.getElementById("sched-enabled").disabled = locked;
  document.getElementById("btn-mode-break").disabled = locked;

  document
    .getElementById("sched-lock-notice")
    .classList.toggle("hidden", !locked);

  const delBtn = document.getElementById("btn-delete-sched");
  delBtn.classList.remove("hidden");
  delBtn.disabled = locked;
  delBtn.innerHTML = locked ? "&#128274; Locked" : "Delete Block";

  setScheduleModalMode(sc.is_break);
  setScheduleModalColor(sc.color || (sc.is_break ? "#10b981" : "#3b82f6"));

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
// Lists, Logs, Wallpaper & Settings Rendering
// ------------------------------------------------------------------

function renderListSelectors(forceSchedIds = null) {
  const qbBox = document.getElementById("qb-lists-checkboxes");
  const schedBox = document.getElementById("sched-lists-checkboxes");

  for (const [box, forced] of [
    [qbBox, null],
    [schedBox, forceSchedIds],
  ]) {
    const prevChecked = forced
      ? new Set(forced)
      : new Set(
          Array.from(
            box.querySelectorAll('input[type="checkbox"]:checked')
          ).map((el) => Number(el.value))
        );

    if (state.lists.length === 0) {
      box.className = "checkbox-box empty-note";
      box.textContent = "No rule lists available yet.";
      continue;
    }

    box.className = "checkbox-box";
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
}

function renderSavedLists() {
  const container = document.getElementById("saved-lists-container");
  if (state.lists.length === 0) {
    container.className = "list-stack empty-note";
    container.textContent = "No lists created yet.";
    return;
  }

  const lockedIds = activeEnforcedListIds();
  const isStrict = Boolean(state.status && state.status.strict_mode);

  container.className = "list-stack";
  container.innerHTML = state.lists
    .map((rl) => {
      const isListLocked = isStrict && lockedIds.has(rl.id);
      const lockBadge = isListLocked
        ? `<span class="badge badge-locked">&#128274; Active Lock</span>`
        : "";
      const preview =
        rl.items.length > 0 ? rl.items.join(", ") : "(Empty list)";
      const delBtn = isListLocked
        ? `<button type="button" class="btn btn-secondary btn-xs" disabled title="Active in Strict Mode">&#128274; Locked</button>`
        : `<button type="button" class="btn btn-danger btn-xs" onclick="deleteList(${rl.id})">Delete</button>`;

      return `
        <div class="item-card">
          <div class="item-card-top">
            <div>
              ${lockBadge}
              <span class="badge badge-${escapeHtml(rl.target_type)}">${escapeHtml(rl.target_type)}</span>
              <span class="badge badge-${escapeHtml(rl.mode)}">${escapeHtml(rl.mode)}</span>
              <strong>${escapeHtml(rl.name)}</strong>
              <span class="empty-note">(${rl.items.length})</span>
            </div>
            <div class="btn-row">
              <button type="button" class="btn btn-secondary btn-xs" onclick="beginEditList(${rl.id})">${isListLocked ? "Add Items" : "Edit"}</button>
              ${delBtn}
            </div>
          </div>
          <div class="item-preview mono">${escapeHtml(preview)}</div>
        </div>
      `;
    })
    .join("");
}

function renderBlockedLogs(entries) {
  const tbody = document.getElementById("blocked-logs-tbody");
  if (!entries || entries.length === 0) {
    tbody.innerHTML =
      '<tr><td colspan="5" class="empty-cell">No blocked websites or apps recorded yet.</td></tr>';
    return;
  }

  tbody.innerHTML = entries
    .map((e) => {
      const localTime = new Date(e.timestamp_utc).toLocaleTimeString();
      return `
        <tr>
          <td class="mono">${escapeHtml(localTime)}</td>
          <td><span class="badge badge-${escapeHtml(e.target_type)}">${escapeHtml(e.target_type)}</span></td>
          <td class="mono">${escapeHtml(e.target)}</td>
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
    settings.wallpaper_theme || "midnight_slate";
  document.getElementById("toggle-alerts-enabled").checked = Boolean(
    settings.alerts_enabled
  );
  document.getElementById("toggle-autostart").checked = Boolean(
    settings.autostart_enabled
  );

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

async function loadSystemDiagnostics() {
  const box = document.getElementById("settings-sysinfo");
  try {
    const info = await apiRequest("/api/system/info");
    box.innerHTML = `
      <div class="sysinfo-item"><strong>Version:</strong> Airlock v${escapeHtml(info.version)} (${info.is_frozen ? "Standalone .exe" : "Python Source"})</div>
      <div class="sysinfo-item"><strong>Detected Display Resolution:</strong> <span class="mono">${escapeHtml(info.screen_resolution)}</span></div>
      <div class="sysinfo-item"><strong>Local Proxy &amp; Tamper Guard:</strong> <span class="mono">${escapeHtml(info.proxy_address)}</span> (verified every ${escapeHtml(info.proxy_tamper_guard_interval_sec)}s)</div>
      <div class="sysinfo-item"><strong>Auto-Start Command:</strong> <span class="mono">${escapeHtml(info.autostart_command)}</span></div>
      <div class="sysinfo-item"><strong>SQLite WAL Database:</strong> <span class="mono">${escapeHtml(info.db_path)}</span></div>
      <div class="sysinfo-item"><strong>Emergency Proxy Reset Script:</strong> <span class="mono">${escapeHtml(info.restore_script_path)}</span></div>
      <div class="sysinfo-item" style="color:#6ee7b7"><strong>Exam-Week Safety Boundary:</strong> ${escapeHtml(info.safety_note)}</div>
    `;
  } catch (err) {
    box.textContent = `Unable to load diagnostics: ${err.message}`;
  }
}

// ------------------------------------------------------------------
// Data Polling & Actions
// ------------------------------------------------------------------

async function refreshAllStaticData() {
  const [lists, schedules, settings] = await Promise.all([
    apiRequest("/api/lists"),
    apiRequest("/api/schedules"),
    apiRequest("/api/settings"),
  ]);
  state.lists = lists;
  state.schedules = schedules;
  renderSettingsControls(settings);
  renderSavedLists();
  renderListSelectors();
  if (state.activeView === "schedule") {
    renderWeeklyCalendar();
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
    renderSavedLists();
    if (state.activeView === "schedule") {
      renderWeeklyCalendar();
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
    label.textContent = "Executable Names (one .exe per line, e.g. discord.exe)";
    textarea.placeholder = "discord.exe\nsteam.exe\nspotify.exe";
  } else {
    label.textContent = "Domains (one per line, e.g. youtube.com)";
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
  document.getElementById("btn-save-list").textContent = `Save Changes`;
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
  document.getElementById("btn-save-list").textContent = "Create List";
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
    showAlert(`Extended Focus Lock by +${extraMinutes} minutes.`);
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
    textarea.value = existing.concat([exeName]).join("\n");
  }
};

async function scanRunningApps() {
  const panel = document.getElementById("running-apps-panel");
  const listEl = document.getElementById("running-apps-list");
  panel.classList.remove("hidden");
  listEl.textContent = "Scanning running processes...";
  try {
    const apps = await apiRequest("/api/system/running-apps");
    if (apps.length === 0) {
      listEl.textContent = "No non-system running .exe apps found.";
      return;
    }
    listEl.innerHTML = apps
      .map(
        (app) =>
          `<button type="button" class="btn btn-secondary btn-xs mono" title="${escapeHtml(app.exe_path)}" onclick="appendAppToTextarea('${escapeHtml(app.name)}')">+ ${escapeHtml(app.name)}</button>`
      )
      .join("");
  } catch (err) {
    listEl.textContent = `Error: ${err.message}`;
  }
}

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
// Event Wiring
// ------------------------------------------------------------------

document.addEventListener("DOMContentLoaded", async () => {
  initCalendarSkeleton();

  // Sidebar navigation
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  // Quick Block duration presets
  document.querySelectorAll(".qb-preset").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".qb-preset").forEach((b) => b.classList.remove("active-preset"));
      btn.classList.add("active-preset");
      document.getElementById("qb-minutes").value = btn.dataset.min;
    });
  });

  document
    .getElementById("form-quick-block")
    .addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const task_name = document.getElementById("qb-task").value.trim();
      const duration_minutes = Number(document.getElementById("qb-minutes").value);
      const list_ids = Array.from(
        document.querySelectorAll(
          '#qb-lists-checkboxes input[type="checkbox"]:checked'
        )
      ).map((cb) => Number(cb.value));

      if (list_ids.length === 0) {
        showAlert("Select at least one Blocklist or Whitelist first.", true);
        return;
      }

      try {
        await apiRequest("/api/quick-blocks", {
          method: "POST",
          body: JSON.stringify({ task_name, duration_minutes, list_ids }),
        });
        showAlert(`Started Focus Lock "${task_name}" (${duration_minutes} min).`);
        await refreshLiveState();
      } catch (err) {
        showAlert(err.message, true);
      }
    });

  // Rule Lists Form
  document
    .getElementById("list-target")
    .addEventListener("change", updateListTargetPlaceholders);
  document
    .getElementById("btn-cancel-edit-list")
    .addEventListener("click", resetListForm);
  document
    .getElementById("btn-scan-apps")
    .addEventListener("click", scanRunningApps);
  document.getElementById("btn-close-apps").addEventListener("click", () => {
    document.getElementById("running-apps-panel").classList.add("hidden");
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
    if (document.getElementById("sched-color").value === "#10b981") {
      setScheduleModalColor("#3b82f6");
    }
  });
  document.getElementById("btn-mode-break").addEventListener("click", () => {
    setScheduleModalMode(true);
    setScheduleModalColor("#10b981");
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

  // Wallpaper & Alerts Controls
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
        `Wallpaper theme set to ${ev.target.value}.`
      )
    );

  document
    .getElementById("input-custom-wallpaper")
    .addEventListener("change", (ev) => {
      const file = ev.target.files && ev.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = async () => {
        try {
          const updated = await apiRequest("/api/wallpaper/custom-image", {
            method: "POST",
            body: JSON.stringify({ data_url: String(reader.result) }),
          });
          renderSettingsControls(updated);
          reloadWallpaperPreview();
          showAlert("Uploaded custom wallpaper background and updated routine overlay.");
        } catch (err) {
          showAlert(err.message, true);
        }
      };
      reader.readAsDataURL(file);
    });

  document
    .getElementById("btn-apply-wallpaper")
    .addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/wallpaper/apply", { method: "POST" });
        reloadWallpaperPreview();
        showAlert(
          `Applied routine wallpaper (${res.resolution[0]}x${res.resolution[1]}).`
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
            ? "Restored original Windows desktop wallpaper."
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
