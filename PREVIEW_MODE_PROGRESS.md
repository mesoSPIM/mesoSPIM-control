# Progress: three modes for the Volume Viewer, with a true Preview

This is the hand-over for `PREVIEW_MODE_PLAN.md`. Read the plan first; this page
says how far the work has got, what was found on the way, and what to do next. A
prompt for starting the next session is at the end.

Written on 2026-12-18, after a session on the microscope PC (Windows 11, RTX 5080,
the benchtop mesoSPIM's computer). The work is on the fork
`thomdehoog/mesoSPIM-control`, branch `claude/loving-dijkstra-pki6sn`, built on
upstream's `release/candidate-py312` at `f9bde59`. No pull request is open.

## Where it stands

| Package | What it is | State |
|---|---|---|
| 0 | Free the word "preview" in the code | Done, pushed |
| 1 | Orientation aids: the box, the tile outlines, the blue outline | Done, pushed |
| 2 | The three modes: the switch, Acquiring and Saved | Done, pushed |
| 3 | Preview, in memory, on the demo camera | **Written, tested, pushed.** Two things are open before it can be merged: the gate on a real microscope, and one measurement (the page's memory, below) |
| 4 | Previews on disk | **Written, tested, pushed** (`13941c4`). Tried in the tests, the rehearsal and demo mode; not with a real camera and stage |
| 5 | The checklist for the microscope | **Written** (`WINDOWS_CHECK.md`, "Preview: the checks on the microscope itself") |

**What is left is testing on the microscope itself**: the fourteen checks of that
section, of which the first, the Live frame rate with the viewer closed and open, is
the gate. The section "Later the same day" below says what was added after the rest
of this page was written; where the two disagree, that section is the newer one.

## Later the same day: Packages 4 and 5, and the memory question

**Package 4.** A preview is saved as it is made, into
`volume_viewer['preview_folder']`, in a folder named by its start time
(`preview.json` and one OME-Zarr store for each laser). **Without a
`preview_folder` no preview is made now**, and the switch says why. The page is
still answered from memory; `Previews` writes changed blocks in a thread of its own
(`mesospim-preview-write`), lets saved blocks go from memory (256 MB stay for each
laser) and reads them back from their files. The panel has a *Previews* list
(choose one, remove an earlier one, change the limit). Over the limit the oldest
is removed, never the one being made or the one looked at. `test_preview_disk.py`
has 24 tests. Choices made here, open to being overruled:

- On disk a store is described once, as an array 65536 blocks long either side of
  zero, so a block keeps its file name. The page is given the smaller, growing
  view as before.
- A laser's folder is named `488.zarr`, not `488 nm.zarr` as in the plan's sketch.
- The limit the operator chose is kept in `settings.json` in the preview folder.
- Removing a preview asks twice (the x turns into "Delete?").
- The frame the camera sees now is not saved, only the kept frames.
- `config/demo_config.py` saves its previews in `D:/tmp/mesoSPIM_previews`.

**Checked:** the whole suite (554 passed, then one panel test updated for the new
box and passing), the PC rehearsal 12 of 12 ("on disk it was written out, found
again, and no file was left open"), and `demo_mode_check.py` against mesoSPIM in
demo mode, which also found the demo camera's Live frame rate the same with the
viewer closed and open (5.00 a second both ways; the demo camera is slow, so this
says little about a real one).

**The memory question: found and fixed.** The two-hour run did not level off: the
page's process went from 212 to 504 MB and mesoSPIM's side from 554 to 805 MB,
both in a straight line, while the preview itself stayed at 271 MB. It was not the
preview: a saved acquisition whose view steps through its depths did the same, and
a picture standing still did not. Two causes, both older than this work:

- **The page never read the answers to what it reports.** It tells Python where
  its view is with every move (`post` in `main.js`), and a browser keeps the
  buffers of an unread answer until it tidies its memory. Shown directly: with a
  still picture, four reports a second with the answer left unread made the page's
  process grow by 7.5 MB a minute, and with the answer read it stayed flat. `post`
  reads every answer to its end now. `test_page.py` has a test for it, which fails
  on the page as it was.
- **A thread for every look at the disk.** With Qt's browser loaded, every Python
  thread that starts and ends leaves about 7 KB behind (1200 threads: 8.5 MB; in a
  plain Qt window nothing). The window made one a second. It keeps one thread now
  (`window.py`). An idle viewer went from +1.10 to +0.08 MB a minute.

With both fixes, a preview run of the same kind: the page's process between 199
and 218 MB and mesoSPIM's side between 553 and 556 MB from minute 8 to minute 24,
where they had risen by about 2.5 and 2.2 MB a minute before. The window tests
pass with the change (12 of 12). The acceptance criterion "the page's memory use is
steady over 30 minutes of Preview" can be taken as met in the rehearsal; check 14
of the list for the microscope looks at it once more with a real camera.

**The rehearsal's odd figures for moving** are explained in part: only the very
first movement after the window opens is slow (two frames a second for three
seconds), every later one runs at thirty. The rehearsal now reports the first move
on its own. Why the first one is slow is not known; it was so before this work.

**Still to do, none of it needing the microscope:** a look at Preview by a person,
in demo mode (`python mesoSPIM/mesoSPIM_Control.py -D`, View > Open Volume Viewer,
press Live, move the stage; the specimen is centred where the stage reads zero).

Everything was run on the microscope PC in this session, in demo mode and in the
rehearsals. The real camera, stage and lasers were not used.

## The commits, oldest first

1. `06050ff` The plan.
2. `436ca42` Package 0. The stack being acquired is the "running stack" in the
   code: `running.py`, `RunningStack`, `add_running`, `/running/running-N/`.
3. `1937f8a` A bug fix that was not in the plan. On the map of a run, a finished
   tile fell back to "next" about 15 seconds after its stack was handed over to
   disk.
4. `726b79f` Package 1.
5. `939bbef` Package 2.
6. `2835ba6` The first pieces of Package 3 (the store, the keep rule, the made-up
   specimen), `demo_mode_check.py`, and the first version of this page.
7. `5ae468e` Package 3, first half: the feed, the third mode in the library, the
   engine's `mesospim.changed` message, and the page.
8. The commit that brings this page up to date: the demo camera's specimen, the
   preview rehearsal, the tests, the docs, and what the first try on screen found.

## What was checked on the microscope PC before any change

- **The viewer's tests, with the window tests on:** 503 passed, none failed, none
  skipped.
- **The rehearsal** (`python -m mesoSPIM.test.mesospim_viewer.rehearsal`): 10 of 11.
  - "Panning drew no frames", which failed in the Linux container, passes here. It
    was the virtual screen.
  - "Data from the microscope's own writer" failed here as well. The fault was in
    the rehearsal, not in the viewer: it wrote the writer's stores one folder too
    deep. Fixed; the step passes now.
- **`demo_mode_check.py`**, first run on Windows: every rule of section 4.1 of the
  plan held for Acquiring and Saved. It needed no change to run on Windows.
- **The checks by hand** (check 18 and the mode checks in
  `docs/source/volume_viewer.rst`) were **not done**. The owner asked for the session
  to go on without them. They are still worth doing once, by eye.

## What Package 3 does now

Press Live in mesoSPIM with the Volume Viewer open. The window goes to Preview. The
camera's frame is drawn at the place of the stage with a blue outline, some of the
frames are kept and put where the stage was, and driving around paints a rough
volume. When Live stops the preview stays. A run that starts takes the window to
Acquiring. Section "A preview" of `docs/source/volume_viewer.rst` describes it for
the operator.

Where the pieces are:

- **`mesoSPIM_VolumeViewer.py`, `Feed`.** Holds one `Previews` object, outside the
  window, so a window opened in the middle of Live joins. `on_prepare_live` with
  the state `'live'` begins a preview. `on_live_frame` notes the stage position
  with every frame and hands a thinned frame to the window four times a second.
  `on_position` (`Core.sig_position`) and `on_zoom_in_progress` feed the keep rule.
  `camera_place` reads the place, pixel size, laser, zoom, rotation and zeros from
  mesoSPIM's state. `preview_enabled` reads `volume_viewer['preview']`.
- **`window.py`.** `use_previews`, `begin_preview`, `preview_frame`, `end_preview`:
  each only queues work for the window's own thread. `stage` now also tells the
  library where the camera looks.
- **`watch.py`, `Library`.** The third mode. `_settle_mode` knows "preview" as a
  mode of the microscope: from pressing Live until a run starts. `_put_preview_on`
  shows each laser's two stores with `add_running(kind="preview")`, announces
  changed blocks with `running_changed`, and gives a store that has grown to the
  page under a new name while the earlier one retires. `_preview_aids` draws the
  box around what was explored together with the plan, the plan's tiles as planned,
  and the camera's frame in blue. `_point` has the view follow the camera in x, y
  and z.
- **`server.py`, `viewer.py`.** The route `/api/preview` for the three settings,
  `Viewer.preview` and `Viewer.on_preview`, and the stage position travelling with
  the camera's place.
- **The engine** (`source/src/engine/worker_landed.js`). `mesospim.changed` queues a
  block again and sets `staleFrontendCopy` on it, so the page keeps the copy it
  shows until the new one has arrived. `landed.js` has `changed` and `changedIn`;
  `main.js` handles the event type `changed` and, on `resync`, reads every block of
  the stores named `preview-...` again.
- **The page.** `panel.js`: the Preview box (`previewCard`), the green badge with
  the stage position, the word "now" on the channel of the laser on the camera,
  and the depth slider running over the explored depths. `camera.js`: Fit frames
  the explored box (`setFitBox`), and following goes across the picture as well
  as in depth.
- **The demo camera** (`mesoSPIM_Camera.py`). With
  `camera_parameters['demo_specimen'] = True`, which `config/demo_config.py` now
  sets, Live shows the made-up specimen at the stage position. The simulated image
  at galvo amplitude 0 is untouched, and so are the stripes of a run.
- **The rehearsals.** `python -m mesoSPIM.src.mesospim_viewer.demo --preview`
  (add `--window` for the Qt window) drives a pretend stage through the specimen.
  The PC rehearsal has a twelfth step for it, and `demo_mode_check.py` now expects
  Preview when Live is pressed.
- **Tests.** `test_preview_mode.py` (37 tests): the listening, the mode, the store
  on the picture, the settings, the demo camera, the rehearsal's path, and in the
  page the switch, the box, the badge, Fit, the slider, and that a block written
  again never leaves the picture blank. That last test was checked by breaking
  the mechanism on purpose: it fails then.

## The decisions of Package 3

The first version of this page listed five choices and asked for the owner's
agreement before building on them. The owner then asked for the session to finish
without questions, so **all five were built on without being confirmed**. They
are listed again so that they can still be overruled.

- **The store grows as exploring goes on**, and is given to the page anew under a
  new name when it does. One consequence showed on screen: a store says it is
  larger than what was written into it (room for a frame's width on each side, and
  64 planes of depth), so Fit and the depth slider cannot go by the engine's own
  bounds after all. Both now go by the explored box that Python sends.
- **The frame the camera sees now is a store of its own**, shown whether or not a
  frame is kept.
- **The keep rule.** A frame becomes a candidate when the stage moved by a plane,
  when the time is up, or when another laser is on. It is kept only if the stage
  is read at the same place 0.3 s later, to within half a grid step.
- **A zeroing is noticed** from the difference between `state['position']` and
  `state['position_absolute']`, and believed when two frames in a row show it.
- **A preview in memory stops adding at 2 GB**, and says so on the picture.
  Package 4 replaces this with the disk limit.

Choices made in this session, also open to being overruled:

- **Preview is available whenever `volume_viewer['preview']` is not `False`.** The
  plan also wants it unavailable without a `preview_folder`. That belongs to
  Package 4, where the folder comes in; until then there is nothing to save into.
- **Pressing Live again takes the window back to Preview** even if the operator
  had chosen Saved by hand. Live is "something new" in the sense of section 4.1.
- **In Preview the camera's frame is outlined twice in 3D**: on the floor, as the
  tile the microscope is at, and at its own depth. In 2D that floor outline is the
  blue outline the plan asks for.
- **The demo configuration switches the specimen on.** Anyone using
  `config/demo_config.py` now sees the specimen in Live in place of the stripes.
- **The settings are not remembered** across a restart of mesoSPIM. The plan asks
  that only for the disk limit.

## The measurements the plan asks for

Taken on the microscope PC on 2026-12-18.

- **Time on the GUI thread per frame, for a 5056 x 2960 frame.** Thinning takes
  about 9 ms at "1 pixel in 2", 1.3 ms at "1 pixel in 4" and 0.25 ms at "1 pixel
  in 8". At four frames a second that is 3.5 %, 0.5 % and 0.1 % of the GUI thread.
  Copying in the camera's own orientation first, which the first version of this
  page suggested, was tried and is no faster. It was taken out again.
- **The cost of the smaller copy.** Writing one plane into the store takes 1.7 ms
  at "1 pixel in 2" with the smaller copy and 1.6 ms without, 0.39 ms and 0.33 ms
  at "1 pixel in 4". So it costs 6 to 15 % of a write, and the write is off the
  GUI thread.
- **The page's memory over 30 minutes of the rehearsal, in the real window.** Not
  quite steady, and not explained yet:
  - The preview itself stopped growing after six minutes (271 MB in Python, about
    40 MB of blocks held by the engine, 19 sources). From then to minute 30 the
    page's process went from 221 to 283 MB, about 2.6 MB a minute, and mesoSPIM's
    side of the window from 564 to 618 MB, about 2.2 MB a minute.
  - Python's own code does not grow: two hours of simulated preview with no page
    open stayed at 326 MB throughout.
  - The page's own JavaScript memory does not grow: 12.6 MB after garbage
    collection, minute after minute, in a current Chromium.
  - Reading a block again does not grow it: with the stage at rest and the same
    blocks written again at three times the real rate, the window's page process
    went up and down between 135 and 180 MB for three minutes without a trend.
    With the stage stepping through depths it went between 140 and 190 MB for
    four minutes, with no clear trend either; that run is too short to rule out
    a rise of a few MB a minute.
  - An idle window's Python side grows too, by about 1 MB a minute, so about half
    of that figure is not the preview's.
  - What is left unexplained is the slow rise of the page's process while the
    stage explores. **A run of two hours is needed** to see whether it levels off.
    The scripts used are not in the repository; the rehearsal
    `demo --preview --window --laps 0` and a look at the task manager do the same.

Also seen: the demo camera's specimen takes 130 ms a frame for the 5056 x 2960
demo camera, against 100 ms for the stripes.

## What is still open in Package 3

- **The gate.** One session on a real microscope: the Live frame rate with the
  viewer open and closed. Not done; the owner arranges it.
- **The page's memory**, as above.
- **Nothing was seen by a person.** Every check in this session was made by
  scripts: what the page says, what the engine holds, how many pixels are lit, and
  two pictures of a headless browser. How smooth it feels, and whether the outline
  follows the stage nicely a few times a second, is still to be looked at.
- **The rehearsal's figures for moving** are odd on this PC and were so before
  this work: panning four tiles measured a frame every 450 to 480 ms and turning
  the volume 350 to 450 ms, while panning a hundred tiles measured 33 ms. Worth a
  look by eye before reading anything into it.
- **`resync` for a preview** (a page that fell more than 512 events behind reads
  all blocks again) is written and not tested.
- **Not on a real stage.** The keep rule waits for a stage reading 0.3 s after the
  frame. The demo stage and the pretend stage report at once; a real ASI stage is
  read every 0.25 s. It should work, and has not been tried.

## Things found that are not part of this work

- **Binning.** mesoSPIM saves the pixel size of the zoom without the binning, and
  the viewer draws tiles the same way. A preview follows the same rule, so that it
  coincides with the tiles; with 2 x 2 binning both are drawn at half their true
  size. The docs say so.
- **A time lapse saved as TIFF** is listed as one entry per time point after it has
  ended (`lapse_Time000`, `lapse_Time001`). It was so before this work.
- **Pushing from this PC** hangs unless git's own list of credential helpers is
  emptied first: `git -c credential.helper= -c "credential.helper=!'<gh.exe>' auth
  git-credential" push ...`.

## What to do next

1. Look at Preview by eye, in demo mode: `python mesoSPIM/mesoSPIM_Control.py -D`,
   View > Open Volume Viewer, press Live, move the stage with the arrow buttons.
   The specimen is centred where the stage reads zero.
2. Run the rehearsal `python -m mesoSPIM.src.mesospim_viewer.demo --preview
   --window --laps 0` for two hours and watch the memory of the two processes.
3. The gate on the real microscope.
4. Then Package 4: previews on disk. Its list is in the plan. The memory limit of
   2 GB, `PREVIEW_FULL` in `watch.py` and the note in the docs that a preview is
   kept in memory are the places that change.

## A prompt for the next session

```
Continue the work on the mesoSPIM Volume Viewer's Preview mode, on my fork
thomdehoog/mesoSPIM-control, branch claude/loving-dijkstra-pki6sn.

Read these three files in the repository root before doing anything:
PREVIEW_MODE_PLAN.md (the agreed design), PREVIEW_MODE_PROGRESS.md (how far it
has got and what was found), and AGENTS.md (the rules of the repository).

Packages 0 to 3 are written, tested and pushed. Package 3 has two things open
before it can be merged: the gate on a real microscope (the Live frame rate
with the viewer open and closed), and the page's memory, which rose slowly
over 30 minutes and is not explained. The progress page says what was measured.

First tell me what you see when you run the viewer's tests and the rehearsal.
Then help me with the open points of Package 3, in the order the progress page
gives under "What to do next". Guide me through anything I have to look at by
eye, one step at a time, and wait for my answer after each.

Start Package 4 only when I say so. Before you build on a choice listed under
"The decisions of Package 3", ask me whether I agree with it.

Do not reopen the decisions in section 13 of the plan. If something in the
plan turns out to be wrong or impossible in the code, stop and tell me
instead of working around it. Do not touch hardware behaviour, and do not
switch a laser on unless I say so.

Commit and push to the branch. Do not open a pull request unless I ask.
Update PREVIEW_MODE_PROGRESS.md at the end of the session.
```
