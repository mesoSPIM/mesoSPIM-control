"""The little a viewer needs to know about an OME-Zarr store.

Neuroglancer reads the store itself; this module reads just enough of the same
metadata to *place* the store (its axes, voxel size and translation) and to
*name* its channels (the ``omero`` block, when there is one), with the standard
library only. Both OME-Zarr generations are read: 0.4 on zarr v2 (``.zattrs``)
and 0.5 on zarr v3 (``zarr.json``).

One thing reads image data: :func:`sample_window`, for a channel whose store
gives no contrast window, looks at a small coarse sample of its pixels. It uses
the ``zarr`` package mesoSPIM-control writes its stores with, and does without
when it is missing.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

# OME axis unit spellings, and what neuroglancer turns them into: a base SI unit
# and a factor. Mirrors OME_UNITS in neuroglancer's datasource/zarr/ome.js.
_UNITS: dict[str, tuple[str, float]] = {
    "": ("", 1.0),
    "meter": ("m", 1.0),
    "decimeter": ("m", 1e-1),
    "centimeter": ("m", 1e-2),
    "millimeter": ("m", 1e-3),
    "micrometer": ("m", 1e-6),
    "micron": ("m", 1e-6),
    "nanometer": ("m", 1e-9),
    "picometer": ("m", 1e-12),
    "angstrom": ("m", 1e-10),
    "m": ("m", 1.0),
    "cm": ("m", 1e-2),
    "mm": ("m", 1e-3),
    "um": ("m", 1e-6),
    "µm": ("m", 1e-6),  # micro sign
    "μm": ("m", 1e-6),  # greek mu
    "nm": ("m", 1e-9),
    "second": ("s", 1.0),
    "millisecond": ("s", 1e-3),
    "microsecond": ("s", 1e-6),
    "minute": ("s", 60.0),
    "hour": ("s", 3600.0),
    "s": ("s", 1.0),
    "ms": ("s", 1e-3),
}


class NotAStore(ValueError):
    """The path does not hold OME-Zarr this viewer accepts.

    Accepted: OME-NGFF 0.4 on zarr v2, or 0.5 on zarr v3, whose axes are
    ``t, c, z, y, x`` or some of them, in that order, always with ``z, y, x``.
    So a ``(t, c, z, y, x)`` store opens, and so do ``(z, y, x)``, ``(c, z, y, x)``
    and ``(t, z, y, x)``: an axis that is left out counts as one step long. How the
    arrays are chunked or sharded is not looked at, but for a quick picture a
    chunk should hold one time point of one channel, as the acquisition software
    writes them.

    ``reason`` is set where the folder is recognised as an OME-Zarr store but
    cannot be shown: why, in a few words without the path, for a sentence that
    names the folder itself. It is None for a folder that is no store at all.
    """

    def __init__(self, message: str, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason


class NotSupported(NotAStore):
    """The path is an OME-Zarr image, but in a form this viewer does not read.

    Kept apart from a folder that is no image at all, so that such a store is
    reported as what it is rather than mistaken for a folder of acquisitions.
    """


VERSIONS = {"0.4": "zarr2", "0.5": "zarr3"}
AXES = ("t", "c", "z", "y", "x")


@dataclass(frozen=True)
class Axis:
    name: str
    type: str  # "space", "time", "channel" or ""
    unit: str  # as written in the store, e.g. "micrometer"; "" when absent

    @property
    def si(self) -> tuple[str, float]:
        """The base SI unit and the factor from the written unit to it."""
        return _UNITS.get(self.unit, ("", 1.0))

    @property
    def is_channel(self) -> bool:
        return self.type == "channel"


@dataclass(frozen=True)
class Channel:
    label: str
    color: str | None = None  # "#rrggbb"
    window: tuple[float, float] | None = None  # black and white points
    limits: tuple[float, float] | None = None  # the range the sliders cover
    active: bool = True


@dataclass(frozen=True)
class Store:
    path: Path
    format: str  # "zarr2" or "zarr3"
    axes: tuple[Axis, ...]
    scale: tuple[float, ...]  # level 0, per axis, in the axis's written unit
    translation: tuple[float, ...]  # level 0, per axis, in the written unit
    shape: tuple[int, ...]  # level 0
    channels: tuple[Channel, ...]
    levels: tuple[str, ...] = ()  # the pyramid's array paths, finest first
    # The largest value a voxel can hold (65535 for a camera's 16 bits), or None
    # when the store does not say or holds fractions.
    top: float | None = None
    # When the store's own description file was last written, and how long it is. The
    # microscope's writer writes that file anew with every stack it begins, so a change
    # here says "this store is being written again" without a look at any of its data.
    stamp: tuple[int, int] = (0, 0)

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def channel_axis(self) -> int | None:
        for index, axis in enumerate(self.axes):
            if axis.is_channel:
                return index
        return None

    def axis_index(self, name: str) -> int:
        for index, axis in enumerate(self.axes):
            if axis.name == name:
                return index
        raise KeyError(f"{self.path.name} has no axis called {name!r}")

    @property
    def channel_count(self) -> int:
        at = self.channel_axis
        return self.shape[at] if at is not None else 1


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _hex(color: object) -> str | None:
    if not isinstance(color, str):
        return None
    digits = color.lstrip("#")
    if len(digits) != 6:
        return None
    try:
        int(digits, 16)
    except ValueError:
        return None
    return f"#{digits.lower()}"


def _pair(block: object, low: str, high: str) -> tuple[float, float] | None:
    if not isinstance(block, dict):
        return None
    try:
        a, b = float(block[low]), float(block[high])
    except (KeyError, TypeError, ValueError):
        return None
    return (a, b) if b > a else None


def _omero_channels(omero: object) -> list[Channel]:
    if not isinstance(omero, dict) or not isinstance(omero.get("channels"), list):
        return []
    found = []
    for index, raw in enumerate(omero["channels"]):
        if not isinstance(raw, dict):
            continue
        window = raw.get("window")
        limits = _pair(window, "min", "max")
        chosen = _pair(window, "start", "end")
        if chosen is not None and chosen == limits:
            # Black at the lowest value the data can hold and white at the highest is what
            # a writer puts down when nobody has chosen a contrast (the OME-Zarr rules
            # ask for some numbers). Shown as it stands, a 16-bit picture would be almost
            # black. It is taken as "nothing said", and the contrast sets itself.
            chosen = None
        found.append(
            Channel(
                label=str(raw.get("label") or f"channel {index}"),
                color=_hex(raw.get("color")),
                window=chosen,
                limits=limits,
                active=bool(raw.get("active", True)),
            )
        )
    return found


def _transforms(rank: int, transforms: object) -> tuple[list[float], list[float]]:
    """Compose a list of OME coordinate transformations into (scale, translation).

    Applied in order, as neuroglancer does: a later transformation acts on the
    result of the earlier one.
    """
    scale = [1.0] * rank
    translation = [0.0] * rank
    if not isinstance(transforms, list):
        return scale, translation
    for step in transforms:
        if not isinstance(step, dict):
            continue
        kind = step.get("type")
        if kind == "scale" and isinstance(step.get("scale"), list):
            for i, s in enumerate(step["scale"][:rank]):
                scale[i] *= float(s)
                translation[i] *= float(s)
        elif kind == "translation" and isinstance(step.get("translation"), list):
            for i, t in enumerate(step["translation"][:rank]):
                translation[i] += float(t)
    return scale, translation


# The largest value of each whole-number type, by its name in zarr v3 ("uint16")
# and in zarr v2 ("<u2": two bytes, unsigned).
_TOPS = {"uint8": 255.0, "uint16": 65535.0, "uint32": 4294967295.0, "int8": 127.0, "int16": 32767.0, "int32": 2147483647.0}
_TOPS_V2 = {"u1": "uint8", "u2": "uint16", "u4": "uint32", "i1": "int8", "i2": "int16", "i4": "int32"}


def _array_about(level: Path) -> tuple[list[int] | None, float | None]:
    """An array's shape, and the largest value its voxels can hold (None for fractions and
    unknown types), from zarr v3's ``zarr.json`` or v2's ``.zarray``. One read of the one
    file: a store that is being watched is described again at every look."""
    for description, key in ((level / "zarr.json", "data_type"), (level / ".zarray", "dtype")):
        described = _read_json(description)
        if isinstance(described, dict) and isinstance(described.get("shape"), list):
            name = described.get(key)
            top = _TOPS.get(_TOPS_V2.get(name.lstrip("<>|="), name)) if isinstance(name, str) else None
            return [int(n) for n in described["shape"]], top
    return None, None


def _check_axes(root: Path, axes: tuple[Axis, ...]) -> None:
    """Refuse axes other than ``t, c, z, y, x`` or an in-order part of them with z, y, x."""
    names = [axis.name for axis in axes]
    in_order = [name for name in AXES if name in names]
    if names != in_order or not {"z", "y", "x"} <= set(names):
        raise NotSupported(
            f"{root} declares axes {names}; accepted are {list(AXES)} or some of them, "
            "in that order, always with z, y and x",
            reason=f"its axes are {', '.join(names)}, not t, c, z, y, x or some of them in that order",
        )
    for axis in axes:
        if axis.name == "c" and axis.type != "channel":
            raise NotSupported(
                f"{root}: axis c must be of type 'channel'", reason="its axis c is not of type channel"
            )


def read_store(path: str | Path) -> Store:
    """Describe the OME-Zarr store at ``path``.

    A stack saved as TIFF, raw or BigDataViewer HDF5 is described the same way: the
    page is shown it as an OME-Zarr store that is made up as it is read (``filestack.py``).
    """
    root = Path(path).expanduser().resolve()
    from . import filestack  # here, not above: filestack is built on this module

    in_a_file = filestack.virtual(root)
    if in_a_file is not None:
        return in_a_file.store
    attrs: dict | None
    fmt: str
    if (root / "zarr.json").is_file():
        fmt = "zarr3"
        description = root / "zarr.json"
        described = _read_json(description) or {}
        attrs = described.get("attributes") if isinstance(described, dict) else None
    elif (root / ".zattrs").is_file():
        fmt = "zarr2"
        description = root / ".zattrs"
        attrs = _read_json(description)
    else:
        raise NotAStore(f"{root} holds neither zarr.json nor .zattrs")
    if not isinstance(attrs, dict):
        raise NotAStore(
            f"{root}: the store's attributes could not be read", reason="its metadata could not be read"
        )

    ome = attrs.get("ome") if isinstance(attrs.get("ome"), dict) else attrs
    multiscales = ome.get("multiscales")
    if not isinstance(multiscales, list) or not multiscales or not isinstance(multiscales[0], dict):
        raise NotAStore(f"{root} carries no OME multiscales metadata")
    multiscale = multiscales[0]
    version = str(ome.get("version", multiscale.get("version", "")))
    if version.startswith("0.6"):
        # 0.6 moved the axes and reshaped the transformations; the neuroglancer the
        # page is built on (2.41) does not read it yet, so neither does this viewer.
        raise NotSupported(
            f"{root} is OME-NGFF {version}, which this viewer does not read yet; "
            "accepted are 0.4 on zarr v2 and 0.5 on zarr v3",
            reason=f"it is OME-NGFF {version}, which the viewer does not read yet",
        )
    if VERSIONS.get(version) != fmt:
        raise NotSupported(
            f"{root} is OME-NGFF {version or 'of no stated version'!s} on {fmt}; "
            "accepted are 0.4 on zarr v2 and 0.5 on zarr v3",
            reason=f"it is OME-NGFF {version or 'of no stated version'!s} on {fmt}, "
            "not 0.4 on zarr v2 or 0.5 on zarr v3",
        )

    axes = tuple(
        Axis(
            name=str(axis.get("name", i)),
            type=str(axis.get("type", "")),
            unit=str(axis.get("unit", "") or ""),
        )
        for i, axis in enumerate(multiscale.get("axes", []))
        if isinstance(axis, dict)
    )
    _check_axes(root, axes)
    rank = len(axes)
    datasets = multiscale.get("datasets")
    if not isinstance(datasets, list) or not datasets or not isinstance(datasets[0], dict):
        raise NotSupported(
            f"{root}: the multiscale names no datasets", reason="its metadata names no image data"
        )
    level0 = datasets[0]
    inner_scale, inner_translation = _transforms(rank, level0.get("coordinateTransformations"))
    outer_scale, outer_translation = _transforms(rank, multiscale.get("coordinateTransformations"))
    scale = [inner_scale[i] * outer_scale[i] for i in range(rank)]
    translation = [
        inner_translation[i] * outer_scale[i] + outer_translation[i] for i in range(rank)
    ]

    level_path = root / str(level0.get("path", "0"))
    shape, top = _array_about(level_path)
    if shape is None or len(shape) != rank:
        raise NotSupported(
            f"{root}: level {level0.get('path', '0')!s} has no readable array shape",
            reason="its image data could not be read",
        )

    omero = ome.get("omero", attrs.get("omero"))
    channels = _omero_channels(omero)
    return Store(
        path=root,
        format=fmt,
        axes=axes,
        scale=tuple(scale),
        translation=tuple(translation),
        shape=tuple(shape),
        channels=tuple(channels),
        levels=tuple(
            str(dataset.get("path", index))
            for index, dataset in enumerate(datasets)
            if isinstance(dataset, dict)
        ),
        top=top,
        stamp=_stamp(description),
    )


def _stamp(path: Path) -> tuple[int, int]:
    try:
        about = path.stat()
    except OSError:
        return (0, 0)
    return (about.st_mtime_ns, about.st_size)


@dataclass(frozen=True)
class Level:
    """One copy of a store's pyramid: its array, and how the array is cut into files.

    ``files`` is the shape of what one file on disk holds, per axis: the shard
    where the array is sharded, the chunk where it is not.
    """

    path: str  # the array's folder inside the store, "0" for the finest
    shape: tuple[int, ...]
    files: tuple[int, ...]
    # How a file is named after its place in the array: what stands in front ("c/" in
    # zarr v3, nothing in zarr v2) and what stands between the numbers ("/" or ".").
    prefix: str = "c/"
    separator: str = "/"

    def file_of(self, index: tuple[int, ...]) -> str:
        """The name, below the array's folder, of the file at a place in the array."""
        return self.prefix + self.separator.join(str(int(part)) for part in index)

    def index_of(self, name: str) -> tuple[int, ...] | None:
        """Where in the array a chunk file sits, from its path below the array's folder.

        ``c/0/1/5/3/2`` (zarr v3), ``0.1.5.3.2`` or ``0/1/5/3/2`` (zarr v2); None for
        anything that is not a chunk file of this array.
        """
        parts = name.replace(".", "/").split("/")
        if parts and parts[0] == "c":
            parts = parts[1:]
        if len(parts) != len(self.shape) or not all(part.isdigit() for part in parts):
            return None
        return tuple(int(part) for part in parts)

    def count(self, axis: int) -> int:
        """How many files the array is cut into along one axis."""
        return -(-self.shape[axis] // self.files[axis])


def read_levels(store: Store) -> tuple[Level, ...]:
    """The store's pyramid as it is on disk now, finest first.

    A level whose array cannot be read yet -- being created at this moment --
    is left out, and so are the coarser ones after it.
    """
    from . import filestack

    try:
        in_a_file = filestack.virtual(store.path)
    except ValueError:  # the file has gone, or can no longer be read
        return ()
    if in_a_file is not None:
        return in_a_file.levels
    found = []
    for path in store.levels or ("0",):
        folder = store.path / path
        described = _read_json(folder / "zarr.json")
        if isinstance(described, dict) and isinstance(described.get("shape"), list):
            grid = described.get("chunk_grid")
            configuration = grid.get("configuration") if isinstance(grid, dict) else None
            files = configuration.get("chunk_shape") if isinstance(configuration, dict) else None
            naming = described.get("chunk_key_encoding")
            naming = naming if isinstance(naming, dict) else {}
            plain = naming.get("name", "default") != "default"   # "v2": the numbers alone
            given = naming.get("configuration")
            separator = str((given if isinstance(given, dict) else {}).get("separator", "." if plain else "/"))
            prefix = "" if plain else f"c{separator}"
        else:
            described = _read_json(folder / ".zarray")
            files = described.get("chunks") if isinstance(described, dict) else None
            separator = str(described.get("dimension_separator", ".")) if isinstance(described, dict) else "."
            prefix = ""
        if not isinstance(described, dict) or not isinstance(files, list):
            break
        shape = described.get("shape")
        if not isinstance(shape, list) or len(shape) != len(files) or not all(files):
            break
        found.append(
            Level(
                path=path,
                shape=tuple(int(n) for n in shape),
                files=tuple(int(n) for n in files),
                prefix=prefix,
                separator=separator,
            )
        )
    return tuple(found)


# How many planes of a copy are looked at to set a channel's contrast.
SAMPLE_PLANES = 16
# A copy is sampled only while one plane of it costs at most this much to read. A
# plane's chunks are decoded whole, so a plane of the finest copy of a big tile,
# whose chunks run to hundreds of megabytes, is left alone.
SAMPLE_BYTES = 32 * 2**20


def sample_window(store: Store, channel: int | None = None) -> tuple[float, float] | None:
    """A contrast window for one channel, from a small coarse sample of its voxels.

    For a channel whose store gives no contrast window: the writers of the
    acquisition software leave it out, and the engine's default of the whole
    0..65535 range shows a camera's few thousand counts as nearly black. The
    sample is a picture of the whole stack, and the window runs from its
    background to just under its brightest voxels (:func:`robust_window`): the
    coarsest copy in the store's pyramid, at the first time
    point, through up to ``SAMPLE_PLANES`` planes spread over the depth.

    While a store is being written, the coarsest copy is the last to get its
    chunks -- one chunk of it covers a good part of the stack's depth -- so a
    copy that holds nothing yet is passed over for the next finer one, as far
    as one whose planes are still cheap to read (``SAMPLE_BYTES``). The
    contrast is then set from the first planes to land.

    ``channel`` is the index along the store's channel axis (None for a store
    without one). Voxels still at the array's fill value have not been written
    yet and are left out, so a store the microscope has only just begun gives
    None, as does one whose sample is flat or that cannot be read; the caller
    asks again when more has landed.
    """
    from . import filestack

    try:
        in_a_file = filestack.virtual(store.path)
        if in_a_file is not None:
            # One without smaller copies is sampled in its middle (VirtualStore.sample):
            # left to the page, it stayed black in the volume view, where the page does
            # not measure.
            return robust_window(in_a_file.sample(SAMPLE_PLANES))
    except Exception as error:  # noqa: BLE001 -- a file that has gone or cannot be read
        logger.debug("no contrast from %s: %s", store.path, error)
        return None
    try:
        import numpy as np
        import zarr
    except ImportError:
        logger.info("zarr is not installed: the contrast of %s is not set from its data", store.path)
        return None
    for level in reversed(store.levels or ("0",)):
        try:
            array = zarr.open_array(store=str(store.path / level), mode="r")
            if _plane_bytes(store, array) > SAMPLE_BYTES:
                return None  # and the finer copies cost more still
            selection = []
            for axis, length in zip(store.axes, array.shape):
                if axis.name == "t":
                    selection.append(0)
                elif axis.is_channel:
                    selection.append(channel or 0)
                elif axis.name == "z" and length > SAMPLE_PLANES:
                    selection.append(np.linspace(0, length - 1, SAMPLE_PLANES).round().astype(int))
                else:
                    selection.append(slice(None))
            sample = np.asarray(array.get_orthogonal_selection(tuple(selection)))
        except Exception as error:  # noqa: BLE001 -- a store being written may be half there
            logger.debug("no contrast sample from %s/%s: %s", store.path, level, error)
            return None
        written = sample[sample != array.fill_value] if array.fill_value is not None else sample
        if written.size == 0:
            continue  # nothing of this copy is written yet
        window = robust_window(written)
        if window is not None:
            return window
    return None


# The black point sits at the camera's background and the white point just under
# the brightest structure: a single hot pixel must not decide the contrast.
LOW_PERCENTILE = 1.0
HIGH_PERCENTILE = 99.95


def robust_window(values) -> tuple[float, float] | None:
    """A contrast window for a sample of voxel values, or None when it is flat.

    From the background (the 1st percentile) to just under the brightest
    voxels (the 99.95th percentile), opened up by a tenth so the brightest
    structure is not clipped.
    """
    import numpy as np

    values = np.asarray(values)
    if values.size == 0:
        return None
    low, high = (float(v) for v in np.percentile(values, [LOW_PERCENTILE, HIGH_PERCENTILE]))
    if high <= low:
        low, high = float(values.min()), float(values.max())
        if high <= low:
            return None
    return (low, low + (high - low) * 1.1)


def _plane_bytes(store: Store, array) -> int:
    """What reading one plane of ``array`` decodes: every chunk the plane crosses, whole."""
    chunks = tuple(array.chunks)
    total = array.dtype.itemsize
    for index, axis in enumerate(store.axes):
        if axis.name == "z":
            total *= chunks[index]
        elif axis.name in ("y", "x"):
            total *= array.shape[index]
    return total
