# Progress: three modes for the Volume Viewer, with a true Preview

This is the hand-over for `PREVIEW_MODE_PLAN.md`. Read the plan first; this page
says how far the work has got, what was found on the way, and what to do next. A
prompt for starting the next session is at the end.

Written on 2026-12-19, after a session on the microscope PC (Windows 11, RTX 5080,
the benchtop mesoSPIM's computer). The work is on the fork
`thomdehoog/mesoSPIM-control`, branch `claude/loving-dijkstra-pki6sn`, built on
upstream's `release/candidate-py312` at `f9bde59`. A pull request is open on the
fork, against the fork's `release/candidate-py312`:
https://github.com/thomdehoog/mesoSPIM-control/pull/12. The same branch is
open on the public repository as
https://github.com/mesoSPIM/mesoSPIM-control/pull/124.

## Where it stands

| Package | What it is | State |
|---|---|---|
| 0 | Free the word "preview" in the code | Done |
| 1 | Orientation aids: the box, the tile outlines, the blue outline | Done |
| 2 | The three modes: the switch, Acquiring and Saved | Done |
| 3 | Preview, on the demo camera | Done, except its gate on a real microscope |
| 4 | Previews on disk | Done |
| 5 | The checklist for the microscope | Done |

All of it is pushed. **What is left is testing on the microscope itself**: the
fourteen checks under "Preview: the checks on the microscope itself" in
`mesoSPIM/test/mesospim_viewer/WINDOWS_CHECK.md`. The first of them, the Live frame
rate with the viewer closed and open, is the gate of Package 3.

Everything was run on the microscope PC, in demo mode and in the rehearsals. **The
real camera, stage and lasers were never used, and nobody has looked at Preview
yet**: every check was made by scripts. Two things want a person's eyes before
the microscope session; they are under "What to do next".

## The commits, oldest first

1. `06050ff` The plan.
2. `436ca42` Package 0.
3. `1937f8a` A bug fix that was not in the plan: a finished tile fell back to
   "next" on the map of a run.
4. `726b79f` Package 1.
5. `939bbef` Package 2.
6. `2835ba6` The store, the keep rule and the made-up specimen; `demo_mode_check.py`.
7. `5ae468e` Package 3: the feed, the third mode, `mesospim.changed`, the page.
8. `993a647` Package 3: the demo camera's specimen, the rehearsal, tests, docs.
9. `13941c4` Packages 4 and 5: previews on disk, the list, the limit, the checklist.
10. `b6328d1` One thread looks at the disk (a memory leak, see below).
11. `48f8a1e` The page reads the answers to what it reports (the other leak).
12. The commit that brings this page up to date.

## What it does now

Press Live in mesoSPIM with the Volume Viewer open. The window goes to Preview. The
camera's frame is drawn at the place of the stage with a blue outline, some of the
frames are kept and put where the stage was, and driving around paints a rough
volume, which is saved to disk as it is made. When Live stops the preview stays. A
run that starts takes the window to Acquiring. Earlier previews are listed in the
panel and can be looked at and removed. `docs/source/volume_viewer.rst`, section "A
preview", describes it for the operator, and `docs/source/configuration.rst` the
three entries of the configuration.

**A preview is made only when the configuration names a folder:**

```python
volume_viewer = {
    'preview': True,                           # False: the viewer ignores Live
    'preview_folder': 'D:/mesoSPIM_previews',  # there is no default
    'preview_disk_limit_GB': 200,
}
```

Without `preview_folder`, Preview is dimmed on the switch, and pointing at it says
why. `config/demo_config.py` has the three entries.

Where the pieces are:

- **`mesoSPIM_VolumeViewer.py`.** `Feed` holds one `Previews` object, outside the
  window, so a window opened in the middle of Live joins. `on_prepare_live` with
  the state `'live'` begins a preview; `on_live_frame` notes the stage position
  with every frame and hands a thinned frame to the window four times a second;
  `on_position` and `on_zoom_in_progress` feed the keep rule. `camera_place` reads
  place, pixel size, laser, zoom, rotation and zeros from mesoSPIM's state.
  `preview_settings` reads the configuration. `close_window` closes the previews
  with mesoSPIM.
- **`mesospim_viewer/preview.py`.** `PreviewStore`: one laser's image data, read
  by the page from memory and saved to disk one file for each block. `Preview`:
  one preview, its folder and `preview.json`. `PreviewFolder`: the folder of all
  previews, the limit, removal. `Previews`: the keep rule, the writing thread
  (`mesospim-preview-write`), the list, the limit.
- **`window.py`, `watch.py`.** The third mode in `Library`: `_settle_mode`,
  `_put_preview_on`, `_preview_aids`, `_say_preview`, `set_preview`.
- **`server.py`, `viewer.py`.** The route `/api/preview` (the three settings, the
  limit, choosing and removing a preview), `Viewer.preview`, `Viewer.no_preview`.
- **The engine and the page.** `worker_landed.js`: `mesospim.changed` reads a block
  again while the page keeps the copy it shows. `panel.js`: the Preview box, the
  Previews list, the badge, the word "now". `camera.js`: Fit to the explored box,
  following across the picture.
- **The demo camera** shows a made-up specimen at the stage position with
  `camera_parameters['demo_specimen'] = True`.
- **Rehearsals.** `python -m mesoSPIM.src.mesospim_viewer.demo --preview --window`;
  a step of the PC rehearsal; `demo_mode_check.py`.
- **Tests.** `test_preview.py` (the store and the keep rule), `test_preview_mode.py`
  (the listening, the mode, the page), `test_preview_disk.py` (on disk).

## What was checked, on the final code

- **The PC rehearsal:** 12 of 12. Its preview step: the window went to Preview and
  stayed there when Live stopped, 27 planes were kept in 25 s, 59 blocks were read
  again while on screen and none left the picture blank, and on disk the preview
  was written out, found again, and no file was left open.
- **mesoSPIM in demo mode** (`demo_mode_check.py`): every rule of section 4.1 of
  the plan held, Preview included, and the preview was saved and found again
  after closing as mesoSPIM does. The demo camera's Live frame rate was 4.90 a
  second with the viewer closed and 4.99 with it open. The demo camera is slow, so
  this says little about a real one.
- **The viewer's tests.** With the window tests: 565 passed, 1 failed. Run again
  without them: 556 passed, none failed. The one that failed,
  `test_zooming_in_draws_from_a_finer_copy_without_touching_the_detail`, waits ten
  seconds for the sharpest copy of a volume to load in 3D. It is unsteady on this
  PC: it failed in two of four runs of the whole suite after this work and passed
  in the one run before it; run alone it passed three times out of three, once
  only after a minute. It does not touch Preview. Whether this work made it less
  steady is not settled; it may belong with the slow turning below.
- The test that a rewritten block never blanks the picture, and the test that the
  page reads its answers, were each checked by breaking the mechanism on purpose:
  each fails then.

## Decisions taken without the owner

The owner asked for the session to go on without questions. These are choices
within what the plan leaves open; any of them can still be overruled.

- **The store grows as exploring goes on**, and is given to the page anew under a
  new name when it does. It says it is larger than what was written, so Fit and
  the depth slider go by the explored box that Python sends, not by the engine's
  own bounds.
- **On disk the same store is described once, as one very large array** (65536
  blocks either side of zero), so a block keeps its file name whatever is explored
  later. Only visited blocks exist.
- **The frame the camera sees now is a store of its own**, shown whether or not a
  frame is kept, and not saved.
- **The keep rule.** A frame becomes a candidate when the stage moved by a plane,
  when the time is up, or when another laser is on. It is kept only if the stage
  is read at the same place 0.3 s later, to within half a grid step.
- **A zeroing is noticed** from the difference between `state['position']` and
  `state['position_absolute']`, and believed when two frames in a row show it.
- **Pressing Live again takes the window back to Preview** even if the operator
  had chosen Saved by hand.
- **In 3D the camera's frame is outlined twice**: on the floor, as the tile the
  microscope is at, and at its own depth.
- **A laser's folder is `488.zarr`**, not `488 nm.zarr` as in the plan's sketch.
- **The limit the operator chose is kept in `settings.json`** in the preview
  folder, and then counts whatever the configuration says.
- **Over the limit, the preview the operator is looking at is not removed either**,
  only older ones that are neither made nor looked at.
- **Removing a preview asks twice**: the x turns into "Delete?".
- **Of a store saved to disk, 256 MB stay in memory for each laser.** A preview
  without a folder (the tests, the rehearsal without one) still stops at 2 GB.
- **The demo configuration** switches the specimen on and saves its previews in
  `D:/tmp/mesoSPIM_previews`.
- **The settings of the Preview box are not remembered** across a restart.

## The measurements the plan asks for

Taken on the microscope PC.

- **Time on the GUI thread per frame, for a 5056 x 2960 frame.** Thinning takes
  about 9 ms at "1 pixel in 2", 1.3 ms at "1 pixel in 4" and 0.25 ms at "1 pixel
  in 8": at four frames a second 3.5 %, 0.5 % and 0.1 % of the GUI thread. Copying
  in the camera's own orientation first was tried and is no faster.
- **The cost of the smaller copy.** 6 to 15 % of a write (1.7 ms against 1.6 ms at
  "1 pixel in 2"), and the write is off the GUI thread.
- **The page's memory.** It was not steady, and the reason was older than this
  work. A preview followed for two hours took the page's process from 212 to 504
  MB and mesoSPIM's side from 554 to 805 MB, in a straight line, while the preview
  itself stayed at 271 MB. A saved acquisition whose view steps through its depths
  did the same; a picture standing still did not. Two causes:
  - **The page never read the answers to what it reports.** It tells Python where
    its view is with every move, and a browser keeps the buffers of an unread
    answer until it tidies its memory. With a still picture and four reports a
    second: +7.5 MB a minute with the answers unread, flat with them read. `post`
    in `main.js` reads every answer now.
  - **A thread for every look at the disk.** With Qt's browser loaded, every
    Python thread that starts and ends leaves about 7 KB behind (1200 threads: 8.5
    MB; in a plain Qt window nothing). The window made one a second. It keeps one
    now. An idle viewer went from +1.10 to +0.08 MB a minute.

  With both, 40 minutes of the same preview: the page's process between 199 and
  230 MB, up and down, ending at 212, and mesoSPIM's side between 552 and 557 MB.
  The criterion "steady over 30 minutes of Preview" is met in the rehearsal.

## Found on the way, not part of this work

- **Moving the picture, as scripts measure it.** In the window, the very first
  movement after it opens runs at two frames a second for about three seconds;
  later pans and zooms run at thirty. Turning the volume in 3D measured two frames
  a second every time, also with the window a quarter of the size, one channel
  hidden, or fewer steps, while the engine's own drawing took 4 to 12 ms. So the
  graphics card is not what is slow. These figures come from a script that moves
  the view; whether a hand on the mouse sees the same is **not known**, and the
  cause is not found. It was so before this work. The rehearsal now reports the
  first move on its own.
- **Binning.** mesoSPIM saves the pixel size of the zoom without the binning, and
  the viewer draws tiles the same way. A preview follows the same rule; with 2 x 2
  binning both are drawn at half their true size. The docs say so.
- **A time lapse saved as TIFF** is listed as one entry for each time point after
  it has ended.
- **The rehearsal's step "Data from the microscope's own writer"** failed on every
  computer because the rehearsal wrote the stores one folder too deep. Fixed.
- **Pushing from this PC** hangs unless git's list of credential helpers is
  emptied first: `git -c credential.helper= -c "credential.helper=!'<gh.exe>' auth
  git-credential" push ...`.

## What to do next

1. **Look at Preview, in demo mode.** `python mesoSPIM/mesoSPIM_Control.py -D`,
   View > Open Volume Viewer, press Live, move the stage with the arrow buttons.
   The specimen is centred where the stage reads zero. Does the outline follow the
   stage, does the volume build up in 3D, does anything blink?
2. **Turn a volume with the mouse**, in 3D, of any saved acquisition. If it is as
   slow as the script measured (two frames a second), that is a fault to find
   before anything else; if it is smooth, the figure was the script's.
3. **The microscope**: the fourteen checks in `WINDOWS_CHECK.md`. Put
   `preview_folder` into the microscope's configuration first.
4. Then the pull request on the public repository. The one on the fork (#12)
   holds all packages together; the plan meant one for each package. Decide
   before that whether this page and the plan stay in the repository root.

## A prompt for the next session

```
Continue the work on the mesoSPIM Volume Viewer's Preview mode, on my fork
thomdehoog/mesoSPIM-control, branch claude/loving-dijkstra-pki6sn.

Read these three files in the repository root before doing anything:
PREVIEW_MODE_PLAN.md (the agreed design), PREVIEW_MODE_PROGRESS.md (how far it
has got and what was found), and AGENTS.md (the rules of the repository).

All five packages are written, tested and pushed. What is left is in the
progress page under "What to do next": a look at Preview by eye in demo mode,
turning a volume with the mouse, and then the fourteen checks on the
microscope itself in mesoSPIM/test/mesospim_viewer/WINDOWS_CHECK.md.

First run the viewer's tests and the rehearsal and tell me what you see. Then
guide me through those steps one at a time: tell me exactly what to click and
what I should see, and wait for my answer after each. Write down what I
report.

Before you build on a choice listed under "Decisions taken without the owner",
ask me whether I agree with it. Do not reopen the decisions in section 13 of
the plan. If something turns out to be wrong, show me the evidence and
propose a fix; wait for my answer before you change a file. Do not touch
hardware behaviour, and do not switch a laser on or move the stage yourself:
I do that.

Commit and push to the branch; that updates pull request #12 on the fork. Do
not open a pull request on the public repository unless I ask.
Update PREVIEW_MODE_PROGRESS.md at the end of the session.
```
