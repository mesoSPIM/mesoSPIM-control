"""A preview: what the camera saw while mesoSPIM's Live was on, put where the stage was.

In Live the camera streams and nothing is saved. The operator drives the stage to
find the specimen and to decide where to acquire. A preview keeps some of the
frames that go by and places each at the stage position it was taken at, in the
coordinates the tiles of an acquisition use. Driving around so paints a rough
picture in three dimensions of where one has been. It is for finding one's way,
not for measuring.

Three things live here:

- :class:`PreviewStore` is one laser's image data: a small zarr store held in
  memory, which the page reads like any other store. Unlike the stack of a run it
  is cut into blocks in x and y as well as in depth, any block can be written
  again, and only the blocks that were visited exist.
- :class:`Preview` is one preview: its grid, and for every laser that was used a
  store of the frames that were kept and a second store that holds only the frame
  the camera sees right now.
- :class:`Previews` decides. It is told every stage position and handed the
  camera's frames, and it works out when a new preview begins and which frames
  are kept (:meth:`Previews.frame`).

Nothing here knows about Qt, about the page, or about mesoSPIM-control's classes:
numpy arrays and numbers come in, the names of the files that changed go out.
"""

from __future__ import annotations

import json
import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field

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

AXES = ("z", "y", "x")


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
    """One laser's image data of a preview, as a zarr store held in memory.

    The page reads it as an OME-Zarr store with ``(t, c, z, y, x)`` axes, 16-bit and
    uncompressed, in two sizes: the grid itself and a copy four times coarser. A plane
    is written at a place of the grid, which is counted in whole voxels from zero
    micrometres, so the same stage position always means the same voxel.

    The store says it is a little larger than what has been written, in every
    direction. When a plane falls outside of that, the store grows. Its blocks are
    then numbered from another corner, so the page has to be given the store anew:
    :attr:`revision` goes up by one, and the page reads ``<name>.<revision>``.
    """

    def __init__(self, voxel_um: tuple[float, float, float], *, chunk: tuple[int, int, int] = CHUNK) -> None:
        self.voxel_um = tuple(float(size) for size in voxel_um)  # z, y, x
        self.chunk = tuple(int(size) for size in chunk)
        # The store grows in steps of this many voxels, so that a block of the grid
        # and a block of the smaller copy begin at the same places.
        self.unit = tuple(size * factor for size, factor in zip(self.chunk, COARSER))
        self._lock = threading.Lock()
        # The blocks that exist, by level (0: the grid, 1: the smaller copy) and by
        # their number along z, y and x, counted in the whole grid and not in the store.
        self._blocks: dict[tuple[int, int, int, int], object] = {}
        # What the store says it covers, in voxels of the grid: low and high corner.
        self.low: tuple[int, int, int] | None = None
        self.high: tuple[int, int, int] | None = None
        self.revision = 0
        self._lows: dict[int, tuple[int, int, int]] = {}  # of each revision, for a page still reading the one before
        # The box of what has been written, in voxels of the grid, or None.
        self.written: tuple[tuple[int, int, int], tuple[int, int, int]] | None = None
        self.bytes = 0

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
        if plane.ndim != 2 or plane.size == 0:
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
        return files, grew

    def _write_level(self, level: int, plane, place: tuple[int, int, int]) -> list[str]:
        import numpy as np

        z, y, x = place
        height, width = plane.shape
        cz, cy, cx = self.chunk
        files = []
        block_z = z // cz
        for block_y in range(y // cy, (y + height - 1) // cy + 1):
            for block_x in range(x // cx, (x + width - 1) // cx + 1):
                key = (level, block_z, block_y, block_x)
                block = self._blocks.get(key)
                if block is None:
                    block = self._blocks[key] = np.zeros(self.chunk, dtype="<u2")
                    self.bytes += block.nbytes
                # The part of the plane that lies in this block.
                y0, y1 = max(y, block_y * cy), min(y + height, (block_y + 1) * cy)
                x0, x1 = max(x, block_x * cx), min(x + width, (block_x + 1) * cx)
                block[z - block_z * cz, y0 - block_y * cy : y1 - block_y * cy, x0 - block_x * cx : x1 - block_x * cx] = (
                    plane[y0 - y : y1 - y, x0 - x : x1 - x]
                )
                files.append(self._file(level, (block_z, block_y, block_x)))
        return files

    def clear(self) -> list[str]:
        """Take everything out of the store, and return the files that changed (they
        are gone). The store keeps saying what it covers, so the page keeps it."""
        with self._lock:
            files = [self._file(level, (bz, by, bx)) for level, bz, by, bx in self._blocks]
            self._blocks.clear()
            self.bytes = 0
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
            block = self._blocks.get((level, bz + first[0], by + first[1], bx + first[2]))
            return None if block is None else block.tobytes()

    def _describe(self) -> dict[str, bytes]:
        dz, dy, dx = self.voxel_um
        shape = [self.high[a] - self.low[a] for a in range(3)]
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
                self.low[0] * dz + (factor[0] - 1) / 2 * dz,
                self.low[1] * dy,
                self.low[2] * dx,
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
    now: PreviewStore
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

    def add(self, laser: str, which: str, files: list[str], grew: bool) -> None:
        if files:
            self.files.setdefault((laser, which), []).extend(files)
        if grew and (laser, which) not in self.grown:
            self.grown.append((laser, which))

    def __bool__(self) -> bool:
        return bool(self.files or self.grown or self.lasers or self.began or self.full)


def thinned(frame, every: int):
    """A camera frame with one pixel in ``every`` kept along both sides, as a copy of
    its own: ``frame[::every, ::every]``.

    mesoSPIM hands the frame over turned by a quarter, as the camera window shows it,
    without having moved its pixels. Picking pixels out of the turned frame goes
    against the order they lie in memory, which is slow for a large camera. So the pixels are picked in the camera's own orientation, and the small
    result is turned. This runs in mesoSPIM's own window, a few times a second.
    """
    import numpy as np

    frame = np.asarray(frame)
    every = max(1, int(every))
    if frame.ndim != 2:
        return np.ascontiguousarray(frame[::every, ::every])
    # As the camera delivered it: frame = raw.T[::-1], so raw = frame[::-1].T.
    raw = frame[::-1].T
    if not raw.flags.c_contiguous:
        return np.ascontiguousarray(frame[::every, ::every])  # not turned: picked as it lies
    small = raw[::every, (frame.shape[0] - 1) % every :: every]
    return np.ascontiguousarray(small.T[::-1])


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
    """

    def __init__(
        self, *, grid_um: float, settings: Settings, started: float, rotation: float = 0.0, zoom: str = ""
    ) -> None:
        self.settings = settings.cleaned()
        self.started = float(started)
        self.name = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(self.started))
        self.zoom = str(zoom)
        self.rotation = float(rotation)
        self.voxel_um = (self.settings.plane_um, float(grid_um), float(grid_um))  # z, y, x
        self.lasers: dict[str, Laser] = {}
        self.on_camera: str | None = None  # the laser of the frame the camera sees now
        self.full = False

    @property
    def bytes(self) -> int:
        return sum(laser.kept.bytes + laser.now.bytes for laser in self.lasers.values())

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
            laser = self.lasers[name] = Laser(
                kept=PreviewStore(self.voxel_um), now=PreviewStore(self.voxel_um, chunk=NOW_CHUNK)
            )
            changes.lasers.append(name)
        return laser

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
        that has reached its limit keeps nothing more."""
        if self.full:
            return False
        if self.bytes >= MEMORY_BYTES:
            self.full = True
            changes.full = True
            return False
        here = self._laser(laser, changes)
        fitted, place = self._on_grid(frame, pixel_um, place_um, here.kept)
        files, grew = here.kept.write(fitted, place)
        changes.add(laser, "kept", files, grew)
        changes.kept = True
        return True

    def channel(self, laser: str) -> Channel:
        return Channel(label=laser, window=self.lasers[laser].window if laser in self.lasers else None)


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

    def __init__(self, settings: Settings | None = None) -> None:
        self._lock = threading.RLock()
        self.settings = (settings or Settings()).cleaned()
        self.current: Preview | None = None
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

    def live_ended(self) -> None:
        """Live has stopped. The preview stays as it is until Live is started again."""
        with self._lock:
            self.live = False
            self._waiting = None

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
                self.current = Preview(
                    grid_um=pixel_um, settings=self.settings, started=time.time(), rotation=rotation, zoom=zoom
                )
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
            if self._waiting is None:
                why = self._why_keep(at, laser, place)
                if why is not None:
                    self._waiting = _Frame(at=at, frame=frame, pixel_um=pixel_um, laser=laser, place=place, why=why)
        return changes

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
