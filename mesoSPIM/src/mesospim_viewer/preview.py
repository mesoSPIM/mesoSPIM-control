"""A preview: what the camera saw while mesoSPIM's Live was on, put where the stage was.

In Live the camera streams and nothing is saved. The operator drives the stage to
find the specimen and to decide where to acquire. A preview keeps some of the
frames that go by and places each at the stage position it was taken at, in the
coordinates the tiles of an acquisition use. Driving around so paints a rough
picture in three dimensions of where one has been. It is for finding one's way,
not for measuring.

Four things live here:

- :class:`PreviewStore` is one laser's image data: a zarr store which the page
  reads from memory, like any other store. Unlike the stack of a run it is cut
  into blocks in x and y as well as in depth, any block can be written again, and
  only the blocks that were visited exist. With a folder it is saved to disk as
  it is made, one file for each block.
- :class:`Preview` is one preview: its grid, and for every laser that was used a
  store of the frames that were kept and a second store that holds only the frame
  the camera sees right now. On disk it is a folder with one store for each laser
  and ``preview.json``.
- :class:`PreviewFolder` is the folder all previews are saved in, with the limit
  for all of them together.
- :class:`Previews` decides. It is told every stage position and handed the
  camera's frames, and it works out when a new preview begins and which frames
  are kept (:meth:`Previews.frame`). It writes to disk in a thread of its own,
  keeps the previews within the limit, and lists them for the panel.

Nothing here knows about Qt, about the page, or about mesoSPIM-control's classes:
numpy arrays and numbers come in, the names of the files that changed go out.
"""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from pathlib import Path

from .omezarr import Channel, robust_window

# The blocks (chunks) of a store, in voxels along z, y and x. The page loads data
# block by block. A store of kept frames is 16 planes deep per block; the store of
# the frame the camera sees now holds one plane, and so has blocks one plane deep:
# it is written again with every frame, and a deep block would be sent again whole.
CHUNK = (16, 128, 128)
NOW_CHUNK = (1, 128, 128)
# The smaller copy of the image: one voxel in four along each of z, y and x. A view
# from far away is drawn from it, and then asks for a few blocks, not thousands.
COARSER = (4, 4, 4)
# How many frames a second are looked at, at most. The others only say where the
# stage is.
FRAMES_PER_S = 4.0
# A frame is kept only if the stage is read at the same place this long after it:
# longer than the stage is asked for its position (every 0.1 to 0.25 s).
SETTLE_S = 0.3
# ...and is given up if no such reading has come by then.
GIVE_UP_S = 2.0
# After the zoom has changed, frames are passed over for this long: mesoSPIM moves
# the focus away and back while it changes the zoom.
AFTER_ZOOM_S = 1.0
# A sample that is turned by more than this is another view: a new preview begins.
# It is the tolerance mesoSPIM's Core uses for rotation.
ROTATION_DEG = 0.1
# A stage axis counts as zeroed (or un-zeroed) when its zero has moved by more than this.
ZERO_UM = 0.5
# The choices for "Detail": one pixel of the camera in this many is kept.
DETAILS = (2, 4, 8)
# All of a preview's image data may take this much memory. A preview that reaches it
# stops adding, and says so.
MEMORY_BYTES = 2 << 30

# -- on disk --
# All previews on disk together may take this much, unless the configuration or the
# operator says otherwise. Over it, the oldest preview is removed.
DISK_LIMIT_GB = 200.0
# Of a store that is saved to disk, this much stays in memory: the blocks used last.
# A block that is not saved yet always stays.
CACHE_BYTES = 256 << 20
# On disk a store is described as an array this many blocks long below zero and as many
# above, along each of z, y and x: farther than any stage travels (a block of 16 planes
# every 10 um is 160 um deep, so this is ten metres either way). A block then keeps its
# file name whatever is explored later. It divides by four, for the smaller copy.
DISK_BLOCKS = 1 << 16
ABOUT_FILE = "preview.json"
SETTINGS_FILE = "settings.json"
# A preview that is being removed: its folder is renamed to end like this, then deleted.
REMOVING = ".removing"
# What is still in memory is written when the previews are closed, within this time.
CLOSE_S = 5.0
# How often preview.json is brought up to date and the limit looked at, while Live is on.
NOTE_EVERY_S = 2.0

# What the picture says, each a sentence for the operator.
CANNOT_SAVE = (
    "Previews cannot be saved: the folder {folder} cannot be written ({reason}). "
    "The camera's current frame is still shown, and nothing is kept."
)
FULL_ON_DISK = (
    "This preview alone has reached the limit of {gigabytes:.0f} GB for previews on disk, so it keeps no more frames. "
    "The camera's current frame is still shown. Raise the limit in the panel, or press Live again to begin a new preview."
)
FULL_IN_MEMORY = (
    "This preview has reached {gigabytes:.0f} GB and keeps no more frames. "
    "The camera's current frame is still shown. Press Live again to begin a new preview."
)

AXES = ("z", "y", "x")
logger = logging.getLogger(__name__)


@dataclass
class Settings:
    """What the operator sets in the panel's Preview box."""

    keep_s: float = 1.0  # "Keep a frame every": the frame at the current place is renewed this often
    plane_um: float = 10.0  # "Keep a plane every": the stage moving this far adds a frame
    detail: int = 4  # "Detail": one pixel of the camera in this many

    def cleaned(self) -> "Settings":
        """The same settings, each brought into the range the panel offers."""
        detail = min(DETAILS, key=lambda one: abs(one - int(self.detail)))
        return Settings(
            keep_s=min(max(float(self.keep_s), 0.25), 10.0),
            plane_um=min(max(float(self.plane_um), 1.0), 500.0),
            detail=detail,
        )


def _ceil_to(value: int, unit: int) -> int:
    return -(-value // unit) * unit


def _floor_to(value: int, unit: int) -> int:
    return (value // unit) * unit


class PreviewStore:
    """One laser's image data of a preview: a zarr store the page reads from memory,
    and which can be saved to disk as it is made.

    The page reads it as an OME-Zarr store with ``(t, c, z, y, x)`` axes, 16-bit and
    uncompressed, in two sizes: the grid itself and a copy four times coarser. A plane
    is written at a place of the grid, which is counted in whole voxels from zero
    micrometres, so the same stage position always means the same voxel.

    **What the page is told.** The store says it is a little larger than what has
    been written, in every direction. When a plane falls outside of that, the store
    grows. Its blocks are then numbered from another corner, so the page has to be
    given the store anew: :attr:`revision` goes up by one, and the page reads
    ``<name>.<revision>``.

    **On disk**, with a ``folder``, the same blocks are saved as an OME-Zarr store of
    its own, one file for each block. There the store is described once, as an array
    far larger than any stage can travel, so that a block keeps its file name
    whatever is explored later; only the blocks that were visited exist. A block
    that was changed is written to its file a moment later, by whoever calls
    :meth:`save_one` (``Previews`` does, in a thread of its own). The page is always
    answered from memory, so it never reads a file that is being written. Blocks
    that have been saved and not used for a while are let go from memory, and read
    from their file when they are wanted again.
    """

    def __init__(
        self,
        voxel_um: tuple[float, float, float],
        *,
        chunk: tuple[int, int, int] = CHUNK,
        folder: str | Path | None = None,
        cache_bytes: int = CACHE_BYTES,
    ) -> None:
        self.voxel_um = tuple(float(size) for size in voxel_um)  # z, y, x
        self.chunk = tuple(int(size) for size in chunk)
        self.block_bytes = 2 * self.chunk[0] * self.chunk[1] * self.chunk[2]
        # The store grows in steps of this many voxels, so that a block of the grid
        # and a block of the smaller copy begin at the same places.
        self.unit = tuple(size * factor for size, factor in zip(self.chunk, COARSER))
        self._lock = threading.Lock()
        # The blocks held in memory, by level (0: the grid, 1: the smaller copy) and by
        # their number along z, y and x, counted in the whole grid and not in the
        # store. The one used last is at the end.
        self._blocks: OrderedDict[tuple[int, int, int, int], object] = OrderedDict()
        # Every block that holds data, in memory or on disk.
        self._exists: set[tuple[int, int, int, int]] = set()
        # What the store says it covers, in voxels of the grid: low and high corner.
        self.low: tuple[int, int, int] | None = None
        self.high: tuple[int, int, int] | None = None
        self.revision = 0
        self._lows: dict[int, tuple[int, int, int]] = {}  # of each revision, for a page still reading the one before
        # The box of what has been written, in voxels of the grid, or None.
        self.written: tuple[tuple[int, int, int], tuple[int, int, int]] | None = None
        # On disk: the store's own folder, or None for a store that is only in memory.
        self.folder = Path(folder) if folder is not None else None
        self._cache_bytes = int(cache_bytes)
        # The blocks changed since they were last saved, each with the count of changes
        # at its last one: a block changed again while it is being saved stays here.
        self._unsaved: dict[tuple[int, int, int, int], int] = {}
        self._changes = 0
        # A store opened from disk does not list its files: a block is looked for when
        # it is asked for. Its size is the one that was noted when it was saved.
        self._opened = False
        self._noted_bytes = 0

    @property
    def bytes(self) -> int:
        """How much image data the store holds, in memory and on disk together."""
        return self._noted_bytes if self._opened else len(self._exists) * self.block_bytes

    @property
    def unsaved(self) -> int:
        """How many blocks are changed and not saved yet."""
        return len(self._unsaved)

    # -- where things are ------------------------------------------------------

    def index(self, place_um: tuple[float, float, float]) -> tuple[int, int, int]:
        """The voxel of the grid at a place given in micrometres as (z, y, x)."""
        return tuple(int(round(float(um) / size)) for um, size in zip(place_um, self.voxel_um))

    @property
    def written_um(self) -> dict[str, list[float]] | None:
        """The box of what has been written, in micrometres: x, y and z, each low and high."""
        if self.written is None:
            return None
        low, high = self.written
        return {
            axis: [low[at] * self.voxel_um[at], high[at] * self.voxel_um[at]] for at, axis in enumerate(AXES)
        }

    # -- writing ---------------------------------------------------------------

    def _make_room(self, low: tuple[int, int, int], high: tuple[int, int, int]) -> bool:
        """See that the store covers a box of voxels, growing it if it does not.
        Returns whether it grew."""
        if self.low is not None and all(self.low[a] <= low[a] and high[a] <= self.high[a] for a in range(3)):
            return False
        if self.low is None:
            # Around the first plane: room for a plane's width on each side, and for some depth.
            new_low, new_high = [], []
            for a in range(3):
                room = max(self.unit[a], high[a] - low[a])
                new_low.append(_floor_to(low[a] - room, self.unit[a]))
                new_high.append(_ceil_to(high[a] + room, self.unit[a]))
        else:
            # Half as large again on the side that was too small: driving on in one
            # direction makes the store grow a few times, not with every frame.
            new_low, new_high = list(self.low), list(self.high)
            for a in range(3):
                more = max(self.unit[a], (self.high[a] - self.low[a]) // 2)
                if low[a] < new_low[a]:
                    new_low[a] = _floor_to(min(low[a], new_low[a] - more), self.unit[a])
                if high[a] > new_high[a]:
                    new_high[a] = _ceil_to(max(high[a], new_high[a] + more), self.unit[a])
        self.low, self.high = tuple(new_low), tuple(new_high)
        self.revision += 1
        self._lows[self.revision] = self.low
        return True

    def write(self, plane, place: tuple[int, int, int]) -> tuple[list[str], bool]:
        """Put one plane into the store, its first voxel at ``place`` (z, y, x of the
        grid). What was there is written over.

        Returns the names of the files that changed, as the page asks for them, and
        whether the store grew (the page then has to be given it anew).
        """
        import numpy as np

        plane = np.asarray(plane)
        if plane.ndim != 2 or plane.size == 0 or self._opened:
            return [], False
        z, y, x = (int(value) for value in place)
        height, width = plane.shape
        with self._lock:
            grew = self._make_room((z, y, x), (z + 1, y + height, x + width))
            files = self._write_level(0, plane, (z, y, x))
            # The smaller copy: every fourth pixel, at the voxels of the grid whose
            # numbers divide by four, so that planes written side by side fit together.
            fz, fy, fx = COARSER
            first_y, first_x = (-y) % fy, (-x) % fx
            small = plane[first_y::fy, first_x::fx]
            if small.size:
                files += self._write_level(1, small, (z // fz, (y + first_y) // fy, (x + first_x) // fx))
            low = (z, y, x)
            high = (z + 1, y + height, x + width)
            if self.written is not None:
                low = tuple(min(a, b) for a, b in zip(low, self.written[0]))
                high = tuple(max(a, b) for a, b in zip(high, self.written[1]))
            self.written = (low, high)
            self._let_go()
        return files, grew

    def _write_level(self, level: int, plane, place: tuple[int, int, int]) -> list[str]:
        z, y, x = place
        height, width = plane.shape
        cz, cy, cx = self.chunk
        files = []
        block_z = z // cz
        for block_y in range(y // cy, (y + height - 1) // cy + 1):
            for block_x in range(x // cx, (x + width - 1) // cx + 1):
                key = (level, block_z, block_y, block_x)
                block = self._block(key, make=True)
                # The part of the plane that lies in this block.
                y0, y1 = max(y, block_y * cy), min(y + height, (block_y + 1) * cy)
                x0, x1 = max(x, block_x * cx), min(x + width, (block_x + 1) * cx)
                block[z - block_z * cz, y0 - block_y * cy : y1 - block_y * cy, x0 - block_x * cx : x1 - block_x * cx] = (
                    plane[y0 - y : y1 - y, x0 - x : x1 - x]
                )
                if self.folder is not None:
                    self._changes += 1
                    self._unsaved[key] = self._changes
                files.append(self._file(level, (block_z, block_y, block_x)))
        return files

    def _block(self, key: tuple[int, int, int, int], *, make: bool = False):
        """A block, from memory or from its file; with ``make``, a new empty one where
        there is none. None where there is none and none is to be made."""
        import numpy as np

        block = self._blocks.get(key)
        if block is not None:
            self._blocks.move_to_end(key)
            return block
        if self.folder is not None and (self._opened or key in self._exists):
            block = self._from_file(key)
        if block is None:
            if not make:
                return None
            block = np.zeros(self.chunk, dtype="<u2")
        self._exists.add(key)
        self._blocks[key] = block
        return block

    def _from_file(self, key: tuple[int, int, int, int]):
        """A block as its file holds it, or None: no file, or one that was cut short."""
        import numpy as np

        try:
            body = self.path_of(key).read_bytes()
        except OSError:
            return None
        if len(body) != self.block_bytes:
            return None
        return np.frombuffer(body, dtype="<u2").reshape(self.chunk).copy()

    def _let_go(self) -> None:
        """Let blocks go from memory that are saved and were not used for longest, until
        what is held fits ``cache_bytes``. A store without a folder keeps everything."""
        if self.folder is None:
            return
        over = len(self._blocks) * self.block_bytes - self._cache_bytes
        if over <= 0:
            return
        for key in list(self._blocks):
            if over <= 0:
                break
            if key in self._unsaved:
                continue  # not on disk yet: it stays until it is
            del self._blocks[key]
            over -= self.block_bytes

    def clear(self) -> list[str]:
        """Take everything out of the store, and return the files that changed (they
        are gone). The store keeps saying what it covers, so the page keeps it. For a
        store in memory only: the frame the camera sees now."""
        with self._lock:
            files = [self._file(level, (bz, by, bx)) for level, bz, by, bx in self._blocks]
            self._blocks.clear()
            self._exists.clear()
            self._unsaved.clear()
            self.written = None
        return files

    # -- reading, as the page does ---------------------------------------------

    def _file(self, level: int, block: tuple[int, int, int]) -> str:
        """The name the page asks a block for: counted from the store's own corner."""
        factor = COARSER if level else (1, 1, 1)
        first = tuple(self.low[a] // (factor[a] * self.chunk[a]) for a in range(3))
        return f"{level}/0/0/{block[0] - first[0]}/{block[1] - first[1]}/{block[2] - first[2]}"

    def read(self, path: str, revision: int | None = None) -> bytes | None:
        """The file ``path`` of the store, or None where there is none (yet).

        ``revision`` is the one the page reads; a page still reading the store as it
        was before it grew is answered from the same blocks, numbered as they were then.
        """
        with self._lock:
            if self.low is None:
                return None
            low = self._lows.get(revision if revision is not None else self.revision)
            if low is None:
                return None
            if path in (".zgroup", ".zattrs", "0/.zarray", "1/.zarray"):
                if revision is not None and revision != self.revision:
                    return None  # the description of a store that has grown since: the page has the new one
                return self._describe()[path]
            parts = path.split("/")
            if len(parts) != 6 or not all(part.isdigit() for part in parts):
                return None
            level, t, c, bz, by, bx = (int(part) for part in parts)
            if level not in (0, 1) or (t, c) != (0, 0):
                return None
            factor = COARSER if level else (1, 1, 1)
            first = tuple(low[a] // (factor[a] * self.chunk[a]) for a in range(3))
            block = self._block((level, bz + first[0], by + first[1], bx + first[2]))
            body = None if block is None else block.tobytes()
            self._let_go()
            return body

    def _describe(self) -> dict[str, bytes]:
        """The store as the page is told of it: as large as it says it is now."""
        shape = [self.high[a] - self.low[a] for a in range(3)]
        return self._described(self.low, shape)

    def _described(self, low, shape) -> dict[str, bytes]:
        """The files that describe an OME-Zarr store whose first voxel is the voxel
        ``low`` of the grid and which is ``shape`` voxels large (z, y, x)."""
        dz, dy, dx = self.voxel_um
        axes = [
            {"name": "t", "type": "time"},
            {"name": "c", "type": "channel"},
            {"name": "z", "type": "space", "unit": "micrometer"},
            {"name": "y", "type": "space", "unit": "micrometer"},
            {"name": "x", "type": "space", "unit": "micrometer"},
        ]
        datasets = []
        described = {".zgroup": json.dumps({"zarr_format": 2}).encode()}
        for level, factor in enumerate(((1, 1, 1), COARSER)):
            scale = [1.0, 1.0, dz * factor[0], dy * factor[1], dx * factor[2]]
            # A voxel of the smaller copy is the voxel of the grid it was taken from in
            # y and x, and stands for four planes in depth: it lies in their middle.
            translation = [
                0.0, 0.0,
                low[0] * dz + (factor[0] - 1) / 2 * dz,
                low[1] * dy,
                low[2] * dx,
            ]
            datasets.append({
                "path": str(level),
                "coordinateTransformations": [
                    {"type": "scale", "scale": scale},
                    {"type": "translation", "translation": translation},
                ],
            })
            described[f"{level}/.zarray"] = json.dumps({
                "zarr_format": 2,
                "shape": [1, 1, *(shape[a] // factor[a] for a in range(3))],
                "chunks": [1, 1, *self.chunk],
                "dtype": "<u2",
                "compressor": None,
                "filters": None,
                "fill_value": 0,
                "order": "C",
                "dimension_separator": "/",
            }).encode()
        described[".zattrs"] = json.dumps({
            "multiscales": [{"version": "0.4", "name": "preview", "axes": axes, "datasets": datasets}]
        }).encode()
        return described

    # -- on disk -----------------------------------------------------------------

    def path_of(self, key: tuple[int, int, int, int]) -> Path:
        """The file a block is saved in. On disk the blocks are numbered from a corner
        far below zero (``DISK_BLOCKS`` blocks), which never moves."""
        level, bz, by, bx = key
        factor = COARSER if level else (1, 1, 1)
        first = tuple(DISK_BLOCKS // factor[a] for a in range(3))
        return self.folder / str(level) / "0" / "0" / str(bz + first[0]) / str(by + first[1]) / str(bx + first[2])

    def describe_on_disk(self) -> None:
        """Write the files that describe the store on disk. They are written once: on
        disk the store is one array from ``DISK_BLOCKS`` blocks below zero to as many
        above, of which only the blocks that were visited exist."""
        low = tuple(-DISK_BLOCKS * self.chunk[a] for a in range(3))
        shape = [2 * DISK_BLOCKS * self.chunk[a] for a in range(3)]
        for name, body in self._described(low, shape).items():
            target = self.folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)

    def save_one(self) -> bool:
        """Write one block that was changed to its file. Returns False when none is
        left. A file is opened, written and closed in one go: none is left open."""
        with self._lock:
            if not self._unsaved:
                return False
            key, change = next(iter(self._unsaved.items()))
            body = self._blocks[key].tobytes()
        target = self.path_of(key)
        try:
            target.write_bytes(body)
        except FileNotFoundError:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
        with self._lock:
            if self._unsaved.get(key) == change:
                del self._unsaved[key]  # not changed again meanwhile
            self._let_go()
        return True

    def about(self) -> dict:
        """What is noted of the store beside its data, to open it again later."""
        return {
            "bytes": self.bytes,
            "written": [list(self.written[0]), list(self.written[1])] if self.written is not None else None,
        }

    @classmethod
    def opened(cls, folder: str | Path, voxel_um, about: dict, *, cache_bytes: int = CACHE_BYTES) -> "PreviewStore":
        """A store that was saved earlier, to be looked at again. Nothing is written
        into it any more, and its blocks are read from their files as they are asked for."""
        store = cls(voxel_um, folder=folder, cache_bytes=cache_bytes)
        store._opened = True
        store._noted_bytes = int(about.get("bytes") or 0)
        written = about.get("written")
        if written:
            low, high = (tuple(int(value) for value in corner) for corner in written)
            store.written = (low, high)
            # As large as what was written, rounded out to whole steps.
            store.low = tuple(_floor_to(low[a], store.unit[a]) for a in range(3))
            store.high = tuple(_ceil_to(high[a], store.unit[a]) for a in range(3))
            store.revision = 1
            store._lows[1] = store.low
        return store


class Reading:
    """A preview store as the page reads it: at the size it had at one revision.

    The page is given a store under a name. When the store grows, its blocks are
    numbered anew, and the page is given the store again under a new name; the old
    name is still answered for a moment, from the same blocks numbered as before.
    """

    def __init__(self, store: PreviewStore) -> None:
        self.store = store
        self.revision = store.revision
        self.voxel_um = store.voxel_um  # read by the viewer, to set the picture's own grid

    def read(self, path: str) -> bytes | None:
        return self.store.read(path, self.revision)


@dataclass
class Laser:
    """One laser of a preview: the frames that were kept, and the frame the camera sees now."""

    kept: PreviewStore
    now: PreviewStore | None  # None for an earlier preview opened from disk: the camera is not on it
    window: tuple[float, float] | None = None  # the contrast the first frame suggests


@dataclass
class Changes:
    """What a call has changed in a preview, for whoever shows it to tell the page."""

    # Of each store that changed, the names of the files: by (laser, "kept" or "now").
    files: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    # The stores the page has to be given anew, because they grew: (laser, "kept" or "now").
    grown: list[tuple[str, str]] = field(default_factory=list)
    lasers: list[str] = field(default_factory=list)  # lasers used for the first time
    began: bool = False  # a new preview has begun
    kept: bool = False  # a frame was kept
    full: bool = False  # the preview has just reached its limit and stops adding
    said: str | None = None  # a sentence for the operator: why nothing is kept any more

    def add(self, laser: str, which: str, files: list[str], grew: bool) -> None:
        if files:
            self.files.setdefault((laser, which), []).extend(files)
        if grew and (laser, which) not in self.grown:
            self.grown.append((laser, which))

    def __bool__(self) -> bool:
        return bool(self.files or self.grown or self.lasers or self.began or self.full or self.said)


def thinned(frame, every: int):
    """A camera frame with one pixel in ``every`` kept along both sides, as a copy of
    its own: the camera may reuse the frame's memory straight after.

    This runs in mesoSPIM's own window, a few times a second. mesoSPIM hands the frame
    over turned by a quarter, as the camera window shows it, without having moved its
    pixels. Picking the pixels in the camera's own orientation first was tried and is
    no faster: for a 5056 x 2960 camera either way takes about 9 ms at one pixel in
    two, 1.3 ms at one in four and 0.25 ms at one in eight.
    """
    import numpy as np

    every = max(1, int(every))
    return np.ascontiguousarray(np.asarray(frame)[::every, ::every])

def fit_to_grid(frame, pixel_um: float, grid_um: tuple[float, float]):
    """A frame with the pixel size ``pixel_um`` as it lies on a grid of another size.

    The grid of a preview is fixed when it begins. A frame taken later at another zoom
    has other pixels, and is brought onto the grid here: of each voxel of the grid the
    nearest pixel of the frame is taken. A frame that fits the grid is returned as it is.
    """
    import numpy as np

    frame = np.asarray(frame)
    grid_y, grid_x = grid_um
    if abs(pixel_um / grid_y - 1) < 1e-3 and abs(pixel_um / grid_x - 1) < 1e-3:
        return frame
    rows = max(1, int(round(frame.shape[0] * pixel_um / grid_y)))
    columns = max(1, int(round(frame.shape[1] * pixel_um / grid_x)))
    from_rows = np.minimum(((np.arange(rows) + 0.5) * grid_y / pixel_um).astype(int), frame.shape[0] - 1)
    from_columns = np.minimum(((np.arange(columns) + 0.5) * grid_x / pixel_um).astype(int), frame.shape[1] - 1)
    return frame[from_rows][:, from_columns]


class Preview:
    """One preview: everything kept between one start of Live and the next.

    Its grid is fixed when it begins: in x and y the pixel size at the zoom of that
    moment times the chosen detail (``grid_um``), in z the distance "Keep a plane
    every". Each laser that is used gets image data of its own, so one laser never
    writes over another.

    With a ``folder`` the preview is saved there as it is made: one OME-Zarr store
    for each laser, and ``preview.json``, which says what is needed to open it again
    (:meth:`open`). Without one it is held in memory only.
    """

    def __init__(
        self,
        *,
        grid_um: float,
        settings: Settings,
        started: float,
        rotation: float = 0.0,
        zoom: str = "",
        folder: str | Path | None = None,
        limit_bytes: int | None = None,
    ) -> None:
        self.settings = settings.cleaned()
        self.started = float(started)
        self.folder = Path(folder) if folder is not None else None
        self.name = self.folder.name if self.folder is not None else preview_name(self.started)
        self.zoom = str(zoom)
        self.rotation = float(rotation)
        self.voxel_um = (self.settings.plane_um, float(grid_um), float(grid_um))  # z, y, x
        self.lasers: dict[str, Laser] = {}
        self.on_camera: str | None = None  # the laser of the frame the camera sees now
        # How much image data it may keep: on disk all previews together have a limit,
        # and this one alone may fill it. None: the limit for a preview held in memory.
        self.limit_bytes = limit_bytes
        self.full = False
        # Why nothing is kept, as a sentence for the operator, when the preview cannot
        # be saved. The frame the camera sees now is shown all the same.
        self.problem: str | None = None
        # An earlier preview, opened from disk to be looked at: nothing is added to it.
        self.opened = False
        self._noted: str | None = None  # preview.json as it was last written

    @property
    def bytes(self) -> int:
        """All the image data it holds: what was kept, and the frame the camera sees now."""
        return self.kept_bytes + sum(laser.now.bytes for laser in self.lasers.values() if laser.now is not None)

    @property
    def kept_bytes(self) -> int:
        """The image data that was kept: what a preview saved to disk takes there."""
        return sum(laser.kept.bytes for laser in self.lasers.values())

    @property
    def unsaved(self) -> int:
        """How many blocks are changed and not written to disk yet."""
        return sum(laser.kept.unsaved for laser in self.lasers.values())

    @property
    def explored_um(self) -> dict[str, list[float]] | None:
        """The box of everything kept so far, in micrometres, or None before the first frame."""
        box: dict[str, list[float]] | None = None
        for laser in self.lasers.values():
            written = laser.kept.written_um
            if written is None:
                continue
            if box is None:
                box = {axis: list(span) for axis, span in written.items()}
            else:
                for axis, (low, high) in written.items():
                    box[axis] = [min(box[axis][0], low), max(box[axis][1], high)]
        return box

    def _laser(self, name: str, changes: Changes) -> Laser:
        laser = self.lasers.get(name)
        if laser is None:
            folder = None
            if self.folder is not None and self.problem is None:
                folder = self.folder / f"{_file_name(name)}.zarr"
            kept = PreviewStore(self.voxel_um, folder=folder)
            if folder is not None:
                try:
                    kept.describe_on_disk()
                except OSError as error:
                    self.cannot_save(error, changes)
                    kept = PreviewStore(self.voxel_um)
            laser = self.lasers[name] = Laser(kept=kept, now=PreviewStore(self.voxel_um, chunk=NOW_CHUNK))
            changes.lasers.append(name)
        return laser

    def cannot_save(self, error: Exception, changes: Changes | None = None) -> str:
        """Note that the preview cannot be saved, and why. From here on it keeps nothing."""
        where = self.folder.parent if self.folder is not None else "its folder"
        self.problem = CANNOT_SAVE.format(folder=where, reason=_reason(error))
        if changes is not None:
            changes.said = self.problem
        return self.problem

    def _on_grid(self, frame, pixel_um: float, place_um: tuple[float, float, float], store: PreviewStore):
        """A frame fitted to the grid, and the voxel its first pixel falls on."""
        fitted = fit_to_grid(frame, pixel_um, self.voxel_um[1:])
        return fitted, store.index(place_um)

    def show_now(self, laser: str, frame, pixel_um: float, place_um: tuple[float, float, float], changes: Changes) -> None:
        """Show the frame the camera sees now at the place it was taken (z, y, x in
        micrometres), in place of the one shown before. Nothing is kept by this."""
        if self.on_camera is not None and self.on_camera != laser and self.on_camera in self.lasers:
            # Another laser is on now: the last frame of the one before goes.
            changes.add(self.on_camera, "now", self.lasers[self.on_camera].now.clear(), False)
        here = self._laser(laser, changes)
        self.on_camera = laser
        fitted, place = self._on_grid(frame, pixel_um, place_um, here.now)
        gone = here.now.clear()
        files, grew = here.now.write(fitted, place)
        # A file that is gone and written again is named once.
        changes.add(laser, "now", list(dict.fromkeys(gone + files)), grew)
        if here.window is None:
            here.window = robust_window(fitted)

    def keep(self, laser: str, frame, pixel_um: float, place_um: tuple[float, float, float], changes: Changes) -> bool:
        """Keep a frame at the place it was taken (z, y, x in micrometres). Within one
        laser it writes over what was there. Returns whether it was kept: a preview
        that has reached its limit keeps nothing more, and neither does one that
        cannot be saved."""
        if self.full or self.opened or self.problem is not None:
            return False
        limit = self.limit_bytes if self.limit_bytes is not None else MEMORY_BYTES
        if self.kept_bytes >= limit:
            self.full = True
            changes.full = True
            changes.said = self.full_sentence()
            return False
        here = self._laser(laser, changes)
        if self.problem is not None:
            return False  # its store could not be made on disk
        fitted, place = self._on_grid(frame, pixel_um, place_um, here.kept)
        files, grew = here.kept.write(fitted, place)
        changes.add(laser, "kept", files, grew)
        changes.kept = True
        return True

    def full_sentence(self) -> str:
        """What the picture says when the preview has reached its limit."""
        if self.folder is None:
            return FULL_IN_MEMORY.format(gigabytes=MEMORY_BYTES / 2**30)
        return FULL_ON_DISK.format(gigabytes=(self.limit_bytes or 0) / 1e9)

    def channel(self, laser: str) -> Channel:
        return Channel(label=laser, window=self.lasers[laser].window if laser in self.lasers else None)

    # -- on disk -------------------------------------------------------------------

    def about(self) -> dict:
        """What ``preview.json`` holds: the zoom, the detail, the plane distance, the
        lasers and what was explored."""
        return {
            "version": 1,
            "name": self.name,
            "started": self.started,
            "zoom": self.zoom,
            "rotation": self.rotation,
            "detail": self.settings.detail,
            "plane_um": self.settings.plane_um,
            "voxel_um": list(self.voxel_um),
            "bytes": self.kept_bytes,
            "explored_um": self.explored_um,
            "lasers": {
                name: {
                    "folder": f"{_file_name(name)}.zarr",
                    "window": list(laser.window) if laser.window is not None else None,
                    **laser.kept.about(),
                }
                for name, laser in self.lasers.items()
            },
        }

    def save_about(self) -> bool:
        """Write ``preview.json`` if what it says has changed. Returns whether it was written."""
        if self.folder is None or self.opened:
            return False
        text = json.dumps(self.about(), indent=1)
        if text == self._noted:
            return False
        target = self.folder / ABOUT_FILE
        # Written beside it and put in its place in one step, so that a reader never
        # finds half a file.
        beside = target.with_name(ABOUT_FILE + ".new")
        beside.write_text(text, encoding="utf-8")
        os.replace(beside, target)
        self._noted = text
        return True

    @classmethod
    def open(cls, folder: str | Path) -> "Preview":
        """An earlier preview, from its folder, to be looked at again. Raises ValueError
        when the folder does not hold one that can be read."""
        folder = Path(folder)
        try:
            about = json.loads((folder / ABOUT_FILE).read_text(encoding="utf-8"))
            voxel_um = tuple(float(size) for size in about["voxel_um"])
            settings = Settings(plane_um=voxel_um[0], detail=int(about.get("detail", 4)))
            preview = cls(
                grid_um=voxel_um[1], settings=settings, started=float(about["started"]),
                rotation=float(about.get("rotation", 0.0)), zoom=str(about.get("zoom", "")), folder=folder,
            )
            # As it was saved, whatever the settings allow today.
            preview.voxel_um = voxel_um
            preview.opened = True
            for name, noted in (about.get("lasers") or {}).items():
                store = PreviewStore.opened(folder / str(noted["folder"]), voxel_um, noted)
                window = noted.get("window")
                preview.lasers[str(name)] = Laser(
                    kept=store, now=None, window=(float(window[0]), float(window[1])) if window else None
                )
        except (OSError, KeyError, TypeError, ValueError, IndexError) as error:
            raise ValueError(f"{folder} holds no preview that can be read: {error}") from error
        return preview


@dataclass
class Entry:
    """A preview on disk, as the panel lists it."""

    name: str  # its folder's name: the time it began
    folder: Path
    started: float
    lasers: list[str]
    bytes: int


class PreviewFolder:
    """The folder all previews are saved in: one folder for each preview, named by
    the time it began, and ``settings.json`` for what the operator set here.

        <folder>/
          settings.json               the disk limit the operator chose
          2026-12-17_14-20-05/        one preview
            preview.json              zoom, detail, plane distance, lasers, what was explored
            488.zarr/                 one OME-Zarr store for each laser
            561.zarr/

    One limit covers all previews together. It comes from the configuration and can
    be changed by the operator, whose choice is remembered in ``settings.json``.
    """

    def __init__(self, root: str | Path, limit_gb: float = DISK_LIMIT_GB) -> None:
        self.root = Path(root).expanduser()
        try:
            default = float(limit_gb)
        except (TypeError, ValueError):
            default = DISK_LIMIT_GB
        self.default_gb = default if default > 0 else DISK_LIMIT_GB
        self._chosen_gb: float | None = None
        try:
            chosen = json.loads((self.root / SETTINGS_FILE).read_text(encoding="utf-8")).get("disk_limit_GB")
            if isinstance(chosen, (int, float)) and not isinstance(chosen, bool) and chosen > 0:
                self._chosen_gb = float(chosen)
        except (OSError, ValueError, AttributeError):
            pass
        self._entries: list[Entry] | None = None
        self._lock = threading.Lock()

    @property
    def limit_gb(self) -> float:
        return self._chosen_gb if self._chosen_gb is not None else self.default_gb

    @property
    def limit_bytes(self) -> int:
        return int(self.limit_gb * 1e9)

    def set_limit(self, gigabytes: float) -> float:
        """The operator chooses the limit, in gigabytes. It is remembered in the folder."""
        self._chosen_gb = min(max(float(gigabytes), 1.0), 100000.0)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            (self.root / SETTINGS_FILE).write_text(json.dumps({"disk_limit_GB": self._chosen_gb}), encoding="utf-8")
        except OSError:
            pass  # it holds until mesoSPIM is closed, at least
        return self._chosen_gb

    def new(self, started: float) -> Path:
        """Make the folder of a preview that begins now, and return it. Raises OSError
        when the folder cannot be made or written into."""
        self.root.mkdir(parents=True, exist_ok=True)
        name = preview_name(started)
        folder = self.root / name
        count = 1
        while folder.exists():  # two previews within one second
            count += 1
            folder = self.root / f"{name}_{count}"
        folder.mkdir()
        return folder

    def entries(self, *, again: bool = False) -> list[Entry]:
        """The previews on disk, the newest first. They are read once and then
        remembered; ``again`` reads the folder again."""
        with self._lock:
            if self._entries is None or again:
                self._entries = self._read()
            return list(self._entries)

    def _read(self) -> list[Entry]:
        found = []
        try:
            folders = [entry for entry in os.scandir(self.root) if entry.is_dir()]
        except OSError:
            return []
        for entry in folders:
            if entry.name.endswith(REMOVING):
                continue
            try:
                about = json.loads((Path(entry.path) / ABOUT_FILE).read_text(encoding="utf-8"))
                found.append(Entry(
                    name=entry.name, folder=Path(entry.path), started=float(about["started"]),
                    lasers=[str(name) for name in (about.get("lasers") or {})], bytes=int(about.get("bytes") or 0),
                ))
            except (OSError, KeyError, TypeError, ValueError):
                continue  # not a preview, or one that cannot be read
        found.sort(key=lambda one: one.started, reverse=True)
        return found

    def remove(self, name: str) -> bool:
        """Remove a preview from disk. Its folder is renamed at once, so that it is
        gone from the list, and deleted in the background, which can take a while."""
        with self._lock:
            entry = next((one for one in self._entries or self._read() if one.name == name), None)
            if entry is None:
                return False
            going = entry.folder.with_name(entry.folder.name + REMOVING)
            try:
                os.replace(entry.folder, going)
            except OSError:
                going = entry.folder  # it cannot be renamed (a file of it is open): deleted as it is
            if self._entries is not None:
                self._entries = [one for one in self._entries if one.name != name]
        threading.Thread(target=shutil.rmtree, args=(going,), kwargs={"ignore_errors": True},
                         name="mesospim-preview-remove", daemon=True).start()
        return True

    def tidy(self) -> None:
        """Delete what an earlier removal did not finish (mesoSPIM was closed meanwhile)."""
        try:
            left = [entry.path for entry in os.scandir(self.root) if entry.is_dir() and entry.name.endswith(REMOVING)]
        except OSError:
            return
        for path in left:
            threading.Thread(target=shutil.rmtree, args=(path,), kwargs={"ignore_errors": True},
                             name="mesospim-preview-remove", daemon=True).start()


def preview_name(started: float) -> str:
    """The name of a preview: the time it began, as a folder can be called."""
    return time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(started))


def _file_name(laser: str) -> str:
    """A laser's name as a folder can be called."""
    kept = "".join(letter if letter.isalnum() or letter in " ._-" else "_" for letter in str(laser)).strip(" .")
    return kept or "laser"


def _reason(error: Exception) -> str:
    """Why the system refused, in a few words and without the path."""
    return (getattr(error, "strerror", None) or str(error) or type(error).__name__).rstrip(".")


@dataclass
class _Frame:
    """A frame that may be kept, waiting to see whether the stage stood still."""

    at: float
    frame: object
    pixel_um: float
    laser: str
    place: tuple[float, float, float]  # z, y, x in micrometres
    why: str  # "moved", "time" or "laser"


class Previews:
    """Makes previews from the camera's frames and the stage's positions.

    Whoever listens to the microscope calls, in the order things happen:

    - :meth:`live_began` when the operator presses Live, and :meth:`live_ended`
      when Live stops;
    - :meth:`position` with every reading of the stage position;
    - :meth:`frame` with a camera frame, a few times a second.

    Every call takes the time it happened at, in seconds. The answer of
    :meth:`frame` says what changed, for the window to tell the page.

    **When a new preview begins.** With each start of Live; when the sample is
    rotated; and when a stage axis is zeroed or un-zeroed. After a rotation or a
    zeroing the same x, y and z no longer mean the same place in the specimen, and
    mixing the frames would draw a volume that is not there.

    **Which frames are kept.** A frame is kept when the stage has moved at least
    "Keep a plane every" in x, y or z since the last kept frame, which adds data;
    or when "Keep a frame every" has passed, which renews the frame at the place
    of the last one, so that a change of laser power or exposure shows up; or when
    another laser is on. In each case the frame is kept only if the stage is read
    at the same place a moment later. mesoSPIM reads the stage position a few times
    a second, so a frame taken during a fast move would be filed in the wrong
    place: it is passed over. Driving faster than this can follow leaves gaps.

    The frame the camera sees now is shown in any case, at the place the stage was
    last read at.
    """

    def __init__(
        self, settings: Settings | None = None, *, folder: str | Path | None = None, disk_limit_gb: float = DISK_LIMIT_GB
    ) -> None:
        """``folder`` is where previews are saved, each in a folder of its own, with
        ``disk_limit_gb`` for all of them together (see :class:`PreviewFolder`). Without
        a folder a preview is held in memory only, and is gone when it is let go."""
        self._lock = threading.RLock()
        self.settings = (settings or Settings()).cleaned()
        self.current: Preview | None = None
        # On disk: the folder all previews are saved in, an earlier preview the operator
        # has chosen to look at, and the previews that have ended and still have blocks
        # to be written. ``said`` is the last thing the operator has to be told, with a
        # count that goes up with each, so that the same sentence can be said twice.
        self.folder = PreviewFolder(folder, disk_limit_gb) if folder is not None else None
        self._looked_at: Preview | None = None
        self._finishing: list[Preview] = []
        self.said: tuple[int, str] = (0, "")
        self._writer: threading.Thread | None = None
        self._wake = threading.Event()
        self._closing = False
        self._noted_at = -1e9
        if self.folder is not None:
            self.folder.tidy()
        self.live = False
        self._fresh = False  # Live has begun: the next frame begins a new preview
        self._readings: deque[tuple[float, tuple[float, float, float]]] = deque(maxlen=64)
        self._waiting: _Frame | None = None
        self._kept_at: float | None = None
        self._kept_place: tuple[float, float, float] | None = None
        self._kept_laser: str | None = None
        self._zoom: str | None = None
        self._zoom_changed_at = -1e9
        self._zoom_changing = False
        self._zeros: tuple[float, ...] | None = None
        self._zeros_seen: tuple[float, ...] | None = None  # a change of zero, to be confirmed by the next reading
        self._frame_at = -1e9
        # How many frames were kept and passed over since Live began, for the tests and the log.
        self.kept = 0
        self.passed_over = 0

    # -- what the operator sets ----------------------------------------------------

    def set(self, **settings) -> Settings:
        """Change settings by name (``keep_s``, ``plane_um``, ``detail``) and return them
        all. "Keep a frame every" applies at once. The other two decide the grid of a
        preview, which cannot change once it exists: they apply from the next preview."""
        with self._lock:
            values = {"keep_s": self.settings.keep_s, "plane_um": self.settings.plane_um, "detail": self.settings.detail}
            for name, value in settings.items():
                if name in values and isinstance(value, (int, float)) and not isinstance(value, bool):
                    values[name] = value
            self.settings = Settings(**values).cleaned()
            if self.current is not None:
                self.current.settings.keep_s = self.settings.keep_s
            return self.settings

    # -- Live --------------------------------------------------------------------

    def live_began(self) -> None:
        """The operator has pressed Live: the next frame begins a new, empty preview."""
        with self._lock:
            self.live = True
            self._fresh = True
            self._waiting = None
            self.kept = self.passed_over = 0
            self._looked_at = None  # the preview that is being made is the one to show
            self._start_writing()

    @property
    def beginning(self) -> bool:
        """Whether Live has begun and its preview has not got a frame yet. ``current`` is
        then still the preview from before, which is no longer the one to show."""
        return self._fresh

    def live_ended(self) -> None:
        """Live has stopped. The preview stays as it is until Live is started again."""
        with self._lock:
            self.live = False
            self._waiting = None

    # -- the previews on disk ---------------------------------------------------------

    @property
    def shown(self) -> Preview | None:
        """The preview to show: an earlier one the operator chose to look at, or the
        one that is being made (or was made last)."""
        return self._looked_at if self._looked_at is not None else self.current

    def _say(self, sentence: str) -> None:
        self.said = (self.said[0] + 1, sentence)

    def listing(self) -> list[dict]:
        """The previews there are, the newest first, as the panel lists them: each with
        its ``name``, when it ``started`` (a timestamp), its ``lasers``, its size in
        ``bytes``, whether it is the one being made or made last (``now``), and whether
        it is the one ``shown``."""
        with self._lock:
            shown = self.shown
            listed = []
            current = self.current
            if current is not None and not self._fresh:
                listed.append({
                    "name": current.name, "started": current.started, "lasers": list(current.lasers),
                    "bytes": current.kept_bytes, "now": True, "shown": shown is current,
                })
            if self.folder is not None:
                unfinished = {preview.name: preview for preview in self._finishing}
                for entry in self.folder.entries():
                    if any(entry.name == one["name"] for one in listed):
                        continue
                    still = unfinished.get(entry.name)
                    listed.append({
                        "name": entry.name, "started": entry.started,
                        "lasers": list(still.lasers) if still is not None else entry.lasers,
                        "bytes": still.kept_bytes if still is not None else entry.bytes,
                        "now": False, "shown": shown is not None and shown.name == entry.name,
                    })
            return listed

    def on_disk(self) -> tuple[int, int] | None:
        """How much all previews take on disk and how much they may take, in bytes;
        None when previews are not saved."""
        if self.folder is None:
            return None
        return sum(one["bytes"] for one in self.listing()), self.folder.limit_bytes

    def select(self, name: str) -> bool:
        """The operator chose a preview of the list to look at. Returns whether it is
        the one shown now."""
        with self._lock:
            current = self.current
            if current is not None and name == current.name:
                self._looked_at = None
                return True
            if self.folder is None:
                return False
            still = next((preview for preview in self._finishing if preview.name == name), None)
            if still is not None:
                self._looked_at = still  # its last blocks are still in memory: shown from there
                return True
            entry = next((one for one in self.folder.entries() if one.name == name), None)
            if entry is None:
                return False
            try:
                self._looked_at = Preview.open(entry.folder)
            except ValueError as error:
                logger.warning("%s", error)
                self._say(f"The preview {name} cannot be opened: its folder cannot be read.")
                return False
            return True

    def remove(self, name: str) -> bool:
        """The operator removes an earlier preview: its folder is deleted from disk. The
        preview that is being made, or was made last, cannot be removed."""
        with self._lock:
            if self.folder is None or (self.current is not None and name == self.current.name):
                return False
            if any(preview.name == name for preview in self._finishing):
                return False  # it is still being written: in a moment
            if self._looked_at is not None and self._looked_at.name == name:
                self._looked_at = None
            return self.folder.remove(name)

    def set_limit(self, gigabytes: float) -> float | None:
        """The operator chooses how much all previews may take on disk, in gigabytes.
        It applies at once, and is remembered."""
        with self._lock:
            if self.folder is None:
                return None
            chosen = self.folder.set_limit(gigabytes)
            if self.current is not None and self.current.folder is not None:
                self.current.limit_bytes = self.folder.limit_bytes
                if self.current.full and self.current.kept_bytes < self.current.limit_bytes:
                    self.current.full = False  # there is room again
            self._wake.set()
            return chosen

    # -- writing to disk, in a thread of its own ------------------------------------------

    def _start_writing(self) -> None:
        if self.folder is None or self._closing or (self._writer is not None and self._writer.is_alive()):
            return
        self._writer = threading.Thread(target=self._write_on, name="mesospim-preview-write", daemon=True)
        self._writer.start()

    def _to_write(self) -> list[Preview]:
        with self._lock:
            current = [self.current] if self.current is not None and self.current.folder is not None else []
            return [*self._finishing, *current]

    def _write_on(self) -> None:
        """Write changed blocks to disk as they come, bring ``preview.json`` up to date
        now and then, and keep all previews together within the limit."""
        while not self._closing:
            busy = self._write_some()
            now = time.monotonic()
            if now - self._noted_at >= NOTE_EVERY_S:
                self._noted_at = now
                self._note()
            if not busy:
                self._wake.wait(0.25)
                self._wake.clear()

    def _write_some(self, most: int = 64) -> bool:
        """Write up to ``most`` blocks. Returns whether there was anything to write."""
        busy = False
        for preview in self._to_write():
            if preview.problem is not None:
                continue
            try:
                for laser in list(preview.lasers.values()):
                    for _ in range(most):
                        if not laser.kept.save_one():
                            break
                        busy = True
            except OSError as error:
                # The disk is full, or the folder has gone: nothing more is kept.
                logger.warning("A preview could not be saved to %s: %s", preview.folder, error)
                self._say(preview.cannot_save(error))
        return busy

    def _note(self) -> None:
        """Bring ``preview.json`` of every preview that is being written up to date, let
        go of the previews that are written out, and remove the oldest previews while
        all of them together are over the limit."""
        finished = False
        for preview in self._to_write():
            done = preview.unsaved == 0
            try:
                if preview.problem is None or done:
                    preview.save_about()
            except OSError as error:
                logger.warning("The description of a preview could not be saved to %s: %s", preview.folder, error)
            with self._lock:
                if preview in self._finishing and (done or preview.problem is not None):
                    self._finishing.remove(preview)
                    finished = True
        if self.folder is None:
            return
        if finished:
            self.folder.entries(again=True)
        self._keep_within_limit()

    def _keep_within_limit(self) -> None:
        with self._lock:
            limit = self.folder.limit_bytes
            kept = {self.current.name} if self.current is not None else set()
            kept |= {preview.name for preview in self._finishing}
            if self._looked_at is not None:
                kept.add(self._looked_at.name)  # not from under the operator's eyes
            listed = self.listing()
            total = sum(one["bytes"] for one in listed)
            oldest_first = sorted((one for one in listed if one["name"] not in kept), key=lambda one: one["started"])
        for one in oldest_first:
            if total <= limit:
                break
            if self.folder.remove(one["name"]):
                logger.info("The preview %s was removed: the previews had reached their limit on disk.", one["name"])
                total -= one["bytes"]

    def flush(self, timeout_s: float = CLOSE_S) -> bool:
        """Write what is still in memory to disk, within ``timeout_s``. Returns whether
        everything was written."""
        if self.folder is None:
            return True
        until = time.monotonic() + timeout_s
        while time.monotonic() < until:
            if not self._write_some():
                break
        self._note()
        return all(preview.unsaved == 0 for preview in self._to_write())

    def close(self, timeout_s: float = CLOSE_S) -> bool:
        """mesoSPIM is closing: Live is over, the writing thread is stopped, and what is
        still in memory is written, within ``timeout_s``. No file is left open."""
        with self._lock:
            self.live = False
            self._closing = True
        self._wake.set()
        writer = self._writer
        if writer is not None and writer is not threading.current_thread():
            writer.join(timeout=1.0)
        return self.flush(timeout_s)

    def zoom_changing(self, changing: bool, at: float) -> None:
        """mesoSPIM says that it is changing the zoom, or that it has finished."""
        with self._lock:
            self._zoom_changing = bool(changing)
            self._zoom_changed_at = at
            self._waiting = None

    # -- the stage -----------------------------------------------------------------

    # These three are called from mesoSPIM's own window with every frame of the camera
    # and every reading of the stage. They take no lock, so that they never wait for a
    # frame that is being put into the store in another thread: each reads or adds one
    # value, which Python does in one step.

    def position(self, at: float, place: tuple[float, float, float]) -> None:
        """A reading of the stage position: when it was read, and the place as
        (z, y, x) in micrometres, in the coordinates the tiles use."""
        self._readings.append((float(at), tuple(float(value) for value in place)))

    def thinning(self, pixel_um: float) -> int:
        """Every how many pixels of a camera frame are needed, for a frame with this
        pixel size: as many as fall on one voxel of the preview's grid, and never
        fewer pixels than the grid has voxels."""
        current = self.current
        if current is None or self._fresh:
            return self.settings.detail
        return max(1, int(current.voxel_um[1] / float(pixel_um) + 1e-6))

    def wants_frame(self, at: float) -> bool:
        """Whether a frame taken now would be looked at: a few a second are."""
        return self.live and at - self._frame_at >= 0.9 / FRAMES_PER_S

    # -- a frame -------------------------------------------------------------------

    def frame(
        self,
        at: float,
        frame,
        *,
        pixel_um: float,
        laser: str,
        zoom: str,
        place: tuple[float, float, float],
        rotation: float = 0.0,
        zeros: tuple[float, ...] = (),
    ) -> Changes:
        """Take in a camera frame and say what it changed.

        ``frame`` is the frame already thinned out (see :meth:`thinning`), with
        ``pixel_um`` the size of one of its pixels. ``place`` is where the stage was
        last read, as (z, y, x) in micrometres. ``rotation`` is the sample's angle in
        degrees, and ``zeros`` the zero of each stage axis (the position the operator
        sees minus the one the stage reports), by which a zeroing is noticed.
        """
        changes = Changes()
        place = tuple(float(value) for value in place)
        with self._lock:
            if not self.live:
                return changes
            self._frame_at = max(self._frame_at, at)
            self._readings.append((at, place))
            zeros = tuple(float(value) for value in zeros)
            if self._zoom is not None and zoom != self._zoom:
                self._zoom_changed_at = at
                self._waiting = None
            self._zoom = zoom
            if self._begins_anew(rotation, zeros):
                self._fresh = False
                # The frame is thinned out by the detail already (see thinning): its
                # pixels become the voxels of the new preview's grid.
                self._begin(pixel_um, rotation, zoom, changes)
                self._zeros = zeros
                self._zeros_seen = None
                self._waiting = None
                self._kept_at = self._kept_place = self._kept_laser = None
                changes.began = True
            preview = self.current
            if self._zoom_changing or at - self._zoom_changed_at < AFTER_ZOOM_S:
                self.passed_over += 1
                return changes  # the focus is away while the zoom changes: not a picture of this place
            preview.show_now(laser, frame, pixel_um, place, changes)
            self._decide(at, changes)
            if changes.said:
                self._say(changes.said)
            if changes.kept:
                self._wake.set()
            if self._waiting is None:
                why = self._why_keep(at, laser, place)
                if why is not None:
                    self._waiting = _Frame(at=at, frame=frame, pixel_um=pixel_um, laser=laser, place=place, why=why)
        return changes

    def _begin(self, grid_um: float, rotation: float, zoom: str, changes: Changes) -> None:
        """Begin a new preview. With a folder it is saved from its first frame on; when
        the folder cannot be written, the preview keeps nothing and says why."""
        started = time.time()
        before = self.current
        folder, problem = None, None
        if self.folder is not None:
            try:
                folder = self.folder.new(started)
            except OSError as error:
                problem = CANNOT_SAVE.format(folder=self.folder.root, reason=_reason(error))
                logger.warning("%s", problem)
        self.current = Preview(
            grid_um=grid_um, settings=self.settings, started=started, rotation=rotation, zoom=zoom, folder=folder,
            limit_bytes=self.folder.limit_bytes if folder is not None else None,
        )
        if problem is not None:
            self.current.problem = problem
            changes.said = problem
        if folder is not None:
            try:
                self.current.save_about()  # there from the start: the preview is listed, and found after a crash
            except OSError as error:
                self.current.cannot_save(error, changes)
        if before is not None and before.folder is not None and before.problem is None:
            self._finishing.append(before)  # its last blocks are still to be written
            self.folder.entries(again=True)
        self._wake.set()

    def _begins_anew(self, rotation: float, zeros: tuple[float, ...]) -> bool:
        if self.current is None or self._fresh:
            return True
        if abs(rotation - self.current.rotation) > ROTATION_DEG:
            return True
        if self._zeros is not None and len(zeros) == len(self._zeros):
            moved = any(abs(now - was) > ZERO_UM for now, was in zip(zeros, self._zeros))
            if not moved:
                self._zeros_seen = None
                return False
            # The two positions a zero is worked out from are not read in the same
            # instant, so one frame during a move can show a zero that is not there.
            # A zeroing is believed when two frames in a row show the same one.
            if self._zeros_seen is not None and all(
                abs(now - seen) <= ZERO_UM for now, seen in zip(zeros, self._zeros_seen)
            ):
                return True
            self._zeros_seen = zeros
        return False

    def _why_keep(self, at: float, laser: str, place: tuple[float, float, float]) -> str | None:
        """Whether a frame taken now is one to keep, and why."""
        preview = self.current
        if preview is None or preview.full:
            return None
        if self._kept_place is None or self._kept_at is None:
            return "moved"
        if laser != self._kept_laser:
            return "laser"
        if any(abs(now - was) >= preview.settings.plane_um for now, was in zip(place, self._kept_place)):
            return "moved"
        if at - self._kept_at >= preview.settings.keep_s:
            return "time"
        return None

    def _decide(self, at: float, changes: Changes) -> None:
        """Keep the frame that is waiting, or pass it over, once it can be told
        whether the stage stood still when it was taken."""
        waiting = self._waiting
        preview = self.current
        if waiting is None or preview is None:
            return
        if at - waiting.at < SETTLE_S:
            return
        # A reading taken long enough after the frame.
        after = next((place for when, place in self._readings if when >= waiting.at + SETTLE_S), None)
        if after is None:
            if at - waiting.at > GIVE_UP_S:
                self._waiting = None
                self.passed_over += 1
            return
        self._waiting = None
        # Half a step of the grid: the frame would be filed in the wrong voxel otherwise.
        still = all(abs(a - b) <= size / 2 for a, b, size in zip(after, waiting.place, preview.voxel_um))
        if not still:
            self.passed_over += 1
            return
        place = waiting.place
        if waiting.why == "time" and self._kept_place is not None:
            # Renewing the frame at the current place never adds data: it goes where
            # the last one went, though the stage may have crept by a little.
            place = self._kept_place
        if preview.keep(waiting.laser, waiting.frame, waiting.pixel_um, place, changes):
            self.kept += 1
            self._kept_at = waiting.at
            self._kept_place = place
            self._kept_laser = waiting.laser
