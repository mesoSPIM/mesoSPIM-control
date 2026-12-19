Volume Viewer
=============

The Volume Viewer is one window for looking at data: the acquisition that is
running, shown as the camera delivers it, and datasets that are already on
disk. It is in the **View** menu.

**View → Open Volume Viewer** opens the window, or brings it to the front. It
watches the folder the acquisition list saves into. The newest acquisition in
that folder is shown, and when an acquisition starts it is shown in its place
and grows on screen plane by plane.

When you press **Run Acquisition List** or **Run Selected Acquisition** while
the window is not open, mesoSPIM asks whether to open the Volume Viewer for
the acquisition that is about to start. The acquisition starts whatever you
answer. Nothing is asked when the window is open already, and an acquisition
started by a time lapse, a script or the remote control does not ask.

A dataset that is already on disk is opened from the window itself: the
**Open…** button at the top of its panel asks for it and shows it beside
whatever is there, and so does dropping a folder from the file manager onto
the window. You can pick:

* one acquisition, the ``<Sample>.ome.zarr`` folder holding its tiles, to see
  all the tiles together;
* one tile, a ``Mag…_Tile…_Sh…_Rot….ome.zarr`` store, to see it on its own;
* a data folder holding several acquisitions: every one is listed, and the
  newest is shown.

The window is a neuroglancer page driven from Python, the ``mesospim_viewer``
package in ``mesoSPIM/src/mesospim_viewer/``.

.. figure:: ../screenshots/VolumeViewer-3D.png
   :alt: Volume Viewer, 3D view of four tiles in two channels
   :width: 100%

   The **3D** view: a maximum projection of four tiles (2 × 2) acquired at 5x
   in two channels, 561 nm and 488 nm.
   The panel on the right lists the acquisition with the map of its tiles, the
   settings of the 3D view, and the two channels with their contrast.

The three modes
---------------

The window is always in one of three modes. A row of three buttons at the top
of the panel says which one, and lets you choose another.

.. list-table::
   :header-rows: 1
   :widths: 18 34 48

   * - Mode
     - The microscope
     - The window shows
   * - **Preview**
     - Live is on, or was on last
     - What the camera sees now, at the place of the stage, and what it saw
       earlier while you drove the stage: a rough picture in three dimensions
       of where you have been, so that you can decide where to acquire.
   * - **Acquiring**
     - A run is in progress
     - The run in progress, and nothing else.
   * - **Saved**
     - Nothing yet, or a run has ended
     - Everything on disk: the runs that are over and the datasets you opened.

The window chooses the mode by itself. It opens in Saved. When you press
**Live** in mesoSPIM it goes to Preview, and it stays there after Live has
stopped. It goes to Acquiring when a run starts, and back to Saved, showing
that run, when the run ends or is stopped. A time lapse is one run: the window
stays in Acquiring between its time points. A snap and the alignment modes do
not change the mode.

You can also choose a mode by hand. Saved can be chosen at any time, Acquiring
whenever a run is going on, and Preview whenever no run is going on. A mode
that cannot be chosen is dimmed. The mode you chose stays until the microscope
starts something new or finishes a run. While you look at Saved during a run,
the run is still followed, so it is complete when you go back to Acquiring.
The same holds for a preview. A small green dot on the switch marks the mode
the microscope itself is in, so you can see at a glance what it is doing.

Changing the mode does not move the picture: the view stays where you put it.
Only a new run or a new preview fits the view again.

A preview
---------

In Live the camera streams and nothing is saved. You drive the stage to find
the specimen and to decide where to acquire. While the Volume Viewer is open,
it keeps some of the frames that go by and puts each at the place the stage
was at, in the coordinates the tiles of an acquisition use. Driving around so
paints a rough picture of where you have been. A preview is for finding your
way. It is not for measuring, and not for comparing brightness.

* **Each press of Live begins a new, empty preview.** When Live stops, the
  preview stays on screen until Live is pressed again. Turning the sample, or
  zeroing a stage axis, also begins a new one: after either, the same x, y and
  z no longer mean the same place in the specimen.
* **The frame the camera sees now is always shown**, with a blue outline, at
  the place the stage is at.
* **A frame is kept** when the stage has moved by "Keep a plane every" in any
  direction since the last kept frame, which adds a plane. It is also kept when
  "Keep a frame every" has passed, which renews the frame at the place you
  are at, so that a change of laser power or exposure shows up.
* **Only frames taken at rest are kept.** mesoSPIM reads the stage position a
  few times a second, so a frame taken during a move would be put in the wrong
  place. Such frames are passed over. If you drive faster than the settings
  can follow, the preview has gaps, and they are shown as gaps.
* **Each laser is a channel of its own**, with its own colour. Within one
  laser the newest frame writes over what was there. The left and the right
  light sheet are not told apart.
* **The tiles of the acquisition table are drawn as outlines**, so that you
  see where you are about to acquire. No acquired data is drawn in Preview.
* A change of zoom keeps the places. Frames taken while the zoom changes are
  passed over, because mesoSPIM moves the focus away and back meanwhile.

The settings are in the *Preview* box of the panel:

.. list-table::
   :header-rows: 1
   :widths: 28 22 50

   * - Setting
     - Starts at
     - Applies
   * - Keep a frame every
     - 1 s
     - At once.
   * - Detail
     - 1 pixel in 4
     - From the next preview. One pixel of the camera in 2, 4 or 8 is kept
       along each side of the frame.
   * - Keep a plane every
     - 10 µm
     - From the next preview.

"Detail" and "Keep a plane every" decide the grid of a preview, which cannot
change once the preview exists. That is why they apply from the next one.

**Previews are saved by themselves.** There is no save button. A preview is
written to disk as it is made, into the folder the configuration names
(``preview_folder``), in a folder of its own that is named by the time it
began:

.. code-block:: text

   D:/mesoSPIM_previews/
     settings.json               the disk limit you chose in the panel
     2026-12-17_14-20-05/        one preview
       preview.json              zoom, detail, plane distance, lasers, what was explored
       488.zarr/                 one OME-Zarr store for each laser
       561.zarr/

Earlier previews stay on disk, also when mesoSPIM is closed and started again.
The *Previews* box of the panel lists them, the newest on top, each with the
time it began, its lasers and its size on disk. The one being made, or made
last, is marked **Now**. A click on an entry shows that preview; one is shown
at a time. An earlier preview has a × that removes it from disk. Because that
cannot be undone, the × asks once more: press it, and press **Delete?** within
a few seconds.

**One limit covers all previews together.** It starts at what the
configuration says (``preview_disk_limit_GB``, 200 GB if it says nothing).
Below the list the panel shows how much the previews take against it, and
**Change** sets another limit, which is remembered. When the previews go over
the limit, the oldest one is removed. The preview that is being made is never
removed, and neither is the one you are looking at. If the preview being made
reaches the limit alone, it keeps no more frames and says so on the picture.
The camera's current frame is still shown.

If the folder is missing and cannot be made, or cannot be written, Preview
still shows the camera's current frame, keeps nothing, and says why on the
picture.

Each laser's store is an ordinary OME-Zarr store (zarr version 2, 16-bit,
uncompressed, in two sizes), so other programs can open it. It is described as
one very large array, far larger than the stage can travel, of which only the
blocks that were visited exist as files. So a block keeps its file name
whatever is explored later. The frame the camera sees now is not saved, only
the frames that were kept.

When mesoSPIM is closed, what is still in memory is written, within five
seconds, and no file is left open.

The viewer does not slow Live down. With every frame it only notes where the
stage is. Four times a second it takes a thinned-out copy of the frame, which
takes about a millisecond for a 5056 × 2960 camera at "1 pixel in 4", and does
everything else in its own threads. With no Volume Viewer window open, nothing
is done at all.

As for the tiles of an acquisition, a frame is placed by the pixel size of the
zoom, without the camera's binning. With 2 × 2 binning a preview is therefore
drawn at half its true size, exactly as an acquisition is.

A preview is made only when the ``volume_viewer`` section of the configuration
file names a ``preview_folder`` (see :doc:`configuration`). Without one, or
with ``'preview': False``, Preview is dimmed on the switch, pointing at it
says why, and Live is ignored by the viewer.

A running acquisition
---------------------

While the microscope acquires, the stack that is being acquired is drawn from
the camera's frames, the same frames the camera window shows. So the first
plane is on screen as soon as the camera has delivered it, and this works
whatever format the run is saved in. The picture of a running stack is a
thinned-out copy held in memory; once the stack is complete on disk, the tile
on disk takes its place. With an OME-Zarr writer that happens stack by stack.
A run saved as TIFF, raw or HDF5 cannot be read while it is written, so it
stays on screen as the thinned-out copy until the whole run is over, and is
then shown from its files, at full size.

Large acquisitions
------------------

An acquisition of twelve tiles or more, once all its tiles are finished, is
given one small picture of the whole. While you are zoomed out, the viewer
draws that picture in place of the tiles: from far away it shows the same, and
it is one thing to draw where a hundred tiles are a hundred. As you zoom in,
the tiles themselves take over from the point where the small picture would
start to look coarse. You do not have to do anything, and there is nothing to
see of the change but that moving around a large acquisition stays quick.

The small picture is made in memory from each tile's own smaller copies, a
moment after the acquisition is shown. Nothing is written to disk. Where two
tiles overlap it keeps the brighter of the two, as the viewer does when it
draws the tiles. A run that is still being acquired has none: its tiles are
drawn as they are until it is over.

Runs saved as TIFF, raw or HDF5
-------------------------------

A run saved with ``Tiff_Writer``, ``Big_Tiff_Writer``, ``RAW_Writer`` or
``H5_BDV_Writer`` can be opened like any other: with **Open…** (choose *A
file* and pick any one file of the run), by dropping a file on the window, or
from the list, where the runs of the data folder appear beside the OME-Zarr
acquisitions. Nothing is converted and nothing is written to disk.

* The TIFF or raw files of one run are told by their names. The words that
  say which tile, channel, side or angle a file is (``Tile3``, ``Ch488``,
  ``Sh0``, ``Rot0``) are left out, and files that agree in the rest are one
  run. An HDF5 file holds a whole run by itself.
* Where a stack lies and which channel it is comes from what mesoSPIM writes
  beside the data: the ``_meta.txt`` file of a TIFF or raw stack, and the
  ``.xml`` file of an HDF5 file. Keep those files with the data. A TIFF
  without its ``_meta.txt`` still opens, at the origin and with a voxel
  counted as one micrometre; a raw file without it cannot be opened, because
  nothing else says how large a plane is.
* These files have no smaller copies of the picture, which a view of a whole
  acquisition needs. The viewer makes them up as it reads, by taking every
  second voxel, every fourth, and so on. Zoomed in, such a run is as quick as
  any. Zoomed out on many large tiles it is slower than OME-Zarr, most of all
  for HDF5, where whole blocks have to be read to take a few voxels out of
  each. For data you look at often, the OME-Zarr writers remain the better
  choice.
* An HDF5 file can hold smaller copies of its own, if the writer is told to
  make them: ``H5_BDV_Writer = {'subsamp': ((1, 1, 1), (1, 4, 4), (4, 16, 16)), ...}``
  in the configuration file (the three numbers are the steps in z, y and x).
  The viewer reads from those copies, so the view from far away is quick, and
  a run of twelve tiles or more gets its overview picture like an OME-Zarr run
  does. Imaris opens only files without such copies, so leave ``subsamp`` as it
  is if you need the file there.
* Maximum projections (``MAX_...``) are not listed.

* The **Follow camera** button at the top left is lit while the view follows
  the acquisition, which means it shows the newest plane. If you step through
  the planes or time points yourself, the view stays where you put it and the
  button reads **Back to camera**; press it to follow again.
* Beside it, a blue badge says **Acquiring**, and which tile and plane the
  microscope is on, such as *tile 2 of 4 · plane 212 of 480*.
* The view zooms out to show every tile as tiles arrive, until you pan or zoom.
  After that the **Fit** button lights up; press it to see everything again.
  Zooming into the tile that is being acquired does not stop the planes from
  coming.
* The contrast of each channel sets itself from what is on screen while the
  run is going on (**Auto** in the channel's row is lit). Moving a channel's
  contrast yourself switches Auto off for that channel; press **Auto** to
  switch it on again.

The viewer does not slow the acquisition down: it takes a small copy of a
frame a few times a second and does everything else in its own threads. It
also keeps off the drive the microscope is writing to. A tile is listed once
when it first appears; a finished tile is not listed again; and the tile being
acquired is checked on disk only every ten seconds, because it is on screen
from the camera's frames until its stack is complete.

What is on screen
-----------------

.. figure:: ../screenshots/VolumeViewer-2D.png
   :alt: Volume Viewer, 2D view of four tiles in two channels
   :width: 100%

   The **2D** view of the same acquisition: one plane of the four tiles, each
   placed by the position saved with it. The scale bar is bottom left, the
   depth (Z) slider along the bottom.

* **2D / 3D** switch, top left of the picture. 3D draws a maximum projection;
  the mouse turns it.
* **Depth (Z) slider** and **time (T) slider** along the bottom, each only
  when there is more than one plane or time point. The Z slider shows the
  depth in micrometres and the plane number. In Preview it runs over the
  depths that were explored and shows the depth of the stage.
* **Fit**, beside the 2D / 3D switch: shows every tile again. It is dimmed
  while the view already shows everything. In Preview it shows everything
  that was explored, together with the planned tiles.
* **Follow camera**, beside Fit, while a run or Live is going on. During a run
  the view follows the newest plane. In Preview it follows the camera itself,
  across the picture as well as in depth. Move the view yourself and the
  button reads **Back to camera**; press it to follow again.
* **A badge** beside them says the mode and where the microscope is: in
  Preview the stage position in micrometres, in Acquiring the tile and the
  plane. Saved has none.
* **Under the pointer**: the position in micrometres and the value of each
  channel, beside the channel's colour, in the top right corner.
* **A box and outlines** in the picture, to show where you are. They turn and
  zoom with the data.

  * A thin box is drawn around everything that is shown. During a run it
    already takes in the tiles that are still to come, so you see how large
    the acquisition will be.
  * Every tile has an outline. In 3D the outlines lie on the floor of the box,
    which is its deepest plane. A saved tile is light grey and the tile being
    acquired is blue. A tile that is still to be acquired is dashed in 2D and
    dim in 3D, because the 3D view cannot draw dashed lines.
  * During a run, in 3D, a second blue outline marks the newest plane at its
    own depth. It moves down through the tile as the planes arrive.

  * In Preview the box is around what was explored together with the tiles of
    the acquisition table. Those tiles are outlined as still to be acquired,
    and the blue outlines mark the frame the camera sees now: on the floor of
    the box, and in 3D also at the depth of the stage.

  An acquisition that you hide with its eye loses its outlines too. Outside
  Preview the acquisition table is not outlined in the picture; its tiles are
  on its map in the panel.
* **Panel** on the right, foldable:

  * Under its title, the switch between the three modes (see above). In
    Saved, the panel's head also has a small **Open…** button, which adds a
    saved acquisition.
  * *Preview*, in Preview only, in the place of the acquisitions: the three
    settings of a preview (see above). Preview lists no acquisition.
  * *Previews*, in Preview only: the preview being made and the earlier ones
    on disk, and below them how much they take on disk against the limit,
    with **Change** (see above).
  * *Acquisitions*. In Acquiring this is the run in progress, marked
    **Acquiring**, with the tile and plane the microscope is on. In Saved it
    is everything on disk: the acquisitions of the watched folder, newest
    first, and the datasets you opened, each marked **Saved**. Every entry is
    a bar with an eye, its name and one line about it. The eye shows or hides it, so several can be
    shown together, side by side where they lie. A click on the bar selects it,
    folds out the map of its positions (one acquisition's at a time; the arrow
    folds it away) and takes the view to all of it. The × takes a saved
    acquisition off the list; its files stay on disk. It shows for the
    acquisition you are on.
  * *The map of the positions*: every tile of the selected acquisition as a
    cell, where it lies on the stage. This works the same for four tiles and
    for four hundred. A dashed frame marks the part of the specimen that is on
    screen. During a run the cells show how far it has got: filled when
    acquired, green while being acquired, dashed while still to come. A click
    on a cell takes the view to that tile. An acquisition that is not shown has
    its map too, a moment after it is listed; a click on one of its cells
    shows it and goes to the tile. Tiles that lie on exactly the same spot
    (the same place acquired at another angle, or lit from the other side) are
    drawn one inside the other, so each can be pointed at and clicked.
  * *Acquisition table*: always at the top of the list, marked **Planned**:
    the tiles of the acquisition table, drawn before anything is acquired and
    redrawn whenever the table changes (rows added or edited, a table
    loaded). It holds no images: it has no eye and cannot be taken off the
    list, and a click on one of its cells only moves the view, never the
    stage. **View > Tile Overview** opens the Volume Viewer with this map
    unfolded; it replaces the old Tile Overview window, which opens only
    where PyQtWebEngine is missing. The tiles lie exactly where the run will
    put them. On it, and on the map of a running acquisition, the camera's
    field of view is a dashed box named **FOV** that follows the stage (twice
    a second, every few seconds during a run), and the tiles of all rows
    selected in the acquisition table have a thick outline and the word
    **selected**. Planned tiles are thin; nothing is told apart by colour
    alone.
  * *The map and the picture answer each other.* Point at a cell, and a box
    is drawn around that tile in the picture. Point at a tile in the picture,
    and its cell lights up, with its name under the map. A click on a tile in
    the picture selects it, and with it its acquisition, so the channels below
    become that acquisition's; the view stays where it is. Dragging still
    moves the picture: only a press and release in one place is a click. A
    click where no tile lies takes the selection off again.
  * *Channels*: the selected acquisition's channels, one row each, with an
    eye, a colour swatch, **Auto**, and the contrast with a thin strip of its
    histogram. A click on the channel's name opens the histogram larger. In
    Preview there is one row for each laser used so far, and the laser that
    is on the camera carries the word **now**.
  * *3D view*, in 3D only, above the channels: the projection (max, blend, min), the detail, the
    gain, where to look from, and whether to draw the plane the Z slider moves.
    **Detail** sets how sharply the volume is drawn for what is on screen, from
    fast to as fine as the screen; beside it, the size of a voxel of the copy of
    the image drawn now. Zooming in draws from finer copies by itself, down to
    the finest the data has, so to look at a detail, zoom in on it. While you
    turn, zoom or pan it, the volume is drawn coarser so that it keeps up, and
    at the detail chosen again as soon as you stop. The volume
    turns about the middle of the stack; while an acquisition runs, **Follow
    camera** in 3D follows its time points.

* The picture is never silently black: with nothing to draw it says what it is
  waiting for, and a thin bar along the top shows while data is still loading.

.. figure:: ../screenshots/VolumeViewer-MountainLionON-1.png
   :alt: Volume Viewer, 3D maximum projection of a mountain lion optic nerve, 15 tiles in two channels at Detail 27 µm
   :width: 100%

   A mountain lion optic nerve in **3D**: 15 tiles at 5x in two channels,
   561 nm and 638 nm, with **Detail** at 27 µm, a coarse copy that is drawn
   quickly.

.. figure:: ../screenshots/VolumeViewer-MountainLionON-2.png
   :alt: Volume Viewer, the same mountain lion optic nerve at Detail 6.8 µm
   :width: 100%

   The same optic nerve, zoomed in, with **Detail** at 6.8 µm: drawn from a
   finer copy, so thin fibres stand out.

.. figure:: ../screenshots/VolumeViewer-MountainLionON-2(colorblind-friendly).png
   :alt: Volume Viewer, the same mountain lion optic nerve with 638 nm in cyan instead of red
   :width: 100%

   The same view, colour-blind friendly: 638 nm is shown in cyan instead of
   red, so it stays apart from the amber 561 nm channel.

.. figure:: ../screenshots/VolumeViewer-MountainLionON-3(colorblind-friendly).png
   :alt: Volume Viewer, the same mountain lion optic nerve turned to another angle
   :width: 100%

   The same optic nerve and colours, turned with the mouse to look at it from
   another angle.
   All four images: sample acquisition and preparation by Marie Darche.

Moving around
~~~~~~~~~~~~~

.. list-table::
   :widths: 40 60

   * - Drag
     - move the picture
   * - Scroll
     - zoom in and out
   * - Shift + scroll, or ``,`` and ``.``
     - step through the planes
   * - ``[`` and ``]``
     - step through the time points
   * - Drag, in 3D
     - turn the specimen (Shift + drag moves it)

The **?** button at the top right of the picture shows this list.

Channels are mixed so that a structure that is lit in two channels shows in
both colours. Tiles are placed by the position their own description gives and
are not stitched: where two tiles overlap, the brighter of the two is seen. For
an OME-Zarr tile that position is the ``translation`` the writer saved (see
:doc:`file_formats`); the viewer changes nothing about it.

Which data it can show
----------------------

From disk the viewer reads OME-Zarr in version 0.4 or 0.5, with the axes
``t, c, z, y, x`` or some of them in that order, as long as ``z, y, x`` are
there. So ``(z, y, x)``, ``(c, z, y, x)`` and ``(t, z, y, x)`` open too. An
axis that is missing simply counts as one step long. OME-Zarr 0.6 is not read
yet; the viewer says so if you pick one.

That covers what the ``MP_OME_Zarr_Writer`` saves (one store per tile and
channel, see :doc:`file_formats`). Older data
from the ``OME_Zarr_Writer``, which has since been removed from mesoSPIM, has
that same layout and opens too.

When a dataset holds one store per tile *and* per channel, the viewer needs to
know which channel each store holds. It reads this from the ``omero`` block
inside the store, never from the file name. Stores without that information
cannot be told apart, so their channels are then shown on top of each other as
one channel.

.. note::

   **For a quick viewer, keep one store per position.** What makes the viewer
   slow is the number of stores, not which axes they have, because every store
   is set up on its own when it is shown. One store per position, with all its
   channels and time points inside it (``t, c, z, y, x``), stays quick even with
   hundreds of positions. A dataset split into one store per channel or per time
   point opens too, but takes longer the more stores it has.

Installing
----------

Nothing extra is needed. The viewer comes with mesoSPIM-control, its page
already built (no Node needed), and the web view for PyQt5 that it draws in,
PyQtWebEngine, is installed together with mesoSPIM-control, both by
``pip install -e .`` and by ``pip install -r requirements-conda-mamba.txt``.

An environment set up before the viewer existed does not have it yet. In
that case, install it into the mesoSPIM Python environment and restart
mesoSPIM, because mesoSPIM loads the web view only at start-up:

.. code-block:: bash

   pip install PyQtWebEngine==5.15.7

If it is missing, the menu entry shows a message saying so, and nothing else
changes.

Testing it
----------

Before the first real acquisition, from a Python prompt in that environment:

.. code-block:: python

   from mesoSPIM.src import mesospim_viewer; import PyQt5.QtWebEngineWidgets   # both must import
   mesospim_viewer.Viewer().page_built                                         # must be True

Then, without the microscope, a rehearsal of a run in the Volume Viewer window:

.. code-block:: bash

   python -m mesoSPIM.src.mesospim_viewer.demo --live --window

It acquires four two-channel tiles with the microscope's own OME-Zarr writer,
frame by frame at a camera's pace, and feeds the window the frames the way
mesoSPIM-control does. What to look for:

1. The window opens in **Saved**, saying *No acquisition yet*. Within a second
   or two it goes to **Acquiring**: the first tile appears and fills in plane
   by plane, **Follow camera** is lit, and the Z slider moves on its own.
2. Each further tile appears beside the others as it starts, and the view
   zooms out to show them all.
3. Drag the Z slider back: the view stays there and the button reads
   **Back to camera**. Press it: the view follows the newest plane again.
4. Hiding a channel with its eye, or changing its colour, stays as it is when
   the next tile starts.
5. 3D shows the tiles as a volume; **Top / Front / Side** turn it.
6. When the last tile is done the window goes back to **Saved**, with the run
   on the picture.
7. A second run of the same command starts ``run_01`` in the same folder: the
   window shows it, in Acquiring. ``run_00`` is listed in Saved.

A preview can be rehearsed the same way:

.. code-block:: bash

   python -m mesoSPIM.src.mesospim_viewer.demo --preview --window

A pretend stage is driven through a made-up specimen, an egg a few millimetres
across that is full of blobs, with Live on. It stops at six places and steps
through the depth at each, first with one laser and then with another. What to
look for:

1. The window goes to **Preview**. The camera's frame appears with a blue
   outline, and the badge above the picture reads the stage position.
2. As the stage steps through the depth, the Z slider follows, and in 3D the
   planes that were kept build up into a volume. Nothing blinks while the
   frame at the place of the camera is renewed.
3. When the stage goes to the next place, the view follows it, and what was
   painted at the place before stays where it was.
4. Drag the picture: the button reads **Back to camera** and the view stays.
   **Fit** shows everything explored so far.
5. On the second lap a second channel appears, in its own colour, and the
   word **now** moves to it.
6. When the stage has finished, Live stops: the preview stays on screen, and
   **Follow camera** goes.
7. The preview is saved in ``testdata/mesospim_previews`` (``--preview-folder``
   names another place). Run the command again: the preview from before is in
   the *Previews* list, and a click on it shows it.

mesoSPIM's demo mode shows the same specimen in Live when the demo
configuration says ``camera_parameters['demo_specimen'] = True``, as
``config/demo_config.py`` does. Press Live and move the stage with the arrow
buttons; the specimen is centred where the stage reads zero. With the galvo
amplitude at 0 the demo camera shows its simulated beam, as before. The demo
configuration saves its previews in ``D:/tmp/mesoSPIM_previews``.

Then with the microscope: select ``MP_OME_Zarr_Writer`` in the
file-naming wizard, open the Volume Viewer, and run a short acquisition list of
two tiles and two lasers. Each stack should fill in as it is acquired. In the
panel, while it runs and after:

1. The window goes to **Acquiring**. The run is the one entry of the list,
   marked **Acquiring**, opened, with the map of its positions. All tiles of the run are on the map from the first stack on:
   the one being acquired is green, the ones still to come are dashed. Point
   at a cell to read its state under the map; with the list going laser by
   laser, a tile with one laser done says *1 of 2 channels*.
2. At the end the window goes to **Saved**. The run is at the top of the list
   there, marked **Saved**; its line says how many positions and which
   channels, and it has a ×.
3. A click on an earlier acquisition selects it: its map folds out, the
   other's folds away, the channels below become its own, and the view goes to
   it. A click on a cell of the map goes to that tile; **Fit** goes back.
   Pointing at a tile in the picture boxes it and lights its cell; a click on
   it selects it without moving the view.
4. During a run, press **Saved** on the switch: the list shows what is on
   disk, the picture stays where it was, and a green dot stays on
   **Acquiring**. Press **Acquiring** again: the run is back, with the planes
   that arrived meanwhile. Before a run, **Acquiring** is dimmed.
5. Press Snap while no run is going on: the window stays in **Saved**. Press
   Live: it goes to **Preview**, and stays there when Live is stopped. Run a
   time lapse of two time points: the window goes to **Acquiring**, stays
   there while it waits for the second, and goes to **Saved** after it.
6. **Open…** adds a saved acquisition; the × takes one off the list
   (its files stay on disk). File > Exit closes the Volume Viewer with mesoSPIM.

Giving the viewer more memory
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The viewer keeps the parts of the image it is drawing on the graphics card,
and the parts it drew a moment ago in the computer's memory. When it runs out
of room it lets go of what it drew longest ago, and has to load that again
when you come back to it. With more room, a large acquisition (above all as a
volume) is drawn in finer detail and comes back faster when you return to a
place.

You do not have to set anything. When the Volume Viewer opens it looks at what
the computer has and takes a modest share:

* **half of the memory of the graphics card it draws on**, and never more than
  4000 MB. A computer can have two graphics cards, a small one built into the
  processor and a large one beside it. The viewer asks its own window which
  of them draws the picture, and only that card counts. The card's share is
  also never more than half of the share of the computer's memory below,
  because what is on the card is counted there as well.
* **an eighth of the computer's memory**, and never more than 8000 MB. The
  camera, the file writer and the rest of mesoSPIM keep the rest.

If the viewer cannot find out what the computer has, or the share would be
smaller than 1000 MB on the graphics card or 2000 MB in memory, it keeps those
two limits, which are safe on any computer. mesoSPIM's log says what it chose,
in lines that begin with ``The Volume Viewer keeps``.

To choose yourself, add this to the configuration file, with numbers that fit
the computer (both are in megabytes; one that is left out is still chosen by
the viewer):

.. code-block:: python

   volume_viewer = {
       'gpu_memory_MB': 4000,      # on the graphics card; keep it well below what the card has
       'system_memory_MB': 8000,   # in the computer's memory; the camera and the writer need room too
   }

The new limits apply the next time the Volume Viewer is opened. If an entry is
not a positive number, mesoSPIM's log says so and the viewer chooses for it.
To go back to the small limits that are safe anywhere, write 1000 and 2000.

Checks that need the microscope PC
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Some things can only be checked on the Windows PC of the microscope: the
window itself (it needs a real screen and graphics card), and what the writer
does when Windows, not Linux, looks after the files. Demo mode
(``python mesoSPIM/mesoSPIM_Control.py -D``) is enough for all of them; no
laser has to be on.

``mesoSPIM/test/mesospim_viewer/WINDOWS_CHECK.md`` is a one-page starting point
for this: what to bring, which checks matter most, and a prompt for an AI
coding assistant on the PC that runs the tests and guides you through the
checks by hand.

First the automatic tests, from the folder that holds ``mesoSPIM``, in the
environment mesoSPIM runs in. They take a few minutes.

.. code-block:: bat

   pip install pytest pytest-timeout playwright
   playwright install chromium
   set MESOSPIM_VIEWER_QT_TESTS=1
   python -m pytest mesoSPIM/test/mesospim_viewer mesoSPIM/test/test_tiff_to_omezarr.py -q --timeout=600

``MESOSPIM_VIEWER_QT_TESTS=1`` switches on the tests that open the real
window. Everything should pass. One test, ``test_realistic.py ... [feed]``,
measures timing and can fail while the PC is busy with something else; run it
again on its own before reading anything into it.

Then the rehearsal. It opens the Volume Viewer window itself, on the PC's own
screen and graphics card, and goes through what an operator would: a saved
acquisition, data from the microscope's writer with and without shards, a run
followed as it is acquired, a time lapse, 2D and 3D, the map, a large acquisition with its
overview, runs saved as TIFF and HDF5, and a preview painted while a pretend
stage is driven in Live. It needs no microscope and does not
start mesoSPIM. A window is on screen while it works; leave it alone for the
few minutes it takes.

.. code-block:: bat

   python -m mesoSPIM.test.mesospim_viewer.rehearsal

Every step is reported as PASS or FAIL with a sentence about what was seen,
and the whole report is also written to ``volume_viewer_rehearsal.txt`` in the
folder you started it from. Send that file along if something fails. Three
parts of the report are worth reading even when everything passes:

* **How it moves on this PC.** The time between two frames while the picture
  is panned, zoomed and turned. About 17 ms is as smooth as a 60 Hz screen can
  show; above 50 ms it feels slow.
* **The large acquisition.** How long a hundred tiles take to appear, and how
  much the engine does for one frame zoomed out and zoomed in. Zoomed out the
  number should be small (about ten): the overview picture stands in for the
  tiles. ``--tiles 300`` tries a larger one.
* **Memory.** What the graphics card and the computer have, and, if there is
  room, a ``volume_viewer`` line for the configuration file.

Then by hand, in demo mode with the Volume Viewer open. The rehearsal has already
covered checks 1, 7, 8, 9 and 10 as far as a script can; do those by hand
only to see for yourself how it feels. The others happen in mesoSPIM's own
windows, or need a real Stop, and a script outside mesoSPIM cannot do them:

1. **Data saved in shards shows up.** Choose ``MP_OME_Zarr_Writer`` with
   ``'ome_version': '0.5'`` and its default ``'shards'``, run two tiles, and
   wait until the run turns **Saved**. The tiles must stay visible, sharp when
   zoomed in. Close the window, open it again and load the run with
   **Open…**: it must appear again. (Sharded data is the default of this
   writer, and the window's browser is an older one than the tests usually
   run in, so it is worth seeing once on the real PC.)
2. **Rows run one at a time.** With ``MP_OME_Zarr_Writer``, make a list
   of two tiles and two lasers, all under one file name. Run the rows one by
   one with *Run selected acquisition*, in any order. The acquisition folder
   should hold four stores, one per tile and laser, and in the viewer each
   tile should show both channels.
3. **Stop in the second channel.** Run a tile with two lasers and press Stop
   halfway through the second stack. In the viewer the second channel should
   end where it was stopped, with nothing after it. Start the same list again
   under a new file name; it should run through.
4. **A very short stack.** Run a stack of two or three planes with
   ``MP_OME_Zarr_Writer``. It must be saved. mesoSPIM's log must not contain
   ``FileNotFoundError`` or ``PermissionError`` from the writer.
5. **A time lapse with the viewer open.** Three time points of two tiles with
   ``MP_OME_Zarr_Writer``. Each time point should appear as a run of its own,
   and the log should again be free of ``PermissionError``.
6. **Closing and resizing.** Make the window larger and smaller while a saved
   run is shown: the picture should stay fitted. Close the window during a
   run: mesoSPIM must stay responsive and the run must go on. Open the viewer
   again afterwards; it should pick the run up.
7. **The map and the picture.** Run a grid of at least three by three tiles.
   From the first stack on, the map in the panel should show all nine cells:
   the one being acquired green, the others dashed, then filled as they are
   done. Afterwards, point at tiles in the picture: a box should follow the
   pointer from tile to tile, and the matching cell should light up. Click a
   tile: its cell turns blue and the view does not move. Click a cell: the
   view goes to that tile. Open a second acquisition beside the first and
   click one of its tiles: the channel rows should become that acquisition's.
8. **How it feels.** Pan, zoom and drag the Z slider through a saved run.
   Movement should follow the mouse without a pause, and tiles should
   sharpen within a moment of stopping. Switch between 2D and 3D a few times:
   from the second time on the volume should be there at once, without a
   black picture in between. Zoom and turn the volume: it is drawn coarser
   while it moves and sharp when it stops, and should never disappear.
9. **A large acquisition.** If you have one with a hundred tiles or more,
   open it during a run of something else. The window goes to **Saved** for
   it, and the tiles should appear a few at a time over some seconds.
   Meanwhile the run must go on being followed (go back to **Acquiring** to
   see it) and mesoSPIM must stay responsive. Watch the acquisition drive's
   activity for a few minutes afterwards: once the tiles are in, the viewer
   should leave the drive alone. An acquisition from an earlier day should be
   there within seconds even from a network drive, because its tiles are
   taken in without listing their folders. Zoomed all the way out, panning
   and the Z slider should feel as quick as for a single tile; zoom in on one
   tile and it should turn sharp, with no moment in between where the picture
   is empty.
10. **A map before the acquisition is shown.** With two acquisitions in the
    list, click the one that is not shown (its eye is crossed out) to fold its
    positions out. After a moment its map should be there. A click on a cell
    should show the acquisition and go to that tile.
11. **The acquisition table and the camera.** Before any acquisition, open
    **View > Tile Overview**. The Volume Viewer should open with
    *Acquisition table* unfolded, its tiles laid out as in a run. Move the
    stage: the dashed **FOV** box should follow within a second. Select two
    rows of different tiles in the Acquisition Manager: both tiles should get
    a thick outline and say *selected*. Add a row: the map should show it.
    Then run the table: the tiles of the run should lie exactly on the
    planned ones.
12. **After a time lapse.** Run a time lapse of two time points, with any
    writer. While it runs, the file names in the acquisition table end in
    ``_Time000``, then ``_Time001``. When it has finished, and also when you
    stop it halfway, the names should be back to what they were before.
13. **The writer process is ended.** Start a long stack with
    ``MP_OME_Zarr_Writer``. In the Windows Task Manager, end the newest ``python``
    process (the writer runs in a process of its own). Within a few seconds
    mesoSPIM's status line should read ``NOT SAVING``, the log should say that
    the writer process ended unexpectedly, and the acquisition should go on to
    the next stack, which is saved as usual. Stop must still work.
14. **The same time point once more.** With ``MP_OME_Zarr_Writer``, run a
    time lapse of one time point of two tiles, wait more than ten minutes, and
    run it again under the same name. In the viewer the tiles should be
    replaced by the new data as it is written, without closing the window.
15. **A run saved as TIFF, and one as HDF5.** Run two tiles in two channels
    with ``Tiff_Writer``. While it runs the picture comes from the camera's
    frames, and the data folder's list shows the run once. A moment after the
    run has ended, zoom in: the picture should now be sharp, because it is read
    from the files. Close the Volume Viewer, open it again, choose **Open…**,
    *A file*, and pick any one of the run's TIFF files: all four stacks should
    appear, as two tiles with two channels. Repeat with ``H5_BDV_Writer``.
16. **Do neighbouring tiles line up?** With real data from the microscope, look
    at the strip two neighbouring tiles share. A structure in it should be in
    the same place in both. If the tiles look mirrored against each other, or
    the mosaic is laid out the wrong way round, write down which writer saved
    the run. An OME-Zarr run is placed by the translation its writer saved: the
    stage position, with x and y turned round where
    ``flip_XYZFT_button_polarity`` flips them, as the Tile View draws the
    tiles. A TIFF run is placed by the stage position as its ``_meta.txt``
    gives it, without that setting, and an HDF5 run as BigStitcher would place
    it. Only real data shows whether each is right.
17. **A folder with a very long name.** mesoSPIM checks before a run whether a
    file path would be too long for Windows (260 characters), and only does so
    on Windows. With ``MP_OME_Zarr_Writer``, an ordinary run of two tiles
    must start and be saved as before. Then choose a folder whose path is about
    220 characters long and start the run again: mesoSPIM must refuse it before
    anything is acquired, with a message that names the folder.
18. **The box and the outlines.** Run a grid of two by two tiles and watch in
    3D. A thin box should surround all four tiles from the first plane on. On
    its floor, the tile being acquired should be outlined in blue, the tiles
    still to come dim, and the finished ones light grey. A second blue outline
    should move down through the tile with the planes. Turn and zoom the
    picture: the box and outlines must move with the data, and the picture
    must stay as smooth as it is without them. Switch to 2D: the same tiles
    are outlined there, the ones still to come with dashed lines. (The
    window's browser is an older one than the tests usually run in, and the
    automatic tests draw 3D without a graphics card, so how it looks and moves
    is worth seeing once on the real PC.)

Checks of Preview on the microscope itself
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Preview puts the camera's frames where the stage is, so its last checks need a
real camera, a real stage and a sample: the Live frame rate with the viewer
closed and open, a preview and an acquisition of the same place lying on top of
each other, a fast move, a change of zoom, two lasers, a rotation, previews
found again after a restart, and the disk limit. They are written out, one step
at a time, in ``mesoSPIM/test/mesospim_viewer/WINDOWS_CHECK.md`` under
"Preview: the checks on the microscope itself".

If something is wrong
---------------------

* **The window stays black and says nothing**: usually WebGL in the Qt web
  view. Set ``QTWEBENGINE_CHROMIUM_FLAGS=--ignore-gpu-blocklist`` in the
  environment before starting, and try ``--disable-gpu-driver-bug-workarounds``
  after that. ``python -m mesoSPIM.src.mesospim_viewer.demo --live`` (without
  ``--window``) shows the same rehearsal in the system browser: if the browser
  draws and Qt does not, it is Qt's GPU path and not the viewer.
* **The picture is there but dark**: press **Auto** in the channel's row.
* **Preview is dimmed on the switch**: point at it, and it says why. Most often
  the configuration file names no ``preview_folder`` in its ``volume_viewer``
  section. During a run Preview cannot be chosen either.
* **Preview shows the camera's frame and keeps nothing**: a message on the
  picture says why. Either the preview folder cannot be written, or the
  previews have reached their limit on disk.
* **The menu entry says PyQtWebEngine is missing** although it is installed:
  it was installed into a different Python environment than the one mesoSPIM
  runs in. ``python -c "import PyQt5.QtWebEngineWidgets"`` from the mesoSPIM
  environment tells.
* **"QtWebEngineWidgets must be imported before a QCoreApplication instance is
  created"**: PyQtWebEngine was installed after mesoSPIM was started, or the
  ``mesoSPIM_VolumeViewer.prepare_qt()`` call at the top of ``mesoSPIM_Control.py``
  was removed. Restart mesoSPIM.
* **A tile fills in only in large steps, or late**: the window is not getting
  the camera's frames and is following the files on disk instead, which arrive
  64 planes at a time. This is the case when the window was started on its own
  (``python -m mesoSPIM.src.mesospim_viewer.window <folder>``) rather than from
  the View menu.
* **A finished run saved as TIFF, raw or HDF5 stays coarse**: the viewer could
  not read its files when the run ended, and went on showing the thinned-out
  copy made from the camera's frames. It tries for a minute and a half. Open
  the run again with **Open…**; if a file cannot be read, the picture says why.
* **All channels look the same in a dataset from disk**: the dataset holds one
  store per channel, and the stores do not say which channel they hold (they
  have no ``omero`` block). The viewer then cannot tell them apart. This is the
  case for data that the ``MP_OME_Zarr_Writer`` (or the older, now removed
  ``OME_Zarr_Writer``) wrote before the channel was saved in each store; data
  written since shows each channel as its own row.
* **The Volume Viewer's own tests**: ``python -m pytest mesoSPIM/test/mesospim_viewer``,
  with Playwright and a Chromium for the picture tests (they skip, saying so,
  without them). Changing the page itself needs Node: see
  ``mesoSPIM/src/mesospim_viewer/README.md``.
