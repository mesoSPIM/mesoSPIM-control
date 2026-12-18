"""The Volume Viewer window.

    python -m mesoSPIM.src.mesospim_viewer.window /path/to/data
    python -m mesoSPIM.src.mesospim_viewer.window /path/to/Sample.ome.zarr

One window for looking at data, whether it is being acquired or was acquired
last year. Its panel lists acquisitions; what the window is given decides what
is on the list:

- a **data folder** the microscope writes into is watched: its acquisitions are
  listed, the newest is shown, and one that starts later is shown in its place,
  growing on screen as it is acquired;
- a **dataset** (a tile, an acquisition, or a folder of acquisitions) is opened
  beside whatever is there, through the panel's Open button, by dropping its
  folder onto the window, or from the command line.

Inside mesoSPIM-control the window is also fed the camera's frames
(:meth:`begin_stack`, :meth:`add_plane`, :meth:`end_stack`), so the stack being
acquired is on screen plane by plane, long before it is on disk.

What is shown is decided by :class:`~mesoSPIM.src.mesospim_viewer.watch.Library`;
this file gives it a window, a timer and the two things only Qt can do: ask for a
folder, and take one that is dropped.

Written against the Qt binding mesoSPIM-control uses (PyQt5), through the same
small helper the plain widget uses, so PyQt6 and PySide work as well.
"""

from __future__ import annotations

import argparse
import logging
import queue
import sys
import threading
import time
from pathlib import Path

from .running import Stack, thin
from .omezarr import NotAStore
from .viewer import Viewer, _qt
from .watch import PLANES_PER_S, TABLE, Library

logger = logging.getLogger(__name__)

POLL_MS = 1000
# Frames are passed over while this many wait to be taken in.
WAITING_PLANES = 8
# The page is started again when its process ends, but not more often than this:
# a page that ends at once every time would otherwise be started without end.
MOST_RESTARTS = 3
RESTARTS_WITHIN_S = 120.0
PAGE_ENDED = (
    "The picture stopped: its process ended, most likely because it ran out of memory. "
    "It was started again. In 3D, a lower Detail needs less memory."
)
PAGE_GONE = (
    "<body style='background:#1b2430;color:#d8dee9;font:15px sans-serif;padding:2em'>"
    "The picture stopped several times in a row and was not started again. "
    "Close this window and open the Volume Viewer again; mesoSPIM's log says more.</body>"
)


def make_window_class():
    """The window class, built once Qt is known to be importable."""
    qt = _qt()
    QtCore, QtWidgets = qt.QtCore, qt.QtWidgets
    events = getattr(QtCore.QEvent, "Type", QtCore.QEvent)
    DRAGGING = (events.DragEnter, events.DragMove, events.DragLeave, events.Drop)
    Signal = getattr(QtCore, "pyqtSignal", None) or QtCore.Signal

    class VolumeViewerWindow(QtWidgets.QWidget):
        """The viewer, over a data folder that is watched and any datasets opened beside it."""

        # The page asks from one of the server's threads; Qt answers in its own.
        open_requested = Signal()

        def __init__(
            self, folder: str | Path | None = None, parent=None, *, viewer: Viewer | None = None,
            listed_since: float | None = None,
        ) -> None:
            super().__init__(parent)
            self._viewer = viewer or Viewer(ui="simple", gpu_memory_mb="auto", system_memory_mb="auto")
            # listed_since: see Library; acquisitions of the folder from before it are not listed.
            self.library = Library(self._viewer, listed_since=listed_since)
            self.setWindowTitle("Volume Viewer")
            self.setAcceptDrops(True)

            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            self.web = self.viewer.qt_widget(self)
            layout.addWidget(self.web, 1)
            # In Qt, files dragged onto a web page reach the page without their
            # paths, so drops are taken here, from the web view: its drawing
            # surface passes every drag up to it.
            self.web.installEventFilter(self)
            # The page is drawn by a process of its own, which the system ends when it
            # asks for more memory than it can have. The window then showed nothing,
            # without a word, until it was closed.
            self._restarts: list[float] = []
            self.web.page().renderProcessTerminated.connect(self._page_ended)

            self.open_requested.connect(self.ask_and_open)
            self.viewer.on_open(self.open_requested.emit)

            # Everything that touches the disk runs off the GUI thread: the look
            # at the watched folder once a second, and whatever the microscope
            # feeds in. Neither may ever hold up the window, or the acquisition.
            self._closing = False
            # One thread looks at the disk whenever the timer asks. A thread of its own
            # for every look, once a second, cost the program about a megabyte a minute
            # for good: with Qt's browser loaded, every thread that starts and ends
            # leaves a few kilobytes behind (measured on Windows, 2026-12-18).
            self._polling: threading.Thread | None = None
            self._poll_asked = threading.Event()
            # Unbounded, so that handing something over never waits: the start and
            # the end of a stack are few, and frames are passed over when the
            # viewer falls behind (see add_plane).
            self._feed: queue.Queue = queue.Queue()
            self._feeder = threading.Thread(target=self._feed_on, name="mesospim-view-feed", daemon=True)
            self._feeder.start()
            self._plane_at = 0.0
            self.timer = QtCore.QTimer(self)
            self.timer.timeout.connect(self.poll)
            self.timer.start(POLL_MS)
            if folder is not None:
                self.watch(folder)
            else:
                self.poll()

        @property
        def viewer(self) -> Viewer:
            return self._viewer

        # -- what is shown ---------------------------------------------------------

        def watch(self, folder: str | Path | None) -> None:
            """Follow the folder the microscope writes into (see :meth:`Library.watch`)."""
            self._later(lambda: self.library.watch(folder))

        def open(self, path: str | Path) -> None:
            """Show a dataset from disk beside what is shown.

            One that cannot be shown is said so on the picture, in a sentence.
            """
            self.drop([Path(path)])

        def drop(self, paths: list[Path]) -> None:
            """Show each folder beside what is shown; a folder that cannot be shown does
            not stop the others, and the picture says why it was not opened."""

            def opening() -> None:
                refused = []
                for path in paths:
                    try:
                        self.library.open(path)
                    except (NotAStore, OSError) as why:
                        refused.append(refusal(path, why))
                self.viewer.say("\n".join(refused))

            self._later(opening)

        def ask_and_open(self) -> None:
            """Ask for a dataset on disk, as the panel's Open button does."""
            start = str(self.library.root) if self.library.root is not None else ""
            # A dataset is a folder (OME-Zarr) or a file (TIFF, raw, HDF5), and the
            # system's dialog can offer one kind or the other, not both. So the
            # operator says which first.
            menu = QtWidgets.QMenu(self)
            folder = menu.addAction("A folder: OME-Zarr, or a folder of acquisitions…")
            file = menu.addAction("A file: TIFF, raw or HDF5…")
            chosen = menu.exec_(self.cursor().pos())
            if chosen is folder:
                path = QtWidgets.QFileDialog.getExistingDirectory(
                    self, "Open a dataset (a .ome.zarr folder, or a folder of acquisitions)", start
                )
            elif chosen is file:
                path, _ = QtWidgets.QFileDialog.getOpenFileName(
                    self, "Open a run saved as TIFF, raw or HDF5 (any one of its files)", start,
                    "Image stacks (*.tif *.tiff *.btf *.raw *.h5);;All files (*)",
                )
            else:
                path = ""
            if path:
                self.open(path)

        # -- the microscope's feed ---------------------------------------------------

        def begin_stack(self, stack: Stack) -> None:
            """The microscope is about to acquire a stack (see :meth:`Library.begin_stack`)."""
            self._plane_at = 0.0
            self._enqueue(("begin", stack))

        def add_plane(self, index: int, frame) -> None:
            """A camera frame of the running stack, as it is written.

            Returns at once: the frame is thinned out here (a copy of every few
            pixels) and everything else happens off the GUI thread. Frames
            arriving faster than the running stack takes them are passed over.
            """
            now = time.monotonic()
            if now - self._plane_at < 1.0 / PLANES_PER_S or self._feed.qsize() > WAITING_PLANES:
                return
            self._plane_at = now
            self._enqueue(("plane", index, thin(frame)))

        def end_stack(self) -> None:
            self._enqueue(("end",))

        # -- the acquisition table and the camera ------------------------------------------

        def plan(self, places, selected=(), channels=()) -> None:
            """The tiles of the acquisition table, drawn before any run (see :meth:`Library.plan`)."""
            places, selected, channels = tuple(places), tuple(selected), tuple(channels)
            self._later(lambda: self.library.plan(places, selected, channels))

        def stage(self, fov: dict | None) -> None:
            """Where the camera looks now, drawn on the maps (see :meth:`Viewer.stage`).
            Only a few bytes for the page; nothing waits for the library. The library is
            told as well, in its own thread: in Preview it draws the camera's outline
            in the picture and follows it."""
            self.viewer.stage(fov)
            self._later(lambda: self.library.camera(fov))

        def unfold_table(self) -> None:
            """Show the map of the acquisition table in the list."""
            self.viewer.unfold(TABLE)

        def end_run(self) -> None:
            """The whole run is over (see :meth:`Library.end_run`)."""
            self._later(self.library.end_run)

        # -- the preview: what the camera sees while Live is on ----------------------------

        def use_previews(self, previews) -> None:
            """Give the window the object that makes previews (``preview.Previews``).
            The Preview mode can be chosen from then on (see :meth:`Library.use_previews`)."""
            self._later(lambda: self.library.use_previews(previews))

        def no_preview(self, why: str) -> None:
            """No preview is made on this microscope, and why (see :meth:`Viewer.no_preview`)."""
            self.viewer.no_preview(why)

        def begin_preview(self, previews=None) -> None:
            """The operator pressed Live: a new preview begins (see :meth:`Library.begin_preview`)."""
            self._later(lambda: self.library.begin_preview(previews))

        def preview_frame(self, at: float, frame, about: dict) -> None:
            """A frame of Live, already thinned out, with the time it was taken at and
            what mesoSPIM knows about it (see :meth:`Library.preview_frame`).

            Returns at once: the frame is put into the preview off the GUI thread. A
            frame is passed over while the viewer has fallen behind.
            """
            if self._feed.qsize() > WAITING_PLANES:
                return
            self._later(lambda: self.library.preview_frame(at, frame, **about))

        def end_preview(self) -> None:
            """Live has stopped (see :meth:`Library.end_preview`)."""
            self._later(self.library.end_preview)

        def _enqueue(self, item: tuple) -> None:
            self._feed.put_nowait(item)

        def _later(self, work) -> None:
            self._enqueue(("call", work))

        def _feed_on(self) -> None:
            while True:
                item = self._feed.get()
                if item[0] == "stop":
                    return
                try:
                    if item[0] == "plane":
                        self.library.add_plane(item[1], item[2])
                    elif item[0] == "begin":
                        self.library.begin_stack(item[1])
                    elif item[0] == "end":
                        self.library.end_stack()
                    elif item[0] == "call":
                        item[1]()
                except Exception:  # noqa: BLE001 -- the viewer must never take the acquisition down
                    logger.exception("the Volume Viewer could not take in %s", item[0])

        # -- the look at the disk ------------------------------------------------------

        def poll(self) -> None:
            """One look at the disk, in the background; a look still going on is left to
            finish, and another follows it."""
            if self._closing:
                return
            if self._polling is None or not self._polling.is_alive():
                self._polling = threading.Thread(target=self._poll_on, name="mesospim-view-poll", daemon=True)
                self._polling.start()
            self._poll_asked.set()

        def _poll_on(self) -> None:
            """Look at the disk each time it is asked for, until the window closes."""
            while True:
                self._poll_asked.wait()
                self._poll_asked.clear()
                if self._closing:
                    return
                self._poll_now()

        def _poll_now(self) -> None:
            try:
                if not self._closing:
                    self.library.poll()
            except Exception:  # noqa: BLE001 -- the next look may well succeed
                logger.exception("looking at the data folder failed")

        # -- the page's process ----------------------------------------------------------

        def _page_ended(self, status, exit_code) -> None:
            """The process that draws the page has ended: say so, and start the page again.

            What is shown is kept by Python, so the page that starts finds it all there.
            """
            if self._closing:
                return
            now = time.monotonic()
            self._restarts = [at for at in self._restarts if now - at < RESTARTS_WITHIN_S] + [now]
            if len(self._restarts) > MOST_RESTARTS:
                logger.error(
                    "The Volume Viewer's page process ended again (status %s, exit code %s): %d times in %d s, "
                    "so it is not started again. Close the window and open it again.",
                    int(status), exit_code, len(self._restarts), RESTARTS_WITHIN_S,
                )
                self.web.setHtml(PAGE_GONE)
                return
            logger.error(
                "The Volume Viewer's page process ended (status %s, exit code %s), most likely out of memory. "
                "The page is started again.", int(status), exit_code,
            )
            self.viewer.say(PAGE_ENDED)
            QtCore.QTimer.singleShot(500, self._start_page_again)

        def _start_page_again(self) -> None:
            if not self._closing:
                self.web.setUrl(qt.QUrl(self.viewer.url))

        # -- Qt's own ---------------------------------------------------------------------

        def eventFilter(self, watched, event) -> bool:  # noqa: N802 -- Qt's name
            """Take folders dragged onto the picture, and keep every drag from the page:
            the page could do nothing with a folder without its path."""
            if watched is not self.web or event.type() not in DRAGGING:
                return super().eventFilter(watched, event)
            if event.type() == events.DragLeave:
                return True
            paths = _local_paths(event.mimeData())
            if not paths:
                event.ignore()
                return True
            event.acceptProposedAction()
            if event.type() == events.Drop:
                self.drop(paths)
            return True

        def closeEvent(self, event) -> None:  # noqa: N802 -- Qt's name
            self._closing = True
            self.timer.stop()
            # Nothing is waited for long: a look at a slow disk that is still
            # going on finds the library closed before its next acquisition and
            # does nothing more.
            self.library.close()
            self._feed.put_nowait(("stop",))
            self._feeder.join(timeout=1.0)
            if self._polling is not None:
                self._poll_asked.set()  # woken, to see that the window is closing
                self._polling.join(timeout=1.0)
            self.viewer.stop()
            # A closed window is only hidden, and its page would go on running unseen:
            # asking the stopped viewer for news and holding the picture's memory on the
            # graphics card. An empty page in its place lets all of that go.
            try:
                self.web.setHtml("")
            except Exception:  # noqa: BLE001 -- closing must not fail over this
                pass
            super().closeEvent(event)

    return VolumeViewerWindow


def refusal(path: Path, error: Exception) -> str:
    """One short sentence saying why a folder was not shown, naming only the folder.

    A store the viewer recognises but cannot show says why in a few words; for
    anything else it is enough to know that the folder is not one the viewer opens.
    """
    reason = getattr(error, "reason", None)
    if reason:
        return f"{path.name} can't be shown: {reason}."
    return f"{path.name} isn't an OME-Zarr folder the viewer can open."


def _local_paths(mime) -> list[Path]:
    """The files and folders a drag carries from the file manager."""
    if mime is None or not mime.hasUrls():
        return []
    return [Path(url.toLocalFile()) for url in mime.urls() if url.isLocalFile()]


def is_data_folder(path: Path) -> bool:
    """Whether a folder is one acquisitions are written into, rather than a dataset itself."""
    return path.is_dir() and not path.name.endswith(".ome.zarr") and not (
        (path / "zarr.json").is_file() or (path / ".zgroup").is_file() or (path / ".zattrs").is_file()
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="The Volume Viewer window: over a data folder that is being acquired into, "
        "or over datasets from disk."
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="a folder the microscope writes acquisitions into (it is watched), "
        "or datasets to open: .ome.zarr folders",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="open the first folder as a dataset even if it looks like a data folder: "
        "its acquisitions are listed, and none that starts later is followed",
    )
    args = parser.parse_args(argv)
    qt = _qt()
    app = qt.QtWidgets.QApplication.instance() or qt.QtWidgets.QApplication(sys.argv)
    paths = [Path(path).expanduser() for path in args.paths]
    watched = paths[0] if paths and not args.open and is_data_folder(paths[0]) else None
    window = make_window_class()(watched)
    for path in paths:
        if path != watched:
            window.open(path)
    window.resize(1280, 820)
    window.show()
    return app.exec() if hasattr(app, "exec") else app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())
