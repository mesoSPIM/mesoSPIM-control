"""The Preview mode: the picture built from the camera's frames while mesoSPIM's Live is on.

``test_preview.py`` covers the store a preview lives in and the rule for which frames
are kept. Here is everything around it:

- what mesoSPIM-control's feed makes of the Core's signals: pressing Live begins a
  preview, a snap and the alignment modes begin none, and a frame of Live is handed
  over with the place of the stage;
- what the library does with it: the window goes to Preview, the preview's image data
  is put on the picture and kept up to date, and a run that starts takes over;
- the made-up specimen the demo camera and the rehearsal show, and the rehearsal that
  drives a pretend stage through it;
- and, in the built page in a headless Chromium (skipped without one), what the
  operator sees: the switch, the Preview box, the badge with the stage position, and
  a block that is written again being redrawn without the picture going blank.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import numpy as np
import pytest

from mesoSPIM.src.mesoSPIM_VolumeViewer import Feed, camera_place, preview_enabled
from mesoSPIM.src.mesospim_viewer import Library, demo, specimen
from mesoSPIM.src.mesospim_viewer.preview import Previews, Settings, thinned
from mesoSPIM.src.mesospim_viewer.watch import HAND_OVER_S, PREVIEW

from .conftest import PICTURE
from .test_aids import aids
from .test_feed import a_stack, feed, retiring
from .test_modes import ABOVE, SWITCH, an_older_run, idle_feed
from .test_panel import SLIDERS, VISIBLE
from .test_volumeviewer import Window
from .tools import Clock, events, follow, modes, offered, post, until

PIXEL = 4.0  # micrometres: one pixel of a 1 um camera in four
SHAPE = (256, 256)


def a_frame(value: int = 500, shape=SHAPE) -> np.ndarray:
    frame = np.full(shape, value, np.uint16)
    frame[:32, :32] = value + 2000  # a bright corner: its first pixels can be told
    return frame


def previewing(library, **settings) -> Previews:
    """Give a library what makes previews, as mesoSPIM-control's feed does."""
    previews = Previews(Settings(**settings))
    library.use_previews(previews)
    return previews


def live(library, previews, place=(0.0, 0.0, 0.0), *, laser: str = "488", frames: int = 4, frame=None) -> None:
    """Live with the stage standing at ``place`` (z, y, x in micrometres): the stage is
    read and a frame is handed over four times a second, on the library's own clock."""
    for _ in range(frames):
        at = library.clock.tick(0.25)
        previews.position(at, place)
        given = frame if frame is not None else a_frame()
        library.preview_frame(
            at, given, pixel_um=PIXEL, laser=laser, zoom="1x", place=place, rotation=0.0, zeros=(0.0, 0.0, 0.0)
        )
        z, y, x = place
        library.camera({"x": [x, x + given.shape[1] * PIXEL], "y": [y, y + given.shape[0] * PIXEL], "z": z})


def preview_sources(view) -> dict[str, list[str]]:
    """The stores of the preview that are on the picture, by channel."""
    return {
        layer["_channel"]: list(layer["_sources"])
        for layer in view.scene["layers"]
        if layer["_acquisition"] == PREVIEW
    }


def said(view) -> dict | None:
    """What the panel's Preview box was told."""
    return view._server.scene.ui.get("preview")


# -- which mode the window is in -----------------------------------------------------------------


def test_preview_cannot_be_chosen_until_the_window_is_given_what_makes_previews(library):
    view = library.viewer
    assert modes(view)["available"] == ["saved"] and said(view) is None
    library.choose("preview")
    assert library.mode == "saved", "nothing makes previews: the choice is passed over"
    library.begin_preview()
    assert library.mode == "saved", "and pressing Live changes nothing either"
    previewing(library)
    assert modes(view) == {"mode": "saved", "microscope": "saved", "available": ["preview", "saved"]}
    assert said(view) == {"keep_s": 1.0, "plane_um": 10.0, "detail": 4, "live": False, "on_camera": None, "list": []}
    library.choose("preview")
    assert modes(view)["mode"] == "preview" and modes(view)["microscope"] == "saved", "chosen by hand, before any Live"
    assert view.layers == [], "no preview yet: nothing is drawn"


def test_pressing_live_takes_the_window_to_preview_with_a_new_empty_preview(library, tmp_path):
    an_older_run(tmp_path)
    library.watch(tmp_path)
    view = library.viewer
    assert library.shown == ["older"]
    previews = previewing(library)
    previews.live_began()
    library.begin_preview()
    assert modes(view) == {"mode": "preview", "microscope": "preview", "available": ["preview", "saved"]}
    assert offered(view) == {}, "Preview lists no acquisition"
    assert library.shown == [] and view.layers == [], "and draws no acquired data"
    assert said(view)["live"] is True

    live(library, previews)
    assert view.layers == [PREVIEW]
    sources = preview_sources(view)
    assert list(sources) == ["488"] and len(sources["488"]) == 2, "the frames that were kept, and the frame the camera sees now"
    assert all(name.startswith("preview-") for name in sources["488"]), "by this name the page knows its blocks may be written again"
    assert previews.kept == 1 and said(view)["on_camera"] == "488"
    assert follow(view) == {"x": 512.0, "y": 512.0, "z": 0.0}, "a view that follows goes to the middle of the camera's frame"


def test_when_live_stops_the_preview_stays_on_screen(library):
    view = library.viewer
    previews = previewing(library)
    previews.live_began()
    library.begin_preview()
    live(library, previews)
    before = preview_sources(view)
    previews.live_ended()
    library.end_preview()
    assert modes(view)["mode"] == "preview" and modes(view)["microscope"] == "preview", "the window stays in Preview"
    assert preview_sources(view) == before
    assert follow(view) == {}, "no camera to follow: the Follow camera button goes"
    assert said(view)["live"] is False and said(view)["on_camera"] is None


def test_each_start_of_live_begins_a_new_preview_and_goes_back_to_preview(library):
    view = library.viewer
    previews = previewing(library)
    previews.live_began()
    library.begin_preview()
    live(library, previews)
    first = previews.current
    previews.live_ended()
    library.end_preview()
    library.choose("saved")
    assert modes(view) == {"mode": "saved", "microscope": "preview", "available": ["preview", "saved"]}
    assert view.layers == [], "Saved does not show the preview"
    library.choose("preview")
    assert view.layers == [PREVIEW], "it is back, as it was left"
    library.choose("saved")

    previews.live_began()
    library.begin_preview()
    assert modes(view)["mode"] == "preview", "Live is something new: the mode chosen by hand gives way"
    assert view.layers == [], "the preview before it has left the picture"
    live(library, previews, place=(50.0, 0.0, 0.0))
    assert previews.current is not first and view.layers == [PREVIEW]
    assert previews.current.explored_um["z"] == [50.0, 60.0], "an empty preview: only what was seen since"


def test_a_run_that_starts_takes_over_from_preview(library, tmp_path):
    library.watch(tmp_path)
    view = library.viewer
    previews = previewing(library)
    previews.live_began()
    library.begin_preview()
    live(library, previews)
    previews.live_ended()
    library.end_preview()

    library.begin_stack(a_stack(tmp_path))
    feed(library, range(4))
    assert modes(view) == {"mode": "acquiring", "microscope": "acquiring", "available": ["acquiring", "saved"]}
    assert view.layers == ["run"], "Acquiring draws no preview data"
    library.choose("preview")
    assert library.mode == "acquiring", "Preview and Acquiring cannot happen at the same time"

    feed(library, range(4, 20))
    library.end_run()
    assert modes(view) == {"mode": "saved", "microscope": "saved", "available": ["preview", "saved"]}, (
        "after a run the microscope is in Saved, not in Preview again"
    )
    library.choose("preview")
    assert view.layers == [PREVIEW], "the preview from before the run can still be looked at"


def test_a_preview_goes_on_being_made_while_another_mode_is_on_screen(library):
    view = library.viewer
    previews = previewing(library)
    previews.live_began()
    library.begin_preview()
    live(library, previews)
    library.choose("saved")
    live(library, previews, place=(100.0, 0.0, 0.0), frames=4)
    assert view.layers == [] and previews.kept == 2, "kept all the same"
    library.choose("preview")
    assert previews.current.explored_um["z"] == [0.0, 110.0]
    assert aids(view)["box"]["z"] == [0.0, 110.0], "and shown complete on coming back"


# -- keeping the page up to date -------------------------------------------------------------------


def test_the_page_is_told_which_blocks_were_written_again(library):
    view = library.viewer
    previews = previewing(library)
    previews.live_began()
    library.begin_preview()
    live(library, previews, frames=6)
    told = [event for event in events(view) if event["type"] == "changed"]
    assert told, "the frame the camera sees now is renewed with every frame"
    names = {name for sources in preview_sources(view).values() for name in sources}
    assert {event["store"] for event in told} <= {f"running/{name}" for name in names}
    last = told[-1]
    from .tools import status

    assert status(f"{view.url}{last['store']}/{last['files'][0]}") == 200, "a file named as changed is there to be read"
    assert status(f"{view.url}{last['store']}/.zattrs") == 200 and status(f"{view.url}{last['store']}/1/.zarray") == 200


def test_a_store_that_has_grown_is_given_to_the_page_anew(library):
    view = library.viewer
    previews = previewing(library)
    previews.live_began()
    library.begin_preview()
    live(library, previews)
    before = preview_sources(view)["488"]
    # Far away: outside the room the stores were made with.
    far = (0.0, 0.0, 40000.0)
    for at in (library.clock.tick(0.1), library.clock.tick(0.1)):
        previews.position(at, (0.0, 0.0, 20000.0))  # on the way there: the stage is moving
    live(library, previews, place=far)
    after = preview_sources(view)["488"]
    new = [name for name in after if name not in before]
    assert len(new) == 2, "both stores grew, and each has a new name"
    assert sorted(retiring(view)) == sorted(before), "the earlier ones stay until the new ones' picture is up"
    library.clock.tick(HAND_OVER_S + 1)
    live(library, previews, place=far, frames=1)
    assert preview_sources(view)["488"] == new
    assert all(name not in view._server.running for name in before), "and are then let go"


def test_another_laser_is_another_channel(library):
    view = library.viewer
    previews = previewing(library)
    previews.live_began()
    library.begin_preview()
    live(library, previews, laser="488")
    live(library, previews, laser="561")
    sources = preview_sources(view)
    assert list(sources) == ["488", "561"] and all(len(names) == 2 for names in sources.values())
    assert said(view)["on_camera"] == "561"
    assert previews.kept == 2, "one laser never writes over another"


def test_the_box_is_around_what_was_explored_together_with_the_plan(library):
    view = library.viewer
    previews = previewing(library)
    library.plan([("Tile 1", (2000.0, 3000.0, -500.0, 500.0, 0.0, 400.0))], (), ("488",))
    previews.live_began()
    library.begin_preview()
    seen = aids(view)
    assert seen["tiles"] == [{"x": [2000.0, 3000.0], "y": [-500.0, 500.0], "state": "planned"}], (
        "the plan is drawn before anything is seen, so the operator sees where they will acquire"
    )
    live(library, previews, place=(100.0, 0.0, 0.0))
    seen = aids(view)
    assert seen["box"] == {"x": [0.0, 3000.0], "y": [-500.0, 1024.0], "z": [0.0, 400.0]}
    assert seen["tiles"][0]["state"] == "planned"
    assert seen["tiles"][1] == {"x": [0.0, 1024.0], "y": [0.0, 1024.0], "state": "acquiring"}, "where the camera is, in blue"
    assert seen["newest"] == {"x": [0.0, 1024.0], "y": [0.0, 1024.0], "z": 100.0}, "and the outline of its frame, at its depth"
    library.choose("saved")
    assert aids(view) is None, "Saved has no camera outline, and here nothing is shown"


def test_a_preview_that_is_full_says_so_on_the_picture(library, monkeypatch):
    from mesoSPIM.src.mesospim_viewer import preview as preview_module

    monkeypatch.setattr(preview_module, "MEMORY_BYTES", 1)
    view = library.viewer
    previews = previewing(library)
    previews.live_began()
    library.begin_preview()
    live(library, previews)
    live(library, previews, place=(50.0, 0.0, 0.0))
    notice = view._server.scene.notice["text"]
    assert "keeps no more frames" in notice and "Press Live again" in notice
    assert preview_sources(view)["488"], "the camera's current frame is still shown"


def test_the_operator_changes_the_settings_in_the_panel(library):
    view = library.viewer
    previews = previewing(library)
    assert post(view.url + "api/preview", {"keep_s": 2, "detail": 8, "plane_um": 50}) == 200
    assert (previews.settings.keep_s, previews.settings.detail, previews.settings.plane_um) == (2.0, 8, 50.0)
    assert said(view)["detail"] == 8 and said(view)["plane_um"] == 50.0
    post(view.url + "api/preview", {"detail": "8; drop", "keep_s": True, "other": 3})
    assert previews.settings.detail == 8 and previews.settings.keep_s == 2.0, "only numbers for the three settings are taken"
    post(view.url + "api/preview", {"detail": 5, "keep_s": 9999})
    assert previews.settings.detail == 4 and previews.settings.keep_s == 10.0, "each brought into the range the panel offers"


# -- what mesoSPIM-control's feed makes of the Core's signals ---------------------------------------


class PreviewWindow(Window):
    """The window as the feed sees it while Live is on: it notes what it is handed."""

    def __init__(self, visible: bool = True) -> None:
        super().__init__(visible)
        self.frames: list[tuple[float, np.ndarray, dict]] = []
        self.fovs: list[dict | None] = []

    def begin_preview(self, previews=None) -> None:
        self.told.append("begin_preview")

    def end_preview(self) -> None:
        self.told.append("end_preview")

    def preview_frame(self, at, frame, about) -> None:
        self.frames.append((at, frame, about))

    def stage(self, fov) -> None:
        self.fovs.append(fov)


def a_core_in(state: str, *, x=1500.0, y=-200.0, z=40.0, zeroed_x=0.0, flipped=(False, False), laser="488 nm") -> dict:
    """The Core as the feed reads it during Live: its state, its configuration and the camera's newest frame."""
    raw = np.arange(8 * 12, dtype=np.uint16).reshape(8, 12)  # as the camera delivers it
    return dict(
        state={
            "state": state, "zoom": "2x", "laser": laser,
            "position": {"x_pos": x, "y_pos": y, "z_pos": z, "f_pos": 0.0, "theta_pos": 30.0},
            "position_absolute": {"x_pos": x - zeroed_x, "y_pos": y, "z_pos": z, "f_pos": 0.0, "theta_pos": 30.0},
        },
        cfg=SimpleNamespace(pixelsize={"2x": 3.25}, ui_options={"flip_XYZFT_button_polarity": (*flipped, False, False, False)}),
        frame_queue_display=[raw.T[::-1]],  # turned, as the camera window shows it
    )


def a_live_feed(window, previews=None, **core) -> SimpleNamespace:
    """A feed with nothing going on and a preview to make, with the methods its own methods call."""
    feed_ = idle_feed(window, **core)
    feed_.previews = previews if previews is not None else Previews()
    feed_.preview_told = None
    feed_._preview_frame_at = -1e9
    feed_._tell_preview = lambda told: Feed._tell_preview(feed_, told)
    feed_.on_live_frame = lambda: Feed.on_live_frame(feed_)
    return feed_


def test_the_configuration_can_switch_the_preview_off():
    folder = {"preview_folder": "D:/mesoSPIM_previews"}
    assert preview_enabled(SimpleNamespace(volume_viewer=folder)) is True
    assert preview_enabled(SimpleNamespace(volume_viewer={**folder, "preview": True, "gpu_memory_MB": 4000})) is True
    assert preview_enabled(SimpleNamespace(volume_viewer={**folder, "preview": False})) is False
    # Without a folder to save into no preview is made (test_preview_disk.py has the rest).
    assert preview_enabled(None) is False and preview_enabled(SimpleNamespace()) is False
    assert preview_enabled(SimpleNamespace(volume_viewer={"preview": True})) is False


def test_pressing_live_begins_a_preview_and_a_snap_or_an_alignment_mode_begins_none():
    for state, begins in (
        ("live", True), ("snap", False), ("lightsheet_alignment_mode", False), ("visual_mode", False), ("idle", False),
    ):
        window = PreviewWindow()
        feed_ = a_live_feed(window, **a_core_in(state))
        Feed.on_prepare_live(feed_)
        assert feed_.previews.live is begins, state
        assert window.told == (["begin_preview"] if begins else []), state
        Feed.on_frame(feed_)
        assert len(window.frames) == (1 if begins else 0), f"{state}: a frame that is not of Live is not looked at"
        Feed.on_end_live(feed_)
        Feed.on_finished(feed_)
        assert feed_.previews.live is False
        assert window.told == (["begin_preview", "end_preview"] if begins else []), (
            f"{state}: the Core says finished after it, and that ends no run"
        )


def test_a_frame_of_live_is_handed_over_thinned_with_the_place_of_the_stage():
    window = PreviewWindow()
    feed_ = a_live_feed(window, Previews(Settings(detail=2)), **a_core_in("live", flipped=(True, False), zeroed_x=100.0))
    Feed.on_prepare_live(feed_)
    Feed.on_frame(feed_)
    (at, frame, about), = window.frames
    shown = feed_.core.frame_queue_display[0]
    assert frame.shape == (6, 4) and np.array_equal(frame, shown[::2, ::2]), "one pixel in two, as the camera window shows it"
    assert frame.flags.c_contiguous and frame.base is None or not np.shares_memory(frame, shown), "a copy: the camera reuses its memory"
    assert about["place"] == (40.0, -200.0, -1500.0), "z, y, x where a stack started here would be saved (x is flipped)"
    assert about["pixel_um"] == 6.5 and about["laser"] == "488" and about["zoom"] == "2x"
    assert about["rotation"] == 30.0 and about["zeros"] == (100.0, 0.0, 0.0)
    assert window.fovs[-1]["position"] == [1500.0, -200.0, 40.0], "with it, where the camera looks"
    Feed.on_frame(feed_)
    assert len(window.frames) == 1, "at most a few frames a second are handed over"
    assert len(feed_.previews._readings) == 2, "but the stage position is noted with every frame"


def test_nothing_is_handed_over_with_no_window_or_with_the_preview_switched_off():
    feed_ = a_live_feed(None, **a_core_in("live"))
    Feed.on_prepare_live(feed_)
    Feed.on_frame(feed_)  # no window: returns at once
    hidden = PreviewWindow(visible=False)
    feed_ = a_live_feed(hidden, **a_core_in("live"))
    Feed.on_prepare_live(feed_)
    Feed.on_frame(feed_)
    assert hidden.told == [] and hidden.frames == []
    window = PreviewWindow()
    feed_ = a_live_feed(window, **a_core_in("live"))
    feed_.previews = None
    Feed.on_prepare_live(feed_)
    Feed.on_frame(feed_)
    Feed.on_end_live(feed_)
    assert window.told == [] and window.frames == [], "Live is ignored by the viewer, as before"


def test_a_window_opened_in_the_middle_of_live_joins():
    window = PreviewWindow()
    feed_ = a_live_feed(window, **a_core_in("live"))  # made with the window: it missed the start of Live
    Feed.on_frame(feed_)
    assert feed_.previews.live is True and window.told == ["begin_preview"] and len(window.frames) == 1
    # The window is closed and opened again while Live goes on: the new one joins the same preview.
    again = PreviewWindow()
    feed_.main_window.volume_viewer_window = again
    feed_._preview_frame_at = -1e9
    Feed.on_frame(feed_)
    assert again.told == ["begin_preview"] and len(again.frames) == 1


def test_a_frame_of_live_never_takes_live_down():
    window = PreviewWindow()
    feed_ = a_live_feed(window, **a_core_in("live"))
    feed_.core.state["zoom"] = "40x"  # a zoom the configuration does not know
    Feed.on_frame(feed_)
    assert window.frames == []
    window.preview_frame = lambda *args: 1 / 0
    feed_.core.state["zoom"] = "2x"
    Feed.on_frame(feed_)  # logged, not raised


def test_what_is_read_of_the_stage_for_a_frame():
    core = a_core_in("live", laser="Brightfield")
    about = camera_place(core["cfg"], core["state"])
    assert about["laser"] == "Brightfield" and about["zeros"] == (0.0, 0.0, 0.0)
    del core["state"]["position_absolute"]
    assert camera_place(core["cfg"], core["state"])["zeros"] == (), "a stage that does not say where it really is"
    assert camera_place(core["cfg"], {}) is None


@pytest.mark.parametrize("shape", [(8, 12), (9, 13), (2960, 5056)])
@pytest.mark.parametrize("every", [1, 2, 4, 8])
def test_a_frame_is_thinned_as_the_camera_window_shows_it(shape, every):
    raw = np.arange(shape[0] * shape[1], dtype=np.uint32).reshape(shape).astype(np.uint16)
    shown = raw.T[::-1]  # turned without moving a pixel, as mesoSPIM hands it over
    small = thinned(shown, every)
    assert np.array_equal(small, shown[::every, ::every]) and small.flags.c_contiguous
    assert np.array_equal(thinned(np.ascontiguousarray(shown), every), shown[::every, ::every]), "and one that is not turned"


# -- the made-up specimen, the demo camera and the rehearsal ------------------------------------


def test_the_demo_camera_shows_the_specimen_at_the_place_of_the_stage():
    Camera = pytest.importorskip("mesoSPIM.src.mesoSPIM_Camera").mesoSPIM_DemoCamera
    core = a_core_in("live", x=0.0, y=0.0, z=0.0)
    core["cfg"].camera_parameters = {"demo_specimen": True}
    core["cfg"].pixelsize = {"2x": 2.0}
    camera = SimpleNamespace(cfg=core["cfg"], state=core["state"], x_pixels=400, y_pixels=600)
    raw = Camera._create_specimen_image(camera)
    assert raw.shape == (600, 400) and raw.dtype == np.uint16, "as the camera delivers it: turned back by a quarter"
    shown = raw.T[::-1]  # as the camera window and the viewer get it
    coarse = specimen.frame_at((0.0, 0.0, 0.0), (100, 150), 8.0, "488 nm")
    assert np.array_equal(shown[::4, ::4], coarse), "the specimen at this place, laser and zoom"
    assert shown.max() > 400, "inside the body: something to see"
    core["state"]["position"]["x_pos"] = 50000.0
    away = Camera._create_specimen_image(camera).T[::-1]
    assert away.max() < 200, "far outside the body there is only the camera's background"
    core["state"]["zoom"] = "40x"
    assert Camera._create_specimen_image(camera) is None, "what cannot be drawn falls back to the stripes"


def test_the_rehearsal_paints_the_specimen_where_it_is():
    """A pretend stage is driven through the made-up specimen, on a clock that does not
    wait. What is kept must be the specimen, at the place the stage stood."""
    clock = Clock()
    previews = Previews(Settings(plane_um=demo.PREVIEW_DEPTHS[2]))
    handed = []

    class Fed:
        thinning = staticmethod(previews.thinning)
        position = staticmethod(previews.position)
        stage = staticmethod(handed.append)

        @staticmethod
        def frame(at, frame, about):
            previews.frame(at, frame, **about)

    previews.live_began()
    stop_after = [0]

    def stop() -> bool:
        stop_after[0] += 1
        return stop_after[0] > 420  # the first place and a little of the second

    demo.explore(Fed, laps=1, stop=stop, clock=clock, sleep=clock.tick)
    depths = int(round((demo.PREVIEW_DEPTHS[1] - demo.PREVIEW_DEPTHS[0]) / demo.PREVIEW_DEPTHS[2])) + 1
    assert previews.kept >= depths, "a frame for every depth the stage stopped at"
    assert previews.passed_over <= 3, "only frames taken while the stage moved between two places"
    x, y = demo.PREVIEW_PLACES[0]
    store = previews.current.lasers["488"].kept
    every = 4
    for z in (-600.0, 0.0, 600.0):
        want = specimen.frame_at((z, y, x), (512, 512), demo.PREVIEW_PIXEL_UM * every, "488")
        iz, iy, ix = store.index((z, y, x))
        cz, cy, cx = store.chunk
        first = [store.low[a] // store.chunk[a] for a in range(3)]
        block = np.frombuffer(
            store.read(f"0/0/0/{iz // cz - first[0]}/{iy // cy - first[1]}/{ix // cx - first[2]}"), "<u2"
        ).reshape(store.chunk)[iz % cz]
        got = block[iy % cy :, ix % cx :]
        assert np.array_equal(got, want[: got.shape[0], : got.shape[1]]), f"the plane at z {z}"
    assert handed[-1]["position"][:2] == list(demo.PREVIEW_PLACES[1]), "and the camera's place is said as it goes"


def test_the_rehearsals_path_changes_the_laser_from_lap_to_lap():
    path = list(demo.preview_path(laps=2))
    per_lap = len(path) // 2
    assert {laser for *_, laser in path[:per_lap]} == {"488"} and {laser for *_, laser in path[per_lap:]} == {"561"}
    assert path[0][:3] == (*demo.PREVIEW_PLACES[0], demo.PREVIEW_DEPTHS[0])


# -- in the page -----------------------------------------------------------------------------------

# The Preview box and what stands around it in the panel.
PANEL = """() => {
  const card = document.querySelector('.card.preview');
  const shown = (node) => !!node && !node.hidden && getComputedStyle(node).display !== 'none';
  return {
    preview: shown(card), acquisitions: shown(document.querySelector('.card.acquisitions')),
    keep: card.querySelector('input.keep_s')?.closest('.row').querySelector('.reading').textContent,
    plane: card.querySelector('input.plane_um')?.closest('.row').querySelector('.reading').textContent,
    detail: [...card.querySelectorAll('.segmented button')].filter((b) => b.classList.contains('on')).map((b) => b.textContent),
    detailSays: card.querySelector('.segmented').closest('.row').querySelector('.reading').textContent,
    channels: [...document.querySelectorAll('.card.channels .channel')].map((row) =>
      [row.querySelector('.label').textContent, !row.querySelector('.now').hidden]),
    empty: document.querySelector('#empty').hidden ? null : document.querySelector('#empty .title').textContent,
  };
}"""


# Counts what happens to the blocks of a preview that the page holds, from now on. A
# block that is read again is taken out and put back by the engine. When the old copy
# is kept until the new one has arrived, both happen in one go (`replaced`). When it is
# not, the block is gone for as long as the reading takes and comes back a moment
# later: the plane was black meanwhile (`blank`). That is too short to be caught by
# looking at the picture. A block that goes and does not come back was let go because
# the view has left it (`let_go`), which nobody sees.
WATCH_BLOCKS = """() => {
  window.__blocks = window.__blocks || { replaced: 0, blank: 0, let_go: 0 };
  for (const source of window.viewer.chunkManager.memoize.map.values()) {
    const url = source && source.parameters && source.parameters.url;
    if (typeof url !== 'string' || !url.includes('/running/preview-') || source.__watched) continue;
    source.__watched = true;
    const gone = new Map();
    const take = source.deleteChunk.bind(source), put = source.addChunk.bind(source);
    source.deleteChunk = (key) => {
      take(key);
      Promise.resolve().then(() => {
        if (source.chunks.has(key)) { window.__blocks.replaced += 1; return; }
        window.__blocks.let_go += 1;
        gone.set(key, performance.now());
      });
    };
    source.addChunk = (key, chunk) => {
      const since = gone.get(key);
      if (since !== undefined) {
        gone.delete(key);
        if (performance.now() - since < 2000) { window.__blocks.blank += 1; window.__blocks.let_go -= 1; }
      }
      put(key, chunk);
    };
  }
  return true;
}"""


def really_live(library, previews, place, *, laser="488", seconds=1.5, frame=None, each=None) -> None:
    """Live in real time, for a page that watches: four frames a second at ``place``."""
    until_ = time.monotonic() + seconds
    while time.monotonic() < until_:
        at = time.monotonic()
        previews.position(at, place)
        given = frame if frame is not None else specimen.frame_at(place, SHAPE, PIXEL, laser)
        library.preview_frame(at, given, pixel_um=PIXEL, laser=laser, zoom="1x", place=place, rotation=0.0, zeros=(0.0, 0.0, 0.0))
        z, y, x = place
        fov = {"x": [x, x + SHAPE[1] * PIXEL], "y": [y, y + SHAPE[0] * PIXEL], "z": z, "position": [x, y, z]}
        library.viewer.stage(fov)
        library.camera(fov)
        if each is not None:
            each()
        time.sleep(0.25)


def test_preview_as_the_operator_sees_it(pages, viewers):
    view = viewers(ui="simple")
    library = Library(view)
    previews = Previews()
    page, errors = pages.open(view.start(), width=1100, height=700)
    seen = until(lambda: page.evaluate(SWITCH), lambda seen: any(one["on"] for one in seen))
    assert (seen[0]["dimmed"], seen[0]["says"]) == (True, "Preview is not available."), "nothing makes previews yet"

    library.use_previews(previews)
    seen = until(lambda: page.evaluate(SWITCH), lambda seen: not seen[0]["dimmed"])
    assert [(one["on"], one["dimmed"], one["dot"]) for one in seen] == [
        (False, False, False), (False, True, False), (True, False, True),
    ], "Preview can be chosen; Acquiring cannot, with no run going"
    page.click('.segmented.modes button[data-mode="preview"]')
    until(lambda: page.evaluate(SWITCH), lambda seen: seen[0]["on"])
    panel = page.evaluate(PANEL)
    assert panel["preview"] is True and panel["acquisitions"] is False, "its own box stands where the acquisitions stand"
    assert (panel["keep"], panel["plane"], panel["detail"], panel["detailSays"]) == ("1 s", "10 µm", ["4"], "1 pixel in 4")
    assert panel["empty"] == "No preview yet"
    assert page.evaluate(ABOVE) == {"badge": "Preview", "where": None, "follow": None}

    # The operator presses Live.
    place = (0.0, -500.0, -500.0)  # in the middle of the made-up specimen
    previews.live_began()
    library.begin_preview()
    really_live(library, previews, place, seconds=2.0)
    seen = until(lambda: page.evaluate(SWITCH), lambda seen: seen[0]["dot"])
    assert (seen[0]["on"], seen[0]["dot"]) == (True, True), "the green dot: the microscope is in Preview"
    pages.drawn(page, layers=1)
    assert until(lambda: page.evaluate(PICTURE)["lit"], lambda lit: lit > 200) > 200, "the camera's frame is drawn"
    above = until(lambda: page.evaluate(ABOVE), lambda seen: seen["where"])
    assert above == {"badge": "Preview", "where": "x -500 · y -500 · z 0 µm", "follow": "Follow camera"}
    panel = page.evaluate(PANEL)
    assert panel["channels"] == [["488", True]] and panel["empty"] is None, "the laser on the camera carries the word now"
    where = page.evaluate("""() => { const n = window.viewer.navigationState, s = n.position.coordinateSpace.value;
      return Object.fromEntries(Array.from(s.names).map((name, i) => [name, n.position.value[i] * s.scales[i] * 1e6])); }""")
    assert (where["x"], where["y"], where["z"]) == pytest.approx((12.0, 12.0, 0.0), abs=4.1), "the view is on the camera's frame"

    # A setting changed in the box reaches Python.
    page.click('.card.preview .segmented button[data-detail="8"]')
    assert until(lambda: previews.settings.detail, lambda detail: detail == 8) == 8
    assert until(lambda: page.evaluate(PANEL)["detailSays"], lambda words: words == "1 pixel in 8") == "1 pixel in 8"

    # Live stops: the preview stays, the camera is no longer followed.
    previews.live_ended()
    library.end_preview()
    above = until(lambda: page.evaluate(ABOVE), lambda seen: seen["follow"] is None)
    assert above["badge"] == "Preview" and above["follow"] is None
    assert page.evaluate(PANEL)["channels"] == [["488", False]]
    assert page.evaluate(PICTURE)["lit"] > 200, "and the picture is still there"
    assert not errors, errors


def test_a_block_that_is_written_again_is_redrawn_without_the_picture_going_blank(pages, viewers):
    """The frame the camera sees now is renewed a few times a second, and a kept frame is
    written over by a newer one. Each time the page reads those blocks again. The copy
    it shows must stay until the new one is there: the picture may change, never blink."""
    view = viewers(ui="simple")
    library = Library(view)
    previews = Previews(Settings(keep_s=0.25))
    library.use_previews(previews)
    page, errors = pages.open(view.start(), width=1100, height=700)
    place = (0.0, -500.0, -500.0)
    dim = specimen.frame_at(place, SHAPE, PIXEL, "488")
    half = dim.copy()
    half[:, SHAPE[1] // 2 :] = 110  # the right half dark: what was there can be told from what comes
    previews.live_began()
    library.begin_preview()
    really_live(library, previews, place, frame=half, seconds=2.0)
    pages.drawn(page, layers=1)
    before = until(lambda: page.evaluate(PICTURE)["lit"], lambda lit: lit > 100)
    asked = len(pages.chunks_asked(page))
    page.evaluate(WATCH_BLOCKS)

    lit = []
    really_live(library, previews, place, frame=dim, seconds=3.0, each=lambda: lit.append(page.evaluate(PICTURE)["lit"]))
    for _ in range(20):
        lit.append(page.evaluate(PICTURE)["lit"])
        time.sleep(0.05)
    assert len(pages.chunks_asked(page)) > asked, "the blocks that were written again were read again"
    assert min(lit) >= 0.9 * before, f"the picture never went blank or lost a block in between: {before} then {lit}"
    blocks = page.evaluate("() => window.__blocks")
    assert blocks["replaced"] > 0, "blocks the page was drawing were read again"
    assert blocks["blank"] == 0, f"and each stayed until its new copy was there, in the same breath: {blocks}"
    assert lit[-1] > 1.5 * before, "and what is drawn now is the newer frame, whole"
    assert previews.kept >= 2, "the kept frame was written over as well, not only the current one"
    assert not errors, errors


def test_a_page_that_fell_behind_reads_every_block_of_the_preview_again(pages, viewers):
    """The page hears which blocks were written again from a log of the last few hundred
    events. One that fell further behind than that cannot know, and reads them all again."""
    view = viewers(ui="simple")
    library = Library(view)
    previews = Previews()
    library.use_previews(previews)
    page, errors = pages.open(view.start(), width=1100, height=700)
    place = (0.0, -500.0, -500.0)
    whole = specimen.frame_at(place, SHAPE, PIXEL, "488")
    half = whole.copy()
    half[:, SHAPE[1] // 2 :] = 110
    previews.live_began()
    library.begin_preview()
    really_live(library, previews, place, frame=half, seconds=2.0)
    previews.live_ended()
    library.end_preview()
    pages.drawn(page, layers=1)
    before = until(lambda: page.evaluate(PICTURE)["lit"], lambda lit: lit > 100)
    # Both stores are written again, and nobody tells the page: as if it had missed it.
    laser = previews.current.lasers["488"]
    at = laser.kept.index(place)
    laser.kept.write(whole, at)
    laser.now.write(whole, at)
    time.sleep(1.0)
    assert page.evaluate(PICTURE)["lit"] < 1.2 * before, "the page still draws what it had read"
    page.evaluate("() => window.mesospim.catchUp()")
    after = until(lambda: page.evaluate(PICTURE)["lit"], lambda lit: lit > 1.5 * before)
    assert after > 1.5 * before, "caught up: every block was read again"
    assert not errors, errors


def test_fit_and_the_depth_slider_go_by_what_was_explored(pages, viewers):
    view = viewers(ui="simple")
    library = Library(view)
    previews = Previews(Settings(plane_um=50.0))
    library.use_previews(previews)
    page, errors = pages.open(view.start(), width=1100, height=700)
    previews.live_began()
    library.begin_preview()
    for z in (0.0, 50.0, 100.0):
        really_live(library, previews, (z, -500.0, -500.0), seconds=1.3)
    previews.live_ended()
    library.end_preview()
    pages.drawn(page, layers=1)
    assert previews.current.explored_um == {"z": [0.0, 150.0], "y": [-500.0, 524.0], "x": [-500.0, 524.0]}
    slider = until(lambda: page.evaluate(SLIDERS)["slider-z"], lambda seen: seen["max"] == "2")
    assert (slider["min"], slider["max"]) == ("0", "2"), "the three depths that were explored, not all the room the store has"
    assert slider["reading"] == "100.0 µm · 3 / 3", "and it reads the depth of the stage"
    page.click("#fit", force=True)
    page.evaluate("() => window.mesospim.fit()")
    span = page.evaluate("""() => { const n = window.viewer.navigationState, s = n.position.coordinateSpace.value;
      const x = Array.from(s.names).indexOf('x');
      const panel = document.querySelector('.neuroglancer-rendered-data-panel').getBoundingClientRect();
      const umPerPixel = n.zoomFactor.value * n.pose.displayDimensionRenderInfo.value.canonicalVoxelPhysicalSize * 1e6;
      return { centre: n.position.value[x] * s.scales[x] * 1e6, across: panel.width * umPerPixel,
               bounds: (s.bounds.upperBounds[x] - s.bounds.lowerBounds[x]) * s.scales[x] * 1e6 }; }""")
    assert span["centre"] == pytest.approx(12.0, abs=4.1), "Fit frames what was explored"
    assert 1024.0 < span["across"] < 2.5 * 1024.0, f"closely, although the store says it is much larger: {span}"
    assert span["bounds"] > 3 * 1024.0
    assert page.evaluate(VISIBLE, "#status") is True
    assert not errors, errors
