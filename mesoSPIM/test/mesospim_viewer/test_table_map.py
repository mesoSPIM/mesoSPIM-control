"""The acquisition table on the Volume Viewer's map: the Tile Overview.

Before any run, the viewer lists "Acquisition table" first, with a map of the tiles
the table plans; the camera's field of view is drawn on the maps as it follows the
stage, and the rows selected in the table are marked. Here: what mesoSPIM-control
works out for that (``mesoSPIM_VolumeViewer``: ``table_plan``, ``field_of_view``,
``frame_shape_of``, ``TableMap``), what the library lists from it, and how the
server hands the field of view to the page. No microscope, no window.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt5", reason="mesoSPIM_VolumeViewer is part of the PyQt5 application")

from mesoSPIM.src.mesoSPIM_VolumeViewer import (  # noqa: E402
    TableMap,
    describe_stack,
    field_of_view,
    frame_shape_of,
    table_plan,
)
from mesoSPIM.src.mesospim_viewer.server import Scene  # noqa: E402
from mesoSPIM.src.mesospim_viewer.watch import TABLE  # noqa: E402

from .test_volumeviewer import AcquisitionList, a_core, a_row, two_tiles_two_lasers  # noqa: E402

FRAME = (2048, 2304)


def a_cfg(flipped=(False, False), binning="1x1") -> SimpleNamespace:
    return SimpleNamespace(
        pixelsize={"1x": 6.55, "2x": 3.26},
        camera_parameters={"x_pixels": 2048, "y_pixels": 2304, "binning": binning},
        ui_options={"flip_XYZFT_button_polarity": (*flipped, False, False, False)},
    )


def a_state(x=0.0, y=0.0, zoom="2x", binning="1x1", acq_list=None, state="idle", z=0.0) -> dict:
    return {
        "position": {"x_pos": x, "y_pos": y, "z_pos": z, "f_pos": 0.0, "theta_pos": 0.0},
        "zoom": zoom, "camera_binning": binning, "acq_list": acq_list, "state": state,
    }


# -- what mesoSPIM-control works out ---------------------------------------------------------


def test_a_frame_is_the_cameras_pixels_turned_by_ninety_degrees_and_binned():
    assert frame_shape_of(a_cfg(), a_state()) == (2048, 2304), "rows run along the camera's x"
    assert frame_shape_of(a_cfg(), a_state(binning="2x2")) == (1024, 1152)
    assert frame_shape_of(a_cfg(binning="4x4"), {}) == (512, 576), "without a state: the configuration's binning"


def test_the_planned_tiles_lie_exactly_where_the_runs_tiles_will():
    """The table's map and a run's map use one computation, so planned and acquired tiles line up."""
    for flipped in ((False, False), (True, True), (True, False)):
        core = a_core()
        core.cfg.ui_options = {"flip_XYZFT_button_polarity": (*flipped, False, False, False)}
        rows = AcquisitionList([a_row("b.ome.zarr", x=1500.0, y=-200.0), a_row("b.ome.zarr", x=0.0, y=300.0)])
        places, _ = table_plan(core, rows, FRAME)
        assert places == describe_stack(core, rows[0], rows, FRAME).places


def test_every_selected_row_marks_its_tile_once():
    rows = two_tiles_two_lasers()  # rows 0, 1: Tile 1; rows 2, 3: Tile 2
    assert table_plan(a_core(), rows, FRAME, [1])[1] == ("Tile 1",)
    assert table_plan(a_core(), rows, FRAME, [0, 1, 3])[1] == ("Tile 1", "Tile 2"), "not only the first row"
    assert table_plan(a_core(), rows, FRAME, [])[1] == ()
    assert table_plan(a_core(), rows, FRAME, [7, -1, None])[1] == (), "rows that are not there mark nothing"


def test_the_field_of_view_is_where_a_stack_started_here_would_lie():
    """The camera's box on the map: the stage position, as wide as a frame at the zoom set.
    With it comes the depth the camera looks at: where the first plane of that stack would lie."""
    for flipped in ((False, False), (True, True)):
        cfg = a_cfg(flipped)
        core = SimpleNamespace(cfg=cfg)
        rows = AcquisitionList([a_row("b.ome.zarr", x=1500.0, y=-200.0)])
        (_, (x0, x1, y0, y1, z0, _)), = table_plan(core, rows, FRAME)[0]
        fov = field_of_view(cfg, a_state(x=1500.0, y=-200.0, z=z0), FRAME)
        # ...and the stage position as the operator reads it, which a flipped axis does not change.
        assert fov == {"x": [x0, x1], "y": [y0, y1], "z": z0, "position": [1500.0, -200.0, z0]}, f"flipped {flipped}"
    assert field_of_view(a_cfg(), a_state(z=-320.5), FRAME)["z"] == -320.5
    no_depth = a_state()
    del no_depth["position"]["z_pos"]
    assert set(field_of_view(a_cfg(), no_depth, FRAME)) == {"x", "y"}, "a stage that does not say its depth"
    fov = field_of_view(a_cfg(), a_state(zoom="1x"), FRAME)
    assert fov["x"][1] == pytest.approx(2304 * 6.55) and fov["y"][1] == pytest.approx(2048 * 6.55)


def test_the_field_of_view_is_none_where_it_cannot_be_known():
    assert field_of_view(a_cfg(), a_state(zoom="40x"), FRAME) is None, "a zoom the configuration does not know"
    assert field_of_view(a_cfg(), {}, FRAME) is None


class Window:
    """The viewer's window as TableMap talks to it."""

    def __init__(self) -> None:
        self.told: list = []

    def isVisible(self) -> bool:  # noqa: N802 -- Qt's name
        return True

    def plan(self, places, selected, channels) -> None:
        self.told.append(("plan", places, selected, channels))

    def stage(self, fov) -> None:
        self.told.append(("stage", fov))


def a_main_window(window, rows, selected, **state):
    cfg = a_cfg()
    return SimpleNamespace(
        volume_viewer_window=window, cfg=cfg, core=SimpleNamespace(cfg=cfg),
        state=a_state(acq_list=rows, **state),
        acquisition_manager_window=SimpleNamespace(get_selected_rows=lambda: selected),
    )


def test_the_table_map_tells_the_window_the_table_the_selection_and_the_camera(qapp):
    rows = two_tiles_two_lasers()
    window = Window()
    # The selection model names a row once per selected cell.
    main = a_main_window(window, rows, [3, 3, 3, 0], x=1500.0)
    TableMap.update(SimpleNamespace(window=lambda: window, main_window=main, _running=False,
                                    timer=SimpleNamespace(setInterval=lambda ms: None)))
    (_, places, selected, channels), (_, fov) = window.told
    assert [name for name, _ in places] == ["Tile 1", "Tile 2"]
    assert selected == ("Tile 1", "Tile 2") and channels == ["488", "561"]
    assert fov["x"][0] == 1500.0 == dict(places)["Tile 2"][0], "the camera is over Tile 2"


def test_the_table_map_looks_seldom_while_a_run_goes_on(qapp):
    intervals = []
    window = Window()
    holder = SimpleNamespace(window=lambda: window, _running=False,
                             timer=SimpleNamespace(setInterval=intervals.append),
                             main_window=a_main_window(window, two_tiles_two_lasers(), None, state="run_acquisition_list"))
    TableMap.update(holder)
    holder.main_window.state["state"] = "idle"
    TableMap.update(holder)
    assert intervals == [5000, 500]


def test_with_no_viewer_open_the_table_map_does_nothing(qapp):
    holder = SimpleNamespace(window=lambda: None, main_window=None)
    TableMap.update(holder)  # does not touch the main window at all


@pytest.fixture
def qapp():
    from PyQt5 import QtWidgets

    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


# -- what the library lists ------------------------------------------------------------------


def offered(library) -> list[dict]:
    return library.viewer._server.scene.acquisitions


PLACES = (("Tile 1", (0, 100, 0, 80, 0, 50)), ("Tile 2", (90, 190, 0, 80, 0, 50)))


def test_the_acquisition_table_is_listed_first_before_any_run(library):
    library.plan(PLACES, ["Tile 2"], ["488"])
    table, *others = offered(library)
    assert table["name"] == TABLE and table["table"] is True
    assert table["removable"] is False and table["shown"] is False and table["live"] is False
    assert [one["name"] for one in table["positions"]] == ["Tile 1", "Tile 2"]
    assert table["positions"][0] == {"name": "Tile 1", "um": {"x": [0, 100], "y": [0, 80], "z": [0, 50]}}
    assert table["positions"][1]["selected"] is True
    assert table["channels"] == ["488"]


def test_a_dataset_opened_from_disk_hides_the_acquisition_table(library, tiles):
    """An opened dataset is not the microscope's: its tiles are not mixed with the table's,
    and its map has no FOV box. Taken off the list, the table comes back."""
    library.plan(PLACES, ["Tile 2"], ["488"])
    (name,) = library.open(tiles[0].parent)
    listed = offered(library)
    assert TABLE not in [one["name"] for one in listed]
    assert all(one.get("opened") is True for one in listed)
    library.remove(name)
    assert [one["name"] for one in offered(library)] == [TABLE]


def test_the_table_follows_the_table_as_it_changes(library):
    library.plan(PLACES, [])
    library.plan(PLACES[:1], ["Tile 1"])
    (table,) = offered(library)
    assert [one["name"] for one in table["positions"]] == ["Tile 1"] and table["positions"][0]["selected"]
    library.plan((), ())
    assert offered(library) == [], "an empty table is not listed"


def test_the_acquisition_table_cannot_be_shown_or_taken_off(library):
    library.plan(PLACES)
    library.show(TABLE, True)
    assert library.remove(TABLE) is False
    assert offered(library)[0]["shown"] is False and library.viewer.layers == []


def test_no_acquisition_is_named_like_the_table(library):

    library.plan(PLACES)
    library.begin_stack(_stack(TABLE))
    assert [one["name"] for one in offered(library)] == [f"{TABLE} (2)"], "Acquiring lists the run alone"
    library.end_run()
    names = [one["name"] for one in offered(library)]
    assert names[0] == TABLE and names.count(TABLE) == 1 and len(names) == 2


def _stack(acquisition: str):
    from mesoSPIM.src.mesospim_viewer import Stack

    return Stack(acquisition=acquisition, channel="488", channels=("488",), planes=4, frame=(8, 8),
                 voxel_um=(5.0, 1.0, 1.0), origin_um=(0.0, 0.0, 0.0), tile="Tile 1", tiles=1)


# -- the camera's place, beside the scene ------------------------------------------------------


def test_the_field_of_view_reaches_the_page_beside_the_scene():
    scene = Scene()
    assert "stage" not in scene.wait_past(-1, 0), "a page that does not ask for it is not sent it"
    assert "stage" not in scene.wait_past(-1, 0, stage=0), "nothing to draw yet"
    woke = []
    waiting = threading.Thread(target=lambda: woke.append(scene.wait_past(0, 5, stage=0)))
    waiting.start()
    time.sleep(0.05)
    version = scene.version
    scene.move_stage({"x": [0.0, 1.0], "y": [2.0, 3.0]})
    waiting.join(5)
    (answer,) = woke
    assert answer["stage"]["fov"] == {"x": [0.0, 1.0], "y": [2.0, 3.0]} and answer["stage"]["count"] == 1
    assert scene.version == version and "state" not in answer, "the scene is not sent again for it"
    scene.move_stage({"x": [0.0, 1.0], "y": [2.0, 3.0]})
    assert scene.stage["count"] == 1, "the same place again is nothing new"


def test_the_page_can_be_asked_to_unfold_the_table():
    scene = Scene()
    scene.unfold(TABLE)
    scene.unfold(TABLE)
    answer = scene.wait_past(-1, 0, stage=0)
    assert answer["stage"]["unfold"] == {"name": TABLE, "count": 2}, "every ask is a new one"


def test_the_viewer_hands_the_field_of_view_over(viewers):
    view = viewers()
    view.stage({"x": (1, 2), "y": (3, 4)})
    assert view._server.scene.stage["fov"] == {"x": [1.0, 2.0], "y": [3.0, 4.0]}
    view.stage(None)
    assert view._server.scene.stage["fov"] is None
