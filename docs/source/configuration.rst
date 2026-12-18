Configuration
=============

The **configuration file** is a Python (``.py``) file that tells
mesoSPIM-control which hardware is connected and how it is wired.
Every setting — from NI DAQ channel names to stage serial ports — lives here.

Since version 1.26 a configuration is split over **two files**:

``mesoSPIM/config/hardware/<rig>_hw.py``
   The *hardware file*: the ground truth for one instrument. Camera model,
   filter wheel and filters, objectives, galvo offsets and amplitudes, stages,
   DAQ lines, writer defaults. It changes when the instrument changes.

``mesoSPIM/config/<rig>.py``
   The *user file*: one ``include()`` line that pulls in the hardware file,
   plus the handful of settings that differ for your session — where the data
   goes, how files are named, which state the software starts in.

Single-file configurations from earlier versions still load unchanged.

Location and selection
----------------------

User config files are stored in ``mesoSPIM/config/``.  On startup, if more than
one ``*.py`` file is present you will be prompted to select one.  Hardware files
live one level down in ``mesoSPIM/config/hardware/`` and never appear in that
dialog, so they cannot be picked by mistake.

The shipped ``demo_config.py`` replaces every hardware device with a software
simulator — use it to verify a fresh installation, or as the starting point
for your own config file.  Its hardware file is
``mesoSPIM/config/hardware/demo_config_hw.py``.

.. tip::

   Copy *both* files, rename them to something like ``my_scope.py`` and
   ``hardware/my_scope_hw.py``, point the ``include()`` line at your copy, and
   edit those.  Never commit credentials or personal paths to the main file.

Config file structure
---------------------

Both files are plain Python, so you can use arithmetic, imports, and comments
freely.  The variables documented in the sections below all belong in the
**hardware file** — that is where the old single-file config went.

The user file only needs three things:

.. code-block:: python

   config_format = 2

   include('hardware/my_scope_hw.py')

   startup.update({
       'state': 'init',
       'folder': 'D:/data/',
       'snap_folder': 'D:/data/',
       'file_prefix': '',
       'file_suffix': '000001',
   })

``include()`` copies every variable from the hardware file into the user file.
The path is relative to the user file, so a config and its copy in a different
folder use the same line.  Anything written *after* ``include()`` wins, because
it is simply later Python:

.. code-block:: python

   include('hardware/my_scope_hw.py')

   startup['camera_exposure_time'] = 0.05   # override one value
   filterdict['Empty-Alignment'] = 0        # add one entry

Only the user file may call ``include()``.  A hardware file that calls it raises
``NameError``, so a configuration is never more than two files deep and you never
have to follow a chain of includes to find out what a setting is.

Converting an existing config
-----------------------------

A single-file config is converted with:

.. code-block:: bash

   python -m mesoSPIM.src.utils.convert_config path/to/my_config.py

This writes ``my_config.py`` (the user file) and ``hardware/my_config_hw.py``
next to it.  The hardware file is the original, byte for byte, minus the five
session settings that move to the user file.  Before the files are written, the
converter loads the new pair and compares it against the original; if anything
differs it raises and writes nothing.  Pass ``-o OUTDIR`` to convert into a
different directory instead of in place.

.. warning::

   The converter proves that the *values* are unchanged.  It cannot test the
   instrument.  Check trigger lines, COM ports and travel limits before running
   a converted config on a microscope.

plugins
~~~~~~~

Controls where mesoSPIM looks for plugins and which image writer appears first
in the file-naming wizard.

.. code-block:: python

   plugins = {
       'path_list': [
            "../src/plugins",                # relative paths work
            "C:/a/different/plugin/location",
        ],
       'first_image_writer': 'MP_OME_Zarr_Writer',
        # other options: 'H5_BDV_Writer',
        #                'Tiff_Writer', 'Big_Tiff_Writer', 'RAW_Writer'
    }

``path_list`` adds extra directories that are scanned for image-writer,
image-processor, and filter-wheel plugins. Built-in plugins are always loaded
from the repository's plugin directories.

``first_image_writer`` only affects the ordering in the file-naming wizard. It
does not force a writer for all acquisitions.

Writer-specific settings are provided through additional top-level dictionaries
named after the writer itself, for example:

.. code-block:: python

   MP_OME_Zarr_Writer = {
       'ome_version': '0.5',
       'generate_multiscales': True,
       'compression': 'zstd',
       'compression_level': 5,
   }

These dictionaries are read by the selected writer at acquisition time. See
:doc:`file_formats` for every writer's available options and what they do.

Image processors are handled differently: they are configured in the
processor-chain dialog and persisted to ``processor_chain.json`` next to the
active microscope config file rather than through top-level config variables.

Filter-wheel plugins are selected by setting a plugin's ``name()`` as
``filterwheel_parameters['filterwheel_type']``. For example, the built-in
``LudlPlugin`` requires explicit connection and wait settings:

.. code-block:: python

   filterwheel_parameters = {
       'filterwheel_type': 'LudlPlugin',
       'COMport': 'COM3',
       'baudrate': 9600,
       'wait_until_done_delay': 0.2,
   }

The plugin-based Sutter Lambda 10 driver also requires wheel speed:

.. code-block:: python

   filterwheel_parameters = {
       'filterwheel_type': 'SutterPlugin',
       'COMport': 'COM3',
       'baudrate': 9600,
       'wheel_speed': 3,
       'wait_until_done_delay': 0.5,
   }

The baud rate must match the controller's serial-interface configuration;
Sutter Lambda 10 controllers typically use 9600.

FLI High Speed Filter Wheels use the configured position numbers directly:

.. code-block:: python

   filterwheel_parameters = {
       'filterwheel_type': 'FLI',
       'COMport': 'COM3',
       'baudrate': 9600,
       'wait_until_done_delay': 0.2,
   }

Set ``filterdict`` to the position numbering verified on the specific HS-625,
HS-1025, or HS-1032 wheel. Those mappings define the available positions. The
plugin sends zero-based positions 0 through 9 directly without an indexing
offset.

The established ``Demo``, ``Ludl``, ``Dynamixel``, ``Sutter``, and ``ZWO``
names continue to select their existing built-in drivers. See
:doc:`plugins` for the filter-wheel factory and runtime interfaces.

ui_options
~~~~~~~~~~

UI appearance and button visibility.

.. code-block:: python

   ui_options = {
       'dark_mode': True,
       'enable_x_buttons': True,
       'enable_y_buttons': True,
       'enable_z_buttons': True,
       'enable_f_buttons': True,
       'enable_f_zero_button': True,   # False for revolving objectives
       'enable_rotation_buttons': True,
       'enable_loading_buttons': True,
       'flip_XYZFT_button_polarity': (True, False, False, False, False),
       'button_sleep_ms_xyzft': (250, 0, 250, 0, 0),
       'window_pos': (0, 0),           # top-left corner of the main window
       'usb_webcam_ID': 0,             # None to disable
       'flip_auto_LR_illumination': False,
       'volume_viewer_autostart': True,  # open the Volume Viewer at Run; False: never; missing: ask
   }

logging_level
~~~~~~~~~~~~~

.. code-block:: python

   logging_level = 'INFO'   # 'DEBUG' for verbose; 'INFO' for production

acquisition_hardware
~~~~~~~~~~~~~~~~~~~~~

NI DAQ card line assignments.  Names must match exactly what NI MAX shows.

.. code-block:: python

   acquisition_hardware = {
       'master_trigger_out_line':      'PXI6259/port0/line1',
       'camera_trigger_source':        '/PXI6259/PFI0',
       'camera_trigger_out_line':      '/PXI6259/ctr0',
       'galvo_etl_task_line':          'PXI6259/ao0:3',  # Galvo-L, Galvo-R, ETL-L, ETL-R
       'galvo_etl_task_trigger_source':'/PXI6259/PFI0',
       'laser_task_line':              'PXI6733/ao0:3',  # lasers in wavelength order
       'laser_task_trigger_source':    '/PXI6259/PFI0',
   }

waveformgeneration
~~~~~~~~~~~~~~~~~~

.. code-block:: python

   waveformgeneration = 'NI'   # 'DemoWaveFormGeneration' for simulated mode

laser / laserdict
~~~~~~~~~~~~~~~~~

.. code-block:: python

   laser = 'NI'   # 'Demo' or 'NI'

   # Keys shown in the GUI; values are digital enable lines.
   # Must be in increasing wavelength order.
   laserdict = {
       '405 nm': 'PXI1Slot4/port0/line2',
       '488 nm': 'PXI1Slot4/port0/line3',
       '561 nm': 'PXI1Slot4/port0/line4',
       '638 nm': 'PXI1Slot4/port0/line5',
   }

   laser_blanking = 'images'   # 'images' or 'stacks'

shutter
~~~~~~~

.. code-block:: python

   shutter = 'NI'            # 'Demo' or 'NI'
   shutterswitch = False     # True: left = general shutter, right = L/R switch
   shutteroptions = ('Left', 'Right')
   shutterdict = {
       'shutter_left':  'PXI6259/port0/line0',
       'shutter_right': 'PXI6259/port2/line0',
   }

camera
~~~~~~

.. code-block:: python

   camera = 'HamamatsuOrca'   # 'DemoCamera', 'HamamatsuOrca', 'Photometrics', or 'PCO'

   # Example — Hamamatsu Orca Flash 4.0 V2/V3
   camera_parameters = {
       'x_pixels': 2048,
       'y_pixels': 2048,
       'x_pixel_size_in_microns': 6.5,
       'y_pixel_size_in_microns': 6.5,
       'subsampling': [1, 2, 4],
       'camera_id': 0,
       'sensor_mode': 12,         # 12 = progressive
       'defect_correct_mode': 2,
       'binning': '1x1',
       'readout_speed': 1,
       'trigger_active': 1,
       'trigger_mode': 1,
       'trigger_polarity': 2,     # positive pulse
       'trigger_source': 2,       # external
   }

   binning_dict = {'1x1': (1, 1), '2x2': (2, 2), '4x4': (4, 4)}

For Photometrics camera parameter examples, see ``demo_config.py``.

PCO pco.edge cameras run in lightsheet (CMOS line timing) mode. The rolling shutter
reads one line per ``startup['camera_line_interval']``, from the top sensor row to the
bottom, and each line is exposed for
``round(camera_exposure_time / camera_line_interval)`` line times. Both values are set
in ``startup`` only, like for the other cameras:

.. code-block:: python

   camera = 'PCO'

   # Example — PCO pco.edge 4.2 bi (USB 3.1), Benchtop at 5x
   camera_parameters = {
       'x_pixels': 2048,
       'y_pixels': 2048,
       'x_pixel_size_in_microns': 6.5,
       'y_pixel_size_in_microns': 6.5,
       'subsampling': [1, 2, 4],
       'binning': '1x1',                 # binning is not available in lightsheet mode
       'trigger': 'external exposure start & software trigger',
       'readout_direction': 'top bottom',  # 'inverse' is not supported by the pco.edge 4.2 bi USB
       'series_buffer_frames': 64,       # recorder fifo; when full, the camera misses triggers
   }

   binning_dict = {'1x1': (1, 1)}

   startup = {
       # ...
       'camera_exposure_time': 0.02,     # s; 169 line times = 19.94 ms
       'camera_line_interval': 0.000118, # s; slit 169 lines = 220 um at 5x
   }

Mount the camera so that its readout (sensor vertical) axis is parallel to the
light-sheet propagation, with the top sensor row where the ETL sweep starts. The
camera window shows frames transposed, so the beam then runs horizontally on screen
and the rolling shutter moves left to right. See the notes in
``config/examples/hardware/config_benchtop-cDAQ-ASI-PCOedge42bi_hw.py`` for a
live-mode check of the orientation.

**Known artifact: bright first sensor row in lightsheet mode.** On the pco.edge 4.2 bi
we tested (USB, serial 18500172), the first sensor row reads far above the rest of the
image in lightsheet mode, also with the laser off and the detection path covered. In
the camera window it shows as a bright column at the left edge. Dark frames
(``line time`` 0.118 ms, 169 lines exposure; median counts):

.. list-table::
   :header-rows: 1

   * - Mode
     - Image
     - Row 0
     - Row 1
     - Row 2
     - Row 3
     - Row 2047
   * - Normal rolling shutter, 20 ms
     - 103
     - 112
     - 109
     - 109
     - 109
     - 110
   * - Lightsheet mode
     - 179
     - 469
     - 316
     - 279
     - 257
     - 297

It does not come from stray light, the timestamp (off) or a defective row (normal
mode is clean). The cause is not known, and it may be specific to this camera unit.
The excess is the same in every frame, so dark-frame subtraction (dark frames taken in
lightsheet mode) removes it. The driver does not correct it.

microscope_parameters
~~~~~~~~~~~~~~~~~~~~~

Optional microscope-specific metadata that is copied into acquisition and snap
metadata sidecar files. These fields are descriptive only and do not change
instrument behavior.

.. code-block:: python

   microscope_parameters = {
       'name': 'Atlas mesoSPIM',
       'location': 'Imaging room 2.14',
       'instrument_id': 'MSPIM-01',
       'notes': 'Dual-sided setup with custom sample chamber',
       'objective': {
           'name': 'Olympus XLPLN10XSVMP',
           'model_number': '1-U2B933',
           'magnification': '10x',
           'numerical_aperture': 0.6,
           'working_distance_mm': 8.0,
           'immersion_medium': 'silicone oil',
           'design_refractive_index': 1.406,
           'coverglass_thickness_mm': 0.17,
       },
       'users': {
           'authorized': ['Doe, John', 'Doe, Jane', 'Chewbacca'],
           'owner': 'Leia Organa',
       },
    }

Top-level non-dictionary entries are written into a ``MICROSCOPE PARAMETERS``
block. Top-level dictionary entries are expanded one level deep into separate
blocks named after the key, for example ``objective`` -> ``OBJECTIVE`` and
``users`` -> ``USERS``.

Lists, tuples, and deeper nested dictionaries inside those blocks are written as
JSON-formatted values on a single line.

For backward compatibility, the legacy top-level ``objective_parameters``
dictionary is still supported. If ``microscope_parameters['objective']`` is not
present, mesoSPIM writes ``objective_parameters`` into an ``OBJECTIVE`` block.

volume_viewer
~~~~~~~~~~~

Optional. How much image data the :doc:`Volume Viewer <volume_viewer>` may keep at
hand, in megabytes. Leave the section out, or one of its entries, and the
viewer chooses from what the computer has: half of the graphics card it draws
on (at most 4000 MB) and an eighth of the computer's memory (at most 8000 MB).
When it cannot tell what the computer has, it keeps 1000 MB and 2000 MB, which
are safe on any computer.

.. code-block:: python

   volume_viewer = {
       'gpu_memory_MB': 4000,      # image data kept on the graphics card
       'system_memory_MB': 8000,   # image data kept in the computer's memory
   }

Set them yourself when the viewer's choice does not suit the computer: higher
on one with a very large graphics card, so that a large acquisition is drawn
in finer detail, or lower when another program needs the card. Keep
``gpu_memory_MB`` well below the memory the graphics card has, and leave room
in the computer's memory for the camera and the file writer.

The section also holds what the viewer needs for its preview, the picture it
builds while mesoSPIM's Live is on (see :doc:`volume_viewer`, "A preview"):

.. code-block:: python

   volume_viewer = {
       'preview': True,                           # False: the viewer ignores Live
       'preview_folder': 'D:/mesoSPIM_previews',  # where previews are saved; there is no default
       'preview_disk_limit_GB': 200,              # for all previews together
   }

* ``preview_folder`` must be set for a preview to be made. Each preview is
  saved there in a folder of its own. Choose a fast local drive with room to
  spare, and not the folder acquisitions are saved in. Without this entry
  Preview is dimmed on the viewer's switch.
* ``preview_disk_limit_GB`` is how much all previews together may take. Over
  it, the oldest preview is removed. Left out, it is 200. The operator can
  change the limit in the viewer's panel; that choice is kept in
  ``settings.json`` in the preview folder and then counts, whatever this entry
  says.
* ``preview`` switches the preview off when it is ``False``. Left out, it is on.

stages / zoom / ETL
~~~~~~~~~~~~~~~~~~~~

For stage, zoom motor, and ETL (electrically tunable lens) configuration
refer to the extensive comments and examples directly in ``demo_config.py``
and the
`mesoSPIM hardware wiki <https://github.com/mesoSPIM/mesoSPIM-hardware-documentation/wiki/mesoSPIM_configuration_file>`_.

The channel settings file (``startup['ETL_cfg_file']``, formerly the ETL config
file) can also store absolute F positions per laser and zoom (see
:doc:`user_guide`, *Channel settings*).  Whether they are used is set by:

.. code-block:: python

   startup = {
       ...
       'ETL_cfg_file' : 'config/etl_parameters/channel-parameters.csv',
       'load_f_from_channel_file' : False,  # True: offer stored F positions for confirmation
       ...
   }

``False`` (also when the key is missing) ignores stored F positions.  ``True``
offers a move to the stored F after a laser, zoom or file change, in a
confirmation dialog; F never moves without the user's OK.  The setting can be
changed at runtime with the **Load F positions** checkbox on the ETL tab.

**Soft stage limits.** ``stage_parameters['<axis>_min']`` / ``['<axis>_max']``
(``x``, ``y``, ``z``, ``f``, ``theta``; physical stage coordinates, not affected
by ZERO) are enforced in software for every stage type:

.. code-block:: python

   stage_parameters = {
       ...
       'x_max' : 25000,
       'x_min' : -25000,
       ...
       'limit_guard_um': 10,  # optional, default 10: gap kept to a limit by a shortened button move
   }

* Move buttons: a step that would cross a limit is shortened to stop
  ``limit_guard_um`` inside it (θ: at the limit); the status bar says so.  Fast
  repeated clicks are checked against where the axis is heading, not the last
  polled position.
* Moves to an absolute position, acquisition steps and scripts are never
  shortened: a move outside the limits is refused, and a running acquisition
  stops with an error.
* An acquisition list with any X, Y, Z start/end, F start/end or rotation
  outside the limits does not start; the warning lists row, value and limit.
* Every refusal is logged as a WARNING.

Mandatory dictionaries (v1.20+)
-------------------------------

Since release 1.20.0 the following empty dictionaries **must** be present even
if the corresponding feature is not used:

.. code-block:: python

   plugins = {}
   H5_BDV_Writer = {}
   MP_OME_Zarr_Writer = {}

Check the ``demo_config.py`` for the latest required keys.

The zoom tables are checked at startup and mesoSPIM-control refuses to start if
they cannot work, because ``pixelsize[zoom]`` is read while an acquisition is
running, where a missing key costs the whole run:

* ``zoomdict`` and ``pixelsize`` must have exactly the same keys;
* ``startup['zoom']`` must be one of those keys.

Switching between config files
------------------------------

If you have several setups or configurations, place each user file in
``mesoSPIM/config/`` and mesoSPIM-control will display a selection dialog on
startup.  Several user files may include the same hardware file — that is the
tidy way to keep, say, a 20 ms and a 200 ms exposure variant of one microscope
without duplicating its wiring.

Further reading
---------------

* `mesoSPIM hardware wiki — configuration file <https://github.com/mesoSPIM/mesoSPIM-hardware-documentation/wiki/mesoSPIM_configuration_file>`_
* ``mesoSPIM/config/hardware/demo_config_hw.py`` — heavily commented reference hardware file
* ``mesoSPIM/config/demo_config.py`` — the matching user file
* ``mesoSPIM/config/examples/demo_config_legacy.py`` — the same config in the old single-file format
* ``mesoSPIM/config/examples/`` — additional real-world examples
