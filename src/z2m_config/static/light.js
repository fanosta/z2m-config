// Light page (/light/<name>): the Zigbee scenes stored in one light or group, and a
// form to add scenes from Home Assistant's scene presets (hass-scene_presets).

/* global bootstrap */

import { LIGHT_PAGE, api, busy, changeKey, el, onEvent, onPageChange, onStoreChange, pageLink, pendingBadge,
  renderer, store, toast, xyToRgb } from "./common.js";

const root = document.getElementById("light");
let name = null; // friendly name from the URL
let data = null; // GET /api/light/<name>
let error = null;
let presets = null; // GET /api/scene-presets
let presetError = null;
const form = { preset: null, scene: null, name: "", brightness: null, category: "", search: "", showAll: false };

// Renders after async work (server replies, live events, timers) use view.request():
// view.now() would replace the page while the user types or is mid-click.
const view = renderer(root, render);
const apiPath = () => `/api/light/${encodeURIComponent(name)}`;

async function load() {
  try {
    data = await api("GET", apiPath());
    error = null;
  } catch (e) {
    data = null;
    error = e.message;
  }
  view.request();
}

async function loadPresets() {
  try {
    presets = await api("GET", "/api/scene-presets");
    presetError = null;
  } catch (e) {
    presetError = e.message.includes(": 404 ") ? "Scene presets are not configured (scene_presets.url)." : e.message;
  }
  view.request();
}

// --- staged scene changes ------------------------------------------------------------------

const target = () => (data.kind === "group" ? { id: data.id } : { ieee: data.ieee });
const sceneKey = (scene) => changeKey({ kind: "scene_add", ...target(), scene });

function stagedAdds() {
  return [...store.keys()].map((k) => store.get(k))
    .filter((c) => c.kind === "scene_add" && (c.id ?? c.ieee) === (data.id ?? data.ieee));
}

function nextFreeId() {
  const used = new Set([...data.scenes.map((s) => s.id), ...stagedAdds().map((c) => c.scene)]);
  let id = 1;
  while (used.has(id) && id < 255) id++;
  return id;
}

function stageAdd() {
  const preset = presets.presets.find((p) => p.id === form.preset);
  if (!preset) return toast("Choose a preset first", "warning");
  const scene = form.scene ?? nextFreeId();
  const sceneName = form.name.trim() || preset.name;
  const change = { kind: "scene_add", ...target(), scene, name: sceneName, preset: preset.id,
    brightness: form.brightness };
  store.set(change, `${data.name}: add scene ${scene} “${sceneName}”`);
  Object.assign(form, { preset: null, scene: null, name: "", brightness: null });
}

function toggleDelete(scene) {
  const key = sceneKey(scene.id);
  if (store.get(key)?.kind === "scene_remove") store.delete(key);
  else store.set({ kind: "scene_remove", ...target(), scene: scene.id },
    `${data.name}: delete scene ${scene.id} “${scene.name}”`);
}

// --- preview: show the chosen preset on the lights without storing a scene -----------------
//
// The server remembers the lights' state from before the first preview (data.preview),
// so a preview can end by restoring it. Leaving the page restores it as well.

const previewPath = (n = name) => `/api/light/${encodeURIComponent(n)}/preview`;
let previewTimer = null;

async function startPreview() {
  clearTimeout(previewTimer);
  const first = !data.preview;
  const r = await api("POST", previewPath(), { preset: form.preset, brightness: form.brightness });
  data.preview = true;
  if (first && !r.sent) toast("Dry run: preview not sent", "info");
  if (first && r.unknown.length) {
    toast(`State unknown, not restored after the preview: ${r.unknown.join(", ")}`, "warning");
  }
  view.request();
}

// Send a running preview again after the preset or brightness changed; `delay`
// debounces typing.
function updatePreview(delay = 0) {
  if (!data?.preview || !form.preset) return;
  clearTimeout(previewTimer);
  previewTimer = setTimeout(() => startPreview().catch((e) => toast(e.message, "danger")), delay);
}

async function endPreview(restore, n = name) {
  clearTimeout(previewTimer);
  await api("POST", `${previewPath(n)}/end?restore=${restore}`);
  if (n === name && data) {
    data.preview = false;
    view.request();
  }
}

function previewControls(preset) {
  if (!data.preview) {
    const start = el("button", { class: "btn btn-sm btn-outline-primary", type: "button", disabled: !preset,
      title: "Show the preset on the lights without storing it" }, "Preview");
    start.addEventListener("click", () => busy(start, startPreview));
    return [start];
  }
  const restore = el("button", { class: "btn btn-sm btn-outline-primary", type: "button",
    title: "End the preview and restore the lights' previous state" }, "End preview");
  restore.addEventListener("click", () => busy(restore, () => endPreview(true)));
  const keep = el("button", { class: "btn btn-sm btn-outline-secondary", type: "button",
    title: "End the preview and leave the lights as they are" }, "Keep lights");
  keep.addEventListener("click", () => busy(keep, () => endPreview(false)));
  return [restore, keep]; // the "previewing" badge is in the card header (render)
}

// --- rendering ------------------------------------------------------------------------------

function swatch(colors, style = "") {
  const css = colors.map((c) => xyToRgb(c.x, c.y));
  const background = css.length > 1 ? `linear-gradient(90deg, ${css.join(", ")})` : css[0];
  return el("span", { class: "d-inline-block rounded border", style: `background: ${background}; ${style}` });
}

function sceneTable() {
  const adds = stagedAdds().filter((c) => !data.scenes.some((s) => s.id === c.scene));
  const rows = [...data.scenes.map((s) => ({ ...s, stored: true })),
    ...adds.map((c) => ({ id: c.scene, name: c.name, stored: false }))].sort((a, b) => a.id - b.id);
  if (!rows.length) return el("div", { class: "card-body text-body-secondary" }, "No scenes stored.");

  return el("table", { class: "table table-sm align-middle mb-0" },
    el("thead", {}, el("tr", {}, el("th", {}, "ID"), el("th", {}, "Name"), el("th", {}))),
    el("tbody", {}, rows.map((s) => {
      const key = sceneKey(s.id);
      const staged = store.get(key);
      const recall = el("button", { class: "btn btn-sm btn-outline-secondary", type: "button", disabled: !s.stored },
        "Recall");
      recall.addEventListener("click", () => busy(recall, async () => {
        const r = await api("POST", `${apiPath()}/scenes/${s.id}/recall`);
        if (!r.sent) toast("Dry run: recall not sent", "info");
      }));
      const remove = s.stored
        ? el("button", { class: `btn btn-sm ${staged?.kind === "scene_remove" ? "btn-danger" : "btn-outline-danger"}`,
          type: "button", onclick: () => toggleDelete(s) }, "Delete")
        : el("button", { class: "btn btn-sm btn-outline-secondary", type: "button",
          onclick: () => store.delete(key) }, "Unstage");
      const label = staged?.kind === "scene_add" && s.stored ? `${s.name} → ${staged.name}` : s.name;
      return el("tr", { class: staged ? "table-warning" : "" },
        el("td", {}, s.id),
        el("td", {}, label, pendingBadge(key)),
        el("td", { class: "text-end text-nowrap" }, el("div", { class: "d-inline-flex gap-2" }, recall, remove)));
    })));
}

function presetPicker() {
  if (presetError) return el("div", { class: "text-danger small" }, presetError);
  if (!presets) return el("div", { class: "text-body-secondary small" }, "Loading presets…");

  // only the categories with presets offered for these lights
  const offered = new Set(presets.presets.filter(offeredPreset).map((p) => p.categoryId));
  if (!offered.has(form.category)) form.category = "";
  const category = el("select", { class: "form-select form-select-sm w-auto" },
    el("option", { value: "" }, "All categories"),
    presets.categories.filter((c) => offered.has(c.id))
      .map((c) => el("option", { value: c.id, selected: c.id === form.category }, c.name)));
  category.addEventListener("change", () => {
    form.category = category.value;
    filterSoon(list);
  });

  // One section per category, in the integration's order. The tiles are reused (see
  // presetTile); filtering only hides and reorders tiles and sections, so typing neither
  // re-creates the images nor takes the focus from the search box.
  const byCategory = Map.groupBy(presets.presets, (p) => p.categoryId);
  const names = new Map(presets.categories.map((c) => [c.id, c.name]));
  const order = [...presets.categories.map((c) => c.id).filter((id) => byCategory.has(id)),
    ...[...byCategory.keys()].filter((id) => !names.has(id))]; // unknown category last
  sections = order.map((id) => {
    const heading = el("h3", { class: "preset-category" }, names.get(id) ?? "Other");
    const section = el("section", {}, heading,
      el("div", { class: "preset-grid" }, byCategory.get(id).map((p) => presetTile(p).button)));
    return { section, heading, presets: byCategory.get(id) };
  });
  const empty = el("div", { class: "small text-body-secondary", hidden: true }, "No presets match.");
  const list = el("div", { class: "preset-list" }, sections.map((s) => s.section), empty);
  applyFilter(list);
  const search = el("input", { class: "form-control form-control-sm preset-search", type: "search", value: form.search,
    placeholder: "Search presets…", "aria-label": "Search presets", style: "max-width: 16rem" });
  search.addEventListener("input", () => {
    form.search = search.value;
    filterSoon(list);
  });

  // colour-temperature lights: offer the other presets on request
  const showAll = bestCapability() === "color_temp" && el("div", { class: "form-check form-switch mb-0 ms-1",
    title: "Also show presets made for colour lights" },
  el("input", { class: "form-check-input", type: "checkbox", role: "switch", id: "preset-show-all",
    checked: form.showAll, onchange: (e) => {
      form.showAll = e.currentTarget.checked;
      view.now(); // the category list changes too
    } }),
  el("label", { class: "form-check-label small text-nowrap", for: "preset-show-all" }, "Show all"));

  return el("div", {}, hasFilters() && el("div", { class: "d-flex align-items-center gap-2 mb-2" },
    category, search, showAll), list);
}

// Brightness-only lights get just the few Defaults: no category select and search box,
// and the category and search chosen for other lights are not applied.
const hasFilters = () => bestCapability() !== "brightness";

// Category sections of the preset list: {section, heading, presets}.
let sections = [];

// Most capable light of the light or group: it decides which presets are offered.
const CAPABILITIES = ["brightness", "color_temp", "color"]; // least to most capable

function bestCapability() {
  const ranks = data.members.map((m) => CAPABILITIES.indexOf(m.capability));
  return CAPABILITIES[Math.max(...ranks, -1)] ?? "color";
}

// Presets for lights without colour: see CATEGORIES_FOR in presets.py ("suits").
function offeredPreset(p) {
  const best = bestCapability();
  return p.suits.includes(best) || (best === "color_temp" && form.showAll);
}

// Tile of a preset, built once per preset object (a new preset list gets new tiles).
// Re-creating all tiles with their images on every render or keystroke was slow.
const tiles = new WeakMap(); // preset -> {button, text}

function presetTile(p) {
  let t = tiles.get(p);
  if (!t) {
    const button = el("button", { type: "button", class: "btn btn-sm text-start preset-tile", onclick: () => {
      form.preset = p.id;
      updatePreview();
      view.now();
    } },
    // Preset image from Home Assistant; the colour bar below shows the colours the lights get.
    p.imgUrl && el("img", { class: "preset-img", src: p.imgUrl, alt: "", loading: "lazy",
      onerror: (e) => e.currentTarget.remove() }),
    swatch(p.lights, `width: 100%; height: ${p.imgUrl ? ".5rem" : "1.25rem"}`),
    el("div", { class: "small text-truncate mt-1" }, p.name));
    const category = presets.categories.find((c) => c.id === p.categoryId)?.name ?? "";
    t = { button, text: `${p.name} ${category}`.toLowerCase() };
    tiles.set(p, t);
  }
  return t;
}

// Filter at most once per frame, so the search box shows each keystroke right away.
let filterFrame = 0;

function filterSoon(list) {
  cancelAnimationFrame(filterFrame);
  filterFrame = requestAnimationFrame(() => {
    applyFilter(list);
    list.scrollTo(0, 0);
  });
}

// Show the presets offered for these lights, of the chosen category, matching every search
// term (in name or category). While searching, the best matches come first within a section
// and the sections with the best match first (CSS order; equal scores keep the list order).
function applyFilter(list) {
  const filters = hasFilters();
  const terms = filters ? form.search.toLowerCase().split(/\s+/).filter(Boolean) : [];
  const chosen = filters ? form.category : "";
  let shown = 0;
  for (const { section, heading, presets: ps } of sections) {
    let visible = 0;
    let best = 0;
    for (const p of ps) {
      const { button, text } = presetTile(p);
      let score = !offeredPreset(p) || (chosen && p.categoryId !== chosen) ? null : 0;
      for (const term of terms) {
        if (score === null) break;
        const s = fuzzyScore(term, text);
        score = s === null ? null : score + s;
      }
      button.hidden = score === null;
      button.style.order = score ? String(-score) : "";
      const selected = p.id === form.preset;
      button.classList.toggle("btn-primary", selected);
      button.classList.toggle("btn-outline-secondary", !selected);
      if (score !== null) {
        visible++;
        best = Math.max(best, score);
      }
    }
    section.hidden = visible === 0;
    section.style.order = best ? String(-best) : "";
    heading.hidden = Boolean(chosen); // one category: the select names it
    shown += visible;
  }
  list.lastElementChild.hidden = shown > 0; // "No presets match."
}

// Fuzzy match of one search term: its characters appear in `text` in order. Consecutive
// characters and word starts score higher; null if the term does not match.
function fuzzyScore(term, text) {
  let score = 0;
  let from = 0;
  let prev = -2;
  for (const c of term) {
    const i = text.indexOf(c, from);
    if (i < 0) return null;
    score += i === prev + 1 ? 3 : 1;
    if (i === 0 || !/[\p{L}\p{N}]/u.test(text[i - 1])) score += 2;
    prev = i;
    from = i + 1;
  }
  return score;
}

function numberInput(key, attrs) {
  const input = el("input", { class: "form-control form-control-sm", type: "number", ...attrs,
    value: form[key] ?? "" });
  input.addEventListener("input", () => {
    form[key] = input.value === "" ? null : Number(input.value);
    if (key === "brightness") updatePreview(300);
    view.request();
  });
  return input;
}

function addForm() {
  const preset = presets?.presets.find((p) => p.id === form.preset);
  const scene = form.scene ?? nextFreeId();
  const existing = data.scenes.find((s) => s.id === scene);

  const nameInput = el("input", { class: "form-control form-control-sm", value: form.name,
    placeholder: preset?.name ?? "preset name", maxlength: 64 });
  nameInput.addEventListener("input", () => (form.name = nameInput.value));
  // label above the control; a hint goes into the label line, so that all items of the
  // row are label + one control high and line up at the bottom
  const field = (label, control, hint) => el("div", {},
    el("label", { class: "form-label small mb-1 text-nowrap" }, label,
      hint && el("span", { class: "text-body-secondary" }, ` · ${hint}`)), control);

  const stage = el("button", { class: "btn btn-sm btn-primary", type: "button", disabled: !preset }, "Stage scene");
  stage.addEventListener("click", stageAdd);

  // the preset's colour for each light, in light order; a tooltip names the light. The
  // swatches are squares as high as the inputs (form-control-sm height, at .small font size).
  const size = "calc(1.5em + .5rem + 2 * var(--bs-border-width))";
  const colours = preset && el("div", { class: "d-flex flex-wrap small", style: "gap: .125rem" },
  data.members.map((m, i) => {
    const s = swatch([preset.lights[i % preset.lights.length]], `width: ${size}; height: ${size}`);
    s.classList.add("swatch-tip"); // disposed in render()
    new bootstrap.Tooltip(s, { title: m.name });
    return s;
  }));

  // one line on wide screens, wrapping on narrow ones; the buttons stay on the right
  return el("div", { class: "card-body" },
    presetPicker(),
    el("div", { class: "d-flex flex-wrap align-items-end gap-3 mt-3" },
      field("Scene ID", numberInput("scene", { min: 1, max: 255, placeholder: nextFreeId(), style: "width: 6rem" }),
        existing && `replaces “${existing.name}”`),
      field("Name", nameInput),
      field("Brightness", numberInput("brightness", { min: 1, max: 254, placeholder: preset?.bri ?? "",
        style: "width: 6rem", title: "1–254" })),
      colours,
      el("div", { class: "d-flex align-items-center gap-2 ms-auto" }, stage, previewControls(preset))));
}

function render() {
  if (!name) return;
  // A tooltip whose element is replaced would stay on screen.
  for (const e of root.querySelectorAll(".swatch-tip")) bootstrap.Tooltip.getInstance(e)?.dispose();
  if (error) {
    root.replaceChildren(pageLink("/lights", "← Lights"), el("div", { class: "alert alert-danger mt-3" }, error));
    return;
  }
  if (!data) return;
  const kind = data.kind === "group" ? `Group · ${data.members.length} lights` : "Light";
  // Re-rendering replaces the preset list; keep its scroll position (e.g. after a preset click).
  const gridScroll = root.querySelector(".preset-list")?.scrollTop ?? 0;
  root.replaceChildren(
    el("div", { class: "d-flex align-items-baseline gap-3 mb-3" },
      pageLink("/lights", "← Lights"),
      el("h1", { class: "h4 mb-0" }, data.name),
      el("span", { class: "badge text-bg-secondary" }, kind)),
    el("div", { class: "card mb-3" },
      el("div", { class: "card-header d-flex align-items-center gap-2" },
        el("h2", { class: "h6 mb-0" }, "Add scene from preset"),
        data.preview && el("span", { class: "badge text-bg-primary ms-auto" }, "previewing")),
      addForm()),
    el("div", { class: "card" },
      el("div", { class: "card-header" }, el("h2", { class: "h6 mb-0" }, "Scenes ",
        el("span", { class: "badge text-bg-secondary" }, data.scenes.length))),
      sceneTable()));
  const grid = root.querySelector(".preset-list");
  if (grid) grid.scrollTop = gridScroll;
}

function showLight(path) {
  const next = path.startsWith(LIGHT_PAGE) ? decodeURIComponent(path.slice(LIGHT_PAGE.length)) : null;
  if (next !== name && data?.preview) endPreview(true).catch((e) => toast(e.message, "danger"));
  if (next === null) return;
  if (next !== name) {
    name = next;
    data = null;
    Object.assign(form, { preset: null, scene: null, name: "", brightness: null });
    root.replaceChildren();
  }
  document.title = `${name} · z2m config`;
  load();
  if (!presets) loadPresets();
}

onPageChange(showLight);
window.addEventListener("pagehide", () => {
  if (name && data?.preview) navigator.sendBeacon(`${previewPath()}/end`);
});
// Cmd+F (macOS) / Ctrl+F: search the presets instead of the page, while it is shown.
document.addEventListener("keydown", (e) => {
  if (e.key.toLowerCase() !== "f" || !(e.metaKey || e.ctrlKey) || e.altKey || e.shiftKey) return;
  const search = location.pathname.startsWith(LIGHT_PAGE) && root.querySelector(".preset-search");
  if (!search) return; // presets not loaded: keep the browser's find
  e.preventDefault();
  search.focus();
  search.select();
});
showLight(location.pathname); // common.js showed the first page before this module loaded
onStoreChange(() => name && data && view.request());
onEvent((e) => {
  if (!location.pathname.startsWith(LIGHT_PAGE) || e.type !== "bridge") return;
  clearTimeout(load.timer);
  load.timer = setTimeout(load, 300);
});
