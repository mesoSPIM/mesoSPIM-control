User Guide
==========

This guide walks you through the mesoSPIM-control GUI and its core workflows —
from moving a sample to running a fully automated tiled acquisition.

Overview of the interface
--------------------------

.. figure:: ../../docs/screenshots/all-windows-v1.9.0.png
   :alt: mesoSPIM-control main windows
   :width: 100%

   **mesoSPIM-control v1.9** — Main window (left), Camera live view (centre),
   and Acquisition Manager (right).

The application has five main windows:

.. list-table::
   :widths: 25 75
   :header-rows: 1

   * - Window
     - Purpose
   * - **Main window**
     - Stage position read-out, manual motion controls, laser/shutter
       selection, and single-image snap.
   * - **Camera window**
     - Live camera preview with auto-range intensity scaling.
   * - **Acquisition Manager**
     - Build, edit, and run multi-position / multi-channel acquisition lists.
   * - **Tile Overview** (View menu)
     - Opens the Volume Viewer with the map of the acquisition table: the
       tiles planned and their overlap, the camera's field of view (dashed,
       "FOV") and the rows selected in the table (thick outline,
       "selected"). Without PyQtWebEngine, the old Tile Overview window
       opens instead.
   * - **Webcam window**
     - Optional USB webcam feed for sample monitoring (configurable in
       ``ui_options``).

Main window
-----------

.. figure:: ../../docs/screenshots/MainWindow.png
   :alt: mesoSPIM-control Main window
   :width: 60%

   Main window (Movement tab): menu bar, mode tabs, stage controls, position
   read-out, illumination controls, and acquisition/progress controls.

The tabs, from left to right: **Movement**, **ETL**, **Waveforms**,
**Other** (alignment modes, contrast window, snap directory, display subsampling), **Timelapse** (see :doc:`timelapse`), **Scripting**,
**Remote Control** (see :doc:`remote_control/index`) and **AI Assistant**
(see :doc:`ai_assistant/index`). The position read-out, the Controls box and
the Live / Snap / Run / STOP buttons below the tabs stay visible on every tab,
and stretch with the window.

Stage controls
~~~~~~~~~~~~~~

The ``X / Y / Z / F / θ`` buttons move the corresponding axis by the step
size shown in the adjacent spin box.  Button polarity and step-motion delays
are configurable in the :doc:`configuration` file (``flip_XYZFT_button_polarity``,
``button_sleep_ms_xyzft``).

**Soft limits.** The stage limits from the config (``x_min``, ``x_max`` …, see
:doc:`configuration`) are kept for every stage type.  A step that would cross a
limit stops just inside it, with a message in the status bar.  A position
read-out turns **amber** when that axis is within one step of a limit (its
tooltip shows the limits and the physical position), and the arrow pointing at a
limit is greyed out once the axis has reached it.  Acquisition lists with
positions outside the limits do not start.

.. note::

   The **F axis** controls the focus/objective position.  If your setup uses a
   revolving objective turret, set ``enable_f_zero_button: False`` in the
   config to prevent accidental mechanical conflicts.

Shutter and laser selection
~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Use the **shutter drop-down** to choose Left, Right, or Both illumination
  arms.
* Select the active **laser** from the wavelength drop-down.  Only lasers
  listed in ``laserdict`` will appear.

Waveform viewer (Waveforms tab)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Show waveforms** opens a window with the output waveforms of one sweep on a
common time axis (0 to the sweep time, in ms): galvos L/R, ETLs L/R, the active
laser, the camera trigger and, for ASI or mixed stages, the stage trigger.  The
plots share the time axis, so zooming into one zooms all.  While the window is
open it refreshes twice a second, so changes on the Waveforms and ETL tabs show
up right away.  It only displays the current waveforms; nothing is sent to the
hardware.  The arm not selected by the shutter setting is shown flat at its
offset, as it is output.

Channel settings (ETL tab)
~~~~~~~~~~~~~~~~~~~~~~~~~~

The **channel settings file** (formerly *ETL config file*, ``startup['ETL_cfg_file']``)
stores, for every laser line and zoom (magnification), the ETL offsets and
amplitudes and, optionally, the **absolute focus (F) position**.  It is a
semicolon-separated CSV file:

.. code-block:: text

   Objective;Wavelength;Zoom;ETL-Left-Offset;ETL-Left-Amp;ETL-Right-Offset;ETL-Right-Amp;F-Absolute-um
   1x;488 nm;2x;2.31;0.70;2.36;0.65;5012.5
   1x;561 nm;2x;2.29;0.71;2.35;0.64;

* **Choose channel settings file** loads a file.  Old ETL files without the
  ``F-Absolute-um`` column load unchanged; an empty cell means "no F stored".
* **Save channel settings** writes the ETL parameters *and the current F
  position* of the current laser and zoom.  Old files get the F column on the
  first save.
* F is stored in **physical stage coordinates** (not affected by zeroing F),
  so stored positions stay valid after the F axis is zeroed.

**Load F positions** checkbox (default from ``startup['load_f_from_channel_file']``,
off if not set): when ticked, every time the channel settings are loaded
(laser, zoom or file change), the stored F of that channel is checked:

* missing F, F more than **500 µm** away from the current F, or F outside the
  stage limits: a warning is shown and logged, and **F does not move**;
* otherwise a dialog asks *Move focus (F)?* with the current and stored F and
  the distance.  F moves only if you click **Yes** (No is the default).  The
  checks are repeated just before the move; if laser, zoom, file or F changed
  meanwhile, or the microscope started an acquisition, F does not move.
  The same offer (same channel, file, stored and current F) is not asked twice
  in a row; choosing a file or toggling the checkbox asks again.

The demo configs use ``config/etl_parameters/channel-parameters.csv``, which
has F positions for all demo lasers and zooms near the demo start F (5000 µm).

Stored F positions are never used during acquisitions, previews, scripts or
tiling: acquisition rows keep their own F values.  When the checkbox is off,
F values in channel settings files are ignored.


Automated ETL adjustment
~~~~~~~~~~~~~~~~~~~~~~~~

**Utils → Automated ETL adjustment...** (also the **Auto-adjust ETLs...** button in the
**ETL tuning** group) finds the ETL offset and amplitude of both
arms, and the focus (F), for the selected lasers and zooms, from images of the static
beam in the empty immersion chamber.  With ``startup['etl_autoadjust_prompt'] = True``
it is also offered at startup, once the zoom reached its initial position (missing
in the config: ``False``, with a console warning).

Before starting: the immersion chamber must be in place and filled with medium that
scatters the light, and the lasers will be switched on (laser safety).  The sample
stage moves in Y to ``stage_parameters['y_unload_position']``.

For each zoom, then each arm (Left, Right), then each laser:

1. filter set to the selected one (default *Empty*), galvo amplitude 0, ETL
   amplitude 0, laser intensity 20 % (halved while the beam saturates; a bright
   particle that saturates a few pixels of one snap does not count).  The beam
   must then be visible in the image, at the current F, the stored F or within
   ±0.5 and ±1 mm of it.  If it is not, the run stops, nothing is saved, and
   control goes back to the main window with the microscope as it is (Y unloaded,
   galvo parked, laser and filter set).  A window lists what to check: the laser
   is on, the laser shutters are open, the immersion chamber is in the correct
   position (the light sheet in its centre), and the detection is focused near
   the beam (use **Live** and the F buttons on the Movement tab).  When the beam is
   visible, stop Live and press **Repeat ETL optimization** (it starts at the
   current F); **Abort** restores the settings from before the run.  No beam
   visible, no optimization.  The camera window (e.g. **Adjust levels**) stays
   usable during the run;
2. **offset**, at the stored F of the channel (or the current F): the waist
   position (vertex of the FWHM² parabola along the beam, also when it lies
   outside the image, and independent of the focus) is linear in the ETL offset:
   the stored (or current) offset, one 0.25 V away, then the offset that puts the
   waist in the middle by a line fit (2–5 images, range 1–4 V).  If the beam is
   not visible at the start F, it is focused first;
3. **focus**, on the centred waist: smallest beam FWHM within ±2 mm of the start
   F.  FWHM² is a parabola in F, so: the start F and ±250 µm, then the vertex of
   the parabola through the best point and its neighbours, measured, until it
   stops moving; last, a least-squares parabola with two points where FWHM² has
   doubled (6–8 images).  No clear minimum inside the range (or outside the stage
   F limits): abort;
4. **offset and amplitude with the sweep running**: three images, at the offset and
   at ± a known step (the voltage that moves the waist by one beam length, 12–30 %
   of the field of view).  FWHM² grows with the square of the distance between the
   waist and the exposed line, so the differences between the three images give that
   distance along the whole image, with its sign and in ETL volts, whatever the waist
   size, the divergence and the ETL gain.  A line through it is the offset error (in
   the middle) and the amplitude error (its slope): both are corrected at once, and
   2–3 such steps converge.  The first amplitude is the one that sweeps the waist
   across the field of view at the gain found in step 2;
5. **settling**: the steps go on while the best offset still moves.  A liquid lens
   creeps for minutes after its mean drive changed (benchtop, Right arm: 70 µm of
   waist travel in 5 min after a 0.1 V change, a third thicker sheet).  Done when
   the waist drifts less than about 0.3 % of the field of view per minute over
   40 s; after 2 min the last solution is taken and the drift is a warning in the
   report.  Pass: max/min FWHM along the beam ≤ 1.3, measured over at least 80 %
   of the field of view.

The ETL values hold for the camera exposure time, line interval and ETL ramp timing
of the run: the exposed line lags the rolling-shutter front by half the exposure, so
a change from 20 to 10 ms moves the best offset by the amplitude × 5 ms / ramp
time (about 60 µm of waist travel at 5×).  Repeat the adjustment after changing them.

ETL voltages never leave 0–5 V (offset ± amplitude).  Each setting is measured on
the median of 3 snaps with the processor chain bypassed, using the Beam Profile
tool's fit (Gaussian per column bin, outlier rejection), so dust and scatter spots
do not bias it.

Setups without a motorized detection focus: untick **Optimize the focus position
(F)** in the start dialog.  F is then not moved, not optimized and not saved (an F
already stored for the channel stays); focus on the beam by hand, with Live, before
the start.

If any channel fails, the run stops and **nothing is saved**.  The one exception:
when every channel was adjusted and the only failure is a beam less uniform than the
pass limit, the report window has a **Save these values anyway** button.  The values
are still the best for that beam, and better than values set by eye; they are saved
with a warning in the report.  Otherwise the ETL
values, and the F found with the Left arm, are written to the current channel
settings file (other rows unchanged); a Left/Right F difference above 20 µm is
reported as a warning (light sheets not coplanar?).  In both cases Y, filter,
intensity and galvo settings are restored.  After a failed or aborted run F, zoom,
laser, shutter and ETL values are restored as well; after a successful run the
microscope is left on the last adjusted channel with its new ETL values, the Left
arm selected and F at the focus found for it, so the image is in focus.  A report
shows, for the Left arm (left column) and the Right arm (right column), from top to
bottom: the best focus, the ETL offset search, the largest FWHM at each step of the
sweep solve, the settling of the best offset and the waist tracking error along the
image (what is left is the non-linearity of the sweep and its start and end), and the
optimized beam FWHM along its axis (left to right of the image), one line per zoom
and laser, with a table of the results.  **Save as PNG** saves it; **Repeat ETL adjustment** runs it
again, e.g. after fixing the hardware.  **Abort** stops at the next image.

The search ranges, steps and thresholds are constants at the top of
``mesoSPIM/src/utils/etl_autoadjust.py``.  In demo mode, the demo camera shows a
simulated static beam whenever the galvo amplitude is 0, so the whole routine runs
without hardware.


Camera window
-------------

The live view updates continuously when a laser and shutter are open.
Right-click the histogram to set intensity levels; the **Auto** button fits
the display to the current frame.


Acquisition Manager
-------------------

Building an acquisition list
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Each row in the Acquisition Manager table represents one
**acquisition entry** — a combination of position (X, Y, Z, F, θ),
illumination (laser, filter, shutter), and file settings.

Common workflow:

1. Move the sample to the desired start position using the Main window.
2. Select the laser, shutter, filter settings for the acquisition entry.  The live view
   will update to reflect the current settings, so you can preview before
   acquiring.
3. Click **Add Row** to create a new entry in the Acquisition Manager, or use the first entry to overwrite it.
4. Click **Mark ALL** to copy the current stage coordinates and light-sheet settings to the entry.  Alternatively, use the **Mark ..** buttons to mark individual parameters (eg XY position).
5. Click small **M** button next to **Z start / Z end / Z step** values to mark the positions and step for a Z-stack. Small **M** button appears always on the right side of the cell that is being manipulated.
6. Choose the **laser**, **filter**, and **shutter** arm.
7. Enter the **filename** using the **Filename Wizard**.
8. Repeat for additional positions or channels.
9. For a tiled (mosaic) acquisition, use the **Tiling Wizard** to populate the Acquisition Manager.

Grouping rows
~~~~~~~~~~~~~

For lists with many rows, three toggle buttons collapse the table into logical groups so that
related rows can be reviewed and edited together:

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Button
     - Groups rows by
   * - **Group by Laser**
     - Illumination laser (channel).
   * - **Group by Illumination**
     - Illumination side (Left / Right).
   * - **Group Selected**
     - The currently selected rows, regardless of their settings.

Each group is collapsed under a header showing the group key and row count. Editing a value on
the visible row of a group applies that edit to every other row in the group. Click the same
button again to ungroup.

.. raw:: html

   <video controls loop muted playsinline width="100%">
     <source src="AcqManagerGrouping.mp4" type="video/mp4">
     Your browser does not support embedded video.
     <a href="AcqManagerGrouping.gif">View the animation as a GIF instead</a>.
   </video>

*Grouping Acquisition Manager rows by selection, laser, and illumination.*

Acquisition modes
~~~~~~~~~~~~~~~~~

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Mode
     - Description
   * - **Live**
     - Live mode (preview).
   * - **Snap**
     - Single image with current settings.
   * - **Run selected acquisition**
     - Sweeps the sample from *Z start* to *Z end* in *Z step* increments while illuminating with the light-sheet, using the stage coordinates and light-sheet settings from the Acquisition Manager entry.
   * - **Run Run Acquisition list**
     - Takes all stacks defined in the Acquisition Manager sequentially; this can combine multiple XY positions into a mosaic (see the **Tile Overview window** to plan overlap) and loop through multiple channels and illumination settings.
   * - **Time-lapse**
     - Repeats the entire acquisition list at defined time intervals. Configured
       from its own **Timelapse** tab — see :doc:`timelapse` for setup, timing
       model, and progress indicators.

Output file formats
~~~~~~~~~~~~~~~~~~~~

Select the image writer for each acquisition entry in the file-naming
wizard. Writers are part of the mesoSPIM plugin system; see
:doc:`file_formats` for a full comparison (extensions, pyramids,
compression, downstream compatibility) and configuration examples.

Processor chain
~~~~~~~~~~~~~~~~

Image processors modify frames before they are shown in live view and before
the same processed data is written to disk. They are configured from
**Plugins → Processor Chain** — see :doc:`image_processors` for the built-in
processors, the Processor Chain window, and GPU acceleration notes. For
plugin-author details, see :doc:`plugins`.

Plugins and Utils menus
~~~~~~~~~~~~~~~~~~~~~~~~

The Main window menu bar also has:

* **Plugins → Processor Chain** — opens the processor-chain window described
  above.
* **Utils → PSF (beads) analysis from a stack** — launches the
  :doc:`Bead PSF Analysis <psf_analysis>` tool, preloaded with the most
  recently completed acquisition or a chosen TIFF file.
* **Utils → Field curvature / chromatic shift from Z-stacks** — launches the
  :doc:`Field Curvature & Chromatic Shift <field_curvature>` tool for
  measuring field flatness and axial chromatic aberration from z-stacks of a
  Ronchi grating.
* **Utils → Automated ETL adjustment...** — see `Automated ETL adjustment`_ above.
* **View → Open Volume Viewer** — the running acquisition, shown as the camera
  delivers it, and earlier ones from disk; see :doc:`volume_viewer`.
* **Utils → Analyse Beam Profile** — opens the last acquired TIFF stack or a
  chosen/dropped TIFF of a static beam (ETL and galvo not scanning, beam running
  horizontally) and reports the effective illumination NA, the waist FWHM and the
  beam length (range where the FWHM stays below sqrt2 x the waist FWHM). The pixel
  size is camera pixel / magnification, prefilled from the configuration and zoom.
  Drag vertically on the image (or set the row range) to crop to the stripe around
  the beam, keeping some background above and below it. Saturated images are
  flagged. Assumes a Gaussian beam with the detection focused on it; waist and
  length include the detection blur, so they are upper bounds. Standalone:
  ``python mesoSPIM/src/utils/beam_profile_gui_qt.py``.

Running an acquisition
~~~~~~~~~~~~~~~~~~~~~~

Click **Run Acquisition List** in the Main Window to start.  Progress is shown
in the status bar and log.  To stop mid-acquisition click **Stop**.

Script window
-------------

The script window exposes the full mesoSPIM Python API.  Scripts run in the
same process and can read/write the instrument state, move stages, snap
images, and iterate over acquisition lists.

A selection of example scripts is in ``mesoSPIM/scripts/``.


Logging and troubleshooting
----------------------------

* All session output is logged to a timestamped file in ``mesoSPIM/log/``,
  e.g. ``20241210-154845.log``.
* Set ``logging_level = 'DEBUG'`` in your config for ultra-verbose output.
* For live status, watch the terminal where you launched the software.

Further resources
-----------------

* `ZMB Dozuki guides <https://zmb.dozuki.com/c/Lightsheet_microscopy#Section_MesoSPIM>`_
  — start-up, setup, and acquisition walkthroughs.
* `mesoSPIM YouTube channel <https://www.youtube.com/c/mesoSPIM>`_
* `image.sc user forum <https://forum.image.sc/tag/mesospim>`_
