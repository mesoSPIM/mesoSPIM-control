"""
The MP_OME_Zarr_Writer: one store per tile and channel, written by a process of its own.

Run from the repository root:
    python -m pytest mesoSPIM/test/test_omezarr_mp_writer.py

Needs numpy, zarr>=3, psutil and indexed (what the writer itself needs); no Qt, no hardware.
"""
import os
from types import SimpleNamespace

import numpy as np
import pytest

zarr = pytest.importorskip("zarr")

from mesoSPIM.src.plugins.ImageWriterApi import WriteRequest, WriteImage, FinalizeImage
from mesoSPIM.src.plugins.ImageWriters.OmeZarrWriterMP import OMEZarrWriterMP
from mesoSPIM.src.utils.acquisitions import Acquisition, AcquisitionList, stack_origin_um

NO_FLIP = SimpleNamespace(ui_options={})  # a configuration that flips no stage axis

PLANES, Y, X = 12, 256, 192         # frames arrive as (X, Y), as in test_omezarr_tczyx_writer.py
CONFIG = {'ome_version': '0.5', 'shards': None, 'base_chunks': (4, 64, 64), 'target_chunks': (4, 32, 32),
          'write_big_stitcher_xml': False}


def test_a_stack_is_written_and_names_its_channel(tmp_path):
    """open() hands the writer process the channel's name and colour. It once used a name it
    no longer defined, so every acquisition with this writer failed at its first stack."""
    acq = Acquisition(z_start=0.0, z_end=5.0 * (PLANES - 1), z_step=5.0, planes=PLANES, laser='488 nm',
                      filter='Empty', zoom='1x', shutterconfig='Left', folder=str(tmp_path),
                      filename='Sample.ome.zarr', image_writer_plugin=OMEZarrWriterMP.name())
    acq_list = AcquisitionList([acq])
    request = WriteRequest(
        uri=os.path.join(acq['folder'], acq['filename']), shape=(PLANES, Y, X), dtype='uint16', axes='ZYX',
        x_res=1.0, y_res=1.0, z_res=5.0, num_tiles=1, num_channels=1, num_rotations=1, num_shutters=1,
        acq=acq, acq_list=acq_list, origin_um=stack_origin_um(acq, NO_FLIP), writer_config_file_values=CONFIG,
    )
    writer = OMEZarrWriterMP()
    writer.open(request)
    for z in range(PLANES):
        writer.write_frame(WriteImage(
            image=np.full((X, Y), z + 1, dtype=np.uint16), current_image_counter=z, tile_number=0,
            laser=acq['laser'], shutter=acq['shutterconfig'], rot=acq['rot'],
            x_res=1.0, y_res=1.0, z_res=5.0, acq=acq, acq_list=acq_list,
        ))
    writer.finalize(FinalizeImage(acq=acq, acq_list=acq_list))
    writer._wait_for_background_writers()

    stores = list((tmp_path / 'Sample.ome.zarr').glob('*.ome.zarr'))
    assert len(stores) == 1, stores
    group = zarr.open_group(stores[0], mode='r')
    data = np.asarray(group['0'])
    assert data.shape == (PLANES, X, Y)
    assert [int(plane.max()) for plane in data] == list(range(1, PLANES + 1))
    channels = group.attrs['ome']['omero']['channels']
    assert [channel['label'] for channel in channels] == ['488']
