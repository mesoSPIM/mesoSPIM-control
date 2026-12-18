# Progress: three modes for the Volume Viewer, with a true Preview

This is the hand-over for `PREVIEW_MODE_PLAN.md`. Read the plan first; this page
says how far the work has got, what was found on the way, and what to do next. A
prompt for starting the next session is at the end.

Written on 2026-12-18. The work is on the fork `thomdehoog/mesoSPIM-control`,
branch `claude/loving-dijkstra-pki6sn`, built on upstream's
`release/candidate-py312` at `f9bde59`. No pull request is open.

## Where it stands

| Package | What it is | State |
|---|---|---|
| 0 | Free the word "preview" in the code | Done, pushed |
| 1 | Orientation aids: the box, the tile outlines, the blue outline | Done, pushed |
| 2 | The three modes: the switch, Acquiring and Saved | Done, pushed |
| 3 | Preview, in memory, on the demo camera | **Begun.** About a quarter is written; nothing of it reaches the operator yet |
| 4 | Previews on disk | Not started |
| 5 | The checklist for the microscope | Not started |

Nothing has been tried on a microscope PC yet. Everything below was checked in a
Linux container.

## The commits, oldest first

1. `06050ff` The plan.
2. `436ca42` Package 0. The stack being acquired is the "running stack" in the
   code: `running.py`, `RunningStack`, `add_running`, `/running/running-N/`.
3. `1937f8a` A bug fix that was not in the plan. On the map of a run, a finished
   tile fell back to "next" about 15 seconds after its stack was handed over to
   disk. The outlines of Package 1 are drawn from the same states.
4. `726b79f` Package 1.
5. `939bbef` Package 2.
6. The commit that adds this page: the first pieces of Package 3 (see below) and
   `demo_mode_check.py`.

## What each finished package does

**Package 1.** A thin box around everything shown, an outline for every tile (on
the floor of the box in 3D), and in 3D a second blue outline around the newest
plane of a run. `Library._outline` works them out, `Viewer.aids` sends them, the
page draws them: `source/src/aids.js` in 3D (one annotation layer of the engine)
and `aidOutlines` in `tilemap.js` in 2D.

**Package 2.** The switch with Preview, Acquiring and Saved at the top of the
panel. Preview is on the switch and cannot be chosen yet.

- `Library` (`watch.py`) holds `mode` and `microscope`. `_settle_mode` brings the
  mode in line with the microscope, `_belongs` says which acquisitions a mode
  holds, and an acquisition of another mode is taken off the picture and
  remembered (`Dataset.parked`).
- `Feed` (`mesoSPIM_VolumeViewer.py`) remembers what the microscope began
  (`activity`): a run, a time lapse, Live, a snap or an alignment mode. Only the
  end of a run ends the run in the viewer.
- The page keeps the view across a change of mode (`rememberView` and
  `restoreView` in `camera.js`, `seen.keep` in `main.js`).
- The old Live switch and `collecting` are gone. The route is `/api/mode`.

## What was checked, and how

- **The viewer's tests:** 470 pass, 10 are skipped (they drive the real Qt window
  and need a screen). `python -m pytest test/mesospim_viewer -q` from `mesoSPIM/`.
- **The real Qt window, with its built-in browser** (Qt WebEngine 5.15), on a
  virtual screen: `test_window.py` with `MESOSPIM_VIEWER_QT_TESTS=1`, and the
  rehearsal `python -m mesoSPIM.test.mesospim_viewer.rehearsal`. With Package 2
  the rehearsal gives the same result as before it: 9 of 11 steps pass. The two
  that fail ("Data from the microscope's own writer" and "panning drew no
  frames") fail the same way on the code before Package 2, and so does one
  window test ("the page has a process of its own"). They look like effects of
  drawing in software on a virtual screen. **Run these on the microscope PC**: if
  "Data from the microscope's own writer" fails there too, it is a real problem
  that was there before this work.
- **mesoSPIM's demo mode**, with the new `demo_mode_check.py`. It starts the real
  mesoSPIM-control in demo mode and does a snap, Live, a run and a time lapse.
  Every rule of section 4.1 of the plan held for Acquiring and Saved: a snap and
  Live leave the window in Saved, a run takes it to Acquiring and back, Saved
  chosen by hand during a run and Acquiring chosen again both work, and a time
  lapse stays in Acquiring between its time points, also across a snap.

## What Package 1 found out first (the plan asked for it)

- Annotation boxes and lines look right in 3D and turn and zoom with the data.
- Changing a few lines takes under a millisecond and causes one redraw of the 3D
  picture, the same redraw that follows any move of the camera.
- Rewriting all lines of a run of 300 tiles took about 27 ms, so the page changes
  only the lines that moved.
- This was measured where 3D is drawn in software, and one 3D frame takes seconds
  there whatever is drawn. **Whether a few updates a second feel smooth on a real
  graphics card is still open.** It matters for Package 3, where the camera's
  outline follows the stage.

## Package 3: what is written

Three new files, all tested without a browser (`test_preview.py`, 23 tests pass):

- `mesospim_viewer/preview.py`
  - `PreviewStore`: one laser's image data, a zarr store held in memory. It is
    cut into blocks of 16 x 128 x 128 voxels, any block can be written again, and
    it carries a copy four times coarser. Only visited blocks exist.
  - `Preview`: one preview. Its grid, and per laser a store of kept frames and a
    second store that holds only the frame the camera sees now.
  - `Previews`: decides when a new preview begins and which frames are kept.
  - `Reading`: a store as the page reads it at one size.
- `mesospim_viewer/specimen.py`: a made-up specimen in 3D (an egg full of blobs),
  so that the demo camera can show something that depends on the stage position.
- In `viewer.py`: `add_running(..., kind="preview")` and `running_changed`.

Decisions taken in Package 3 so far. They are within what section 6 of the plan
leaves open, but they are choices, so check that you agree:

- **The store grows as exploring goes on.** The plan allows either declaring the
  whole stage range or widening. Widening was chosen: the engine's own bounds then
  stay close to what was explored, so Fit, the sliders and the 3D box need no
  special case, and the page never asks for thousands of empty blocks. When the
  store grows, the page is given it anew under a new name (`Reading`), and the old
  one should be retired the way a running stack is.
- **The frame the camera sees now is a store of its own** (`Laser.now`), on the
  same grid, with blocks one plane deep. It is shown whether or not a frame is
  kept. This is how "Preview still shows the camera's current frame" (plan 4.7)
  can hold when nothing is kept.
- **The keep rule.** A frame becomes a candidate when the stage moved by a plane,
  when the time is up, or when another laser is on. It is kept only if the stage
  is read at the same place 0.3 s later, to within half a grid step.
- **A zeroing is noticed** from the difference between `state['position']` and
  `state['position_absolute']`, and believed when two frames in a row show it.
- **A preview in memory stops adding at 2 GB**, and says so. Package 4 replaces
  this with the disk limit.

## Package 3: what is still to do

Roughly in this order:

1. **The feed** (`mesoSPIM_VolumeViewer.py`). On `sig_prepare_live` with the
   state `'live'`, tell the window that a preview begins. During Live, hand over
   the stage position with every frame and a thinned frame a few times a second.
   Useful signals that already exist: `Core.sig_position` (every reading of the
   stage) and `Core.sig_zoom_in_progress`. A `Previews` object should live with
   the feed, outside the window, so that a window opened in the middle of Live
   can join it.
2. **The window and the library** (`window.py`, `watch.py`). A third mode,
   `"preview"`: the microscope is in it while Live is on and after it has stopped,
   until a run starts. In Preview no acquisition is listed. Show the current
   preview's stores with `add_running(kind="preview")`, announce changed blocks
   with `running_changed`, and send the aids (explored box together with the
   plan, the plan's tiles as planned, the camera's frame as the blue outline).
3. **The engine** (`source/src/engine/worker_landed.js`). A new message,
   `mesospim.changed`, that reads one block again and keeps the old image until
   the new one is there. The patch that does this for a whole source is in
   `source/scripts/neuroglancer.mjs` (`staleFrontendCopy`); for one block it
   should be enough to set that flag on a block the page holds and queue it
   again. Then a new event type `changed` in `main.js`, and on `resync` all
   blocks of stores named `preview-...` are read again.
4. **The page.** Make Preview available on the switch. The Preview box in the
   panel (the two sliders and the choice of detail), the channels with the word
   "now", the green badge with the stage position, Follow camera in x and y, and
   Fit to the explored box.
5. **The demo camera** (`mesoSPIM_Camera.py`). Use `specimen.frame_at` when an
   option in the demo configuration asks for it. Leave the simulated image at
   galvo amplitude 0 as it is.
6. **A rehearsal** in `demo.py`, the tests for the listening, and the docs.
7. **The three measurements** the plan asks for (below).

## Measurements so far, for the pull request of Package 3

Taken in the container while other work was running, so treat them as rough.
Repeat them on the microscope PC.

- **The cost of the smaller copy:** about 2.7 ms for one plane of a 5056 x 2960
  camera at "1 pixel in 2", which is about 40 % of the 6.8 ms the whole write
  takes. This is off the GUI thread.
- **Time on the GUI thread per frame for a 5056 x 2960 frame:** thinning to
  1 pixel in 2 took about 18 ms; to 1 pixel in 4 about 1.8 ms; to 1 pixel in 8
  about 0.6 ms. At four frames a second, "1 pixel in 2" is about 7 % of the GUI
  thread. The frame comes turned, which makes the copy slow; copying in the
  camera's own orientation first should be faster and is worth trying.
- **The page's memory over 30 minutes:** not measured. It needs the page work.

## Things found that are not part of this work

- **Binning.** mesoSPIM saves the pixel size of the zoom without the binning, and
  the viewer draws tiles the same way. An acquisition with 2 x 2 binning is
  therefore saved and drawn at half its true size. The plan (7.1) asks to check
  this before relying on it. A preview should follow the same rule, so that it
  coincides with the tiles; it will then be half size with binning too.
- **mesoSPIM does not start on Linux as it is.** It reads `ctypes.windll`, loads
  Windows libraries of devices at import, and asks for the free space of a drive
  letter. For the checks above these were stepped over in the test environment
  only; nothing in the repository was changed for it.
- **A plugin tries to install PyTorch at start** (`NeuralDenoiseProcessor`,
  through `install_and_import`). It failed harmlessly here.

## What to do on the microscope PC first

Demo mode is enough for all of this; no laser has to be on.

1. Pull the branch and run the viewer's tests with the window tests switched on:
   `set MESOSPIM_VIEWER_QT_TESTS=1` and
   `python -m pytest mesoSPIM/test/mesospim_viewer -q --timeout=600`.
2. Run the rehearsal: `python -m mesoSPIM.test.mesospim_viewer.rehearsal`.
   Compare with the two steps that failed in the container.
3. Run `python -m mesoSPIM.test.mesospim_viewer.demo_mode_check <a folder>`. It
   has not been run on Windows yet.
4. By hand, in demo mode: check 18 in `docs/source/volume_viewer.rst` (the box
   and the outlines in 3D, and how smoothly the picture turns with them), and the
   checks for the modes in the same page (press Saved during a run and come back;
   a snap and Live while idle; a time lapse of two time points).
5. Then go on with Package 3. Its gate needs the real microscope: compare the
   Live frame rate with the viewer open and closed.

## A prompt for the next session

```
Continue the work on the mesoSPIM Volume Viewer's Preview mode, on my fork
thomdehoog/mesoSPIM-control, branch claude/loving-dijkstra-pki6sn.

Read these three files in the repository root before doing anything:
PREVIEW_MODE_PLAN.md (the agreed design), PREVIEW_MODE_PROGRESS.md (how far it
has got and what was found), and AGENTS.md (the rules of the repository).

Packages 0, 1 and 2 are done. Package 3 is begun: its store, its keep rule and
a made-up specimen are written and tested, and nothing of it reaches the
operator yet. The progress page lists what is still to do, in order.

This session runs on the microscope PC (Windows). First do the section "What
to do on the microscope PC first" of the progress page, and tell me what you
see before changing any code: the tests, the rehearsal, demo_mode_check.py,
and the checks by hand. Guide me through the checks by hand one at a time and
wait for my answer after each.

Then go on with Package 3, in the order the progress page gives. Finish it
with its tests passing before starting Package 4. Before you build on a
decision listed under "Decisions taken in Package 3 so far", ask me whether I
agree with it.

Do not reopen the decisions in section 13 of the plan. If something in the
plan turns out to be wrong or impossible in the code, stop and tell me
instead of working around it. Do not touch hardware behaviour, and do not
switch a laser on unless I say so.

Commit and push to the branch. Do not open a pull request unless I ask.
Update PREVIEW_MODE_PROGRESS.md at the end of the session.
```
