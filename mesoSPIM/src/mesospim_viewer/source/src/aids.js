/**
 * The orientation aids of the volume view: a box and outlines drawn in the
 * picture, in the same space as the data, so that they turn and zoom with it.
 *
 * A volume on a black ground gives the eye little to hold on to. Three things
 * are drawn to say where one is:
 *
 * - a thin box around the whole of what is shown;
 * - the outline of every tile on the floor of that box (its deepest plane):
 *   dim for a tile that is still to be acquired, blue for the one the
 *   microscope is working on, light grey for one that is saved;
 * - a blue outline around the newest plane of a run, at its own depth.
 *
 * Python works out where they lie and sends them beside the scene, in
 * micrometres (`Viewer.aids`). Here they are kept in one annotation layer of
 * the engine. That layer is made once and then only its lines are changed: a
 * tile that begins, or a plane that arrives, moves a few lines and loads
 * nothing of the picture again.
 *
 * The layer exists only in the volume view (3D). In the flat view (2D) the
 * same aids are drawn over the picture by tilemap.js, which can draw dashes;
 * the engine cannot. It also exists only while there is a picture: the engine
 * takes its axes from the first layer it is given, and those must be the
 * image's.
 *
 * It is not one of Python's layers. layers.js leaves it alone, and the panel
 * lists image layers only, so nothing in the side panel changes.
 */
import { annotationPropertyTypeHandlers, AnnotationType } from "neuroglancer/unstable/annotation/index.js";
import { deleteLayer, makeLayer } from "neuroglancer/unstable/layer/index.js";
import { globalSpace, layoutOf } from "./camera.js";

/** The name of the engine layer the aids are drawn in. */
export const AIDS_LAYER = "mesospim-aids";

/** Whether a layer of the engine is the aids' own, and so not one of Python's. */
export const isAids = (managed) => managed?.name === AIDS_LAYER;

// The colours and widths (in pixels) of the lines. The engine cannot draw dashes,
// so a planned tile is told from a saved one by being dimmer.
const LINES = {
  box: ["#6e7681", 1],
  planned: ["#4a525c", 1],
  saved: ["#c9d1d9", 1],
  acquiring: ["#2f81f7", 2],
  newest: ["#58a6ff", 2],
};
// Drawn in this order, so that where two tiles share an edge the more telling line is on top.
const ORDER = ["planned", "saved", "acquiring"];

// How the engine draws them: each line in its own colour and width, without the
// round markers it puts on the ends of a line, and the box as edges only.
const SHADER = `void main() {
  setColor(prop_color());
  setLineWidth(prop_width());
  setEndpointMarkerSize(0.0);
  setEndpointMarkerBorderWidth(0.0);
  setBoundingBoxBorderWidth(prop_width());
  setBoundingBoxFillColor(vec4(0.0));
}
`;

const isSpan = (span) => Array.isArray(span) && span.length === 2 && span.every(Number.isFinite) && span[1] >= span[0];

/** The four edges of a rectangle that lies flat at one depth, as lines. */
function rectangle(id, x, y, z, kind) {
  const corners = [[x[0], y[0]], [x[1], y[0]], [x[1], y[1]], [x[0], y[1]]];
  return corners.map((corner, at) => ({
    type: "line",
    id: `${id}-${at}`,
    pointA: [...corner, z],
    pointB: [...corners[(at + 1) % 4], z],
    props: LINES[kind],
  }));
}

/** The aids as the engine's annotations, in micrometres along x, y and z. */
export function annotationsOf(aids) {
  const found = [];
  const box = aids?.box;
  const boxed = box && isSpan(box.x) && isSpan(box.y) && isSpan(box.z);
  if (boxed) {
    found.push({
      type: "axis_aligned_bounding_box",
      id: "box",
      pointA: [box.x[0], box.y[0], box.z[0]],
      pointB: [box.x[1], box.y[1], box.z[1]],
      props: LINES.box,
    });
  }
  // The floor: the deepest plane of the box, which is the far side seen from the top.
  const floor = boxed ? box.z[1] : null;
  const tiles = (aids?.tiles ?? []).filter((tile) => isSpan(tile.x) && isSpan(tile.y));
  if (floor !== null) {
    for (const state of ORDER) {
      tiles.forEach((tile, at) => {
        if ((ORDER.includes(tile.state) ? tile.state : "saved") !== state) return;
        found.push(...rectangle(`tile-${at}`, tile.x, tile.y, floor, state));
      });
    }
  }
  const newest = aids?.newest;
  if (newest && isSpan(newest.x) && isSpan(newest.y) && Number.isFinite(newest.z)) {
    found.push(...rectangle("newest", newest.x, newest.y, newest.z, "newest"));
  }
  return found;
}

/** One of those annotations as the engine holds it, for changing a single line of a
 * layer that exists. (Given as JSON, the engine reads all of a layer's lines again.) */
function held(one, source) {
  return {
    type: one.type === "line" ? AnnotationType.LINE : AnnotationType.AXIS_ALIGNED_BOUNDING_BOX,
    id: one.id,
    description: undefined,
    relatedSegments: source.relationships.map(() => []),
    pointA: Float32Array.from(one.pointA),
    pointB: Float32Array.from(one.pointB),
    properties: source.properties.map((spec, at) => annotationPropertyTypeHandlers[spec.type].deserializeJson(one.props[at])),
  };
}

function description(annotations) {
  const micrometre = [1e-6, "m"];
  return {
    type: "annotation",
    source: {
      url: "local://annotations",
      transform: { outputDimensions: { x: micrometre, y: micrometre, z: micrometre } },
    },
    annotationProperties: [
      { id: "color", type: "rgb", default: "#ffffff" },
      { id: "width", type: "float32", default: 1 },
    ],
    annotations,
    shader: SHADER,
    // The aids are there to be looked at: the pointer passes through them to the data.
    pick: false,
  };
}

/**
 * Keeps the aids' layer in step with what Python says and with the view.
 *
 * `set(aids)` takes what Python sent (or null). `sync()` is called whenever the
 * picture's layers may have changed. `drop()` takes the layer away, before the
 * engine is given a new picture with axes of its own.
 */
export function orientationAids(viewer) {
  let wanted = []; // the annotations to draw, as the engine reads them
  let drawn = new Map(); // ...and those the layer holds: each one's id and its text, to tell a change
  let busy = false; // making the layer changes the engine's axes, which calls back here

  const layer = () => viewer.layerManager.getLayerByName(AIDS_LAYER);
  const drop = () => {
    const managed = layer();
    if (managed) deleteLayer(managed);
    drawn = new Map();
  };
  /** Change the lines of the layer that differ from what is wanted, and no others. A
   * plane that arrives moves four lines of what may be a thousand: only those are touched. */
  const redraw = (source) => {
    const next = new Map(wanted.map((one) => [one.id, JSON.stringify(one)]));
    for (const id of drawn.keys()) {
      if (next.has(id)) continue;
      const reference = source.getReference(id);
      source.delete(reference);
      reference.dispose();
    }
    for (const one of wanted) {
      if (drawn.get(one.id) === next.get(one.id)) continue;
      const annotation = held(one, source);
      const reference = source.getReference(one.id);
      if (reference.value) source.update(reference, annotation);
      else source.add(annotation).dispose();
      reference.dispose();
    }
    drawn = next;
  };
  /** Whether a picture is up whose axes the aids can be drawn against. */
  const pictureIsUp = () => {
    if (!viewer.layerManager.managedLayers.some((managed) => !isAids(managed))) return false;
    const space = globalSpace(viewer);
    const x = space?.names?.indexOf("x") ?? -1;
    return x !== -1 && Number.isFinite(space.bounds.lowerBounds[x]);
  };
  const sync = () => {
    if (busy) return;
    busy = true;
    try {
      if (wanted.length === 0 || layoutOf(viewer) !== "3d" || !pictureIsUp()) {
        drop();
        return;
      }
      const managed = layer();
      if (!managed) {
        viewer.layerSpecification.add(makeLayer(viewer.layerSpecification, AIDS_LAYER, description(wanted)));
        drawn = new Map(wanted.map((one) => [one.id, JSON.stringify(one)]));
      } else if (managed.layer.localAnnotations) {
        redraw(managed.layer.localAnnotations);
      }
    } catch (error) {
      // The aids are a help, never a condition: without them the picture is as it was.
      console.warn("the box and outlines could not be drawn", error);
    } finally {
      busy = false;
    }
  };
  viewer.layout.changed.add(sync);
  // The picture's axes arrive with its first source: the aids are drawn from then on.
  viewer.navigationState.position.coordinateSpace.changed.add(sync);
  return {
    set(aids) {
      wanted = annotationsOf(aids);
      sync();
    },
    sync,
    drop,
  };
}
