"""A preview: the picture built from the camera's frames while mesoSPIM's Live is on.

``preview.py`` keeps some of the frames that go by and places each at the stage
position it was taken at. Here: the store a preview's image data lives in
(placement, writing over, growing, what the page reads), the grid a frame is fitted
to, and the rule for which frames are kept. Python and numpy only, on a clock the
tests move.
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from mesoSPIM.src.mesospim_viewer import read_store
from mesoSPIM.src.mesospim_viewer.preview import (
    AFTER_ZOOM_S,
    CHUNK,
    COARSER,
    Changes,
    Preview,
    PreviewStore,
    Previews,
    Reading,
    SETTLE_S,
    Settings,
    fit_to_grid,
)

GRID = (10.0, 26.0, 26.0)  # z, y, x in micrometres: a plane every 10 um, one pixel of 6.5 um in four


def a_plane(value: int = 500, shape=(256, 256)) -> np.ndarray:
    plane = np.full(shape, value, np.uint16)
    plane[0, 0] = value + 1  # its first pixel can be told
    return plane


def block_of(store: PreviewStore, file: str, revision: int | None = None) -> np.ndarray:
    return np.frombuffer(store.read(file, revision), "<u2").reshape(store.chunk)


def voxel(store: PreviewStore, place: tuple[int, int, int]) -> int:
    """The value at one voxel of the grid, read the way the page reads it: by the
    file of its block, counted from the store's own corner."""
    z, y, x = place
    cz, cy, cx = store.chunk
    first = [store.low[a] // store.chunk[a] for a in range(3)]
    file = f"0/0/0/{z // cz - first[0]}/{y // cy - first[1]}/{x // cx - first[2]}"
    body = store.read(file)
    if body is None:
        return 0
    return int(np.frombuffer(body, "<u2").reshape(store.chunk)[z % cz, y % cy, x % cx])


# -- the store ------------------------------------------------------------------------------


def test_a_plane_is_put_where_the_stage_was():
    store = PreviewStore(GRID)
    assert store.read(".zattrs") is None, "nothing yet: no store for the page to read"
    place = store.index((250.0, 2600.0, -5200.0))  # z, y, x in micrometres
    assert place == (25, 100, -200), "counted in whole voxels from zero micrometres"
    files, grew = store.write(a_plane(), place)
    assert grew is True, "the first plane makes the store"
    assert voxel(store, (25, 100, -200)) == 501 and voxel(store, (25, 355, 55)) == 500
    assert voxel(store, (24, 100, -200)) == 0 and voxel(store, (25, 99, -200)) == 0, "and nothing beside it"
    assert store.written_um == {"z": [250.0, 260.0], "y": [2600.0, 2600.0 + 256 * 26.0], "x": [-5200.0, -5200.0 + 256 * 26.0]}
    # A plane of 256 x 256 voxels that does not start at a block's corner lies in nine
    # blocks of 128 x 128, and in two blocks of the smaller copy.
    assert len([file for file in files if file.startswith("0/")]) == 9
    assert len([file for file in files if file.startswith("1/")]) == 2
    assert all(store.read(file) is not None and len(store.read(file)) == 2 * np.prod(CHUNK) for file in files)


def test_the_page_reads_it_as_an_ome_zarr_store_in_two_sizes(tmp_path):
    store = PreviewStore(GRID)
    store.write(a_plane(), store.index((250.0, 2600.0, -5200.0)))
    described = json.loads(store.read(".zattrs"))["multiscales"][0]
    assert [axis["name"] for axis in described["axes"]] == ["t", "c", "z", "y", "x"]
    fine, coarse = described["datasets"]
    assert fine["coordinateTransformations"][0]["scale"] == [1.0, 1.0, 10.0, 26.0, 26.0]
    assert coarse["coordinateTransformations"][0]["scale"] == [1.0, 1.0, 40.0, 104.0, 104.0]
    array = json.loads(store.read("0/.zarray"))
    assert array["chunks"] == [1, 1, *CHUNK] and array["dtype"] == "<u2" and array["compressor"] is None
    low = fine["coordinateTransformations"][1]["translation"]
    assert [low[2] / 10.0, low[3] / 26.0, low[4] / 26.0] == list(store.low), "it says where its corner lies"
    small = json.loads(store.read("1/.zarray"))
    assert small["shape"][2:] == [size // factor for size, factor in zip(array["shape"][2:], COARSER)]
    # The viewer's own reader takes it for what it is.
    for name in (".zgroup", ".zattrs", "0/.zarray", "1/.zarray"):
        target = tmp_path / "preview.ome.zarr" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(store.read(name))
    read = read_store(tmp_path / "preview.ome.zarr")
    assert [axis.name for axis in read.axes] == ["t", "c", "z", "y", "x"] and list(read.scale[2:]) == [10.0, 26.0, 26.0]


def test_the_newest_plane_writes_over_what_was_there():
    store = PreviewStore(GRID)
    store.write(a_plane(500), (5, 0, 0))
    before = store.bytes
    files, grew = store.write(a_plane(900, shape=(128, 128)), (5, 64, 64))
    assert grew is False and store.bytes == before, "no new blocks: the same voxels"
    assert voxel(store, (5, 64, 64)) == 901 and voxel(store, (5, 100, 100)) == 900, "the newer plane where it lies"
    assert voxel(store, (5, 0, 0)) == 501 and voxel(store, (5, 200, 200)) == 500, "the older one around it"
    assert len([file for file in files if file.startswith("0/")]) == 4, "only the blocks it touched are named"


def test_the_smaller_copy_is_kept_up_with_every_plane():
    store = PreviewStore(GRID)
    store.write(a_plane(500), (4, 0, 0))
    first = [store.low[a] // (COARSER[a] * CHUNK[a]) for a in range(3)]
    small = block_of(store, f"1/0/0/{-first[0]}/{-first[1]}/{-first[2]}")
    assert small[1, 0, 0] == 501 and small[1, 63, 63] == 500, "plane 4 of the grid is plane 1 of the copy"
    assert small[1, 64, 64] == 0 and small[0].max() == 0
    store.write(a_plane(900), (6, 0, 0))  # another plane of the same four
    small = block_of(store, f"1/0/0/{-first[0]}/{-first[1]}/{-first[2]}")
    assert small[1, 0, 0] == 901, "the newest of the four planes it stands for"


def test_the_store_grows_when_the_stage_goes_on_and_the_page_before_is_still_answered():
    store = PreviewStore(GRID)
    files, _ = store.write(a_plane(500), (0, 0, 0))
    was = Reading(store)
    low, high = store.low, store.high
    assert all(low[a] <= 0 and high[a] >= 256 for a in (1, 2)) and low[0] <= 0 < high[0], "with room around the first plane"
    _, grew = store.write(a_plane(600), (0, 0, 200))
    assert grew is False and store.revision == was.revision, "within that room nothing changes for the page"
    _, grew = store.write(a_plane(700), (0, 0, -3000))  # far to the left
    assert grew is True and store.revision == was.revision + 1
    assert store.low[2] <= -3000 and store.low[2] % (CHUNK[2] * COARSER[2]) == 0 and store.high == high
    assert voxel(store, (0, 0, 0)) == 501 and voxel(store, (0, 0, -3000)) == 701, "all of it is still there"
    # A page that has not been given the grown store yet reads the blocks under their old names.
    assert block_of(store, files[0], was.revision)[0].max() >= 500 and was.read(files[0]) is not None
    assert was.read(".zattrs") is None, "but not the old description: there is a new one"
    now = Reading(store)
    assert now.read(".zattrs") is not None and now.revision == store.revision


def test_driving_on_in_one_direction_makes_the_store_grow_only_now_and_then():
    store = PreviewStore(GRID)
    for z in range(0, 4000, 1):  # 40 mm in depth, a plane every 10 um
        store.write(a_plane(shape=(8, 8)), (z, 0, 0))
    assert store.revision <= 12, f"it grew {store.revision} times"
    assert store.written[1][0] == 4000


def test_clearing_takes_the_planes_away_and_names_their_files():
    store = PreviewStore(GRID, chunk=(1, 128, 128))
    files, _ = store.write(a_plane(), (3, 0, 0))
    gone = store.clear()
    assert sorted(gone) == sorted(files) and store.bytes == 0 and store.written is None
    assert all(store.read(file) is None for file in files)
    assert store.read(".zattrs") is not None, "the store itself stays, for the page to keep"


# -- a frame on the grid --------------------------------------------------------------------


def test_a_frame_at_another_zoom_is_fitted_to_the_grid():
    frame = np.arange(64, dtype=np.uint16).reshape(8, 8)
    assert fit_to_grid(frame, 26.0, (26.0, 26.0)) is frame, "the grid's own pixel size: as it is"
    # Zoomed in twice: pixels half the size. The frame covers half as many voxels each way.
    closer = fit_to_grid(frame, 13.0, (26.0, 26.0))
    assert closer.shape == (4, 4) and closer[0, 0] == frame[1, 1] and closer[3, 3] == frame[7, 7]
    # Zoomed out twice: pixels twice the size. It covers twice as many voxels each way.
    wider = fit_to_grid(frame, 52.0, (26.0, 26.0))
    assert wider.shape == (16, 16) and wider[0, 0] == wider[1, 1] == frame[0, 0] and wider[15, 15] == frame[7, 7]


def test_a_zoom_change_keeps_the_place_and_changes_the_area():
    preview = Preview(grid_um=26.0, settings=Settings(), started=0.0)
    changes = Changes()
    preview.keep("488", a_plane(500, shape=(128, 128)), 26.0, (0.0, 0.0, 0.0), changes)
    assert preview.explored_um["x"] == [0.0, 128 * 26.0]
    # Zoomed in twice at the same stage position: the same corner, half the area.
    preview.keep("488", a_plane(900, shape=(128, 128)), 13.0, (0.0, 0.0, 0.0), changes)
    store = preview.lasers["488"].kept
    assert voxel(store, (0, 0, 0)) == 900 and voxel(store, (0, 63, 63)) == 900, "the newer frame, on 64 x 64 voxels"
    assert voxel(store, (0, 64, 64)) == 500 and voxel(store, (0, 127, 127)) == 500, "the older one around it"
    assert preview.explored_um["x"] == [0.0, 128 * 26.0]


# -- one preview: lasers ----------------------------------------------------------------------


def test_a_second_laser_is_a_channel_of_its_own_and_writes_over_nothing():
    preview = Preview(grid_um=26.0, settings=Settings(plane_um=10.0), started=0.0)
    assert preview.voxel_um == GRID and preview.explored_um is None
    changes = Changes()
    preview.keep("488", a_plane(500), 26.0, (100.0, 0.0, 0.0), changes)
    preview.keep("561", a_plane(900), 26.0, (100.0, 0.0, 0.0), changes)
    assert changes.lasers == ["488", "561"], "each laser is told when it is first used"
    assert list(preview.lasers) == ["488", "561"]
    assert voxel(preview.lasers["488"].kept, (10, 0, 0)) == 501, "the first laser's frame is still there"
    assert voxel(preview.lasers["561"].kept, (10, 0, 0)) == 901
    preview.keep("561", a_plane(700), 26.0, (300.0, 0.0, 2600.0), changes)
    assert preview.explored_um == {"z": [100.0, 310.0], "y": [0.0, 256 * 26.0], "x": [0.0, 2600.0 + 256 * 26.0]}, (
        "the box of everything kept, over all lasers"
    )


def test_the_frame_the_camera_sees_now_is_shown_without_being_kept():
    preview = Preview(grid_um=26.0, settings=Settings(), started=0.0)
    changes = Changes()
    preview.show_now("488", a_plane(500), 26.0, (0.0, 0.0, 0.0), changes)
    now = preview.lasers["488"].now
    assert voxel(now, (0, 0, 0)) == 501 and preview.on_camera == "488"
    assert preview.explored_um is None and preview.lasers["488"].kept.written is None, "nothing is kept by it"
    assert preview.lasers["488"].window is not None, "the first frame suggests a contrast"
    # The stage moves: the frame is shown at the new place, and no longer at the old one.
    later = Changes()
    preview.show_now("488", a_plane(600), 26.0, (50.0, 0.0, 26.0 * 300), later)
    assert voxel(now, (0, 0, 0)) == 0 and voxel(now, (5, 0, 300)) == 601
    named = later.files[("488", "now")]
    assert len(named) == len(set(named)) and any(file.startswith("0/") for file in named)
    # Another laser comes on: the last frame of the one before goes.
    preview.show_now("561", a_plane(700), 26.0, (50.0, 0.0, 26.0 * 300), Changes())
    assert now.written is None and preview.on_camera == "561"
    assert voxel(preview.lasers["561"].now, (5, 0, 300)) == 701


# -- which frames are kept ----------------------------------------------------------------------


class Drive:
    """A pretend stage and camera: four frames a second, and the stage read with each."""

    def __init__(self, **settings) -> None:
        self.previews = Previews(Settings(**settings))
        self.previews.live_began()
        self.at = 0.0
        self.place = [0.0, 0.0, 0.0]  # z, y, x
        self.kept: list[tuple[float, ...]] = []
        self.said: list[Changes] = []

    def frames(self, count: int, *, move=(0.0, 0.0, 0.0), value: int = 500, **about) -> None:
        for _ in range(count):
            self.at += 0.25
            self.place = [now + step for now, step in zip(self.place, move)]
            self.previews.position(self.at - 0.05, tuple(self.place))
            about = {"pixel_um": 26.0, "laser": "488", "zoom": "1x", **about}
            changes = self.previews.frame(self.at, a_plane(value, shape=(64, 64)), place=tuple(self.place), **about)
            self.said.append(changes)
            if changes.kept:
                self.kept.append(self.previews._kept_place)

    @property
    def store(self) -> PreviewStore:
        return self.previews.current.lasers["488"].kept


def test_the_first_frame_at_rest_is_kept_once_the_stage_is_seen_to_stand_still():
    drive = Drive()
    drive.frames(1)
    assert drive.said[0].began is True and drive.previews.kept == 0, "a new preview; nothing kept at once"
    assert drive.previews.current.lasers["488"].now.written is not None, "but the frame is on screen"
    drive.frames(2)
    assert drive.previews.kept == 1 and drive.kept == [(0.0, 0.0, 0.0)], f"kept {SETTLE_S} s later"


def test_a_frame_is_kept_whenever_the_stage_has_moved_by_a_plane():
    drive = Drive(plane_um=10.0, keep_s=100.0)
    drive.frames(4)
    drive.frames(40, move=(2.0, 0.0, 0.0))  # 8 um a second in depth, for 80 um
    drive.frames(4)
    depths = [place[0] for place in drive.kept]
    assert depths[0] == 0.0 and depths[-1] >= 70.0
    assert all(10.0 <= b - a <= 16.0 for a, b in zip(depths, depths[1:])), f"a plane every 10 um or so: {depths}"
    assert drive.store.written[1][0] - drive.store.written[0][0] >= 8, "which adds planes to the preview"
    # The same sideways: x and y count like z.
    sideways = Drive(plane_um=10.0, keep_s=100.0)
    sideways.frames(4)
    sideways.frames(20, move=(0.0, 0.0, 3.0))
    sideways.frames(4)
    assert len(sideways.kept) >= 4 and sideways.kept[-1][2] > 40.0


def test_time_renews_the_frame_at_the_same_place_and_adds_nothing():
    drive = Drive(plane_um=10.0, keep_s=1.0)
    drive.frames(8, value=500)
    assert voxel(drive.store, (0, 1, 1)) == 500
    size, written = drive.store.bytes, drive.store.written
    # The stage creeps by a little, less than a plane, and the laser is turned up.
    drive.frames(12, move=(0.3, 0.0, 0.0), value=900)
    assert drive.previews.kept >= 3, "kept again about once a second"
    assert voxel(drive.store, (0, 1, 1)) == 900, "the newer frame shows"
    assert drive.store.bytes == size and drive.store.written == written, "in the same voxels: no data is added"
    # "Keep a frame every" applies at once.
    drive.previews.set(keep_s=10.0)
    kept = drive.previews.kept
    drive.frames(12, value=950)
    assert drive.previews.kept <= kept + 1


def test_a_frame_taken_during_a_fast_move_is_passed_over():
    drive = Drive(plane_um=10.0, keep_s=1.0)
    drive.frames(4)
    kept = len(drive.kept)
    drive.frames(8, move=(250.0, 0.0, 0.0))  # 1 mm a second: 2 mm in all
    assert len(drive.kept) == kept, "none of them: the stage was not where it was last read"
    assert drive.previews.passed_over > 0
    drive.frames(4)
    assert len(drive.kept) == kept + 1 and drive.kept[-1][0] == 2000.0, "the frame at the place it stopped at is kept"
    written = drive.store.written
    assert written[0][0] == 0 and written[1][0] == 201, "a gap is left between: nothing was made up for it"
    assert voxel(drive.store, (100, 1, 1)) == 0


def test_another_laser_is_kept_at_once_and_beside_the_first():
    drive = Drive(plane_um=10.0, keep_s=100.0)
    drive.frames(4, value=500)
    drive.frames(4, value=900, laser="561")
    assert drive.previews.kept == 2 and list(drive.previews.current.lasers) == ["488", "561"]
    assert voxel(drive.store, (0, 1, 1)) == 500
    assert voxel(drive.previews.current.lasers["561"].kept, (0, 1, 1)) == 900
    assert any(changes.lasers == ["561"] for changes in drive.said)


def test_frames_are_passed_over_while_the_zoom_changes():
    drive = Drive(plane_um=10.0, keep_s=0.25)
    drive.frames(4)
    kept = drive.previews.kept
    drive.previews.zoom_changing(True, drive.at)
    drive.frames(6, value=900)
    assert drive.previews.kept == kept, "mesoSPIM moves the focus away meanwhile: not a picture of this place"
    drive.previews.zoom_changing(False, drive.at)
    drive.frames(int(AFTER_ZOOM_S / 0.25) + 4, value=900, zoom="2x", pixel_um=13.0)
    assert drive.previews.kept > kept
    assert voxel(drive.store, (0, 1, 1)) == 900 and voxel(drive.store, (0, 40, 40)) == 500, (
        "at the new zoom the frame covers a smaller area, at the same place"
    )
    # A zoom that simply reads differently from one frame to the next is noticed too.
    other = Drive(plane_um=10.0, keep_s=0.25)
    other.frames(4)
    kept = other.previews.kept
    other.frames(2, zoom="2x", pixel_um=13.0)
    assert other.previews.kept == kept


# -- when a new preview begins --------------------------------------------------------------------


def test_each_start_of_live_begins_a_new_empty_preview():
    drive = Drive()
    drive.frames(4)
    first = drive.previews.current
    drive.previews.live_ended()
    assert drive.previews.current is first, "stopping Live leaves the preview as it is"
    assert not drive.previews.frame(drive.at + 1, a_plane(), pixel_um=26.0, laser="488", zoom="1x", place=(0.0, 0.0, 0.0))
    drive.previews.live_began()
    drive.frames(1)
    assert drive.previews.current is not first and drive.said[-1].began is True
    assert drive.previews.current.explored_um is None


def test_a_rotation_begins_a_new_preview_and_a_small_wobble_does_not():
    drive = Drive()
    drive.frames(4, rotation=10.0)
    first = drive.previews.current
    drive.frames(4, rotation=10.05)
    assert drive.previews.current is first
    drive.frames(1, rotation=55.0)
    assert drive.previews.current is not first and drive.said[-1].began is True
    assert drive.previews.current.rotation == 55.0


def test_zeroing_an_axis_begins_a_new_preview():
    """After a zeroing the same x, y and z no longer mean the same place in the specimen."""
    drive = Drive()
    drive.frames(4, zeros=(0.0, 0.0, 0.0))
    first = drive.previews.current
    # One frame that shows another zero is not believed: during a move the two
    # positions a zero is worked out from are not read in the same instant.
    drive.frames(1, zeros=(0.0, 0.0, 80.0))
    drive.frames(2, zeros=(0.0, 0.0, 0.0))
    assert drive.previews.current is first
    drive.frames(2, zeros=(0.0, 0.0, -1500.0))
    assert drive.previews.current is not first, "two frames in a row: the operator has zeroed x"
    second = drive.previews.current
    drive.frames(3, zeros=(0.0, 0.0, 0.0))
    assert drive.previews.current is not second, "and un-zeroing begins another"


# -- the settings ------------------------------------------------------------------------------


def test_detail_and_plane_distance_apply_from_the_next_preview():
    drive = Drive(detail=4, plane_um=10.0)
    assert drive.previews.thinning(6.5) == 4, "before the first frame: the detail that is set"
    drive.frames(4)
    grid = drive.previews.current.voxel_um
    said = drive.previews.set(detail=8, plane_um=25.0, keep_s=2.0)
    assert (said.detail, said.plane_um, said.keep_s) == (8, 25.0, 2.0)
    assert drive.previews.current.voxel_um == grid, "the grid of a preview cannot change once it exists"
    assert drive.previews.thinning(6.5) == 4, "so frames are still thinned for this preview's grid"
    assert drive.previews.thinning(3.25) == 8, "zoomed in twice, twice as many pixels fall on a voxel"
    assert drive.previews.thinning(13.0) == 2 and drive.previews.thinning(52.0) == 1
    assert drive.previews.current.settings.keep_s == 2.0, "the time between kept frames applies at once"
    drive.previews.live_began()
    assert drive.previews.thinning(6.5) == 8
    drive.frames(1, pixel_um=52.0)
    assert drive.previews.current.voxel_um == (25.0, 52.0, 52.0)


def test_settings_are_brought_into_the_range_the_panel_offers():
    said = Previews().set(detail=5, plane_um=0.0, keep_s=1000.0, something_else=3)
    assert said.detail in (4, 8) and said.plane_um == 1.0 and said.keep_s == 10.0
    assert Previews().set(detail=True, keep_s="soon").detail == 4, "what is not a number is passed over"


def test_nothing_is_taken_in_while_live_is_off():
    previews = Previews()
    assert previews.wants_frame(1.0) is False
    assert not previews.frame(1.0, a_plane(), pixel_um=26.0, laser="488", zoom="1x", place=(0.0, 0.0, 0.0))
    assert previews.current is None
    previews.live_began()
    assert previews.wants_frame(1.0) is True
    previews.frame(1.0, a_plane(), pixel_um=26.0, laser="488", zoom="1x", place=(0.0, 0.0, 0.0))
    assert previews.wants_frame(1.1) is False and previews.wants_frame(1.3) is True, "a few frames a second"
