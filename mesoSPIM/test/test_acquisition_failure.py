"""
An error during an acquisition list must not leave mesoSPIM looking stuck (2026-12-08: the OME-Zarr
writer could not create its shared-memory ring, WinError 1450; the traceback reached only the
console, the log just ended and the GUI kept showing 'Preparing camera: Allocating memory').

Core.start() now logs the traceback, shows a warning, cleans up as Stop does and emits sig_finished.
Stub Core, no hardware, no GUI.

Run: python -m pytest mesoSPIM/test/test_acquisition_failure.py
"""
import logging
import os
import time
import types

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt5 import QtWidgets

from mesoSPIM.src.mesoSPIM_Core import mesoSPIM_Core

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

WIN_ERROR = OSError(1450, 'Insufficient system resources exist to complete the requested service')


class Signal:
    def __init__(self, calls=None, name=None):
        self.calls, self.name, self.emitted = calls, name, []

    def emit(self, *a):
        self.emitted.append(a)
        if self.calls is not None:
            self.calls.append(self.name)


class AcqList(list):
    def check_for_nonexisting_folders(self): return []
    def check_for_existing_filenames(self): return []
    def check_for_duplicated_filenames(self): return []
    def check_filename_extensions(self): return []
    def check_for_too_long_paths(self, cfg): return []
    def get_image_count(self): return 10 * len(self)


def make_core(fail_at=1, fail_in_cleanup=()):
    '''A stub Core whose prepare_acquisition raises WIN_ERROR at acquisition number fail_at
    (None: never). Cleanup steps named in fail_in_cleanup raise too.'''
    calls = []
    core = types.SimpleNamespace(calls=calls, cfg=None, stopflag=False, state={'state': 'run_acquisition_list'})

    def rec(name, result=None):
        def f(*a, **k):
            calls.append(name)
            if name in fail_in_cleanup:
                raise RuntimeError(f'{name} broke too')
            return result
        return f

    for name in ('sig_finished', 'sig_warning', 'sig_status_message', 'sig_state_request',
                 'sig_end_image_series', 'sig_update_gui_from_state'):
        setattr(core, name, Signal(calls, name))
    core.get_free_disk_space = lambda acq_list: 10 ** 12
    core.get_required_disk_space = lambda acq_list: 1
    core.check_motion_limits = lambda acq_list: []
    core.save_acquisition_table = rec('save_table')
    core.laserenabler = types.SimpleNamespace(disable_all=rec('laser_off'))
    core.close_shutters = rec('close_shutters')
    core.stop = rec('stop')
    core.close_image_series = rec('close_image_series')
    core._wait_for_end_image_series = rec('wait_end')
    core.send_status_message_to_gui = rec('status')
    core.close_acquisition_list = rec('close_acquisition_list')

    def prepare(acq, acq_list):
        calls.append(f'prepare {acq["filename"]}')
        if fail_at is not None and acq_list.index(acq) == fail_at:
            raise WIN_ERROR

    core.prepare_acquisition = prepare
    core.run_acquisition = lambda acq, acq_list: calls.append(f'run {acq["filename"]}')

    def close(acq, acq_list):
        calls.append(f'close {acq["filename"]}')
        core.acquisition_count += 1

    core.close_acquisition = close
    for name in ('prepare_acquisition_list', 'run_acquisition_list', '_fail_acquisition_list'):
        setattr(core, name, getattr(mesoSPIM_Core, name).__get__(core))
    return core


def run(core, n=3):
    acq_list = AcqList({'filename': f'tile{i}.ome.zarr'} for i in range(n))
    core.state['acq_list'] = acq_list
    mesoSPIM_Core.start(core, row=None)
    return acq_list


def test_an_error_is_logged_shown_and_the_run_ends(caplog):
    core = make_core(fail_at=1)
    with caplog.at_level(logging.ERROR):
        run(core)

    # the list stopped at the failing tile
    assert 'prepare tile1.ome.zarr' in core.calls
    assert 'prepare tile2.ome.zarr' not in core.calls
    assert 'close_acquisition_list' not in core.calls

    # the traceback is in the log, with the tile it happened at
    rec = next(r for r in caplog.records if 'Acquisition list failed' in r.getMessage())
    assert rec.exc_info is not None and rec.exc_info[1] is WIN_ERROR
    assert 'acquisition 2 of 3: tile1.ome.zarr' in rec.getMessage()

    # the user is told, and the GUI is released exactly once
    (message,), = core.sig_warning.emitted
    assert 'Insufficient system resources' in message and 'tile1.ome.zarr' in message
    assert len(core.sig_finished.emitted) == 1
    assert core.sig_state_request.emitted == [({'state': 'idle'},)]

    # cleaned up as Stop does: lasers off, stop, DAQ tasks closed, series ended for this tile
    for step in ('laser_off', 'close_shutters', 'stop', 'close_image_series', 'wait_end'):
        assert step in core.calls
    assert core.calls.index('stop') < core.calls.index('sig_end_image_series')
    assert core.sig_end_image_series.emitted[0][0]['filename'] == 'tile1.ome.zarr'
    assert core.calls.index('sig_warning') < core.calls.index('sig_finished')


def test_a_failing_cleanup_step_does_not_skip_the_rest(caplog):
    core = make_core(fail_at=0, fail_in_cleanup=('laser_off', 'close_image_series', 'wait_end'))
    with caplog.at_level(logging.ERROR):
        run(core)
    for step in ('close_shutters', 'stop', 'sig_end_image_series', 'sig_warning', 'sig_finished'):
        assert step in core.calls
    failed = [r.getMessage() for r in caplog.records if 'After the failed acquisition' in r.getMessage()]
    assert len(failed) == 3


def test_an_error_before_the_first_tile_does_not_end_a_series():
    core = make_core(fail_at=None)
    core.prepare_acquisition_list = lambda acq_list: (_ for _ in ()).throw(ValueError('bad list'))
    run(core)
    assert 'sig_end_image_series' not in core.calls
    assert 'close_image_series' not in core.calls
    (message,), = core.sig_warning.emitted
    assert 'ValueError: bad list' in message
    assert len(core.sig_finished.emitted) == 1


def test_a_successful_run_is_unchanged():
    core = make_core(fail_at=None)
    run(core)
    assert core.calls.count('close_acquisition_list') == 1
    assert core.sig_warning.emitted == []
    assert 'stop' not in core.calls


def test_wait_for_end_image_series_can_give_up():
    core = types.SimpleNamespace(_camera_end_done=True, _writer_end_done=False)
    t0 = time.monotonic()
    with pytest.raises(TimeoutError, match='writer_done=False'):
        mesoSPIM_Core._wait_for_end_image_series(core, timeout_s=10, give_up_s=0.3)
    assert time.monotonic() - t0 < 5
