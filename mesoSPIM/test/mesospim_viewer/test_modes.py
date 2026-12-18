"""The three modes of the window: Preview, Acquiring and Saved.

The window is always in one of them, and the switch at the top of the panel
says which. Acquiring holds the run in progress and nothing else. Saved holds
what is on disk: the runs that are over and the datasets the operator opened.
(Preview, the picture built from the camera while mesoSPIM's Live is on, has
tests of its own in ``test_preview_mode.py``. A library that was not given what
makes previews, as in most tests here, shows it on the switch as unavailable.)

The window goes to Acquiring when a run starts and to Saved when it ends. The
operator can choose a mode by hand, and a run goes on being followed whichever
mode is on screen.

Here: what the library decides (``Library``), what mesoSPIM-control's feed makes
of the Core's signals (``Feed``), and what reaches the page. These are Python
only. The last tests open the built page in a headless Chromium, to see the
switch and the words the operator reads, and are skipped without one.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

import numpy as np

from mesoSPIM.src.mesoSPIM_VolumeViewer import Feed
from mesoSPIM.src.mesospim_viewer import Library, Stack
from mesoSPIM.src.mesospim_viewer.demo import write_tile
from mesoSPIM.src.mesospim_viewer.watch import LIVE_S

from .conftest import WHERE
from .stores import an_acquisition
from .test_aids import aids
from .test_feed import TILE, a_stack, feed, look, running_stacks
from .test_volumeviewer import Window, a_feed
from .test_panel import FIT_OFFERED, VISIBLE, _opened, _two_runs
from .tools import follow, modes, offered, post, progress, status, until


def an_older_run(tmp_path, name: str = "older"):
    write_tile(an_acquisition(tmp_path, name) / TILE.format(0), origin_um=(0, 0, 0), seed=1)
    time.sleep(0.05)


# -- which mode the window is in ---------------------------------------------------------------


def test_the_window_opens_in_saved(library, tmp_path):
    an_older_run(tmp_path)
    library.watch(tmp_path)
    assert modes(library.viewer) == {"mode": "saved", "microscope": "saved", "available": ["saved"]}
    assert library.shown == ["older"], "the newest acquisition on disk is shown, as before"


def test_a_run_takes_the_window_to_acquiring_and_its_end_to_saved(library, tmp_path):
    an_older_run(tmp_path)
    library.watch(tmp_path)
    view = library.viewer
    library.begin_stack(a_stack(tmp_path))
    feed(library, range(4))
    assert modes(view) == {"mode": "acquiring", "microscope": "acquiring", "available": ["acquiring", "saved"]}
    assert list(offered(view)) == ["run"], "the run in progress, and nothing else"
    assert library.shown == ["run"] and view.layers == ["run"]
    assert progress(view) == {"tile": "Tile 1", "tiles": 2, "plane": 4, "planes": 20}, "said with every plane"
    feed(library, range(4, 20))
    library.end_stack()
    library.end_run()
    assert modes(view) == {"mode": "saved", "microscope": "saved", "available": ["saved"]}
    assert list(offered(view)) == ["run", "older"], "everything on disk"
    assert library.shown == ["run"], "showing the run that has just ended"
    assert offered(view)["run"]["live"] is False and progress(view) is None


def test_what_the_operator_had_ticked_in_saved_comes_back_after_the_run(library, tmp_path):
    an_older_run(tmp_path, "one")
    an_older_run(tmp_path, "two")
    library.watch(tmp_path)
    library.show("one")  # ticked by hand, beside the newest
    assert library.shown == ["two", "one"]
    library.begin_stack(a_stack(tmp_path))
    assert library.shown == ["run"], "Acquiring shows the run alone"
    library.end_run()
    look(library)
    assert library.shown == ["run", "one"], (
        "the run takes the place of the one that was shown for being the newest; the one ticked by hand is back"
    )


# -- a mode chosen by hand -----------------------------------------------------------------------


def test_saved_chosen_during_a_run_leaves_the_run_followed(library, tmp_path):
    an_older_run(tmp_path)
    library.watch(tmp_path)
    view = library.viewer
    library.show("older")
    library.begin_stack(a_stack(tmp_path, planes=20))
    feed(library, range(6))
    assert follow(view) != {} and aids(view) is not None

    library.choose("saved")
    assert modes(view) == {"mode": "saved", "microscope": "acquiring", "available": ["acquiring", "saved"]}
    assert list(offered(view)) == ["older"] and library.shown == ["older"], "what is on disk; the run is not listed here"
    assert running_stacks(view) == [] and view.layers == ["older"]
    assert follow(view) == {}, "nothing on the picture to follow: the Follow camera button goes"
    assert all(tile["state"] == "saved" for tile in aids(view)["tiles"]), "and no outline of the run"

    # The run goes on in the background: its planes are still taken in.
    held = library.dataset("run").held[0]
    feed(library, range(6, 14))
    assert held.running.plane == 13
    library.end_stack()
    library.begin_stack(a_stack(tmp_path, planes=20, channel="561"))
    feed(library, range(4))
    assert library.mode == "saved", "a mode chosen by hand stays through the run's next stack"
    assert library.shown == ["older"]

    library.choose("acquiring")
    assert modes(view)["mode"] == "acquiring" and list(offered(view)) == ["run"]
    assert library.shown == ["run"] and view.layers == ["run"]
    names = running_stacks(view)
    assert len(names) == 2, "both stacks of the run are back on the picture, the finished one included"
    assert status(view.url + f"running/{names[0]}/0/0/0/13/0/0") == 200, "with the planes that arrived meanwhile"
    feed(library, range(4, 6))
    assert follow(view) != {} and progress(view)["plane"] == 6

    library.end_run()
    look(library)
    assert library.mode == "saved" and library.shown == ["run", "older"]


def test_a_mode_chosen_by_hand_stays_until_the_microscope_starts_something_new(library, tmp_path):
    library.watch(tmp_path)
    view = library.viewer
    library.begin_stack(a_stack(tmp_path))
    feed(library, range(4))
    library.choose("saved")
    library.end_run()
    look(library)
    assert modes(view) == {"mode": "saved", "microscope": "saved", "available": ["saved"]}
    assert library.shown == ["run"], "the run that ended is shown in Saved"
    library.begin_stack(a_stack(tmp_path, tile=1))
    assert modes(view)["mode"] == "acquiring", "a new run: the window goes to it, whatever was chosen before"


def test_acquiring_cannot_be_chosen_without_a_run_and_preview_not_yet(library, tmp_path):
    an_older_run(tmp_path)
    library.watch(tmp_path)
    library.choose("acquiring")
    assert library.mode == "saved" and library.shown == ["older"]
    library.choose("preview")
    assert library.mode == "saved"
    library.choose("nothing of the kind")
    assert library.mode == "saved"
    library.begin_stack(a_stack(tmp_path))
    library.choose("preview")
    assert library.mode == "acquiring"


def test_a_time_lapse_is_one_run_and_stays_in_acquiring_between_its_time_points(library, tmp_path):
    library.watch(tmp_path)
    view = library.viewer
    for time_point in range(2):
        library.begin_stack(a_stack(tmp_path, time_point=time_point))
        feed(library, range(20))
        library.end_stack()  # the time point is over, the time lapse is not
        look(library, LIVE_S + 60)  # it waits for the next one, longer than any file is taken to be growing
        assert modes(view)["mode"] == "acquiring" and list(offered(view)) == ["run"], time_point
    library.end_run()
    assert modes(view)["mode"] == "saved"


def test_opening_a_dataset_takes_the_window_to_saved(library, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    write_tile(an_acquisition(elsewhere, "opened") / TILE.format(0), origin_um=(0, 0, 0), seed=2)
    library.watch(tmp_path / "data")
    library.begin_stack(a_stack(name="tiffs"))
    feed(library, range(4))
    assert library.mode == "acquiring"
    library.open(elsewhere / "opened.ome.zarr")
    assert library.mode == "saved" and library.shown == ["opened"], "a dataset from disk is looked at in Saved"
    assert library.microscope == "acquiring" and "tiffs" not in offered(library.viewer)


def test_an_acquisition_of_another_mode_asked_for_is_shown_when_the_window_is_in_its_mode(library, tmp_path):
    an_older_run(tmp_path)
    library.watch(tmp_path)
    library.show("older", False)
    library.begin_stack(a_stack(tmp_path))
    library.show("older")  # not listed in Acquiring, but something may still ask for it
    assert library.shown == ["run"], "not put on the picture now"
    library.end_run()
    look(library)
    assert library.shown == ["run", "older"], "but when the window is in Saved"


# -- from the page to Python and back --------------------------------------------------------------


def test_the_page_chooses_a_mode_through_its_own_route(viewers):
    view = viewers()
    url = view.start()
    chosen = []
    view.on_mode(chosen.append)
    for mode in ("saved", "acquiring", "preview"):
        assert post(f"{url}api/mode", {"mode": mode}) == 200
    assert chosen == ["saved", "acquiring", "preview"]
    for payload in (None, [], {}, {"mode": "live"}, {"mode": 3}):
        assert post(f"{url}api/mode", payload) == 200, "answered, and passed over"
    assert len(chosen) == 3


def test_the_viewer_tells_the_page_the_mode_and_which_can_be_chosen(viewers):
    view = viewers()
    view.start()
    assert modes(view) is None, "nothing says a mode: the page shows no switch"
    view.modes("saved")
    assert modes(view) == {"mode": "saved", "microscope": None, "available": ["saved"]}
    view.modes("saved", microscope="acquiring", available=("saved", "acquiring"))
    assert modes(view) == {"mode": "saved", "microscope": "acquiring", "available": ["acquiring", "saved"]}
    with pytest.raises(ValueError):
        view.modes("live")


def test_how_far_the_run_has_got_travels_with_the_newest_plane(viewers):
    view = viewers()
    view.start()
    view.look_at_newest(z=10.0, t=0.0, progress={"tile": "Tile 2", "tiles": 4, "plane": 3, "planes": 480})
    assert follow(view) == {"z": 10.0, "t": 0.0}
    assert progress(view) == {"tile": "Tile 2", "tiles": 4, "plane": 3, "planes": 480}
    view.look_at_newest()
    assert progress(view) is None


# -- what mesoSPIM-control's feed makes of the Core's signals ---------------------------------------


def a_core_doing(state: str, **core) -> dict:
    return dict(state={"state": state}, **core)


def idle_feed(window, **core) -> SimpleNamespace:
    """A feed with nothing going on, as it is when mesoSPIM has started."""
    feed_ = a_feed(window, **core)
    feed_.pending, feed_.running, feed_.run = None, False, None
    feed_.current = feed_.told = None
    return feed_


def test_a_snap_while_nothing_is_going_on_ends_no_run():
    window = Window()
    feed_ = idle_feed(window, **a_core_doing("snap"))
    Feed.on_prepare_live(feed_)
    assert Feed.activity.fget(feed_) == "snap"
    Feed.on_end_live(feed_)
    Feed.on_finished(feed_)
    assert window.told == [], "the Core says finished after a snap too: that is not the end of a run"
    assert Feed.activity.fget(feed_) is None


def test_the_feed_tells_live_a_snap_and_the_alignment_modes_apart():
    for state, activity in (
        ("live", "live"),
        ("snap", "snap"),
        ("lightsheet_alignment_mode", "lightsheet_alignment_mode"),
        ("visual_mode", "visual_mode"),
        # A snap another part of mesoSPIM takes without the state changing: the ETL
        # auto-adjust, remote control.
        ("idle", "snap"),
        ("running_script", "snap"),
    ):
        window = Window()
        feed_ = idle_feed(window, **a_core_doing(state))
        Feed.on_prepare_live(feed_)
        assert Feed.activity.fget(feed_) == activity, state
        Feed.on_end_live(feed_)
        Feed.on_finished(feed_)
        assert window.told == [] and Feed.activity.fget(feed_) is None, state
    # A Core whose state cannot be read is taken for a snap, and nothing breaks.
    feed_ = idle_feed(Window())
    Feed.on_prepare_live(feed_)
    assert Feed.activity.fget(feed_) == "snap"


def test_a_run_is_a_run_and_a_time_lapse_a_time_lapse():
    feed_ = idle_feed(Window(), **a_core_doing("run_acquisition_list"))
    Feed.on_prepare(feed_, "an acquisition", "its list")
    assert Feed.activity.fget(feed_) == "run"
    feed_ = idle_feed(Window(), **a_core_doing("run_acquisition_list", timelapse_active=True, timelapse_tpoints=3))
    Feed.on_prepare(feed_, "an acquisition", "its list")
    assert Feed.activity.fget(feed_) == "time_lapse"


def test_a_snap_or_live_between_two_time_points_does_not_end_the_time_lapse():
    window = Window()
    core = a_core_doing("run_acquisition_list", timelapse_active=True, timelapse_tpoints=3)
    feed_ = idle_feed(window, **core)
    Feed.on_time_point(feed_, 0)
    Feed.on_prepare(feed_, "an acquisition", "its list")
    Feed.on_finished(feed_)
    assert window.told == ["end_stack"] and feed_.between is True, "the first time point is over, the run is not"
    for state in ("snap", "live"):
        feed_.core.state["state"] = state
        Feed.on_prepare_live(feed_)
        assert Feed.activity.fget(feed_) == state
        Feed.on_end_live(feed_)
        Feed.on_finished(feed_)
        assert window.told == ["end_stack"], f"{state}: its finished is not the run's"
        assert Feed.activity.fget(feed_) == "time_lapse", "the time lapse is what goes on"
    feed_.core.state["state"] = "run_acquisition_list"
    for time_point in (1, 2):
        Feed.on_time_point(feed_, time_point)
        Feed.on_prepare(feed_, "an acquisition", "its list")
        Feed.on_finished(feed_)
    assert window.told == ["end_stack", "end_stack", "end_run"]
    assert Feed.activity.fget(feed_) is None


def test_a_time_lapse_stopped_while_it_waits_ends_the_run():
    window = Window()
    feed_ = idle_feed(window, **a_core_doing("run_acquisition_list", timelapse_active=True, timelapse_tpoints=3))
    Feed.on_time_point(feed_, 0)
    Feed.on_prepare(feed_, "an acquisition", "its list")
    Feed.on_time_lapse_cancelled(feed_)
    assert window.told == [], "stopped while a time point is acquired: the Core still says when that one is over"
    feed_.core.timelapse_active = False
    Feed.on_finished(feed_)
    assert window.told == ["end_run"]

    window = Window()
    feed_ = idle_feed(window, **a_core_doing("run_acquisition_list", timelapse_active=True, timelapse_tpoints=3))
    Feed.on_time_point(feed_, 0)
    Feed.on_prepare(feed_, "an acquisition", "its list")
    Feed.on_finished(feed_)
    assert window.told == ["end_stack"]
    Feed.on_time_lapse_cancelled(feed_)
    assert window.told == ["end_stack", "end_run"], "stopped while it waits: nothing more follows, so the run ends here"
    assert Feed.activity.fget(feed_) is None
    Feed.on_time_lapse_cancelled(feed_)
    assert window.told == ["end_stack", "end_run"], "and only once"


def test_the_feed_keeps_track_with_no_window_open():
    feed_ = idle_feed(None, **a_core_doing("run_acquisition_list", timelapse_active=True, timelapse_tpoints=2))
    Feed.on_time_point(feed_, 0)
    Feed.on_prepare(feed_, "an acquisition", "its list")
    Feed.on_finished(feed_)
    assert feed_.between is True and Feed.activity.fget(feed_) == "time_lapse"
    Feed.on_time_point(feed_, 1)
    Feed.on_prepare(feed_, "an acquisition", "its list")
    Feed.on_finished(feed_)
    assert feed_.between is False and Feed.activity.fget(feed_) is None


# -- in the page -----------------------------------------------------------------------------------

# The switch at the top of the panel, as the operator sees it.
SWITCH = """() => [...document.querySelectorAll('.segmented.modes button')].map((button) => ({
  mode: button.dataset.mode, word: button.querySelector('.word').textContent,
  on: button.classList.contains('on'), dimmed: button.disabled,
  dot: getComputedStyle(button.querySelector('.dot')).display !== 'none', says: button.title,
}))"""
# The badge beside the buttons above the picture, and the button that follows the camera.
ABOVE = """() => {
  const status = document.querySelector('#status'), follow = document.querySelector('#follow');
  return { badge: status.hidden ? null : status.querySelector('.word').textContent,
           where: status.hidden || status.querySelector('.where').hidden ? null : status.querySelector('.where').textContent,
           follow: follow.hidden ? null : follow.querySelector('.text').textContent };
}"""
ENTRIES = """() => [...document.querySelectorAll('.card.acquisitions .acquisition')].map((row) =>
  [row.dataset.name, row.querySelector('.badge').textContent, row.querySelector('.sub').textContent])"""


def test_the_switch_shows_the_three_modes_and_passes_a_choice_on(pages, viewers, stacks):
    view = viewers(ui="simple")
    view.add(stacks[0], layer="run")
    view.on_open(lambda: None)
    page, errors = _opened(pages, view, layers=2)
    assert page.evaluate(VISIBLE, ".segmented.modes") is False, "nothing says a mode yet"
    chosen = []
    view.on_mode(chosen.append)
    view.modes("saved", microscope="saved")
    seen = until(lambda: page.evaluate(SWITCH), lambda seen: any(one["on"] for one in seen))
    assert [(one["word"], one["on"], one["dimmed"], one["dot"]) for one in seen] == [
        ("Preview", False, True, False), ("Acquiring", False, True, False), ("Saved", True, False, True),
    ]
    assert seen[1]["says"] == "No run is being acquired now." and seen[0]["says"] == "Preview is not available."
    assert page.evaluate(VISIBLE, ".segmented.modes") is True and page.evaluate(VISIBLE, ".load .open") is True
    order = "() => [...document.querySelector('.panel-body').children].map((node) => node.className.split(' ')[0])"
    assert page.evaluate(order)[:3] == ["panel-head", "segmented", "card"], "under the title, above the list"
    page.click('.segmented.modes button[data-mode="acquiring"]', force=True)
    time.sleep(0.3)
    assert chosen == [], "a dimmed mode cannot be chosen"

    # A run is going on, and the operator has chosen Saved by hand: the dot stays on Acquiring.
    view.modes("saved", microscope="acquiring", available=("acquiring", "saved"))
    seen = until(lambda: page.evaluate(SWITCH), lambda seen: seen[1]["dot"])
    assert [(one["on"], one["dimmed"], one["dot"]) for one in seen] == [
        (False, True, False), (False, False, True), (True, False, False),
    ]
    page.click('.segmented.modes button[data-mode="acquiring"]')
    assert until(lambda: chosen) == ["acquiring"]
    page.click('.segmented.modes button[data-mode="saved"]')
    time.sleep(0.3)
    assert chosen == ["acquiring"], "the mode on screen is not chosen again"

    view.modes("acquiring", microscope="acquiring", available=("acquiring", "saved"))
    seen = until(lambda: page.evaluate(SWITCH), lambda seen: seen[1]["on"])
    assert [one["on"] for one in seen] == [False, True, False]
    assert page.evaluate(VISIBLE, ".load .open") is False, "Open is offered in Saved"
    assert not errors, errors


def test_acquiring_says_the_tile_and_the_plane_above_the_picture_and_in_the_list(pages, viewers, tmp_path):
    view = viewers(ui="simple")
    library = Library(view)
    library.watch(tmp_path / "data")
    url = view.start()
    page, errors = pages.open(url, width=1100, height=700)
    assert page.evaluate(ABOVE) == {"badge": None, "where": None, "follow": None}, "Saved: nothing more above the picture"
    stack = Stack(acquisition="run", channel="561", channels=("488", "561"), planes=480, frame=(32, 32),
                  voxel_um=(5.0, 1.0, 1.0), origin_um=(0.0, 0.0, 0.0), tile="Tile 2", tiles=4)
    library.begin_stack(stack)
    for plane in range(0, 212, 4):
        library.add_plane(plane, np.full((32, 32), 700, np.uint16))
        time.sleep(0.26)  # the library takes four planes a second
        if progress(view) and progress(view)["plane"] >= 13:
            break
    said = progress(view)
    words = f"tile 2 of 4 · plane {said['plane']} of 480"
    above = until(lambda: page.evaluate(ABOVE), lambda seen: seen["where"] == words)
    assert above == {"badge": "Acquiring", "where": words, "follow": "Follow camera"}
    assert until(lambda: page.evaluate(ENTRIES), lambda seen: seen and seen[0][2].endswith(f"plane {said['plane']} of 480")) == [
        ["run", "Acquiring", f"Tile 2 of 4 · 561 · plane {said['plane']} of 480"],
    ]
    library.end_run()
    assert until(lambda: page.evaluate(ABOVE), lambda seen: seen["badge"] is None) == {"badge": None, "where": None, "follow": None}
    assert until(lambda: page.evaluate(ENTRIES), lambda seen: seen and seen[0][1] == "Saved")[0][:2] == ["run", "Saved"]
    assert not errors, errors


def test_changing_the_mode_keeps_the_view_where_it_is(pages, viewers, tmp_path):
    """Another set of acquisitions is drawn, but the picture does not jump or fit again."""
    _two_runs(tmp_path, tiles=2)
    view = viewers(ui="simple")
    library = Library(view)
    library.watch(tmp_path / "data")
    page, errors = _opened(pages, view, layers=2)
    stack = Stack(acquisition="new", channel="488", channels=("488",), planes=16, frame=(64, 64),
                  voxel_um=(5.0, 2.5, 2.5), origin_um=(0.0, 0.0, 40.0), tile="Tile 1", tiles=1)
    library.begin_stack(stack)
    for plane in range(8):
        library.add_plane(plane, np.full((64, 64), 900, np.uint16))
        time.sleep(0.26)
    until(lambda: page.evaluate(SWITCH), lambda seen: seen and seen[1]["on"])
    pages.drawn(page, layers=1)
    # The operator zooms in and steps away from the newest plane: the view is theirs.
    box = page.locator(".neuroglancer-rendered-data-panel").first.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 3, box["y"] + box["height"] / 3)
    page.mouse.wheel(0, -400)
    until(lambda: page.evaluate(FIT_OFFERED))
    page.evaluate("() => { const i = document.querySelector('#slider-z input'); i.value = '2'; i.dispatchEvent(new Event('input')); }")
    time.sleep(0.5)
    before = page.evaluate(WHERE)
    metres_per_pixel = """() => { const n = window.viewer.navigationState;
      return n.zoomFactor.value * n.pose.displayDimensionRenderInfo.value.canonicalVoxelPhysicalSize; }"""
    scale = page.evaluate(metres_per_pixel)

    def the_same_view() -> None:
        now = page.evaluate(WHERE)
        for axis in ("x", "y", "z"):
            assert now["um"][axis] == pytest.approx(before["um"][axis], abs=0.5), axis
        assert page.evaluate(metres_per_pixel) == pytest.approx(scale, rel=1e-3)
        assert page.evaluate(FIT_OFFERED) is True, "it was not fitted again"

    page.click('.segmented.modes button[data-mode="saved"]')
    until(lambda: page.evaluate(SWITCH), lambda seen: seen[2]["on"])
    pages.drawn(page, layers=2)  # the saved run, in two channels
    time.sleep(0.5)
    the_same_view()
    page.click('.segmented.modes button[data-mode="acquiring"]')
    until(lambda: page.evaluate(SWITCH), lambda seen: seen[1]["on"])
    pages.drawn(page, layers=1)
    time.sleep(0.5)
    the_same_view()
    assert page.evaluate("() => window.mesospim.following.value") is False, (
        "the operator had stepped away from the newest plane before: the run comes back as it was left"
    )
    assert not errors, errors
