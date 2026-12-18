"""
mesoSPIM user configuration, converted from the single-file format.

The microscope itself is described in hardware/demo_config_hw.py: camera, stages, lasers, filters,
objectives, DAQ lines, writer defaults. Change that file when the instrument changes.

Here, keep only what differs for your session. Anything assigned below the include()
line overrides the hardware file, e.g.:

    startup['camera_exposure_time'] = 0.05
    filterdict['Empty-Alignment'] = 0
"""
config_format = 2

include('hardware/demo_config_hw.py')

startup.update({
    'state': 'init',
    'folder': 'D:/tmp/',
    'snap_folder': 'D:/tmp/',
    'file_prefix': '',
    'file_suffix': '000001',
})

# The demo camera shows a made-up specimen in Live, placed in space: driving the stage
# shows another part of it. This is for trying the Volume Viewer's preview without a
# microscope. Set it to False to get the moving stripes back.
camera_parameters['demo_specimen'] = True

# The Volume Viewer builds a preview while Live is on, and saves it here. Without a
# 'preview_folder' no preview is made. 'preview_disk_limit_GB' is how much all previews
# together may take; over it the oldest is removed.
volume_viewer = {
    'preview': True,
    'preview_folder': 'D:/tmp/mesoSPIM_previews',
    'preview_disk_limit_GB': 200,
}
