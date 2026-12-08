// Shared frontend helpers: API access, staged changes, apply toolbar, live events
// and form controls generated from zigbee2mqtt field metadata.

/* global bootstrap */

export async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  // Session expired: log in again. With staged changes, beforeunload asks first.
  if (res.status === 401) location.assign(`/auth/login?next=${encodeURIComponent(location.pathname)}`);
  if (!res.ok) throw new Error(`${method} ${path}: ${res.status} ${await res.text()}`);
  return res.json();
}

// Minimal DOM builder: el("td", {class: "x", onclick: fn}, child, ...)
export function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat(Infinity)) {
    if (c !== null && c !== undefined && c !== false) e.append(c instanceof Node ? c : String(c));
  }
  return e;
}

export function toast(message, variant = "secondary") {
  const t = el("div", { class: `toast align-items-center text-bg-${variant} border-0`, role: "status" },
    el("div", { class: "d-flex" },
      el("div", { class: "toast-body" }, message),
      el("button", { class: "btn-close btn-close-white me-2 m-auto", "data-bs-dismiss": "toast", type: "button" })));
  document.getElementById("toasts").append(t);
  t.addEventListener("hidden.bs.toast", () => t.remove());
  bootstrap.Toast.getOrCreateInstance(t, { delay: variant === "danger" ? 10000 : 4000 }).show();
}

export function spinner() {
  return el("span", { class: "spinner-border spinner-border-sm", "aria-hidden": "true" });
}

// Run an async action while showing a spinner on the button.
export async function busy(button, action) {
  const label = [...button.childNodes];
  button.disabled = true;
  button.replaceChildren(spinner(), " ", ...label);
  try {
    await action();
  } catch (e) {
    toast(e.message, "danger");
  } finally {
    button.disabled = false;
    button.replaceChildren(...label);
  }
}

// --- staged changes -----------------------------------------------------------------

// key -> {change, label}; a change matches the backend's Change models.
const staged = new Map();
const failed = new Map(); // key -> error message from the last apply
const storeListeners = new Set();
let dryRun = false;

// Adding and removing the same scene replace each other.
export const changeKey = (c) => [c.kind.startsWith("scene_") ? "scene" : c.kind, c.ieee ?? c.id, c.group,
  c.key ?? c.scene ?? Object.keys(c.days)[0]]
  .filter((p) => p !== undefined && p !== null).join("|");

export const store = {
  get: (key) => staged.get(key)?.change,
  error: (key) => failed.get(key),
  keys: () => staged.keys(),
  set(change, label) {
    const key = changeKey(change);
    staged.set(key, { change, label });
    failed.delete(key);
    changed();
  },
  delete(key) {
    staged.delete(key);
    failed.delete(key);
    changed();
  },
};

export function onStoreChange(fn) {
  storeListeners.add(fn);
}

function changed() {
  renderToolbar();
  for (const fn of storeListeners) fn();
}

// Stage `value` for `change`, or drop the staged change if it equals `current`.
export function stageValue(change, value, current, label) {
  if (value === null || value === undefined || value === current) store.delete(changeKey(change));
  else store.set({ ...change, value }, `${label}: ${value}`);
}

function renderToolbar() {
  const pending = document.getElementById("pending");
  pending.textContent = `${staged.size} pending`;
  pending.disabled = staged.size === 0;
  document.getElementById("apply").disabled = staged.size === 0;
  document.getElementById("discard").disabled = staged.size === 0;
  document.getElementById("pending-list").replaceChildren(...[...staged].map(([key, s]) =>
    el("li", {},
      el("div", { class: "dropdown-item-text d-flex align-items-center gap-2 text-nowrap" },
        el("span", { class: failed.has(key) ? "text-danger" : "" }, s.label),
        el("button", { class: "btn-close btn-sm ms-auto", type: "button", "aria-label": "Remove",
          onclick: () => store.delete(key) })))));
  if (staged.size === 0) bootstrap.Dropdown.getInstance(pending)?.hide();
}

async function applyAll() {
  const entries = [...staged];
  const results = await api("POST", "/api/apply", { changes: entries.map(([, s]) => s.change) });
  let ok = 0;
  results.forEach((r, i) => {
    const [key, s] = entries[i];
    if (r.ok) {
      staged.delete(key);
      failed.delete(key);
      ok++;
    } else {
      failed.set(key, r.message);
      toast(`${s.label}: ${r.message}`, "danger");
    }
  });
  if (ok) toast(`${ok} change${ok === 1 ? "" : "s"} ${dryRun ? "logged (dry run, nothing sent)" : "applied"}`, "success");
  changed();
}

document.getElementById("apply").addEventListener("click", (e) => busy(e.currentTarget, applyAll));
document.getElementById("discard").addEventListener("click", () => {
  staged.clear();
  failed.clear();
  changed();
});
window.addEventListener("beforeunload", (e) => {
  if (staged.size) e.preventDefault();
});

// --- live events ----------------------------------------------------------------------

const eventListeners = new Set();

export function onEvent(fn) {
  eventListeners.add(fn);
}

async function renderStatus() {
  const badge = document.getElementById("connection");
  try {
    const s = await api("GET", "/api/status");
    dryRun = s.dry_run;
    document.getElementById("dry-run").classList.toggle("d-none", !s.dry_run);
    badge.className = `badge text-bg-${s.connected ? "success" : "danger"}`;
    badge.textContent = s.connected ? `MQTT · z2m ${s.z2m_version ?? "?"}` : "MQTT disconnected";
    document.getElementById("user").classList.toggle("d-none", !s.user);
    document.getElementById("user-name").textContent = s.user?.name ?? "";
  } catch {
    badge.className = "badge text-bg-danger";
    badge.textContent = "server offline";
  }
}

function connectEvents() {
  const events = new EventSource("/api/events");
  events.onopen = renderStatus;
  events.onerror = renderStatus;
  events.onmessage = (m) => {
    const event = JSON.parse(m.data);
    if (event.type === "status") renderStatus();
    for (const fn of eventListeners) fn(event);
  };
}

// --- pages: each tab has its own URL (/lights, /thermostat, /light/<name>) ----------------
//
// Switching pages uses the History API instead of a page load, so staged changes
// survive. Bootstrap's tab plugin prevents the default navigation on click.

const pageLinks = [...document.querySelectorAll("[data-bs-toggle=tab][href]")];
const lightLink = document.getElementById("light-link");
const pageListeners = new Set();

export const LIGHT_PAGE = "/light/";
export const lightPath = (name) => LIGHT_PAGE + encodeURIComponent(name);

// Called with the path whenever the shown page changes, also between two /light/ pages.
export function onPageChange(fn) {
  pageListeners.add(fn);
}

export function navigate(path) {
  if (location.pathname !== path) history.pushState(null, "", path);
  showPage(path);
}

// Link that switches pages without a page load (keeps staged changes).
export function pageLink(path, ...children) {
  return el("a", { href: path, onclick: (e) => {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    navigate(path);
  } }, ...children);
}

function showPage(path) {
  const link = path.startsWith(LIGHT_PAGE) ? lightLink
    : pageLinks.find((a) => a.getAttribute("href") === path) ?? pageLinks[0];
  bootstrap.Tab.getOrCreateInstance(link).show();
  for (const fn of pageListeners) fn(path);
}

for (const link of pageLinks) {
  link.addEventListener("shown.bs.tab", () => {
    document.title = `${link.textContent} · z2m config`;
    const path = link.getAttribute("href");
    if (location.pathname !== path) history.pushState(null, "", path);
  });
}
window.addEventListener("popstate", () => showPage(location.pathname));

// ES modules are evaluated once, even when imported by several views.
showPage(location.pathname);
renderStatus();
connectEvents();

// Re-render `container` with `render()`. `now` renders unconditionally; `request`
// renders unless the user is typing, pressing a pointer, has a dropdown open, or
// `busy()` is true, in which case it is deferred; `soon` is a debounced `request`
// for live updates; `flush()` runs a deferred render once the interaction is over.
export function renderer(container, render, { busy } = {}) {
  let deferred = false;
  let timer = null;
  // A pointer press inside the container. Leaving an input with a click flushes a
  // deferred render on focusout, between mousedown and mouseup; the click would then
  // land on a replaced button and be lost. So wait until the press (and its click) is over.
  let pressed = false;
  const editing = () => {
    const a = document.activeElement;
    return pressed || busy?.() || container.querySelector(".dropdown-menu.show") !== null ||
      (a && container.contains(a) && a.matches("select, input:not([type=checkbox])"));
  };
  const run = () => {
    if (editing()) {
      deferred = true;
      return;
    }
    deferred = false;
    render();
  };
  const flush = () => deferred && setTimeout(run, 0);
  const release = () => {
    if (!pressed) return;
    pressed = false;
    flush(); // runs after the click, which is dispatched together with pointerup
  };
  container.addEventListener("pointerdown", () => (pressed = true));
  window.addEventListener("pointerup", release);
  window.addEventListener("pointercancel", release);
  container.addEventListener("focusout", flush);
  container.addEventListener("hidden.bs.dropdown", flush);
  return {
    now: render,
    request: run,
    flush,
    soon() {
      clearTimeout(timer);
      timer = setTimeout(run, 300);
    },
  };
}

// --- controls -----------------------------------------------------------------------------

// Form control for a zigbee2mqtt field (enum/binary/numeric/text). `onCommit`
// receives the new value, or null when a numeric/text input is cleared.
export function control(field, value, { onCommit, placeholder, id } = {}) {
  switch (field.type) {
    case "enum": {
      const select = el("select", { class: "form-select form-select-sm", id });
      if (!field.values.includes(value)) {
        select.append(el("option", { value: "", selected: true, disabled: true }, value ?? "—"));
      }
      for (const v of field.values) select.append(el("option", { value: v, selected: v === value }, v));
      select.addEventListener("change", () => onCommit(select.value));
      return select;
    }
    case "binary": {
      const input = el("input", { class: "form-check-input", type: "checkbox", role: "switch", id,
        checked: value === field.value_on });
      input.indeterminate = value === null || value === undefined;
      input.addEventListener("change", () => onCommit(input.checked ? field.value_on : field.value_off));
      return el("div", { class: "form-check form-switch mb-0" }, input);
    }
    case "numeric":
    case "text": {
      const numeric = field.type === "numeric";
      const input = el("input", {
        class: "form-control form-control-sm", id, placeholder,
        type: numeric ? "number" : "text",
        style: numeric ? "max-width: 7rem" : undefined,
        min: field.value_min, max: field.value_max,
        step: numeric ? (field.value_step ?? "any") : undefined,
        pattern: field.pattern,
        value: value ?? "",
      });
      input.addEventListener("change", () => {
        input.classList.toggle("is-invalid", !input.checkValidity());
        if (!input.checkValidity()) return;
        if (input.value === "") onCommit(null);
        else onCommit(numeric ? Number(input.value) : input.value);
      });
      if (!field.unit) return input;
      return el("div", { class: "input-group input-group-sm flex-nowrap w-auto" },
        input, el("span", { class: "input-group-text" }, field.unit));
    }
    default:
      return el("span", { class: "text-body-secondary" }, String(value ?? "—"));
  }
}

// Outline a control (or the input inside a wrapper) as staged/failed.
export function markControl(ctl, key) {
  const state = store.error(key) ? "border-danger" : store.get(key) ? "border-warning" : null;
  if (state) (ctl.querySelector("input, select") ?? ctl).classList.add(state, "border-2");
}

export function pendingBadge(key) {
  const error = store.error(key);
  if (error) return el("span", { class: "badge text-bg-danger ms-1", title: error }, "failed");
  if (store.get(key)) return el("span", { class: "badge text-bg-warning ms-1" }, "pending");
  return null;
}

// --- colours ------------------------------------------------------------------------------

// CSS colour for CIE xy (sRGB, gamma-corrected, scaled so the brightest channel is 255).
export function xyToRgb(x, y) {
  const Y = 1;
  const X = (Y / y) * x;
  const Z = (Y / y) * (1 - x - y);
  const lin = [
    X * 3.2406 - Y * 1.5372 - Z * 0.4986,
    -X * 0.9689 + Y * 1.8758 + Z * 0.0415,
    X * 0.0557 - Y * 0.2040 + Z * 1.0570,
  ].map((c) => Math.max(c, 0));
  const max = Math.max(...lin, 1e-6);
  const rgb = lin.map((c) => {
    c /= max;
    c = c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055;
    return Math.round(255 * c);
  });
  return `rgb(${rgb.join(" ")})`;
}
