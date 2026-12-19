## Unreleased [1.27.0]
### New Features ✨
- Fiji macro `mesoSPIM/src/utils/raw_to_tiff.ijm` converts RAW stacks (one file or a whole folder) into calibrated ImageJ TIFFs, using the `_meta.txt` for frame size, binning, pixel size and z step. Checked on DemoCamera stacks only.
- 💎 **Continuous acquisition mode, 12 FPS full-frame**: `acquisition_hardware['waveform_mode'] = 'continuous'` arms the DAQ once per stack and launches it with a single master trigger (regenerating AO waveform, finite camera and stage pulse trains) instead of arming, triggering and stopping the tasks on every plane. Planes stay orthogonal to Z: the stage still steps on ASI TTL, which this mode requires. The camera and stage pulses are clocked from the AO sample clock, so the light sheet cannot drift against the rolling shutter over a stack; where that clock cannot be routed, time-based pulses matched to the AO's actual rate are used, and the launch is refused if they would drift by more than half a sample. Verified on the cDAQ-ASI benchtop: 2 channels × 1101 planes at 11.95 FPS, no dropped frames. Example config: `config/examples/user/config_benchtop-cDAQ-ASI_user-shardedZARR-12FPS-continuos.py` (cDAQ, verified).
- 💎 **MP OME-Zarr writer keeps up with 12 FPS full-frame with sharded OME-Zarr v0.5 pyramids**: whole shards are now written directly instead of through zarr-python's write path, which ran all writes through one thread and topped out at ~6 FPS. The result is standard Zarr v3 sharding, byte-for-byte the same as zarr-python's own output. Pyramid downsampling is ~1.7x faster (bit-identical) and the hand-off copy into the writer process ~5x faster. Recommended settings (zstd-1, `shards (64,6000,6000)`, `base_chunks (64,1264,1480)`, `target_chunks (64,64,64)`, ~43 files per 1001-plane stack) are in `config/examples/user/config_benchtop-cDAQ-ASI_user-shardedZARR-12FPS.py`. Note that `shards[0]` must equal `base_chunks[0]`: with a shallower chunk, two writer threads fill the same shard concurrently and half of it is lost. Also, `'compression': None` does not disable compression with `ome_version` 0.5: zarr then applies its default zstd.
- BigStitcher XML is now written for OME-Zarr 0.5 as well as 0.4 (`'write_big_stitcher_xml': True`), and records the Zarr version (`zarr.version="ZarrV3"` / `"ZarrV2"`) so BigStitcher opens the container with the matching reader. Verified to open sharded 0.5 data in BigStitcher 3.0.8.
- 💎 **Remote Control tab (TCP and MCP)**: control the running microscope from a script or an MCP client, over a password-protected loopback TCP protocol or an MCP server. One operation runs at a time, every command is checked against the instrument's limits before it reaches Core, and the emergency stop is never blocked. See `docs/source/remote_control/`.
- 💎 **AI Assistant tab (optional)**: a chat window that drives the microscope in plain language through the Remote Control commands, with a cloud model (Gemini, OpenAI, Anthropic or any OpenAI-style server) or a local GGUF model. It can look at camera frames, run scheduled instructions, and asks the operator before large stage moves. The chat is kept in memory only, never saved. Install with `pip install -e ".[ai-assistant]"`. See `docs/source/ai_assistant/`.
- 💎 **TIFF to OME-Zarr converter** (Utils → Convert TIFF stacks to OME-Zarr, or `python mesoSPIM/src/utils/tiff_to_omezarr.py` from the command line): converts one or more TIFF stacks (tiles, channels) into one OME-Zarr container with a pyramid per stack, plus a BigStitcher XML, using the `MP_OME_Zarr_Writer`'s pyramid writer. Defaults: OME-Zarr 0.5 with sharding (64, 6000, 6000), 5 levels, zstd-5. Level-0 chunks are `(64, auto, auto)`: the exact divisor of the plane size closest to 512. Each TIFF keeps its own voxel size, read from OME-XML, the ImageJ/TIFF resolution tags, ScanImage metadata or the mesoSPIM `_meta.txt`; a file with none is refused unless you enter one. Also reads non-mesoSPIM TIFFs: ImageJ hyperstacks and multichannel ScanImage stacks are split per channel, and signed int16 data are clipped at 0 (or shifted by 32768). Tile and channel come from the metadata file or the file name. Optional Z crop (`--z-start`/`--z-end`) keeps each stack's physical position. Image folders get short names when a path would exceed Windows' 260-character limit, which AGAVE cannot read past. See `docs/source/tiff_to_omezarr.rst`.
- 💎 **Soft stage limits for every stage type**: `stage_parameters['<axis>_min'/'_max']` are enforced in `mesoSPIM_Serial` instead of per stage driver (the Galil driver checked only Z and θ on absolute moves). Button steps that would cross a limit stop `limit_guard_um` (new, default 10 µm) inside it instead of being refused three steps early, and fast clicks are checked against where the axis is heading, not the 100 ms-old position. Absolute, acquisition and script moves outside the limits are refused (WARNING in the log). The position read-out turns amber within one step of a limit and the arrow toward a reached limit is greyed out. `utils/stage_limits.py`, tests in `test/test_stage_limits.py`.
- 💎 **Channel settings files with focus (F) positions**: the ETL config file becomes a *channel settings* file that also stores the absolute F position per laser and zoom (new optional column `F-Absolute-um`, physical stage coordinates, so zeroing F does not invalidate it). Old ETL files load unchanged (no F). **Save channel settings** (was "Save current parameters to csv") also writes the current F. Stored F positions are used only when switched on, with the **Load F positions** checkbox on the ETL tab or `startup['load_f_from_channel_file'] = True` (default `False`, documented in the demo configs). The demo configs now use the new demo file `config/etl_parameters/channel-parameters.csv` (demo lasers × zooms, with F positions near the demo start F of 5000 µm) instead of `ETL-parameters.csv`, which stays for existing configs. Then, after a laser, zoom or file change, a move to the stored F is offered in a confirmation dialog (default "No"); F never moves without the user's OK, and never during acquisitions, previews, scripts or tiling. A missing F, an F more than 500 µm from the current F, or one outside the stage limits is flagged in the GUI and log, and F does not move. The checks are repeated right before an approved move. The Remote Control `save_etl_config` command writes F too. See `docs/source/user_guide.rst` (Channel settings). Tested in demo mode, not yet on hardware.
- **Automated ETL adjustment** (Utils menu, **Auto-adjust ETLs** button at the top of the ETL tuning group, or a prompt after startup with `startup['etl_autoadjust_prompt'] = True`; off and a console warning when the key is missing): for the chosen lasers and zooms, with the chamber in place and the sample unloaded (Y), it centres the beam waist with the ETL offset, focuses F, and sets the ETL amplitude for a uniform needle, on both arms, from images of a static beam (Beam Profile fit). Before each channel it checks that the beam is visible (current F, stored F and ±0.5/±1 mm); if not, it stops without saving and hands control back to the main window with the beam set up (Y unloaded, galvo parked), listing what to check (laser, shutters, chamber position, focus); **Repeat ETL optimization** runs it again, **Abort** restores the settings. The report shows, per arm, the focus, ETL offset and ETL amplitude searches and the optimized beam FWHM across the image. `mesoSPIM/test/etl_autoadjust_probe.py` measures accuracy and image counts on the simulated beam with injected noise. Model-based searches, about 15 images per channel and arm. Writes the channel settings file only if every channel passes; restores the microscope state; report with PNG export. `mesoSPIM/src/utils/etl_autoadjust.py`, `etl_autoadjust_gui.py`. Tested on a simulated beam (demo camera, unit tests), not yet on hardware.
- AI Assistant: the focus measure is chosen in Preferences ("Focus metric": Laplacian, or the Auto-Focus DCT-Shannon), or named in a request; Remote Control's `get_frame` takes `focus_metric`. Not yet tested on hardware.
- 💎 **Volume Viewer** (`View → Open Volume Viewer`; a dataset already on disk is opened with the window's **Open…** button): one window that shows the running acquisition plane by plane, from the frames the camera delivers, and datasets from disk beside it. A list of acquisitions (the newest of the data folder is shown; one that starts takes its place), each with a map of its tiles where they lie on the stage (a click on a tile in the map goes there, a click on a tile in the picture selects it), a *Follow camera* button that follows the newest plane, contrast that sets itself while a run is going on, 2D/3D, per-channel colour and contrast, depth and time sliders, and the position and values under the pointer. From disk it reads OME-Zarr 0.4 and 0.5 (`MP_OME_Zarr_Writer`, older data from the removed `OME_Zarr_Writer`, and stores with fewer axes such as `(z, y, x)`); a running stack is shown whatever the format. The viewer is `mesoSPIM/src/mesospim_viewer/`, its page committed already built, and the window needs only PyQtWebEngine, which is now installed with mesoSPIM-control (see `docs/source/volume_viewer.rst`). Without it the menu entry says so. One store per channel is shown as one channel row each when the stores say which channel they hold: `MP_OME_Zarr_Writer` now does, each tile store carries an `omero` block with its one channel (laser line and colour), and so do the stores the TIFF to OME-Zarr converter makes.
- Volume Viewer: pressing **Run Acquisition List** or **Run Selected Acquisition** while its window is not open asks whether to open it for the acquisition that is about to start. The question has a "Don't ask again until mesoSPIM is restarted" checkbox. The viewer was called the Data viewer before.
- `MP_OME_Zarr_Writer`: the `translation` of a tile is its place in the operator's coordinate system. An axis whose buttons are flipped in the configuration (`flip_XYZFT_button_polarity`) is saved with the other sign, x and y as the Tile View draws the tiles. Saved as the stage reports them, the tiles of such a microscope lay mirrored against each other in the Volume Viewer and in any other OME-Zarr reader. Stores written before keep the positions they were saved with.
- Volume Viewer, large acquisitions: an acquisition finished long ago is shown without listing its tiles' folders (two hundred tiles: about 1,200 folder listings where there were 26,800), which matters most on a network drive. An acquisition that is not shown has the map of its positions too. Tiles on exactly the same spot (another angle, the other light sheet) are drawn one inside the other in the map. While the picture is moved no histograms are computed; a blended volume at rest and the opening of many tiles cost the engine a fraction of what they did (`mesospim_viewer/README.md`, "Many tiles").
- Volume Viewer: a rehearsal for the microscope PC, `python -m mesoSPIM.test.mesospim_viewer.rehearsal`. It opens the real Volume Viewer window, goes through eleven steps an operator would (a live run, a time lapse, 2D and 3D, a large acquisition, TIFF and HDF5 runs), reports each as PASS or FAIL, measures how long a frame takes on that PC, and suggests memory settings for its graphics card.
- Volume Viewer, large acquisitions: a finished acquisition of twelve tiles or more is given one small overview picture, made in memory from each tile's smaller copies, which the page draws in place of the tiles while the view is zoomed out. Zoomed in, the tiles themselves are drawn. With 36 tiles in two channels zoomed out, a frame of the flat view takes 11 buffer switches where it took 151, and one of the volume view 8 chunk draws where it took 3456.
- Volume Viewer: runs saved as TIFF, BigTIFF, raw or BigDataViewer HDF5 can be opened in the viewer, with **Open…**, by dropping a file on the window, or from the list of the data folder. Nothing is converted: each stack is shown to the page as an OME-Zarr store that is made up as it is read, placed by its `_meta.txt` (TIFF, raw) or the `.xml` (HDF5). A live run in one of these formats is shown from its files, at full size, once it is over. See `docs/source/volume_viewer.rst`.
- Volume Viewer, time lapses: a tile whose store gains a time point is no longer read again. The page is told from the start that the store has room for more time points, so a new one changes nothing on screen and costs nothing; the tile used to go black for about half a second and all of its picture was loaded again (with nine tiles on screen about 300 MB per time point). A stack that makes a store deeper keeps its picture while the store is read again.
- Volume Viewer: it chooses how much image data to keep at hand from what the computer has, half of the graphics card it draws on (at most 4000 MB) and an eighth of the computer's memory (at most 8000 MB), where it kept 1 GB and 2 GB on every computer. The configuration can set either itself, `volume_viewer = {'gpu_memory_MB': 4000, 'system_memory_MB': 8000}`. See `docs/source/volume_viewer.rst`.
- Volume Viewer: the window has three modes, chosen with a row of three buttons at the top of the panel. **Acquiring** shows the run in progress and nothing else; **Saved** shows everything on disk; **Preview** is on the switch and not available yet. The window goes to Acquiring when a run starts and back to Saved, showing that run, when it ends. A mode can be chosen by hand; a run is followed all the while, whichever mode is on screen, and changing the mode leaves the view where it is. The **Live** switch in the panel's head is gone (it paused the viewer; a run is now always followed). The button above the picture reads **Follow camera** / **Back to camera** (it read Live / Back to live), the badge of a run reads **Acquiring** (it read Live), and a blue badge above the picture says the tile and plane the microscope is on. A snap or Live between the time points of a time lapse no longer ends the run in the viewer, and a time lapse stopped while it waits for its next time point does. Checked against mesoSPIM in demo mode on Linux (`python -m mesoSPIM.test.mesospim_viewer.demo_mode_check <folder>`); not yet tried on a microscope PC.
- Volume Viewer: a box and outlines in the picture show where things are. A thin box surrounds everything shown; during a run it already takes in the tiles that are still to come. Every tile has an outline, in 3D on the floor of the box: light grey for a saved tile, blue for the one being acquired, and dashed (2D) or dim (3D) for one that is still to come. In 3D a second blue outline marks the newest plane at its depth. They turn and zoom with the data and load nothing of the picture again when they change. Built and tested in a current browser without a graphics card; not yet seen in the window on a microscope PC (check 18 in `docs/source/volume_viewer.rst`).
- Volume Viewer: **Preview**, the third mode, is there. Press **Live** with the Volume Viewer open: the window goes to Preview and shows the camera's current frame at the place of the stage, with a blue outline. Some of the frames that go by are kept and put where the stage was, so that driving around paints a rough picture in three dimensions of where you have been. A frame is kept when the stage has moved by "Keep a plane every" (10 µm) or when "Keep a frame every" (1 s) has passed, and only if the stage stood still when it was taken; "Detail" keeps one pixel of the camera in 2, 4 or 8. Each laser is a channel of its own. Each press of Live begins a new preview, and so does turning the sample or zeroing a stage axis; when Live stops the preview stays on screen. The tiles of the acquisition table are drawn as outlines. **Follow camera** follows the camera across the picture and in depth, **Fit** shows what was explored, and a green badge reads the stage position. Previews are saved by themselves, as they are made, into the folder the configuration names: `volume_viewer = {'preview_folder': 'D:/mesoSPIM_previews', 'preview_disk_limit_GB': 200}`. **Without `preview_folder` no preview is made** and Preview is dimmed on the switch; `'preview': False` switches it off. Each preview is a folder named by its start time, with one OME-Zarr store for each laser. The panel lists the previews, also those from earlier sessions; a click shows one, and an earlier one can be removed from disk. One limit covers all of them (200 GB unless the configuration or the operator says otherwise): over it the oldest is removed, never the one being made, which says so on the picture if it fills the limit alone. A folder that cannot be written is said on the picture, and the camera's frame is still shown. The demo camera can show a made-up specimen that depends on the stage position (`camera_parameters['demo_specimen'] = True`, set in `config/demo_config.py`), and `python -m mesoSPIM.src.mesospim_viewer.demo --preview --window` rehearses a preview without mesoSPIM. Tried in demo mode and in the rehearsal on a microscope PC; not yet with a real camera and stage, and the Live frame rate with the viewer open and closed has not been compared yet. See `docs/source/volume_viewer.rst`.
- Volume Viewer: its memory no longer creeps up while it is open. Two causes, both there since the viewer exists, found with a preview running for two hours on a microscope PC (the window's page went from 212 to 504 MB, mesoSPIM itself from 554 to 805 MB). The page told Python where its view is with every move and never read the answer, and a browser keeps the buffers of an unread answer for a long time: about 2.5 MB a minute while a run or a preview was followed, 8 MB a minute while the planes were stepped through. And the window made a new thread for every look at the data folder, once a second; with Qt's browser loaded each thread that ends leaves about 7 KB behind, about a megabyte a minute for mesoSPIM even with the viewer idle. The answers are read now, and one thread does all the looking. With both, 24 minutes of preview left the page at about 205 MB and mesoSPIM at 555 MB throughout.
- Volume Viewer: on the map of a run, a tile that was acquired stays "acquired" while the run goes on. It used to fall back to "next" a little while after its stack was finished.
- Volume Viewer, live runs: files of a stack that the viewer stopped waiting for (a writer that fell behind) are on the picture within a second of landing. They could take ten.
- **Help menu** in the main window, with links to the mesoSPIM website (About), the online documentation, the ZMB Dozuki guides and the mesoSPIM YouTube videos.
- **Utils → Analyse Beam Profile**: effective illumination NA, waist FWHM and beam length from an image of a static beam (last snap, file dialog or drag and drop; magnification input, vertical crop, saturation warning; `python mesoSPIM/src/utils/beam_profile_gui_qt.py`). The text summary also estimates the sign of the spherical aberration, from the profile shape (width at 50 % / width at 13.5 % of the peak) at 1, 1.5 and 2× the measured beam length up- and downstream of the focus, which is the same on both sides without aberration: positive (edge rays focus first; flat top upstream, sharp core with wings downstream, typical of a lens or a reversed achromat) or negative (typical of focusing through a flat window into a higher-index medium). A two-sided fit (each side of the focus fitted alone, waist fixed to the measured minimum) reports the NA of the incoming and the outgoing cone and the *focus spread*: how far apart along the beam the two cones point. It is ~0 without aberration and grows with spherical aberration of either sign, so it measures its size, not its sign (on the benchtop: ~190 µm with the 100 mm collimator achromat reversed, ~40 µm corrected). Set the side the beam enters from in the toolbar (`--beam-from` on the command line, default right). Checked on simulated beams of both signs and on beam images from the benchtop.
- **Other tab → Hold laser ON in Live**: for alignment and laser power measurement, Live keeps the selected laser continuously on at the set intensity instead of pulsing it once per frame (constant laser AO waveform, enable line not toggled per frame). Can be toggled during a running Live; on stop the laser AO is parked at 0 V. Snap, acquisitions and the visual/lightsheet switching modes are unchanged. ⚠ Higher light dose: the sample is lit also between frames.
- **ASLM scan simulator** in the docs (`docs/source/_static/aslm_simulator.html`): browser model of rolling shutter, ETL sweep and galvo timing with mesoSPIM parameter names, timing checks and an optimizer. A teaching/planning aid; its suggested voltages need instrument calibration. Beta; opens from **Utils → ASLM scan simulator** (local copy, or the online docs if the `docs` folder is missing). Default beam measured on a benchtop from bulk-medium fluorescence of a static beam: 561 nm, length 220 µm, waist FWHM 6.0 µm, illumination NA 0.07 (shown against the Gaussian limit, not used by the model). Plots: *Virtual slit vs. light sheet* (which part of the beam the centre line's exposure takes in, against L_beam) and *Z resolution vs.* exposure time, line interval or effective frame rate; the time-vs-line plot is a collapsed timing detail, and the confinement and uniformity plots are gone (their numbers stay in the checks). Series differ by line style, and legends show the same dash patterns. Rarely changed values (sensor line-interval limits, camera pulse, detection NA, sample rate, ETL calibration) are fixed in the model; voltage inputs step by 0.01 V. The galvo check passes only an exact even number of half-periods per exposure (an odd number, e.g. 100 Hz at 5 ms = 1 half-period, gives ±1/n dose stripes and used to pass as "integer"); otherwise it names the even frequency or exposure to set, and Optimize all snaps to an even number (99.9 Hz at 20 ms leaves a ~19 µm band at 75% dose). The "BT Iris 15 standard" scenario takes its timing from `config_BT_STANDARD_ZMB_exp20ms-wf267_hw.py`. **Load mesoSPIM config (.py)** reads a config (a user config together with its `include()`d hardware file) without running it: camera, zoom → magnification, timing and one arm's ETL/galvo/laser settings, then checks them; for a Photometrics camera it takes the line time from `scan_line_delay` (10.26 µs × (n+1)) and ignores `camera_line_interval`, which only Hamamatsu and PCO cameras use (changed line times are exported as `scan_line_delay`), and it says that config ETL voltages are not comparable with the model's. **Optimize for** Balanced, Z resolution (narrower slit), Speed (shortest exposure for a minimum SNR, wider slit) or SNR (exposure for a target SNR), from a bright cell's photon rate per pixel (e⁻/ms, measured at a stated magnification), so the simulated SNR grows with exposure; at fixed laser power the rate scales as 1/M (pixel area (dx/M)² × laser power spread over a galvo sweep that follows the zoom), and choosing a magnification scales the galvo amplitude; Iris 15 line intervals snap to 10.26 µs steps. The first line must start ≥ 3τ into the ETL ramp (τ = ETL response time, 95% settled) instead of the fixed 10% rule, which had no traceable source and was too strict for slow sweeps and too loose for fast ones; Optimize sets the camera delay and sweeptime from it. The light-sheet length is now called L_beam. Plots show values on hover, zoom by dragging a box (double-click resets; the waveform plots zoom together in time), and have their legends above the plot area instead of over the data. The exposure is a shaded band in the waveform plots. An ETL option (on by default) re-fits the ETL amplitude/offset after every parameter change. The goal note shows the camera_line_interval that Optimize all will set. New dose-stripes plot (dose per row and the galvo passes behind it); the stripes check now names the cause, an odd number of galvo half-periods per exposure. Values that differ from the loaded defaults, scenario or config are marked (●, bold, border), with Revert and the changes as config lines. Detection magnification list: 2×, 5×, 7.5×, 10×, 20×, 25× or custom.
- ASLM scan simulator opens in its own window with a built-in browser (PyQtWebEngine, now installed with mesoSPIM-control), not in the system default browser, which on some PCs was Internet Explorer and broke the page. Without PyQtWebEngine it falls back to the default browser. Tested in a standalone window, not yet from the demo GUI.
- ASLM scan simulator: **Load mesoSPIM config** needs only the user config; the hardware file its `include()` names is loaded with it. Automatic in the window opened from **Utils → ASLM scan simulator** (the app runs the file dialog and reads both files); in a plain browser, which cannot open a second file by itself, the page asks once for the config folder (or both files, Ctrl+click). A reversed ETL ramp (rising and falling exchanged, the right arm) is now modelled correctly: the sweep is its falling part (before, the right arm of a config was read as a 3.65 ms ramp and failed every check), and changed values are exported as the arm's own rising/falling keys.
- ETL adjustment: a beam that fails the uniformity check (max/min FWHM > 1.1) no longer stops the run. The other arms, lasers and zooms are still calibrated and shown in the report; the run then reports FAILED with every non-uniform channel and writes nothing. Other failures (no beam, no focus, waist not centred) still stop it at once. Before, a non-uniform Left arm meant the Right arm was never tried.
- Remote control: the emergency `stop` now also ends Live, visual and light-sheet alignment mode (through `Core.stop()`, as `stop_activity` does). Before, it only halted stage movement and marked the operation stopping, so an MCP client that sent `stop` during Live left Live and the laser running (seen on the benchtop: about 2 extra minutes, until `stop_activity`). An acquisition is still only asked to stop by `stop`; `stop_activity` aborts it. The command's hint and `calls.md` say so.
- ETL adjustment: a final **sweep refinement** of offset and amplitude with the ETL ramp running, minimising the largest FWHM across the image (line searches with expanding steps, bracketed, then parabola vertex steps; 4–9 extra images per channel on the simulated rig). The static centring (amplitude 0) is not the best swept offset when the ETL has not settled after the quick offset steps, or when its focus is not linear in the voltage: on the benchtop Right arm it landed at 3.888 V where manual tuning gave 3.826 V at the same amplitude (max/min 2.17 vs ~1.25). The amplitude search's curvature criterion is also fooled by a bump in the profile (it chose 0.370 V where 0.385 V was narrower). The stored setting is the measured one with the smallest largest FWHM, never worse than the step before. The report has a new row with both refinement scans and marks the values before (dotted) and after (dashed) it. Pass limit max/min FWHM 1.1 → **1.3**: 1.1 was not reached even by careful manual tuning at 5× on the benchtop (~1.25–1.5).
- ETL adjustment: offset and amplitude are now **solved from the waist tracking error** with the sweep running, and **followed until the ETL has settled**, instead of the amplitude curvature search and the line-search refinement. Three images (offset, ±δ) give, from the differences of FWHM², the distance between the waist and the exposed line along the whole image, with its sign and in ETL volts, independent of waist size, divergence and ETL gain (`tracking_error()`); a line through it is the offset and the amplitude error, corrected together. On the cDAQ-ASI benchtop (488 nm, 5×, four runs from stale file values 0.3–0.4 V off) it converged in 2–3 steps and gave the same settings within 3 mV of offset and 2 % of amplitude: max/min FWHM 1.15–1.29 (Left 7.2–9.8 µm, Right 9.1–10.9 µm), about 2 min per arm. What is left is the non-linearity of the sweep (tracking error 30–46 µm rms, +100–150 µm at the field edges), which a linear ramp cannot remove. The steps then go on while the best offset moves: after an offset change the Right ETL crept by 70 µm of waist travel in 5 min (Left 12 µm), which thickened the sheet from 10.5 to 13.9 µm; the run waits until the drift is below ~0.3 % of the field per minute (at most 2 min per arm and channel, then a warning). Also: a bright particle that saturates a few pixels of one snap no longer halves the laser intensity (on the bench two of them took it from 33 to 8 % and the first, defocused beam was then not found); a waist far outside the image is located from the linear far-field growth of the FWHM instead of an extrapolated parabola vertex, and the waist travel per volt of the static step is checked against the one seen with the sweep (it was once 5× off, which made the first amplitude 5× too small); the report shows the solve steps, the settling and the remaining tracking error along the image. The ETL values hold for the exposure time, line interval and ETL ramp timing of the run (20 → 10 ms exposure moves the best offset by ~60 µm of waist travel at 5×). Unit tests with a creeping simulated ETL and a reversed ramp; `etl_autoadjust_probe.py`: all starts pass at 0 and 1 % FWHM noise; at 3 % the start that is 550 µm out of focus still fails in the static offset step, as it did before (2 of 3 seeds).
- ETL adjustment: (1) offset and amplitude are fitted for the **smallest largest** tracking error instead of the smallest mean square (`minimax_line()`): the beam is judged by its thickest place, and a sweep that is not linear leaves a curved error. On the benchtop Left arm (488 nm, 5x) the least-squares fit left +105 um at one image edge (9.3 um FWHM against 7.4 um); the new fit is expected to leave about +-58 um (about 8 um, not yet measured). (2) After a successful run the microscope is **left in focus**: last adjusted channel, Left arm selected, F at the focus found, instead of the F from before the run. (3) A run that failed only because a beam is less uniform than the pass limit can be saved with **Save these values anyway** in the report window.
- ETL adjustment: the **focus (F)** is found by **image sharpness**, the DCT Shannon entropy of the beam rows (as the Optimizer's AUTO Focus, Royer et al. 2016), maximised by Gaussian-peak steps, then the peak of a cubic smoothing spline through all points (smoothness by generalized cross-validation; at least 5 points, 5–10 images), instead of the smallest beam FWHM. On the simulated rig (40 searches, random starts) the spline is 3.2 µm rms off the true focus, a Gaussian fit 5.3 µm; the report draws the spline through the measured points. A peak sharper than the point spacing (a neighbour of the sharpest point below 70 % of it) gets midpoints next to it, down to 20 µm spacing and at most 4 more images: at 5x on the benchtop the sharpness fell from 1.0 to 0.41 and 0.36 one 100 µm step away, so the peak was only known to about ±50 µm. **Final focus fine-tune**: as the last step, with the ETL sweep running at the solved offset and amplitude, F is set for the narrowest light sheet (median FWHM along the image; defocus adds in quadrature, so the vertex of a parabola through FWHM², steps of half the coarse step, 4–8 images), and used only when the beam width changes by ≥ 10 % over the measured F (at low zoom it hardly does, and the sharpness F stays). The report shows it on the focus panel (squares, dash-dot, right axis). **Particles**: the sharpness is the median over the 3 middle of 8 segments along the beam (each with the frequency cutoff of the full ROI height), so a particle in one segment drops out. On the benchtop (5x, 488 nm, Left arm in water, 2026-12-16) a particle at the image edge made the start image, 150–200 µm out of focus, the sharpest; the run kept that F, and the swept sheet was 39–42 µm wide (12 µm at the focus). A sharpness curve with no clear peak no longer stops the run: the fine-tune then searches up to 10 steps out. The focus panel shows all channels of an arm on one F axis (relative to the first channel's best F) and marks each channel's best F with a circle in its colour (black edge). (1) The second and later lasers on an arm start the ETL offset step from the offset the last laser found on that arm and zoom, not from the file: on the benchtop (water, 5x) the file's 561 nm Right offset was from another medium (3.73 V; the waist was at 2.77 V), the faint, spread-out beam was seen only 1 mm out of focus, and the offset search ran to the 4 V limit. (2) The offset search also gets that laser's waist travel per volt: the probe goes towards the middle, and a fitted line of the other sign or more than 3× off is replaced by it. (3) When a channel fails, the channels adjusted before it can be saved (**Save the adjusted channels** in the report); the others keep their stored values. Before, all of them were discarded. The focus search reaches the 5 points the spline needs also when both half-step points lie next to points the vertex steps already measured (then the middle of the widest gap between neighbouring points), and the Gaussian fallback returns its curve, so the focus panel always draws the line the best F came from. The focus search adapts its metric: once the static beam's narrowest FWHM changes 1.3x over the focus points (and is below 5 % of the field of view), it searches on the narrowest beam (1/FWHM²) instead of the image sharpness. DCT entropy is highest for noise: on the 5x benchtop in water the defocusing beam widened from 64 to 238 µm while the sharpness rose 5x, and the search went 900 µm the wrong way. The legend names each channel's metric. **Replaced on the same day**, from the saved focus images of 5 benchtop runs (2x and 5x, 3 lasers, both arms): the focus measure is now the width of the static beam where it is narrowest (per segment along the beam: the profile across it is the median along it, width = area / peak; `beam_width()`), for all zooms. Its square is a parabola in F with one minimum; its vertex repeated within 3 µm between runs and agreed with the fine-tune, where the sharpness had several peaks near focus and rose with the defocus far from it. The search measures the start F and ± one coarse step, then the vertex, until it holds: 4-6 images instead of 7-10, each one snap instead of the median of three (also in the fine-tune), about 8 s instead of 30 s per channel on the benchtop; from the first three images of the run that went 900 µm the wrong way it goes to within 10 µm of the focus. The DCT Shannon sharpness, the smoothing spline and the sharpness/width switch are removed from the autoadjust (the Optimizer keeps its own). The focus panel shows the narrowest beam width (µm) and the fitted parabola. New checkbox in the setup dialog, **Save the report in the log folder (PNG)** (off by default): the report is then saved as `log/etl_autoadjust_<time>_report.png` when it is shown, also when the window is just closed; the window names the file. Fixed the same day: after a saturated focus image the retake took as many snaps as there were saturated pixels (237 on the benchtop) instead of one, so the run and its time estimate stood still; Abort is now checked before every snap. **Tested on the benchtop over MCP (5x, 488 nm, both arms; the Calibrator of the working tree driving the microscope), after every run of the day had failed:** (1) the sweep solve corrected the amplitude through the static gain, which was 1.5× off, overshot at every step (0.171, 0.351, 0.238, 0.283 V ...) and did not converge in 8 steps; the correction is now the measured error in volts (a − β; a + β for an arm with negative gain) and is solved at the second step. (2) Single snaps 'saturated' on bright particles and the laser was halved each time (100 → 50 → 25 → 12 %) until the beam could not be measured; a single saturated snap is now confirmed with a second one before the laser is dimmed (in every single snap at 100 % laser, 20–36 particles up to 43 px across saturated 13–130 pixels; they diffuse, so the next snap has them elsewhere). Snaps of one setting are combined per pixel by the lower median (`combine_frames()`: of two snaps the smaller value), which removes the particles with two snaps instead of the median of three. A laser-off background image was tried and is not used: the camera background is flat (280 ± 11 counts), and subtracting it changed neither the beam widths nor the uniformity. Started 1 V of ETL offset and 500 µm of focus off (both signs, both arms), the Right arm's focus search walked away from the focus: 600–800 µm out of focus the beam's peak is only ~150 counts, and one of the 8 segments along it sometimes read far too narrow (95 µm between neighbours at 124 and 131 µm). `beam_width()` now takes the second narrowest segment; 4 of 4 such starts then ended at the usual values (Left 2.422–2.425 V / 0.262–0.263 V / F −5525…−5527 µm, Right 2.775 V / 0.192 V / F −5290…−5298 µm, max/min FWHM 1.23–1.26). (3) The static offset step probes 0.1 V (not 0.25 V) when the waist starts inside the image, stops within 2 % of the field (the sweep solve does the rest) and needs no probe when the last laser's gain is known: it had chased the lens creeping back after the 0.25 V probe for 5 more images. (4) Sweep-solve images are one snap, and the settling window is 20 s (was 40 s). (5) The beam uniformity is judged on a last image of 5 snaps (median). 10 of 10 channel runs then passed, one pair started 0.15 V and 300 µm off: Left 2.413–2.419 V / 0.260–0.264 V / F −5523…−5534 µm, Right 2.765–2.769 V / 0.192 V / F −5292…−5294 µm. At 2× the static beam is about as short as the 32 column bins it was measured in, so the old metric was mostly the beam's own divergence and hardly changed with focus: on the benchtop (2026-12-16, 2×, 488/561/638 nm) it stored F 120–200 µm from the sharpest image in 4 of 6 channels. The metric is computed on the running median along the beam, so particles stuck in the beam do not count as sharpness. The coarse step is 250 µm at 2× and scales with 2/zoom (50–250 µm). The start dialog can **save the focus images** (full 16-bit frames, ~30 MB each, with `focus.csv`) to `log/etl_autoadjust_<date-time>` for diagnosis.
- ETL adjustment: **beam search** for clear media (water scatters little, and 20 % laser was not enough): when no beam is seen at the start ETL offset and F ±0.5/±1 mm, the laser goes to **100 %**, then the ETL offset is scanned **1–4 V in 0.5 V steps** at each of those F; the run goes on from where the beam was seen. The run starts at 50 % laser (was 20 %), and once the beam is seen the laser goes up (proportional steps, up to 100 %) until the beam's peak is 2000 counts above the background: on the benchtop in water (488 nm, 5x) the beam was just seen at 20 % (60 counts above 280) and lost as soon as the ETL offset step defocused it ("beam waist not found next to ETL offset"). Saturation still halves it.
- ETL adjustment: the start dialog has a checkbox **Optimize the focus position (F)** (on by default). Off, for setups without a motorized focus: F is not moved, not optimized and not saved (a stored F stays as it is); the operator focuses on the beam by hand before the start.
- Remote control: a move of the focus stage (F) counts as arrived within **5 µm** of the target instead of 1 µm (`POSITION_TOLERANCE` in `src/remote_control/config.py`). On the cDAQ-ASI benchtop the F stage settled 1.1 µm from the target, so a remote `move_absolute` on F never reported completion.
- ETLs rest at their offset between sweeps: the last sample of each ETL waveform is the offset, and that is the value the analog output holds between Live frames, after a snap and after a stack. Before, the ETL rested at offset − amplitude, so its average drive depended on the amplitude, on the time between Live frames and on the shutter (switching Left/Right stepped the resting voltage by the amplitude, e.g. 0.53 V on the right arm). A liquid ETL takes minutes to settle after its average drive changes (seen on the cDAQ-ASI benchtop: the waist drifted visibly for minutes after a change, then moved ≤ 2 µm (left) and 4–14 µm (right) per minute once settled), so calibrations in Live did not match acquisitions. Inside a sweep only that one sample changes: it lies after the flyback and outside the exposure, and lasts 1/samplerate (40 µs at 25 kS/s), far shorter than the ETL response time.
- Dark mode: checked checkboxes are highlighted (bold light text on blue) in every window; the qdarkstyle check mark was hard to see.
### Hardware Control & Support 🔧
- 💎 **PCO pco.edge cameras (`camera = 'PCO'`) work again, with the `pco` 2.x Python package**: the driver was written for the long-gone 0.1 API and failed on its first call (`set_exposure_time`, `image(image_number=...)` no longer exist). Rewritten for `pco` 2.6.0: lightsheet (CMOS line timing) mode, frames started by the camera TTL (`trigger = 'external exposure start & software trigger'`). Live mode tested on a pco.edge 4.2 bi (USB 3.1) on the cDAQ-ASI benchtop; snap and image series tested only against a simulated camera, not yet on hardware. The camera's recorder runs from startup in fifo mode and is never stopped by Stop or between stacks, because stopping it takes 2.27 s in the pco SDK. Exposure and line interval can now be changed in the GUI (the old driver ignored the line interval). The exposure is a whole number of line times. Each drain call takes every buffered frame and waits at most 5 s for one, as for Photometrics. New `camera_parameters`: `series_buffer_frames` (fifo size, default 64) and `readout_direction` (`'top bottom'`; `'inverse'` is rejected by the pco.edge 4.2 bi USB firmware, which does not support setting the readout format, so a camera mounted upside down must be rotated). Example config, with scan timing checked in the ASLM simulator (line interval 118 µs, slit = 220 µm at 5×, sweeptime 301 ms) and notes on camera orientation: `config/examples/hardware/config_benchtop-cDAQ-ASI-PCOedge42bi_hw.py`. Needs `pip install pco` and the PCO USB3 interface driver.
- Galvo frequency 99.9 → 100 Hz (left and right) in `config/hardware/demo_config_hw.py` and `config/examples/hardware/config_BT_STANDARD_ZMB_exp20ms-wf267_hw.py`, so every exposure holds a whole number of galvo half-periods (4 at 20 ms, 10 at 50 ms). With 99.9 Hz a ~19 µm band along y, where the exposure starts and ends, gets one pass fewer (75% dose): one horizontal line with ASLM off, faint diagonal stripes with ASLM on. Not yet checked on hardware.
- Photometrics cameras: new `camera_parameters['series_buffer_frames']` sets the PVCAM circular buffer for image series (default 16 frames, unchanged; ~64 for continuous mode at 12 FPS). Values above 2 GiB are capped, and if PVCAM refuses the size it falls back to 16 frames, logging the reason. Each drain call now takes every frame already buffered and waits at most 5 s for one, instead of exactly one frame and waiting forever.
- Photometrics cameras: PyVCAM is now pinned to `==2.2.4` (`requirements-conda-mamba.txt` and a new `photometrics` extra, `pip install -e ".[photometrics]"`). PyVCAM 2.1.x keeps only the latest frame in live mode, so image series can lose frames whenever the drain falls behind and `series_buffer_frames` has no effect. The PyVCAM version is now logged when the camera opens, with a warning below 2.2.
- Photometrics cameras: image series start again on PyVCAM older than 2.2. `start_live()` was called with `reset_frame_counter`, which only exists from PyVCAM 2.2.0, so on 2.1.6 every stack failed with a `TypeError`, the camera never armed, and the acquisition hung waiting for frames. Captured frames are now counted from the first frame of each series, since older PyVCAM never resets its frame counter.
- Continuous acquisition mode does **NOT** work on the PXI-6733 (tested on hardware): the card has only two counters and pairs them for every finite pulse train, so it cannot generate both the camera and the stage trains. Setup now stops with a message to use `waveform_mode = 'stepped'`.
- ASI stages: `wait_until_done()` gives up after 30 s instead of spinning forever on an unresponsive controller, position polling backs off after repeated failures and recovers on its own, and the speed and Mixed-stage TTL commands now take the serial lock.
- Demo mode no longer requires the `nidaqmx` package: NI-DAQmx is imported through an optional shim, and `nidaqmx` has moved to an optional `ni` extra (`pip install -e ".[ni]"`). `requirements-conda-mamba.txt` still installs it, so the documented install path is unchanged.
- Configs selecting NI waveform generation, shutters or laser enable lines now fail at startup with a message naming the missing package or driver, instead of an import error or a `DaqNotFoundError` raised mid-acquisition.

### Removed 🗑️
- ✂️ **Single-core `OME_Zarr_Writer` removed**: `MP_OME_Zarr_Writer` writes the same OME-Zarr in a background process and is the only OME-Zarr writer now. Acquisition lists that name `OME_Zarr_Writer` are written with `MP_OME_Zarr_Writer`. A config file with an `OME_Zarr_Writer` dictionary, `first_image_writer = 'OME_Zarr_Writer'` or `MP_OME_Zarr_Writer['async_finalize']` (its option) loads with a warning for each. The demo configs no longer have any of these settings, and the example configs no longer have an `OME_Zarr_Writer` dictionary (some still set `async_finalize`, which only warns).
### Bugfixes 🐛
- Pressing Run Acquisition List or Run Selected Acquisition no longer crashes mesoSPIM. Answering the Volume Viewer question box ended the program with an access violation and no traceback, because "Don't ask again" was read back through `QMessageBox.checkBox()` after the box had closed. A native crash now writes the Python stack of every thread to `log/<log name>.crash.txt`; the file is removed again at a normal exit.
- Auto-Focus: the DCT-Shannon sharpness (`shannon_dct`) now uses the whole ROI. It used only the top-left quarter, because `scipy.fftpack.dct(..., n=cutoff)` truncated the image before the transform. Its values, and possibly the focus it picks, differ from before; not yet tested on hardware.
- Auto-Focus (`src/utils/optimization.py`): (1) the DCT-Shannon sharpness cuts the spectrum per axis, in proportion to each axis's length. It took half the shorter side on both axes, so in a non-square image the long axis was cut at a lower spatial frequency and a blur along it hardly counted (256 × 2048: σ = 4 px blur along the long axis 0.99 × the sharp value, along the short axis 0.52; now 0.63 both). Square images give the same values as before; an Optimizer ROI that is not square, the full-frame `get_frame` metric and the ETL adjustment's segments change. (2) A PSF radius below 1 px counts as 1 px; `np.ceil` also turned 1.2 px into 2 px (all callers use 1 px). (3) `fit_gaussian_1d` (AUTO Focus, Field curvature tool) allows a baseline up to the curve's maximum: its bounds kept the baseline below half the peak and the amplitude above it, which pulled the centre of a shallow curve off (baseline 0.85 × the peak: by a third of the point spacing). A flat curve returns the starting guess instead of a fit error.
- Waveforms are now `round(samplerate * sweeptime)` samples long instead of truncated: `25000 * 0.073` evaluates to `1824.9999999999998`, which gave 1824 samples and a 72.96 ms waveform for a 73 ms sweep.
- The pass-through "Identity" image processor no longer costs ~53 ms per full frame: `count_domain_to_uint16()` returns uint16 input unchanged instead of converting it to float and back, which made continuous acquisition drop frames.
- PSF analysis tool: fixed bead detection finding 0 beads (or crashing) on beads elongated/wiggly in Z (e.g. stage-jitter artifacts): `keepBeads()` now keeps the brightest candidate among mutually-close peaks instead of discarding all of them, and 0 detected beads is reported in the UI instead of raising an uncaught error.
- PSF analysis tool: beads sitting too close to a Z-stack edge for the configured fitting window are now excluded (previously a window that exactly touched the edge was silently accepted, giving an unreliable, baseline-biased axial fit).
- PSF analysis tool: FWHM histograms no longer silently drop beads with a measured FWHM below 1 µm. The histogram range's lower bound was hardcoded to 1, so `ax.hist(..., range=(1, xmax))` excluded any value under that from the bar counts entirely (not just from view) - noticeable e.g. with sub-micron lateral FWHM. Lower bound is now 0.
- PSF analysis tool now excludes beads with any saturated pixel (value at the numerical max of the file's dtype, e.g. 65535 for uint16) within their fitting window, instead of only warning about saturation stack-wide at load time and fitting them anyway.
- PSF analysis tool: fixed the axial/lateral FWHM standard deviation sometimes being huge (100s of µm in a stack only ~100 µm deep) while the median stayed reasonable. `curve_fit`'s Gaussian sigma was unbounded, so a bead with a weak/noisy profile could occasionally converge on a degenerate, very broad "fit" (or even a negative sigma, giving a negative FWHM) that wildly skewed the std without affecting the (outlier-robust) median. Sigma is now bounded to the fitting window's own extent.
- Fresh Python 3.12 installations no longer fail at startup with `ModuleNotFoundError: No module named 'distutils'`. `distutils` left the standard library in 3.12 and only resolved where setuptools' compatibility shim happened to be installed. The `tifffile` version check that imported it was dead on every supported `tifffile` version, and has been removed.
- Removed `requirements-clean-python.txt` and the install instructions pointing at it. The file could never be installed: it listed standard-library module names as pip requirements, so pip aborted the run.
- `pip install -e .` now installs `pandas`, `scikit-learn`, `zarr`, `psutil` and `typer`. `pyproject.toml` never declared them, so on a pip-based install the PSF analysis tool and the BigStitcher export script failed with `ModuleNotFoundError`, and `MP OME Zarr` was missing from the file format list.
- `pyqtgraph` is now pinned to `==0.13.7` in `pyproject.toml`, matching `requirements-conda-mamba.txt`.
- Stopping an acquisition that failed before its metadata file was opened no longer logs a spurious `metadata_file` error.
- MP OME-Zarr writer: a stack that finished before its writer process had started is no longer lost. `finalize()` closed the parent's shared-memory handle right away; on Windows that deletes the block, and a writer process still starting up (seconds, importing zarr) died with `FileNotFoundError: ... 'wnsm_...'`. Seen when Stop arrived just after the next stack was prepared; a very short stack could lose its data the same way. `finalize()` now waits until the writer process has attached. A writer process exiting with an error is logged as an ERROR (it was INFO).
- Stopping before any frame of a stack was written no longer logs `'NoneType' object has no attribute 'T'` from the max projection; the empty `MAX_` file is removed.
- OME-Zarr writers: a writer process that dies (a full disk, a folder that has gone) no longer freezes the acquisition and the Stop button. The rest of that stack is dropped, the log says so once with the process's exit code, the status line reads `NOT SAVING` until the stack ends, and the next stack is written as usual. Stop also waits for a writer process that is still starting before it takes the shared memory away.
- Time lapse: when it finishes or is cancelled, the file names in the acquisition table go back to what they were. They kept the `_Time00N` mark of the last time point, so an ordinary acquisition run next was saved as that time point. A sample name containing `_Time` (`Mouse_Time2h.tif`) is no longer cut at that word by the first time point.
- A Z-stack ending near a stage limit no longer repeats planes: acquisition steps used the 3-step margin of the button check, so the last steps could be refused while the camera kept imaging the same plane. Refused acquisition steps now stop the acquisition with an error, and no step is made after the last plane (the stage ends at `z_end`, not one step beyond).
- The acquisition-list limit check now also covers F start/end and rotation, and its warning lists row, value and limit instead of row numbers only.
- On Windows, acquisitions whose files would exceed the 260-character path limit are now refused before they start, naming the folder and the longest path. Before, the MP OME-Zarr writer process crashed with `FileNotFoundError`, and the acquisition seemed to finish but wrote no OME-Zarr. For the MP OME-Zarr writer the check counts its deepest chunk file and the `write_cache` folder. Other writers get a 20-character margin. zarr's temporary files now have short names (`.<8 hex>.tmp` instead of `.<uuid>.partial`), which saves 28 characters. Tested in demo mode, not yet on hardware.
- MP OME-Zarr writer: shorter side-file names. `<name>.ome.zarr_<group>.ome.zarr_meta.txt` becomes `<name>_<group>_meta.txt`, and the max projection is now `MAX_<name>_<group>.tif`. The zoom in the group name keeps its last character (`20x_custom(t25)` lost its `)`), and lasers not named `"... nm"` are no longer cut short. Tested in demo mode, not yet on hardware.
- OME-Zarr writers: in a time lapse, the side files of a time point are named `<name>_Time003_<tile>_...`. They were `<name>.ome_Time003.zarr_<tile>_...`, the time mark caught inside the `.ome.zarr` ending.
- Webcam window: Qt's harmless `Unsupported media type: {...}` warnings, printed for each webcam format Qt skips at startup, are no longer shown. Other Qt messages are still printed. Checked with a USB webcam.
- Soft stage limits: a button step that reaches a limit (or ends within `limit_guard_um` of it) now shows "`<AXIS>` reached the soft limit" in the status bar. Before, nothing was shown, and the greyed-out arrow left no hint why the stage stopped. Tested in demo mode, not yet on hardware.

### GUI Improvements 🖥️
- Movement tab: **ZERO XY / Z / F / ROT no longer change the coordinates**. Position read-outs, the acquisition table, the wizards, stage moves and saved metadata always use absolute (physical) positions; pressing ZERO adds a blue relative read-out (Δ from where ZERO was pressed) under the absolute one, which disappears when ZERO is released. Before, a zeroed axis made the acquisition table relative, so a tiling list made while zeroed could run into the stage limits after unzeroing. The remote `zero`/`unzero` commands do the same (display only) and `get_status` lists the zeroed axes.
- Waveforms tab: new **Show waveforms** button opens a window with the waveforms of one sweep on a common time axis (galvos, ETLs, active laser, camera trigger, and the stage trigger for ASI/mixed stages). It refreshes while open and sends nothing to the hardware.
- ETL tab: the **Launch Optimizer** button (ETL offset optimization on the sample) is removed, because its algorithm is unreliable. It may come back with a better algorithm. AUTO Focus on the Movement tab still opens the Optimizer.
- ETL tab: the **⚠ Freeze galvos** button now carries a warning sign, and its tooltip explains that the sample must be moved out of the light path first: with the galvos frozen the laser stays on one line, which bleaches the sample.
- AI Assistant tab: Preferences now take two lines (Tool set, Memory / Bin image, Focus metric). On one line they made the tab, and with it the main window, wider than 1000 px, so the window got a horizontal scroll bar and its right edge was cut off.
- Main window: tabs reordered to Movement, ETL, Waveforms (formerly Parameters), Other (formerly Alignment; now also holds Snap Directory and Display Subsampling), Timelapse, Scripting, Remote Control, AI Assistant. The window is 1000 px wide and nothing is clipped on the right; the Controls box (filter, zoom, shutter, laser) is now a layout that stretches with the window instead of fixed positions.
- PSF analysis tool: axial (Z) fitting window is now a separate "Z fit window (µm)" control, independent of "Min dist betw beads (µm)", so it can be widened for beads with a broad/wiggly axial profile without also enlarging the lateral crop. Default increased 15→30 µm.
- PSF analysis tool: separate "Histogram X max" and "Colorbar max" controls for axial vs. lateral FWHM, to adjust the histogram/map display ranges independently and redraw the existing results, without re-running the analysis.
- PSF analysis tool: PNG export now prints median ± std as a text line above each histogram.
- PSF analysis tool: new File → Simulate... command generates a synthetic 3-bead stack of known FWHM using the current system parameters and runs the analysis, as a quick no-file-needed demo/sanity check.
- PSF analysis tool: TIFF stacks can now be loaded by dragging and dropping the file onto the window, instead of only via File → Open TIF....
- PSF analysis tool now launches as a separate OS process when opened from the Utils menu, instead of running inside mesoSPIM_control's own process, so a long-running analysis can no longer block the Main window's GUI.
- PSF analysis tool: Save stats/PNG/average-PSF dialogs (and File → Open TIF...) now default to the folder the current stack was loaded from, instead of the working directory.

## Release July 2026 [1.25.0]
### New Features ✨
- 💎 **Image Processor plugin system (beta version)**: configurable chain of post-processing steps applied to acquired images, with a new "Image Processor Chain" window for adding, reordering and tuning processors. Built-in processors include background subtraction, binning, Gaussian blur, Difference-of-Gaussians, and a neural-network based denoiser (with CUDA support and an auto-apply option). Processor chain configuration persists across sessions and is recorded in acquisition metadata.
- 💎 **Timelapse acquisitions**: New "Timelapse" tab to repeatedly run the configured acquisition list over time. Set the interval (hours/minutes/seconds) or enable "As fast as possible" (default on), and the number of time points. "Run Timelapse" starts the sequence (only available once "Enable Timelapse" is checked); "Stop" cancels any further time points. A new "Time Point" progress bar tracks the current time point, and "Total Progress" now spans the whole timelapse instead of resetting every time point.
- 💎 **PSF (beads) analysis from a stack**, launching the PSF analysis tool from within mesoSPIM_control ("Utils" menu), preloaded with either the most recently completed acquisition's stack or a user-chosen TIFF file, with system magnification/pixel size/Z-step passed in automatically. Exports beads FWHM statistics and publication-ready graphs. "Save average PSF as TIF…" exports a peak-normalised, bead-centred sub-volume averaged across all detected beads (skipping beads too close to the image boundary), plus an image-saturation warning.
- 💎 **Acquisition Manager**: group rows by illumination/laser, "Group selected rows" and "Delete selected rows" buttons, and save/load the acquisition table as CSV.
- Snap: file name prefix dialog before saving, pixel size now written into snap TIFF metadata, and a check that the snap folder still exists before saving.

- "Save config file" button on the Parameters tab, writing current sweep, camera, laser, galvo and ETL settings back to the active config file.
- Optional descriptive metadata and objective parameters in config files, included in acquisition metadata.


### Hardware Control & Support 🔧
- ASI stages: increased command precision (0.X → 0.XXX), fixed sub-micron interpolation, and added thread-safety locking for serial communication.
- Auto Left/Right illumination now uses the median tile X position as the midline, instead of edge-only margins.

### Bugfixes 🐛
- Fixed BigStitcher OME-ZARR Z-scale and channel naming, scale metadata at different resolutions, via `scripts/fix_bigstitcher_zarr_export.py`
- Fixed image processors causing GUI lockouts by using non-blocking cleanup connections.
- Removed galvo amplitude from saved state to prevent zero-amplitude settings on reload.
- Fixed Acquisition/Total Progress bars stalling below 100% at the end of an acquisition: an off-by-one in the image counter caused the final progress update to be silently dropped by Qt (out-of-range values are ignored, not clamped).
- Fixed errors when launching the "Open image contrast window" button; improved responsiveness and capped the contrast ROI grid at 8×8. Contrast calculation now uses 0.1/99.9 percentiles instead of 1/99 for less clipping-sensitive results.
- Z-Step spinbox in the Acquisition Manager table now accepts decimal values instead of rounding to the nearest integer.
- PSF analysis tool: fixed the axial/lateral FWHM maps being flipped vertically relative to the underlying bead image (bead Y-coordinates were plotted in the wrong orientation relative to `imshow`'s default origin).

### GUI Improvements 🖥️
- All GUI windows now automatically resize to fit the available screen resolution and are repositioned so they stay fully visible on smaller monitors.
- Tile Overview and Webcam windows are arranged in the right-most quarter of the screen (stacked vertically) on startup.
- Camera Window opens narrower (1200 px wide) by default.
- Camera Window: new "Line roi" overlay — a draggable two-endpoint line segment (green) selectable from the overlay combo box; the status bar shows live length in pixels and µm.
- Progress bar labels and bars (Acquisition/Time Point/Total Progress) use a smaller, consistent 12pt font to reduce vertical space.
- More Pythonic, higher-contrast syntax highlighting (distinct colors for builtins, decorators, comments vs. strings, etc.) in the Script Editor window.
- Z-step and F-step up/down button icons now have a linear-perspective taper (narrow/wide ends) for a more 3D look, replacing the flat up/down arrow icons.
- PSF analysis tool: figure now always fills the window on first draw and after resize; PNG export always uses a fixed 12×9 in (4:3) canvas at 300 DPI for consistent output regardless of window size.
- Menu bar reorganized: new "Plugins" menu (Processor Chain moved here from the View menu, and its separate standalone toolbar button removed) and new "Utils" menu (PSF analysis launcher).

## Release February 2026 [1.20.0]
🚀 Major performance optimizations, new OME-ZARR multi-scale output format, and improved ASI stage support.

### New Features ✨
- 💎 **OME-ZARR multi-scale writer**: Full support for OME-ZARR 0.4 (zarr v2) and 0.5 (zarr v3) formats with automatic multi-scale pyramid generation. Configurable output with write cache options.
- 💎 **BigStitcher XML generation**: Automatic generation of BigStitcher-compatible metadata files for seamless downstream image stitching and processing.
- 💎 **PSF analysis GUI tool**: Built-in Point Spread Function analysis tool for optical characterization and optimization. Configurable system magnification, voxel size, FOV dimensions, and minimum bead distance (`MIN_BEAD_DISTANCE_UM`). Exported PNG files now include a descriptive title.
- Stage coordinates now included in OME-ZARR coordinate transforms for precise spatial metadata.
- Filter name inclusion in acquisition filenames for better data organization.
- Baud rate and wheel speed configuration options for Sutter filter wheels.
- Consolidated ASI Tiger and MS2000 stage classes with shared trigger support.
- Experimental Sham Imagewriter for testing and validation workflows.
- Axis discovery and validation system for configured ASI stages.

### Performance 🚀
- 🔥 **Reduced GUI-induced stuttering and lockups** during acquisition through improved thread synchronization and data handling.
- Improved memory and core utilization efficiency for OME-ZARR downsampling and writing operations.
- Optimized thread priority management for ASI Tiger stages.
- Addition of `@timed` decorator for performance profiling of critical functions.

### Hardware Control & Support 🔧
- **cDAQ hardware integration**: Added support for National Instruments cDAQ devices for synchronized I/O operations.
- **ASI Tiger and MS2000 stages**: Unified stage controller with enhanced axis handling, TTL trigger support, and multi-axis motion validation.
- Improved serial communication thread safety for ASI stage commands to prevent conflicts between GUI and Core threads.
- Axis list discovery from StageControlASITiger for dynamic stage configuration.
- Relative and absolute movement testing and validation for both stage types.
- Multi-process OME-ZARR writer support (#91) with configurable write cache for fast SSD drives (#97).

### Bugfixes 🐛
- Resolved GUI freezing and stuttering issues due to camera window `autorange` function issue in `pyqtgraph` library (#101).
- Fixed ASI hiccups and freezing by removing pause signals and ensuring Move button commands execute in Main (GUI) thread.
- Fixed sticky frozen galvo state with proper `update_gui_from_state()` synchronization.
- Fixed unzeroing galvo amplitude getting stuck during interactive optimization.
- Support for multi-part file extensions (e.g., `.ome.zarr`) and dots in filenames (e.g., `Mag7.5`).
- Proper handling of special characters in metadata (% signs removal, underscore replacement).
- Fixed empty description handling in file name generation.
- OME-ZARR tile naming now compatible with BigStitcher requirements.
- Improved dimension naming for OME-ZARR arrays for better downstream tool compatibility.

### User Interface & Configuration 🍭
- New and updated config examples for Benchtop, mesoSPIM-v6, other systems
- New cDAQ config example (`config_benchtop-cDAQ.py`) for NI cDAQ-based systems.
- New mandatory dictionaries `plugins={}`, `H5_BDV_Writer={}`, `OME_Zarr_Writer={}`, `MP_OME_Zarr_Writer={}` in config files. See `demo_config.py`.
- Experimental high-speed imaging config file examples (up to 6-8 FPS framerate).
- Option for asynchronous OME-ZARR file closure.
- Optional multiscale generation control in config file.
- Galvo phase widgets enabled for interactive optimization.

### System Changes & Architecture 📐
- **Plugin system for image writers**: Modular architecture allowing custom image writer implementations (#91).
- Updated dependencies for Python 3.12 compatibility.
- Improved async finalization process for large file writes.
- Enhanced logging and debugging capabilities with time-stamped function profiling.
- Deprecated buffering option configuration fully removed in favor of improved core performance.

## Release September 2025 [1.11.1]
🚀 Overhaul of internal bootlnecks that hampered performance on some systems and caused GUI freezing / high CPU loads.
### Bugfixes 🐛 
- fixed excessive communication between threads causing high CPU load on some systems.
- moved `serial_worker` into `core` thread to avoid conflicts of relative motion operations with GUI thread.
- added CPU core identifiers for different operations in `debug` mode or logging, to pinpoint performance issues.
- fixed autofocus (AF) function in the GUI.
- returned `'camera_display_live_subsampling': 2, `,  `'camera_display_acquisition_subsampling': 2,` and `'camera_display_temporal_subsampling': 2,` into the config file, to reduce camera display load on older computers.
- fixed light-sheet markers and box ROI markers in the Camera window, which were not displayed correctly after zoom change.

## Release March 2025 [1.11.0].
### Performance 🚀
- implementation of time lapse function via script. See example script at `mesoSPIM/scripts/timelapse.py` for details.
- images can now be displayed at full resolution during either live mode or acquisition, with no performance penalty. Deprecated config parameters:
``` python
'camera_display_live_subsampling': 2,
'camera_display_acquisition_subsampling': 2, 
```
to enjoy full-resolution image in real time. The corresponding GUI elements for controlling the downsampling were removed.

### Bugfixes 🐛 
- duplication of sub-stacks while writing large H5 files (>0.5 TB) and freezing at the end of acquisition. Fixed by replacing signal/slot mechanism for CameraWindow image update to deque mechanism. Boosted performance and stability.
- `MAX` projection is always on by default, if the dataset is asvaed in TIFF or RAW format. No need to check the box in the Image Processing Wizard. This generates maximum intensity projection as TIFF file for each stack in the acquisition list.
- explicit initialization of the first raw in Acquisition Manager, to avoid undefined GUI widget states.

## Release December 2024 [1.10.2].
### Performance 🚀
- migration to Python 3.12 for better performance and compatibility with the latest libraries.
- faster loading and response time of the GUI
- subsampling of the camera image for less frequent rendering in the GUI (less CPU load) during acquisition, controlled by `'camera_display_temporal_subsampling': 2,` parameter in the config file. Value `1` means no subsampling (show every image during acquisition).
- change recommended package manager to `mamba` to avoid Anaconda license issues.
- change the default timer for stage position update from 50 ms to 100 ms, to reduce communication and logging overhead. ASI stages updated every 200 ms, PI stages every 100 ms.
- zoom dictionary can include multi-word names like `5x Mitutoyo` instead of `5x` for better UI and meta-infomation.
- spinboxes are limited in scroll speed to allow hardware catch up with UI in the interactive mode
- #82: uploading UCL-Bechtop config file `config/examples/config_benchtop_UCL_5laser.py` by @TchLenn and parsing of double-digit strings like `ao21:22` in config file.
- remove `Log` tab from the GUI, as it was not used by the users and was causing unnecessary overhead, esp. in DEBUG mode.

### User Interface 🍭
- ETL config files (.csv) are automatically checked and updated with the `laser`-`zoom` combination selected in GUI, to avoid errors in the acquisition. User can even start with an empty ETL config file, it will be auto-filled with the `laser`-`zoom` combinations on the go.
- more tooltips added to the GUI elements for better user experience.

### 🔧 system changes
- pip depenencies are frozen for staibilty
- `mesoSPIM_State` is only nominally a singleton, but actually inherited by classes from their parent class to ensure unique state and thread safety.
- no signal from `mesoSPIM_State` every time the state is updated. The GUI is updated from state by a separate signal/slot from member classes, on demand.
- bugfix: serial communication with ASI stages is now thread-safe, with no conflicts between GUI (Main) and Core threads.
- bugfix: parsing config file with either `'laser_task_line' :  'PXI6733/ao0:3'` or `'/PXI6733/ao0:3'` notation (Alan Watson).

## Release candidate August 2024 [1.10.0]. Cancelled due to performance issues on some setups.
### Performance 🚀
- improved acquisition speed from 2.5 to 5 FPS, by moving image writing to a separate thread and using `collections.deque` mechanism for frame sharing between the camera and image writing threads, instead of less-performant `QThread` signal/slot mechanism.
- best writing speed and lowest CPU overhead is achieved with NVMe SSD disks, recommended.
- the option `buffering = {...}` in config file is deprecated from v.1.10.0 and will be ignored, due to improved program performance.
- dependencies are updated to the latest versions: `numpy`, `scipy`, `tifffile`, etc.

## Release July 2024 [1.9.0]
### User Interface 🍭
- 💎  "Auto L/R illumination" button in the Acquisition manager to select tile illumination based on its x-position.
- 💎 A long awaited feature: **Tile Overview** window (*View/Open Tile Overview*), showing the entire acquisition area with tile positions, their overlap, and current FOV position relative to them.
    - Some setups need to flip x- and/or y-stage polarity for correct tile display: use `'flip_XYZFT_button_polarity': (True, False, False, False, False),` in the config file.
- 💎 Center Button added in the Main Window GUI, for bringing the sample holder in the X- and Z- center relative to the light-sheet and detection objective.
- during acqusition, the currently acquiring row is highlighted in **Acquisition Manager** and in **Tile Overview** windows. 
This has to be set up in the config file with `'x_center_position'` and `'z_center_position'` parameters for stage motion.
- Buttons for movement in horizontal plane got shorter, for more intuitive navigation.
- Current FPS shown in the progress bar.
- Webcam window always opens at startup, empty if no camera is present in config file: `'usb_webcam_ID': 0, # open USB web-camera (if available): None,  0 (first cam), 1 (second cam), ...`
- Tooltips were added to the navigation buttons.

### Bugfixes 🐛 
- occasional glitch with ASI stages caused by updating stage positions between acquisitions, with serial communication going in two separate threads (mainWindow vs Core).
- check motion limits for all tiles before starting the acquisition list, in absolute or relative coodinates (zeroed axes or not).
- estimated remaining acquisition time is now calculated correctly, based on the current frame rate.
- sample centering and objectiv exchange positions work also when in zeroed-stage regime (local coordinates, user-defined). No need to inactivate `Zero F-stage` button for safe revolver operation.

## Release February 2024 [1.8.3]

### User Interface 🍭
💎 Light-sheet direction is shown in the camera window as an image overlay. It interactively changes depending on the Left/Right/Both arms illimination state.

### Hardware control 🔧
- Support of Mitutoyo 5-position objective turret (revolver, part #378-726D), for mesoSPIM v4-5 [upgrade](https://github.com/mesoSPIM/benchtop-hardware/tree/main/v4-5-upgrade-2023).
- Safety movement of the focus stage backward to `f_objective_exchange` position for motorized objective exchange. The `f_objective_exchange` parameter is defined in the config file.
- Optional buffering of images into RAM and flushing to disk when RAM is full or the stack is finished, [PR#72](https://github.com/mesoSPIM/mesoSPIM-control/pull/72) by [@AlanMWatson](https://github.com/AlanMWatson). Controlled by adding `buffering` dictionary to the config file.
- support of ZWO 2" 7-position filterwheel support (PR#79 by Fabian Voigt)
- checks and warnings for AO maximum voltage range (5V or 10V, which depends on hardware, but can be damaging if not set correctly).

### Bugfixes 🐛 
- incorrect focus stage steps when interpolating between two focus positions in a stack. Reported and tested by Ivana Gantar and Laura Batti (Wyss Center Geneva). Affected small-amplitude focus interpolation, where required F-stage steps between planes were smaller than minimum feasible stage step. The minimum feasible stage step changed from 0.1 to 0.25 µm in function `get_focus_stepsize_generator(self, f_stage_min_step_um=0.25)`.
- no more dropped frames during long acquisitions with slow disks.

## Release January 2023 [1.8.2]
### Hardware control 
- New filter wheel [ZWO EFWmini](https://astronomy-imaging-camera.com/product/efw-mini) supported
- added `'speed'` config parameter for ASI Tiger controller that allows to change default speed settings.
- more [config examples](https://github.com/mesoSPIM/mesoSPIM-control/tree/master/mesoSPIM/config/examples) from various systems were uploaded.

### User interface
- official [mesoSPIM logo](https://github.com/mesoSPIM/mesoSPIM-control/tree/master/mesoSPIM/gui/mesoSPIM-logo.png) is uploaded, also for use as desktop icon (mesoSPIM-logo.ico)
- non-relevant ETL settings are grayed out depending on the left/right illumination to minimize confusion during ETL optimization (#71).
- for slow stages the **Move** buttons can be set to sleep for *N* ms to limit the click frequency from the user (prevent stage runout): paremeter `'button_sleep_ms_xyzft' : (250, 0, 250, 0, 0),` in the [config file](https://github.com/mesoSPIM/mesoSPIM-control/blob/master/mesoSPIM/config/demo_config.py).
- file names now include magnification and rotation (if several rotations are present)
- GUI allows to change `scale_galvo_amp_with_zoom` flag interactively,
- developer-only GUI sections have smaller font and are marked as such,
- **STOP Stages** button is big red.

### Bug fixes
- tile translation metadata in XML/H5 data were transposed in some configurations (x-y)
- `'etl_l_delay_%'` config parameter was updated to avoid edge artifacts in ETL scanning
- in auto-focus optimization pipeline, the first image of the sequence was incorrect


## Release November 2022 [1.8.1]
### Hardware control
✨ Galvo amplitude can be automatically rescaled depending on selected zoom. 
Add `scale_galvo_amp_with_zoom = True` to config file to enable this feature.

🔧 Galvo and ETL of non-active arm are held still to minimize unnecessary heating and stress.

💎 Optional webcam window can be opened (e.g. for sample overview)

### Logging and data management
🔧 Logging can be defined in config file using `logging_level = 'DEBUG'` parameter (possible values `INFO`,`DEBUG`).

🔧 Log messages are printed in `Log` tab for quick review, in addition to the log file.

💎 BigTIFF file support

### User interface
🔧 User is forced to select clearing-specific ETL parameters file (e.g. `ETL-CLARITY-cuvette40x40.csv`) at the startup, to avoid non-optimal default settings (often forgotten step).

💎 `Acquisition Manager` shows estimated dataset size (GB) before acquisition to help planning data management.

💎 Disk space check: if the disk has insufficient free space, acquisition does not start (shows error message).

✨ New icon for the desktop shortcut.

💎 Optional `Image Contrast` window can be opened from Alignment Tab (for calibration purposes)

🔧 Multi-tile wizard can have up to 4 channels (previously max: 3).

🔧 Version management can now be done using PyPi: `pip install mesospim-control`. 
Control software can be launched in Anaconda prompt from any folder, by `mesospim-control` command. 
Beware that installation path is determined by Anaconda and can be deep (inconvenient). Feature for developers.

💎 Stage position indicators turn red if stage is within 1 mm from software limits.

💎 `Main Window > View > Cascade windows` to bring all windows to screen center (for small screens).

🔧 Config file simplified, redundant blocks removed (`galvo_etl_designation`, `laser_designation`), warnings are issued if deprecated blocks are present.

🔧 Remove F-stage homing to `startfocus` position, since it added overhead (manual focusing) every time the software was restarted.

### Bug fixes

🐛 laser lines were hard-coded `0:7`, irrespective of config file settings.

🐛 PI stage did not send position updates properly due to missing signal/slot connection: stages were frequently stuck outside of allowed range.

🐛 Image and metadata files are closed properly if the acquisition is aborted.

🐛 `npy2bdv` was creating XML files unreadabla for Imaris, due to extra spaces between affine transofmration matrix values. 
Fixed in `npy2bdv==1.0.8`, upgrade via `pip install -U npy2bdv`.

### Benchtop hardware support
💎 All DAQ waveforms can be generated by a single NI-6733 card (up to 4 laser lines).

💎 ASI Tiger stage controller, with TTL triggering option.

💎 Photometrics Iris 15 camera

💎 Arm switching / shutter control by `shutterswitch` parameter in config file.

💎 DIY filter wheel, driven by Dynamixel servo (same model as V5 zoom servo)

🐛 fix: ASI Tiger communication issues resolved, multithreading simplified.

## Release November 2021 [1.7.1]
✨ TIFF file name pattern for multi-tile/channel datasets is fully compatible with BigStitcher auto-loader, no renaming is needed.

🐛 fix: Files must always have extension (currently one of `.tiff`, `.tif`, `.raw`, `.h5`). Files without extension return an error.

⚠️ Default file format for data saving has changed to `.h5` for streamlined import into BigStitcher.

💎 💎 💎 Autofocus has been added and works beautifully, outperforming expert human in focusing accuracy by 10x. Highly recommended!

🐛 fix: Going back to previously configured channel in the `Tiling Manager` appended a new channel to the acquisition list, rather than amending it. 

✨ Laser intensity can be edited directly via spinbox, alternative to slider. 
  In Acquisition manager, slider is replaced by a spinbox for convenience. 
  ⚠️ This change makes old acq tables incompatible with the new software.

✨ `Mark All` button is added to the Acquisition Manager, per @raacampbell request.

♻️ Buttons `Mark Rotation Position` and `Go To Rotation Position` are removed from the main panel, 
since they are redundant and rarely (if ever) used. Rotation position can be marked in the Acquisition Manager, 
and one can go to rotation position by using increment buttons.

🐛 fixed: Image processing option generates MAX projections as TIFF files when output file format is either `.raw` or `.tiff`, #60.

✨ File name wizard auto-starts after Tiling Wizard.

💎 Image sharpness metric of user-defined ROI (by DCTS algorithm) is added to the Camera Window for easier adjustment of focus and ETL values.

💎 TIFF files can be opened for preview: `Ctrl + O`.

💎 Button `Freeze galvos` is added to ETL tab for quick adjustment of ETL parameters outside of sample, see [video tutorial](https://www.youtube.com/watch?v=dcJ9a7VALi8).

⚠️ Recommended Python upgrade to 3.7 because some libraries have limited support for 3.6 (e.g. `tifffile`).

💎 💎 Saving datasets as ImageJ TIFF files, including big ones (Fiji TIFF format that allows > 4 GB size). Voxel dimension saved in TIFF metadata.

## Release July 2021 [1.6.0]
💎 Simplified installation and upgrading via `pip install -r requirements-anaconda.txt`. See [installation instructions](https://github.com/mesoSPIM/mesoSPIM-control#python).

💎 Easy launching via double-clicking `start_mesoSPIM.bat` file (needs to be configured by the user).

💎 Support of multiple PI single-axis controllers, thanks to #52 by @drchrisch. 
Note the changes in config file: single multi-axis controller (C-884) is initialized by `'PI_1controllerNstages'`, 
while multiple single-axis controllers (C-663) by `'PI_NcontrollersNstages'`.

🐛 Incorrect tiling count (off by -1 in some cases) is fixed.

### [0.1.5] 
* 💎 Improved Tiling Wizard: 
    * buttons `x-start, x-end, y-start, y-end` added for easier navigation: 
    no need to search for corners of imaginary box around the sample. 
    * `left, then right` illuminations can be created automatically for each tile: no need for manual duplication 
    and changing the illumination directions in the Acquisition Manager.
    
* 💎 Improved saving options in Fiji/BigStitcher H5 format:
     * `laser`, `illumination`, `angle` attributes are saved in the BigStitcher XML file.
     * (optional) downsampling and compression are supported.
* 💎 Image window got `Adjust levels` button for automatic intensity adjustment.
* 💎 Image window got optional `Box overlay` to help measure sample dimensions.
* 🔍 Tests for tiling and serial communication are created.
* 🐛 **Bugfix:** long-standing `permission denied` issues with serial communication 
to filter wheel and zoom servo are fixed.
The fix opens serial ports once and keeps them open during the session.
The root cause was due to laser control software polling serial ports regularly, thus blocking access to them.

### [0.1.4] 
* ⚠️ **Config files need to be updated** Please note: Updating to this version requires updating your microscope configuration file. Please copy the new configuration options from the `demo_config.py` file into your config files.
* ⚠️ 💎 **New handling of config files** - If there is a single config file (without a 'demo' prefix in the filename and apart from the `demo_config.py`-file) in the config folder, the software will automatically load this file. Otherwise, the config selection GUI is opened. This is especially helpful when operating a mesoSPIM with multiple users. Thanks to @raacampbell for this feature! 
* 💎 **New: Writing HDF5** - If all rows in the acquistion manager contain the same file name (ending in `.h5`), the entire acquisition list will be saved in a single hdf5 file and a XML created automatically. Both can then be loaded into [Bigstitcher](https://imagej.net/BigStitcher) for stitching & multiview fusion. This file format is also readable by Imaris. For this, the `npy2bdv` package by @nvladimus needs to be installed via pip.
* 💎 **New: Dark mode** - If the `dark_mode` option in the config file is set to `True`, the user interface appears in a dark mode. For this, the `qdarkstyle` package needs to be installed via `python -m pip install qdarkstyle`.
* 💎 **New: Camera and Acquisition Manager Windows can be reopened** - A new menu allows the camera and acquisition manager windows to be reopened in case they get closed. The same menu bar allows exiting the program as well.
* 💎 **New: Disabling arrow buttons** - To allow mesoSPIM configurations with less than 5 motorized stages, the arrow buttons in the main window can now be disabled in the configuration file. Typical examples are a mesoSPIM without a rotation stage or a mesoSPIM using only a single motorized z-stage. This feature can also be useful if the serial connection to the stages is too slow and pressing the arrow buttons leads to incorrect movements. 
* 💎 **Interactive IPython console** - If the software is launched via `python mesoSPIM-control.py -C`, an interactive IPython console is launched for debugging. Feature by @raacampbell.
* 💎 **Command-line demo mode option** - If the software is launched via `python mesoSPIM-control.py -D`, it launches automatically into demo mode. Feature by @raacampbell.
* 💎 **New: Support for PCO cameras** - PCO cameras with lightsheet mode are now supported. For this the `pco` Python package needs to be installed via `python -m pip install pco`. Currently, the only tested camera is the PCO panda 4.2 bi with lightsheet firmware.
* 💎 **New: Support for Sutter Lambda 10B Filter Controller** Thanks to Kevin Dean @AdvancedImagingUTSW, Sutter filter wheels are now supported.
* 💎 **New: Support for Physik Instrumente stepper motor stages in a XYZ configuration** Thanks to @drchrisch, a mesoSPIM configuration ('PI_xyz') using stepper motor stages for sample movement is now supported. Please note that this is currently not supporting focus movements or sample rotations.
* 💎 **New: Support for Physik Instrumente C-863 controller in a single-stage config** To allow setting up a simplified mesoSPIM using only a single motorized z-stage (all other stages need to be manually operated), the combination of the C-863 motor controller and L-509 stage is now supported ('PI_z')
* ✨ **Improvement:** **Disabling movement buttons in the GUI** By modifying the `ui_options` dictionary in the configuration file, the X,Y,Z, focus, rotation, and load/unload buttons can be disabled. This allows modifing the UI for mesoSPIM setups which do not utilize the full set of 5 axes. Disabled buttons are greyed out.
* ✨ **Improvement:** **Updated multicolor tiling wizard** The tiling wizard now displays the FOV size and calculates the X and Y FOV offsets using a percentage setting. For this, the pixel size settings in the configuration file need to be set correctly.
* ✨ **Improvement:** **Physik Instrumente stages now report their referencing status after startup in the logfile** This allows for easier diagnosis of unreferenced stages during startup. Feature by @raacampbell.
* 🐛 **Bugfix:** Binning was not working properly with all cameras.
* 🐛 **Bugfix:** Removed unnecessary imports.
* 🐛 **Bugfix:** Laser power setting `max_laser_voltage` was always 10V, ignoring the config file. This can damage some lasers that operate on lower command voltage.

## Release March 13, 2020 [0.1.3]
* ⚠️ **Depending on your microscope configuration, this release breaks backward compatibility with previous configuration files. If necessary, update your configuration file using `demo_config.py` as an example.**
* ⚠️ **There are new startup parameters in the config file - make sure to update your config files accordingly**. For example, `average_frame_rate` has been added.
* ⚠️ **This release removes unnecessary configuration files from the public repository - make sure to back up your mesoSPIM & ETL configuration files beforehand. In addition, old example acquisition tables (in `mesoSPIM-control\mesoSPIM\acquisitions\`) are removed as well.** 
* 💎 **New: Support for more cameras**: **Photometrics** cameras are now supported if `PyVCAM` and the PVCAM-SDK are installed. Only the Iris 15 has been tested so far. In addition, the **Hamamatsu Orca Fusion** is now supported.
* 💎 **New: Multicolor tiling wizard**: The Tiling wizard can now support up to 3 color channels with different ETL parameters and focus tracking settings.
* 💎 **New: Full demo mode - addresses #16**: `mesoSPIM-control` can now be run without any microscope hardware by using the `demo_config.py` configuration file. 
* 💎 **New: Snap function** -- Single pictures can now be taken by clicking the snap button. The filename is autogenerated from the current time. Files are saved as `.tif` which requires `tifffile` as an additional library.
* 💎 **New: Acquisition time prediction** -- `mesoSPIM-control` now measures the average framerate every 100 frames to predict the acquisition time. To have a correct initial estimate 
in the `Acquisition Manager`, please update the `average_frame_rate` with the measured values 
from your microscope (are now logged in the metadata files after an acquisition).
* 💎 **New: Focus tracking** -- Different start and end focus positions can now be specified in the Acquisition Manager. When moving the sample to acquire the stack, the microscope changes focus according to a linear interpolation between these values. At z_start, the microscope moves the detection path 
to f_start and at z_end, the detection path focus is at z_end. This allows imaging a liquid-filled sample cuvette without an immersion cuvette. The `Mark current focus` button changes both values at once. 
* 💎 **New: Improved acquisition previews** -- An additional checkbox allows to switch off Z axis movements when previewing acquisitions. This way, the field-of-view does not move outside of the sample which is especially helpful when updating ETL value for individual tiles/stacks in large acquisition tables. ⚠️ When previewing an acquistion requires a rotation, z movements still occur for safety reasons. 
* 💎 **New: Image Processing Wizard**: `mesoSPIM-control` now has an Image Processing Wizard (accessible via a button in the `Acquisition Manager`). Currently, this allows maximum projections to be generated automatically after acquisitions.  
* ✨ **Improvement:** `Acquisition Manager`: Naming of buttons has been improved, in addition, **tooltips** have been added to improve usability. 
* ✨ **Improvement:** Removed unnecessary microscope and ETL configuration files cluttering the repository. Changed `.gitignore` correspondingly - future changes to configuration files. This addresses issue #16.
* ✨ **Improvement:** The software now provides more verbose warnings when acquisitions cannot be started due to missing folders, duplicated filenames and already existing files.
* ✨ **Improvement:** Better warnings if no row is selected while clicking Mark buttons.
* ✨ **New:** Added a `CHANGELOG.md` file
* 🐛 **Bugfix:** Manually entering a value in a field in the Acquisition Manager table would change values in other rows as well if the row had been copied before.
* 🐛 **Bugfix:** Mark buttons and dropdown menus in the Acquisition Manager table slowed down the GUI when a lot of rows (>25) were present. As a fix, only the selected row shows the menu.
* 🐛 **Bugfix #26:** Fixed: First row is selected by mark buttons by default if only a single row exists in the Acquisition Manager Table
* 🐛 **Bugfix #27:** Fixed: Entering text into boxes is a bit buggy
* 🐛 **Bugfix #30:** Fixed: Zooming drop down menu often fails to update after a zoom
* 🐛 **Bugfix #31:** Fixed: `demo_config.py` now contains subsampling settings
* 🐛 **Bugfix #34:** Fixed: Last frame in a stack is blank due to an off-by-one error
* 🐛 **Bugfix #35:** Fixed: Software crashes when one folder (to save data in) in the acquisition list does not exist

## Release August 19th, 2019 [0.1.2]
* **New:** Logging is now supported. Logfiles go in the `log` folder. 
* **New:** Improved support for a specific mesoSPIM configuration using sample & focusing stages by Steinmayer Mechantronik and in combination with PI stages for sample rotation and z-movement.
* **Fix:** Reduced the output to the command line
* **Fix:** To decrease laggyness of the GUI in live mode and during acquisitions, display subsampling is now available. This way, less image data has to be rendered by the GUI. 
* **Fix:** Fixed a variety of multithreading bugs.
* **Fix:** Galvo amplitude and frequency in the startup part of the configuration file are now used to set startup parameters properly

