/**
 * The simple interface: our own controls over a bare engine.
 *
 * On the picture: the 2D/3D switch, Fit, the Follow camera button of a running
 * acquisition, the depth and time sliders along the bottom, a line that says
 * what is under the pointer, and -- instead of a silent black picture -- a few
 * words whenever there is nothing to draw yet. Down the right-hand edge: the
 * list of acquisitions, each with a map of its tiles (tilemap.js), and one row
 * per channel.
 *
 * Nothing here holds state of its own. The list of acquisitions is Python's
 * and is only drawn here; every other control reads and writes the engine's
 * own state -- visibility, the window and colour controls of a layer's shader,
 * the layout, the position -- so what the operator adjusts survives Python's
 * updates (layers.js). The window-with-histogram and colour controls ARE the
 * engine's own widgets, mounted inside our rows; only their dress is ours.
 *
 * The panel is registered as one of the engine's side panels rather than laid
 * beside it: the engine draws a histogram only for a panel that lies within
 * its own canvas, which is how its native side panels are arranged too.
 *
 * Written for Qt WebEngine 5.15 (Chromium 83) as much as for a current
 * browser: no flex gaps, no :has(), no accent-color (panel.css).
 */
import { ShaderControls } from "neuroglancer/unstable/widget/shader_controls.js";
import { WatchableVisibilityPriority } from "neuroglancer/unstable/visibility_priority/frontend.js";
import { SidePanel } from "neuroglancer/unstable/ui/side_panel.js";
import { TrackableSidePanelLocation } from "neuroglancer/unstable/ui/side_panel_location.js";
import { frameBounds, framing, layoutOf, setLayout, volumeDrawing } from "./camera.js";
import { aidOutlines, stateWords, tileMapper, tileOutlines, watchPicture } from "./tilemap.js";
import { isAids } from "./aids.js";
import { about, onLayersChanged, timePoints } from "./layers.js";
import { atRest, onAutoChanged, onRest } from "./contrast.js";
import "./panel.css";

export const SEPARATOR = " · "; // between acquisition and channel in a layer's name (state.py)

// How long a click in the list waits for the place it asks for to be known.
const GO_WITHIN_MS = 6000;
// Positions without a known place are listed by name, up to this many.
const MOST_LISTED = 12;

const ICONS = {
  eye: '<svg viewBox="0 0 24 24"><path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>',
  eyeOff: '<svg viewBox="0 0 24 24"><path d="M3 3l18 18"/><path d="M10.6 5.3A11 11 0 0 1 12 6c6.5 0 10 6 10 6a17 17 0 0 1-3.2 3.7"/><path d="M6.6 6.6A16 16 0 0 0 2 12s3.5 6 10 6a10 10 0 0 0 4.2-.9"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/></svg>',
  panel: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/></svg>',
  close: '<svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg>',
  arrow: '<svg viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg>',
  pin: '<svg viewBox="0 0 12 12"><path d="M6 11.2S2 7.4 2 4.8a4 4 0 0 1 8 0c0 2.6-4 6.4-4 6.4z"/><circle cx="6" cy="4.8" r="1.3"/></svg>',
  open: '<svg viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>',
  help: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.7.4-1 .9-1 1.7"/><path d="M12 17h.01"/></svg>',
  fit: '<svg viewBox="0 0 24 24"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></svg>',
  table: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="1.5"/><path d="M3 9.5h18M3 15h18M9 4v16M15 4v16"/></svg>',
};

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function iconButton(icon, title) {
  const button = element("button", "icon");
  button.type = "button";
  button.title = title;
  button.innerHTML = ICONS[icon];
  return button;
}

function textButton(text, className, title) {
  const button = element("button", className, text);
  button.type = "button";
  if (title) button.title = title;
  return button;
}

function splitName(name) {
  const at = name.indexOf(SEPARATOR);
  return at === -1 ? [name, name] : [name.slice(0, at), name.slice(at + SEPARATOR.length)];
}

function imageLayers(viewer) {
  return viewer.layerManager.managedLayers
    .map((managed) => managed.layer)
    .filter((layer) => layer && layer.type === "image");
}

// -- which acquisition the operator is looking at -----------------------------------------

// The selected acquisition: its channels are the ones shown, and its positions
// are folded out (one acquisition's at a time, `open`), unless folded away.
export const selection = { name: null, open: null, listeners: [] };
// The names of the entries that are the microscope's acquisition table (`table` in
// Python's list): a map of the tiles planned, with no image data and no channels.
const planned = new Set();

function select(name, open = name) {
  if (selection.name === name && selection.open === open) return;
  selection.name = name;
  selection.open = open;
  for (const listener of selection.listeners) listener();
}

function cardHead(text) {
  const head = element("div", "row card-head");
  head.appendChild(element("h2", null, text));
  return head;
}

// -- where the data comes from: a folder on disk ----------------------------------------------
// One small button in the panel's head, beside its title. It is used once or twice
// in a session, so it does not take a card of its own from the list below. A dataset
// from disk is looked at in Saved, so that is where the button shows.

function loadButtons(post) {
  const card = element("div", "load");
  const open = element("button", "open");
  open.type = "button";
  open.title = "Open a dataset from disk: an acquisition's folder, or a folder of acquisitions";
  open.innerHTML = ICONS.open;
  open.appendChild(element("span", null, "Open…"));
  open.addEventListener("click", () => post("/api/open"));
  card.append(open);
  card.setUi = (ui) => {
    open.hidden = ui.openable !== true || (ui.modes?.mode ?? "saved") !== "saved";
    card.hidden = open.hidden;
  };
  card.setUi({});
  return card;
}

// -- the three modes: one row of buttons under the panel's title ------------------------------
//
// The window is always in one of three modes. Preview is the picture the viewer builds
// from the camera while Live is on, Acquiring is the run in progress, and Saved is what
// is on disk. Python decides which mode the window is in and which can be chosen; the
// switch shows it and passes a click on. The one the microscope itself is in carries a
// small green dot, which matters when the operator has chosen another by hand.

const MODES = [
  ["preview", "Preview", "What the camera has seen while Live was on", "Preview is not available."],
  ["acquiring", "Acquiring", "The run that is being acquired", "No run is being acquired now."],
  ["saved", "Saved", "The acquisitions on disk", ""],
];

function modeSwitch(post) {
  const row = element("div", "segmented modes");
  row.setAttribute("role", "radiogroup");
  row.setAttribute("aria-label", "Mode");
  const buttons = new Map();
  for (const [mode, label] of MODES) {
    const button = textButton("", null, "");
    button.dataset.mode = mode;
    button.setAttribute("role", "radio");
    button.append(element("span", "dot"), element("span", "word", label));
    button.addEventListener("click", () => {
      if (!button.classList.contains("on")) post("/api/mode", { mode });
    });
    buttons.set(mode, button);
    row.appendChild(button);
  }
  row.setUi = (ui) => {
    const modes = ui.modes;
    row.hidden = !modes;
    if (!modes) return;
    const available = Array.isArray(modes.available) ? modes.available : [];
    for (const [mode, , title, unavailable] of MODES) {
      const button = buttons.get(mode);
      const on = modes.mode === mode;
      button.classList.toggle("on", on);
      button.setAttribute("aria-checked", String(on));
      button.classList.toggle("microscope", modes.microscope === mode);
      // The mode on screen is never dimmed, whatever else is said about it.
      button.disabled = !on && !available.includes(mode);
      // Why Preview cannot be chosen is Python's to say, when it is not a run going on.
      const why = mode === "preview" && modes.microscope !== "acquiring" && ui.preview_off ? ui.preview_off : unavailable;
      button.title = button.disabled ? why : title;
    }
  };
  row.setUi({});
  return row;
}

// -- the Preview box: what is kept of the camera's frames while Live is on ----------------------
//
// In Preview it stands where the acquisitions stand in the other modes. Three settings,
// which Python holds (`ui.preview`) and is told of when the operator changes one. "Keep
// a frame every" applies at once. The other two decide the grid of a preview, which
// cannot change once it exists, so they are under "Next preview".

// The name Python gives the layer a preview's image data is shown in (watch.py).
const PREVIEW = "Preview";
const KEEP_S = [0.25, 0.5, 1, 2, 5, 10];
const PLANE_UM = [1, 2, 5, 10, 20, 50, 100, 200, 500];
const DETAILS = [2, 4, 8];

const nearest = (values, wanted) =>
  values.reduce((best, value, at) => (Math.abs(value - wanted) < Math.abs(values[best] - wanted) ? at : best), 0);

function previewCard(post) {
  const card = element("section", "card preview");
  card.appendChild(element("h2", null, "Preview"));
  const stepped = (values, name, words, title) => {
    const input = document.createElement("input");
    input.type = "range";
    input.min = "0";
    input.max = String(values.length - 1);
    input.step = "1";
    input.className = name;
    input.title = title;
    const reading = element("span", "reading", "");
    const reflect = () => {
      reading.textContent = words(values[Number(input.value)]);
    };
    input.addEventListener("input", reflect);
    // Told to Python when the slider is let go, not for every step on the way.
    input.addEventListener("change", () => post("/api/preview", { [name]: values[Number(input.value)] }));
    return { input, reading, set: (value) => {
      // A slider that is being dragged is the operator's until it is let go.
      if (document.activeElement === input && input.matches(":active")) return;
      input.value = String(nearest(values, value));
      reflect();
    } };
  };
  const keep = stepped(KEEP_S, "keep_s", (value) => `${value} s`,
    "How often the frame at the place of the camera is renewed, so that a change of laser power or exposure shows");
  card.appendChild(labelled("Keep a frame every", keep.input, keep.reading));
  card.appendChild(element("h3", null, "Next preview"));
  const detail = element("div", "segmented");
  const details = new Map();
  for (const value of DETAILS) {
    const button = textButton(String(value), null, `Keep one pixel of the camera in ${value}, along each side of the frame`);
    button.dataset.detail = String(value);
    button.addEventListener("click", () => post("/api/preview", { detail: value }));
    details.set(value, button);
    detail.appendChild(button);
  }
  const detailReading = element("span", "reading", "");
  card.appendChild(labelled("Detail", detail, detailReading));
  const plane = stepped(PLANE_UM, "plane_um", (value) => `${value} µm`,
    "How far the stage moves, in any direction, before another frame is kept");
  card.appendChild(labelled("Keep a plane every", plane.input, plane.reading));
  card.setUi = (ui) => {
    const about = ui.preview;
    card.hidden = !about || ui.modes?.mode !== "preview";
    if (!about) return;
    keep.set(about.keep_s);
    plane.set(about.plane_um);
    for (const [value, button] of details) button.classList.toggle("on", value === about.detail);
    detailReading.textContent = `1 pixel in ${about.detail}`;
  };
  card.setUi({});
  return card;
}

// -- the list of previews: the one being made, and the earlier ones on disk -------------------
//
// Built like the list of acquisitions, but only one preview is shown at a time, so a
// click on an entry chooses it. The one being made (or made last) is marked "Now". An
// earlier one can be removed from disk. Below the list: how much all of them take on
// disk against the limit, which the operator can change.

/** A size on disk in words: "350 MB", "1.2 GB". */
function sizeWords(bytes) {
  if (!(bytes > 0)) return "0 MB";
  if (bytes < 1e9) return `${Math.max(1, Math.round(bytes / 1e6))} MB`;
  return `${(bytes / 1e9).toFixed(bytes < 1e10 ? 1 : 0)} GB`;
}

/** When a preview began, as "2026-12-17 14:20:05": the same on every computer. */
function startWords(seconds) {
  const at = new Date(seconds * 1000);
  const two = (value) => String(value).padStart(2, "0");
  return `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())} ${two(at.getHours())}:${two(at.getMinutes())}:${two(at.getSeconds())}`;
}

function previewsCard(post) {
  const card = element("section", "card previews");
  const head = cardHead("Previews");
  const count = element("span", "count", "");
  head.appendChild(count);
  const list = element("div", "list");
  // How much they take on disk, against the limit.
  const disk = element("div", "disk");
  const said = element("div", "row labelled");
  const total = element("span", "reading", "");
  const change = textButton("Change", "change", "Change how much all previews together may take on disk");
  said.append(element("span", "label", "On disk"), total, change);
  const bar = element("div", "bar");
  const fill = element("div", "fill");
  bar.appendChild(fill);
  const setting = element("div", "row labelled limit");
  setting.hidden = true;
  const input = document.createElement("input");
  input.type = "number";
  input.min = "1";
  input.step = "1";
  input.title = "The limit for all previews together, in gigabytes";
  const set = textButton("Set", "set", "Use this limit from now on");
  setting.append(element("span", "label", "Limit (GB)"), input, set);
  disk.append(said, bar, setting);
  card.append(head, list, disk);
  let limit = 0;
  change.addEventListener("click", () => {
    setting.hidden = !setting.hidden;
    if (!setting.hidden) {
      input.value = String(Math.round(limit / 1e9));
      input.focus();
    }
  });
  const choose = () => {
    const gigabytes = Number(input.value);
    if (gigabytes >= 1) post("/api/preview", { disk_limit_GB: gigabytes });
    setting.hidden = true;
  };
  set.addEventListener("click", choose);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") choose();
    if (event.key === "Escape") setting.hidden = true;
  });
  let drawn = null; // the list as it was last given, to tell a new one from the same again
  const draw = (entries) => {
    list.replaceChildren();
    for (const entry of entries) {
      const box = element("div", "preview-entry");
      box.dataset.name = entry.name;
      box.classList.toggle("shown", entry.shown === true);
      box.setAttribute("role", "radio");
      box.setAttribute("aria-checked", String(entry.shown === true));
      box.title = entry.shown ? "This preview is on the picture" : "Show this preview";
      const top = element("div", "row");
      top.append(element("span", "dot"), element("span", "name", startWords(entry.started)));
      if (entry.now) top.appendChild(element("span", "badge now", "Now"));
      else {
        // Removing deletes the preview from disk, so it is asked for twice: the first
        // press turns the button into the question, the second within a few seconds answers it.
        const remove = iconButton("close", "Remove this preview from disk");
        remove.classList.add("remove");
        let asked = null;
        remove.addEventListener("click", (event) => {
          event.stopPropagation();
          if (asked === null) {
            remove.classList.add("sure");
            remove.textContent = "Delete?";
            remove.title = "Press again to delete this preview from disk";
            asked = setTimeout(() => {
              asked = null;
              remove.classList.remove("sure");
              remove.innerHTML = ICONS.close;
              remove.title = "Remove this preview from disk";
            }, 4000);
            return;
          }
          clearTimeout(asked);
          post("/api/preview", { remove: entry.name });
        });
        top.appendChild(remove);
      }
      const lasers = Array.isArray(entry.lasers) && entry.lasers.length ? entry.lasers.join(", ") : "nothing kept yet";
      box.append(top, element("div", "sub", `${lasers}${SEPARATOR}${sizeWords(entry.bytes)}`));
      box.addEventListener("click", () => {
        if (!entry.shown) post("/api/preview", { select: entry.name });
      });
      list.appendChild(box);
    }
  };
  card.setUi = (ui) => {
    const about = ui.preview;
    const entries = Array.isArray(about?.list) ? about.list : [];
    card.hidden = !about || ui.modes?.mode !== "preview" || entries.length === 0;
    if (card.hidden) return;
    count.textContent = String(entries.length);
    const given = JSON.stringify(entries);
    if (given !== drawn) {
      drawn = given;
      draw(entries);
    }
    // Previews held in memory only have nothing on disk to say.
    disk.hidden = !(about.limit > 0);
    if (disk.hidden) return;
    limit = about.limit;
    const used = about.on_disk ?? 0;
    total.textContent = `${(used / 1e9).toFixed(used < 1e10 ? 1 : 0)} of ${Math.round(limit / 1e9)} GB`;
    fill.style.width = `${Math.min(100, Math.round((used / limit) * 100))}%`;
    bar.classList.toggle("nearly", used > 0.9 * limit);
  };
  card.setUi({});
  return card;
}

/** How far a run has got, in words: "tile 2 of 4 · plane 212 of 480". Python says the
 * numbers with every plane (`progress`); what it does not say is left out. */
function progressWords(progress, { withTile = true } = {}) {
  if (!progress) return "";
  const parts = [];
  if (withTile && progress.tile) {
    const tile = String(progress.tile).toLowerCase();
    parts.push(progress.tiles ? `${tile} of ${progress.tiles}` : tile);
  }
  if (progress.plane) parts.push(progress.planes ? `plane ${progress.plane} of ${progress.planes}` : `plane ${progress.plane}`);
  return parts.join(SEPARATOR);
}

// -- the acquisitions: Python's list, drawn as boxes with a map of their positions ---------------

/** What the line under an acquisition's name says. `progress` is how far the run being
 * acquired has got (see progressWords), or null. */
function lineOf(entry, progress = null) {
  if (entry.table) {
    const count = Array.isArray(entry.positions) ? entry.positions.length : 0;
    const chosen = Array.isArray(entry.positions) ? entry.positions.filter((one) => one.selected === true).length : 0;
    const parts = [count === 1 ? "1 position planned" : `${count} positions planned`];
    if (chosen) parts.push(`${chosen} selected`);
    if (Array.isArray(entry.channels) && entry.channels.length) parts.push(entry.channels.join(", "));
    return parts.join(SEPARATOR);
  }
  if (entry.live) {
    // Between two stacks the microscope says nothing: how many positions are done, then.
    let where = entry.note ?? "";
    if (!where && Array.isArray(entry.positions) && entry.positions.length) {
      const done = entry.positions.filter((one) => one.state === "done").length;
      where = `${done} of ${entry.positions.length} positions acquired`;
    }
    // Which tile and channel, as Python says it, and then the plane.
    return [where, progressWords(progress, { withTile: false })].filter(Boolean).join(SEPARATOR);
  }
  const positions = Array.isArray(entry.positions) ? entry.positions.length : null;
  const parts = [];
  if (positions) parts.push(positions === 1 ? "1 position" : `${positions} positions`);
  else if (typeof entry.tiles === "number" && entry.tiles > 0) parts.push(entry.tiles === 1 ? "1 tile" : `${entry.tiles} tiles`);
  if (Array.isArray(entry.channels) && entry.channels.length) parts.push(entry.channels.join(", "));
  return parts.join(SEPARATOR);
}

/** Every position's place together, in micrometres, or null while none is known. */
function boundsOf(places) {
  const box = {};
  for (const um of places) {
    if (!um) continue;
    for (const [axis, [low, high]] of Object.entries(um)) {
      const was = box[axis];
      box[axis] = was ? [Math.min(was[0], low), Math.max(was[1], high)] : [low, high];
    }
  }
  return box.x && box.y ? box : null;
}

function acquisitionsCard(viewer, post) {
  const card = element("section", "card acquisitions");
  const head = cardHead("Acquisitions");
  const count = element("span", "count", "");
  head.appendChild(count);
  card.appendChild(head);
  const list = element("div", "list");
  card.appendChild(list);
  const empty = element("p", "hint", "");
  card.appendChild(empty);
  let entries = [];
  let wasLive = new Set();
  let progress = null; // how far the run being acquired has got, as Python last said
  // Where to go once Python says where it is: { name, position, until }. A click on an
  // acquisition that is not shown yet cannot be followed at once: its place is known
  // only after Python has put it on screen. So the wish is kept, but only for a few
  // seconds. Kept without an end, it used to fire on some later, unrelated update and
  // take the view away from where the operator had moved it meanwhile.
  let wanted = null;
  let trying = null;
  // The position that is selected: the one the view went to, or the one clicked in the
  // picture. Marked in the map and boxed in the picture until Fit frames everything again.
  let framedAt = null;
  let pointed = null; // the position pointed at, in the map or in the picture: { name, position }
  const mapper = tileMapper(viewer);
  // Told to whoever draws on the picture (mountPanel): the tile pointed at and the one selected.
  card.onOutline = () => {};
  const placeOf = (found) => {
    if (found === null) return null;
    const entry = entries.find((one) => one.name === found.name);
    const position = entry?.shown ? (entry.positions ?? []).find((one) => one.name === found.position) : null;
    if (!position?.um) return null;
    // With several acquisitions on the picture, "Tile 1" could be any of theirs.
    const several = entries.filter((one) => one.shown).length > 1;
    return { um: position.um, text: several ? `${entry.name}${SEPARATOR}${position.name}` : position.name };
  };
  const outline = () => {
    card.onOutline("picked", placeOf(framedAt));
    // Pointing at the tile that is selected already: its one box says it.
    const both = pointed !== null && framedAt !== null && pointed.name === framedAt.name && pointed.position === framedAt.position;
    card.onOutline("pointed", both ? null : placeOf(pointed));
  };
  const point = (found) => {
    const same = (found?.name ?? null) === (pointed?.name ?? null) && (found?.position ?? null) === (pointed?.position ?? null);
    if (same) return;
    pointed = found;
    mapper.hover(found !== null && found.name === selection.open ? found.position : null);
    outline();
  };
  const go = () => {
    if (wanted === null) return;
    if (performance.now() > wanted.until) {
      wanted = null;
      return;
    }
    const entry = entries.find((one) => one.name === wanted.name);
    if (!entry) {
      wanted = null;
      return;
    }
    const positions = entry.positions ?? [];
    const target = wanted.position === null ? boundsOf(positions.map((one) => one.um))
      : positions.find((one) => one.name === wanted.position)?.um ?? null;
    if (target && frameBounds(viewer, target)) {
      framedAt = wanted.position === null ? null : { name: wanted.name, position: wanted.position };
      wanted = null;
      draw();
    }
  };
  framing.listeners.push((framingAll) => {
    if (framingAll && framedAt !== null) {
      framedAt = null;
      draw();
    }
  });
  /** The tile of a shown acquisition at a place in micrometres: of the selected acquisition
   * first, and where tiles overlap, the one whose middle is nearest. */
  card.tileAt = (at) => {
    let best = null;
    for (const entry of entries) {
      if (!entry.shown) continue;
      for (const position of entry.positions ?? []) {
        const um = position.um;
        if (!um?.x || !um?.y) continue;
        if (at.x < um.x[0] || at.x > um.x[1] || at.y < um.y[0] || at.y > um.y[1]) continue;
        const away = Math.hypot(at.x - (um.x[0] + um.x[1]) / 2, at.y - (um.y[0] + um.y[1]) / 2);
        const own = entry.name === selection.name ? 0 : 1;
        if (best === null || own < best.own || (own === best.own && away < best.away)) {
          best = { name: entry.name, position: position.name, own, away };
        }
      }
    }
    return best === null ? null : { name: best.name, position: best.position };
  };
  /** The operator points at a tile in the picture (or at none). */
  card.pointInPicture = (found) => point(found);
  /** The operator clicked a tile in the picture: it is selected, and its acquisition with
   * it, so that the channels below are its own. The view stays where it is. A click
   * where no tile lies takes the selection off again. */
  card.pickInPicture = (found) => {
    if (found === null) {
      if (framedAt === null) return;
      framedAt = null;
      draw();
      return;
    }
    framedAt = { name: found.name, position: found.position };
    if (selection.name === found.name && selection.open === found.name) draw();
    else select(found.name); // draws
  };
  const pick = (entry, position = null) => {
    select(entry.name);
    // The acquisition table has nothing to show: the view only goes to where its tiles lie.
    if (!entry.shown && !entry.table) post("/api/show", { name: entry.name, visible: true });
    wanted = { name: entry.name, position, until: performance.now() + GO_WITHIN_MS };
    go();
    // The list is told of a new acquisition just before its layers are put on screen, so
    // the first try may come a moment too early: it is tried again until it works or the
    // few seconds are over.
    clearInterval(trying);
    trying = setInterval(() => {
      go();
      if (wanted === null) clearInterval(trying);
    }, 250);
  };
  const draw = () => {
    count.textContent = entries.length ? String(entries.length) : "";
    list.replaceChildren();
    empty.hidden = entries.length > 0;
    for (const entry of entries) {
      const box = element("div", "acquisition");
      box.dataset.name = entry.name;
      box.classList.toggle("shown", entry.shown === true);
      box.classList.toggle("live", entry.live === true);
      box.classList.toggle("selected", selection.name === entry.name);
      const open = selection.open === entry.name;
      box.classList.toggle("open", open);
      box.classList.toggle("table", entry.table === true);
      const bar = element("div", "bar");
      let eye;
      if (entry.table) {
        // Nothing to show or hide: the table's tiles are only drawn on its map.
        eye = element("span", "eye table-icon");
        eye.innerHTML = ICONS.table;
        eye.title = "The tiles of the acquisition table, as planned";
      } else {
        eye = iconButton(entry.shown ? "eye" : "eyeOff", entry.shown ? "Hide this acquisition" : "Show this acquisition");
        eye.classList.add("eye");
        eye.classList.toggle("off", !entry.shown);
        eye.addEventListener("click", (event) => {
          event.stopPropagation();
          post("/api/show", { name: entry.name, visible: !entry.shown });
        });
      }
      const text = element("div", "text");
      const name = element("span", "name", entry.name);
      name.title = entry.name; // in full, for a name too long for its two lines
      text.append(name, element("span", "sub", lineOf(entry, progress)));
      const badge = entry.table ? element("span", "badge planned", "Planned")
        : entry.live ? element("span", "badge acquiring", "Acquiring") : element("span", "badge saved", "Saved");
      bar.append(eye, text, badge);
      if (entry.removable) {
        const remove = iconButton("close", "Take off the list (the files stay on disk)");
        remove.classList.add("remove");
        remove.addEventListener("click", (event) => {
          event.stopPropagation();
          post("/api/remove", { name: entry.name });
        });
        bar.appendChild(remove);
      }
      const positions = Array.isArray(entry.positions) ? entry.positions : [];
      const fold = iconButton("arrow", open ? "Fold its positions away" : `Show its ${positions.length} positions`);
      fold.classList.add("fold");
      fold.classList.toggle("unfolded", open);
      fold.addEventListener("click", (event) => {
        event.stopPropagation();
        select(entry.name, open ? null : entry.name);
      });
      bar.appendChild(fold);
      bar.addEventListener("click", () => pick(entry));
      box.appendChild(bar);
      if (open && positions.length) {
        const channels = Array.isArray(entry.channels) ? entry.channels.length : 0;
        const marked = framedAt?.name === entry.name ? framedAt.position : null;
        // The positions whose place is known are drawn as a map; the others cannot be.
        const unplaced = positions.filter((one) => !(one.um?.x && one.um?.y));
        const toCome = unplaced.filter((one) => one.state === "next").length;
        const map = mapper.build(positions, {
          marked, channels, withFov: entry.opened !== true,
          note: unplaced.length > MOST_LISTED && toCome ? `${toCome} more to come` : "",
          onHover: (position) => point(position === null ? null : { name: entry.name, position: position.name }),
          onPick: (position) => pick(entry, position.name),
        });
        if (map !== null) box.appendChild(map);
        // What the map cannot show is listed by name, as long as it is a few: a hundred
        // names help nobody, and the map appears as soon as the acquisition is shown.
        const listed = map === null ? positions : unplaced;
        if (listed.length > MOST_LISTED) {
          if (map === null) {
            box.appendChild(element("p", "positions hint",
              `${listed.length} positions. Show this acquisition to see where they lie.`));
          }
        } else if (listed.length) {
          const rows = element("div", "positions");
          for (const position of listed) {
            const row = element("button", "position");
            row.type = "button";
            row.dataset.name = position.name;
            if (position.state) row.dataset.state = position.state;
            row.classList.toggle("framed", marked === position.name);
            const pin = element("span", "pin");
            pin.innerHTML = ICONS.pin;
            row.append(pin, element("span", "label", position.name));
            if (position.state) row.appendChild(element("span", "state", stateWords(position, channels)));
            row.addEventListener("click", (event) => {
              event.stopPropagation();
              pick(entry, position.name);
            });
            rows.appendChild(row);
          }
          box.appendChild(rows);
        }
      }
      list.appendChild(box);
    }
    // The map was made anew: what is pointed at and what is selected are said again.
    if (pointed !== null && !entries.some((entry) => entry.name === pointed.name)) pointed = null;
    mapper.hover(pointed !== null && pointed.name === selection.open ? pointed.position : null);
    outline();
  };
  /** Where the microscope's camera looks, drawn on the maps; and an entry to unfold, when
   * Python asks (View > Tile Overview). */
  let unfolded = 0;
  card.setStage = (stage) => {
    mapper.setFov(stage?.fov ?? null);
    const unfold = stage?.unfold;
    if (unfold && unfold.count > unfolded) {
      unfolded = unfold.count;
      if (unfold.name) {
        select(unfold.name, unfold.name);
        list.querySelector(`.acquisition.open`)?.scrollIntoView?.({ block: "nearest" });
      }
    }
  };
  /** How far the run being acquired has got. It moves with every plane, so only the line
   * under the run's name is written again, not the list. */
  card.setProgress = (next) => {
    progress = next ?? null;
    for (const entry of entries) {
      if (!entry.live) continue;
      for (const box of list.querySelectorAll(".acquisition.live")) {
        if (box.dataset.name === entry.name) box.querySelector(".sub").textContent = lineOf(entry, progress);
      }
    }
  };
  let drawn = null; // the list as it was last given, to tell a new one from the same again
  card.setAcquisitions = (next) => {
    // Python sends the list with every scene, changed or not. Drawing it anew each time
    // would rebuild the map of a few hundred tiles for nothing, and would take a cell
    // away from under the pointer while it is being pointed at.
    const given = JSON.stringify(next);
    if (given === drawn) {
      go();
      return;
    }
    drawn = given;
    entries = next;
    planned.clear();
    for (const entry of entries) if (entry.table) planned.add(entry.name);
    const names = entries.map((entry) => entry.name);
    // A run that starts is the one to look at: it is selected, and opened.
    const started = entries.find((entry) => entry.live && !wasLive.has(entry.name));
    wasLive = new Set(entries.filter((entry) => entry.live).map((entry) => entry.name));
    if (started) select(started.name);
    else if (!names.includes(selection.name)) {
      const first = entries.find((entry) => entry.live) ?? entries.find((entry) => entry.shown) ?? entries[0];
      select(first ? first.name : null);
    }
    draw();
    go();
  };
  selection.listeners.push(draw);
  card.setUi = (ui) => {
    empty.textContent = ui.openable === true
      ? "Nothing here yet. Start an acquisition, or open a dataset from disk."
      : "Nothing here yet.";
    // Preview lists no acquisition: its own box stands in this one's place.
    card.hidden = ui.modes?.mode === "preview";
  };
  card.setUi({});
  card.setAcquisitions([]);
  return card;
}

// -- the view: 2D or 3D ---------------------------------------------------------

function viewSwitch(viewer, fit) {
  const row = element("div", "segmented view");
  const buttons = new Map();
  for (const [layout, label, title] of [
    ["xy", "2D", "One plane at a time"],
    ["3d", "3D", "The whole stack as a volume"],
  ]) {
    const button = textButton(label, null, title);
    button.dataset.layout = layout;
    button.addEventListener("click", () => {
      setLayout(viewer, layout);
      applyVolumeMode(viewer);
      // The new panel exists a moment later; frame the picture in it then.
      setTimeout(() => fit?.(), 50);
    });
    buttons.set(layout, button);
    row.appendChild(button);
  }
  const reflect = () => {
    const current = layoutOf(viewer);
    for (const [layout, button] of buttons) button.classList.toggle("on", current === layout);
  };
  viewer.layout.changed.add(reflect);
  reflect();
  return row;
}

// The projection the volume view draws with: one choice for every channel,
// kept here so that a layer that arrives later is drawn the same way.
let volumeMode = "max";

/** Every channel is given the projection the volume view draws with, in the flat view too.
 *
 * The flat view has no volume to draw, so there it costs nothing. Switched off in 2D and on
 * again in 3D, as it used to be, the engine threw its volume renderer away and built a new
 * one at every switch: the first frame of the volume was black, and the volume was back only
 * a second frame later, although all of its data was still in memory. */
function applyVolumeMode(viewer) {
  const wanted = volumeMode;
  for (const layer of imageLayers(viewer)) {
    if (layer.volumeRenderingMode?.toJSON() !== wanted) layer.volumeRenderingMode?.restoreState(wanted);
  }
}

// -- the volume view: how the specimen is projected, how finely, from where ------

const LOOK_FROM = [
  ["Top", [0, 0, 0, 1]],
  ["Front", [-Math.SQRT1_2, 0, 0, Math.SQRT1_2]],
  ["Side", [0, Math.SQRT1_2, 0, Math.SQRT1_2]],
];
// How many pixels of the screen one voxel of the copy drawn covers at least,
// from fast to sharp: the engine takes the finest copy whose voxels are no
// smaller, so in practice between this and twice it. Halving, because each copy
// of the image has voxels twice the size of the one before: each step of the
// slider is one finer copy, and the sharpest is as fine as the screen.
const DETAIL_PIXELS = [8, 4, 2, 1, 0.5];
let detail = 2;
// While the operator turns, zooms or pans the volume: two copies coarser, and
// never finer than a voxel to 8 pixels, so it keeps up at any detail; at the
// detail chosen once it has been still this long.
const WHILE_MOVING = 4;
const MOVING_PIXELS = 8;
const STILL_MS = 300;

function labelled(text, control, reading) {
  const row = element("div", "row labelled");
  row.appendChild(element("span", "label", text));
  row.appendChild(control);
  if (reading) row.appendChild(reading);
  return row;
}

function volumeCard(viewer, fit) {
  const card = element("section", "card volume");
  card.appendChild(element("h2", null, "3D view"));

  // Projection: the brightest voxel along each ray (a microscopist's projection),
  // every voxel accumulated with a gain, or the darkest voxel.
  const projection = element("div", "segmented");
  const projections = new Map();
  for (const [mode, label, title] of [
    ["max", "Max", "Maximum projection: the brightest voxel along each line of sight"],
    ["on", "Blend", "Every voxel adds to the picture, as far as the gain lets it"],
    ["min", "Min", "Minimum projection: the darkest voxel along each line of sight"],
  ]) {
    const button = textButton(label, null, title);
    button.dataset.mode = mode;
    button.addEventListener("click", () => {
      volumeMode = mode;
      applyVolumeMode(viewer);
    });
    projections.set(mode, button);
    projection.appendChild(button);
  }
  card.appendChild(labelled("Projection", projection));

  // Detail: how finely the volume is drawn for what is on screen. The copy of the
  // image follows the zoom: zoomed in, a finer one, down to the finest.
  const detailInput = document.createElement("input");
  detailInput.type = "range";
  detailInput.min = "0";
  detailInput.max = String(DETAIL_PIXELS.length - 1);
  detailInput.step = "1";
  detailInput.className = "detail";
  detailInput.title = "Sharper or faster to draw; zooming in sharpens it too";
  const detailReading = element("span", "reading", "");
  detailReading.title = "The size of a voxel of the copy of the image drawn now";
  detailInput.addEventListener("input", () => {
    detail = Number(detailInput.value);
    drawFinely(viewer);
  });
  card.appendChild(labelled("Detail", detailInput, detailReading));

  // Gain, for the blended projection only: how strongly each voxel adds up.
  const gain = document.createElement("input");
  gain.type = "range";
  gain.min = "-10";
  gain.max = "10";
  gain.step = "0.1";
  gain.className = "gain";
  const gainReading = element("span", "reading", "");
  gain.addEventListener("input", () => {
    for (const layer of imageLayers(viewer)) layer.volumeRenderingGain.value = Number(gain.value);
  });
  const gainRow = labelled("Gain", gain, gainReading);
  card.appendChild(gainRow);

  // Where the specimen is looked at from; the mouse turns it from there.
  const looks = element("div", "segmented");
  for (const [label, orientation] of LOOK_FROM) {
    const button = textButton(label, null, `Look at the specimen from the ${label.toLowerCase()}`);
    button.dataset.look = label.toLowerCase();
    button.addEventListener("click", () => {
      viewer.projectionOrientation.restoreState(orientation);
      fit?.();
    });
    looks.appendChild(button);
  }
  card.appendChild(labelled("Look from", looks));

  // The cross-section planes inside the volume: off for a pure volume.
  const slices = document.createElement("input");
  slices.type = "checkbox";
  slices.className = "slices";
  slices.addEventListener("change", () => {
    viewer.showPerspectiveSliceViews.value = slices.checked;
  });
  card.appendChild(labelled("Show plane", slices));

  const reflect = () => {
    const layers = imageLayers(viewer);
    const mode = layoutOf(viewer) === "3d" ? layers[0]?.volumeRenderingMode.toJSON() ?? volumeMode : volumeMode;
    for (const [name, button] of projections) button.classList.toggle("on", mode === name);
    if (document.activeElement !== detailInput) detailInput.value = String(detail);
    detailReading.textContent = drawnVoxel(viewer);
    const g = layers[0]?.volumeRenderingGain.value ?? 0;
    if (document.activeElement !== gain) gain.value = String(g);
    gainReading.textContent = g.toFixed(1);
    gainRow.classList.toggle("disabled", mode !== "on");
    slices.checked = viewer.showPerspectiveSliceViews.value;
  };
  const watchedLayers = new WeakSet();
  const watch = () => {
    // A layer that arrives while the volume view is open is drawn like the others.
    applyVolumeMode(viewer);
    const first = imageLayers(viewer).find((layer) => watchedLayers.has(layer));
    for (const layer of imageLayers(viewer)) {
      if (watchedLayers.has(layer)) continue;
      watchedLayers.add(layer);
      if (first) {
        layer.volumeRenderingDepthSamplesTarget.value = first.volumeRenderingDepthSamplesTarget.value;
        layer.volumeRenderingGain.value = first.volumeRenderingGain.value;
      }
      layer.volumeRenderingMode.changed.add(reflect);
      layer.volumeRenderingDepthSamplesTarget.changed.add(reflect);
      layer.volumeRenderingGain.changed.add(reflect);
    }
    reflect();
  };
  viewer.layerManager.layersChanged.add(watch);
  viewer.showPerspectiveSliceViews.changed.add(reflect);
  watch();
  // The box and the steps follow the zoom, the point the view turns about, the
  // data shown and the size of the panel.
  const again = () => drawFinely(viewer);
  const moved = () => {
    noteMoving(viewer);
    drawFinely(viewer);
  };
  viewer.perspectiveNavigationState.changed.add(moved);
  viewer.navigationState.changed.add(moved);
  viewer.layerManager.layersChanged.add(again);
  window.addEventListener("resize", again);
  // The copy drawn is the engine's choice, made as it draws: read it now and then.
  setInterval(() => {
    if (!card.hidden) detailReading.textContent = drawnVoxel(viewer);
  }, 500);
  const show = () => {
    card.hidden = layoutOf(viewer) !== "3d";
    // The layout may have been changed from Python, not by the switch in the panel:
    // the channels are given their projection here too, or the volume view is empty.
    applyVolumeMode(viewer);
    drawFinely(viewer);
    reflect();
  };
  viewer.layout.changed.add(show);
  show();
  return card;
}

let drawing = 0;
let moving = false;
let still = null;
let pose = null;

/** Whether the operator is turning, zooming or panning the volume: the page's own
 * changes to the box are not a move, and nor is the same view set again. */
function noteMoving(viewer) {
  const now = [
    ...viewer.projectionOrientation.orientation,
    viewer.perspectiveNavigationState.zoomFactor.value,
    ...viewer.navigationState.position.value,
  ].join();
  const changed = pose !== null && now !== pose;
  pose = now;
  if (!changed || layoutOf(viewer) !== "3d") return;
  moving = true;
  clearTimeout(still);
  still = setTimeout(() => {
    moving = false;
    drawFinely(viewer);
  }, STILL_MS);
}

/** Set the volume view's box and steps for the detail chosen (camera.js), once per frame at most. */
function drawFinely(viewer) {
  if (drawing) return;
  drawing = requestAnimationFrame(() => {
    drawing = 0;
    if (layoutOf(viewer) !== "3d") return;
    const pixels = moving ? Math.max(DETAIL_PIXELS[detail] * WHILE_MOVING, MOVING_PIXELS) : DETAIL_PIXELS[detail];
    const wanted = volumeDrawing(viewer, pixels);
    if (wanted === null) return;
    const box = viewer.perspectiveNavigationState.depthRange;
    if (!(box.value > 0) || Math.abs(box.value - wanted.depth) > 1e-3 * wanted.depth) box.value = wanted.depth;
    for (const layer of imageLayers(viewer)) {
      if (layer.volumeRenderingDepthSamplesTarget.value !== wanted.samples) {
        layer.volumeRenderingDepthSamplesTarget.value = wanted.samples;
      }
    }
  });
}

/** The size of a voxel of the copy the volume view draws from now, in micrometres across. */
function drawnVoxel(viewer) {
  for (const layer of imageLayers(viewer)) {
    const volume = layer.renderLayers.find((render) => "depthSamplesTarget" in render);
    const size = volume?.highestResolutionLoadedVoxelSize;
    if (size) return `${Number((size[0] * 1e6).toPrecision(2))} µm`;
  }
  return "";
}

// -- the channels: one row per engine layer, gathered by acquisition ------------

function channelRow(viewer, managed, contrast) {
  const [, channel] = splitName(managed.name);
  const row = element("div", "channel");
  row.dataset.layer = managed.name;
  const head = element("div", "row");
  const eye = iconButton("eye", "Show or hide this channel");
  eye.classList.add("eye");
  eye.addEventListener("click", () => managed.setVisible(!managed.visible));
  const swatch = element("button", "swatch");
  swatch.type = "button";
  swatch.title = "Change the colour";
  const label = element("span", "label", channel);
  // A row is a thin strip of histogram, so that four channels fit the panel. A click on
  // the channel's name opens it to the full histogram with its limits, and closes it again.
  label.title = "Show the histogram larger, or smaller again";
  label.addEventListener("click", () => row.classList.toggle("wide"));
  const auto = textButton("Auto", "auto", "Keep setting the contrast from what is on screen");
  auto.addEventListener("click", () => contrast.setAuto(managed.name, !contrast.isAuto(managed.name)));
  // In a preview: the word "now" on the channel of the laser that is on the camera.
  const now = element("span", "now", "now");
  now.title = "The camera is on this laser now";
  now.hidden = true;
  head.append(eye, swatch, label, now, auto);
  row.appendChild(head);

  const layer = managed.layer;
  const controls = element("div", "controls");
  row.appendChild(controls);
  let mounted = null;
  // Whether this row is on show. The engine computes a channel's histogram, a pass over
  // the picture every frame, for as long as its control counts as visible. A row of an
  // acquisition that is not the selected one is not shown, and must not cost that.
  const watching = new WatchableVisibilityPriority(WatchableVisibilityPriority.VISIBLE);
  const reflect = () => {
    row.classList.toggle("hidden", !managed.visible);
    eye.classList.toggle("off", !managed.visible);
    eye.innerHTML = managed.visible ? ICONS.eye : ICONS.eyeOff;
    auto.classList.toggle("on", contrast.isAuto(managed.name));
    // The live value, not its JSON: the JSON is empty while the colour equals
    // the shader's default.
    const colour = layer?.shaderControlState?.state?.get("color")?.trackable?.value;
    swatch.style.background = colour?.length === 3
      ? `rgb(${Array.from(colour, (v) => Math.round(v * 255)).join(", ")})`
      : "#ffffff";
    // The colour control's own input is driven by the swatch and not shown.
    // Marked here: the old browser of the Volume Viewer window knows no :has().
    for (const input of controls.querySelectorAll('input[type="color"]')) {
      input.closest(".neuroglancer-layer-control-container")?.classList.add("colour-control");
    }
  };
  if (layer?.shaderControlState) {
    // The engine's own controls for this layer's shader: the window with its
    // histogram (computed on the GPU once this widget is visible) and the colour.
    mounted = new ShaderControls(layer.shaderControlState, viewer.display, layer, {
      visibility: watching,
      legendShaderOptions: layer.getLegendShaderOptions?.(),
    });
    controls.appendChild(mounted.element);
    layer.shaderControlState.changed.add(reflect);
    // The controls exist only once the shader has been parsed, a moment later.
    layer.shaderControlState.controls.changed.add(reflect);
    swatch.addEventListener("click", () => controls.querySelector('input[type="color"]')?.click());
    // The engine builds its controls a moment after the shader is read.
    new MutationObserver(reflect).observe(controls, { childList: true, subtree: true });
    // The operator moving the contrast themselves ends Auto for this channel:
    // a press or a key inside the engine's window control, nothing else.
    const moved = (event) => {
      if (event.target.closest?.(".neuroglancer-invlerp-widget")) contrast.moved(managed.name);
    };
    for (const kind of ["pointerdown", "mousedown", "keydown", "wheel"]) {
      controls.addEventListener(kind, moved, true);
    }
  }
  managed.layerChanged.add(reflect);
  reflect();
  // ...nor while the picture is being moved: the histogram is drawn afresh when it has
  // come to rest, and until then the row keeps showing the last one.
  let onShow = true;
  const watch = () => {
    watching.value = onShow && atRest() ? WatchableVisibilityPriority.VISIBLE : WatchableVisibilityPriority.IGNORED;
  };
  const setShown = (shown) => {
    onShow = shown;
    watch();
  };
  const unhear = onRest(watch);
  return {
    row, reflect, setShown,
    channel,
    setNow: (on) => {
      now.hidden = !on;
    },
    dispose: () => {
      unhear();
      mounted?.dispose();
    },
  };
}

function channelsCard(viewer, contrast) {
  const card = element("section", "card channels");
  card.appendChild(cardHead("Channels"));
  const of = element("div", "of", "");
  card.appendChild(of);
  const body = element("div", "groups");
  card.appendChild(body);
  // Of the acquisitions Python lists, the channels of the one selected; with no list, all.
  let listed = false;
  // The rows are kept across updates, one per layer: a layer that stays keeps
  // its row, and with it the engine's controls and whatever is being dragged.
  const rows = new Map();
  const sections = new Map();
  const rebuild = () => {
    const groups = new Map();
    for (const managed of viewer.layerManager.managedLayers) {
      if (!managed.layer || managed.layer.type !== "image") continue;
      const group = about(managed.name)?._acquisition ?? splitName(managed.name)[0];
      if (!groups.has(group)) groups.set(group, []);
      groups.get(group).push(managed);
    }
    const wanted = new Set([...groups.values()].flat().map((managed) => managed.layer));
    for (const [layer, made] of rows) {
      if (wanted.has(layer)) continue;
      made.dispose();
      made.row.remove();
      rows.delete(layer);
    }
    for (const [group, section] of sections) {
      if (groups.has(group)) continue;
      section.remove();
      sections.delete(group);
    }
    // With the acquisition table selected, which has no channels, every channel is listed.
    const only = listed && !planned.has(selection.name) ? selection.name : null;
    of.textContent = only ?? "";
    of.hidden = only === null;
    card.hidden = groups.size === 0 && only === null;
    card.classList.toggle("several", only === null && groups.size > 1);
    for (const [group, layers] of groups) {
      let section = sections.get(group);
      if (!section) {
        section = element("div", "group");
        section.dataset.group = group;
        section.appendChild(element("div", "group-name", group));
        sections.set(group, section);
      }
      section.hidden = only !== null && group !== only;
      body.appendChild(section); // in Python's order
      for (const managed of layers) {
        let made = rows.get(managed.layer);
        if (!made) {
          made = channelRow(viewer, managed, contrast);
          rows.set(managed.layer, made);
        }
        section.appendChild(made.row);
        made.setShown(!section.hidden);
        made.setNow(onCamera !== null && group === PREVIEW && made.channel === onCamera);
      }
    }
  };
  // The laser that is on the camera, while a preview is being made; null otherwise.
  let onCamera = null;
  card.setUi = (ui) => {
    const next = ui.modes?.mode === "preview" && ui.preview?.live ? ui.preview.on_camera ?? null : null;
    if (next === onCamera) return;
    onCamera = next;
    rebuild();
  };
  let pending = null;
  const later = () => {
    clearTimeout(pending);
    pending = setTimeout(rebuild, 0);
  };
  viewer.layerManager.layersChanged.add(later);
  selection.listeners.push(later);
  card.setListed = (next) => {
    if (listed !== next) {
      listed = next;
      later();
    }
  };
  onAutoChanged(() => {
    for (const made of rows.values()) made.reflect();
  });
  rebuild();
  return card;
}

// -- the sliders: depth and time, along the bottom of the picture -----------------

function axisSlider(viewer, axis, id, describe, changed) {
  const box = element("div", "axis-slider");
  box.id = id;
  box.hidden = true;
  const name = element("span", "name", axis === "z" ? "Z" : "T");
  const input = document.createElement("input");
  input.type = "range";
  input.step = "1";
  input.title = axis === "z" ? "Step through the planes" : "Step through the time points";
  const reading = element("span", "reading", "");
  box.append(name, input, reading);

  const { position } = viewer.navigationState;
  const where = () => {
    const space = position.coordinateSpace.value;
    const index = space?.names?.indexOf(axis) ?? -1;
    if (index === -1 || !space.bounds) return null;
    const low = space.bounds.lowerBounds[index];
    let high = space.bounds.upperBounds[index];
    // Along time, as far as there are time points, not as far as the stores have room.
    if (axis === "t" && timePoints() > 0) high = Math.min(high, low + timePoints());
    if (!Number.isFinite(low) || !Number.isFinite(high) || high - low <= 1) return null;
    // Bounds run from the first voxel's near edge to the last one's far edge
    // (-0.5 .. n - 0.5), so voxel i is centred on i and the slider steps
    // through the voxel indices 0 .. n - 1.
    const found = { index, low: Math.round(low + 0.5), high: Math.round(high - 0.5), scale: space.scales[index], unit: space.units[index] };
    if (axis === "z" && exploredDepth !== null && found.unit === "m") {
      // A preview: the slider runs over the depths that were explored, not over all
      // the room its store has, and it reads the depth of the stage itself.
      const first = Math.round((exploredDepth[0] * 1e-6) / found.scale);
      const last = Math.round((exploredDepth[1] * 1e-6) / found.scale) - 1;
      found.low = Math.max(found.low, Math.min(first, found.high));
      found.high = Math.min(found.high, Math.max(last, found.low));
      found.stage = true;
    }
    return found;
  };
  const reflect = () => {
    const found = where();
    box.hidden = found === null;
    changed();
    if (found === null) return;
    input.min = String(found.low);
    input.max = String(found.high);
    // The voxel the engine draws: the one whose span holds the position.
    const value = Math.min(found.high, Math.max(found.low, Math.floor(position.value[found.index] + 0.5)));
    if (document.activeElement !== input) input.value = String(value);
    reading.textContent = describe(value, found);
  };
  input.addEventListener("input", () => {
    const found = where();
    if (found === null) return;
    const next = Float32Array.from(position.value);
    next[found.index] = Number(input.value);
    position.value = next;
  });
  // Dragging done: the keyboard goes back to the picture.
  input.addEventListener("change", () => input.blur());
  position.changed.add(reflect);
  position.coordinateSpace.changed.add(reflect);
  // A time point more is said by Python, and changes nothing in the engine's own space.
  if (axis === "t") onLayersChanged(reflect);
  reflect();
  box.reflect = reflect;
  return box;
}

// In Preview: the depths that were explored, from the first to past the last, in
// micrometres as the stage reads them; null in the other modes.
let exploredDepth = null;

const micrometres = (metres) => {
  const um = metres * 1e6;
  return Math.abs(um) >= 1000 ? `${(um / 1000).toFixed(2)} mm` : `${um.toFixed(Math.abs(um) < 100 ? 1 : 0)} µm`;
};

function sliders(viewer) {
  const bar = element("div", "bottom-bar none");
  // With neither a stack nor a time lapse on screen there is no bar at all. The
  // volume view shows every plane at once: the depth slider is there only
  // while the plane it moves is drawn inside the volume.
  const changed = () => {
    const whole = layoutOf(viewer) === "3d" && !viewer.showPerspectiveSliceViews.value;
    bar.classList.toggle("whole", whole);
    bar.classList.toggle("none", Array.from(bar.children).every((slider) => slider.hidden || (whole && slider.id === "slider-z")));
  };
  viewer.layout.changed.add(changed);
  viewer.showPerspectiveSliceViews.changed.add(changed);
  bar.appendChild(
    axisSlider(viewer, "t", "slider-t", (value, found) => `${value - found.low + 1} / ${found.high - found.low + 1}`, changed),
  );
  const depths = axisSlider(viewer, "z", "slider-z", (value, found) => {
    const count = found.high - found.low + 1;
    // Of an acquisition: how deep into the stack. Of a preview: where the stage was.
    const from = found.stage ? 0 : found.low;
    const depth = found.unit === "m" ? `${micrometres((value - from) * found.scale)}${SEPARATOR}` : "";
    return `${depth}${value - found.low + 1} / ${count}`;
  }, changed);
  bar.appendChild(depths);
  /** In Preview, the depths that were explored (low and high, in micrometres); null otherwise. */
  bar.setExplored = (range) => {
    const next = Array.isArray(range) && range[1] > range[0] ? [range[0], range[1]] : null;
    if (JSON.stringify(next) === JSON.stringify(exploredDepth)) return;
    exploredDepth = next;
    depths.reflect();
  };
  changed();
  return bar;
}

// -- what is under the pointer ---------------------------------------------------------

function readout(viewer) {
  const box = element("div", "readout");
  box.id = "readout";
  box.hidden = true;
  let pending = null;
  const draw = () => {
    pending = null;
    const mouse = viewer.mouseState;
    const space = viewer.navigationState.position.coordinateSpace.value;
    if (!mouse.active || !space?.rank) {
      box.hidden = true;
      return;
    }
    const parts = [];
    for (const name of ["x", "y", "z"]) {
      const at = space.names.indexOf(name);
      if (at === -1 || space.units[at] !== "m") continue;
      parts.push(`${name} ${(mouse.position[at] * space.scales[at] * 1e6).toFixed(0)}`);
    }
    box.replaceChildren(element("span", "where", parts.length ? `${parts.join("  ")} µm` : ""));
    for (const managed of viewer.layerManager.managedLayers) {
      if (!managed.visible || managed.layer?.type !== "image") continue;
      let value;
      try {
        value = viewer.layerSelectedValues.get(managed.layer)?.value;
      } catch {
        value = undefined;
      }
      if (Array.isArray(value) || ArrayBuffer.isView(value)) value = value[0];
      if (value === undefined || value === null || typeof value === "object") continue;
      const [, channel] = splitName(managed.name);
      const said = element("span", "value", `${channel}: ${typeof value === "number" ? Math.round(value) : value}`);
      const colour = managed.layer.shaderControlState?.state?.get("color")?.trackable?.value;
      if (colour?.length === 3) {
        said.style.borderLeftColor = `rgb(${Array.from(colour, (v) => Math.round(v * 255)).join(", ")})`;
      }
      box.appendChild(said);
    }
    box.hidden = false;
  };
  const later = () => {
    if (pending === null) pending = setTimeout(draw, 80);
  };
  viewer.mouseState.changed.add(later);
  viewer.layerSelectedValues.changed.add(later);
  return box;
}

// -- Fit, and the Follow camera button of a running acquisition ---------------------------

function fitButton(fit, framing) {
  const button = element("button", "tool fit");
  button.type = "button";
  button.id = "fit";
  button.innerHTML = `${ICONS.fit}<span>Fit</span>`;
  button.title = "Zoom out to show every tile, and keep doing so as new ones arrive";
  button.addEventListener("click", () => fit());
  // Always in its place, so the buttons beside it do not jump. While the view already
  // shows everything there is nothing for it to do, and it is dimmed and cannot be pressed.
  const reflect = () => {
    button.disabled = framing.value;
  };
  framing.listeners.push(reflect);
  reflect();
  return button;
}

function followButton(follow, following, acquiring) {
  const button = element("button", "tool follow");
  button.type = "button";
  button.id = "follow";
  const dot = element("span", "dot");
  const text = element("span", "text", "Follow camera");
  button.append(dot, text);
  button.addEventListener("click", () => follow());
  let preview = false; // in Preview the camera itself is followed, across the picture too
  const reflect = () => {
    button.hidden = !acquiring.value;
    button.classList.toggle("following", following.value);
    text.textContent = following.value ? "Follow camera" : "Back to camera";
    if (preview) {
      button.title = following.value
        ? "The view follows the camera: it stays on the place and the depth the stage is at"
        : "The view stays where you put it. Press to follow the camera again";
    } else {
      button.title = following.value
        ? "The view follows the camera: it shows the newest plane as it arrives"
        : "The view stays where you put it. Press to follow the newest plane again";
    }
  };
  following.listeners.push(reflect);
  acquiring.listeners.push(reflect);
  button.setUi = (ui) => {
    preview = ui.modes?.mode === "preview";
    reflect();
  };
  reflect();
  return button;
}

/** The badge beside the buttons above the picture. It says which mode the picture is in
 * and where the microscope is: in Preview the stage position, in Acquiring the tile and
 * the plane. Saved has none. */
function statusBadge() {
  const badge = element("div", "status");
  badge.id = "status";
  const word = element("span", "word", "");
  const where = element("span", "where", "");
  badge.append(word, where);
  let mode = null;
  let progress = null;
  let position = null; // the stage position as mesoSPIM shows it: x, y and z in micrometres
  const reflect = () => {
    badge.hidden = mode !== "acquiring" && mode !== "preview";
    badge.className = `status ${mode ?? ""}`.trim();
    if (badge.hidden) return;
    if (mode === "preview") {
      word.textContent = "Preview";
      where.textContent = position === null ? ""
        : ["x", "y", "z"].map((axis, at) => `${axis} ${Math.round(position[at])}`).join(SEPARATOR) + " µm";
    } else {
      word.textContent = "Acquiring";
      where.textContent = progressWords(progress);
    }
    where.hidden = !where.textContent;
  };
  badge.setUi = (ui) => {
    mode = ui.modes?.mode ?? null;
    reflect();
  };
  badge.setStage = (stage) => {
    const next = stage?.fov?.position;
    position = Array.isArray(next) && next.length === 3 ? next : null;
    if (mode === "preview") reflect();
  };
  badge.setProgress = (next) => {
    progress = next ?? null;
    reflect();
  };
  reflect();
  return badge;
}

// -- a message on the picture, such as why a dropped folder did not open ---------

function noticeBox() {
  const box = element("div", "notice");
  box.id = "notice";
  box.hidden = true;
  const text = element("span", "text", "");
  const close = iconButton("close", "Close this message");
  close.classList.add("close");
  close.addEventListener("click", () => {
    box.hidden = true;
  });
  box.append(text, close);
  let shown = 0;
  box.setNotice = (notice) => {
    // A message is shown once, when it is new; once closed it stays closed.
    if (!notice || notice.count === shown) return;
    shown = notice.count;
    text.textContent = notice.text;
    box.hidden = !notice.text;
  };
  return box;
}

// -- instead of a black picture: what the viewer is waiting for -----------------------------

function emptyState(post) {
  const box = element("div", "empty");
  box.id = "empty";
  const title = element("div", "title", "");
  const text = element("div", "text", "");
  const open = textButton("Open a dataset…", "primary", "Pick a .ome.zarr folder");
  open.addEventListener("click", () => post("/api/open"));
  box.append(title, text, open);
  let ui = {};
  let acquisitions = [];
  let layers = 0;
  const reflect = () => {
    const shown = acquisitions.filter((entry) => entry.shown);
    const waiting = shown.filter((entry) => entry.empty === true);
    let words = null;
    if (ui.modes?.mode === "preview") {
      // Preview lists no acquisition. Before its first frame the picture says what it waits for.
      if (layers === 0) {
        words = ui.preview?.live
          ? ["Waiting for the camera's first frame", "It is shown as soon as the camera delivers it."]
          : ["No preview yet", "Press Live in mesoSPIM and move the stage. What the camera sees is drawn here, at the place it was taken."];
      }
    } else if (acquisitions.length === 0 && ui.modes?.mode === "saved" && ui.modes?.microscope === "acquiring") {
      // The operator chose Saved while a run goes on, and nothing saved is listed.
      words = ["Nothing saved is listed", "A run is being acquired. Choose Acquiring at the top of the panel to see it."];
    } else if (acquisitions.length === 0) {
      words = ["No acquisition yet", ui.openable
        ? "The next acquisition appears here as it is acquired. You can also open a dataset from disk, or drop its folder onto this window."
        : "The next acquisition appears here as it is acquired."];
    } else if (shown.length === 0) {
      words = ["Nothing is shown", "Tick an acquisition in the list on the right to show it."];
    } else if (waiting.length === shown.length) {
      const entry = waiting[0];
      words = entry.live
        ? [`Waiting for the first planes of ${entry.name}`, "They are shown as soon as the camera delivers them."]
        : [`${entry.name} holds no image data yet`, "Its tiles are shown as they are written."];
    } else if (layers === 0) {
      words = ["Opening…", ""];
    }
    box.hidden = words === null;
    if (words === null) return;
    [title.textContent, text.textContent] = words;
    text.hidden = !words[1];
    open.hidden = !(ui.openable === true && acquisitions.length === 0 && ui.modes?.mode !== "preview");
  };
  box.setUi = (next) => {
    ui = next;
    reflect();
  };
  box.setAcquisitions = (next) => {
    acquisitions = next;
    reflect();
  };
  box.setLayers = (count) => {
    layers = count;
    reflect();
  };
  reflect();
  return box;
}

// -- a thin bar while the picture is still filling in ----------------------------------------

function loadingBar(viewer) {
  const bar = element("div", "loading");
  bar.id = "loading";
  const fill = element("div", "fill");
  bar.appendChild(fill);
  let since = null;
  const reflect = () => {
    let needed = 0;
    let available = 0;
    for (const managed of viewer.layerManager.managedLayers) {
      if (!managed.visible) continue;
      for (const renderLayer of managed.layer?.renderLayers ?? []) {
        const progress = renderLayer.layerChunkProgressInfo;
        if (!progress) continue;
        needed += progress.numVisibleChunksNeeded;
        available += progress.numVisibleChunksAvailable;
      }
    }
    const busy = needed > 0 && available < needed;
    if (!busy) since = null;
    else if (since === null) since = performance.now();
    // Shown only for a wait long enough to be felt, so it does not flicker.
    bar.classList.toggle("busy", busy && performance.now() - since > 250);
    fill.style.width = needed > 0 ? `${Math.round((available / needed) * 100)}%` : "0";
  };
  viewer.chunkManager.layerChunkStatisticsUpdated.add(reflect);
  setInterval(reflect, 300);
  return bar;
}

// -- how to move around: said once, on request ------------------------------------------------

function helpBox() {
  const wrap = element("div", "help");
  const button = iconButton("help", "How to move around");
  button.id = "help";
  const sheet = element("div", "sheet");
  sheet.hidden = true;
  const lines = [
    ["Drag", "move the picture"],
    ["Scroll", "zoom in and out"],
    ["Shift + scroll, or , and .", "step through the planes"],
    ["[ and ]", "step through the time points"],
    ["3D: drag", "turn the specimen; Shift + drag moves it"],
  ];
  for (const [keys, does] of lines) {
    const line = element("div", "line");
    line.append(element("span", "keys", keys), element("span", "does", does));
    sheet.appendChild(line);
  }
  button.addEventListener("click", () => {
    sheet.hidden = !sheet.hidden;
  });
  wrap.append(button, sheet);
  return wrap;
}

// -- the mouse, made the way image viewers have it -------------------------------------------

function bindMouse(viewer) {
  const { sliceView, perspectiveView } = viewer.inputEventBindings;
  // Scrolling zooms, as in every map and image viewer; the planes are stepped
  // through with Shift, the slider or the keys.
  sliceView.set("at:wheel", { action: "zoom-via-wheel", preventDefault: true });
  sliceView.set("at:shift+wheel", { action: "z+1-via-wheel", preventDefault: true });
  // The flat view stays flat: no tilting the plane by accident.
  sliceView.set("at:shift+mousedown0", { action: "translate-via-mouse-drag", stopPropagation: true });
  sliceView.set("at:touchrotate", "mesospim-nothing");
  for (const map of [sliceView, perspectiveView]) {
    for (const event of ["keyr", "keye", "shift+arrowdown", "shift+arrowup", "shift+arrowleft", "shift+arrowright",
      "at:control+mousedown0", "at:alt+mousedown0", "at:control+alt+mousedown2", "at:shift+dblclick0", "at:mousedown2"]) {
      map.set(event, "mesospim-nothing");
    }
  }
}

// -- the panel, as one of the engine's own side panels ---------------------------

class ControlPanel extends SidePanel {
  constructor(manager, location, viewer, parts) {
    super(manager, location);
    this.element.classList.add("mesospim-panel");
    this.element.draggable = false;
    const body = element("div", "panel-body");
    const head = element("div", "panel-head");
    const fold = iconButton("panel", "Hide the controls");
    fold.classList.add("fold");
    fold.addEventListener("click", () => this.close());
    head.append(element("span", "title", "Volume Viewer"), parts.load, fold);
    // The volume view's own controls come before the channels: they are what was asked
    // for when 3D was chosen, and below the channels they were off the bottom of the window.
    body.append(head, parts.modes, parts.preview, parts.previews, parts.acquisitions, parts.volume, parts.channels);
    this.addBody(body);
  }
}

export function mountPanel(viewer, { fit, follow, framing, following, acquiring, post, contrast }) {
  const manager = viewer.sidePanelManager;
  const location = new TrackableSidePanelLocation(
    { side: "right", col: 0, row: 0, flex: 1, size: 320, minSize: 260, visible: true },
  );
  // The cards are made once and live as long as the page; the engine's panel
  // that holds them is made anew each time it is unfolded.
  const parts = {
    load: loadButtons(post),
    modes: modeSwitch(post),
    preview: previewCard(post),
    previews: previewsCard(post),
    acquisitions: acquisitionsCard(viewer, post),
    channels: channelsCard(viewer, contrast),
    volume: volumeCard(viewer, fit),
  };
  manager.registerPanel({
    location,
    makePanel: () => new ControlPanel(manager, location, viewer, parts),
  });
  // A pure volume: no cross-section planes drawn inside it unless asked for.
  viewer.showPerspectiveSliceViews.value = false;
  bindMouse(viewer);

  // The picture's column carries everything drawn on the picture. The manager
  // rewrites that column's children whenever it lays the panels out, so ours
  // are put back after every frame that dropped them.
  const stage = manager.centerColumn;
  stage.style.position = "relative";
  // The volume view would grow the panel row past the window and clip its
  // bottom strip, sliders and scale bar included: the row is a flex child
  // that will not shrink below its content unless told, so it is told.
  manager.element.style.minHeight = "0";
  stage.style.minHeight = "0";
  stage.style.overflow = "hidden";
  const overlay = element("div", "stage-overlay");

  const tools = element("div", "tools");
  const status = statusBadge();
  const follows = followButton(follow, following, acquiring);
  tools.append(viewSwitch(viewer, fit), fitButton(fit, framing), follows, status);
  overlay.appendChild(tools);

  const corner = element("div", "corner");
  const unfold = iconButton("panel", "Show the controls");
  unfold.id = "fold";
  unfold.addEventListener("click", () => {
    location.visible = true;
  });
  corner.append(helpBox(), unfold);
  overlay.appendChild(corner);
  const reflectFold = () => {
    unfold.style.display = location.visible ? "none" : "";
  };
  location.locationChanged.add(reflectFold);
  reflectFold();

  const notice = noticeBox();
  const empty = emptyState(post);
  // Along the bottom, clear of the engine's scale bar at the left: the sliders.
  const bottom = element("div", "bottom");
  const bars = sliders(viewer);
  bottom.append(bars);
  // What the depth slider runs over in Preview: the box Python draws around what was explored.
  const explored = { mode: null, box: null };
  const reflectExplored = () => bars.setExplored(explored.mode === "preview" ? explored.box?.z ?? null : null);
  // What is under the pointer is said in one fixed place, in the corner under the help
  // button, where the eye finds it without following the pointer.
  overlay.append(loadingBar(viewer), notice, empty, readout(viewer), bottom);
  // The boxes around the tile pointed at and the tile selected, and what the operator
  // points at and clicks in the picture, told to the list of acquisitions.
  const outlines = tileOutlines(viewer, overlay);
  // The frame around everything shown and the outline of every tile, in the flat view.
  const aids = aidOutlines(viewer, overlay);
  parts.acquisitions.onOutline = (kind, what) => outlines.set(kind, what);
  watchPicture(viewer, stage, {
    tileAt: parts.acquisitions.tileAt,
    hover: parts.acquisitions.pointInPicture,
    pick: parts.acquisitions.pickInPicture,
  });
  const countLayers = () => empty.setLayers(viewer.layerManager.managedLayers.filter((managed) => !isAids(managed)).length);
  viewer.layerManager.layersChanged.add(countLayers);
  countLayers();

  const keep = () => {
    if (!overlay.isConnected) stage.appendChild(overlay);
  };
  keep();
  viewer.display.updateFinished.add(keep);

  // The picture: fluorescence on black, with the engine's scale bar and
  // without its overlays.
  viewer.crossSectionBackgroundColor.restoreState("#000000");
  viewer.showScaleBar.value = true;
  viewer.showAxisLines.value = false;
  viewer.showDefaultAnnotations.value = false;
  return {
    location,
    setAcquisitions(acquisitions) {
      parts.acquisitions.setAcquisitions(acquisitions);
      // The acquisition table is listed for its map: it holds no data to show.
      const data = acquisitions.filter((entry) => !entry.table);
      parts.channels.setListed(data.length > 0);
      empty.setAcquisitions(data);
    },
    setStage(stage) {
      parts.acquisitions.setStage(stage);
      status.setStage(stage);
      aids.set(stage?.aids ?? null);
      explored.box = stage?.aids?.box ?? null;
      reflectExplored();
    },
    setUi(ui) {
      parts.load.setUi(ui);
      parts.modes.setUi(ui);
      parts.preview.setUi(ui);
      parts.previews.setUi(ui);
      explored.mode = ui.modes?.mode ?? null;
      reflectExplored();
      parts.channels.setUi(ui);
      follows.setUi(ui);
      parts.acquisitions.setUi(ui);
      status.setUi(ui);
      empty.setUi(ui);
    },
    /** How far the run being acquired has got, as Python says with every plane, or null. */
    setProgress(progress) {
      parts.acquisitions.setProgress(progress);
      status.setProgress(progress);
    },
    setNotice: notice.setNotice,
  };
}
