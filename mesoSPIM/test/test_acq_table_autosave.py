'''The acquisition table is saved beside the dataset when an acquisition list starts.'''
import csv
import os
import types

import pytest

from mesoSPIM.src.utils.acquisitions import Acquisition, AcquisitionList, dataset_stem, with_time_index
from mesoSPIM.src.utils.models import AcquisitionModel
from mesoSPIM.src.mesoSPIM_Core import mesoSPIM_Core


def make_list(folder):
    a = Acquisition()
    a['folder'] = str(folder)
    a['filename'] = 'my sample.h5'
    b = Acquisition()
    b['folder'] = str(folder)
    b['filename'] = 'my sample.h5'
    b['laser'] = '561 nm'
    b['z_step'] = 7.5
    return AcquisitionList([a, b])


def test_table_path_is_named_after_first_dataset(tmp_path):
    acq_list = make_list(tmp_path)
    assert acq_list.table_path() == os.path.realpath(tmp_path / 'my_sample_acq_table.csv')


@pytest.mark.parametrize('filename, stem', [
    ('Sample.h5', 'Sample'),
    ('Sample.ome.zarr', 'Sample'),
    ('Sample.TIFF', 'Sample'),
    ('Sample.raw', 'Sample'),
    ('Sample.btf', 'Sample'),
    ('Sample.ome_Time003.zarr', 'Sample'),
    ('Sample_Time003.h5', 'Sample'),
    ('Mouse.v2.h5', 'Mouse.v2'),
    ('Mouse_Time2h.tif', 'Mouse_Time2h'),
])
def test_dataset_stem_drops_file_endings(filename, stem):
    assert dataset_stem(filename) == stem


def test_saved_table_loads_back(tmp_path):
    acq_list = make_list(tmp_path)
    path = acq_list.table_path()
    acq_list.save_csv(path)

    # loadModel only needs the Qt reset signals and the table attribute
    model = types.SimpleNamespace(modelAboutToBeReset=types.SimpleNamespace(emit=lambda: None),
                                  modelReset=types.SimpleNamespace(emit=lambda: None))
    AcquisitionModel.loadModel(model, path)
    assert len(model._table) == 2
    assert model._table[1]['laser'] == '561 nm'
    assert model._table[1]['z_step'] == 7.5
    assert model._table[0]['filename'] == 'my sample.h5'


def test_core_saves_table_and_survives_failure(tmp_path):
    core = types.SimpleNamespace(timelapse_active=False)
    acq_list = make_list(tmp_path)
    mesoSPIM_Core.save_acquisition_table(core, acq_list)
    assert os.path.isfile(acq_list.table_path())

    # A folder that does not exist: logged, not raised
    mesoSPIM_Core.save_acquisition_table(core, make_list(tmp_path / 'missing'))


def test_time_lapse_keeps_one_table_without_time_marks(tmp_path):
    core = types.SimpleNamespace(timelapse_active=True, timelapse_table_saved=False)
    for t in range(3):
        acq_list = make_list(tmp_path)
        for acq in acq_list:
            acq['filename'] = with_time_index(acq['filename'], t)
        mesoSPIM_Core.save_acquisition_table(core, acq_list)

    assert sorted(os.listdir(tmp_path)) == ['my_sample_acq_table.csv']
    with open(tmp_path / 'my_sample_acq_table.csv') as file:
        rows = list(csv.DictReader(file))
    assert [row['filename'] for row in rows] == ['my sample.h5', 'my sample.h5']
