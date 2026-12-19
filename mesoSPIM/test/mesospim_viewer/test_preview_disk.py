"""Previews on disk: saved as they are made, found again, kept within a limit.

A preview is written to its own folder while Live is on, block by block, by a thread
of its own. The page is always answered from memory. Here: the files of one store,
a preview that is found and looked at again after a restart, the limit for all
previews together, removing one, a folder that cannot be written, and closing. Then
what the library and the page make of it: the list of previews in the panel.

Python and numpy only, except the last tests, which open the built page in a headless
Chromium and are skipped without one.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import numpy as np
import pytest

from mesoSPIM.src.mesoSPIM_VolumeViewer import PREVIEW_NEEDS_A_FOLDER, PREVIEW_SWITCHED_OFF, preview_settings
from mesoSPIM.src.mesospim_viewer import Library, read_store
from mesoSPIM.src.mesospim_viewer.preview import (
    ABOUT_FILE,
    CHUNK,
    DISK_BLOCKS,
    Preview,
    PreviewFolder,
    PreviewStore,
    Previews,
    Reading,
    Settings,
)
from mesoSPIM.src.mesospim_viewer.watch import PREVIEW
from types import SimpleNamespace

from .conftest import WHERE
from .test_modes import SWITCH
from .test_preview import GRID, a_plane, voxel
from .test_preview_mode import live, preview_sources, really_live, said
from .tools import post, until

BLOCK = 2 * int(np.prod(CHUNK))  # bytes


def saved(store: PreviewStore) -> int:
    """Write every changed block of a store to its file; how many there were."""
    count = 0
    while store.save_one():
        count += 1
    return count


def files_of(folder: Path) -> list[Path]:
    return [path for path in folder.rglob("*") if path.is_file()]


def not_open_anywhere(folder: Path) -> bool:
    """Whether no file below a folder is held open. On Windows a folder with an open
    file in it cannot be renamed; elsewhere this says nothing, and is taken as true."""
    moved = folder.with_name(folder.name + "_moved")
    try:
        os.rename(folder, moved)
    except OSError:
        return False
    os.rename(moved, folder)
    return True


class Drive:
    """A pretend stage and camera feeding previews that are saved in ``folder``."""

    def __init__(self, folder, *, limit_gb: float = 200.0, **settings) -> None:
        self.previews = Previews(Settings(**settings), folder=folder, disk_limit_gb=limit_gb)
        self.at = 0.0
        self.said = []

    def live(self, *, at=(0.0, 0.0, 0.0), frames: int = 4, laser: str = "488", value: int = 500, shape=(64, 64)):
        """Press Live, stand at a place for a moment, and stop: one preview with one kept frame."""
        self.previews.live_began()
        self.frames(at=at, frames=frames, laser=laser, value=value, shape=shape)
        self.previews.live_ended()
        return self.previews.current

    def frames(self, *, at=(0.0, 0.0, 0.0), frames: int = 4, laser: str = "488", value: int = 500, shape=(64, 64)) -> None:
        for _ in range(frames):
            self.at += 0.25
            self.previews.position(self.at - 0.05, at)
            self.said.append(self.previews.frame(
                self.at, a_plane(value, shape=shape), pixel_um=26.0, laser=laser, zoom="1x", place=at
            ))


# -- one store on disk ---------------------------------------------------------------------


def test_a_changed_block_is_saved_to_a_file_of_its_own(tmp_path):
    store = PreviewStore(GRID, folder=tmp_path / "488.zarr")
    store.describe_on_disk()
    files, _ = store.write(a_plane(), store.index((250.0, 2600.0, -5200.0)))
    assert store.unsaved == len(files) == 11, "nine blocks of the grid and two of the smaller copy"
    assert saved(store) == 11 and store.unsaved == 0
    on_disk = [path for path in files_of(tmp_path / "488.zarr") if not path.name.startswith(".")]
    assert len(on_disk) == 11 and all(path.stat().st_size == BLOCK for path in on_disk)
    assert store.bytes == 11 * BLOCK
    # A block keeps its file name whatever is explored later: counted from a corner far below zero.
    key = (0, 25 // CHUNK[0], 100 // CHUNK[1], -200 // CHUNK[2])
    assert store.path_of(key) == tmp_path / "488.zarr" / "0" / "0" / "0" / str(DISK_BLOCKS + 1) / str(DISK_BLOCKS) / str(DISK_BLOCKS - 2)
    assert store.path_of(key).is_file()
    store.write(a_plane(900), (25, 100, -40000))  # far away: the store grows, as the page sees it
    saved(store)
    assert store.path_of(key).is_file(), "and the files from before are where they were"


def test_on_disk_it_is_an_ome_zarr_store_any_reader_can_open(tmp_path):
    store = PreviewStore(GRID, folder=tmp_path / "488.ome.zarr")
    store.describe_on_disk()
    place = store.index((250.0, 2600.0, -5200.0))
    store.write(a_plane(), place)
    saved(store)
    read = read_store(tmp_path / "488.ome.zarr")  # the viewer's own reader, as for any dataset
    assert [axis.name for axis in read.axes] == ["t", "c", "z", "y", "x"] and list(read.scale[2:]) == list(GRID)
    described = json.loads((tmp_path / "488.ome.zarr" / ".zattrs").read_text())["multiscales"][0]
    corner = described["datasets"][0]["coordinateTransformations"][1]["translation"][2:]
    assert corner == [-DISK_BLOCKS * CHUNK[a] * GRID[a] for a in range(3)], "it says where its first voxel lies"
    # The voxel of the plane's first pixel, found the way a reader finds it: from that corner.
    at = [place[a] + DISK_BLOCKS * CHUNK[a] for a in range(3)]
    file = tmp_path / "488.ome.zarr" / "0" / "0" / "0" / str(at[0] // CHUNK[0]) / str(at[1] // CHUNK[1]) / str(at[2] // CHUNK[2])
    block = np.frombuffer(file.read_bytes(), "<u2").reshape(CHUNK)
    assert block[at[0] % CHUNK[0], at[1] % CHUNK[1], at[2] % CHUNK[2]] == 501


def test_saved_blocks_are_let_go_from_memory_and_read_back_when_wanted(tmp_path):
    store = PreviewStore(GRID, folder=tmp_path / "488.zarr", cache_bytes=2 * BLOCK)
    store.describe_on_disk()
    for z in range(0, 96, 16):  # six blocks deep
        store.write(a_plane(500 + z, shape=(64, 64)), (z, 0, 0))
    assert len(store._blocks) == 8, "six blocks of the grid and two of the smaller copy: nothing is let go before it is on disk"
    saved(store)
    assert len(store._blocks) <= 2, "saved: only the blocks used last stay in memory"
    assert store.bytes == 8 * BLOCK, "the store is as large as before"
    assert [voxel(store, (z, 1, 1)) for z in range(0, 96, 16)] == [500 + z for z in range(0, 96, 16)], "read back from their files"
    # Writing into a block that was let go takes it up again, with what it held.
    store.write(a_plane(900, shape=(32, 32)), (0, 0, 0))
    assert voxel(store, (0, 1, 1)) == 900 and voxel(store, (0, 40, 40)) == 500


def test_a_block_changed_again_while_it_is_being_saved_is_saved_again(tmp_path):
    store = PreviewStore(GRID, folder=tmp_path / "488.zarr")
    store.describe_on_disk()
    store.write(a_plane(500, shape=(64, 64)), (0, 0, 0))
    stock = Path.write_bytes
    changed = []

    def write_and_change(path, body):
        written = stock(path, body)
        if not changed and "0" in path.parts and path.suffix == "":
            changed.append(path)
            store.write(a_plane(900, shape=(64, 64)), (0, 0, 0))  # a newer frame lands meanwhile
        return written

    Path.write_bytes = write_and_change
    try:
        assert store.save_one() is True
    finally:
        Path.write_bytes = stock
    assert store.unsaved == 2, "the block that was being written is still to be saved, with the newer frame"
    saved(store)
    again = PreviewStore.opened(tmp_path / "488.zarr", GRID, store.about())
    assert voxel(again, (0, 1, 1)) == 900


def test_a_store_is_opened_again_from_its_folder(tmp_path):
    store = PreviewStore(GRID, folder=tmp_path / "488.zarr")
    store.describe_on_disk()
    store.write(a_plane(500), (25, 100, -200))
    store.write(a_plane(700), (40, 100, 3000))
    saved(store)
    again = PreviewStore.opened(tmp_path / "488.zarr", GRID, json.loads(json.dumps(store.about())))
    assert again.written == store.written and again.written_um == store.written_um and again.bytes == store.bytes
    assert voxel(again, (25, 100, -200)) == 501 and voxel(again, (40, 355, 3255)) == 700 and voxel(again, (26, 100, -200)) == 0
    reading = Reading(again)
    assert reading.read(".zattrs") is not None, "the page is given it like any other"
    low = json.loads(reading.read(".zattrs"))["multiscales"][0]["datasets"][0]["coordinateTransformations"][1]["translation"]
    assert low[2] / GRID[0] <= 25 and low[4] / GRID[2] <= -200, "as large as what was explored, and no larger than needed"
    assert again.write(a_plane(900), (25, 100, -200)) == ([], False) and voxel(again, (25, 100, -200)) == 501, (
        "an earlier preview is looked at, not added to"
    )
    # A file that was cut short (the PC lost power) is taken as not there.
    victim = store.path_of((0, 25 // CHUNK[0], 100 // CHUNK[1], -200 // CHUNK[2]))
    victim.write_bytes(b"half")
    once_more = PreviewStore.opened(tmp_path / "488.zarr", GRID, store.about())
    assert voxel(once_more, (25, 100, -200)) == 0


# -- a preview is saved as it is made, and found again --------------------------------------------


def test_a_preview_is_saved_in_a_folder_of_its_own_named_by_its_start(tmp_path):
    drive = Drive(tmp_path / "previews")
    preview = drive.live(at=(100.0, 0.0, 0.0))
    assert preview.folder.parent == tmp_path / "previews" and preview.name == preview.folder.name
    assert time.strftime("%Y-%m-%d_", time.localtime(preview.started)) in preview.name
    assert (preview.folder / ABOUT_FILE).is_file(), "said from its first frame on: it is listed, and found after a crash"
    assert drive.previews.flush() is True and preview.unsaved == 0
    about = json.loads((preview.folder / ABOUT_FILE).read_text())
    assert about["lasers"]["488"]["folder"] == "488.zarr" and (preview.folder / "488.zarr" / ".zattrs").is_file()
    assert about["plane_um"] == 10.0 and about["detail"] == 4 and about["zoom"] == "1x"
    assert about["explored_um"] == preview.explored_um and about["bytes"] == preview.kept_bytes == 2 * BLOCK
    blocks = [path for path in files_of(preview.folder / "488.zarr") if not path.name.startswith(".")]
    assert len(blocks) == 2, "the frame that was kept; the frame the camera sees now is not saved"
    # Two previews begun within the same second get folders of their own.
    second = drive.live()
    assert second.folder != preview.folder and second.folder.parent == preview.folder.parent


def test_the_writing_thread_saves_by_itself_while_live_is_on(tmp_path):
    drive = Drive(tmp_path / "previews")
    drive.previews.live_began()
    drive.frames(frames=4)
    preview = drive.previews.current
    assert until(lambda: preview.unsaved == 0, timeout_s=5.0), "written a moment after it was kept, with nobody asking"
    assert until(lambda: json.loads((preview.folder / ABOUT_FILE).read_text())["bytes"] == 2 * BLOCK, timeout_s=6.0), (
        "and preview.json is brought up to date"
    )
    assert drive.previews.close() is True
    assert not drive.previews._writer.is_alive(), "closing stops the thread"
    assert not_open_anywhere(tmp_path / "previews"), "and no file is left open"


def test_previews_are_found_again_after_a_restart(tmp_path):
    drive = Drive(tmp_path / "previews", plane_um=10.0)
    first = drive.live(at=(100.0, 0.0, 0.0), value=500)
    time.sleep(0.01)
    second = drive.live(at=(0.0, 0.0, 3328.0), value=700, laser="561")
    drive.previews.close()

    again = Previews(folder=tmp_path / "previews")  # mesoSPIM is started again
    listed = again.listing()
    assert [one["name"] for one in listed] == [second.name, first.name], "the newest first"
    assert listed[1]["lasers"] == ["488"] and listed[0]["lasers"] == ["561"] and listed[0]["bytes"] == 2 * BLOCK
    assert all(one["now"] is False and one["shown"] is False for one in listed), "none is being made"
    assert again.shown is None
    assert again.select(first.name) is True
    looked_at = again.shown
    assert looked_at.opened and looked_at.name == first.name and looked_at.explored_um == first.explored_um
    assert looked_at.voxel_um == first.voxel_um and looked_at.lasers["488"].window == first.lasers["488"].window
    assert voxel(looked_at.lasers["488"].kept, (10, 0, 0)) == 501, "its image data, read from disk"
    assert looked_at.lasers["488"].now is None, "the camera is not on an earlier preview"
    assert [one["shown"] for one in again.listing()] == [False, True]
    assert again.select("no such preview") is False and again.shown is looked_at
    # Live begins a new one, which is then the one shown.
    again.live_began()
    assert again.shown is None
    again.close()


def test_a_folder_that_is_not_a_preview_is_passed_over(tmp_path):
    root = tmp_path / "previews"
    (root / "holiday pictures").mkdir(parents=True)
    (root / "2026-01-01_10-00-00").mkdir()
    (root / "2026-01-01_10-00-00" / ABOUT_FILE).write_text("{ not json")
    assert Previews(folder=root).listing() == []
    with pytest.raises(ValueError):
        Preview.open(root / "holiday pictures")


# -- the limit for all previews together -------------------------------------------------------------


def megabytes(count: float) -> float:
    return count * BLOCK / 1e9  # as gigabytes, in blocks: a kept frame of these tests is two blocks


def test_over_the_limit_the_oldest_preview_is_removed(tmp_path):
    drive = Drive(tmp_path / "previews", limit_gb=megabytes(5))  # room for two previews of two blocks, not three
    names = []
    for value in (500, 600, 700):
        names.append(drive.live(value=value).name)
        drive.previews.flush()
        time.sleep(0.01)
    listed = [one["name"] for one in drive.previews.listing()]
    assert listed == [names[2], names[1]], "the oldest is gone from the list"
    assert until(lambda: not (tmp_path / "previews" / names[0]).exists() and not list((tmp_path / "previews").glob("*.removing")),
                 timeout_s=5.0), "and from disk"
    assert drive.previews.on_disk() == (4 * BLOCK, int(megabytes(5) * 1e9))
    drive.previews.close()


def test_the_current_preview_is_never_removed_and_says_when_it_alone_is_full(tmp_path):
    drive = Drive(tmp_path / "previews", limit_gb=megabytes(3), keep_s=100.0)
    earlier = drive.live().name
    drive.previews.flush()
    drive.previews.live_began()
    # A block of the grid for every 160 um of depth, and one of the smaller copy for all
    # of them: at the third depth the limit of three blocks is reached.
    for z in (0.0, 200.0, 400.0, 600.0):
        drive.frames(at=(z, 0.0, 0.0), frames=4)
    current = drive.previews.current
    assert current.full is True and current.kept_bytes == 3 * BLOCK, "it stops adding at the limit"
    sentence = drive.previews.said[1]
    assert "keeps no more frames" in sentence and "Raise the limit" in sentence and "current frame is still shown" in sentence
    assert current.lasers["488"].now.written is not None, "the camera's current frame is still shown"
    drive.previews.flush()
    assert [one["name"] for one in drive.previews.listing()] == [current.name], "the earlier one made way; the current one stays"
    assert current.folder.is_dir() and until(lambda: not (tmp_path / "previews" / earlier).exists(), timeout_s=5.0)
    # The operator raises the limit: it goes on.
    kept = drive.previews.kept
    drive.previews.set_limit(1.0)
    drive.frames(at=(800.0, 0.0, 0.0), frames=4)
    assert current.full is False and drive.previews.kept == kept + 1
    drive.previews.close()


def test_the_limit_the_operator_chose_is_remembered_in_the_folder(tmp_path):
    folder = PreviewFolder(tmp_path / "previews", 200)
    assert folder.limit_gb == 200.0 and folder.limit_bytes == 200_000_000_000, "the configuration's, until the operator says"
    assert folder.set_limit(50) == 50.0
    assert PreviewFolder(tmp_path / "previews", 200).limit_gb == 50.0, "also after mesoSPIM was started again"
    assert folder.set_limit(0.001) == 1.0, "not less than a gigabyte"
    assert PreviewFolder(tmp_path / "elsewhere", "a lot").limit_gb == 200.0, "a default that is no number is passed over"


# -- removing one --------------------------------------------------------------------------------------


def test_an_earlier_preview_is_removed_from_disk_and_the_current_one_cannot_be(tmp_path):
    drive = Drive(tmp_path / "previews")
    earlier = drive.live()
    time.sleep(0.01)
    current = drive.live()
    drive.previews.flush()
    assert drive.previews.remove(current.name) is False and current.folder.is_dir(), "the one made last stays"
    drive.previews.select(earlier.name)
    assert drive.previews.shown.name == earlier.name
    assert drive.previews.remove(earlier.name) is True
    assert drive.previews.shown is current, "the one that was looked at is gone: the current one is shown"
    assert [one["name"] for one in drive.previews.listing()] == [current.name]
    assert until(lambda: not earlier.folder.exists() and not list((tmp_path / "previews").glob("*.removing")), timeout_s=5.0)
    assert drive.previews.remove(earlier.name) is False and drive.previews.remove("../elsewhere") is False
    drive.previews.close()


# -- a folder that cannot be written ---------------------------------------------------------------------


def test_with_a_folder_that_cannot_be_written_the_frame_is_shown_and_nothing_is_kept(tmp_path):
    (tmp_path / "a file").write_text("in the way")
    drive = Drive(tmp_path / "a file" / "previews")  # a folder cannot be made inside a file
    preview = drive.live(frames=8)
    assert preview.folder is None and preview.problem is not None and drive.previews.kept == 0
    sentence = drive.previews.said[1]
    assert sentence == drive.said[0].said and sentence.startswith("Previews cannot be saved: the folder ")
    assert "a file" in sentence and "current frame is still shown, and nothing is kept." in sentence
    assert preview.lasers["488"].now.written is not None, "Preview still shows the camera's current frame"
    assert preview.explored_um is None and drive.previews.listing()[0]["bytes"] == 0
    drive.previews.close()


def test_a_disk_that_fails_in_the_middle_stops_the_keeping_and_says_so(tmp_path, monkeypatch):
    drive = Drive(tmp_path / "previews", keep_s=0.25)
    drive.previews.live_began()
    drive.previews._closing = True  # the test writes by hand, at its own moment
    drive.frames(frames=4)
    assert drive.previews.kept == 1

    def full(path, body):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_bytes", full)
    drive.previews._write_some()
    monkeypatch.undo()
    preview = drive.previews.current
    assert preview.problem is not None and "No space left on device" in drive.previews.said[1]
    kept = drive.previews.kept
    drive.frames(frames=8)
    assert drive.previews.kept == kept, "nothing more is kept"
    assert preview.lasers["488"].now.written is not None, "the frame the camera sees now goes on being shown"


# -- the configuration --------------------------------------------------------------------------------------


def test_the_configuration_names_the_folder_and_the_limit():
    cfg = SimpleNamespace(volume_viewer={"preview_folder": "D:/mesoSPIM_previews", "preview_disk_limit_GB": 50})
    assert preview_settings(cfg) == {"enabled": True, "folder": "D:/mesoSPIM_previews", "disk_limit_gb": 50.0, "why_not": None}
    assert preview_settings(SimpleNamespace(volume_viewer={"preview_folder": "D:/p"}))["disk_limit_gb"] == 200.0
    # Without a folder, or switched off, no preview is made, and the viewer says why.
    for section, why in (
        (None, PREVIEW_NEEDS_A_FOLDER), ({}, PREVIEW_NEEDS_A_FOLDER), ({"preview_folder": "  "}, PREVIEW_NEEDS_A_FOLDER),
        ({"preview": False, "preview_folder": "D:/p"}, PREVIEW_SWITCHED_OFF),
    ):
        about = preview_settings(SimpleNamespace(volume_viewer=section) if section is not None else None)
        assert about["enabled"] is False and about["why_not"] == why


def test_a_limit_that_is_no_positive_number_is_passed_over_and_said_in_the_log(caplog):
    for limit in (0, -5, "plenty", True):
        cfg = SimpleNamespace(volume_viewer={"preview_folder": "D:/p", "preview_disk_limit_GB": limit})
        with caplog.at_level("WARNING"):
            assert preview_settings(cfg)["disk_limit_gb"] == 200.0
        assert "preview_disk_limit_GB" in caplog.text and "200 GB" in caplog.text
        caplog.clear()


# -- the library: the list of previews in the panel ---------------------------------------------------------


def a_library_with_two_previews(library, tmp_path):
    """Two previews on disk from an earlier session, and a library that was given them."""
    drive = Drive(tmp_path / "previews")
    first = drive.live(at=(100.0, 0.0, 0.0), value=500)
    time.sleep(0.01)
    second = drive.live(at=(0.0, 0.0, 3328.0), value=700, laser="561")
    drive.previews.close()
    previews = Previews(folder=tmp_path / "previews")
    library.use_previews(previews)
    return previews, first, second


def test_the_panel_is_told_the_previews_and_what_they_take_on_disk(library, tmp_path):
    previews, first, second = a_library_with_two_previews(library, tmp_path)
    told = said(library.viewer)
    assert [(one["name"], one["now"], one["shown"]) for one in told["list"]] == [
        (second.name, False, False), (first.name, False, False),
    ]
    assert told["limit"] == 200_000_000_000 and told["on_disk"] == int(round(4 * BLOCK, -6))
    previews.close()


def test_an_earlier_preview_is_looked_at_and_removed_from_the_panel(library, tmp_path):
    previews, first, second = a_library_with_two_previews(library, tmp_path)
    view = library.viewer
    library.choose("preview")
    assert view.layers == [], "none is being made, and none was chosen yet"
    assert post(view.url + "api/preview", {"select": first.name}) == 200
    assert until(lambda: view.layers) == [PREVIEW]
    sources = preview_sources(view)
    assert list(sources) == ["488"] and len(sources["488"]) == 1, "what was kept; an earlier preview has no current frame"
    assert [one["shown"] for one in said(view)["list"]] == [False, True]
    from .test_aids import aids
    from .tools import status

    assert aids(view)["box"]["z"] == [100.0, 110.0], "the box is around what that preview explored"
    name = sources["488"][0]
    assert status(f"{view.url}running/{name}/.zattrs") == 200, "read from disk, sent from memory"
    # The other one takes its place.
    post(view.url + "api/preview", {"select": second.name})
    assert until(lambda: list(preview_sources(view)), lambda found: found == ["561"]) == ["561"]
    # Removed: it is gone from the list, from the picture and from disk.
    post(view.url + "api/preview", {"remove": second.name})
    assert until(lambda: [one["name"] for one in said(view)["list"]], lambda names: names == [first.name]) == [first.name]
    assert view.layers == [] and until(lambda: not second.folder.exists(), timeout_s=5.0)
    # The limit is the operator's to change.
    post(view.url + "api/preview", {"disk_limit_GB": 80})
    assert until(lambda: said(view)["limit"], lambda limit: limit == 80_000_000_000) == 80_000_000_000
    post(view.url + "api/preview", {"select": "..", "remove": "C:/Windows"})
    assert first.folder.is_dir(), "only a preview of the list can be named"
    previews.close()


def test_live_shows_the_preview_being_made_and_lists_it_as_now(library, tmp_path):
    previews, first, second = a_library_with_two_previews(library, tmp_path)
    view = library.viewer
    post(view.url + "api/preview", {"select": first.name})
    previews.live_began()
    library.begin_preview()
    live(library, previews)
    listed = said(view)["list"]
    assert len(listed) == 3 and (listed[0]["now"], listed[0]["shown"], listed[0]["lasers"]) == (True, True, ["488"])
    assert listed[0]["name"] == previews.current.name
    assert len(preview_sources(view)["488"]) == 2, "kept and current frame: the one being made, not the one looked at before"
    # Looking at an earlier one while Live goes on: the new one is still being made.
    post(view.url + "api/preview", {"select": first.name})
    until(lambda: len(preview_sources(view).get("488", [])) == 1)
    kept = previews.kept
    live(library, previews, place=(200.0, 0.0, 0.0))
    assert previews.kept == kept + 1 and len(preview_sources(view)["488"]) == 1
    from .tools import follow

    assert follow(view) == {}, "the camera is not followed on a preview it is not on"
    previews.close()


def test_what_the_previews_have_to_say_is_put_on_the_picture(library, tmp_path):
    (tmp_path / "a file").write_text("in the way")
    previews = Previews(folder=tmp_path / "a file" / "previews")
    library.use_previews(previews)
    previews.live_began()
    library.begin_preview()
    live(library, previews)
    notice = library.viewer._server.scene.notice["text"]
    assert notice.startswith("Previews cannot be saved: the folder ") and "nothing is kept" in notice
    assert len(preview_sources(library.viewer)["488"]) == 1, "the camera's current frame is on the picture all the same"
    previews.close()


# -- in the page ----------------------------------------------------------------------------------------------

PREVIEWS = """() => {
  const card = document.querySelector('.card.previews');
  const shown = (node) => !!node && !node.hidden && getComputedStyle(node).display !== 'none';
  return {
    there: shown(card),
    entries: [...card.querySelectorAll('.preview-entry')].map((box) => ({
      name: box.dataset.name, says: box.querySelector('.name').textContent, sub: box.querySelector('.sub').textContent,
      shown: box.classList.contains('shown'), now: !!box.querySelector('.badge.now'), remove: !!box.querySelector('.remove'),
    })),
    disk: shown(card.querySelector('.disk')) ? card.querySelector('.disk .reading').textContent : null,
    asking: shown(card.querySelector('.disk .limit')),
  };
}"""


def test_the_list_of_previews_in_the_panel(pages, viewers, tmp_path):
    view = viewers(ui="simple")
    library = Library(view)
    previews, first, second = a_library_with_two_previews(library, tmp_path)
    page, errors = pages.open(view.start(), width=1100, height=700)
    page.click('.segmented.modes button[data-mode="preview"]')
    until(lambda: page.evaluate(SWITCH), lambda seen: seen and seen[0]["on"])
    seen = until(lambda: page.evaluate(PREVIEWS), lambda seen: len(seen["entries"]) == 2)
    assert seen["there"] is True
    started = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(second.started))
    assert seen["entries"][0] == {"name": second.name, "says": started, "sub": "561 · 1 MB", "shown": False, "now": False, "remove": True}
    assert seen["entries"][1]["sub"] == "488 · 1 MB"
    assert seen["disk"] == "0.0 of 200 GB" and seen["asking"] is False

    # A click on an entry shows that preview, alone.
    page.click(f'.preview-entry[data-name="{first.name}"]')
    seen = until(lambda: page.evaluate(PREVIEWS), lambda seen: seen["entries"][1]["shown"])
    assert [one["shown"] for one in seen["entries"]] == [False, True]
    pages.drawn(page, layers=1)
    assert page.evaluate("() => document.querySelector('#status .word').textContent") == "Preview"
    depth = until(lambda: page.evaluate(WHERE)["um"]["z"], lambda z: 95.0 <= z <= 105.0)
    assert depth == pytest.approx(100.0, abs=5.0), "the view is on the depth that preview explored, not somewhere in its store's room"

    # The limit: Change, a number, Enter.
    page.click(".card.previews .disk button.change")
    assert page.evaluate(PREVIEWS)["asking"] is True
    page.fill(".card.previews .disk .limit input", "60")
    page.keyboard.press("Enter")
    assert until(lambda: page.evaluate(PREVIEWS)["disk"], lambda words: words == "0.0 of 60 GB") == "0.0 of 60 GB"
    assert PreviewFolder(tmp_path / "previews").limit_gb == 60.0, "and it is remembered"

    # Removing asks twice: the first press only turns the button into the question.
    remove = f'.preview-entry[data-name="{second.name}"] .remove'
    page.hover(f'.preview-entry[data-name="{second.name}"]')
    page.click(remove)
    assert page.evaluate(f"() => document.querySelector('{remove}').textContent") == "Delete?"
    assert second.folder.is_dir(), "nothing is deleted by one press"
    page.click(remove)
    seen = until(lambda: page.evaluate(PREVIEWS), lambda seen: len(seen["entries"]) == 1)
    assert [one["name"] for one in seen["entries"]] == [first.name]
    assert until(lambda: not second.folder.exists(), timeout_s=5.0)
    assert not errors, errors
    previews.close()


def test_the_preview_being_made_is_marked_now_and_cannot_be_removed(pages, viewers, tmp_path):
    view = viewers(ui="simple")
    library = Library(view)
    previews = Previews(folder=tmp_path / "previews")
    library.use_previews(previews)
    page, errors = pages.open(view.start(), width=1100, height=700)
    previews.live_began()
    library.begin_preview()
    really_live(library, previews, (0.0, -500.0, -500.0), seconds=2.5)
    seen = until(lambda: page.evaluate(PREVIEWS), lambda seen: seen["entries"] and seen["entries"][0]["sub"].startswith("488"))
    assert len(seen["entries"]) == 1
    assert (seen["entries"][0]["now"], seen["entries"][0]["shown"], seen["entries"][0]["remove"]) == (True, True, False)
    assert seen["disk"].endswith("of 200 GB")
    previews.live_ended()
    library.end_preview()
    assert previews.close() is True
    assert (previews.current.folder / ABOUT_FILE).is_file() and not_open_anywhere(tmp_path / "previews")
    assert not errors, errors


def test_the_switch_says_why_preview_cannot_be_chosen(pages, viewers):
    view = viewers(ui="simple")
    Library(view)
    page, errors = pages.open(view.start(), width=1100, height=700)
    seen = until(lambda: page.evaluate(SWITCH), lambda seen: any(one["on"] for one in seen))
    assert seen[0]["says"] == "Preview is not available."
    view.no_preview(PREVIEW_NEEDS_A_FOLDER)
    seen = until(lambda: page.evaluate(SWITCH), lambda seen: seen[0]["says"] != "Preview is not available.")
    assert seen[0]["dimmed"] is True and seen[0]["says"] == PREVIEW_NEEDS_A_FOLDER
    assert not errors, errors
