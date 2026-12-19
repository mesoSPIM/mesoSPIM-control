"""A made-up specimen in three dimensions, for trying the viewer without a microscope.

mesoSPIM's demo camera normally shows moving stripes, which look the same wherever
the stage is. To rehearse a preview, the picture has to depend on the stage position:
driving the stage must show another part of something. This module is that something.

The specimen is an egg-shaped body a few millimetres across, centred where the stage
reads zero, and filled with blobs like cell bodies. Each laser sees blobs of its own.
:func:`frame_at` gives the camera frame for a stage position, as fast as a demo
camera needs it: the blobs come from a small block of made-up values that repeats
through space, and only the body's outline is worked out for each frame.

Python and numpy only. Nothing here knows about mesoSPIM-control or the viewer.
"""

from __future__ import annotations

import functools

# The size of the body, in micrometres: half its length along x, y and z.
BODY_UM = (3000.0, 2000.0, 1500.0)
# The blobs repeat after this many micrometres along each of z, y and x...
PERIOD_UM = (640.0, 1280.0, 1280.0)
# ...and are drawn into a block of this many values.
BLOCK = (32, 128, 128)
BACKGROUND = 110  # what the camera reads where nothing is
BRIGHTEST = 3000


@functools.lru_cache(maxsize=8)
def _blobs(laser: str):
    """The block of blobs one laser sees, as (z, y, x) values from 0 to 1."""
    import numpy as np

    seed = sum(ord(letter) * (at + 1) for at, letter in enumerate(str(laser))) % (2**32)
    random = np.random.default_rng(seed)
    block = np.zeros(BLOCK, dtype=np.float32)
    z, y, x = np.meshgrid(*(np.arange(size, dtype=np.float32) for size in BLOCK), indexing="ij")
    for _ in range(60):
        centre = [random.uniform(0, size) for size in BLOCK]
        radius = random.uniform(2.0, 5.0)
        bright = random.uniform(0.3, 1.0)
        # The distance to the blob's centre, going round the block's edges: the
        # block repeats, so a blob near one face shows at the opposite one too.
        away = 0.0
        for grid, middle, size, stretch in zip((z, y, x), centre, BLOCK, (0.35, 1.0, 1.0)):
            step = np.abs(grid - middle)
            step = np.minimum(step, size - step) / stretch
            away = away + step * step
        block = np.maximum(block, bright * np.exp(-away / (2 * radius * radius)))
    return block


def frame_at(
    place_um: tuple[float, float, float],
    shape: tuple[int, int],
    pixel_um: float,
    laser: str = "488",
    *,
    noise: bool = True,
):
    """The camera frame at a stage position, as 16-bit values.

    ``place_um`` is where the frame's first pixel lies, as (z, y, x) in micrometres:
    the position the tiles of an acquisition are placed by. ``shape`` is the frame as
    (rows, columns), with rows along y and columns along x, and ``pixel_um`` the size
    of a pixel. Outside the body the frame holds only the camera's background.
    """
    import numpy as np

    z, y0, x0 = (float(value) for value in place_um)
    rows, columns = int(shape[0]), int(shape[1])
    ys = y0 + np.arange(rows, dtype=np.float64) * pixel_um
    xs = x0 + np.arange(columns, dtype=np.float64) * pixel_um
    blobs = _blobs(laser)
    plane = blobs[int(round(z / PERIOD_UM[0] * BLOCK[0])) % BLOCK[0]]
    from_rows = (np.floor(ys / PERIOD_UM[1] * BLOCK[1]).astype(np.int64)) % BLOCK[1]
    from_columns = (np.floor(xs / PERIOD_UM[2] * BLOCK[2]).astype(np.int64)) % BLOCK[2]
    picture = plane[from_rows][:, from_columns]
    # Inside the body: an egg, whose outline in this plane is an ellipse.
    left = 1.0 - (z / BODY_UM[2]) ** 2
    if left <= 0:
        inside = np.zeros((rows, columns), dtype=bool)
    else:
        inside = ((xs / BODY_UM[0]) ** 2)[None, :] + ((ys / BODY_UM[1]) ** 2)[:, None] <= left
    # The blobs repeat, so they are made brighter and dimmer in broad bands that do
    # not: one part of the body then looks unlike another.
    bands = (0.55 + 0.45 * np.cos(xs / 1700.0 + z / 900.0))[None, :] * (0.6 + 0.4 * np.sin(ys / 1100.0))[:, None]
    frame = BACKGROUND + (BRIGHTEST - BACKGROUND) * picture * bands * inside
    if noise:
        # A little of the camera's own noise, the same for the same place.
        frame = frame + ((from_rows[:, None] * 7 + from_columns[None, :] * 13 + int(z)) % 9)
    return frame.astype(np.uint16)
