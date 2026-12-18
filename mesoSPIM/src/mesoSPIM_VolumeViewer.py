"""
The Volume Viewer: one window for looking at data, in the View menu.

**Open Volume Viewer** opens the window, or brings it to the front. It watches the
folder the acquisition list saves into: the newest acquisition is shown, and one
that starts is shown in its place, plane by plane as the camera delivers it. A
dataset on disk is opened from the window itself, with its **Open…** button.

The window itself is the ``mesospim_viewer`` package beside this module, a
neuroglancer page driven from Python. From disk it reads OME-Zarr, as the
``MP_OME_Zarr_Writer`` saves it (one store per tile and channel). The stack that is being acquired is shown from the
camera's frames, whatever format the run is saved in. While mesoSPIM's Live is on, the
window builds a preview: the camera's frames, put where the stage was.

This module is all mesoSPIM-control holds of it: one line in mesoSPIM_Control.py
calls ``prepare_qt`` before the QApplication exists, the menu action calls
``open_window``, and ``Feed`` listens to four signals
the Core and the camera already emit. Nothing in the acquisition waits for the
viewer: a frame is handed over as a thinned-out copy and the rest happens in the
viewer's own threads. PyQtWebEngine is installed with mesoSPIM-control; if it is
missing all the same, the menu entry says how to get it instead of failing.
"""
import dataclasses
import logging
import os
import time
from pathlib import Path

from PyQt5 import QtCore, QtWidgets

from .utils.acquisitions import TIME_INDEX, stack_origin_um

logger = logging.getLogger(__name__)

# When mesoSPIM started: this module is imported with its main window.
STARTED = time.time()

INSTALL_HINT = (
    "The Volume Viewer needs PyQtWebEngine, the web view for PyQt5. Install it into the\n"
    "mesoSPIM Python environment and restart mesoSPIM:\n"
    "    pip install PyQtWebEngine==5.15.7"
)

def prepare_qt() -> None:
    """Import Qt WebEngine before the first QApplication exists.

    Qt allows the module only then, and wants the shared-OpenGL-context attribute set
    first. Nothing happens, and nothing complains, when PyQtWebEngine is not installed:
    the viewer is optional.
    """
    try:
        QtCore.QCoreApplication.setAttribute(QtCore.Qt.AA_ShareOpenGLContexts, True)
        from PyQt5 import QtWebEngineWidgets  # noqa: F401
    except ImportError:
        logger.debug("PyQtWebEngine is not installed; the Volume Viewer will not be available")


def acquisition_folder(main_window) -> str | None:
    """The folder the acquisition list saves into, or None if there is no list yet.

    The one-row list mesoSPIM starts with is no list yet: its row saves into ``tmp`` as
    ``one.tif`` only because a row needs some folder, and the viewer opened on whatever
    old data that folder held. A run of it is still followed (Feed watches the folder of
    each stack it acquires).
    """
    try:
        acq_list = main_window.state['acq_list']
        if len(acq_list) > 0 and acq_list[0]['folder'] and not _placeholder(acq_list):
            return acq_list[0]['folder']
    except Exception:
        pass
    return None


def _placeholder(acq_list) -> bool:
    """Whether the list is the one mesoSPIM starts with: a single row saving where the
    default row does (utils.acquisitions.Acquisition)."""
    if len(acq_list) != 1:
        return False
    from .utils.acquisitions import Acquisition
    default = Acquisition()
    return all(acq_list[0][key] == default[key] for key in ('folder', 'filename'))


def _window_class(main_window):
    """The viewer's window class, or None after telling the operator what is missing."""
    # The web view is looked for only when the window class is built, so both steps sit
    # inside the same guard: a missing PyQtWebEngine then shows the hint, not a traceback.
    try:
        from mesoSPIM.src.mesospim_viewer.window import make_window_class
        return make_window_class()
    except ImportError as error:
        main_window.display_warning(f"{INSTALL_HINT}\n\n({error})")
        return None


def viewer_settings(cfg) -> dict:
    """What the microscope's configuration file says about the Volume Viewer, as the
    settings the viewer takes.

    The configuration may hold a ``volume_viewer`` section. Two entries are read from it,
    both optional and both in megabytes: ``gpu_memory_MB``, how much image data the
    viewer may keep on the graphics card, and ``system_memory_MB``, how much it may keep
    in the computer's memory.

    An entry that is left out is chosen by the viewer from what this computer has: half
    of the graphics card it draws on and an eighth of the computer's memory, and never
    more than 4000 and 8000 MB. An entry that is not a positive number is passed over
    with a warning in the log, and the viewer chooses for it as well.
    """
    section = getattr(cfg, 'volume_viewer', None)
    if not isinstance(section, dict):
        section = {}
    settings = {'gpu_memory_mb': 'auto', 'system_memory_mb': 'auto'}
    for key, setting in (('gpu_memory_MB', 'gpu_memory_mb'), ('system_memory_MB', 'system_memory_mb')):
        if key not in section or section[key] is None:
            continue
        try:
            megabytes = float(section[key])
        except (TypeError, ValueError):
            megabytes = 0.0
        if megabytes > 0:
            settings[setting] = megabytes
        else:
            logger.warning(f"volume_viewer['{key}'] in the configuration is {section[key]!r}, which is not a "
                           f"positive number of megabytes. The Volume Viewer chooses the limit itself.")
    return settings


# Why Preview cannot be chosen, as the viewer's switch says it when pointed at.
PREVIEW_SWITCHED_OFF = "Preview is switched off in the configuration file ('preview': False in volume_viewer)."
PREVIEW_NEEDS_A_FOLDER = (
    "Preview needs a folder to save into: set 'preview_folder' in the volume_viewer section of the configuration file."
)


def preview_settings(cfg) -> dict:
    """What the microscope's configuration file says about the Volume Viewer's preview,
    the picture it builds while mesoSPIM's Live is on. Three entries of the
    ``volume_viewer`` section are read:

    * ``'preview'``: ``False`` switches the preview off. Left out, it is on.
    * ``'preview_folder'``: the folder previews are saved in. There is no default:
      without it no preview is made.
    * ``'preview_disk_limit_GB'``: how much all previews together may take on disk.
      Left out, or not a positive number, it is 200. The operator can change it in the
      viewer, and that choice is remembered in the folder.

    Returns ``enabled`` (whether a preview is made), ``folder``, ``disk_limit_gb``, and
    ``why_not``: a sentence for the operator when it is not made, else None.
    """
    section = getattr(cfg, 'volume_viewer', None)
    if not isinstance(section, dict):
        section = {}
    folder = section.get('preview_folder')
    folder = str(folder) if isinstance(folder, (str, os.PathLike)) and str(folder).strip() else None
    limit = section.get('preview_disk_limit_GB', 200)
    if isinstance(limit, bool) or not isinstance(limit, (int, float)) or not limit > 0:
        logger.warning(f"volume_viewer['preview_disk_limit_GB'] in the configuration is {limit!r}, which is not a "
                       f"positive number of gigabytes. The Volume Viewer keeps previews up to 200 GB.")
        limit = 200
    why_not = None
    if section.get('preview', True) is False:
        why_not = PREVIEW_SWITCHED_OFF
    elif folder is None:
        why_not = PREVIEW_NEEDS_A_FOLDER
    return {'enabled': why_not is None, 'folder': folder, 'disk_limit_gb': float(limit), 'why_not': why_not}


def preview_enabled(cfg) -> bool:
    """Whether the Volume Viewer builds a preview while mesoSPIM's Live is on: it does
    when the configuration names a folder to save previews in and does not switch the
    preview off (see :func:`preview_settings`). Otherwise the Preview mode is shown as
    unavailable on the viewer's switch, and Live is ignored by the viewer."""
    return preview_settings(cfg)['enabled']


def webengine_available() -> bool:
    """Whether PyQtWebEngine, which the Volume Viewer is drawn with, is installed."""
    try:
        from PyQt5 import QtWebEngineWidgets  # noqa: F401
    except ImportError:
        return False
    return True


def open_window(main_window, unfold_table: bool = False):
    """Open the Volume Viewer, or bring the one already open to the front.

    ``unfold_table``: show the map of the acquisition table in its list (View > Tile
    Overview), with the camera's field of view and the rows selected in the table.
    """
    window = getattr(main_window, 'volume_viewer_window', None)
    if window is not None and window.isVisible():
        folder = acquisition_folder(main_window)
        if folder is not None:  # the list may save somewhere else by now
            window.watch(folder)
        _keep_table_map(main_window, unfold_table)
        window.raise_()
        window.activateWindow()
        return window
    # A closed window has stopped its viewer, so a fresh one is made instead of reusing it.
    window_class = _window_class(main_window)
    if window_class is None:
        return None
    from mesoSPIM.src.mesospim_viewer import Viewer
    viewer = Viewer(ui='simple', **viewer_settings(getattr(main_window, 'cfg', None)))
    # Only what was acquired since mesoSPIM started is listed from the folder it saves
    # into: the default list saves into tmp, which may hold data from long ago.
    window = window_class(acquisition_folder(main_window), viewer=viewer, listed_since=STARTED)
    window.resize(1280, 820)
    window.show()
    main_window.volume_viewer_window = window
    feed = getattr(main_window, 'volume_viewer_feed', None)
    if feed is None:
        try:
            main_window.volume_viewer_feed = Feed(main_window)
        except Exception:
            # Without the feed the window still follows the acquisition from disk.
            logger.exception('The Volume Viewer could not be connected to the camera')
    # The preview is made by the feed, which outlives the window: a new window is given
    # it, and with it the Preview mode on its switch.
    feed = getattr(main_window, 'volume_viewer_feed', None)
    previews = getattr(feed, 'previews', None)
    try:
        if previews is not None:
            window.use_previews(previews)
        elif getattr(feed, 'preview_why_not', None):
            window.no_preview(feed.preview_why_not)
    except Exception:
        logger.exception('The Volume Viewer could not be given the preview')
    _keep_table_map(main_window, unfold_table)
    return window


def _keep_table_map(main_window, unfold_table: bool) -> None:
    """Draw the acquisition table on the open window now and from then on (TableMap), and
    unfold its map if asked."""
    try:
        table_map = getattr(main_window, 'volume_viewer_table_map', None)
        if table_map is None:
            table_map = main_window.volume_viewer_table_map = TableMap(main_window)
        table_map.update()
        if unfold_table:
            main_window.volume_viewer_window.unfold_table()
    except Exception:
        logger.exception('The Volume Viewer could not be given the acquisition table')


def autostart(cfg) -> bool | None:
    """Config ``ui_options['volume_viewer_autostart']``: whether the Volume Viewer opens
    by itself when the operator starts an acquisition (True), never does (False), or the
    operator is asked (None: the entry is missing, or neither True nor False)."""
    options = getattr(cfg, 'ui_options', None)
    value = options.get('volume_viewer_autostart') if isinstance(options, dict) else None
    return value if isinstance(value, bool) else None


def offer_window(main_window) -> None:
    """Open the Volume Viewer for the acquisition the operator is about to start, by
    pressing a Run button: by itself, or not at all, where the configuration says so
    (:func:`autostart`); otherwise the operator is asked, and it opens on Yes.

    Nothing is done when the window is open already, or when PyQtWebEngine is not
    installed (there is then nothing to offer). Nothing is asked when the operator
    ticked "Don't ask again" earlier in this session. The acquisition starts whatever
    the answer. The View menu opens the viewer whatever the configuration says.
    """
    automatic = autostart(getattr(main_window, 'cfg', None))
    if automatic is False:
        return
    if automatic is None and getattr(main_window, 'volume_viewer_dont_ask', False):
        return
    window = getattr(main_window, 'volume_viewer_window', None)
    if window is not None and window.isVisible():
        return
    if not webengine_available():
        return
    if automatic:
        open_window(main_window)
        return
    yes, dont_ask = _ask(main_window)
    if dont_ask:
        main_window.volume_viewer_dont_ask = True
    if yes:
        open_window(main_window)


def _ask(main_window) -> tuple[bool, bool]:
    """The question box of offer_window: (Yes was pressed, "Don't ask again" was ticked)."""
    box = QtWidgets.QMessageBox(
        QtWidgets.QMessageBox.Question, 'Volume Viewer',
        'Open the Volume Viewer to watch this acquisition as it is acquired?',
        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, main_window,
    )
    box.setDefaultButton(QtWidgets.QMessageBox.Yes)
    # Kept in a variable of our own and read from there: reading it back through
    # box.checkBox() after exec_() crashed Python (access violation, PyQt 5.15.11 / Qt 5.15.2).
    dont_ask = QtWidgets.QCheckBox("Don't ask again until mesoSPIM is restarted")
    box.setCheckBox(dont_ask)
    answer = box.exec_()
    return answer == QtWidgets.QMessageBox.Yes, dont_ask.isChecked()


def close_window(main_window):
    """Close the Volume Viewer with mesoSPIM: a window of its own, left open it would keep
    the program running after File > Exit has closed every other window."""
    window = getattr(main_window, 'volume_viewer_window', None)
    if window is not None:
        window.close()
    # What the preview still holds in memory is written to disk, within a few seconds,
    # and its writing thread is stopped.
    previews = getattr(getattr(main_window, 'volume_viewer_feed', None), 'previews', None)
    if previews is not None:
        try:
            if not previews.close():
                logger.warning('The Volume Viewer could not write all of the last preview to disk in time.')
        except Exception:
            logger.exception('The Volume Viewer could not finish saving its preview')


def time_point_of(filename: str) -> int:
    """The time point a file name of a time lapse names ('Sample.ome_Time003.zarr' -> 3), else 0."""
    found = TIME_INDEX.findall(Path(filename).name)
    return int(found[-1]) if found else 0


def plain_name(filename: str) -> str:
    """A file name without its time index and its ending: 'Sample.ome_Time003.zarr' -> 'Sample'."""
    name = TIME_INDEX.sub('', Path(filename).name)
    for suffix in ('.ome.zarr', '.zarr', '.ome.tif', '.ome.tiff', '.tiff', '.tif', '.btf', '.h5', '.raw'):
        if name.endswith(suffix):
            return name[:-len(suffix)]
    return name


def describe_stack(core, acq, acq_list, frame_shape):
    """What the viewer needs to know about the stack that is starting, from what
    mesoSPIM-control knows about it: a ``mesospim_viewer.Stack``.

    Sizes and positions are the ones the image writers save (the pixel size of the
    zoom, the z step, the place ``stack_origin_um`` gives), so the running stack sits exactly
    where the tile on disk will.
    """
    from mesoSPIM.src.mesospim_viewer import Stack

    def label(laser: str) -> str:
        return laser[:-3] if laser.endswith(' nm') else laser

    lasers = [label(laser) for laser in acq_list.get_unique_attr_list('laser')]
    pixel = float(core.cfg.pixelsize[acq['zoom']])
    writer = getattr(getattr(core, 'image_writer', None), 'writer', None)
    # Where the stack is saved, when that is an OME-Zarr store the viewer reads: the
    # OME-Zarr writer names the tile's store.
    store = getattr(writer, 'current_acquire_file_path', None)
    store = Path(store) if store and str(store).endswith('.ome.zarr') else None
    # A run saved as TIFF, raw or HDF5 cannot be read while it is written. The viewer is
    # told the file all the same, so that it can open the run from its files when it is over.
    saved_as = None
    if store is None and str(acq['filename']).lower().endswith(('.tif', '.tiff', '.btf', '.raw', '.h5')):
        saved_as = Path(str(acq['folder'])) / str(acq['filename'])
    # Each time point of a time lapse is a dataset of its own.
    folder = store.parent if store is not None else None
    if store is not None:
        name = plain_name(acq['filename'])
    else:
        # A format with one file per stack: the run is named by what its files'
        # names have in common, so its stacks are shown together as one acquisition.
        names = [plain_name(row['filename']) for row in acq_list]
        name = os.path.commonprefix(names)
        if any(len(other) > len(name) and other[len(name)] not in ' _-.' for other in names):
            # Cut in the middle of a word ("brain_Mag2x_Tile" of "..._Tile0"): the
            # words the names share in full are the name.
            name = name[: max(name.rfind(mark) for mark in ' _-.') + 1]
        name = name.rstrip(' _-.')
        if len(name) < 3:
            name = Path(str(acq['folder']).rstrip('/\\')).name or 'Acquisition'
    tile = acq_list.get_tile_index(acq)
    tiles = int(acq_list.get_n_tiles())
    channel, channels = label(acq['laser']), tuple(lasers)
    return Stack(
        acquisition=name,
        channel=channel,
        channels=channels,
        planes=int(acq.get_image_count()),
        frame=(int(frame_shape[0]), int(frame_shape[1])),
        voxel_um=(float(acq['z_step']), pixel, pixel),
        origin_um=stack_origin_um(acq, core.cfg),
        time_point=time_point_of(acq['filename']) if store is None else 0,
        tile=f'Tile {tile + 1}',
        tiles=tiles,
        places=tile_places(core, acq_list, frame_shape),
        file=saved_as,
        folder=folder,
        store=store,
    )


def tile_places(core, rows, frame_shape) -> tuple:
    """Where every tile of a run lies, from the acquisition table: for each tile its name
    and its extent in micrometres (x low, x high, y low, y high, z low, z high).

    The Volume Viewer draws a small map of the tiles from this, so that the operator sees
    the whole run laid out from its first stack on, with the tiles still to come. A row
    that cannot be read (an unknown zoom, say) is left out; the map then shows that tile
    once it is acquired.
    """
    places = {}
    for row, name, first_row_of_its_tile in _numbered(rows):
        if not first_row_of_its_tile:
            continue
        try:
            pixel = float(core.cfg.pixelsize[row['zoom']])
            z, y, x = stack_origin_um(row, core.cfg)
            depth = int(row.get_image_count()) * float(row['z_step'])
            places[name] = (
                round(x, 6), round(x + int(frame_shape[1]) * pixel, 6),
                round(y, 6), round(y + int(frame_shape[0]) * pixel, 6),
                round(z, 6), round(z + depth, 6),
            )
        except Exception:
            logger.debug('The place of a tile could not be worked out from its row', exc_info=True)
    return tuple(places.items())


def _numbered(rows):
    """Each row of the table with the name of its tile ('Tile 3') and whether it is the
    first row of that tile; a row that cannot be read is named None.

    The tiles are numbered in one pass over the table, in the order they first appear
    and by the same four values the acquisition list tells tiles apart by
    (AcquisitionList.get_tile_index). Asking the list for each row's number instead
    walks the whole table every time: with 400 rows that held up mesoSPIM's window for a
    quarter of a second at the start of every stack.
    """
    numbered: dict[str, str] = {}
    for row in rows:
        try:
            tile = f"{row['x_pos']}{row['y_pos']}{row['z_start']}{row['rot']}"
        except Exception:
            yield row, None, False
            continue
        first = tile not in numbered
        yield row, numbered.setdefault(tile, f'Tile {len(numbered) + 1}'), first


def frame_shape_of(cfg, state) -> tuple[int, int]:
    """The shape of a camera frame as the writers save it and the camera window shows it,
    without a frame at hand: the camera's pixels after binning, turned by 90 degrees (the
    camera's x runs down the saved picture), so (rows, columns) = (x pixels, y pixels).

    It is what describe_stack is given from the first frame of a stack, so that tiles
    planned in the table lie where the tiles of the run will.
    """
    camera = getattr(cfg, 'camera_parameters', {}) or {}
    try:
        binning = str(state['camera_binning'])
    except Exception:
        binning = str(camera.get('binning', '1x1'))
    try:
        x_binning, y_binning = (int(part) for part in binning.lower().split('x'))
    except ValueError:
        x_binning = y_binning = 1
    x_pixels = int(camera.get('x_pixels', 2048)) // max(x_binning, 1)
    y_pixels = int(camera.get('y_pixels', 2048)) // max(y_binning, 1)
    return (x_pixels, y_pixels)


def table_plan(core, rows, frame_shape, selected_rows=()) -> tuple[tuple, tuple]:
    """The acquisition table as the Volume Viewer draws it before (and during) a run:
    where each of its tiles lies (``tile_places``) and the names of the tiles of the
    rows selected in the table, each named once."""
    names = [name for _, name, _ in _numbered(rows)]
    selected = []
    for row in selected_rows or ():
        if isinstance(row, int) and 0 <= row < len(names) and names[row] is not None and names[row] not in selected:
            selected.append(names[row])
    return tile_places(core, rows, frame_shape), tuple(selected)


def field_of_view(cfg, state, frame_shape) -> dict | None:
    """Where the camera looks now, in the micrometres the tiles are drawn in: x and y,
    each from low to high, and z, the depth of the plane in focus. None when the stage
    position or the zoom is unknown.

    It is the place a stack started here would have: the stage position with the
    configuration's flipped axes (``stack_origin_um``), and as wide as a frame at the
    zoom that is set. The depth is the stage's z, as the first plane of that stack
    would have it. Where the stage does not say its z, the depth is left out.
    """
    try:
        position = state['position']
        pixel = float(cfg.pixelsize[state['zoom']])
        z, y, x = stack_origin_um(
            {'x_pos': position['x_pos'], 'y_pos': position['y_pos'], 'z_start': position.get('z_pos', 0)}, cfg
        )
    except Exception:
        return None
    fov = {
        'x': [round(x, 6), round(x + int(frame_shape[1]) * pixel, 6)],
        'y': [round(y, 6), round(y + int(frame_shape[0]) * pixel, 6)],
    }
    if 'z_pos' in position:
        fov['z'] = round(z, 6)
    # The position as the operator reads it in mesoSPIM's own window, for the viewer to
    # say in words.
    try:
        fov['position'] = [round(float(position[axis]), 1) for axis in ('x_pos', 'y_pos', 'z_pos')]
    except (KeyError, TypeError, ValueError):
        pass
    return fov


# The stage axes a frame is placed by. Zeroing one of them begins a new preview.
_PLACED_BY = ('x_pos', 'y_pos', 'z_pos')


def camera_place(cfg, state) -> dict | None:
    """What a preview needs to know about the frame the camera delivers now, from
    mesoSPIM's state. None when the stage position or the zoom is unknown.

    * ``place``: where the frame's first pixel lies, as (z, y, x) in micrometres. It is
      the place a stack started here would be saved at (``stack_origin_um``), so a
      preview and an acquisition of the same place coincide.
    * ``pixel_um``: the size of a pixel at the zoom that is set. As for the tiles, the
      camera's binning is not part of it.
    * ``laser``: the laser that is on, named as the channels of an acquisition are
      ('488' for '488 nm').
    * ``zoom`` and ``rotation``: the zoom's name and the sample's angle in degrees.
    * ``zeros``: for x, y and z, the position the operator sees minus the one the stage
      reports. It changes when an axis is zeroed or un-zeroed.
    """
    try:
        position = state['position']
        zoom = str(state['zoom'])
        pixel = float(cfg.pixelsize[zoom])
        place = stack_origin_um(
            {'x_pos': position['x_pos'], 'y_pos': position['y_pos'], 'z_start': position['z_pos']}, cfg
        )
        laser = str(state['laser'])
    except Exception:
        return None
    try:
        absolute = state['position_absolute']
        zeros = tuple(float(position[axis]) - float(absolute[axis]) for axis in _PLACED_BY)
    except Exception:
        zeros = ()
    try:
        rotation = float(position['theta_pos'])
    except Exception:
        rotation = 0.0
    return {
        'place': place,
        'pixel_um': pixel,
        'laser': laser[:-3] if laser.endswith(' nm') else laser,
        'zoom': zoom,
        'rotation': rotation,
        'zeros': zeros,
    }


# How often the map of the acquisition table and the camera's place on it are brought up
# to date: twice a second while nothing is acquired (the stage moves, the table is
# edited), every few seconds while a run goes on (only the stage moves, and the run
# must not share mesoSPIM's window with more than it needs).
MAP_IDLE_MS = 500
MAP_RUN_MS = 5000
# How many frames of Live are handed to the preview in a second, at most.
PREVIEW_FRAMES_PER_S = 4.0
_RUNNING = ('run_acquisition_list', 'run_selected_acquisition')


class TableMap(QtCore.QObject):
    """Keeps the Volume Viewer's map of the acquisition table and the camera's field of
    view on it up to date, from a timer in mesoSPIM's window.

    The table is read as it stands (rows added, edited, a table loaded), with the rows
    selected in it (all of them, not only the first). With no Volume Viewer window open
    each tick returns at once.
    """

    def __init__(self, main_window) -> None:
        super().__init__(main_window)
        self.main_window = main_window
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.update)
        self.timer.start(MAP_IDLE_MS)
        self._running = False

    def window(self):
        window = getattr(self.main_window, 'volume_viewer_window', None)
        return window if window is not None and window.isVisible() else None

    def update(self) -> None:
        window = self.window()
        if window is None:
            return
        try:
            state = self.main_window.state
            running = state['state'] in _RUNNING
            if running != self._running:
                self._running = running
                self.timer.setInterval(MAP_RUN_MS if running else MAP_IDLE_MS)
            cfg = self.main_window.cfg
            shape = frame_shape_of(cfg, state)
            rows = state['acq_list']
            manager = getattr(self.main_window, 'acquisition_manager_window', None)
            selected = manager.get_selected_rows() if manager is not None else None
            places, chosen = table_plan(self.main_window.core, rows, shape, sorted(set(selected or ())))
            lasers = [laser[:-3] if laser.endswith(' nm') else laser for laser in rows.get_unique_attr_list('laser')]
            window.plan(places, chosen, lasers)
            window.stage(field_of_view(cfg, state, shape))
        except Exception:
            # The map must never take mesoSPIM's window down with it.
            logger.debug('The Volume Viewer could not be told the acquisition table', exc_info=True)


class Feed(QtCore.QObject):
    """Hands the camera's frames to the Volume Viewer while a stack is acquired, and
    keeps track of what the microscope is doing.

    Signals mesoSPIM-control already has are listened to, all in the GUI thread:

    * ``Core.sig_prepare_image_series``: a stack is about to start;
    * ``Camera.sig_camera_frame``: a frame is ready for display. It is the same frame
      the camera window shows (``frame_queue_display``), in the orientation the
      writers save;
    * ``Core.sig_end_image_series``: the stack is acquired;
    * ``Core.sig_finished``: something is over. The Core says this after a run (in a
      time lapse, after every time point), and also after Live, after every snap and
      after the two alignment modes;
    * ``Core.sig_prepare_live`` and ``Core.sig_end_live``: Live, a snap or one of the
      alignment modes begins and ends. They tell the feed which "finished" is which;
    * ``Core.sig_time_lapse_cancelled``: a time lapse was stopped. If that happens
      while it waits for its next time point, no "finished" follows;
    * ``Core.sig_position`` and ``Core.sig_zoom_in_progress``: the stage was read, and
      the zoom is being changed. They are used while Live is on, for the preview.

    While Live is on, the feed makes a preview (``mesospim_viewer.preview``): it notes
    where the stage is with every frame and every reading of the stage, and hands the
    window a thinned-out copy of the frame a few times a second. Only the operator
    pressing Live begins a preview. A snap and the alignment modes begin none.

    The feed remembers what kind of activity began (``activity``): a run, a time lapse,
    Live, a snap, or one of the two alignment modes. Only the end of a run ends the
    run in the viewer. A snap taken while a time lapse waits for its next time point
    does not, and neither does Live. A time lapse is one run from its first time point
    to its last.

    With no Volume Viewer window open, each of them returns at once.
    """

    def __init__(self, main_window) -> None:
        super().__init__(main_window)
        self.main_window = main_window
        self.core = main_window.core
        self.pending = None  # (acq, acq_list) of a stack that was announced; described at its first frame
        self.running = False
        # The stack being acquired, (acq, acq_list), and the window it was described to. A
        # window opened while it is acquired (closed and opened again) is told about it at
        # the next frame: otherwise that window did not know a run was going, and listed
        # the run's files from disk while they were still being written (2026-12-15).
        self.current = None
        self.told = None
        self.core.sig_prepare_image_series.connect(self.on_prepare, type=QtCore.Qt.QueuedConnection)
        self.core.camera_worker.sig_camera_frame.connect(self.on_frame, type=QtCore.Qt.QueuedConnection)
        self.core.sig_end_image_series.connect(self.on_end, type=QtCore.Qt.QueuedConnection)
        self.core.sig_finished.connect(self.on_finished, type=QtCore.Qt.QueuedConnection)
        # Heard in the order the Core says them: a time point, then its end.
        self.time_point = None
        self.core.sig_run_timepoint.connect(self.on_time_point, type=QtCore.Qt.QueuedConnection)
        # What the microscope is doing. ``run`` is 'run' or 'time_lapse' from the first
        # stack of a run to its end, and None otherwise. ``between`` is True while a time
        # lapse waits for its next time point. ``aside`` is what began with
        # sig_prepare_live and is not over yet: 'live', 'snap',
        # 'lightsheet_alignment_mode' or 'visual_mode'. ``aside_ending`` says that the
        # next "finished" belongs to it and not to a run.
        self.run = None
        self.between = False
        self.aside = None
        self.aside_ending = False
        self.core.sig_prepare_live.connect(self.on_prepare_live, type=QtCore.Qt.QueuedConnection)
        self.core.sig_end_live.connect(self.on_end_live, type=QtCore.Qt.QueuedConnection)
        self.core.sig_time_lapse_cancelled.connect(self.on_time_lapse_cancelled, type=QtCore.Qt.QueuedConnection)
        # The preview: what the camera sees while Live is on, put where the stage is.
        # ``previews`` decides which frames are kept and holds what was kept. It lives
        # here and not in the window, so that a window opened in the middle of Live, or
        # closed and opened again, joins the preview that is being made. None when the
        # configuration switches the preview off. ``preview_told`` is the window that
        # was told that a preview is being made.
        self.previews = None
        self.preview_told = None
        self._preview_frame_at = -1e9
        about = preview_settings(getattr(main_window, 'cfg', None))
        # Why no preview is made, for the window to say on its switch; None when one is.
        self.preview_why_not = about['why_not']
        if about['enabled']:
            try:
                from mesoSPIM.src.mesospim_viewer.preview import Previews
                self.previews = Previews(folder=about['folder'], disk_limit_gb=about['disk_limit_gb'])
                self.core.sig_position.connect(self.on_position, type=QtCore.Qt.QueuedConnection)
                self.core.sig_zoom_in_progress.connect(self.on_zoom_in_progress, type=QtCore.Qt.QueuedConnection)
            except Exception:
                # Without it the viewer shows runs and saved data as before.
                logger.exception('The Volume Viewer could not set up its preview')
                self.previews = None

    @property
    def activity(self):
        """What the microscope began last and has not finished: 'live', 'snap',
        'lightsheet_alignment_mode', 'visual_mode', 'run' or 'time_lapse'; None when it
        is idle."""
        return self.aside or self.run

    def window(self):
        window = getattr(self.main_window, 'volume_viewer_window', None)
        return window if window is not None and window.isVisible() else None

    def on_prepare(self, acq, acq_list) -> None:
        self.pending = (acq, acq_list)
        self.running = False
        self.current = None
        self.run = 'time_lapse' if getattr(self.core, 'timelapse_active', False) else 'run'
        self.between = False

    def on_prepare_live(self) -> None:
        """Live, a snap or an alignment mode begins. Which one it is can be read from the
        Core's state: 'live' when the operator pressed Live, the mode's own name for the
        two alignment modes. Everything else is a snap, also one that another part of
        mesoSPIM takes without the state changing (the ETL auto-adjust, remote control)."""
        try:
            state = str(self.core.state['state'])
        except Exception:
            state = ''
        self.aside = state if state in ('live', 'lightsheet_alignment_mode', 'visual_mode') else 'snap'
        self.aside_ending = False
        if self.aside == 'live' and self.previews is not None:
            # The operator pressed Live: a new, empty preview begins. A snap and the
            # alignment modes begin none.
            try:
                self.previews.live_began()
                self.preview_told = None
                self._tell_preview(self.window())
            except Exception:
                logger.exception('The Volume Viewer could not begin a preview')

    def on_end_live(self) -> None:
        # The Core says "finished" right after this: that one is not the end of a run.
        self.aside_ending = True
        previews = self.previews
        if previews is not None and previews.live:
            # Live has stopped. The preview stays on screen as it is.
            try:
                previews.live_ended()
                window = self.window()
                if window is not None:
                    window.end_preview()
            except Exception:
                logger.exception('The Volume Viewer could not end a preview')

    def _tell_preview(self, window) -> None:
        """Tell a window, once, that a preview is being made."""
        if window is not None and self.preview_told is not window:
            self.preview_told = window
            window.begin_preview(self.previews)

    def on_position(self, *args) -> None:
        """The stage was read. While Live is on, the preview notes where it is and when:
        a frame is kept only if the stage stood still when it was taken."""
        previews = self.previews
        if previews is None or not previews.live or self.window() is None:
            return
        try:
            about = camera_place(self.core.cfg, self.core.state)
            if about is not None:
                previews.position(time.monotonic(), about['place'])
        except Exception:
            logger.debug('The Volume Viewer could not note the stage position', exc_info=True)

    def on_zoom_in_progress(self, changing: bool) -> None:
        """mesoSPIM changes the zoom, or has finished. It moves the focus away and back
        meanwhile, so the frames of that time are no picture of the place."""
        previews = self.previews
        if previews is None or not previews.live:
            return
        try:
            previews.zoom_changing(bool(changing), time.monotonic())
        except Exception:
            logger.debug('The Volume Viewer could not note the change of zoom', exc_info=True)

    def on_live_frame(self) -> None:
        """A frame of Live: the stage position that goes with it is noted, and a few
        times a second a thinned-out copy of the frame is handed to the window, which
        puts it into the preview in a thread of its own.

        Returns at once with no window open, with the preview switched off, and for a
        frame that is not of Live (a snap, the alignment modes).
        """
        previews = self.previews
        if previews is None:
            return
        window = self.window()
        if window is None:
            return
        try:
            state = self.core.state
            if str(state['state']) != 'live':
                return
            if not previews.live:
                # Live was on already when the window was first opened: the preview
                # begins here, with this frame.
                previews.live_began()
                self.preview_told = None
            self._tell_preview(window)
            about = camera_place(self.core.cfg, state)
            if about is None:
                return
            now = time.monotonic()
            previews.position(now, about['place'])
            frames = self.core.frame_queue_display
            if not frames or now - self._preview_frame_at < 0.9 / PREVIEW_FRAMES_PER_S or not previews.wants_frame(now):
                return
            self._preview_frame_at = now
            from mesoSPIM.src.mesospim_viewer.preview import thinned
            frame = frames[0]
            every = previews.thinning(about['pixel_um'])
            about['pixel_um'] *= every
            window.preview_frame(now, thinned(frame, every), about)
            # Where the camera looks, for its outline in the picture: with every frame
            # handed over, so that the outline follows the stage.
            window.stage(field_of_view(self.core.cfg, state, frame.shape))
        except Exception:
            # The viewer must never take Live down with it.
            logger.exception('The Volume Viewer could not take in a frame of Live')

    def on_frame(self) -> None:
        if self.pending is None and not self.running:
            self.on_live_frame()  # Live or a snap: not a stack
            return
        window = self.window()
        frames = self.core.frame_queue_display
        if window is None or not frames:
            return
        try:
            frame = frames[0]
            # A window that was not open at the first frame joins the stack late.
            joined = self.pending is None
            if self.pending is not None:
                # Described now, at the first frame: by then the writer has opened its
                # file, and the frame says what size the stack is saved in.
                self.current, self.pending = self.pending, None
                self.told = None
                self.running = True
            if self.current is not None and self.told is not window:
                acq, acq_list = self.current
                stack = describe_stack(self.core, acq, acq_list, frame.shape)
                if joined:
                    stack = dataclasses.replace(stack, joined=True)
                window.watch(acq['folder'])
                window.begin_stack(stack)
                self.told = window
            # The camera counts on while the frame waits to be shown, so the plane is
            # the newest one the camera has, give or take a frame: near enough for a
            # running stack, and the tile on disk takes its place once it is whole.
            index = max(0, int(getattr(self.core.camera_worker, 'cur_image', 1)) - 1)
            window.add_plane(index, frame)
        except Exception:
            # The viewer must never take the acquisition down with it.
            logger.exception('The Volume Viewer could not take in a frame')
            self.pending = None
            self.running = False

    def on_end(self, acq, acq_list) -> None:
        self.pending = None
        told, self.current, self.told = self.told, None, None
        if not self.running:
            return
        self.running = False
        window = self.window()
        if window is not None and window is told:
            window.end_stack()

    def on_time_point(self, time_point: int) -> None:
        self.time_point = int(time_point)

    def on_finished(self) -> None:
        if self.aside_ending:
            # Live, a snap or an alignment mode is over. A run that is going on (a time
            # lapse waiting for its next time point) goes on.
            self.aside_ending = False
            self.aside = None
            return
        self.pending = None
        self.running = False
        self.current = self.told = None
        window = self.window()
        # In a time lapse the Core says "finished" after every time point; the run
        # is over only after the last. Which one has just finished is what the Core
        # last announced (on_time_point): its own counter may have moved on already
        # by the time this is heard, when the time points follow without a pause.
        core = self.core
        at, self.time_point = self.time_point, None
        more = (
            at is not None
            and getattr(core, 'timelapse_active', False)
            and at + 1 < getattr(core, 'timelapse_tpoints', 0)
        )
        self.between = more
        if not more:
            self.run = None
        if window is None:
            return
        if more:
            window.end_stack()
        else:
            window.end_run()

    def on_time_lapse_cancelled(self) -> None:
        """A time lapse was stopped. While one of its time points is being acquired, the
        Core still says "finished" when that one is over, and the run ends then. While it
        waits for the next time point nothing more follows, so the run ends here."""
        if not self.between:
            return
        self.between = False
        self.run = None
        window = self.window()
        if window is not None:
            window.end_run()
