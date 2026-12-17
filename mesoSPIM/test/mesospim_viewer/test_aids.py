"""The orientation aids: a box and outlines drawn in the picture.

A volume on a black ground gives the eye little to hold on to, so the viewer
draws a thin box around everything shown, the outline of every tile on the floor
of that box, and a blue outline around the newest plane of a run. Python works
out where they lie (``Library``) and hands them to the page beside the scene
(``Viewer.aids``). The page draws them with the engine in the volume view, where
they turn and zoom with the data, and as flat outlines over the 2D view, where a
tile that is still to be acquired can be dashed.

The first tests are Python only. The last ones open the built page in a headless
Chromium and are skipped without one.
"""

from __future__ import annotations

import threading
import time

import pytest

from mesoSPIM.src.mesospim_viewer import Stack
from mesoSPIM.src.mesospim_viewer.server import Scene
from mesoSPIM.src.mesospim_viewer.watch import PLANES_PER_S

from .test_panel import _in_3d, _opened, _point_at, slow_without_a_graphics_card
from .tools import offered, until

PLANE_S = 1.0 / PLANES_PER_S


def aids(view) -> dict | None:
    """The aids the page was last told to draw."""
    return view._server.scene.stage["aids"]


def a_stack(tile: int = 0, channel: str = "488", **about) -> Stack:
    """One stack of a run of two tiles that lie side by side, 20 planes of 64 x 64 each.
    The microscope says where both tiles lie with every stack (``places``)."""
    places = tuple(
        (f"Tile {number + 1}", (number * 60.0, number * 60.0 + 64.0, 0.0, 64.0, 0.0, 100.0)) for number in range(2)
    )
    described = dict(
        acquisition="run", channel=channel, channels=("488",), planes=20, frame=(64, 64),
        voxel_um=(5.0, 1.0, 1.0), origin_um=(0.0, 0.0, tile * 60.0), tile=f"Tile {tile + 1}", tiles=2, places=places,
    )
    return Stack(**{**described, **about})


def feed(library, planes) -> None:
    import numpy as np

    for plane in planes:
        library.clock.tick(PLANE_S)
        library.add_plane(plane, np.full((64, 64), 700, np.uint16))


# -- from Python to the page ------------------------------------------------------------------


def test_the_aids_reach_the_page_beside_the_scene():
    scene = Scene()
    assert scene.wait_past(-1, 0, stage=0).get("stage") is None, "nothing to draw yet"
    woke = []
    waiting = threading.Thread(target=lambda: woke.append(scene.wait_past(0, 5, stage=0)))
    waiting.start()
    time.sleep(0.05)
    version = scene.version
    box = {"x": [0.0, 10.0], "y": [0.0, 20.0], "z": [0.0, 30.0]}
    scene.set_aids({"box": box})
    waiting.join(5)
    (answer,) = woke
    assert answer["stage"]["aids"] == {"box": box} and answer["stage"]["count"] == 1
    assert scene.version == version and "state" not in answer, "the scene is not sent again for it"
    scene.set_aids({"box": box})
    assert scene.stage["count"] == 1, "the same aids again are nothing new"
    scene.move_stage({"x": [0.0, 1.0], "y": [2.0, 3.0]})
    assert scene.stage["aids"] == {"box": box}, "the camera moving leaves them as they are"
    scene.set_aids(None)
    assert scene.stage["aids"] is None and scene.stage["count"] == 3


def test_the_viewer_hands_the_aids_over_as_plain_numbers(viewers):
    view = viewers()
    view.aids({
        "box": {"x": (0, 124), "y": (0, 64), "z": (0, 100)},
        "tiles": [
            {"x": (0, 64), "y": (0, 64), "state": "saved"},
            {"x": (60, 124), "y": (0, 64), "state": "acquiring"},
            {"x": (120, 184), "y": (0, 64)},
            {"state": "planned"},
        ],
        "newest": {"x": (60, 124), "y": (0, 64), "z": 35},
    })
    assert aids(view) == {
        "box": {"x": [0.0, 124.0], "y": [0.0, 64.0], "z": [0.0, 100.0]},
        "tiles": [
            {"x": [0.0, 64.0], "y": [0.0, 64.0], "state": "saved"},
            {"x": [60.0, 124.0], "y": [0.0, 64.0], "state": "acquiring"},
            {"x": [120.0, 184.0], "y": [0.0, 64.0], "state": "saved"},
        ],
        "newest": {"x": [60.0, 124.0], "y": [0.0, 64.0], "z": 35.0},
    }, "a tile that says no state is a saved one, and one without a place is left out"
    view.aids({"box": {"x": (0, 1), "y": (0, 1)}, "tiles": []})
    assert aids(view) is None, "a box without a depth cannot be drawn, and nothing else was given"
    view.aids({"tiles": [{"x": (0, 1), "y": (0, 1)}]})
    view.aids(None)
    assert aids(view) is None


def test_the_cameras_place_may_say_how_deep_it_looks(viewers):
    view = viewers()
    view.stage({"x": (1, 2), "y": (3, 4), "z": 250})
    assert view._server.scene.stage["fov"] == {"x": [1.0, 2.0], "y": [3.0, 4.0], "z": 250.0}
    view.stage({"x": (1, 2), "y": (3, 4)})
    assert view._server.scene.stage["fov"] == {"x": [1.0, 2.0], "y": [3.0, 4.0]}, "and may leave it out"


# -- what the library works out ---------------------------------------------------------------


def test_a_run_is_outlined_tile_by_tile_as_it_is_acquired(library):
    view = library.viewer
    assert aids(view) is None, "nothing is shown, so nothing is outlined"
    library.begin_stack(a_stack(tile=0))
    feed(library, range(4))
    assert aids(view) == {
        "box": {"x": [0.0, 124.0], "y": [0.0, 64.0], "z": [0.0, 100.0]},
        "tiles": [
            {"x": [0.0, 64.0], "y": [0.0, 64.0], "state": "acquiring"},
            {"x": [60.0, 124.0], "y": [0.0, 64.0], "state": "planned"},
        ],
        "newest": {"x": [0.0, 64.0], "y": [0.0, 64.0], "z": 15.0},
    }, "the box takes in the tile that is still to come; the newest plane is the fourth, 5 um apart"
    feed(library, range(4, 12))
    assert aids(view)["newest"]["z"] == 55.0, "the outline of the newest plane goes down with the planes"
    feed(library, range(12, 20))
    library.end_stack()
    library.begin_stack(a_stack(tile=1))
    feed(library, range(2))
    assert [tile["state"] for tile in aids(view)["tiles"]] == ["saved", "acquiring"]
    assert aids(view)["newest"] == {"x": [60.0, 124.0], "y": [0.0, 64.0], "z": 5.0}, "it is on the second tile now"
    feed(library, range(2, 20))
    library.end_stack()
    library.end_run()
    assert aids(view) == {
        "box": {"x": [0.0, 124.0], "y": [0.0, 64.0], "z": [0.0, 100.0]},
        "tiles": [
            {"x": [0.0, 64.0], "y": [0.0, 64.0], "state": "saved"},
            {"x": [60.0, 124.0], "y": [0.0, 64.0], "state": "saved"},
        ],
    }, "the run is over: every tile is saved, and no plane is the newest any more"


def test_a_tile_that_has_only_some_of_its_channels_is_still_to_come(library):
    """An acquisition list may go laser by laser. A tile that has its first channel only
    is outlined as planned: the microscope comes back to it."""
    library.begin_stack(a_stack(tile=0, channels=("488", "561")))
    feed(library, range(20))
    library.end_stack()
    library.begin_stack(a_stack(tile=1, channels=("488", "561")))
    feed(library, range(2))
    assert [position["state"] for position in offered(library.viewer)["run"]["positions"]] == ["part", "now"]
    assert [tile["state"] for tile in aids(library.viewer)["tiles"]] == ["planned", "acquiring"]


def test_an_acquisition_taken_off_the_picture_is_not_outlined(library):
    view = library.viewer
    library.begin_stack(a_stack(tile=0))
    feed(library, range(4))
    assert aids(view) is not None
    library.show("run", False)
    feed(library, range(4, 6))
    assert aids(view) is None, "hidden: neither its tiles nor its newest plane"
    library.show("run", True)
    feed(library, range(6, 8))
    assert aids(view)["newest"]["z"] == 35.0 and len(aids(view)["tiles"]) == 2


def test_the_acquisition_table_alone_is_not_outlined(library):
    """The table holds no data and is never shown in the picture. Its tiles are drawn on
    the map of the list, not in the picture."""
    library.plan([("Tile 1", (0.0, 64.0, 0.0, 64.0, 0.0, 100.0))], channels=["488"])
    assert offered(library.viewer) and aids(library.viewer) is None


def test_an_acquisition_on_disk_is_outlined_as_saved(library, tiles):
    library.open(tiles[0].parent)
    view = library.viewer
    drawn = until(lambda: aids(view), lambda seen: seen is not None and len(seen["tiles"]) == 4)
    assert {tile["state"] for tile in drawn["tiles"]} == {"saved"} and "newest" not in drawn
    for axis in ("x", "y"):
        assert drawn["box"][axis][0] == min(tile[axis][0] for tile in drawn["tiles"])
        assert drawn["box"][axis][1] == max(tile[axis][1] for tile in drawn["tiles"])
    assert drawn["box"]["z"][1] > drawn["box"]["z"][0]


# -- in the page --------------------------------------------------------------------------------

# The engine's layer for the aids: whether there is one, its lines by colour, and where its box lies.
LAYER = """() => {
  const managed = window.viewer.layerManager.getLayerByName('mesospim-aids');
  if (!managed) return null;
  const drawn = managed.layer.localAnnotations.toJSON();
  const colours = {};
  for (const one of drawn.filter((one) => one.type === 'line')) colours[one.props[0]] = (colours[one.props[0]] ?? 0) + 1;
  const box = drawn.find((one) => one.id === 'box');
  const newest = drawn.filter((one) => one.id.startsWith('newest-'));
  managed.layer.mesospimMark = managed.layer.mesospimMark ?? Math.random();
  return { colours, box: box ? [Array.from(box.pointA), Array.from(box.pointB)] : null,
    depths: [...new Set(drawn.filter((one) => one.type === 'line').map((one) => one.pointA[2]))].sort((a, b) => a - b),
    newest: newest.length, visible: managed.visible, mark: managed.layer.mesospimMark,
    last: window.viewer.layerManager.managedLayers.map((m) => m.name).pop() };
}"""
# The flat outlines over the 2D view: of each one drawn, its kind, where it is and how its line is drawn.
FLAT = """() => {
  const all = document.querySelector('.aid-outlines');
  if (!all || all.hidden) return [];
  return [...all.querySelectorAll('.aid-outline')].filter((node) => !node.hidden).map((node) => {
    const r = node.getBoundingClientRect();
    return { kind: node.className.replace('aid-outline ', ''), left: r.left, right: r.right, top: r.top, bottom: r.bottom,
      line: getComputedStyle(node).borderTopStyle };
  });
}"""
PANEL = "() => [...document.querySelectorAll('.mesospim-panel .channel')].length"
PICTURE_LAYERS = "() => window.viewer.layerManager.managedLayers.filter(m => m.layer.type === 'image').map(m => m.name)"

# Two tiles side by side, as the ``stacks`` fixture writes them: 160 um wide, 144 um apart.
RUN = {
    "box": {"x": [0, 304], "y": [0, 160], "z": [0, 80]},
    "tiles": [
        {"x": [0, 160], "y": [0, 160], "state": "saved"},
        {"x": [144, 304], "y": [0, 160], "state": "acquiring"},
        {"x": [288, 448], "y": [0, 160], "state": "planned"},
    ],
    "newest": {"x": [144, 304], "y": [0, 160], "z": 35},
}


def _frame(page) -> None:
    """Let the page draw a frame: a headless browser draws none while nobody looks."""
    page.evaluate("() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")


def test_the_flat_view_outlines_the_tiles_over_the_picture(pages, viewers, stacks):
    view = viewers(ui="simple")
    for stack in stacks:
        view.add(stack, layer="run")
    page, errors = _opened(pages, view, layers=2)
    channels = page.evaluate(PANEL)
    _frame(page)
    assert page.evaluate(FLAT) == [] and page.evaluate(LAYER) is None, "nothing to outline yet"
    view.aids(RUN)
    drawn = until(lambda: (_frame(page), page.evaluate(FLAT))[1], lambda seen: len(seen) == 4)
    assert [one["kind"] for one in drawn] == ["whole", "planned", "saved", "acquiring"], (
        "the tile being acquired is drawn last, on top of the edges it shares"
    )
    lines = {one["kind"]: one["line"] for one in drawn}
    assert lines == {"whole": "solid", "planned": "dashed", "saved": "solid", "acquiring": "solid"}
    # Each outline lies where its tile does: the one being acquired from x = 144 um to x = 304 um.
    x_144, y_0 = _point_at(page, 144, 0)
    x_304, y_160 = _point_at(page, 304, 160)
    now = next(one for one in drawn if one["kind"] == "acquiring")
    assert now["left"] == pytest.approx(x_144, abs=2) and now["right"] == pytest.approx(x_304, abs=2)
    assert now["top"] == pytest.approx(y_0, abs=2) and now["bottom"] == pytest.approx(y_160, abs=2)
    assert page.evaluate(LAYER) is None, "the flat view has no layer of the engine for them"
    assert page.evaluate(PANEL) == channels, "and nothing changes in the side panel"
    # They follow the picture when it is zoomed.
    page.mouse.wheel(0, -300)
    page.keyboard.down("Control")
    page.mouse.wheel(0, -300)
    page.keyboard.up("Control")
    moved = until(lambda: (_frame(page), page.evaluate(FLAT))[1], lambda seen: seen and seen[-1]["left"] != now["left"], 5)
    x_144, _ = _point_at(page, 144, 0)
    _frame(page)
    again = next(one for one in page.evaluate(FLAT) if one["kind"] == "acquiring")
    assert again["left"] == pytest.approx(x_144, abs=2), f"the outline moved with the picture ({moved})"
    view.aids(None)
    assert until(lambda: (_frame(page), page.evaluate(FLAT))[1], lambda seen: seen == []) == []
    assert not errors, errors


@slow_without_a_graphics_card
def test_the_volume_view_draws_the_box_and_outlines_with_the_data(pages, viewers, stacks):
    view = viewers(ui="simple")
    for stack in stacks:
        view.add(stack, layer="run")
    page, errors = _opened(pages, view, layers=2)
    channels = page.evaluate(PANEL)
    view.aids(RUN)
    time.sleep(0.5)
    assert page.evaluate(LAYER) is None, "in the flat view the engine draws none"
    _in_3d(page)
    layer = until(lambda: page.evaluate(LAYER), lambda seen: seen is not None)
    assert layer["box"] == [[0, 0, 0], [304, 160, 80]]
    assert layer["colours"] == {"#4a525c": 4, "#c9d1d9": 4, "#2f81f7": 4, "#58a6ff": 4}, (
        "four edges each: the planned tile dim, the saved one light, the one being acquired blue, and the newest plane"
    )
    assert layer["depths"] == [35, 80], "the tiles on the floor of the box, the newest plane at its own depth"
    assert layer["last"] == "mesospim-aids" and layer["visible"] is True
    assert page.evaluate(PICTURE_LAYERS) == ["run · 488", "run · 561"] and page.evaluate(PANEL) == channels, (
        "the picture's own layers and the side panel are as they were"
    )
    assert page.evaluate(FLAT) == [], "and the flat outlines are away"

    # A plane arrives and the next tile begins: the lines move, in the same layer.
    view.aids({**RUN, "newest": {"x": [144, 304], "y": [0, 160], "z": 40},
               "tiles": [{**tile, "state": "saved"} for tile in RUN["tiles"][:2]] + [{**RUN["tiles"][2], "state": "acquiring"}]})
    moved = until(lambda: page.evaluate(LAYER), lambda seen: seen["depths"] == [40, 80])
    assert moved["colours"] == {"#c9d1d9": 8, "#2f81f7": 4, "#58a6ff": 4}
    assert moved["mark"] == layer["mark"], "the layer was changed in place, not made anew"

    # A scene from Python that changes the picture's layers leaves the aids alone.
    view.set_visible("run", False)
    view.set_visible("run", True)
    time.sleep(0.5)
    assert page.evaluate(LAYER)["mark"] == layer["mark"]

    page.click('.view button[data-layout="xy"]')
    assert until(lambda: page.evaluate(LAYER), lambda seen: seen is None) is None, "back in 2D the layer goes"
    assert len(until(lambda: (_frame(page), page.evaluate(FLAT))[1], lambda seen: len(seen) == 4)) == 4
    assert not errors, errors


@slow_without_a_graphics_card
def test_the_aids_go_with_the_picture_and_come_back_with_the_next(pages, viewers, stacks):
    """With nothing left to show there is nothing to outline; the next picture brings axes
    of its own, and the aids are drawn against those."""
    view = viewers(ui="simple")
    view.add(stacks[0], layer="first")
    page, errors = _opened(pages, view, layers=2)
    view.aids(RUN)
    _in_3d(page)
    assert until(lambda: page.evaluate(LAYER), lambda seen: seen is not None)["box"] is not None
    view.remove("first")
    assert until(lambda: page.evaluate(LAYER), lambda seen: seen is None, 10) is None
    assert page.evaluate("() => window.viewer.layerManager.managedLayers.length") == 0
    view.add(stacks[1], layer="second")
    back = until(lambda: page.evaluate(LAYER), lambda seen: seen is not None, 20)
    assert back is not None and back["last"] == "mesospim-aids"
    assert page.evaluate(PICTURE_LAYERS) == ["second · 488", "second · 561"]
    assert not errors, errors
