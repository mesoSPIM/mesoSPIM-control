"""Check the Volume Viewer's modes against mesoSPIM itself, in demo mode.

    python -m mesoSPIM.test.mesospim_viewer.demo_mode_check <a folder to save into>

The viewer's own tests feed it by hand. This starts the real mesoSPIM-control in demo
mode (no microscope is needed, no laser is on), opens the Volume Viewer, and then does
what an operator would: a snap, Live on and off, a run, a time lapse of two time
points with a snap in between. After each step it prints which mode the viewer is in,
what it lists and shows, and what the feed thinks the microscope is doing.

What to expect (PREVIEW_MODE_PLAN.md, section 4.1):

- the window opens in Saved, and a snap leaves it there;
- Live takes it to Preview, where the camera's frame is drawn and a frame is kept,
  and it stays in Preview when Live is stopped. The preview is saved in
  ``<the folder>/previews`` and is listed again at the end, as at the next start;
- a run takes it to Acquiring, where the run is the only entry;
- Saved chosen by hand during the run lists what is on disk, and Acquiring chosen
  again shows the run;
- when the run ends the window goes to Saved, showing that run;
- a time lapse stays in Acquiring between its time points, also across a snap, and
  goes to Saved after its last time point.

It also prints the Live frame rate of the demo camera with the viewer closed and with
it open. The two should agree. (The real comparison is made on a microscope, with the
real camera; WINDOWS_CHECK.md says how.)

It takes about four minutes and leaves a few small TIFF files in the folder. A window
is on screen while it works; leave it alone.

It was written on Linux, where it needs a virtual screen (``xvfb-run``) and stand-ins
for a few things mesoSPIM only finds on Windows. On Windows it runs as it is.
"""

from __future__ import annotations

import os
import sys
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    out = Path(argv[1]).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    package_directory = str(REPO / "mesoSPIM")
    # mesoSPIM finds its .ui files and its configuration from its own folder.
    os.chdir(package_directory)

    from PyQt5 import QtWidgets

    from mesoSPIM.src.plugins.manager import PluginRegistry
    from mesoSPIM.src.utils.config_loader import load_config_from_file

    cfg = load_config_from_file(os.path.join(package_directory, "config", "demo_config.py"))
    cfg.startup["folder"] = str(out) + "/"
    cfg.startup["snap_folder"] = str(out) + "/"
    # Previews are saved beside the runs, not where the demo configuration says.
    cfg.volume_viewer = {"preview": True, "preview_folder": str(out / "previews"), "preview_disk_limit_GB": 5}
    # Before any QApplication, as mesoSPIM_Control.py does: Qt allows its web view,
    # which the Volume Viewer is drawn with, to be set up only then.
    from mesoSPIM.src import mesoSPIM_VolumeViewer

    mesoSPIM_VolumeViewer.prepare_qt()
    app = QtWidgets.QApplication(sys.argv)
    # No dialog may wait for a person: what it would have said is noted instead.
    said: list[tuple[str, str]] = []
    for name in ("warning", "critical", "information", "question"):
        def answer(*args, _name=name, **kwargs):
            said.append((_name, str(args[2])[:200] if len(args) > 2 else ""))
            return QtWidgets.QMessageBox.Ok
        setattr(QtWidgets.QMessageBox, name, staticmethod(answer))
    QtWidgets.QInputDialog.getText = staticmethod(lambda *args, **kwargs: ("", False))
    PluginRegistry(cfg)

    from mesoSPIM.src.mesoSPIM_MainWindow import mesoSPIM_MainWindow

    ex = mesoSPIM_MainWindow(package_directory, cfg, "mesoSPIM demo mode, driven by a script")
    ex.display_warning = lambda text, *args, **kwargs: said.append(("warning", str(text)[:300]))
    ex.show()
    if sys.platform != "win32":
        # mesoSPIM asks for the free space of a Windows drive letter. Elsewhere there is none.
        ex.core.get_free_disk_space = lambda acq_list: 10**13

    def spin(seconds: float) -> None:
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            app.processEvents()
            time.sleep(0.01)

    def wait(check, seconds: float) -> bool:
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            spin(0.2)
            try:
                if check():
                    return True
            except Exception:  # noqa: BLE001 -- not there yet: looked at again
                pass
        return False

    library = lambda: ex.volume_viewer_window.library  # noqa: E731
    feed = lambda: ex.volume_viewer_feed  # noqa: E731

    def note(step: str) -> None:
        held = library()
        with held._lock:
            facts = dict(
                mode=held.mode, microscope=held.microscope,
                shown=[dataset.name for dataset in held.datasets if dataset.shown],
                listed=[entry["name"] for entry in (held._offered or [])],
                activity=feed().activity, core=ex.state["state"],
                layers=held.viewer.layers,
            )
            previews = feed().previews
            if previews is not None:
                facts["kept"] = previews.kept
        print(f"  {step}: " + ", ".join(f"{key}={value}" for key, value in facts.items()), flush=True)

    def a_row(name: str, planes: int) -> None:
        """Make the first row of the acquisition table a short stack saved as TIFF."""
        row = ex.state["acq_list"][0]
        row["folder"] = str(out) + "/"
        row["filename"] = name
        row["image_writer_plugin"] = "Tiff_Writer"
        row["z_start"], row["z_end"], row["z_step"] = 0, (planes - 1) * 10, 10
        row["planes"] = planes

    def live_rate(seconds: float) -> float:
        """How many frames a second the camera delivers in Live, counted over ``seconds``."""
        camera = ex.core.camera_worker
        first, began = camera.live_image_count, time.monotonic()
        spin(seconds)
        return (camera.live_image_count - first) / (time.monotonic() - began)

    def steps() -> None:
        spin(6)
        # Before the viewer exists: how fast Live is on its own, to compare with later.
        ex.run_live()
        spin(3)
        alone = live_rate(10)
        ex.sig_state_request.emit({"state": "idle"})
        spin(3)
        mesoSPIM_VolumeViewer.open_window(ex)
        spin(6)
        note("the window is opened and nothing is happening")

        ex.run_snap()
        spin(4)
        note("a snap while idle")

        ex.run_live()
        spin(5)
        note("Live is on")
        watched = live_rate(10)
        print(f"  the Live frame rate of the demo camera: {alone:.2f} a second with the viewer closed, "
              f"{watched:.2f} with it open and a preview being made", flush=True)
        # The stage is moved a little, as an operator would: another plane to keep.
        ex.sig_move_relative.emit({"z_rel": 100})
        spin(4)
        note("Live, after the stage was moved by 100 um in z")
        ex.sig_state_request.emit({"state": "idle"})
        wait(lambda: feed().activity is None, 10)
        spin(1)
        note("Live is stopped")

        a_row("run_one.tiff", planes=40)
        ex.run_acquisition_list()
        wait(lambda: library().mode == "acquiring", 30)
        note("a run has started")
        library().choose("saved")
        spin(1.5)
        note("Saved chosen by hand during the run")
        library().choose("acquiring")
        spin(1.5)
        note("Acquiring chosen again")
        wait(lambda: library().mode == "saved" and ex.state["state"] == "idle", 120)
        spin(3)
        note("the run has finished")

        a_row("lapse.tiff", planes=12)
        ex.EnableTimelapseCheckBox.setChecked(True)
        ex.TimelapseTimepointsSpinBox.setValue(2)
        ex.AsFastAsPossibleCheckBox.setChecked(False)
        ex.TimelapseHoursSpinBox.setValue(0)
        ex.TimelapseMinutesSpinBox.setValue(0)
        ex.TimelapseSecondsSpinBox.setValue(12)
        ex.run_timelapse()
        wait(lambda: library().mode == "acquiring", 30)
        note("a time lapse has started")
        wait(lambda: feed().between, 90)
        spin(2)
        note("between its two time points")
        ex.run_snap()
        spin(4)
        note("a snap between the time points")
        wait(lambda: not feed().between and feed().run == "time_lapse", 40)
        spin(1)
        note("its second time point is acquired")
        wait(lambda: library().mode == "saved" and feed().activity is None, 120)
        spin(3)
        note("the time lapse has finished")

    try:
        steps()
    except Exception:  # noqa: BLE001 -- said, so that the steps before it are not lost
        traceback.print_exc()
    print("dialogs that would have been shown:", said[:8])
    try:
        # As File > Exit does: the window is closed, and what the preview still holds
        # in memory is written to disk.
        mesoSPIM_VolumeViewer.close_window(ex)
        from mesoSPIM.src.mesospim_viewer.preview import Previews

        found = Previews(folder=out / "previews").listing()
        print("previews found on disk, as at the next start:",
              [(one["name"], one["lasers"], f"{one['bytes'] / 1e6:.0f} MB") for one in found], flush=True)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    spin(1)
    # mesoSPIM's worker threads do not end by themselves: the process is ended here.
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
