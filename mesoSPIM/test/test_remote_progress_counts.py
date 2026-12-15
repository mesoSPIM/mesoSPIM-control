"""
get_progress must report the plane and acquisition counts of a running acquisition list
(2026-12-15: they were always null, because get_progress read state keys that nothing sets;
the Core reports progress only through sig_progress).

Core.send_progress() now keeps its last dict in core.last_progress, prepare_acquisition_list()
clears it, and get_progress reads the counts from it. Stub Core, no hardware, no GUI.

Run: python -m pytest mesoSPIM/test/test_remote_progress_counts.py
"""
import os
import types

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from mesoSPIM.src.mesoSPIM_Core import mesoSPIM_Core
from mesoSPIM.src.remote_control import commands  # noqa: F401  registers the commands
from mesoSPIM.src.remote_control.dispatcher import COMMANDS, dispatch


class Signal:
    def __init__(self):
        self.emitted = []

    def emit(self, value):
        self.emitted.append(value)


def stub_core():
    return types.SimpleNamespace(
        state={'state': 'run_acquisition_list'},
        sig_progress=Signal(),
        last_progress=None,
        _remote_session={'operation': None, 'counter': 0},
    )


def progress(core):
    return dispatch(core, COMMANDS['get_progress'], {})


def test_counts_are_null_before_a_list_reports():
    counts = progress(stub_core())
    for key in ('current_plane', 'total_planes', 'current_acquisition', 'total_acquisitions',
                'images_done', 'total_images'):
        assert counts[key] is None


def test_counts_follow_send_progress():
    core = stub_core()
    # Third acquisition (0-based 2) of 8, plane 1005 of 2000, 5005 of 16000 images overall
    mesoSPIM_Core.send_progress(core, 2, 8, 1005, 2000, 16000, 5005, '00:30:00', '01:06:00')
    assert core.sig_progress.emitted, 'the GUI signal still fires'
    counts = progress(core)
    assert counts['state'] == 'run_acquisition_list'
    assert counts['current_plane'] == 1005
    assert counts['total_planes'] == 2000
    assert counts['current_acquisition'] == 3
    assert counts['total_acquisitions'] == 8
    assert counts['images_done'] == 5005
    assert counts['total_images'] == 16000
    assert counts['time_remaining'] == '01:06:00'


def test_a_new_list_clears_the_old_counts():
    core = stub_core()
    mesoSPIM_Core.send_progress(core, 7, 8, 2000, 2000, 16000, 16000, '01:36:00', '00:00:00')
    acq_list = type('L', (list,), {'get_image_count': lambda self: 400})([1, 2])
    mesoSPIM_Core.prepare_acquisition_list(core, acq_list)
    assert progress(core)['current_plane'] is None
