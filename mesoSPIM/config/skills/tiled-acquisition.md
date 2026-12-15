---
name: tiled-acquisition
description: Build an acquisition list of N x M tiles that overlap by 10 % in X and Y, as the Tiling Manager does.
tools: get_config, get_position, get_state, build_tiling_list, set_acquisition_list, check_motion_limits, get_disk_space, get_acquisition_list, run_acquisition_list, get_progress
---
When: the operator asks for a tiled acquisition, a mosaic, "2 x 2 tiles", "tile the sample", or a
tiling run with several channels. "Tiles" always means neighbouring fields of view that overlap by
**10 % in X and in Y** (the Tiling Manager's default), unless the operator names another overlap or
explicit offsets.

Geometry (the Tiling Manager's own arithmetic, utils/multicolor_acquisition_*):
- The camera is turned by 90 deg against the stage, so
  `x_fov_um = int(camera y_pixels * pixel_um)` and `y_fov_um = int(camera x_pixels * pixel_um)`.
  Never put the camera's long side (x_pixels) along stage X.
- `x_step = int(x_fov_um * (1 - overlap/100))`, `y_step = int(y_fov_um * (1 - overlap/100))`.
- Tile counts: `ceil(|end - start| / step) + 1`. For exactly N tiles in X, set
  `x_end = x_start + (N - 1) * x_step`; same for Y with M.
- Example, 5056 x 2960 camera at 5x (0.85 um/px): FOV 2516 x 4297 um, steps 2264 x 3867 um.

Steps:
1. get_config for the camera pixels and the pixel size of the zoom, get_position for x, y, z, f,
   theta, and get_state for the current laser, intensity, filter, zoom and ETL values. Use the
   operator's zoom, else the current one.
2. Compute x_step and y_step. Centre the grid on the current position unless the operator gives
   corners: `x_start = x - (N - 1) * x_step / 2`, `y_start = y - (M - 1) * y_step / 2`.
   Z range: the operator's, or `planes` around the current z (`z_end = z_start + (planes - 1) * z_step`).
3. Build the list:
   - With build_tiling_list: pass x/y/z start and end, z_step, `overlap_percent: 10` (or the
     operator's), channels `[{laser, intensity, filter, f_start, f_end}]`, folder, writer.
   - Without it (Claude Code over MCP on a branch before PR #122): set_acquisition_list with one row
     per tile and channel, in the Tiling Manager's order: X outer, Y inner, then the channels of each
     tile. Every row keeps rot = current theta, the same z range, and the channel's f and ETL values.
     File names: `<prefix>_Tile<n>_Ch<laser nm>.<ext>` for one-file-per-stack writers (TIFF, raw,
     OME-Zarr); one shared `<prefix>.h5` for every row with the H5 BDV writer.
4. check_motion_limits: nothing outside. get_disk_space: required below free. If either fails,
   say which and stop.
5. get_acquisition_list and check: N x M distinct (x, y) pairs; neighbouring x differ by x_step and
   neighbouring y by y_step; rows = tiles x channels.

Do not start the run unless the operator asked for it; then run_acquisition_list and poll
get_progress.

Report: tiles N x M, FOV and step in um, the overlap used, the X and Y range covered, rows,
planes per stack, the data size and free disk space.
