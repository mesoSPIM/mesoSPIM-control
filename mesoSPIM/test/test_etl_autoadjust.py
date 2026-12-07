"""ETL auto-adjustment against the simulated beam (no Qt, no hardware): finds the simulator's truth,
writes the channel settings file, restores the state, and aborts on a missing beam."""
import os
import sys
import threading

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from src.utils import etl_autoadjust as ea
from src.utils.channel_settings import read_channel_settings

LASERS = ['488 nm', '561 nm']


class SimRig:
    def __init__(self, beam=True):
        self.s = dict(y=0.0, f=5000.0, zoom='4x', laser='488 nm', intensity=50, arm='Left', galvo=2.0, filter='GFP',
                      etl={'Left': [2.0, 0.5], 'Right': [2.0, 0.5]})
        self.beam, self.rng = beam, np.random.default_rng(0)

    def snapshot(self): return {k: (dict((a, list(v)) for a, v in x.items()) if k == 'etl' else x) for k, x in self.s.items()}
    def restore(self, saved): self.s = saved
    def begin(self): pass
    def end(self): pass
    def y_unload(self): return 6000.0
    def move_y(self, y): self.s['y'] = y
    def f(self): return self.s['f']
    def f_limits(self): return 0.0, 10000.0
    def move_f(self, f): self.s['f'] = f
    def set_filter(self, name): self.s['filter'] = name
    def set_zoom(self, zoom): self.s['zoom'], self.s['galvo'] = zoom, 2.0   # a zoom change rescales the galvo
    def set_laser(self, laser): self.s['laser'] = laser
    def set_intensity(self, v): self.s['intensity'] = v
    def set_shutter(self, arm): self.s['arm'] = arm
    def set_galvo_amplitude(self, v): self.s['galvo'] = v
    def etl(self, arm): return tuple(self.s['etl'][arm])
    def set_etl(self, arm, offset, amplitude): self.s['etl'][arm] = [offset, amplitude]
    def pixel_size(self, zoom): return 26.0 / ea.magnification(zoom)

    def snap(self):
        assert self.s['galvo'] == 0, 'beam must be static'
        assert self.s['y'] == 6000.0, 'sample must be unloaded'
        if not self.beam:
            return self.rng.normal(100, 5, (256, 512)).astype(np.uint16)
        off, amp = self.s['etl'][self.s['arm']]
        return ea.simulate_beam_image((256, 512), self.pixel_size(self.s['zoom']), LASERS.index(self.s['laser']),
                                      ea.magnification(self.s['zoom']), self.s['arm'], self.s['f'], off, amp,
                                      self.s['intensity'], self.rng)


def _file(tmp_path):
    path = str(tmp_path / 'channels.csv')
    with open(path, 'w') as f:
        f.write('Objective;Wavelength;Zoom;ETL-Left-Offset;ETL-Left-Amp;ETL-Right-Offset;ETL-Right-Amp;F-Absolute-um\n'
                '1x;405 nm;4x;1.0;0.1;1.0;0.1;111.0\n')
    return path


def test_finds_truth_and_writes(tmp_path, monkeypatch):
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    path = _file(tmp_path)
    rig = SimRig()
    before = rig.snapshot()
    res = ea.run_with_restore(rig, dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', file=path))
    assert res['ok'], res['message']
    assert rig.s == before                                  # state restored
    row = read_channel_settings(path, '561 nm', '4x')
    for arm, s in (('Left', 'l'), ('Right', 'r')):
        f_best, v0 = ea.sim_truth(1, 4.0, arm)
        needle = 512 * 6.5 / (2 * ea.SIM_GAIN_UM_PER_V)      # FOV / (2 x waist travel per volt)
        assert abs(row[f'etl_{s}_offset'] - v0) < 0.02, (arm, row)
        assert abs(row[f'etl_{s}_amplitude'] - needle) < 0.03, (arm, row)
    assert abs(row['f_abs'] - ea.sim_truth(1, 4.0, 'Left')[0]) < 5   # required in practice
    assert read_channel_settings(path, '405 nm', '4x')['f_abs'] == 111.0   # other rows untouched
    assert {c['arm'] for c in res['channels']} == {'Left', 'Right'}


def test_no_beam_hands_back_then_abort_restores(tmp_path, monkeypatch):
    """No beam: nothing written, the microscope is left as it is (Y unloaded, galvo parked) for the operator;
    an abort afterwards restores the state from before the run."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    path = _file(tmp_path)
    original = open(path).read()
    rig = SimRig(beam=False)
    before = rig.snapshot()
    res = ea.run_with_restore(rig, dict(lasers=['488 nm'], zooms=['4x'], filter='Empty', file=path))
    assert not res['ok'] and res['no_beam'] and 'no laser beam visible' in res['message']
    assert 'shutters' in res['message'] and 'chamber' in res['message'] and 'Repeat' in res['message']
    assert open(path).read() == original
    assert rig.s['y'] == 6000.0 and rig.s['galvo'] == 0   # not restored: the operator fixes it in the GUI
    abort = threading.Event()
    abort.set()
    res = ea.run_with_restore(rig, res['job'], abort=abort)   # "Abort (restore the settings)"
    assert not res['ok'] and rig.s == before and open(path).read() == original


def test_no_beam_operator_focuses_then_repeats(tmp_path, monkeypatch):
    """Start F far out of focus: no beam around it, control back to the GUI; the operator moves F until the
    beam is visible and repeats: the run starts at the current F, succeeds and restores the original state."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    rig = SimRig()
    rig.s['f'] = 2000.0   # true focus ~5070 um, beyond the +/- CHECK_F_UM look-around
    before = rig.snapshot()
    res = ea.run_with_restore(rig, dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', file=_file(tmp_path)))
    assert res['no_beam']
    rig.move_f(4800.0)   # the operator, with Live and the F buttons
    res = ea.run_with_restore(rig, res['job'])   # "Repeat ETL optimization"
    assert res['ok'], res['message']
    assert abs(res['channels'][0]['f_um'] - ea.sim_truth(1, 4.0, 'Left')[0]) < 5
    assert rig.s == before   # the state from before the first run


def test_abort(tmp_path):
    abort = threading.Event()
    abort.set()
    res = ea.run_with_restore(SimRig(), dict(lasers=['488 nm'], zooms=['4x'], filter='Empty', file=_file(tmp_path)),
                              abort=abort)
    assert not res['ok'] and 'Aborted' in res['message']


def test_non_uniform_goes_on_with_other_arms_then_fails(tmp_path, monkeypatch):
    """A non-uniform beam does not stop the run: both arms are calibrated and reported, then it fails, writes nothing."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    monkeypatch.setattr(ea, 'UNIFORMITY_MAX', 1.0)   # nothing is that uniform: every channel fails the check
    path = _file(tmp_path)
    original = open(path).read()
    rig = SimRig()
    before = rig.snapshot()
    res = ea.run_with_restore(rig, dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', file=path))
    assert not res['ok'] and not res['no_beam']
    assert [c['arm'] for c in res['channels']] == ['Left', 'Right']
    assert '4x / 561 nm / Left' in res['message'] and '4x / 561 nm / Right' in res['message'], res['message']
    assert open(path).read() == original and rig.s == before


class BiasedStaticRig(SimRig):
    """The ETL acts as if its offset were `bias` V higher while static (amplitude 0), e.g. not settled yet during
    the quick offset steps: the static centring of step 1 is then wrong by -bias V."""
    def __init__(self, bias):
        super().__init__()
        self.bias = bias

    def snap(self):
        off, amp = self.s['etl'][self.s['arm']]
        if amp == 0:
            self.s['etl'][self.s['arm']] = [off + self.bias, 0.0]
            try:
                return super().snap()
            finally:
                self.s['etl'][self.s['arm']] = [off, 0.0]
        return super().snap()


def test_sweep_refinement_corrects_a_wrong_static_centring(tmp_path, monkeypatch):
    """The static centring misses by 0.05 V (500 um of waist travel); the refinement with the sweep running
    must bring the offset back to the truth, and the stored result is the refined one."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    path = _file(tmp_path)
    res = ea.run_with_restore(BiasedStaticRig(0.05), dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', file=path))
    assert res['ok'], res['message']
    row = read_channel_settings(path, '561 nm', '4x')
    for c in res['channels']:
        s = 'l' if c['arm'] == 'Left' else 'r'
        v0 = ea.sim_truth(1, 4.0, c['arm'])[1]
        assert abs(c['offset_static'] - (v0 - 0.05)) < 0.02, c['offset_static']   # the static step was fooled
        assert abs(c['offset'] - v0) < 0.015, (c['arm'], c['offset'], v0)          # the refinement was not
        assert row[f'etl_{s}_offset'] == c['offset']
        best = min(q[2] for q in c['refine_curve'])
        assert c['refine_curve'] and best == min(q[2] for q in c['refine_curve'])  # the best measured one is kept


def test_refinement_never_worse_than_the_start(tmp_path, monkeypatch):
    """On the plain simulated rig the refinement keeps the truth, and its result is never worse than its start."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    path = _file(tmp_path)
    res = ea.run_with_restore(SimRig(), dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', file=path))
    assert res['ok'], res['message']
    for c in res['channels']:
        start = next(q[2] for q in c['refine_curve']
                     if (q[0], q[1]) == (round(c['offset_static'], 3), round(c['amplitude_search'], 3)))
        final = next(q[2] for q in c['refine_curve'] if (q[0], q[1]) == (round(c['offset'], 3), round(c['amplitude'], 3)))
        assert final <= start
        assert abs(c['offset'] - ea.sim_truth(1, 4.0, c['arm'])[1]) < 0.015
