"""The stack being acquired, kept in memory as a small zarr store.

A :class:`RunningStack` takes the camera's frames as they come, thinned out
across and in depth, and answers the page's requests for a zarr v2 store whose
planes exist the moment they arrived (``running.py``). Python and numpy only.
"""

from __future__ import annotations

import json

import numpy as np

from mesoSPIM.src.mesospim_viewer import RunningStack, Stack
from mesoSPIM.src.mesospim_viewer.running import MAX_ACROSS, MAX_PLANES, thin, thinning


def a_stack(**about) -> Stack:
    described = dict(
        acquisition="run",
        channel="488",
        channels=("488", "561"),
        planes=10,
        frame=(32, 32),
        voxel_um=(5.0, 1.0, 1.0),
        origin_um=(100.0, 200.0, 300.0),
    )
    return Stack(**{**described, **about})


def a_frame(value: int, shape=(32, 32)) -> np.ndarray:
    """A frame on a ground of ``value`` with a bright square, so that it has a contrast."""
    frame = np.full(shape, value, np.uint16)
    frame[: shape[0] // 4, : shape[1] // 4] = value + 2000
    return frame


def planes_held(running: RunningStack) -> list[int]:
    """The ground value of every plane of the running stack: 0 where none has arrived."""
    return [int(plane[-1, -1]) for plane in running.data]


# -- thinning out ---------------------------------------------------------------------


def test_a_frame_is_thinned_to_at_most_512_across():
    assert thinning((2048, 2048)) == 4 and thinning((2304, 2048)) == 5
    assert thinning((512, 512)) == 1 and thinning((100, 60)) == 1
    assert thinning((64, 40), max_across=16) == 4
    frame = np.arange(2048 * 2048, dtype=np.uint16).reshape(2048, 2048)
    thinned = thin(frame)
    assert thinned.shape == (512, 512) and thinned.dtype == np.uint16
    assert thinned[1, 1] == frame[4, 4]
    frame[4, 4] = 7
    assert thinned[1, 1] != 7, "a copy of its own: the camera may reuse the frame's memory"
    assert thin(np.zeros((30, 50), np.uint16), max_across=10).shape == (6, 10)


def test_a_running_stack_keeps_every_few_pixels_and_every_few_planes():
    running = RunningStack(a_stack(planes=20, frame=(40, 64)), max_across=16, max_planes=8)
    assert (running.step, running.every) == (4, 3)
    assert running.shape == (7, 10, 16) == running.data.shape
    assert running.data.dtype == np.dtype("<u2") and running.bytes == 7 * 10 * 16 * 2
    small = RunningStack(a_stack(planes=10, frame=(32, 32)))
    assert (small.step, small.every, small.shape) == (1, 1, (10, 32, 32))


def test_a_stack_of_any_size_fits_the_running_stacks_budget():
    big = RunningStack(a_stack(planes=3000, frame=(2048, 2048)))
    assert big.step == 4 and big.every == 12
    assert big.shape == (250, 512, 512)
    assert big.shape[0] <= MAX_PLANES and max(big.shape[1:]) <= MAX_ACROSS
    assert big.bytes <= MAX_PLANES * MAX_ACROSS * MAX_ACROSS * 2


def test_a_stack_says_which_of_the_runs_channels_it_is():
    assert a_stack(channel="561").channel_index == 1
    assert a_stack(channel="640").channel_index == 0, "a channel the run does not list"
    assert a_stack().folder is None and a_stack().store is None and a_stack().time_point == 0


# -- filling --------------------------------------------------------------------------------


def test_a_whole_frame_is_thinned_and_a_thinned_one_is_taken_as_it_is():
    running = RunningStack(a_stack(frame=(64, 64)), max_across=16)
    whole = np.arange(64 * 64, dtype=np.uint16).reshape(64, 64)
    assert running.add(0, whole) == ["0/0/0/0/0/0"]
    assert np.array_equal(running.data[0], whole[::4, ::4])
    assert running.add(1, thin(whole + 1, 16)) == ["0/0/0/1/0/0"]
    assert np.array_equal(running.data[1], (whole + 1)[::4, ::4])
    assert running.add(2, np.zeros((7, 9), np.uint16)) == [], "a frame of another size is passed over"
    assert running.add(-1, whole) == []
    assert running.top == 1 and running.plane == 1


def test_the_chunk_files_are_named_for_the_stacks_channel():
    running = RunningStack(a_stack(channel="561"))
    assert running.chunk_file(3) == "0/0/1/3/0/0"
    assert running.add(0, a_frame(500)) == ["0/0/1/0/0/0"]


def test_planes_the_microscope_passed_over_are_filled_with_the_next_frame():
    running = RunningStack(a_stack(planes=10))
    assert running.add(0, a_frame(500)) == ["0/0/0/0/0/0"]
    # The microscope hands on every other frame, or fewer when it is busy.
    assert running.add(4, a_frame(900)) == [f"0/0/0/{z}/0/0" for z in (1, 2, 3, 4)]
    assert planes_held(running) == [500, 900, 900, 900, 900, 0, 0, 0, 0, 0], "never a hole"
    assert running.top == 4 and running.plane == 4


def test_a_running_stack_that_thins_in_depth_keeps_the_first_frame_of_each_plane():
    running = RunningStack(a_stack(planes=12), max_planes=4)  # every third plane
    assert running.every == 3 and running.shape[0] == 4
    assert running.add(0, a_frame(500)) == ["0/0/0/0/0/0"]
    assert running.add(1, a_frame(600)) == [], "a plane that is on screen is not drawn again"
    assert running.add(5, a_frame(700)) == ["0/0/0/1/0/0"]
    assert running.add(11, a_frame(800)) == ["0/0/0/2/0/0", "0/0/0/3/0/0"]
    assert planes_held(running) == [500, 700, 800, 800]
    assert running.add(400, a_frame(900)) == [], "a plane past the end falls on the last, which is there"
    assert running.plane == 400 and running.top == 3


def test_an_earlier_plane_arriving_late_does_not_take_the_stack_back():
    running = RunningStack(a_stack(planes=10))
    running.add(5, a_frame(500))
    assert running.add(2, a_frame(900)) == [], "what is on screen stays"
    assert running.top == 5 and running.plane == 5
    assert planes_held(running)[:6] == [500] * 6


def test_finishing_fills_a_short_tail_with_the_newest_plane():
    running = RunningStack(a_stack(planes=40))
    assert running.finish() == [], "nothing arrived, nothing to fill with"
    for z in range(0, 37, 2):
        running.add(z, a_frame(500 + z))
    assert running.top == 36
    assert running.finish() == [f"0/0/0/{z}/0/0" for z in (37, 38, 39)], "up to a tenth of the stack"
    assert planes_held(running)[36:] == [536, 536, 536, 536]
    assert running.top == 39
    assert running.finish() == [], "already whole"


def test_finishing_leaves_a_stack_that_was_stopped_half_way_as_far_as_it_got():
    running = RunningStack(a_stack(planes=20))
    for z in range(10):
        running.add(z, a_frame(500))
    assert running.finish() == []
    assert running.top == 9 and planes_held(running)[10:] == [0] * 10
    # Two planes are always a short tail, however shallow the stack.
    shallow = RunningStack(a_stack(planes=5))
    shallow.add(2, a_frame(500))
    assert shallow.finish() == ["0/0/0/3/0/0", "0/0/0/4/0/0"]
    stopped = RunningStack(a_stack(planes=5))
    stopped.add(1, a_frame(500))
    assert stopped.finish() == []


# -- where it is, and how bright ----------------------------------------------------------------


def test_the_newest_plane_is_where_the_running_stack_has_got_to_in_micrometres():
    running = RunningStack(a_stack(planes=12, voxel_um=(5.0, 1.0, 1.0)), max_planes=4)
    assert running.newest_um is None
    running.add(0, a_frame(500))
    assert running.newest_um == 100.0, "the stack's origin"
    running.add(7, a_frame(500))
    assert running.newest_um == 100.0 + 2 * 3 * 5.0, "the third plane of the running stack stands for planes 6 to 8"


def test_the_first_frame_sets_the_running_stacks_contrast():
    running = RunningStack(a_stack(colour="#00ff66"))
    assert running.window is None and running.channel().window is None
    running.add(0, np.full((32, 32), 500, np.uint16))
    assert running.window is None, "a flat frame says nothing"
    running.add(1, a_frame(500))
    low, high = running.window
    assert low == 500 and 2500 <= high <= 2800
    running.add(2, a_frame(9000))
    assert running.window == (low, high), "set once"
    channel = running.channel()
    assert (channel.label, channel.color, channel.window) == ("488", "#00ff66", (low, high))


# -- being read by the page ----------------------------------------------------------------------


def test_the_running_stack_describes_itself_as_a_tczyx_store_where_the_stack_is():
    stack = a_stack(planes=20, frame=(40, 64), voxel_um=(5.0, 1.5, 1.5), time_point=2)
    running = RunningStack(stack, max_across=16, max_planes=8)
    assert json.loads(running.read(".zgroup")) == {"zarr_format": 2}
    array = json.loads(running.read("0/.zarray"))
    assert array["shape"] == [1, 2, 7, 10, 16], "as many channels as the run has"
    assert array["chunks"] == [1, 1, 1, 10, 16], "one file to a plane"
    assert array["dtype"] == "<u2" and array["compressor"] is None and array["dimension_separator"] == "/"
    (multiscale,) = json.loads(running.read(".zattrs"))["multiscales"]
    assert multiscale["version"] == "0.4"
    assert [axis["name"] for axis in multiscale["axes"]] == ["t", "c", "z", "y", "x"]
    scale, translation = multiscale["datasets"][0]["coordinateTransformations"]
    assert scale == {"type": "scale", "scale": [1.0, 1.0, 15.0, 6.0, 6.0]}, "the voxels kept, in micrometres"
    assert translation == {"type": "translation", "translation": [2.0, 0.0, 100.0, 200.0, 300.0]}


def test_the_viewers_own_reader_reads_the_running_stacks_description(tmp_path):
    from mesoSPIM.src.mesospim_viewer import read_store

    running = RunningStack(a_stack(planes=20, frame=(40, 64)), max_across=16, max_planes=8)
    for name in (".zgroup", ".zattrs", "0/.zarray"):
        target = tmp_path / "running.ome.zarr" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(running.read(name))
    store = read_store(tmp_path / "running.ome.zarr")
    assert store.shape == (1, 2, 7, 10, 16) and store.scale == (1.0, 1.0, 15.0, 4.0, 4.0)
    assert store.translation == (0.0, 0.0, 100.0, 200.0, 300.0)


def test_a_plane_can_be_read_once_it_has_arrived_and_not_before():
    running = RunningStack(a_stack(channel="561"))
    assert running.read("0/0/1/0/0/0") is None
    frame = a_frame(500)
    running.add(0, frame)
    assert running.read("0/0/1/0/0/0") == frame.astype("<u2").tobytes()
    assert running.read("0/0/1/1/0/0") is None, "the next plane has not arrived"
    running.add(3, a_frame(900))
    assert running.read("0/0/1/2/0/0") == a_frame(900).astype("<u2").tobytes(), "filled forward"
    assert running.read("0/0/1/9/0/0") is None


def test_only_the_stacks_own_chunks_are_files_of_the_running_stack():
    running = RunningStack(a_stack(channel="561"))
    running.add(9, a_frame(500))
    for path in ("0/0/0/0/0/0", "0/1/1/0/0/0", "0/0/1/0/1/0", "0/0/1/0/0/1", "1/0/1/0/0/0", "0/0/1/0/0",
                 "0/0/1/x/0/0", "", "zarr.json", "0/zarr.json", ".zmetadata"):
        assert running.read(path) is None, path
    assert running.read(running.chunk_file(9)) is not None


def test_a_running_stack_begun_late_leaves_the_planes_it_did_not_see_empty():
    """A viewer opened while a stack was acquired gets its first frame far into the stack.
    The planes before it are not all that one frame: they stay empty. In a stack it saw
    begin, a first frame after the start still fills the planes before it."""
    from dataclasses import replace

    late = RunningStack(replace(a_stack(planes=20, frame=(8, 8)), joined=True))
    assert late.add(12, np.full((8, 8), 7, np.uint16)) == ["0/0/0/12/0/0"]
    assert late.data[:12].max() == 0 and late.data[12].min() == 7
    early = RunningStack(a_stack(planes=20, frame=(8, 8)))  # not joined
    assert early.add(2, np.full((8, 8), 5, np.uint16)) == ["0/0/0/0/0/0", "0/0/0/1/0/0", "0/0/0/2/0/0"]
