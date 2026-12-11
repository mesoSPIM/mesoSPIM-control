# Risk assessment: moving mesoSPIM-control from PyQt5 to PyQt6

11 December 2026

This document assesses the risk of moving mesoSPIM-control from PyQt5 to PyQt6.
It is meant to help decide whether to make the move, and what to check before
trusting it on a microscope. It proposes no code change by itself.

The reason for the move is that Qt5 is no longer supported. Qt 5.15, the last
Qt5 release, came out in 2020, and the Qt Company ended its standard support in
May 2023. PyQt5 itself had its last release in July 2024. On Windows the
situation is older still: the Qt libraries that `pip` installs with PyQt5 have
stayed at Qt 5.15.2, from 2020, and receive no fixes. All new work on Qt, and
on the packages built on it, goes into Qt6.

The move also brings a benefit of its own, a much newer built-in browser. The
Volume Viewer and the ASLM simulator are web pages shown in a browser window
that Qt supplies. On Windows, PyQt5 supplies Chromium 83, which dates from
2020. PyQt6 supplies Chromium 140.

The assessment rests on a trial. The release candidate was converted to PyQt6
and run in demo mode, next to the unchanged release candidate under PyQt5.

## Conclusion

The risk in the code is low. The converted release candidate ran Live mode, a
snap, an acquisition and the full test suite with the same results as under
PyQt5. The trial changed 436 lines in 70 files. A script wrote 389 of those
lines; about 50 lines in 12 files were changed by hand.

The risk on real hardware is not yet known, because the trial ran on Linux in
demo mode, without a microscope, a graphics card or Windows. Nothing in the
trial points to a problem there, but camera frame rate, device code and the
look on a Windows screen have not been seen under Qt6.

Qt is more than the interface layer in mesoSPIM-control. It also runs the
worker threads, the messages between them, the timers and the remote-control
server. That part needed one change. Without it the program crashed at
start-up with no error message; with it, the program behaved the same under
both Qt versions.

Going back is easy. PyQt5 and PyQt6 live in separate conda environments, so a
microscope can keep both until the new one has earned trust.

## Risks

Likelihood says how probable it is that the problem shows up at all. Impact
says how much it would hurt an experiment if it did. Both are judgements, made
from the evidence in the third column.

| Risk | Likelihood | Impact | Evidence so far | How to reduce it |
| --- | --- | --- | --- | --- |
| The acquisition machinery (threads, signals, timers) behaves differently and an acquisition stalls or loses frames | Low | High | Live, snap and a stack acquisition ran identically under both versions in demo mode. Qt6 keeps the same names and behaviour for these parts | A session on each microscope type; an overnight time lapse |
| The camera display is slower, so Live mode drops in frame rate | Unknown | Medium | Not measurable in demo mode, which shows 5 frames a second of an empty image | Compare frames per second in Live and during a stack, before and after |
| A crash without an error message, like the one found at start-up, hides in another unusual piece of code | Low | High, but seen at once | One such crash was found and fixed. Every window and wizard was then opened without another | Open every window once on Windows; run one acquisition per writer |
| A missed option name fails the first time its line runs, in a rarely used dialog or in device code | Medium | Low to medium: a one-line fix, but it could interrupt a session | The script renamed 261 options. A second search found 4 more, and none after that. Device code could not be run | One session per camera, stage and filter-wheel type before relying on it |
| Plugins and scripts that labs wrote themselves still say `PyQt5` and stop working | Medium, depends on the lab | Medium | Not tested. Plugins from folders named in a config file, and scripts typed into the Script window, are outside the repository | A release note; the conversion script can be run on a plugin folder as well |
| The Volume Viewer stays blank on a PC with an old graphics driver | Low to medium | Medium | The new Chromium is stricter about old drivers. The trial drew in software only | Update the driver; test on each microscope PC |
| Windows look and layout: sizes, fonts and display scaling differ | High | Low | Window sizes and fonts already came out slightly different in the trial. qdarkstyle moves from 2.8.1 to 3.2.3 | Look at every window at 100 % and 150 % scaling |
| The rewritten webcam window does not show the camera | Medium | Low | The window opens. No webcam was attached | Plug in a webcam |
| PyQt5 and PyQt6 end up in the same environment and parts of the program use different ones | Medium | Medium | The Volume Viewer package looks for PyQt5 first | Install into a fresh environment; pin PyQt6 only |
| A change in 70 files conflicts with work in progress on other branches | High if not planned | Low | The release candidate changes almost daily | Run the script as one commit on the day of the merge; run it again instead of resolving conflicts |
| Going back is hard once the move is made | Low | Low | Separate conda environments; no data format changes | Keep the PyQt5 environment until the hardware session passes |

Staying on Qt5 carries a risk of its own, and it grows with time. An
unsupported Qt gets no fixes for new versions of Windows, of Python or of
graphics drivers, and the packages mesoSPIM-control builds on (pyqtgraph,
matplotlib, qdarkstyle) will at some point stop testing against it. The
Chromium 83 in PyQt5 for Windows receives no security fixes, and the Volume
Viewer already needs a file of stand-in browser features to run in it. Moving
while both versions still work side by side is the calmer moment to do it.

## Basis of the assessment

The starting point was `release/candidate-py312` at commit `7288f12`
(9 December 2026). Two copies were run in the same Linux container, in demo
mode, without a screen:

- the unchanged release candidate, with PyQt5 5.15.11 and PyQtWebEngine 5.15.7;
- a converted copy, with PyQt6 6.12.1 and PyQt6-WebEngine 6.140.1.

mesoSPIM-control is a Windows program, so three Windows-only calls were
replaced by stand-ins for both copies alike: the `ctypes.windll` calls, the
loading of vendor `.dll` files, and the free-disk-space check that asks Windows
about a drive letter. Question boxes were answered automatically. The same test
scripts drove both copies.

## Evidence: PyQt5 and PyQt6 side by side

Every check gave the same result under both versions.

| Check | PyQt5 | PyQt6 |
| --- | --- | --- |
| Test suite (`python -m pytest test/`) | 612 pass, 3 fail, 102 skipped | 612 pass, 3 fail, 102 skipped |
| Program starts in demo mode, dark theme | Yes | Yes |
| Main, Camera, Acquisition Manager, Tile Overview, Script, Waveform, Contrast, Processor Chain and Webcam windows open | Yes | Yes |
| Tiling, Focus Tracking, Image Processing and Filename wizards, stepped through every page | Yes | Yes |
| Ten Acquisition Manager actions (add, copy, move, mark, group, delete rows) | All run | All run |
| Live mode for 8 s, then Stop | 38 frames shown, back to idle | 38 frames shown, back to idle |
| Snap | Back to idle | Back to idle |
| Acquisition of a 5-plane TIFF stack | 8.3 s, files written, stack reads back | 8.0 s, files written, stack reads back |
| Acquisition with the OME-Zarr writer | Finishes, but no image data | Finishes, but no image data |
| Remote control scripts: 56 commands, 1000 network connections, calls across threads | Pass | Pass |
| AI Assistant window script | Pass | Pass |
| AI Assistant scheduler script | Fails | Fails the same way |
| A bare browser window starts | No | Yes |
| ASLM simulator window | Could not run | Opens and shows the page |
| Volume Viewer shows a sample acquisition | Could not run | Yes, two channels with sliders and tile map |
| Volume Viewer window tests (`MESOSPIM_VIEWER_QT_TESTS=1`) | Could not run | 11 of 12 pass |

Some rows need a word of explanation.

- **The three failing tests** are the same three in both columns, all in
  `test_volumeviewer.py`. They pass when that file is run on its own, and fail
  only when the whole suite runs in one go.
- **The OME-Zarr row and the scheduler row** fail for reasons that belong to
  the test set-up, not to Qt. The writer's helper processes could not start
  from the test script, and the scheduler script needs `pydantic-ai`, which was
  not installed.
- **The Qt5 browser cannot start in this container**, because it needs a
  graphics driver that is not there. The Qt6 browser falls back to drawing in
  software. This is why three rows have no PyQt5 result.
- **The one Volume Viewer window test that fails under PyQt6** looks for the
  browser's helper process and does not find it. Whether that is Qt6 or the
  container is not known, since there is no PyQt5 result to compare with.

## What Qt does underneath the windows

Qt runs the machinery of an acquisition as well as the windows, but it does not
set the timing of the light sheet or the camera. The counts are for
`mesoSPIM/src` of the release candidate.

| Job | Done by Qt | Size in the code | Changed for Qt6 |
| --- | --- | --- | --- |
| Worker threads: one for the Core (with waveforms and stages), one for the camera, one for the image writer | Yes | `QThread` in 9 files | No |
| Messages between those threads (signals and slots) | Yes | 153 signals, 117 slots | No |
| Messages where the sender waits for the receiver, such as "prepare the camera, then continue" | Yes | 14 blocking connections in 6 files | No |
| Timers, such as the stage position read every 100 ms, and the joystick | Yes | `QTimer` in 13 files | No |
| The acquisition loop keeping the program responsive while it runs | Yes | 18 `processEvents` calls in 2 files | No |
| The shared state that every part reads, with its lock | Yes | 1 file | Yes, 1 fix |
| Remote-control network server | Yes | `QtNetwork` in 1 file | No |
| Scripts from the Script window | Run inside the Qt program | 1 file | Colouring only |
| Timing of galvo, ETL, laser and camera trigger | No, the NI DAQ card | | |
| Frames from camera to writer | No, a plain Python queue | | |
| OME-Zarr writing | No, separate Python processes | | |

Qt6 keeps the same names and behaviour for threads, signals, timers and locks,
which is why almost nothing in this table had to change.

The one exception is the shared state object, `mesoSPIM_StateSingleton`. To
make sure only one state object exists, its `__new__` stores the new object on
the class before the object is fully built. PyQt5 accepts that. PyQt6 crashes,
with a segmentation fault and no Python error. The fix keeps the object in a
module-level variable instead, and is 13 lines in `mesoSPIM_State.py`.

No search would have found that crash. It was found only by starting the
program. This is the kind of surprise to expect from the port: few, but found
by running, not by reading.

## What had to change in the code

A script made 389 of the 436 changed lines, and the rest are a few small hand
changes. The lower part of the table lists what the script cannot do.

| Change | Where | How it was found | Size |
| --- | --- | --- | --- |
| `PyQt5` becomes `PyQt6` | 68 files | Script | 120 places |
| Options get their full name, for example `Qt.AlignCenter` becomes `Qt.AlignmentFlag.AlignCenter` | Most Qt files | Script, which asks PyQt6 for each name | 261 places |
| `exec_()` becomes `exec()` | Dialogs and start-up | Script | 18 places |
| `QAction` moved from `QtWidgets` to `QtGui` | Menus | Script | 18 places |
| Matplotlib drawing surface `Qt5Agg` becomes `QtAgg` | 4 tool windows | Script | 8 places |
| Dark theme asked for as `pyqt6` | Start-up | Script | 1 place |
| Webcam window: Qt6 has new camera classes (`QMediaDevices`, `QMediaCaptureSession`, `QVideoWidget`) | `WebcamWindow.py` and `WebcamWindow.ui` | Import error | 11 lines |
| Script window colouring: `QRegExp` no longer exists, `QRegularExpression` replaces it | `mesoSPIM_ScriptWindow.py` | Reading | 17 lines |
| Screen size: `QApplication.desktop()` no longer exists | `tiff_to_omezarr.py` | Script reported it | 1 line |
| ASLM simulator page: `QWebEnginePage` moved to `QtWebEngineCore`, and a page no longer knows its window | `aslm_simulator_page.py` | Reading | 4 lines |
| Shared state object crashed at start-up | `mesoSPIM_State.py` | Running | 13 lines |
| Options reached through an object, such as `self.table.SelectRows` | `mesoSPIM_AcquisitionManagerWindow.py` | Running, then a second search script | 4 lines |
| A context menu still used `exec_()` | `mesospim_viewer/window.py` | Search | 1 line |
| The Qt6 browser aborts if the application is created with an empty argument list, `QApplication([])` | `mesospim_viewer/demo.py` and one test | Running | 2 lines |
| Stand-in objects in tests that were written with Qt5 names | 2 test files | Failing tests | 3 lines |

Not changed in the trial, and still to do in a real port:

- the version pins in `pyproject.toml` and the two requirements files;
- the install pages in the docs;
- the message that tells an operator to `pip install PyQtWebEngine==5.15.7`;
- the IPython console option (`-C`), which asks for `qt5`.

A second search script lists places where an
option might be reached through an object. It printed 48 candidates, and 4
were real. All four are in the table. This matters because such a line fails
only at the moment it runs.

## Packages that move with it

Every Qt-related package has a version that works with PyQt6. The versions in
the third column are the ones the trial ran with.

| Package | Pinned now | Used in the trial | Note |
| --- | --- | --- | --- |
| PyQt5 | 5.15.11 | PyQt6 6.12.1 | Same maker and same licence (GPL) |
| PyQt5-sip | 12.15.0 | PyQt6-sip 13.13.1 | Installed automatically |
| PyQtWebEngine | 5.15.7 | PyQt6-WebEngine 6.140.1 | Brings Chromium 140. Qt now numbers this part after its Chromium version |
| pyqtgraph | 0.13.7 | 0.13.7 | No change needed |
| qdarkstyle | 2.8.1 | 3.2.3 | 2.8.1 does not know PyQt6. Fonts and spacing differ a little |
| matplotlib | 3.9.2 | 3.9.2 | No change needed |

The hardware libraries (pipython, nidaqmx, pyserial, pywinusb, pyvcam) do not
use Qt. Python can stay at 3.12. The trial used Python 3.13, because that is
what the container has.

PyQt5 and PyQt6 should not be installed in the same environment. The Volume
Viewer package looks for PyQt5 first and would pick it while the rest of the
program uses PyQt6.

PySide6 is the other Qt6 option. It would need the same changes plus renaming
all signal and slot lines, and it brings the same Chromium, so PyQt6 is the
smaller step.

## Which Chromium each Qt version brings

PyQt6 6.12.1 reports Chromium 140.0.7339.264, with security fixes up to
Chromium 157. A Windows PC with PyQt5 has Chromium 83.

| Qt version | Built on Chromium | Security fixes up to Chromium |
| --- | --- | --- |
| 5.15.2, the newest PyQt5 for Windows | 83, from 2020 | |
| 5.15 source, later releases | 87 | 135 |
| 6.8 | 122 | 145 |
| 6.9 | 130 | 146 |
| 6.10 | 134 | 146 |
| 6.11 | 140 | 155 |
| 6.12, as installed in the trial | 140 | 157 |
| Qt development branch | 146 | 146 |

The row for 6.12 was read from the running program. The other Qt6 rows are from
the `CHROMIUM_VERSION` file of each branch of the
[Qt WebEngine source](https://github.com/qt/qtwebengine), read on 11 December
2026. The Chromium 83 figure is from the Volume Viewer's own source, and PyPI
has no PyQt5 wheel for Windows newer than Qt 5.15.2.

Qt trails Chrome by about a year, so Chromium 140 is the newest that any Qt
release offers today. Chrome itself is further along.

The Volume Viewer ships a file, `legacy_browser.js`, that supplies browser
features Chromium 83 lacks. Without the first of them the window stays black.
Chromium 140 has all of them built in, which the trial checked, so that file
becomes unused once Qt5 is gone.

## What the trial did not test

| Not tested | Why it matters | How to test it |
| --- | --- | --- |
| Windows | The microscope PCs run Windows. Thread priorities, timers and the graphics path differ from Linux | Demo mode on a Windows PC |
| A graphics card | The browser drew in software. Speed and memory of the Volume Viewer on a real card are unknown | Open a large acquisition in the Volume Viewer |
| Real cameras, stages, lasers, filter wheels and the NI DAQ card | Six device files use Qt, and device code runs only with the device attached | One session per microscope type |
| Camera frame rate | A real camera at full speed loads the threads far more than demo mode does | Compare frames per second before and after |
| Long runs | The longest trial run was 8 seconds. A slow leak or a stall after hours would not show | An overnight time lapse in demo mode, then on a microscope |
| OME-Zarr writing from the program | The writer's helper processes did not start from the test script, under either Qt version | A normal acquisition with the OME-Zarr writer |
| Webcam window with a webcam | The window opens, but no camera was attached | Plug in a webcam |
| PSF, beam profile, field curvature and ETL tools as windows | Their tests pass, but the windows were not opened by hand | Open each once |
| Dialogs answered by a person | Question boxes were answered automatically | Click through them once |
| Plugins and scripts from outside the repository | They are not in the repository | Ask the labs that have them |

## If the move is made: a path that keeps the risk small

1. Decide whether Qt6 belongs in this release candidate or the next one.
2. Run the conversion script on the branch as it stands that day, as one commit
   that contains nothing else. The script takes seconds, so it can be run again
   whenever the branch has moved on.
3. Apply the hand changes, each as its own commit.
4. Update the version pins, the install pages and the install hint shown to
   operators.
5. On a Windows PC: run the tests, then demo mode, opening every window.
6. On a microscope: Live frame rate, a multi-tile acquisition with the Volume
   Viewer open, the ETL tools, an overnight time lapse.
7. Keep the PyQt5 environment next to the new one until step 6 passes.

| Step | Effort |
| --- | --- |
| Code changes (steps 2 to 4) | Half a day, since the script and the hand changes exist |
| Windows demo-mode check (step 5) | Half a day |
| Microscope sessions (step 6) | 1 to 2 sessions per microscope type |
| Fixes for what steps 5 and 6 turn up | Unknown, expected to be a handful of one-line fixes |

The conversion script, the hand changes as a patch, and the scripts that drove
demo mode are not part of this document. They can be shared as a separate pull
request if the move is wanted.
