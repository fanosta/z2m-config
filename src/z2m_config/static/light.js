// Light page (/light/<name>): the Zigbee scenes stored in one light or group, and a
// form to add scenes from Home Assistant's scene presets (hass-scene_presets).

import { LIGHT_PAGE, api, busy, changeKey, el, onEvent, onPageChange, onStoreChange, pageLink, pendingBadge,
  renderer, store, toast, xyToRgb } from "./common.js";

const root = document.getElementById("light");
let name = null; // friendly name from the URL
let data = null; // GET /api/light/<name>
let error = null;
let presets = null; // GET /api/scene-presets
let presetError = null;
const form = { preset: null, scene: null, name: "", brightness: null, transition: 0, category: "" };

const view = renderer(root, render);
const apiPath = () => `/api/light/${encodeURIComponent(name)}`;
const CAPABILITY = { color: "colour", color_temp: "colour temperature", brightness: "brightness only" };

async function load() {
  try {
    data = await api("GET", apiPath());
    error = null;
  } catch (e) {
    data = null;
    error = e.message;
  }
  view.now();
}

async function loadPresets(refresh = false) {
  try {
    presets = await api("GET", `/api/scene-presets${refresh ? "?refresh=true" : ""}`);
    presetError = null;
  } catch (e) {
    presetError = e.message.includes(": 404 ") ? "Scene presets are not configured (scene_presets.url)." : e.message;
  }
  view.now();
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
    brightness: form.brightness, transition: form.transition ?? 0 };
  store.set(change, `${data.name}: add scene ${scene} “${sceneName}”`);
  Object.assign(form, { preset: null, scene: null, name: "", brightness: null, transition: 0 });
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
  view.now();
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
    view.now();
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
  return [restore, keep, el("span", { class: "badge text-bg-info" }, "previewing")];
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

  const category = el("select", { class: "form-select form-select-sm w-auto" },
    el("option", { value: "" }, "All categories"),
    presets.categories.map((c) => el("option", { value: c.id, selected: c.id === form.category }, c.name)));
  category.addEventListener("change", () => {
    form.category = category.value;
    root.querySelector(".preset-grid")?.scrollTo(0, 0); // other presets: start at the top
    view.now();
  });
  const reload = el("button", { class: "btn btn-sm btn-outline-secondary", type: "button",
    title: "Load the presets from Home Assistant again" }, "Reload");
  reload.addEventListener("click", () => busy(reload, () => loadPresets(true)));

  const shown = presets.presets.filter((p) => !form.category || p.categoryId === form.category);
  return el("div", {},
    el("div", { class: "d-flex gap-2 mb-2" }, category, reload),
    el("div", { class: "preset-grid" }, shown.map((p) => el("button", {
      type: "button", class: `btn btn-sm text-start preset-tile ${p.id === form.preset ? "btn-primary" : "btn-outline-secondary"}`,
      onclick: () => {
        form.preset = p.id;
        updatePreview();
        view.now();
      },
    },
    // Preset image from Home Assistant; the colour bar below shows the colours the lights get.
    p.imgUrl && el("img", { class: "preset-img", src: p.imgUrl, alt: "", loading: "lazy",
      onerror: (e) => e.currentTarget.remove() }),
    swatch(p.lights, `width: 100%; height: ${p.imgUrl ? ".5rem" : "1.25rem"}`),
    el("div", { class: "small text-truncate mt-1" }, p.name)))));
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
  const field = (label, control, hint) => el("div", { class: "col-auto" },
    el("label", { class: "form-label small mb-1" }, label), control,
    hint && el("div", { class: "form-text" }, hint));

  const stage = el("button", { class: "btn btn-sm btn-primary", type: "button", disabled: !preset }, "Stage scene");
  stage.addEventListener("click", stageAdd);

  return el("div", { class: "card-body" },
    presetPicker(),
    el("div", { class: "row g-3 mt-1 align-items-start" },
      field("Scene ID", numberInput("scene", { min: 1, max: 255, placeholder: nextFreeId(), style: "width: 6rem" }),
        existing && `replaces “${existing.name}”`),
      field("Name", nameInput),
      field("Brightness", numberInput("brightness", { min: 1, max: 254, placeholder: preset?.bri ?? "",
        style: "width: 6rem" }), "1–254"),
      field("Transition", numberInput("transition", { min: 0, max: 300, step: 0.1, style: "width: 6rem" }),
        "seconds")),
    preset && el("div", { class: "mt-3" },
      el("div", { class: "small text-body-secondary mb-1" }, "Colours per light"),
      el("ul", { class: "list-unstyled small mb-0" }, data.members.map((m, i) => el("li", {
        class: "d-flex align-items-center gap-2" },
      swatch([preset.lights[i % preset.lights.length]], "width: 1rem; height: 1rem"),
      m.name, el("span", { class: "text-body-secondary" }, `(${CAPABILITY[m.capability]})`))))),
    el("div", { class: "mt-3 d-flex align-items-center gap-2" }, stage, previewControls(preset)));
}

function render() {
  if (!name) return;
  if (error) {
    root.replaceChildren(pageLink("/lights", "← Lights"), el("div", { class: "alert alert-danger mt-3" }, error));
    return;
  }
  if (!data) return;
  const kind = data.kind === "group" ? `Group · ${data.members.length} lights` : "Light";
  // Re-rendering replaces the preset grid; keep its scroll position (e.g. after a preset click).
  const gridScroll = root.querySelector(".preset-grid")?.scrollTop ?? 0;
  root.replaceChildren(
    el("div", { class: "d-flex align-items-baseline gap-3 mb-3" },
      pageLink("/lights", "← Lights"),
      el("h1", { class: "h4 mb-0" }, data.name),
      el("span", { class: "badge text-bg-secondary" }, kind)),
    el("div", { class: "card mb-3" },
      el("div", { class: "card-header" }, el("h2", { class: "h6 mb-0" }, "Scenes ",
        el("span", { class: "badge text-bg-secondary" }, data.scenes.length))),
      sceneTable()),
    el("div", { class: "card" },
      el("div", { class: "card-header" }, el("h2", { class: "h6 mb-0" }, "Add scene from preset")),
      addForm()));
  const grid = root.querySelector(".preset-grid");
  if (grid) grid.scrollTop = gridScroll;
}

function showLight(path) {
  const next = path.startsWith(LIGHT_PAGE) ? decodeURIComponent(path.slice(LIGHT_PAGE.length)) : null;
  if (next !== name && data?.preview) endPreview(true).catch((e) => toast(e.message, "danger"));
  if (next === null) return;
  if (next !== name) {
    name = next;
    data = null;
    Object.assign(form, { preset: null, scene: null, name: "", brightness: null, transition: 0 });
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
showLight(location.pathname); // common.js showed the first page before this module loaded
onStoreChange(() => name && data && view.now());
onEvent((e) => {
  if (!location.pathname.startsWith(LIGHT_PAGE) || e.type !== "bridge") return;
  clearTimeout(load.timer);
  load.timer = setTimeout(load, 300);
});
