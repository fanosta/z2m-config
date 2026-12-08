// Thermostat page: weekly schedule per schedule group, edited directly on the
// day bars, and long-term settings generated from the device's expose metadata.
// (Not named thermostat.js: EasyPrivacy blocks any URL ending in /thermostat.js.)

import { api, busy, changeKey, control, el, markControl, onEvent, onStoreChange, pendingBadge, renderer, stageValue, store, toast }
  from "./common.js";

const root = document.getElementById("thermostats");
const DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
const DAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const GROUPS = ["1", "2", "3"];
const MAX_TRANSITIONS = 12;
const DAY_MINUTES = 24 * 60;
const SNAP = 15; // minutes when dragging a boundary; FINE_SNAP with Shift
const FINE_SNAP = 5;
const PX_PER_STEP = 6; // vertical drag distance per temperature step
const DOUBLE_TAP_MS = 400;
// Segment colours: ColorBrewer RdYlBu (https://colorbrewer2.org) anchored at °C,
// linearly interpolated in sRGB between stops and clamped outside.
const TEMP_STOPS = [
  [16, "#4575b4"], // blue
  [18, "#74add1"],
  [20, "#abd9e9"], // light blue
  [22, "#fee090"], // yellow
  [23, "#fdae61"], // orange
  [24, "#f46d43"],
  [25, "#d73027"], // red
];

let data = [];
const selectedGroup = new Map(); // ieee -> schedule group shown
let drag = null; // active pointer gesture on a day bar; live re-renders wait for it
let lastTap = null; // {key, time} of the last tap on a boundary, for double-tap delete
let selected = null; // {id, index} of the period whose popout is open
let focusPopout = false; // focus the popout's input after the next render
// Live re-renders wait while dragging or while focus is in the popout.
const view = renderer(root, render,
  { busy: () => drag !== null || document.activeElement?.closest(".schedule-popout") != null });

// Bootstrap Icons (https://icons.getbootstrap.com, MIT), inlined.
const ICONS = {
  plus: '<path fill-rule="evenodd" d="M8 2a.5.5 0 0 1 .5.5v5h5a.5.5 0 0 1 0 1h-5v5a.5.5 0 0 1-1 0v-5h-5a.5.5 0 0 1 0-1h5v-5A.5.5 0 0 1 8 2"/>',
  trash: '<path d="M5.5 5.5A.5.5 0 0 1 6 6v6a.5.5 0 0 1-1 0V6a.5.5 0 0 1 .5-.5m2.5 0a.5.5 0 0 1 .5.5v6a.5.5 0 0 1-1 0V6a.5.5 0 0 1 .5-.5m3 .5a.5.5 0 0 0-1 0v6a.5.5 0 0 0 1 0z"/>'
    + '<path d="M14.5 3a1 1 0 0 1-1 1H13v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V4h-.5a1 1 0 0 1-1-1V2a1 1 0 0 1 1-1H6a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1h3.5a1 1 0 0 1 1 1zM4.118 4 4 4.059V13a1 1 0 0 0 1 1h6a1 1 0 0 0 1-1V4.059L11.882 4zM2.5 3h11V2h-11z"/>',
};

function icon(name) {
  const span = document.createElement("span");
  span.innerHTML = `<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" fill="currentColor" class="bi" viewBox="0 0 16 16" aria-hidden="true">${ICONS[name]}</svg>`;
  return span.firstElementChild;
}

async function load() {
  try {
    data = await api("GET", "/api/thermostats");
    view.now();
  } catch (e) {
    toast(e.message, "danger");
  }
}

// --- schedule strings ("HH:mm/temp HH:mm/temp ...") <-> [{m: minutes, temp}] ------------

const pad = (n) => String(n).padStart(2, "0");
const fmt = (m) => `${Math.floor(m / 60)}:${pad(m % 60)}`; // display: 7:00
const deviceTime = (m) => `${pad(Math.floor(m / 60))}:${pad(m % 60)}`; // device: 07:00
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

function parseSchedule(value) {
  if (!value) return null;
  // The device pads read-back values to 12 transitions by repeating the last one.
  const byTime = new Map();
  for (const token of value.trim().split(/\s+/)) {
    const m = /^([01]\d|2[0-3]):([0-5]\d)\/(\d+(?:\.\d{1,2})?)$/.exec(token);
    if (!m) return null;
    const minutes = Number(m[1]) * 60 + Number(m[2]);
    byTime.set(minutes, { m: minutes, temp: Number(m[3]) });
  }
  const transitions = [...byTime.values()].sort((a, b) => a.m - b.m);
  return transitions[0]?.m === 0 ? transitions : null;
}

const scheduleToString = (transitions) => transitions.map((t) => `${deviceTime(t.m)}/${t.temp}`).join(" ");

function sameSchedule(a, b) {
  const pa = parseSchedule(a);
  const pb = parseSchedule(b);
  return pa && pb ? scheduleToString(pa) === scheduleToString(pb) : a === b;
}

// After moving a boundary: drop transitions pushed to 24:00 and, where two share
// a time, keep the one that was dragged onto the other's position (the later one).
function normalize(transitions) {
  const out = [];
  for (const t of transitions) {
    if (t.m >= DAY_MINUTES) continue;
    if (out.length && out.at(-1).m === t.m) out[out.length - 1] = t;
    else out.push(t);
  }
  transitions.splice(0, transitions.length, ...out);
}

const hexRgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));

function tempColor(temp) {
  const i = TEMP_STOPS.findIndex(([t]) => t >= temp);
  if (i === 0) return hexRgb(TEMP_STOPS[0][1]);
  if (i === -1) return hexRgb(TEMP_STOPS.at(-1)[1]);
  const [[t0, c0], [t1, c1]] = [TEMP_STOPS[i - 1], TEMP_STOPS[i]];
  const [a, b] = [hexRgb(c0), hexRgb(c1)];
  return a.map((v, k) => Math.round(v + (b[k] - v) * (temp - t0) / (t1 - t0)));
}

// Dark or white text, whichever contrasts more (WCAG relative luminance).
function textColor(rgb) {
  const lin = (v) => (v /= 255) <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  const [r, g, b] = rgb.map(lin);
  const lum = 0.2126 * r + 0.7152 * g + 0.0722 * b;
  const DARK = 0.016; // luminance of #212529
  return (lum + 0.05) / (DARK + 0.05) > 1.05 / (lum + 0.05) ? "#212529" : "#fff";
}

function tempStyle(temp) {
  const rgb = tempColor(temp);
  return `background-color: rgb(${rgb.join(" ")}); color: ${textColor(rgb)}`;
}

// --- staging -----------------------------------------------------------------------------

const scheduleChange = (t, group, day, value) =>
  ({ kind: "schedule", ieee: t.ieee, group, days: { [day]: value } });

const scheduleKey = (t, group, day) => changeKey(scheduleChange(t, group, day, ""));

function dayValue(t, group, day) {
  const staged = store.get(scheduleKey(t, group, day));
  return staged ? staged.days[day] : t.schedule.groups[group]?.[day] ?? null;
}

function stageSchedule(t, group, day, value) {
  const parsed = parseSchedule(value);
  if (parsed) value = scheduleToString(parsed);
  const current = t.schedule.groups[group]?.[day] ?? null;
  if (sameSchedule(value, current)) store.delete(scheduleKey(t, group, day));
  else store.set(scheduleChange(t, group, day, value), `${t.name} · group ${group} · ${DAY_LABELS[DAYS.indexOf(day)]}: ${value}`);
}

// --- day bar -----------------------------------------------------------------------------

const pct = (m) => `${(m / DAY_MINUTES) * 100}%`;

function barContent(transitions, id, active, selectedIndex) {
  const segments = el("div", { class: "schedule-segs" }, transitions.map((tr, i) => {
    const end = transitions[i + 1]?.m ?? DAY_MINUTES;
    return el("div", {
      class: `schedule-seg ${i === selectedIndex ? "selected" : ""}`, tabindex: "0", role: "button",
      "data-index": i, "data-focus-id": `${id}|seg|${i}`, "aria-pressed": String(i === selectedIndex),
      "aria-label": `${fmt(tr.m)} to ${fmt(end)}, ${tr.temp} °C`,
      style: `left: ${pct(tr.m)}; width: ${pct(end - tr.m)}; ${tempStyle(tr.temp)}`,
    }, el("span", {}, `${tr.temp}°`), el("small", {}, `${fmt(tr.m)}–${fmt(end)}`));
  }));
  const handles = transitions.slice(1).map((tr, k) => el("div", {
    class: `schedule-handle ${active?.mode === "time" && active.index === k + 1 ? "active" : ""}`,
    tabindex: "0", role: "slider", "data-index": k + 1, "data-focus-id": `${id}|handle|${k + 1}`,
    "aria-label": "Transition time", "aria-valuetext": fmt(tr.m), style: `left: ${pct(tr.m)}`,
  }));
  let badge = null;
  if (active?.mode === "time" || active?.mode === "temp") {
    const tr = transitions[active.index];
    const end = transitions[active.index + 1]?.m ?? DAY_MINUTES;
    badge = active.mode === "time"
      ? el("span", { class: "schedule-badge badge text-bg-primary", style: `left: ${pct(tr.m)}` }, fmt(tr.m))
      : el("span", { class: "schedule-badge badge text-bg-primary", style: `left: ${pct((tr.m + end) / 2)}` }, `${tr.temp} °C`);
  }
  return [segments, ...handles, badge].filter(Boolean);
}

function dayRow(t, group, day, dayIndex) {
  const key = scheduleKey(t, group, day);
  const staged = store.get(key);
  const value = dayValue(t, group, day);
  const transitions = parseSchedule(value);
  const id = `${t.ieee}|${group}|${day}`;
  const failed = store.error(key);
  const head = el("div", { class: `small text-nowrap ${failed ? "text-danger" : "text-body-secondary"}` },
    DAY_LABELS[dayIndex], staged ? el("span", { class: "text-warning ms-1", "aria-label": "pending" }, "●") : null);

  if (!transitions) {
    return el("div", { class: "schedule-row" }, head,
      el("div", { class: "schedule-bar" },
        el("div", { class: "schedule-segs bg-body-secondary d-flex align-items-center justify-content-center small text-body-secondary" },
          value ? `invalid: ${value}` : "unknown")),
      el("div"));
  }

  const temp = t.schedule.temp;
  const clampTemp = (v) => Number(clamp(Math.round(v / temp.step) * temp.step, temp.min, temp.max).toFixed(2));
  const bar = el("div", { class: `schedule-bar ${failed ? "failed" : staged ? "pending" : ""}` });
  const selectedIndex = selected?.id === id && selected.index < transitions.length ? selected.index : null;
  const paint = () => bar.replaceChildren(...barContent(transitions, id, drag?.id === id ? drag : null, selectedIndex));
  const commit = () => stageSchedule(t, group, day, scheduleToString(transitions));
  const toggleSelected = (index) => {
    selected = selectedIndex === index ? null : { id, index };
    focusPopout = selected !== null;
    view.now();
  };
  // Indices shift when transitions are added or removed elsewhere: close the editor.
  const dropSelectionIfShifted = (count) => {
    if (transitions.length !== count && selected?.id === id) selected = null;
  };
  paint();

  // Midpoint of period i for "Add transition", or null if it is too short to split.
  function splitPoint(i) {
    const start = transitions[i].m;
    const end = transitions[i + 1]?.m ?? DAY_MINUTES;
    for (const snap of [SNAP, FINE_SNAP, 1]) {
      const m = Math.round((start + end) / 2 / snap) * snap;
      if (m > start && m < end) return m;
    }
    return null;
  }

  function periodPopout(i) {
    const tr = transitions[i];
    const end = transitions[i + 1]?.m ?? DAY_MINUTES;
    const at = splitPoint(i);
    const full = transitions.length >= MAX_TRANSITIONS;
    // Live update: repaint the bar and stage the change, but keep this input (and
    // its spinner) alive; the full re-render waits until focus leaves the popout.
    const input = el("input", { class: "form-control", type: "number", value: tr.temp, min: temp.min,
      max: temp.max, step: temp.step, "aria-label": "Temperature", "data-focus-id": `${id}|temp` });
    input.addEventListener("input", () => {
      const v = Number(input.value);
      if (input.value === "" || !(v >= temp.min && v <= temp.max)) return;
      tr.temp = clampTemp(v);
      paint();
      commit();
    });
    // Buttons keep focus in the popout on mouse down, so no re-render swaps them out mid-click.
    const keepFocus = (e) => e.preventDefault();
    const action = (iconName, label, cls, onclick, disabled, focus) => el("button", {
      class: `btn btn-sm ${cls} d-inline-flex align-items-center gap-1`, type: "button", disabled,
      "data-focus-id": `${id}|${focus}`, onmousedown: keepFocus, onclick,
    }, icon(iconName), label);
    return el("div", {
      class: "popover bs-popover-bottom schedule-popout", role: "dialog",
      "aria-label": `${DAY_LABELS[dayIndex]} ${fmt(tr.m)}–${fmt(end)}`, "data-center": (tr.m + end) / 2 / DAY_MINUTES,
    },
    el("div", { class: "popover-arrow" }),
    el("div", { class: "popover-body d-flex flex-column gap-2" },
      el("div", { class: "d-flex align-items-center gap-2" },
        el("div", { class: "input-group input-group-sm flex-nowrap" }, input,
          el("span", { class: "input-group-text" }, "°C")),
        el("button", { class: "btn-close", type: "button", "aria-label": "Close", onmousedown: keepFocus,
          onclick: () => toggleSelected(i) })),
      el("div", { class: "d-flex gap-2" },
        action("plus", "Add transition", "btn-outline-primary", () => {
          transitions.splice(i + 1, 0, { m: at, temp: tr.temp });
          selected = { id, index: i + 1 };
          commit();
          view.now();
        }, at === null || full, "add"),
        action("trash", "Delete", "btn-outline-danger", () => {
          transitions.splice(i, 1);
          selected = { id, index: i - 1 };
          commit();
          view.now();
        }, i === 0, "delete")),
      full ? el("small", { class: "text-body-secondary" }, `At most ${MAX_TRANSITIONS} transitions per day.`) : null));
  }

  bar.addEventListener("pointerdown", (e) => {
    const target = e.target.closest(".schedule-handle, .schedule-seg");
    if (e.button !== 0 || !target) return;
    const rect = bar.getBoundingClientRect();
    const index = Number(target.dataset.index);
    const before = scheduleToString(transitions);
    const count = transitions.length;
    const minuteAt = (x, fine) => {
      const snap = fine ? FINE_SNAP : SNAP;
      return Math.round(((x - rect.left) / rect.width) * DAY_MINUTES / snap) * snap;
    };
    drag = { id, index, mode: target.classList.contains("schedule-handle") ? "time" : "press",
      x: e.clientX, y: e.clientY, temp: transitions[index].temp, moved: false };
    bar.setPointerCapture(e.pointerId);

    const move = (ev) => {
      const dx = ev.clientX - drag.x;
      const dy = ev.clientY - drag.y;
      if (drag.mode === "press") {
        if (Math.abs(dy) >= 4 && Math.abs(dy) > Math.abs(dx)) drag.mode = "temp";
        else if (Math.abs(dx) >= 6) drag.mode = "none";
      }
      if (drag.mode === "time") {
        const lo = transitions[index - 1].m;
        const hi = transitions[index + 1]?.m ?? DAY_MINUTES;
        transitions[index].m = clamp(minuteAt(ev.clientX, ev.shiftKey), lo, hi);
      } else if (drag.mode === "temp") {
        transitions[index].temp = clampTemp(drag.temp - Math.round(dy / PX_PER_STEP) * temp.step);
      } else {
        return;
      }
      drag.moved = true;
      paint();
    };

    const end = (ev) => {
      bar.removeEventListener("pointermove", move);
      bar.removeEventListener("pointerup", end);
      bar.removeEventListener("pointercancel", end);
      const { mode, moved } = drag;
      drag = null;
      if (ev.type === "pointercancel") {
        transitions.splice(0, transitions.length, ...parseSchedule(before));
      } else if (mode === "press") {
        toggleSelected(index);
      } else if (mode === "time" && !moved) {
        // Double tap on a boundary deletes its transition.
        const tapKey = `${id}|${index}`;
        if (lastTap?.key === tapKey && ev.timeStamp - lastTap.time < DOUBLE_TAP_MS) {
          transitions.splice(index, 1);
          lastTap = null;
        } else {
          lastTap = { key: tapKey, time: ev.timeStamp };
        }
      } else if (mode === "time") {
        normalize(transitions);
      }
      dropSelectionIfShifted(count);
      if (scheduleToString(transitions) !== before) commit();
      else if (moved) paint();
      view.flush();
    };

    bar.addEventListener("pointermove", move);
    bar.addEventListener("pointerup", end);
    bar.addEventListener("pointercancel", end);
  });

  bar.addEventListener("keydown", (e) => {
    const target = e.target.closest(".schedule-handle, .schedule-seg");
    if (!target) return;
    const i = Number(target.dataset.index);
    const isHandle = target.classList.contains("schedule-handle");
    const count = transitions.length;
    if (!isHandle && (e.key === "Enter" || e.key === " ")) {
      e.preventDefault();
      toggleSelected(i);
      return;
    }
    if ((e.key === "Delete" || e.key === "Backspace") && i > 0) {
      transitions.splice(i, 1);
    } else if (!isHandle && (e.key === "ArrowUp" || e.key === "ArrowDown")) {
      transitions[i].temp = clampTemp(transitions[i].temp + (e.key === "ArrowUp" ? 1 : -1) * temp.step);
    } else if (isHandle && (e.key === "ArrowLeft" || e.key === "ArrowRight")) {
      const step = (e.shiftKey ? FINE_SNAP : SNAP) * (e.key === "ArrowRight" ? 1 : -1);
      const lo = transitions[i - 1].m + 1;
      const hi = (transitions[i + 1]?.m ?? DAY_MINUTES) - 1;
      transitions[i].m = clamp(transitions[i].m + step, lo, hi);
    } else {
      return;
    }
    e.preventDefault();
    dropSelectionIfShifted(count);
    commit();
  });

  const cell = el("div", { class: "schedule-cell" }, bar, selectedIndex === null ? null : periodPopout(selectedIndex));
  return el("div", { class: "schedule-row" }, head, cell, dayMenu(t, group, day, value, Boolean(staged)));
}

function dayMenu(t, group, day, value, staged) {
  const copy = (days) => days.filter((d) => d !== day).forEach((d) => stageSchedule(t, group, d, value));
  const item = (label, onclick, disabled = false) =>
    el("li", {}, el("button", { class: "dropdown-item", type: "button", disabled, onclick }, label));
  return el("div", { class: "dropdown" },
    el("button", { class: "btn btn-sm btn-link text-body-secondary text-decoration-none px-1 py-0", type: "button",
      "data-bs-toggle": "dropdown", "aria-expanded": "false",
      "aria-label": `${DAY_LABELS[DAYS.indexOf(day)]} actions` }, "⋯"),
    el("ul", { class: "dropdown-menu dropdown-menu-end" },
      item("Copy to Mon–Fri", () => copy(DAYS.slice(0, 5))),
      item("Copy to Sat–Sun", () => copy(DAYS.slice(5))),
      item("Copy to all days", () => copy(DAYS)),
      el("li", {}, el("hr", { class: "dropdown-divider" })),
      item("Revert day", () => store.delete(scheduleKey(t, group, day)), !staged)));
}

function axis() {
  const hours = [0, 3, 6, 9, 12, 15, 18, 21, 24];
  return el("div", { class: "schedule-row mb-1" }, el("div"),
    el("div", { class: "schedule-axis" }, hours.map((h) =>
      el("span", { class: h % 6 ? "d-none d-md-inline" : null, style: `left: ${pct(h * 60)}` }, `${h}:00`))),
    el("div"));
}

function legend() {
  const [lo, hi] = [TEMP_STOPS[0][0], TEMP_STOPS.at(-1)[0]];
  const gradient = TEMP_STOPS.map(([t, c]) => `${c} ${((t - lo) / (hi - lo)) * 100}%`).join(", ");
  return el("div", { class: "d-flex align-items-center gap-2 mt-2 small text-body-secondary" },
    `≤ ${lo} °C`,
    el("span", { class: "temp-scale", "aria-hidden": "true", style: `background: linear-gradient(to right, ${gradient})` }),
    `≥ ${hi} °C`);
}

function scheduleOverview(t, group) {
  if (t.schedule.loading.includes(group)) {
    return el("div", { class: "d-flex align-items-center gap-2 text-body-secondary py-4" },
      el("span", { class: "spinner-border spinner-border-sm" }), `Reading schedule group ${group} from the device…`);
  }
  if (!t.schedule.groups[group]) {
    return el("div", { class: "alert alert-secondary py-2 my-2" },
      `Schedule group ${group} has not been read yet. Use “Reload group”.`);
  }
  return el("div", {}, axis(), DAYS.map((day, i) => dayRow(t, group, day, i)), legend(),
    el("div", { class: "form-text" },
      "Click a period to change its temperature or to add or delete a transition. ",
      "Drag a boundary to move it (Shift: 5-minute steps); double-click it or drag it onto a neighbour to delete it. ",
      "Keyboard: Enter opens a period, ↑/↓ change its temperature, ←/→ move a boundary, Delete removes. ",
      "Changes are staged until you press Apply."));
}

// --- settings ------------------------------------------------------------------------------

function settingField(t, { field, value }) {
  const change = { kind: "device_attr", ieee: t.ieee, key: field.property };
  const key = changeKey(change);
  const staged = store.get(key);
  const id = `setting-${t.ieee}-${field.property}`;
  const ctl = control(field, staged ? staged.value : value, {
    id,
    onCommit: (v) => stageValue(change, v, value, `${t.name} · ${field.label}`),
  });
  markControl(ctl, key);
  return el("div", { class: "mb-3" },
    el("label", { class: "form-label small fw-medium mb-1", for: id }, field.label, pendingBadge(key)),
    ctl,
    field.description && el("div", { class: "form-text mt-1" }, field.description));
}

function settings(t) {
  return el("div", { class: "row g-3" }, t.sections.map((s) =>
    el("div", { class: "col-md-6 col-xxl-3" },
      el("div", { class: "card h-100" },
        el("div", { class: "card-header small fw-medium" }, s.title),
        el("div", { class: "card-body pb-0" }, s.fields.map((f) => settingField(t, f)))))));
}

// --- card per thermostat ---------------------------------------------------------------------

function settingValue(t, prop) {
  const staged = store.get(changeKey({ kind: "device_attr", ieee: t.ieee, key: prop }));
  if (staged) return staged.value;
  for (const s of t.sections) for (const f of s.fields) if (f.field.property === prop) return f.value;
  return null;
}

function thermostatCard(t) {
  const activeGroup = settingValue(t, "schedule_active_group");
  const group = selectedGroup.get(t.ieee) ?? t.schedule.active_group ?? "1";
  const refresh = (groups, includeSettings) =>
    api("POST", `/api/thermostats/${t.ieee}/refresh?${groups.map((g) => `groups=${g}`).join("&")}&settings=${includeSettings}`);

  const reloadAll = el("button", { class: "btn btn-sm btn-outline-secondary", type: "button" }, "Reload");
  reloadAll.addEventListener("click", () => busy(reloadAll, () => refresh(GROUPS, true)));
  const reloadGroup = el("button", { class: "btn btn-sm btn-outline-secondary", type: "button" }, "Reload group");
  reloadGroup.addEventListener("click", () => busy(reloadGroup, () => refresh([group], false)));
  const makeActive = el("button", { class: "btn btn-sm btn-outline-success", type: "button",
    disabled: activeGroup === group }, activeGroup === group ? "Active group" : "Make active");
  makeActive.addEventListener("click", () =>
    stageValue({ kind: "device_attr", ieee: t.ieee, key: "schedule_active_group" }, group,
      t.schedule.active_group, `${t.name} · Schedule active group`));

  const pills = el("ul", { class: "nav nav-pills" }, GROUPS.map((g) => {
    const pending = DAYS.some((d) => store.get(scheduleKey(t, g, d)));
    return el("li", { class: "nav-item" },
      el("button", { class: `nav-link py-1 ${g === group ? "active" : ""}`, type: "button", onclick: () => {
        selectedGroup.set(t.ieee, g);
        view.now();
      } },
      `Group ${g}`,
      g === activeGroup ? el("span", { class: "badge text-bg-success ms-1" }, "active") : null,
      t.schedule.loading.includes(g) ? el("span", { class: "spinner-border spinner-border-sm ms-1" }) : null,
      pending ? el("span", { class: "badge text-bg-warning ms-1" }, "pending") : null));
  }));

  const mode = settingValue(t, "system_mode");
  return el("div", { class: "card mb-3" },
    el("div", { class: "card-header d-flex align-items-center gap-2" },
      el("h2", { class: "h6 mb-0" }, t.name),
      el("small", { class: "text-body-secondary" }, t.model),
      el("div", { class: "ms-auto" }, reloadAll)),
    el("div", { class: "card-body" },
      el("div", { class: "d-flex align-items-center gap-2 flex-wrap mb-3" },
        el("h3", { class: "h6 mb-0 me-2" }, "Weekly schedule"), pills,
        el("div", { class: "ms-auto d-flex gap-2" }, makeActive, reloadGroup)),
      mode && mode !== "auto"
        ? el("div", { class: "alert alert-info py-1 px-2 small" },
          `System mode is “${mode}”; the schedule is only followed in “auto”.`)
        : null,
      scheduleOverview(t, group)),
    el("div", { class: "card-body border-top" },
      el("h3", { class: "h6 mb-3" }, "Settings"),
      settings(t)));
}

// Anchor a popout under the centre of its period, kept inside the bar's width.
function placePopout(pop) {
  const width = pop.parentElement.clientWidth;
  const x = Number(pop.dataset.center) * width;
  const left = clamp(x - pop.offsetWidth / 2, 0, Math.max(0, width - pop.offsetWidth));
  pop.style.left = `${left}px`;
  pop.querySelector(".popover-arrow").style.left = `calc(${x - left}px - var(--bs-popover-arrow-width) / 2)`;
}

const focusById = (focusId) => root.querySelector(`[data-focus-id="${CSS.escape(focusId)}"]`)?.focus();

function render() {
  const focusId = document.activeElement?.dataset?.focusId;
  root.replaceChildren(...(data.length
    ? data.map(thermostatCard)
    : [el("div", { class: "alert alert-secondary" }, "No supported thermostats found.")]));
  root.querySelectorAll(".schedule-popout").forEach(placePopout);
  if (focusPopout) {
    focusPopout = false;
    const input = root.querySelector(".schedule-popout input");
    input?.focus();
    input?.select();
  } else if (focusId) {
    focusById(focusId);
  }
}

function closePopout({ refocus = false } = {}) {
  if (!selected) return;
  const segment = `${selected.id}|seg|${selected.index}`;
  selected = null;
  view.now();
  if (refocus) focusById(segment);
}

onStoreChange(view.request);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !document.querySelector(".dropdown-menu.show")) closePopout({ refocus: true });
});
// Close on clicks outside the popout and the periods (periods toggle it themselves).
document.addEventListener("click", (e) => {
  if (selected && !e.target.closest(".schedule-popout, .schedule-seg")) setTimeout(closePopout);
});
const placeAll = () => root.querySelectorAll(".schedule-popout").forEach(placePopout);
window.addEventListener("resize", placeAll);
document.addEventListener("shown.bs.tab", placeAll);
onEvent((e) => {
  if (e.type === "status") return;
  clearTimeout(load.timer);
  load.timer = setTimeout(async () => {
    data = await api("GET", "/api/thermostats").catch(() => data);
    view.soon();
  }, 300);
});
load();
