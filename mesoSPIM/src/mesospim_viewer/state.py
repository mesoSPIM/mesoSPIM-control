"""Turning a few placed stores into what the page shows.

Everything here is a pure function from plain data to JSON. An acquisition is a
:class:`Layer` here and becomes one engine layer *per channel*, all sharing the
same sources and composited on the graphics card by their brightness. One layer
per channel is how neuroglancer's own multichannel setup arranges an OME-Zarr,
and the only arrangement that reads a store whose chunks hold one channel each:
the engine reads every channel of a voxel from one chunk, so a channel dimension
across chunks draws nothing. Each source is a neuroglancer source with a
``transform`` carrying its shift.

Each engine layer is described the way neuroglancer itself would write it
(``type``, ``source``, ``shader``, ``shaderControls``...), so
:func:`engine_state` is a state stock neuroglancer restores. The page is given
the same description with three things added, each under a name beginning with
an underscore: which acquisition and channel the layer belongs to, and a
lasting name for every source. With those the page brings a layer into line
*in place* -- one source added, one read again, one control moved -- instead of
building it anew, so a tile landing never blanks the picture or resets a
control (``source/src/layers.js``).

The shader's text is the same for every channel, and what differs -- the
contrast window, the colour -- travels as the values of its controls. A window
measured from the data later is then a control moving, not a new program.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from .omezarr import Channel, Store

# False colours for channels the store does not colour itself. One channel is
# white; several take turns around a palette that reads well when overlaid.
PALETTE = ("#00ff66", "#ff33ff", "#33ccff", "#ffbf1a", "#ff4d4d", "#a0a0ff", "#ffffff")

# False colours by excitation wavelength in nanometres, the same the mesoSPIM
# OME-Zarr writer puts into a store's omero block.
WAVELENGTH_COLOURS = {
    "405": "#5a73ff",
    "488": "#00ff66",
    "561": "#ffbf1a",
    "640": "#ff33ff",
    "647": "#ff33ff",
    "785": "#ffffff",
}

LAYOUTS = ("xy", "yz", "xz", "4panel", "3d", "xy-3d", "yz-3d", "xz-3d")

SEPARATOR = " · "  # between acquisition and channel in an engine layer's name


@dataclass(frozen=True)
class Placement:
    """One store inside a layer, and where it goes.

    ``offset`` shifts the store from where its own metadata puts it; ``origin``
    places the store's first voxel at an absolute coordinate instead, ignoring
    the metadata's translation. Both are keyed by axis name and measured in the
    axis's own unit as written in the store (micrometres for a mesoSPIM tile).

    ``id`` names the source for as long as it is shown, whatever address the
    page reads it at: the address changes when the store's shape has (a time
    point appended), and the page then reads that one source again.
    """

    store: Store
    url: str
    offset: dict[str, float] = field(default_factory=dict)
    origin: dict[str, float] | None = None
    # For a store that holds one channel of its acquisition, when a writer saves one
    # store per tile *and* channel: which channel it is, as its own metadata says.
    # Stores of different channels then feed different channel layers.
    channel: Channel | None = None
    id: str = ""

    def shift_voxels(self, index: int) -> float:
        axis = self.store.axes[index]
        shift = self.offset.get(axis.name, 0.0)
        if self.origin is not None and axis.name in self.origin:
            shift += self.origin[axis.name] - self.store.translation[index]
        return shift / self.store.scale[index]


@dataclass(frozen=True)
class Running:
    """A stack the microscope is acquiring right now, shown from memory.

    One channel of one tile at one time point (see ``running.py``): a source of
    its own in that channel's layer until the stack is on disk.
    """

    id: str
    url: str
    channel: Channel
    index: int = 0  # which channel of the running stack's own store it is
    voxel_um: tuple[float, float, float] | None = None  # of the stack itself: z, y, x
    timed: bool = True
    times: int = 1  # the time points there are once this stack is acquired: its own, counted from one
    # The stack is on disk now and the tile there is taking over: the page lets
    # the running stack go as soon as the tile's picture is up.
    retiring: bool = False


@dataclass(frozen=True)
class OverviewSource:
    """A small picture of all the tiles of a layer, as the page is told of it.

    ``tiles`` gives, for the address of every tile it stands in for, how many times
    coarser the overview is than the tile (across, and by the volume of a voxel). The
    page draws the overview in place of a tile once the screen asks for nothing finer.
    """

    id: str
    url: str
    tiles: dict[str, list[float]]


def store_times(store: Store) -> int:
    """How many time points a store holds (one for a store without a time axis)."""
    for index, axis in enumerate(store.axes):
        if axis.name == "t":
            return int(store.shape[index])
    return 1


def source_json(placement: Placement) -> dict:
    """A neuroglancer data source: the address, and a transform when shifted.

    The transform is the identity with the shift in its translation column, in
    voxels of the output space, whose dimensions repeat the store's own axes
    and scales in SI so nothing is stretched. The channel axis keeps the
    engine's local-dimension name (``c'``): each channel layer pins it.
    """
    store = placement.store
    shifts = [placement.shift_voxels(i) for i in range(len(store.axes))]
    if not any(shifts):
        return {"url": placement.url}
    rank = len(store.axes)
    output: dict[str, list] = {}
    for i, axis in enumerate(store.axes):
        if axis.is_channel:
            output[f"{axis.name}'"] = [1, ""]
            continue
        unit, factor = axis.si
        output[axis.name] = [store.scale[i] * factor if unit else 1, unit]
    matrix = [[1.0 if r == c else 0.0 for c in range(rank)] + [shifts[r]] for r in range(rank)]
    return {"url": placement.url, "transform": {"outputDimensions": output, "matrix": matrix}}


def channels_for(store: Store, override: list[Channel] | None = None) -> list[Channel]:
    """The channels a layer shows, one per index along the store's channel axis.

    What the store declares wins; what it leaves out is filled in with a label,
    a colour (by wavelength where the label is one, else from the palette) and
    no window, so the contrast is set from the data.
    """
    count = store.channel_count
    declared = list(override if override is not None else store.channels)[:count]
    filled = []
    for index in range(count):
        given = declared[index] if index < len(declared) else Channel(label=f"channel {index}")
        filled.append(replace(given, color=given.color or default_colour(given.label, index, count)))
    return filled


def default_colour(label: str, index: int, count: int) -> str:
    by_wavelength = WAVELENGTH_COLOURS.get(label.split()[0]) if label.split() else None
    if by_wavelength:
        return by_wavelength
    return PALETTE[-1] if count == 1 else PALETTE[index % (len(PALETTE) - 1)]


# One program for every channel. The colour is emitted already scaled by the
# brightness, and the page's engine mixes what it draws by taking the brighter
# of the two, colour by colour (scripts/neuroglancer.mjs): a structure lit in
# two channels shows in both colours at once instead of the upper channel
# hiding the lower, the mix never clips to white, and two tiles of one
# acquisition that overlap do not add up to a bright seam along the join. The
# alpha follows the brightness and never quite reaches zero inside a tile, as
# the 3D view has always drawn it. On a transparent ground the alpha is one
# (TRANSPARENT_SHADER): a tile is solid, and what is under the view shows
# through only where nothing was imaged.
SHADER = "\n".join(
    [
        "#uicontrol invlerp contrast",
        '#uicontrol vec3 color color(default="#ffffff")',
        "void main() {",
        "  float value = contrast();",
        "  emitRGBA(vec4(color * value, max(value, 1.0 / 255.0)));",
        "}",
        "",
    ]
)
TRANSPARENT_SHADER = SHADER.replace("max(value, 1.0 / 255.0)", "1.0")


def channel_shader(channel: Channel | None = None) -> str:
    """The channel program: the same for every channel (see :func:`channel_controls`)."""
    return SHADER


def channel_controls(channel: Channel, top: float | None = 65535.0) -> dict:
    """The starting values of the program's controls for one channel.

    ``range`` is the contrast window (black and white point), ``window`` the
    span the histogram shows. A channel without a window says nothing about
    its contrast, and the page then sets it from what is on screen.

    ``top`` is the largest value a voxel of this data can hold: 65535 for a
    camera's 16 bits, or None when there is no such limit. Nothing is allowed
    above it, because the engine throws the whole contrast away, black and
    white point included, if any of its numbers is one the data cannot hold.
    A bright channel would then be shown on the full range and look black.
    """
    controls: dict = {"color": channel.color or PALETTE[-1]}
    contrast = {}
    if channel.window:
        low, high = float(channel.window[0]), float(channel.window[1])
        contrast["range"] = [low, high]
        # The span the histogram shows: the store's own limits where it gives
        # them, else the window with room on both sides -- on the whole range of
        # the data type a camera's histogram is a sliver at the left edge.
        across = high - low
        contrast["window"] = [max(0.0, low - across * 0.5), high + across]
    if channel.limits and channel.limits != (0.0, 65535.0):
        contrast["window"] = [float(channel.limits[0]), float(channel.limits[1])]
    if top is not None:
        for name, pair in contrast.items():
            contrast[name] = [min(value, float(top)) for value in pair]
    if contrast:
        controls["contrast"] = contrast
    return controls


def channel_layer_name(layer: str, channel: Channel) -> str:
    return f"{layer}{SEPARATOR}{channel.label}"


@dataclass
class Layer:
    """One acquisition: a name, its placed stores and its channels.

    It becomes one engine layer per channel.

    ``measured`` holds, by channel label, the contrast window measured from the
    data for a channel that was given none (see :func:`omezarr.sample_window`).
    A window given by the store or by the caller always comes first.

    ``running`` are stacks being acquired right now, shown from memory.
    """

    name: str
    placements: list[Placement] = field(default_factory=list)
    channels: list[Channel] | None = None
    visible: bool = True
    measured: dict[str, tuple[float, float]] = field(default_factory=dict)
    running: list[Running] = field(default_factory=list)
    # Stores whose shape has changed (a time point appended) are read again, under a
    # new address. The reading the page has on screen is kept until the new one's
    # picture is up, so that the tile does not go black in between. Each entry is the
    # earlier reading under a name of its own, when it was set aside (on the monotonic
    # clock), and the name of the source that takes over from it.
    outgoing: list[tuple[Placement, float, str]] = field(default_factory=list)
    # One overview picture for each channel's tiles, by the channel's label ("" where
    # every store holds all channels and one overview serves them all).
    overviews: dict[str, OverviewSource] = field(default_factory=dict)
    # Whether the page keeps setting the contrast from what is on screen, until
    # the operator sets it themselves: for an acquisition that is being written,
    # whose brightness nobody knows yet.
    auto: bool = False

    @property
    def split(self) -> bool:
        """Whether the acquisition is saved as one store per tile *and* channel."""
        return any(placement.channel is not None for placement in self.placements)

    def unwindowed(self, placement: Placement) -> list[tuple[str, int | None]]:
        """The channels of this layer that ``placement``'s store holds and that have no
        contrast window yet: each as its label and its index along the store's channel
        axis (None for a store without one)."""
        store = placement.store
        if placement.channel is not None:
            label = placement.channel.label
            shown = next(p.channel for p in self.placements if p.channel and p.channel.label == label)
            if shown.window is not None or label in self.measured:
                return []
            return [(label, 0 if store.channel_axis is not None else None)]
        wanting = []
        for index, channel in enumerate(channels_for(self.placements[0].store, self.channels)):
            if index >= store.channel_count or channel.window is not None:
                continue
            if channel.label not in self.measured:
                wanting.append((channel.label, index if store.channel_axis is not None else None))
        return wanting

    def _windowed(self, channel: Channel) -> Channel:
        if channel.window is not None or channel.label not in self.measured:
            return channel
        return replace(channel, window=self.measured[channel.label])

    def shown_channels(self) -> list[tuple[Channel, list[Placement], int | None]]:
        """Each channel with the stores that feed it and the index it reads of them.

        Channels in the order the stores declare them; for one store per tile
        and channel, in the order they were first seen. A channel that only a
        running stack has brought so far is listed too, without stores.
        """
        found: list[tuple[Channel, list[Placement], int | None]] = []
        if self.split:
            groups: dict[str, tuple[Channel, list[Placement]]] = {}
            for placement in self.placements:
                channel = placement.channel or Channel(label="channel 0")
                groups.setdefault(channel.label, (channel, []))[1].append(placement)
            for index, (channel, placements) in enumerate(groups.values()):
                shown = replace(
                    channel, color=channel.color or default_colour(channel.label, index, len(groups))
                )
                # A store that has a channel axis of its own holds this channel at index 0.
                pinned = 0 if placements[0].store.channel_axis is not None else None
                found.append((shown, placements, pinned))
        elif self.placements:
            first = self.placements[0].store
            for index, channel in enumerate(channels_for(first, self.channels)):
                pinned = index if first.channel_axis is not None else None
                found.append((channel, list(self.placements), pinned))
        known = {channel.label for channel, _, _ in found}
        for running in self.running:
            if running.channel.label in known:
                continue
            known.add(running.channel.label)
            index = len(found)
            colour = running.channel.color or default_colour(running.channel.label, index, index + 1)
            found.append((replace(running.channel, color=colour), [], None))
        return found

    def to_json(self, transparent: bool = False) -> list[dict]:
        if not self.placements and not self.running:
            raise ValueError(f"layer {self.name!r} has no stores")
        layers = []
        for channel, placements, pinned in self.shown_channels():
            channel = self._windowed(channel)
            sources = [source_json(placement) for placement in placements]
            ids = [placement.id for placement in placements]
            retiring = []
            for running in self.running:
                if running.channel.label == channel.label:
                    sources.append({"url": running.url})
                    ids.append(running.id)
                    if running.retiring:
                        retiring.append(running.id)
                    if pinned is None:
                        # A running stack has a channel axis of its own (running.py); a layer
                        # whose stores have none reads the running stack at its index.
                        pinned = running.index
            overview = self.overviews.get(channel.label) or self.overviews.get("")
            if overview is not None and placements:
                sources.append({"url": overview.url})
                ids.append(f"overview-{overview.id}")
            handover = []
            for earlier, _since, current in self.outgoing:
                if current not in ids:
                    continue  # of another channel's stores, or its store has been taken off
                sources.append(source_json(earlier))
                ids.append(earlier.id)
                retiring.append(earlier.id)
                handover.append([current, earlier.id])
            layer = {
                "type": "image",
                "name": channel_layer_name(self.name, channel),
                "source": sources,
                "shader": TRANSPARENT_SHADER if transparent else SHADER,
                # A running stack holds the camera's 16-bit frames; a store says what it holds.
                "shaderControls": channel_controls(
                    channel, top=placements[0].store.top if placements else 65535.0
                ),
                # Composited over one another by their brightness (see SHADER).
                "blend": "default",
                "opacity": 1.0,
                "visible": self.visible and channel.active,
                "_auto": self.auto or channel.window is None,
                "_acquisition": self.name,
                "_channel": channel.label,
                "_sources": ids,
                "_retiring": retiring,
                # Pairs of a source and the earlier reading of the same store it takes
                # over from (see ``outgoing``).
                "_handover": handover,
                # How many time points there really are. The page is told that a store
                # has room for more (see Stores.make_room), so the engine's own extent
                # along time is no measure of it.
                "_times": max(
                    [store_times(placement.store) for placement in placements]
                    + [running.times for running in self.running if running.channel.label == channel.label]
                    + [1]
                ),
                # The source that is an overview of this layer's tiles, and its rule
                # for each of them (see OverviewSource); None without one.
                "_overview": (
                    {"key": f"overview/{overview.id}", "tiles": overview.tiles}
                    if overview is not None and placements else None
                ),
            }
            if pinned is not None:
                # Which channel of the store this layer reads: the engine keeps the c
                # axis as a per-layer dimension, pinned here. A store without a c axis
                # has nothing to pin.
                layer["localPosition"] = [pinned]
            layers.append(layer)
        return layers


def state_json(layers: list[Layer], *, layout: str = "xy", transparent: bool = False) -> dict:
    """The whole scene as the page takes it: neuroglancer layers, each with the page's
    three additions (see the module's description)."""
    if layout not in LAYOUTS:
        raise ValueError(f"layout must be one of {LAYOUTS}, not {layout!r}")
    return {
        "layers": [
            engine_layer
            for layer in layers
            if layer.placements or layer.running
            for engine_layer in layer.to_json(transparent)
        ],
        "layout": layout,
        # Left to itself the engine draws the first three axes it meets, which
        # with ``t`` in front is time against depth. The picture is x, y, z.
        "displayDimensions": ["x", "y", "z"],
        "dimensions": dimensions(layers),
    }


def dimensions(layers: list[Layer]) -> dict[str, list]:
    """The space the picture is drawn in: x, y, z at the finest voxel size shown, and t.

    Left to itself the engine takes the voxel size of whichever source it
    loads first, and the depth slider then steps in that source's planes. Said
    here, a step is one plane of the finest stack whatever arrived first.
    """
    finest: dict[str, float] = {}
    timed = False
    for layer in layers:
        for placement in layer.placements:
            store = placement.store
            for index, axis in enumerate(store.axes):
                if axis.name == "t":
                    timed = True
                    continue
                unit, factor = axis.si
                if axis.is_channel or unit != "m":
                    continue
                size = store.scale[index] * factor
                if size > 0 and (axis.name not in finest or size < finest[axis.name]):
                    finest[axis.name] = size
        for running in layer.running:
            if running.voxel_um is None:
                continue
            timed = timed or running.timed
            for name, size in zip(("z", "y", "x"), running.voxel_um):
                size *= 1e-6
                if size > 0 and (name not in finest or size < finest[name]):
                    finest[name] = size
    if not {"x", "y", "z"} <= set(finest):
        return {}
    space: dict[str, list] = {name: [finest[name], "m"] for name in ("x", "y", "z")}
    if timed:
        space["t"] = [1, ""]
    return space


def engine_state(scene: dict) -> dict:
    """The scene as stock neuroglancer restores it: the page's additions taken out."""
    plain = {key: value for key, value in scene.items() if key != "dimensions" or value}
    plain["layers"] = [
        {key: value for key, value in layer.items() if not key.startswith("_")}
        for layer in scene.get("layers", [])
    ]
    return plain
