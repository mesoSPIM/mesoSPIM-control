/**
 * The tiles of an acquisition as a small map, and the link between that map and
 * the picture.
 *
 * An acquisition can have a hundred positions or more. As a list of names
 * ("Tile 73") they say nothing about where a tile lies, and a hundred of them
 * do not fit a panel. Drawn from their stage positions they are a map of the
 * specimen: every tile a cell where it really is, the part of the specimen that
 * is on screen framed on it, and during a run the cells filling in as the
 * microscope goes.
 *
 * The map and the picture are two views of the same tiles, so they answer each
 * other. Pointing at a cell draws a box around that tile in the picture, and
 * pointing at a tile in the picture lights up its cell. A click on a cell goes
 * to the tile; a click on a tile in the picture selects it, and with it its
 * acquisition, without moving the view. Dragging the picture still moves it:
 * only a press and release in one place is a click.
 *
 * Two more things are drawn on it, told by Python: where the microscope's camera
 * looks now, a dashed box named "FOV" that follows the stage, and the tiles of the
 * rows selected in the acquisition table, each with a thick outline and the word
 * "selected". Neither is told apart by colour alone: the operator may not see it.
 * The map grows to take the camera's box in when it lies beside the tiles.
 *
 * The picture itself carries the orientation aids in the flat view: a thin frame
 * around everything shown and the outline of every tile, dashed while the tile is
 * still to be acquired and blue while the microscope is working on it. Python says
 * where they lie. In the volume view the engine draws the same aids (aids.js).
 *
 * Nothing here knows about acquisitions as such. The panel (panel.js) hands
 * over the positions and is told what was pointed at or clicked.
 *
 * Written for Qt WebEngine 5.15 (Chromium 83) as much as for a current browser.
 */
import { boxOnScreen, layoutOf, pointerInMicrometres, viewInMicrometres } from "./camera.js";

const SVG = "http://www.w3.org/2000/svg";
// How long the pointer rests on the picture before the tile under it is boxed:
// long enough that moving across the picture does not make boxes flicker.
const REST_MS = 120;
// A press and a release this close together, in pixels and in time, are a click.
const CLICK_PIXELS = 4;
const CLICK_MS = 500;

function svg(tag, attributes = {}) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, String(value));
  return node;
}

const hasPlace = (position) => Array.isArray(position.um?.x) && Array.isArray(position.um?.y);

/** What a position's state reads as: "acquired", "acquiring", "next", "1 of 2 channels",
 * and "selected" for a tile whose row is selected in the acquisition table. */
export function stateWords(position, channels) {
  const words = {
    done: "acquired", now: "acquiring", next: "next",
    part: `${position.acquired ?? 0} of ${channels || "?"} channels`,
  };
  const state = position.state ? words[position.state] ?? position.state : "";
  return [state, position.selected === true ? "selected" : ""].filter(Boolean).join(" · ");
}

/** A word written across a box of the map, sized to the box: "FOV", "selected". `down` is
 * how far down the box it sits (0.5 in the middle). "FOV" sits in the middle and
 * "selected" near the top, so that both stay readable when the camera is on a selected tile. */
function mark(text, className, box, share, down = 0.5) {
  const size = Math.max(Math.min(box.width * share, box.height * 0.22), 1e-6);
  const label = svg("text", {
    class: className, x: box.x + box.width / 2, y: box.y + box.height * down, "font-size": size,
    "text-anchor": "middle", "dominant-baseline": "central",
  });
  label.textContent = text;
  return label;
}

const isPlace = (fov) => Array.isArray(fov?.x) && Array.isArray(fov?.y) && fov.x[1] > fov.x[0] && fov.y[1] > fov.y[0];

/**
 * Makes the map of one acquisition's positions, anew whenever the panel draws
 * its list, and keeps the one that is on the page up to date: which cell is
 * pointed at, and which part of the specimen the picture shows.
 */
export function tileMapper(viewer) {
  let current = null; // the map on the page: { cells, inView, bounds, caption, say }
  let pending = 0;
  let fov = null; // where the camera looks: { x: [low, high], y: [low, high] } in micrometres, or null

  /** The camera's box on the map that is on the page, and the map's extent taking it in. */
  const drawFov = () => {
    // Also for a map not yet on the page: build() calls this before the panel puts the
    // map there, and the map's extent is set here. Skipped then, a map stayed without
    // one (and drew nothing) until the stage moved.
    if (current === null) return;
    const { drawing, tiles, fovBox, fovLabel } = current;
    const shown = current.withFov && isPlace(fov);
    const x = shown ? [Math.min(tiles.x[0], fov.x[0]), Math.max(tiles.x[1], fov.x[1])] : tiles.x;
    const y = shown ? [Math.min(tiles.y[0], fov.y[0]), Math.max(tiles.y[1], fov.y[1])] : tiles.y;
    const wide = Math.max(x[1] - x[0], 1e-6);
    const high = Math.max(y[1] - y[0], 1e-6);
    const margin = Math.max(wide, high) * 0.02;
    current.bounds = { x, y };
    current.margin = margin;
    drawing.setAttribute("viewBox", `${x[0] - margin} ${y[0] - margin} ${wide + 2 * margin} ${high + 2 * margin}`);
    fovBox.setAttribute("visibility", shown ? "visible" : "hidden");
    fovLabel.setAttribute("visibility", shown ? "visible" : "hidden");
    if (!shown) return;
    const box = { x: fov.x[0], y: fov.y[0], width: fov.x[1] - fov.x[0], height: fov.y[1] - fov.y[0] };
    for (const [name, value] of Object.entries(box)) fovBox.setAttribute(name, value);
    const label = mark("FOV", "fov-label", box, 0.3);
    for (const name of ["x", "y", "font-size"]) fovLabel.setAttribute(name, label.getAttribute(name));
  };

  const frameView = () => {
    pending = 0;
    if (current === null || !current.root.isConnected) return;
    const shown = viewInMicrometres(viewer);
    const { inView, bounds } = current;
    // No frame while the picture shows everything: it would only trace the map's edge.
    const all = shown !== null && shown.x[0] <= bounds.x[0] && shown.x[1] >= bounds.x[1]
      && shown.y[0] <= bounds.y[0] && shown.y[1] >= bounds.y[1];
    if (shown === null || all) {
      inView.setAttribute("visibility", "hidden");
      return;
    }
    // Kept within the map: a view that reaches past the acquisition on some sides would
    // otherwise leave a single line of its frame on the map, which reads as nothing.
    const { margin } = current;
    const x0 = Math.max(shown.x[0], bounds.x[0] - margin / 2);
    const x1 = Math.min(shown.x[1], bounds.x[1] + margin / 2);
    const y0 = Math.max(shown.y[0], bounds.y[0] - margin / 2);
    const y1 = Math.min(shown.y[1], bounds.y[1] + margin / 2);
    if (!(x1 > x0) || !(y1 > y0)) {
      inView.setAttribute("visibility", "hidden"); // the view is somewhere else altogether
      return;
    }
    inView.setAttribute("visibility", "visible");
    inView.setAttribute("x", x0);
    inView.setAttribute("y", y0);
    inView.setAttribute("width", x1 - x0);
    inView.setAttribute("height", y1 - y0);
  };
  const later = () => {
    if (!pending) pending = requestAnimationFrame(frameView);
  };
  viewer.navigationState.changed.add(later);
  viewer.layout.changed.add(later);
  window.addEventListener("resize", later);

  return {
    /**
     * The map of `positions` (each `{ name, um, state, selected }`), or null when none of
     * them has a place yet. `marked` is the name of the position that is selected in the
     * map; `selected` positions are those of rows selected in the acquisition table.
     * `onHover` and `onPick` are told the position pointed at (or null) and the one clicked.
     * `withFov` false leaves the camera's box off (a dataset opened from disk, not the stage's).
     */
    build(positions, { marked, channels, note, onHover, onPick, withFov = true }) {
      const placed = positions.filter(hasPlace);
      if (placed.length === 0) return null;
      const xs = placed.flatMap((one) => one.um.x);
      const ys = placed.flatMap((one) => one.um.y);
      const tiles = { x: [Math.min(...xs), Math.max(...xs)], y: [Math.min(...ys), Math.max(...ys)] };

      const root = document.createElement("div");
      root.className = "positions tile-map";
      // Its extent is set by drawFov, which takes the camera's box in.
      const drawing = svg("svg", { preserveAspectRatio: "xMidYMid meet" });
      // The page's own words for the map, for someone who cannot see it.
      drawing.setAttribute("role", "group");
      drawing.setAttribute("aria-label", `Map of ${placed.length} positions`);
      const caption = document.createElement("div");
      caption.className = "map-caption";
      const said = document.createElement("span");
      said.className = "said";
      const noted = document.createElement("span");
      noted.className = "noted";
      noted.textContent = note ?? "";
      caption.append(said, noted);

      // Tiles that lie on the very same spot (the same place acquired at another angle, or
      // lit from the other side) would cover each other, and only the last could be pointed
      // at. They are drawn one inside the other instead: the first as the full tile, each
      // further one a step smaller, so that every one of them shows and can be clicked.
      const stacked = new Map();
      for (const position of placed) {
        const { x, y } = position.um;
        const grain = Math.max(Math.max(x[1] - x[0], y[1] - y[0]) * 0.02, 1e-6);
        const spot = [x[0], x[1], y[0], y[1]].map((edge) => Math.round(edge / grain)).join(" ");
        if (!stacked.has(spot)) stacked.set(spot, []);
        stacked.get(spot).push(position);
      }
      const drawnAt = new Map();
      for (const group of stacked.values()) {
        group.forEach((position, place) => {
          const { x, y } = position.um;
          const width = Math.max(x[1] - x[0], 0);
          const height = Math.max(y[1] - y[0], 0);
          const inset = (Math.min(width, height) / 2) * (place / group.length);
          drawnAt.set(position.name, {
            x: x[0] + inset, y: y[0] + inset, width: width - 2 * inset, height: height - 2 * inset,
          });
        });
      }
      const cells = new Map();
      const resting = () => {
        const position = placed.find((one) => one.name === marked);
        return position ? [position.name, stateWords(position, channels)].filter(Boolean).join(" · ") : "";
      };
      const say = (position) => {
        const words = position
          ? [position.name, stateWords(position, channels)].filter(Boolean).join(" · ")
          : resting();
        // With nothing pointed at or selected, the line says what the map is for.
        said.textContent = words || "Point at a tile, or click it to go there";
        said.classList.toggle("hint", !words);
      };
      for (const position of placed) {
        const cell = svg("g", { class: "position" });
        cell.dataset.name = position.name;
        if (position.state) cell.dataset.state = position.state;
        cell.classList.toggle("framed", position.name === marked);
        cell.classList.toggle("selected", position.selected === true);
        const box = svg("rect", drawnAt.get(position.name));
        const title = svg("title", { class: "label" });
        title.textContent = position.name;
        cell.append(box, title);
        cell.addEventListener("mouseenter", () => onHover(position));
        cell.addEventListener("mouseleave", () => onHover(null));
        cell.addEventListener("click", (event) => {
          event.stopPropagation();
          onPick(position);
        });
        cells.set(position.name, cell);
        drawing.appendChild(cell);
      }
      // The selected tile's outline is drawn once more on top, so that its neighbours'
      // edges do not run over it. The cells themselves keep their order.
      const chosen = placed.find((one) => one.name === marked);
      if (chosen) drawing.appendChild(svg("rect", { class: "chosen", ...drawnAt.get(chosen.name) }));
      // The tiles of the rows selected in the acquisition table: a thick outline on top,
      // and the word, so that they are told from the others without colour.
      for (const position of placed.filter((one) => one.selected === true)) {
        const box = drawnAt.get(position.name);
        drawing.appendChild(svg("rect", { class: "selected-outline", ...box }));
        drawing.appendChild(mark("selected", "selected-label", box, 0.16, 0.2));
      }
      const fovBox = svg("rect", { class: "fov", visibility: "hidden" });
      const fovLabel = svg("text", {
        class: "fov-label", visibility: "hidden", "text-anchor": "middle", "dominant-baseline": "central",
      });
      fovLabel.textContent = "FOV";
      const inView = svg("rect", { class: "in-view", visibility: "hidden" });
      drawing.append(fovBox, fovLabel, inView);
      root.append(drawing, caption);
      current = {
        root, drawing, cells, inView, fovBox, fovLabel, tiles, bounds: tiles, margin: 0, say, withFov,
        byName: new Map(placed.map((one) => [one.name, one])),
      };
      drawFov();
      say(null);
      later();
      return root;
    },
    /** Where the microscope's camera looks now, or null: drawn on the map on the page,
     * and on every map made from now on. */
    setFov(place) {
      const next = isPlace(place) ? { x: [...place.x], y: [...place.y] } : null;
      if (JSON.stringify(next) === JSON.stringify(fov)) return;
      fov = next;
      drawFov();
      later();
    },
    /** Light up the cell of the position pointed at (in the map or in the picture), or none. */
    hover(name) {
      if (current === null) return;
      for (const [cell, node] of current.cells) node.classList.toggle("pointed", cell === name);
      current.say(name === null ? null : current.byName.get(name) ?? null);
    },
  };
}

/**
 * The boxes drawn on the picture: one around the tile pointed at, one around the
 * tile that is selected. Each is given as `{ um, text }` or null, and follows
 * the picture as it is moved and zoomed. In the volume view there are none.
 */
export function tileOutlines(viewer, overlay) {
  const kinds = {};
  for (const kind of ["picked", "pointed"]) {
    const box = document.createElement("div");
    box.className = `tile-outline ${kind}`;
    box.hidden = true;
    const name = document.createElement("span");
    name.className = "name";
    box.appendChild(name);
    overlay.appendChild(box);
    kinds[kind] = { box, name, what: null };
  }
  let pending = 0;
  const place = () => {
    pending = 0;
    const frame = overlay.getBoundingClientRect();
    for (const { box, name, what } of Object.values(kinds)) {
      const at = what === null ? null : boxOnScreen(viewer, what.um);
      // Too small to be seen as a box, or off the picture altogether: not drawn.
      const off = at === null || at.width < 6 || at.height < 6
        || at.left > frame.right || at.top > frame.bottom || at.left + at.width < frame.left || at.top + at.height < frame.top;
      box.hidden = off;
      if (off) continue;
      box.style.left = `${at.left - frame.left}px`;
      box.style.top = `${at.top - frame.top}px`;
      box.style.width = `${at.width}px`;
      box.style.height = `${at.height}px`;
      name.textContent = what.text ?? "";
      name.hidden = !what.text || at.width < 60 || at.height < 24;
      name.style.maxWidth = `${Math.max(0, at.width - 12)}px`;
    }
  };
  const later = () => {
    if (!pending) pending = requestAnimationFrame(place);
  };
  viewer.navigationState.changed.add(later);
  viewer.layout.changed.add(later);
  window.addEventListener("resize", later);
  return {
    set(kind, what) {
      kinds[kind].what = what;
      later();
    },
  };
}

/**
 * The orientation aids over the flat view: a thin frame around everything shown
 * and the outline of each tile, as Python gives them (`Viewer.aids`, in
 * micrometres). They follow the picture as it is moved and zoomed. A tile that
 * is still to be acquired is dashed, the one being acquired is blue, and a saved
 * one is light grey.
 *
 * In the volume view there are none here: the engine draws them in the space of
 * the data (aids.js), so that they turn with it.
 */
export function aidOutlines(viewer, overlay) {
  const layer = document.createElement("div");
  layer.className = "aid-outlines";
  overlay.insertBefore(layer, overlay.firstChild);
  let boxes = []; // each { um: { x, y }, kind }
  let told = "[]"; // ...as text, to tell a change
  const made = []; // the elements, kept and used again
  let pending = 0;
  const place = () => {
    pending = 0;
    // Where one micrometre lies on the screen says where all of them lie.
    const unit = boxes.length ? boxOnScreen(viewer, { x: [0, 1], y: [0, 1] }) : null;
    layer.hidden = unit === null;
    if (unit === null) return;
    const frame = overlay.getBoundingClientRect();
    boxes.forEach((box, at) => {
      if (!made[at]) {
        made[at] = document.createElement("div");
        layer.appendChild(made[at]);
      }
      const node = made[at];
      const left = unit.left + box.um.x[0] * unit.width - frame.left;
      const top = unit.top + box.um.y[0] * unit.height - frame.top;
      const width = (box.um.x[1] - box.um.x[0]) * unit.width;
      const height = (box.um.y[1] - box.um.y[0]) * unit.height;
      // Too small to be seen as a box, or off the picture altogether: not drawn.
      const off = width < 4 || height < 4 || left > frame.width || top > frame.height || left + width < 0 || top + height < 0;
      node.hidden = off;
      if (off) return;
      node.className = `aid-outline ${box.kind}`;
      node.style.left = `${left}px`;
      node.style.top = `${top}px`;
      node.style.width = `${width}px`;
      node.style.height = `${height}px`;
    });
    for (let at = boxes.length; at < made.length; ++at) made[at].hidden = true;
  };
  const later = () => {
    if (!pending) pending = requestAnimationFrame(place);
  };
  viewer.navigationState.changed.add(later);
  viewer.layout.changed.add(later);
  window.addEventListener("resize", later);
  return {
    /** What Python says is to be drawn, or null for nothing. */
    set(aids) {
      const next = [];
      if (isPlace(aids?.box)) next.push({ um: aids.box, kind: "whole" });
      // In this order, so that where two tiles share an edge the more telling line is on top.
      for (const state of ["planned", "saved", "acquiring"]) {
        for (const tile of aids?.tiles ?? []) {
          const kind = ["planned", "acquiring"].includes(tile.state) ? tile.state : "saved";
          if (kind === state && isPlace(tile)) next.push({ um: tile, kind });
        }
      }
      // The newest plane of a run moves a few times a second and is not drawn here:
      // nothing is placed again unless a frame or an outline has changed.
      const text = JSON.stringify(next);
      if (text === told) return;
      told = text;
      boxes = next;
      later();
    },
  };
}

/**
 * Tell the panel what the operator points at and clicks in the picture.
 * `tileAt(um)` finds the tile at a place; `hover(found)` and `pick(found)` are
 * told what was found there, or null for a place where no tile lies.
 */
export function watchPicture(viewer, stage, { tileAt, hover, pick }) {
  let resting = null;
  let pressed = null;
  const look = () => {
    resting = null;
    const at = pressed === null ? pointerInMicrometres(viewer) : null;
    hover(at === null ? null : tileAt(at));
  };
  viewer.mouseState.changed.add(() => {
    clearTimeout(resting);
    resting = setTimeout(look, REST_MS);
  });
  viewer.layout.changed.add(() => hover(null));
  const onControls = (event) => event.target?.closest?.(".stage-overlay") != null;
  stage.addEventListener("mousedown", (event) => {
    pressed = null;
    if (event.button !== 0 || onControls(event)) return;
    pressed = {
      x: event.clientX, y: event.clientY, at: performance.now(),
      plain: !(event.shiftKey || event.ctrlKey || event.altKey || event.metaKey),
    };
  }, true);
  window.addEventListener("mouseup", (event) => {
    const was = pressed;
    pressed = null;
    if (was === null || event.button !== 0 || !was.plain) return;
    const moved = Math.hypot(event.clientX - was.x, event.clientY - was.y);
    if (moved > CLICK_PIXELS || performance.now() - was.at > CLICK_MS) return;
    if (layoutOf(viewer) === "3d") return;
    const at = pointerInMicrometres(viewer);
    if (at === null) return;
    // What is pointed at is said afresh with the click, not a moment after it.
    const found = tileAt(at);
    hover(found);
    pick(found);
  }, true);
}
