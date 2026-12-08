// Lights tab: Hue bulb table (power-on attributes + z2m options) and groups table.

import { api, busy, changeKey, control, el, lightPath, markControl, onEvent, onStoreChange, pageLink, renderer,
  stageValue, store, toast } from "./common.js";

const root = document.getElementById("lights");
let data = null;
let sort = { key: "name", dir: 1 };
const selected = new Set();
const bulk = { column: null, value: null };

const view = renderer(root, render);

async function load() {
  try {
    data = await api("GET", "/api/lights");
    view.now();
  } catch (e) {
    toast(e.message, "danger");
  }
}

// --- cells -----------------------------------------------------------------------------

function changeFor(column, target) {
  if (column.kind === "attr") return { kind: "device_attr", ieee: target, key: column.key };
  return typeof target === "number"
    ? { kind: "group_option", id: target, key: column.key }
    : { kind: "device_option", ieee: target, key: column.key };
}

function kelvin(mired) {
  return `≈ ${Math.round(1e6 / mired / 50) * 50} K`;
}

// Value a cell currently has on the device/in the config (options fall back to their default).
const effective = (cell) => cell.value ?? cell.default ?? null;

function cellTd(column, target, name, cell) {
  if (!cell) return el("td", { class: "text-body-secondary" }, "—");
  const change = changeFor(column, target);
  const key = changeKey(change);
  const staged = store.get(key);
  // Unset numeric/text options stay empty and show their default as placeholder.
  const typed = cell.field.type === "numeric" || cell.field.type === "text";
  const shown = staged ? staged.value : typed ? cell.value ?? null : effective(cell);
  const ctl = control(cell.field, shown, {
    placeholder: cell.default ?? undefined,
    onCommit: (v) => stageValue(change, v, effective(cell), `${name} · ${column.label}`),
  });
  markControl(ctl, key);
  const error = store.error(key);
  const hint = cell.field.unit === "mired" && shown ? kelvin(shown)
    : cell.field.type === "binary" && cell.value == null && cell.default != null && !staged ? "default"
      : null;
  return el("td", { class: error ? "table-danger" : staged ? "table-warning" : "", title: error },
    el("div", { class: "d-flex align-items-center gap-2" }, ctl,
      hint && el("small", { class: "text-body-secondary text-nowrap" }, hint)));
}

// --- bulk edit ---------------------------------------------------------------------------

function bulkValueControl(field) {
  if (field.type === "binary") {
    field = { ...field, type: "enum", values: ["on", "off"] };
    return control(field, bulk.value === null ? null : bulk.value === field.value_on ? "on" : "off", {
      onCommit: (v) => (bulk.value = v === "on" ? field.value_on : field.value_off),
    });
  }
  return control(field, bulk.value, { onCommit: (v) => (bulk.value = v) });
}

function bulkEditor() {
  const columns = data.columns;
  const column = columns.find((c) => c.id === bulk.column);
  const sample = column && data.devices.map((r) => r.cells[column.id]).find(Boolean);
  const select = el("select", { class: "form-select form-select-sm", style: "max-width: 12rem" },
    el("option", { value: "", selected: !column }, "Setting…"),
    columns.map((c) => el("option", { value: c.id, selected: c.id === bulk.column }, c.label)));
  select.addEventListener("change", () => {
    bulk.column = select.value || null;
    bulk.value = null;
    view.now();
  });
  const apply = el("button", { class: "btn btn-sm btn-outline-primary text-nowrap", type: "button",
    disabled: !selected.size || !column },
  `Stage for ${selected.size} selected`);
  apply.addEventListener("click", () => {
    if (bulk.value === null) return toast("Choose a value first", "warning");
    for (const row of data.devices) {
      const cell = row.cells[column.id];
      if (selected.has(row.ieee) && cell) {
        stageValue(changeFor(column, row.ieee), bulk.value, effective(cell), `${row.name} · ${column.label}`);
      }
    }
  });
  return el("div", { class: "d-flex align-items-center gap-2 flex-nowrap" },
    el("span", { class: "small text-body-secondary text-nowrap" }, "Bulk edit"),
    select, sample ? el("div", { style: "min-width: 9rem" }, bulkValueControl(sample.field)) : null, apply);
}

// --- tables -----------------------------------------------------------------------------

function sortHeader(label, key) {
  const active = sort.key === key;
  return el("th", { role: "button", class: "text-nowrap", onclick: () => {
    sort = { key, dir: active ? -sort.dir : 1 };
    view.now();
  } }, label, active ? (sort.dir > 0 ? " ▲" : " ▼") : "");
}

function bulbTable() {
  const rows = [...data.devices].sort((a, b) =>
    sort.dir * String(a[sort.key] ?? "").localeCompare(String(b[sort.key] ?? ""), undefined, { numeric: true }));
  const all = el("input", { class: "form-check-input", type: "checkbox", "aria-label": "Select all",
    checked: rows.length > 0 && selected.size === rows.length });
  all.indeterminate = selected.size > 0 && selected.size < rows.length;
  all.addEventListener("change", () => {
    selected.clear();
    if (all.checked) rows.forEach((r) => selected.add(r.ieee));
    view.now();
  });

  return el("div", { class: "table-responsive" },
    el("table", { class: "table table-sm table-hover align-middle mb-0" },
      el("thead", { class: "sticky-top" },
        el("tr", {}, el("th", {}, all), sortHeader("Name", "name"), sortHeader("Model", "model"),
          el("th", {}, "Firmware"), el("th", {}, "LQI"),
          data.columns.map((c) => el("th", { class: "text-nowrap" }, c.label)))),
      el("tbody", {}, rows.map((r) => {
        const check = el("input", { class: "form-check-input", type: "checkbox", "aria-label": `Select ${r.name}`,
          checked: selected.has(r.ieee) });
        check.addEventListener("change", () => {
          if (check.checked) selected.add(r.ieee);
          else selected.delete(r.ieee);
          view.now();
        });
        return el("tr", {},
          el("td", {}, check),
          el("td", { class: "text-nowrap fw-medium" }, pageLink(lightPath(r.name), r.name)),
          el("td", { class: "small text-nowrap", title: r.description }, r.model),
          el("td", { class: "small" }, r.firmware ?? "—"),
          el("td", { class: "small" }, r.lqi ?? "—"),
          data.columns.map((c) => cellTd(c, r.ieee, r.name, r.cells[c.id])));
      }))));
}

function groupTable() {
  return el("div", { class: "table-responsive" },
    el("table", { class: "table table-sm table-hover align-middle mb-0" },
      el("thead", {}, el("tr", {}, el("th", {}, "Name"), el("th", {}, "ID"), el("th", {}, "Members"),
        data.group_columns.map((c) => el("th", {}, c.label)))),
      el("tbody", {}, data.groups.map((g) => el("tr", {},
        el("td", { class: "fw-medium" }, pageLink(lightPath(g.name), g.name)),
        el("td", { class: "small" }, g.id),
        el("td", { class: "small" }, g.members),
        data.group_columns.map((c) => cellTd(c, g.id, g.name, g.cells[c.id])))))));
}

function render() {
  if (!data) return;
  const refresh = el("button", { class: "btn btn-sm btn-outline-secondary", type: "button",
    title: "Read power-on attributes from all bulbs" }, "Refresh");
  refresh.addEventListener("click", () => busy(refresh, () => api("POST", "/api/lights/refresh")));

  root.replaceChildren(
    el("div", { class: "card mb-3" },
      el("div", { class: "card-header d-flex align-items-center gap-3 flex-wrap" },
        el("h2", { class: "h6 mb-0" }, "Hue bulbs ", el("span", { class: "badge text-bg-secondary" }, data.devices.length)),
        bulkEditor(),
        el("div", { class: "ms-auto" }, refresh)),
      data.devices.length ? bulbTable() : el("div", { class: "card-body text-body-secondary" }, "No Hue bulbs found.")),
    el("div", { class: "card" },
      el("div", { class: "card-header" },
        el("h2", { class: "h6 mb-0" }, "Groups ", el("span", { class: "badge text-bg-secondary" }, data.groups.length))),
      groupTable()));
}

// request, not now: a cell edit is committed on blur, e.g. while the next control is
// being clicked, and Apply/Discard finish while the user may be typing.
onStoreChange(view.request);
onEvent((e) => {
  if (e.type === "status") return;
  clearTimeout(load.timer);
  load.timer = setTimeout(async () => {
    data = await api("GET", "/api/lights").catch(() => data);
    view.soon();
  }, 300);
});
load();
