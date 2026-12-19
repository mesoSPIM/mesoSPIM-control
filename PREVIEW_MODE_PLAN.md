# Plan: three modes for the Volume Viewer, with a true Preview

Status: agreed design, ready to implement. Nothing in this plan has been built.

This document is written so that someone with no knowledge of the earlier
discussion can implement it. Read sections 1 to 3 before writing any code.

Contents:

1. Start here
2. Goal
3. Words used in this plan
4. Design: how it behaves
5. Design: how it looks
6. Design: how a preview is stored
7. What the code does today
8. Work packages
9. Acceptance criteria
10. What is settled and what is still unknown
11. Existing tests this work changes
12. Not in this plan
13. Decisions that are closed

---

## 1. Start here

### 1.1 Where the work happens

- The work is done on the owner's fork, `thomdehoog/mesoSPIM-control`.
- The code to build on is **upstream's** branch `release/candidate-py312` of
  `mesoSPIM/mesoSPIM-control`, at or after commit `f9bde59` ("Volume Viewer:
  keep an opened dataset apart from the acquisition table"). That branch holds
  the merged Volume Viewer (upstream pull request 117).
- The fork's `master` holds an older copy of the viewer and must **not** be
  used as the base. Merging upstream into it gives conflicts in ten files.
- The fork's own `release/candidate-py312` is 182 commits behind upstream and
  can be fast-forwarded. If it has been brought up to date, base on it. If not,
  fetch upstream directly:

  ```
  git fetch https://github.com/mesoSPIM/mesoSPIM-control release/candidate-py312
  git checkout -B <your working branch> FETCH_HEAD
  ```

- This plan lives on the fork's branch `claude/loving-dijkstra-pki6sn` as
  `PREVIEW_MODE_PLAN.md`. Copy it onto your working branch as the first commit,
  so the plan travels with the code.
- Open a pull request only when the owner asks for one. Each work package in
  section 8 is meant to become one pull request.

### 1.2 Rules for working in this repository

- Read `AGENTS.md` in the repository root first. In short: small, reversible
  changes; match the style of the file you are in; do not reformat; do not
  change hardware behaviour; keep docs and changelog in step with the code.
- The people who use mesoSPIM are microscopists. Every word the viewer shows,
  and every docstring and docs page, should be plain, complete sentences that
  explain why, in the tone of the existing `docs/source/volume_viewer.rst`.
- Line numbers in this plan were correct at commit `f9bde59`. Check them again
  before relying on one.
- The viewer must never slow, block or break an acquisition or Live. Every hook
  into mesoSPIM returns at once when no viewer window is open, and catches its
  own errors, as `Feed.on_frame` does today.

### 1.3 Building and testing

- **Python tests:** from `mesoSPIM/`, run
  `python -m pytest test/mesospim_viewer -q`. Install the project's
  requirements first (`requirements-conda-mamba.txt`). A bare environment has
  no PyQt5 and no zarr, and most tests cannot run without them.
- **The page:** its source is in `mesoSPIM/src/mesospim_viewer/source/`, and
  the built page in `mesoSPIM/src/mesospim_viewer/build/` is committed. After
  any change to the source:

  ```
  cd mesoSPIM/src/mesospim_viewer/source
  npm ci
  npm run build
  ```

  Then commit `build/` together with the source. `test_build.py` compares the
  committed page with a fresh build and fails if they differ.
- **Page tests** (`test_page.py`, `test_panel.py`, `test_interaction.py`) need
  Playwright and are skipped without it. Run them before handing over a package
  that touches the page.
- **Demo mode:** `python mesoSPIM/mesoSPIM_Control.py -D` starts mesoSPIM
  without hardware. The viewer is under View > Open Volume Viewer.
- **Rehearsal without mesoSPIM:**
  `python -m mesoSPIM.src.mesospim_viewer.demo --live --window`.
- The engine is neuroglancer 2.41.2, pinned and patched by
  `source/scripts/neuroglancer.mjs`. The build stops if a patch no longer finds
  the text it expects.

### 1.4 A picture of the result

A sketch of all three modes exists as a design at
`https://claude.ai/artifact/ReNTp3hmJgC3etTaT3Z7jd` (private to the owner).
Section 5 describes the same thing in words, and is complete without it.

---

## 2. Goal

Today the Volume Viewer shows a stack while it is acquired, and datasets from
disk. It ignores mesoSPIM's Live mode, where the camera streams and nothing is
saved.

This plan adds that case and gives the viewer three named modes:

| Mode | What the microscope is doing | What the viewer shows |
|---|---|---|
| **Preview** | Live is on, or was on last | The camera's current frame at the stage position, and what was explored earlier in this preview |
| **Acquiring** | A run is in progress | The one run in progress (today the viewer calls this "Live") |
| **Saved** | Nothing yet, or a run has ended | Everything on disk: finished runs and opened datasets |

The purpose of Preview is orientation. The operator drives the stage and the
viewer builds a rough 3D picture of where they have been, so they can decide
where to acquire. It is not for measuring and not for comparing brightness.

It also adds three orientation aids to the picture in every mode: a box around
the whole, tile outlines on the floor, and a blue outline for "you are here".

---

## 3. Words used in this plan

| Word | Meaning |
|---|---|
| **Live** | mesoSPIM's own mode and button: the camera streams, nothing is acquired. The viewer never shows this word. |
| **Preview** | The viewer's mode while Live is on, and the dataset the viewer builds from it. |
| **A preview** | One such dataset: everything kept between one start of Live and the next. |
| **Explored** | The data kept in a preview: the frames from earlier, as opposed to the frame the camera sees now. |
| **Run** | One acquisition started from the acquisition table. A time lapse is one run. |
| **The plan** | The tiles of the acquisition table, before they are acquired. |
| **Tile** | One stack at one stage position. |
| **Channel** | In a preview: one laser. The filter is not part of it. |
| **The page** | The neuroglancer web page inside the viewer window. |
| **Chunk** | One block of an image store. The page loads data chunk by chunk. |

---

## 4. Design: how it behaves

### 4.1 Which mode the window is in

| Event | The window goes to |
|---|---|
| The viewer window is opened and nothing is happening | Saved |
| The operator presses Live in mesoSPIM | Preview, with a new, empty preview |
| Live is stopped | Stays in Preview, with the preview on screen |
| A run starts | Acquiring |
| A run finishes or is stopped | Saved, showing that run |
| The window is opened in the middle of Live | Preview, joining at that moment |
| The window is opened in the middle of a run | Acquiring, joining at that moment (as today) |

Rules that go with the table:

- A time lapse is one run. The window stays in Acquiring between time points.
- A snap, the light-sheet alignment mode and the visual mode do not begin a
  preview and do not change the mode.
- The operator can choose Saved by hand at any time, and Preview by hand
  whenever no run is going. A mode chosen by hand stays until the microscope
  starts something new.
- A run that is going on keeps being followed in the background while the
  operator looks at Saved, so that returning to Acquiring shows it complete.
- Preview and Acquiring cannot happen at the same time. The one that is not
  happening is shown as unavailable on the switch.
- Changing mode keeps the view where it is. It does not jump or fit again,
  except when a new preview begins or a new run begins.

### 4.2 What each mode holds

- **Preview** holds previews only, and shows one at a time. The plan is drawn
  as outlines, so the operator sees where they will acquire. No acquired data
  is drawn.
- **Acquiring** holds only the run in progress. An earlier run is not shown
  here. No preview data is drawn.
- **Saved** holds everything on disk: earlier runs and opened datasets, several
  of which can be shown together, as today. Previews are not listed here.

### 4.3 When a preview begins and ends

- Each start of Live begins a new, empty preview.
- Stopping Live leaves the preview on screen. It stays until Live is started
  again.
- A rotation of the sample begins a new preview, and so does zeroing or
  un-zeroing a stage axis. After either, the same x, y, z no longer means the
  same place in the specimen, and mixing the frames would draw a false volume.
  Use the tolerance the Core already uses for rotation (0.1°).
- A preview is made only while the viewer window is open.
- Earlier previews stay on disk, also across a restart of mesoSPIM, until the
  disk limit removes them or the operator removes them.

### 4.4 Where a frame goes

- Each kept frame is placed at the stage position (x, y, z) it was taken at,
  in the coordinates the tiles use. These are the positions the operator sees
  in mesoSPIM (`core.state['position']`), including any zeroing. Use the same
  mapping as tiles, `stack_origin_um` in `mesoSPIM/src/utils/acquisitions.py`,
  so a preview and an acquisition of the same place coincide.
- A change of zoom keeps those coordinates. A zoomed-in frame covers a smaller
  area.
- A preview's grid is fixed in micrometres when it begins, from the pixel size
  at the zoom of that moment and the chosen detail. Frames taken later at
  another zoom or binning are fitted onto that grid.
- Frames taken while the zoom is being changed are passed over, because
  mesoSPIM moves the focus away and back during that time.

### 4.5 When a frame is kept

A frame is kept on either of two triggers:

- **Distance.** The stage has moved at least "Keep a plane every" in any
  direction (x, y or z) since the last kept frame. This adds data.
- **Time.** "Keep a frame every" has passed since the last kept frame. This
  replaces the frame at the current place, so a change of laser power or
  exposure shows up. It never adds data.

Two limits on that:

- A frame taken during a fast move is passed over. mesoSPIM reads the stage
  position only every 0.1 to 0.25 s, so such a frame would be filed in the
  wrong place. Record a time with each frame and each position reading, and
  keep a frame only when the positions read before and after it agree to within
  half a grid step.
- Driving faster than the chosen settings can follow leaves gaps. Gaps are
  shown as gaps. This is accepted: the operator chooses the speed.

### 4.6 What happens where frames overlap

- Within one laser, the newest frame overwrites what was there.
- A different laser is a different channel with its own colour. It never
  overwrites another laser's data. All lasers of the preview are drawn together.
- The left and right light sheets are not told apart. They overwrite each
  other.

### 4.7 Saving and the disk limit

- A preview is written to disk as it is made. There is no save button.
- Previews go into their own folder, set in the configuration file.
- One limit covers all previews together. The default is 200 GB.
  - The default comes from the configuration file.
  - The operator can change it in the side panel. That choice is remembered.
  - Over the limit, the oldest preview is removed.
  - The current preview is never removed. If it alone reaches the limit, it
    stops adding and says so on the picture, in a sentence.
- If the folder is missing or cannot be written, Preview still shows the
  camera's current frame, keeps nothing, and says why in a sentence.

### 4.8 The settings

| Setting | Where | Default | When it applies |
|---|---|---|---|
| Keep a frame every | Side panel | 1 s | At once |
| Keep a plane every | Side panel | 10 µm | From the next preview |
| Detail | Side panel | 1 pixel in 4 (choices: 2, 4, 8) | From the next preview |
| Disk limit | Side panel, default in configuration | 200 GB | At once |
| Preview on or off | Configuration file | On | At start |
| Preview folder | Configuration file | None; must be set | At start |

"Keep a plane every" and "Detail" are fixed while a preview is being made,
because the grid of a store cannot change once it exists.

In the configuration file these go into the existing `volume_viewer` section:

```python
volume_viewer = {
    'preview': True,
    'preview_folder': 'D:/mesoSPIM_previews',
    'preview_disk_limit_GB': 200,
}
```

With `preview` set to `False`, or with no `preview_folder`, the Preview mode is
shown as unavailable and Live is ignored by the viewer, as it is today.

---

## 5. Design: how it looks

The viewer keeps its present look: a dark page, the picture on the left, the
side panel on the right. Keep the text in the panel to labels and values. Do
not add explanatory sentences to it.

### 5.1 The mode switch

At the top of the side panel, under the title "Volume Viewer": one row of three
buttons, **Preview**, **Acquiring**, **Saved**. The selected one is filled
blue. A small green dot sits on the one the microscope is in. Preview or
Acquiring is dimmed when it is not available.

This replaces the header's "Live" switch. "Open…" stays, and is shown in Saved.

### 5.2 Above the picture

Left to right: the 2D / 3D switch, Fit, and then, depending on the mode:

| Mode | Shown |
|---|---|
| Preview | A "Follow camera" button and a green badge: "Preview", then the stage position in micrometres |
| Acquiring | A "Follow camera" button and a blue badge: "Acquiring", then the tile and plane, such as "tile 2 of 4 · plane 212 of 480" |
| Saved | Nothing more |

"Follow camera" takes the place of today's "Live / Back to live" button. In
Acquiring it does what that button does today. In Preview it also follows the
camera in x and y. While it is on, it wins over Fit.

### 5.3 The picture

In every mode, drawn in the same space as the data so that they turn and zoom
with it:

- A thin box around the whole.
  - Preview: around what has been explored so far, together with the plan.
  - Acquiring and Saved: around the whole acquisition.
- Tile outlines on the floor of that box (the lowest depth).

  | Tile | 3D | 2D |
  |---|---|---|
  | Planned | Dim grey | Dashed grey |
  | Being acquired | Blue | Blue |
  | Saved | Light grey | Light grey |

  The engine cannot draw dashed lines in 3D, which is why planned tiles are
  dim there.
- A blue outline around the camera's current frame (Preview) or the newest
  plane (Acquiring). None in Saved.

What the data looks like:

| Mode | In the picture |
|---|---|
| Preview | The camera's current frame, bright, with the blue outline. The explored planes around it. The plan on the floor. |
| Acquiring | The tiles already acquired, read from disk. The tile being acquired, filling plane by plane. The remaining tiles as outlines. |
| Saved | The shown datasets, complete. |

In 2D, Preview shows the slice at the depth of the camera. The Z slider follows
the camera while "Follow camera" is on, and can be dragged to look at other
depths that were explored.

### 5.4 The side panel, by mode

The boxes and their order are today's: Acquisitions, 3D View, Channels. The 3D
View box is shown in 3D only, as today.

**Preview**

1. **Preview** (a box with a green border), in the place of Acquisitions:
   - "Keep a frame every", a slider, with its value ("1 s").
   - A subheading "Next preview", then:
     - "Detail", a choice of three, with its value ("1 pixel in 4").
     - "Keep a plane every", a slider, with its value ("10 µm").
2. **Previews**, a list built like the Acquisitions list:
   - One entry per preview, the newest on top. Each shows its start time and,
     on a second line, its lasers and its size on disk.
   - The current one carries a green badge "Now".
   - Choosing an entry switches to it. Only one is shown at a time, so this
     behaves like a choice of one, not like the eye in the Acquisitions list.
   - An earlier entry has a button to remove it.
   - Below the list: "On disk", the total against the limit ("12 of 200 GB"),
     a thin bar, and a "Change" button for the limit.
3. **3D View**, unchanged.
4. **Channels**: one row per laser used in this preview, built like today's
   channel rows. The one on the camera carries the word "now". A row is added
   the first time a laser is used.

**Acquiring**

1. **Acquisitions**, with exactly one entry: the run in progress.
   - Its badge says "Acquiring" (today: "Live").
   - Its second line shows the tile and plane.
   - Its tile map is folded out, as today.
2. **3D View**, unchanged.
3. **Channels**, unchanged.

**Saved**

1. "Open…", as today.
2. **Acquisitions**: every dataset on disk, as today, with the badge "Saved".
3. **3D View**, unchanged.
4. **Channels**, unchanged.

### 5.5 Wording to change

Every place the page shows "Live" today, all in
`mesoSPIM/src/mesospim_viewer/source/src/panel.js`:

| Line | Today | Becomes |
|---|---|---|
| 125, 126 | The header switch "Live" and its tooltip | Removed; the mode switch takes its place |
| 343 | Badge "Live" | "Acquiring" |
| 1067, 1073 | Button "Live" / "Back to live" | "Follow camera" / "Back to camera" |

`docs/source/volume_viewer.rst` has 17 lines that use "live"; all need the new
words.

---

## 6. Design: how a preview is stored

This section is a starting point for package 3. Numbers marked "start with" are
to be tuned there.

- **Format.** OME-Zarr, written by the viewer itself, whatever format runs are
  saved in. Use the layout the page already reads for the running stack (zarr
  v2, uncompressed, 16-bit, `(t, c, z, y, x)`), unless package 3 finds a reason
  to change.
- **One store per laser**, as the acquisition writer keeps one per channel.
- **Folder layout.**

  ```
  <preview_folder>/
    2026-12-17_14-20-05/        one preview, named by its start time
      preview.json              zoom, detail, plane distance, lasers, bounds
      488 nm.zarr/
      561 nm.zarr/
  ```

- **Grid.** x and y: the pixel size at the starting zoom, times the detail
  (2, 4 or 8). z: "Keep a plane every". Fixed for the life of the preview.
- **Extent.** The array is declared large enough for the range the stage can
  travel, or is widened as exploring goes on. The existing server already
  widens a store's description for time (`Stores.make_room` and `roomy` in
  `server.py`, 260-299); the same idea can serve here. Either way, only chunks
  that were explored exist.
- **Chunks.** Cut in x and y as well as z. One chunk per whole plane, as the
  running stack uses, is not possible at this extent. Start with chunks of
  16 × 128 × 128 voxels (z, y, x).
- **A smaller copy.** At least one coarser level, updated together with each
  chunk that changes, so that a zoomed-out view does not ask for thousands of
  chunks.
- **Explored bounds.** The store keeps the box of what has been written, and
  the viewer sends it to the page. The page uses it for Fit, for the box in the
  picture, and to avoid asking for chunks outside it.
- **Serving.** Chunks are sent to the page from the store object in memory,
  not from the files, so a chunk that is being rewritten is never read half
  written. This matters on Windows, where a file that is open cannot be
  replaced. Recently touched chunks stay in memory; a background thread writes
  them to disk.
- **Where the store lives.** Outside the window, with the object that listens
  to mesoSPIM, so that a window opened in the middle of Live can join it.
- **Closing.** When the window or mesoSPIM closes, what is still in memory is
  written, within a set time (start with 5 s). No file is left open.

---

## 7. What the code does today

Checked against the code at commit `f9bde59`.

### 7.1 mesoSPIM side

- `Feed` in `mesoSPIM/src/mesoSPIM_VolumeViewer.py` listens to
  `Core.sig_prepare_image_series`, `camera_worker.sig_camera_frame`,
  `Core.sig_end_image_series`, `Core.sig_finished` and `Core.sig_run_timepoint`
  (513-519). `Feed.on_frame` returns early for Live frames (531).
- `Feed` is created when the window is first opened (165-171), so it has
  missed any signal sent before that. It already handles a window that joins a
  run late (509-518); use that as the model.
- `sig_prepare_live` and `sig_end_live` are sent by four routines in
  `mesoSPIM/src/mesoSPIM_Core.py`:

  | Routine | Line | `state['state']` |
  |---|---|---|
  | `snap()` | 854 | `'snap'` when set through `set_state` (430); unchanged when `snap()` is called directly |
  | `live()` | 937 | `'live'` (424) |
  | light-sheet alignment mode | 1677 | its own name (457) |
  | visual mode | 1704 | its own name (462) |

  `snap()` is also called directly by the ETL auto-adjust
  (`utils/etl_autoadjust.py`, 1136) and by remote control.
- So "the operator pressed Live" is: `sig_prepare_live` with
  `state['state'] == 'live'`. Read the state at the start. `stop()` sets it to
  `'idle'` (483) before `sig_end_live` is sent (960).
- `sig_finished` is sent after Live and after every snap, as well as after a
  run (860, 961, 1689, 1721). `Feed.on_finished` (579-600) treats it as the end
  of a run today. In a time lapse it is sent after every time point.
- In Live, `sig_camera_frame` is sent for every frame
  (`mesoSPIM_Camera.py`, 274-285). In a run it is sent for every n-th frame
  only (218).
- `core.state['position']` is the position the operator sees, including
  zeroing, not `position_absolute`. `field_of_view` (412-430) and the tiles use
  it.
- The stage position is polled by a timer on the GUI thread, every 100 ms
  (`mesoSPIM_Stages.py`, 63), or 250 ms for ASI and mixed stages. Polling stops
  during a run (`mesoSPIM_Core.py`, 1332) and stays on during Live. Some stage
  classes write the state directly; others send a signal that the Core handles
  once per Live frame. Neither a frame nor a position carries a time.
- Tiles are placed by x, y and the start of z only (`stack_origin_um`,
  `utils/acquisitions.py`, 72-75). Rotation and focus are not part of the
  placement. A Live frame at `z_pos` maps to the same coordinates as an
  acquired plane.
- `field_of_view` and `describe_stack` use the pixel size of the zoom and the
  frame's pixel count (282, 422-428). Check what binning does to the area
  before relying on it.
- `set_zoom` moves the focus away and back (`mesoSPIM_Core.py`, 633-665).
- The camera's frame for display is `core.frame_queue_display[0]`, already
  turned as the camera window shows it.
- The demo camera is `mesoSPIM_DemoCamera` in `mesoSPIM_Camera.py` (380). In
  Live it returns moving stripes, except when the galvo amplitude is 0, where
  it returns a simulated image (`sim_image_from_state`) that the ETL
  auto-adjust depends on (419-427). Its `set_binning` shrinks the frame each
  time it is called (401-404).
- `viewer_settings` (96-126) reads the `volume_viewer` section of the
  configuration.

### 7.2 Viewer side, Python (`mesoSPIM/src/mesospim_viewer/`)

- `live.py`, `PreviewStack`: the running stack in memory. zarr v2, one chunk
  per whole plane (184-185, 246-256), written once (154-158), one resolution
  level, a fixed frame shape (a frame of another shape is dropped, 148-151), at
  most 512 px across and 256 planes (39-40).
- `watch.py`, `Library`: one per window (`window.py`, 85). It keeps one list
  of datasets. A run is the same entry before and after it ends, and the
  hand-over from memory to disk goes on after the run has ended (1158-1172,
  1237-1295).
- `watch.py`, `collecting` (419-438, 542, 765, 1032, 1121, 1385, 1528): the
  flag behind the header's "Live" switch. With it off, a run in progress is
  discarded, not followed in the background.
- `watch.py`, `_offer` (1370): builds the list the page shows. It drops the
  acquisition table when a dataset is opened (1373-1375).
- `watch.py`, `look_at_newest` (1537-1543): names the newest chunk of the
  running stack as `[0, 0, top, c, 0]`.
- `viewer.py`: `add_preview` and `preview_landed` (459-493) show an in-memory
  store and announce its chunks. `stage` (540-548) sends the camera's place as
  x and y only, without z. `collecting` (703-714).
- `server.py`: `/live/<name>/…` is sent from memory with caching off
  (508-515, 580). `/data/…` is sent from files with a check on time and size
  (493, 611). The `/api/` routes are a fixed list (444-470). The event log
  holds 512 events (35).
- `state.py` creates image layers only (369).
- `window.py`: `add_plane` thins a frame on the GUI thread at most 4 times a
  second (196-200), then hands it to the viewer's own thread
  (`mesospim-view-feed`, 231-246). Threads are daemons, joined for 1 s on close
  (115, 321-324).
- `filestack.py`: presents TIFF, raw and HDF5 runs to the page as if they were
  OME-Zarr, for opening after a run. Such a run is drawn from the camera's
  frames while it is acquired.
- The standalone window (no mesoSPIM) knows "acquiring" only from files
  growing, with a delay of 20 s (`watch.py`, 95, 1360-1368).

### 7.3 Viewer side, the page (`mesoSPIM/src/mesospim_viewer/source/`)

- `src/engine/worker_landed.js`: reads a chunk again only if it was missing.
  A chunk that holds data is skipped (127). `readAgain` frees the chunk's
  memory before asking for it again (83-102), so using it on a drawn chunk
  would make the plane go blank for a moment.
- `scripts/neuroglancer.mjs`, 210-320: a patch that keeps the old image on
  screen (`staleFrontendCopy`) until the new one has loaded. It works for a
  whole source, not for one chunk.
- `src/engine/landed.js`: `landedAnywhere` (59-64) re-reads only missing
  chunks.
- `src/main.js`: handles the events from Python (373-376). Changing which
  layers exist resets the view and fits again (319-327).
- `src/layers.js`: `applyLayers` updates sources, contrast and visibility in
  place (253-258) and nothing else.
- `src/camera.js`: `fitCamera` frames the union of all sources (143-203).
  `boxOnScreen` returns nothing in 3D (210-211, 236-238). Following the newest
  plane steps z or t only (442-449).
- `src/tilemap.js`: the tile map in the side panel with a dashed "FOV" box,
  and flat outlines over the picture, which exist in 2D only (281).
- `src/panel.js`: the cards are built once in `mountPanel` (1265-1270). The
  list is redrawn in `draw()` (311-345). Each entry has an eye that posts
  `/api/show`, so several can be shown. `showDefaultAnnotations = false`
  (1343).
- The annotation layer, including axis-aligned boxes, is in the built page.
  The word "dash" does not occur in it.
- A source with one resolution level asks for every chunk in view when zoomed
  out. A missing chunk costs one request and is then remembered as empty for
  the life of the page.

---

## 8. Work packages

Do them in this order. Each is one pull request that leaves the viewer working
and all tests passing. Each package that touches the page rebuilds and commits
`build/`.

### Package 0: free the word "preview" in the code

Purpose: `live.py` and `PreviewStack` are about the running stack. Rename them
so that "preview" can mean the new thing.

- Rename `live.py` to `running.py`, `PreviewStack` to `RunningStack`,
  `add_preview` / `preview_landed` / `retire_preview` / `remove_preview` to the
  matching `running` names, and the `live/` route and `live-N` names likewise.
- They appear in 8 source files and 5 test files, and in the page's source
  (the `live/` address).
- No change in behaviour. No operator-visible wording changes here.

Done when: every existing test passes unchanged except for the new names.

### Package 1: orientation aids

Purpose: the box, the floor outlines and the blue outline, in the picture, for
the modes that exist today.

- Send z and the field size with the camera's place (`Viewer.stage`,
  `field_of_view`).
- Add a path that edits a local annotation layer in the page directly, since
  `applyLayers` ignores annotations. Python sends the boxes and outlines; the
  page keeps one annotation layer up to date without rebuilding layers.
- 3D: the box around the acquisition, the floor outlines (dim for planned), the
  blue outline around the tile being acquired.
- 2D: keep the flat overlay in `tilemap.js`, which can draw dashes.
- First find out, in the running page, how annotation boxes look in 3D and
  whether they update smoothly a few times a second. If they do not, say so
  before building further.

Done when: in the rehearsal, the box and outlines turn and zoom with the data
in 3D, the outline follows the tile being acquired, and nothing changes in the
side panel.

### Package 2: the three modes

Purpose: the switch, the rename the operator sees, and the rules of 4.1 and
4.2 for Acquiring and Saved. Preview is shown on the switch as unavailable.

- `Feed` remembers what kind of activity began: Live, snap, run, time lapse,
  or one of the two special modes. `sig_finished` after a snap or after Live is
  no longer taken for the end of a run. A time lapse is one run.
- The mode is derived from that activity and from the operator's choice. Do
  not split the list of datasets; each mode filters what it shows (the work is
  in `_offer`, 1370, and in the visibility logic, 666-716).
- Remove `collecting`. A run is always followed, whatever mode is on screen.
- The page: the three-way switch, the mode-dependent side panel, the new
  wording (5.5), the badges above the picture (5.2). About 300 to 400 lines of
  JavaScript and CSS, and one route in `server.py` for choosing the mode.
- A mode change keeps the view (see 4.1). Today, changing layers resets it.
- The standalone window offers Saved, and Acquiring when it sees files grow.
- Docs: `docs/source/volume_viewer.rst` (17 lines with "live"; the passages
  about the "Live" switch and "Paused", around 107-110, 150-156, 327-365), and
  `CHANGELOG.md`. The viewer is still unreleased (1.27.0), so the old switch
  can be removed without a deprecation.

Done when: the table in 4.1 holds for Acquiring and Saved in the rehearsal and
in demo mode, including a time lapse, a snap during idle, and choosing Saved
during a run and coming back.

### Package 3: Preview, in memory, on the demo camera

Purpose: prove the hard parts before anything is written to disk.

- **Listening.** `Feed` takes `sig_prepare_live` and `sig_end_live`, with the
  test of 7.1 for "the operator pressed Live". It passes Live frames on with
  the stage position, zoom and laser, each with a time.
- **The store.** A new class, not an extension of `RunningStack`: chunks in
  x, y and z, rewritable, placed by position, with a smaller copy, and with its
  explored bounds (section 6). In this package it is held in memory only.
- **The keep rule** of 4.5, overwrite within a laser (4.6), the fixed grid
  (4.4), a new preview on rotation or zeroing (4.3).
- **Redrawing a changed chunk.** A new message to the engine's worker, say
  `mesospim.changed`, that keeps the old image until the new one has loaded,
  built on the `staleFrontendCopy` patch; and a new event type in `main.js`.
  A page that fell behind reads all chunks of the preview again.
- **Fit and the box** use the explored bounds.
- **The picture** of 5.3 for Preview, and the mode becomes available on the
  switch. The side panel shows the Preview box and the Channels box. The list
  of previews waits for package 4.
- **The demo camera.** A made-up 3D specimen, so that the Live image depends
  on the stage position. Switch it on with an option in the demo
  configuration, and leave the simulated image at galvo amplitude 0 untouched.
- **A rehearsal** in `demo.py` that drives a pretend stage through the
  made-up specimen.
- **Tests** for the store (placement, overwrite, a second laser, bounds, a
  changed zoom), for the keep rule, and for the listening (a snap does not
  begin a preview; the alignment mode does not; `sig_finished` after Live does
  not end a run).

Measure and write down, in the pull request:

- The page's memory over 30 minutes of the rehearsal.
- The cost of keeping the smaller copy up to date.
- The time spent on the GUI thread per frame for a 5056 × 2960 frame at
  "1 pixel in 2".

**Gate.** Before this package is merged, one session on a real microscope
compares the Live frame rate with the viewer open and closed. The owner
arranges that session.

Done when: driving the pretend stage paints the made-up specimen in the right
place in 2D and 3D, without flicker, and the measurements above are recorded.

### Package 4: previews on disk

Purpose: previews that persist, the list, and the limit.

- Writing in the background, serving from memory, and the bounded flush on
  close (section 6).
- The folder layout of section 6, and reading earlier previews back at start.
- The Previews list (5.4): switching to one, removing one.
- The limit of 4.7 and the settings of 4.8, with the three new entries in the
  `volume_viewer` section, described in `docs/source/configuration.rst`.
- The messages of 4.7, each a plain sentence on the picture.

Done when: previews survive a restart, the oldest is removed over the limit,
the current one is never removed, and no file is left open after closing.

### Package 5: checklist for the microscope

Add the Preview checks to `mesoSPIM/test/mesospim_viewer/WINDOWS_CHECK.md`:
frame rate with and without the viewer, a preview and an acquisition of the
same place coinciding, a rotation, a zoom change, two lasers, a fast move, the
disk limit.

---

## 9. Acceptance criteria

- The Live frame rate is the same with the viewer open and closed.
- A preview frame taken at rest lies within one preview voxel of the same
  region when it is acquired.
- The page's memory use is steady over 30 minutes of Preview.
- The disk limit is honoured, and no file is left open when mesoSPIM closes.
- A snap, the alignment mode, the visual mode and the ETL auto-adjust behave
  exactly as before.
- With `preview` set to `False`, the viewer behaves as it does after package 2.
- Every sentence the viewer shows is plain and complete.

---

## 10. What is settled and what is still unknown

Settled by reading the code:

| Question | Answer |
|---|---|
| Can the page redraw a chunk that changed? | Not today. It needs the new message in package 3. Feasible. |
| Which signal means "the operator pressed Live"? | `sig_prepare_live` with `state['state'] == 'live'`. |
| How exact is the stage position for a frame? | Polled every 0.1 to 0.25 s without a time. At 1 mm/s the error is roughly 200 to 400 µm. |
| Can disk work slow the camera? | No. It runs off the GUI thread. |
| Can boxes be drawn in 3D? | Annotation layers are in the built page. No dashed lines. |
| Can one store cover the whole stage range? | Only with chunks in x and y, a smaller copy, and the explored bounds sent to the page. |
| Is a Live frame at the same depth coordinates as an acquired plane? | Yes. |

Still unknown until it runs:

- Whether the page's memory stays steady when chunks are rewritten for a long
  time.
- How costly it is to keep the smaller copy up to date.
- How annotations look in 3D, and whether they update smoothly.
- The cost of thinning the largest camera frames on the GUI thread.

If one of these turns out badly, stop and report it before working around it.

---

## 11. Existing tests this work changes

All in `mesoSPIM/test/mesospim_viewer/`.

| File | Lines | Why |
|---|---|---|
| `test_feed.py` | 145, 578, 606, 925, 940 | Assert the "Live" switch, pausing, and that a run replaces the one before |
| `test_library.py` | 542-556 | The `paused` key |
| `test_panel.py` | 288-305, 426-433, 763 | The "Live" switch and badge |
| `test_page.py` | 569-639 | The "Live" button and badge |
| `test_live.py` | all | Renamed in package 0; line 46 asserts the 512-pixel limit of the running stack |
| `test_volumeviewer.py` | 345-387 | `Feed` |
| `test_build.py` | 77-95 | The committed page must match a fresh build |

---

## 12. Not in this plan

- Showing two previews together, or a preview together with a run.
- Continuing an earlier preview after Live was stopped.
- Preview data at full camera resolution.
- One preview across a rotation, or rotated views.
- Measuring from a preview, exporting one, or making rows of the acquisition
  table from one.
- Previews in the alignment mode or the visual mode.
- Telling the left and right light sheets apart.
- Any change to how acquisitions are written.

---

## 13. Decisions that are closed

These were discussed and decided by the owner. Do not reopen them without a new
reason.

- **The names Preview, Acquiring, Saved.** mesoSPIM also uses "Preview" in the
  acquisition manager ("Preview Selected Row"), and its own button for the
  camera stream is "Live". The owner chose Preview all the same.
- **A three-way switch**, not a drop-down.
- **A channel is the laser only**, not the laser with the filter.
- **The newest frame overwrites** within a laser.
- **Previews are saved by themselves**, with no save button, and the oldest is
  removed over the limit.
- **The 200 GB default.** At "1 pixel in 4" a plane is about 0.5 MB for a
  2048 × 2048 camera and about 1.9 MB for a 5056 × 2960 camera.
- **Each start of Live begins a new preview.** There is no button for it.
- **The plan is drawn in Preview.**
- **The side panel keeps the viewer's present boxes**, and little text.
- **Gaps from fast driving are accepted.**
