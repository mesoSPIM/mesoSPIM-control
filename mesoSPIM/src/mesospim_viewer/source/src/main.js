/**
 * A native neuroglancer page that shows whatever the Python side publishes.
 *
 * The page does four things:
 *
 * 1. builds a stock neuroglancer viewer: with its own panels ("full"), with
 *    our own panel beside a bare engine ("simple", panel.js), or as a bare
 *    canvas for a host that draws its own controls ("bare");
 * 2. waits on `/api/state` and brings the layers into line with the scene, in
 *    place (layers.js): a tile that lands is a source added, never a layer
 *    rebuilt;
 * 3. hears which files have landed in the stores it shows and has the engine
 *    read exactly those (engine/landed.js), and where the newest plane of a
 *    running acquisition is (camera.js);
 * 4. reports the camera to `/api/view` and a double-click to `/api/pick`.
 *
 * Everything about what is shown -- which stores, where they sit, how their
 * channels mix -- is decided in Python and arrives as ordinary neuroglancer
 * layer JSON.
 */
// First: what Qt WebEngine 5.15 (Chromium 83) lacks; see legacy_browser.js.
import "./legacy_browser.js";
import "neuroglancer/unstable/util/polyfills.js";
import "neuroglancer/unstable/layer/enabled_frontend_modules.js";
import "neuroglancer/unstable/datasource/enabled_frontend_modules.js";
import "neuroglancer/unstable/kvstore/enabled_frontend_modules.js";
import "neuroglancer/unstable/ui/default_viewer.css";
import { makeDefaultViewer } from "neuroglancer/unstable/ui/default_viewer.js";
import { setDefaultInputEventBindings } from "neuroglancer/unstable/ui/default_input_event_bindings.js";
import {
  bindDefaultCopyHandler,
  bindDefaultPasteHandler,
} from "neuroglancer/unstable/ui/default_clipboard_handling.js";
import { DATA_TYPE_BYTES } from "neuroglancer/unstable/util/data_type.js";
import { registerActionListener } from "neuroglancer/unstable/util/event_action_map.js";
import {
  acquiring,
  fitEverything,
  following,
  followAgain,
  forgetFollowingPause,
  framing,
  globalSpace,
  KEEP_CLEAR,
  layoutOf,
  setLayout,
  goToNewest,
  moveTo,
  pauseFollowing,
  rememberView,
  restoreView,
  setFitBox,
  setNewest,
  toFirstTimePoint,
  watchOperator,
} from "./camera.js";
import { autoStep, isAuto, operatorMoved, setAuto, watchContrast } from "./contrast.js";
import { changed, changedIn, landed, landedAnywhere } from "./engine/landed.js";
import { applyLayers, timePoints, watchRetiring } from "./layers.js";
import { overviewRules, watchOverviews } from "./overview.js";
import { orientationAids } from "./aids.js";
import { mountPanel } from "./panel.js";
import "./page.css";

const POLL_WAIT_S = 25;
const RETRY_MS = 1000;
const SETTLE_MS = 100;
const SETTLE_LIMIT_MS = 30_000;
const REPORT_MS = 150;
// How long a view noted at a change of mode waits for the picture to be replaced.
const KEEP_VIEW_MS = 5000;

// -- talking to Python ---------------------------------------------------------

async function fetchState(held, wait) {
  const query = `since=${held.version}&events=${held.sequence}&follow=${held.follow}&stage=${held.stage ?? -1}&wait=${wait}`;
  const response = await fetch(`/api/state?${query}`);
  if (!response.ok) {
    await response.text().catch(() => undefined); // read to its end all the same (see post)
    throw new Error(`state: ${response.status}`);
  }
  return response.json();
}

/**
 * Report something to Python. Resolves to `{ ok, status, json() }`, or to undefined
 * when Python did not answer.
 *
 * The answer is always read to its end, also when nobody wants it. A browser keeps
 * the buffers of an answer that was not read until it tidies its memory, which it
 * rarely does for a page that makes as little rubbish as this one. The view's place
 * is reported with every move, so the window's page grew by about 2.5 MB a minute
 * while a preview or a run was followed, and by 8 MB a minute while the planes were
 * stepped through, for as long as that went on (measured in the Volume Viewer
 * window, 2026-12-18).
 */
export function post(route, payload) {
  return fetch(route, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload ?? {}),
  })
    .then(async (response) => {
      const text = await response.text();
      return { ok: response.ok, status: response.status, json: async () => JSON.parse(text) };
    })
    .catch(() => undefined);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// -- the viewer ----------------------------------------------------------------

function readUi(first) {
  const params = new URLSearchParams(window.location.search);
  const ui = { chrome: "full", transparent: false, ...(first?.ui ?? {}) };
  if (params.get("ui")) ui.chrome = params.get("ui");
  if (params.has("transparent")) ui.transparent = params.get("transparent") !== "0";
  return ui;
}

function buildViewer(ui) {
  const native = ui.chrome === "full";
  document.documentElement.dataset.chrome = ui.chrome;
  const viewer = makeDefaultViewer({
    target: document.getElementById("engine"),
    showUIControls: native,
    showTopBar: native,
    showLayerPanel: native,
    showLocation: native,
    showPanelBorders: native,
    showLayerDialog: false,
    resetStateWhenEmpty: false,
    transparentBackground: ui.transparent,
  });
  setDefaultInputEventBindings(viewer.inputEventBindings);
  bindDefaultCopyHandler(viewer);
  bindDefaultPasteHandler(viewer);
  if (ui.transparent) {
    document.documentElement.dataset.transparent = "";
    // The engine's axis-lines overlay blends against destination alpha
    // (axes_lines.js) and leaves the whole picture clear, so a transparent
    // ground does without it. Annotations and the scale bar are unaffected.
    viewer.showAxisLines.value = false;
  }
  tune(viewer, native, ui);
  window.viewer = viewer;
  return viewer;
}

/** What the page's graphics say they are drawn by: the name of the graphics card, or of
 * the program standing in for one. Empty when the browser does not tell. */
function graphicsCard(viewer) {
  try {
    const gl = viewer.display.gl;
    const names = gl.getExtension("WEBGL_debug_renderer_info");
    return names ? String(gl.getParameter(names.UNMASKED_RENDERER_WEBGL) ?? "") : "";
  } catch {
    return "";
  }
}

const MOST_FETCHES = 8;
// Decoded image data that may be in flight at once, in bytes.
const FETCH_BUDGET = 250e6;

/** How many chunks may be fetched at once: MOST_FETCHES, or fewer when the largest
 * chunk of any store shown is so large that as many would not fit in FETCH_BUDGET. */
function fetchesFor(viewer) {
  let largest = 0;
  for (const source of viewer.chunkManager.memoize.map.values()) {
    const size = source?.spec?.chunkDataSize;
    const bytes = DATA_TYPE_BYTES[source?.spec?.dataType];
    if (!size || !bytes) continue;
    let chunk = bytes;
    for (const voxels of size) chunk *= voxels;
    if (chunk > largest) largest = chunk;
  }
  if (!(largest > 0)) return MOST_FETCHES;
  return Math.max(1, Math.min(MOST_FETCHES, Math.floor(FETCH_BUDGET / largest)));
}

/** Two settings of the engine that decide how quickly the picture follows the operator.
 * Both were measured on tiles laid out as the microscope's writer saves them. */
function tune(viewer, native, ui = {}) {
  // How much image data is kept at hand: on the graphics card, and in the computer's
  // memory. The engine's own limits (1 GB and 2 GB) suit any computer. On one with more
  // room the viewer raises them, by itself or as the microscope's configuration says,
  // so that a large acquisition is drawn in finer detail before the engine has to let
  // chunks go, and less is read again when the operator comes back to a place.
  try {
    const { gpuMemory, systemMemory } = viewer.chunkQueueManager.capacities;
    if (ui.memory?.gpu > 0) gpuMemory.sizeLimit.value = ui.memory.gpu;
    if (ui.memory?.system > 0) systemMemory.sizeLimit.value = ui.memory.system;
    if (ui.memory?.gpu === "auto") {
      // Nobody set a limit for the graphics card, so the viewer chooses one. A computer
      // can have two cards, and only the page knows which one it draws on: it says so,
      // and is told how much of that card's memory it may fill. Until the answer is
      // there, and if none comes, the engine's own limit stands.
      const drawnOn = graphicsCard(viewer);
      if (drawnOn) {
        post("/api/card", { renderer: drawnOn })
          .then((response) => (response?.ok ? response.json() : undefined))
          .then((answer) => {
            if (answer?.gpu > gpuMemory.sizeLimit.value) gpuMemory.sizeLimit.value = answer.gpu;
          })
          .catch(() => undefined);
      }
    }
  } catch (error) {
    console.warn("the memory limits could not be set", error);
  }
  // How many chunks are fetched at once. The engine starts up to 100, but a browser
  // opens six connections to one address: the other 94 wait in the browser's own queue,
  // where the engine can no longer change their order or drop them. After a drag of the
  // depth slider, chunks of planes long passed were then served before the ones on
  // screen. With eight in flight the engine keeps deciding what comes next: the picture
  // was sharp five to eight times sooner after a drag, for a third of the requests.
  //
  // Fewer where the chunks are very large. The engine's memory limits count a chunk
  // only once it has arrived; one in flight is held several times over (as it was
  // read, decoded, and handed to the page). A dataset saved with chunks of 240 MB,
  // looked at in 3D at the finest copy, took 15 GB with eight in flight, and the
  // page's process was ended by the system: the window went blank. With one it
  // stayed near the limits. So the chunks in flight together stay under FETCH_BUDGET.
  const fetches = () => {
    try {
      const limit = viewer.chunkQueueManager.capacities.download.itemLimit;
      const wanted = fetchesFor(viewer);
      if (limit.value !== wanted) limit.value = wanted;
    } catch (error) {
      console.warn("the number of chunks fetched at once could not be set", error);
    }
  };
  fetches();
  // A store's chunk sources are made as its copies are first drawn: looked for again
  // twice a second, which is before much of a new copy can have been asked for.
  setInterval(fetches, 500);
  // Once a second the engine gathers figures on every chunk source for its screenshot
  // dialog. Only the engine's own interface has that dialog. With 200 tiles the gathering
  // held the picture up for 40 to 85 ms each time: a hitch once a second while moving.
  if (!native) {
    try {
      viewer.screenshotManager.throttledSendStatistics = Object.assign(() => {}, { cancel() {} });
    } catch (error) {
      console.warn("the engine's once-a-second statistics could not be switched off", error);
    }
  }
}

// -- the camera, by axis name --------------------------------------------------

function describePoint(viewer, coordinates) {
  const space = globalSpace(viewer);
  return {
    names: Array.from(space?.names ?? []),
    scales: Array.from(space?.scales ?? []),
    units: Array.from(space?.units ?? []),
    position: Array.from(coordinates ?? []),
  };
}

function reportView(viewer) {
  const { position, zoomFactor } = viewer.navigationState;
  post("/api/view", {
    ...describePoint(viewer, position.value),
    crossSectionScale: zoomFactor.value,
    layout: layoutOf(viewer),
  });
}

function bindReports(viewer) {
  let pending = null;
  viewer.navigationState.changed.add(() => {
    clearTimeout(pending);
    pending = setTimeout(() => reportView(viewer), REPORT_MS);
  });
  // A double-click names a point: the host may drive its stage there.
  const { sliceView, perspectiveView } = viewer.inputEventBindings;
  sliceView.set("at:dblclick0", "mesospim-pick");
  perspectiveView.set("at:dblclick0", "mesospim-pick");
  registerActionListener(document.getElementById("engine"), "mesospim-pick", () => {
    const mouse = viewer.mouseState;
    if (!mouse.active) return;
    post("/api/pick", describePoint(viewer, mouse.position));
  });
}

function settled(viewer) {
  const space = globalSpace(viewer);
  if (!space?.rank) return false;
  return viewer.layerManager.managedLayers.every((managed) =>
    (managed.layer?.dataSources ?? []).every((source) => source.loadState !== undefined),
  );
}

async function whenSettled(viewer) {
  const until = Date.now() + SETTLE_LIMIT_MS;
  while (!settled(viewer) && Date.now() < until) await sleep(SETTLE_MS);
  return settled(viewer);
}

// The space the picture is drawn in, as Python gives it: x, y, z at the finest
// voxel size shown. Set before the first source loads, so that a step along z
// is one plane of the finest stack whichever source arrives first.
function setDimensions(viewer, dimensions) {
  const wanted = Object.entries(dimensions ?? {});
  if (wanted.length === 0) return;
  const space = viewer.coordinateSpace.value;
  const held = new Map((space?.names ?? []).map((name, i) => [name, space.scales[i]]));
  const differs = wanted.some(([name, [scale]]) => {
    const now = held.get(name);
    return now === undefined || Math.abs(now - scale) > 1e-9 * Math.max(Math.abs(now), Math.abs(scale));
  });
  if (!differs) return;
  // Where the view is, kept in micrometres across the change of voxel size.
  const { position } = viewer.navigationState;
  const names = Array.from(space?.names ?? []);
  const at = Object.fromEntries(names.map((name, i) => [name, position.value[i] * space.scales[i]]));
  viewer.coordinateSpace.restoreState(dimensions);
  const next = viewer.coordinateSpace.value;
  if (next?.rank && names.length) {
    const moved = Float32Array.from(position.value);
    next.names.forEach((name, i) => {
      if (at[name] !== undefined && next.scales[i]) moved[i] = at[name] / next.scales[i];
    });
    position.value = moved;
  }
}

const acquisitionsOf = (layers) => new Set(layers.map((layer) => layer._acquisition));

// -- keeping up with Python ----------------------------------------------------

function applyScene(viewer, answer, seen, aids) {
  const state = answer.state ?? {};
  viewer.panel?.setUi(answer.ui ?? {});
  viewer.panel?.setAcquisitions(answer.acquisitions ?? []);
  viewer.panel?.setNotice(answer.notice);
  // The layout is Python's to set, not to hold: it is taken when Python changes
  // it, and otherwise the 2D/3D switch is the operator's.
  if (state.layout && state.layout !== seen.layout) {
    if (layoutOf(viewer) !== state.layout) setLayout(viewer, state.layout);
    seen.layout = state.layout;
  }
  // The operator, or the microscope, has changed the mode (Preview, Acquiring, Saved):
  // another set of acquisitions is drawn, but the view stays where it is. Where it is
  // is noted now, in micrometres, while the old picture's axes are still there. (Python
  // says the new mode before it changes the picture.) The note is used once the
  // acquisitions that were on the picture have gone and others are up. If the picture
  // is not replaced after all, because the run that has just ended simply stays on
  // screen, the note runs out.
  const mode = answer.ui?.modes?.mode ?? null;
  if (mode !== null && seen.mode !== null && mode !== seen.mode) {
    const noted = rememberView(viewer);
    if (noted !== null) seen.keep = { ...noted, had: new Set(seen.shown), until: performance.now() + KEEP_VIEW_MS };
  }
  if (mode !== null) seen.mode = mode;
  fitToExplored(viewer, seen);
  // A run that goes on while another mode is on screen comes back as it was left:
  // followed, or where the operator had put the view.
  if (answer.ui?.modes?.microscope === "acquiring" && mode !== "acquiring") pauseFollowing();
  else if (answer.ui?.modes?.microscope !== "acquiring") forgetFollowingPause();
  framing.busy += 1;
  applyLayers(viewer, state.layers ?? [], (left) => {
    // With no picture left, the box and outlines go too: whatever comes next brings
    // axes of its own, and they are drawn again against those.
    if (left === 0) aids.drop();
    if (left === 0 && (state.layers ?? []).length > 0 && !seen.keep) {
      // Nothing of the old picture stays: the engine's space is empty now, and
      // the new picture gets a fresh one, with the view in its middle and
      // framing everything. (Left alone, the engine would keep the old
      // position against the new picture's axes.)
      viewer.navigationState.position.reset();
      seen.fresh = true;
    }
    setDimensions(viewer, state.dimensions);
  });
  aids.sync();
  const camera = answer.cameraVersion !== seen.cameraVersion ? answer.camera ?? {} : null;
  seen.cameraVersion = answer.cameraVersion;
  // A fit Python asked for is kept until it can be done: the sources it is
  // meant for may arrive with a later scene.
  if (camera?.fit) seen.fit = true;
  // A fit Python asks for (a new run begins) wins over a view kept across a mode change.
  if (camera?.fit || camera?.position) seen.keep = null;
  const acquisitions = acquisitionsOf(state.layers ?? []);
  const opened = [...acquisitions].some((name) => !seen.shown.has(name));
  seen.shown = acquisitions;
  // Axes are named, and the engine can only find a name once a source has
  // said what its axes are: so this waits for the sources, then chooses the
  // axes on screen, and only then moves or fits the camera. A view still
  // framing the picture is fitted again, to take in what has just landed.
  const turn = ++seen.turn;
  whenSettled(viewer).then(() => {
    try {
      if (state.displayDimensions) {
        viewer.navigationState.pose.displayDimensions.restoreState(state.displayDimensions);
      }
      if (opened) toFirstTimePoint(viewer);
      if (camera?.position) moveTo(viewer, camera.position);
      if (turn !== seen.turn) return; // a later scene is on its way: it does the framing
      // Replaced: other acquisitions are up, and none of those that were.
      const replaced = seen.keep && acquisitions.size > 0 && ![...acquisitions].some((name) => seen.keep.had.has(name));
      if (seen.keep && !replaced && performance.now() > seen.keep.until) seen.keep = null;
      if (replaced) {
        // The picture of the new mode is up: the view goes back to where it was, and is
        // the operator's from here on. Fit is offered, as after any move of theirs.
        if (restoreView(viewer, seen.keep)) {
          seen.keep = null;
          seen.fresh = false;
        }
      } else if (seen.fit || seen.fresh || (!camera?.position && framing.value)) {
        if (fitEverything(viewer)) {
          seen.fit = false;
          seen.fresh = false;
        }
      }
      if (following.value) goToNewest(viewer);
    } finally {
      framing.busy -= 1;
    }
  });
}

/**
 * In Preview, Fit frames what has been explored, which is the box Python draws around
 * the whole: the store of a preview says it is larger than what was written into it.
 * A view that still frames everything is fitted again when that box grows. In the
 * other modes Fit frames everything shown, as the engine measures it.
 */
function fitToExplored(viewer, seen) {
  const box = seen.mode === "preview" ? seen.box : null;
  const text = JSON.stringify(box);
  if (text === seen.fitted) return;
  seen.fitted = text;
  setFitBox(box);
  if (box !== null && framing.value && framing.busy === 0) fitEverything(viewer);
}

/** The page fell behind the log of events, so it does not know which files landed or
 * were written again meanwhile. It reads again whatever it found missing, and of a
 * preview, whose blocks are written again and again, every block. */
function catchUp(viewer) {
  landedAnywhere(viewer);
  changedIn(viewer, "running/preview-");
}

async function follow(viewer, first, aids) {
  const held = { version: -1, sequence: -1, follow: -1, stage: 0 };
  const seen = {
    cameraVersion: first?.cameraVersion ?? 0, shown: new Set(), turn: 0, layout: null, fit: false, fresh: false,
    mode: null, // the mode the window was last said to be in
    box: null, // the box Python last drew around the whole, in micrometres
    fitted: "", // ...and the one Fit last framed in Preview, as text, to tell a change
    keep: null, // the view to go back to once the picture of a new mode is up
  };
  let answer = first;
  for (;;) {
    if (answer) {
      if (answer.state && answer.version !== held.version) applyScene(viewer, answer, seen, aids);
      held.version = answer.version;
      // A page that fell behind the log of events reads again whatever it found missing.
      if (answer.resync) catchUp(viewer);
      for (const event of answer.events ?? []) {
        if (event.type === "landed") landed(viewer, event.store, event.files);
        else if (event.type === "changed") changed(viewer, event.store, event.files);
      }
      held.sequence = answer.sequence ?? held.sequence;
      const count = answer.follow?.count ?? 0;
      if (count !== held.follow) {
        held.follow = count;
        setNewest(viewer, answer.follow);
        // With it, how far the run has got: the panel says it in words.
        viewer.panel?.setProgress?.(answer.follow?.progress ?? null);
      }
      // Where the microscope's camera looks, beside the scene: drawn on the maps. With
      // it come the box and outlines drawn in the picture: by the engine in the
      // volume view (aids.js), and over the flat view by the panel (tilemap.js).
      if (answer.stage && answer.stage.count !== held.stage) {
        held.stage = answer.stage.count;
        viewer.panel?.setStage?.(answer.stage);
        aids.set(answer.stage.aids ?? null);
        seen.box = answer.stage.aids?.box ?? null;
        fitToExplored(viewer, seen);
      }
    }
    try {
      answer = await fetchState(held, POLL_WAIT_S);
    } catch {
      answer = null;
      await sleep(RETRY_MS);
    }
  }
}

async function main() {
  let first = null;
  try {
    first = await fetchState({ version: -1, sequence: -1, follow: -1, stage: 0 }, 0);
  } catch {
    // Python is not answering yet; the loop below keeps asking.
  }
  const ui = readUi(first);
  const viewer = buildViewer(ui);
  const contrast = watchContrast(viewer);
  if (ui.chrome === "simple") {
    Object.assign(KEEP_CLEAR, { top: 48, bottom: 56 });
    viewer.panel = mountPanel(viewer, {
      fit: () => fitEverything(viewer),
      follow: () => followAgain(viewer),
      framing,
      following,
      acquiring,
      post,
      contrast: { ...contrast, isAuto, setAuto: (name, on) => setAuto(viewer, name, on), moved: (name) => operatorMoved(viewer, name) },
    });
  }
  bindReports(viewer);
  const aids = orientationAids(viewer);
  watchOperator(viewer);
  watchRetiring(viewer);
  watchOverviews(viewer);
  // The moment the picture gets a time axis, the view goes to the first time point.
  // Left to itself the engine starts in the middle of an axis it does not draw, and
  // loads a screenful of that time point before anything moves it. A store is said to
  // have room for more time points than it holds, so the middle may not even exist.
  {
    const { position } = viewer.navigationState;
    let timed = false;
    position.coordinateSpace.changed.add(() => {
      const space = position.coordinateSpace.value;
      const axis = space?.names?.indexOf("t") ?? -1;
      const now = axis !== -1 && Number.isFinite(space.bounds.lowerBounds[axis]);
      if (now && !timed) toFirstTimePoint(viewer);
      timed = now;
    });
  }
  // A window made larger or smaller, or a panel folded away, changes the room the
  // picture has. While the view is still framing everything it is fitted again, so the
  // picture is not left cropped or small with the Fit button hidden. A view the
  // operator has moved is theirs and is left alone.
  let refit = null;
  window.addEventListener("resize", () => {
    clearTimeout(refit);
    refit = setTimeout(() => {
      if (framing.value && framing.busy === 0) fitEverything(viewer);
    }, 150);
  });
  // For the tests, and for a look from the browser's console.
  window.mesospim = {
    overviewRules,
    timePoints,
    framing,
    following,
    acquiring,
    isAuto,
    autoStep,
    setAuto: (name, on) => setAuto(viewer, name, on),
    fit: () => fitEverything(viewer),
    follow: () => followAgain(viewer),
    layout: () => layoutOf(viewer),
    catchUp: () => catchUp(viewer),
  };
  await follow(viewer, first, aids);
}

main();
