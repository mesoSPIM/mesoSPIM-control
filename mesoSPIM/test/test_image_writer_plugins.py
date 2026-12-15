"""
The registered image writer plugins, the lookup by name, and the config warnings for the
removed single-core OME-Zarr writer.

Run from the mesoSPIM/ directory:  python -m pytest test/test_image_writer_plugins.py -q
"""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest

from mesoSPIM.src.plugins import manager
from mesoSPIM.src.plugins.utils import (
    get_image_writer_plugins, get_image_writer_from_name, get_image_writer_class_from_name,
    resolve_image_writer_name,
)
from mesoSPIM.src.utils.config_loader import load_config_from_file, retired_writer_warnings

CONFIG_DIR = Path(__file__).resolve().parents[1] / 'config'


@pytest.fixture(scope='module', autouse=True)
def registry():
    return manager.PluginRegistry(SimpleNamespace())


def test_single_core_ome_zarr_writer_is_gone():
    names = [w['name'] for w in get_image_writer_plugins()]
    assert 'MP_OME_Zarr_Writer' in names
    assert 'OME_Zarr_Writer' not in names


def test_retired_name_gives_the_multiprocess_writer():
    """Acquisition lists saved before the removal still name 'OME_Zarr_Writer'."""
    assert resolve_image_writer_name('OME_Zarr_Writer') == 'MP_OME_Zarr_Writer'
    assert resolve_image_writer_name('Tiff_Writer') == 'Tiff_Writer'
    assert get_image_writer_from_name('OME_Zarr_Writer')['name'] == 'MP_OME_Zarr_Writer'
    assert get_image_writer_class_from_name('OME_Zarr_Writer').name() == 'MP_OME_Zarr_Writer'


def test_config_with_single_core_writer_settings_warns():
    cfg = SimpleNamespace(OME_Zarr_Writer={'async_finalize': True},
                          plugins={'first_image_writer': 'OME_Zarr_Writer'},
                          MP_OME_Zarr_Writer={'async_finalize': False, 'compression': 'zstd'})
    warnings = retired_writer_warnings(cfg)
    assert len(warnings) == 3
    assert "'OME_Zarr_Writer' dictionary" in warnings[0]
    assert 'first_image_writer' in warnings[1]
    assert 'async_finalize' in warnings[2]


def test_demo_config_has_no_single_core_writer_settings():
    cfg = load_config_from_file(CONFIG_DIR / 'demo_config.py')
    assert retired_writer_warnings(cfg) == []
    assert retired_writer_warnings(load_config_from_file(CONFIG_DIR / 'examples' / 'demo_config_legacy.py')) == []


# -- the maximum projection's file name (2026-12-15: 'MAX_x.tif.tif' beside a TIFF run) --------

def test_mip_path_drops_the_data_files_own_ending():
    from mesoSPIM.src.plugins.ImageWriterApi import mip_path
    assert mip_path('F:/TEST/test_tiff_Tile0_Ch488.tif') == 'F:/TEST/MAX_test_tiff_Tile0_Ch488.tif'
    assert mip_path('F:/TEST/Brain.tiff') == 'F:/TEST/MAX_Brain.tif'
    assert mip_path('F:/TEST/Brain.ome.tif') == 'F:/TEST/MAX_Brain.tif'
    assert mip_path('F:/TEST/Brain.raw') == 'F:/TEST/MAX_Brain.tif'
    assert mip_path('F:/TEST/Brain.h5', '_s3-t0') == 'F:/TEST/MAX_Brain_s3-t0.tif'
    assert mip_path('F:/TEST/no_ending') == 'F:/TEST/MAX_no_ending.tif'


@pytest.mark.parametrize('module, uri, expected', [
    ('TiffWriter', 'F:/TEST/run_Tile0_Ch488.tif', 'F:/TEST/MAX_run_Tile0_Ch488.tif'),
    ('BigTiffWriter', 'F:/TEST/run_Tile0_Ch488.btf', 'F:/TEST/MAX_run_Tile0_Ch488.tif'),
])
def test_tiff_writers_name_one_tif_ending_for_the_projection(module, uri, expected):
    import importlib
    writer = importlib.import_module(f'mesoSPIM.src.plugins.ImageWriters.{module}').TiffWriter()
    writer.req = SimpleNamespace(uri=uri)
    writer.metadata_file_info  # a property: reading it sets the paths
    assert writer.MIP_path == expected
