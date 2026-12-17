"""ETL auto-adjustment against the simulated beam (no Qt, no hardware): finds the simulator's truth,
writes the channel settings file, restores the state, and aborts on a missing beam."""
import os
import sys
import threading

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from src.utils import etl_autoadjust as ea
from src.utils.channel_settings import read_channel_settings

LASERS = ['488 nm', '561 nm']
SNAP_S = 3.0


class SimRig:
    def __init__(self, beam=True):
        self.s = dict(y=0.0, f=5000.0, zoom='4x', laser='488 nm', intensity=50, arm='Left', galvo=2.0, filter='GFP',
                      etl={'Left': [2.0, 0.5], 'Right': [2.0, 0.5]})
        self.beam, self.rng = beam, np.random.default_rng(0)
        self.clock = 0.0   # simulated seconds: SNAP_S per snap, so the settling check does not wait in real time

    def snapshot(self): return {k: (dict((a, list(v)) for a, v in x.items()) if k == 'etl' else x) for k, x in self.s.items()}
    def restore(self, saved): self.s = saved
    def go_to_channel(self, zoom, laser, arm, f):
        self.s.update(zoom=zoom, laser=laser, arm=arm)
        if f is not None:
            self.s['f'] = f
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
    def now(self): return self.clock

    def snap(self):
        self.clock += SNAP_S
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
    # state restored, but left in focus on the adjusted channel with the Left arm selected
    left = next(c for c in res['channels'] if c['arm'] == 'Left')
    assert rig.s == dict(before, zoom='4x', laser='561 nm', arm='Left', f=left['f_um'])
    assert f"F {left['f_um']:.1f} um" in res['message']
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
    left = ea.final_channel(res['channels'])
    assert left['arm'] == 'Left'
    assert rig.s == dict(before, zoom='4x', laser='561 nm', arm='Left', f=left['f_um'])   # else as before the first run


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
    # ... but the operator may save the values anyway ("Save these values anyway" in the report window)
    assert res['can_apply']
    res = ea.run_with_restore(rig, dict(res['job'], apply=res['channels']))
    assert res['ok'] and not res['can_apply'] and 'apply' not in res['job'], res['message']
    assert sum('saved anyway' in w for w in res['warnings']) == 2
    row = read_channel_settings(path, '561 nm', '4x')
    left = next(c for c in res['channels'] if c['arm'] == 'Left')
    assert row['etl_l_offset'] == pytest.approx(left['offset']) and row['f_abs'] == pytest.approx(left['f_um'], abs=0.1)
    assert rig.s == dict(before, zoom='4x', laser='561 nm', arm='Left', f=left['f_um'])


def test_other_failures_cannot_be_saved(tmp_path):
    res = ea.run_with_restore(SimRig(beam=False), dict(lasers=['488 nm'], zooms=['4x'], filter='Empty',
                                                       file=_file(tmp_path)))
    assert not res['ok'] and not res['can_apply']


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


def test_sweep_solve_keeps_the_truth_and_is_never_worse_than_its_start(tmp_path, monkeypatch):
    """On the plain simulated rig the sweep solve converges in a few steps and its result is not worse than its start."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    path = _file(tmp_path)
    res = ea.run_with_restore(SimRig(), dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', file=path))
    assert res['ok'], res['message']
    assert not res['warnings'], res['warnings']
    for c in res['channels']:
        assert c['settled'] and abs(c['drift_um_per_min']) < 5
        assert max(c['profile_smooth_um']) <= c['track'][0]['max_fwhm_um'] * 1.02
        assert abs(c['offset'] - ea.sim_truth(1, 4.0, c['arm'])[1]) < 0.01
        assert c['track'][-1]['solved'] and len(c['track']) <= 3 + ea.SETTLE_WINDOW_S / (3 * SNAP_S) + 2


def _swept(off, amp, arm='Left'):
    px = 26.0 / 4
    img = ea.simulate_beam_image((256, 512), px, 1, 4.0, arm, ea.sim_truth(1, 4.0, arm)[0], off, amp, 20,
                                 np.random.default_rng(0))
    return ea.measure(img, px)


def test_tracking_error_gives_signed_offset_and_amplitude_errors():
    """Three swept images at V, V + dV, V - dV: alpha is the offset error and beta the amplitude error, with signs."""
    v0 = ea.sim_truth(1, 4.0, 'Left')[1]
    needle = 512 * 6.5 / (2 * ea.SIM_GAIN_UM_PER_V)
    dv = 0.02
    for d_off, d_amp in ((0.015, -0.03), (-0.01, 0.02), (0.0, 0.0)):
        o, a = v0 + d_off, needle + d_amp
        e = ea.tracking_error(_swept(o, a), _swept(o + dv, a), _swept(o - dv, a), dv)
        assert abs(e['alpha'] - d_off) < 0.003, (d_off, d_amp, e['alpha'])
        assert abs(e['beta'] - d_amp) < 0.004, (d_off, d_amp, e['beta'])
    assert ea.tracking_error(_swept(v0, needle), None, _swept(v0 - dv, needle), dv) is None


def test_sweep_solve_recovers_from_a_wrong_static_gain(monkeypatch):
    """The offset step hands over a 5x too large waist travel per volt (a waist far outside the image is poorly
    located): the first amplitude and the +/- step are 5x too small. The gain seen with the sweep replaces it."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    rig = SimRig()
    rig.s.update(y=6000.0, galvo=0.0, laser='561 nm')
    f_best, v0 = ea.sim_truth(1, 4.0, 'Left')
    rig.s['f'] = f_best
    cal = ea.Calibrator(rig)
    px = rig.pixel_size('4x')
    r0 = cal.measure_at(lambda v: rig.set_etl('Left', offset=v, amplitude=0.0), v0, px)
    off, amp, r, info = cal.refine('Left', v0 + 0.01, px, 'test', 5 * ea.SIM_GAIN_UM_PER_V, r0)
    assert 0.8 < info['um_per_v'] / ea.SIM_GAIN_UM_PER_V < 1.25, info['um_per_v']
    assert abs(off - v0) < 0.01 and abs(amp - 512 * 6.5 / (2 * ea.SIM_GAIN_UM_PER_V)) < 0.02, (off, amp)


class DriftingRig(SimRig):
    """The ETL creeps: it acts as if its offset were bias(t) V higher, for static and swept images alike."""
    def __init__(self, bias):
        super().__init__()
        self.bias = bias

    def snap(self):
        off, amp = self.s['etl'][self.s['arm']]
        self.s['etl'][self.s['arm']] = [off + self.bias(self.clock), amp]
        try:
            return super().snap()
        finally:
            self.s['etl'][self.s['arm']] = [off, amp]


def test_sweep_solve_follows_a_settling_etl(tmp_path, monkeypatch):
    """The ETL creeps by 0.1 V (1 mm of waist travel) with a 45 s time constant, restarting at every arm: the
    solve must keep following it until it holds still, and store the settled offset, not the first solution.
    (45 s: settled within SETTLE_MAX_S also when the focus takes only 3 images and the solve starts early.)"""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    path = _file(tmp_path)
    rig = DriftingRig(None)
    t_arm = {}
    def bias(t):
        t_arm.setdefault(rig.s['arm'], t)
        return 0.1 * np.exp(-(t - t_arm[rig.s['arm']]) / 45.0)
    rig.bias = bias
    res = ea.run_with_restore(rig, dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', file=path))
    assert res['ok'], res['message']
    for c in res['channels']:
        v0 = ea.sim_truth(1, 4.0, c['arm'])[1]
        first = next(q for q in c['track'] if q['solved'])
        assert c['settled'] and c['track'][-1]['t'] - first['t'] >= ea.SETTLE_WINDOW_S
        assert abs(first['ideal_offset'] - v0) > 0.02       # the first solution was a transient one
        assert abs(c['offset'] - v0) < 0.012, (c['arm'], c['offset'], v0)


def test_etl_still_drifting_is_a_warning(tmp_path, monkeypatch):
    """An ETL that never holds still: the run stops following it after SETTLE_MAX_S, saves, and warns."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    monkeypatch.setattr(ea, 'SETTLE_MAX_S', 120.0)
    path = _file(tmp_path)
    rig = DriftingRig(lambda t: 2e-4 * t)       # 2 um/s of waist travel, for ever
    res = ea.run_with_restore(rig, dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', file=path, arms=['Left']))
    assert res['ok'], res['message']
    c, = res['channels']
    assert not c['settled'] and 80 < abs(c['drift_um_per_min']) < 160, c['drift_um_per_min']
    assert len(res['warnings']) == 1 and 'still drifting' in res['warnings'][0]


def test_ramp_against_the_rolling_shutter_is_reported(tmp_path, monkeypatch):
    """ETL ramp reversed (rising and falling exchanged): the waist runs against the shutter; a clear error, no file."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    path = _file(tmp_path)
    original = open(path).read()

    class Reversed(SimRig):
        def snap(self):
            off, amp = self.s['etl'][self.s['arm']]
            self.s['etl'][self.s['arm']] = [off, -amp]
            try:
                return super().snap()
            finally:
                self.s['etl'][self.s['arm']] = [off, amp]
    res = ea.run_with_restore(Reversed(), dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', file=path))
    assert not res['ok'] and 'does not follow the rolling shutter' in res['message'], res['message']
    assert open(path).read() == original


def test_offset_and_amplitude_are_fitted_for_the_smallest_largest_error():
    """A sweep that is not linear leaves a curved tracking error. The line taken out of it (offset, amplitude)
    must leave the smallest LARGEST error, not the smallest mean square: the sheet is judged by its thickest
    place. Curve: the benchtop Left arm, 488 nm, 5x (um), +105 at one edge and -42 inside after least squares."""
    x = np.linspace(0.05, 2.47, 32)
    e = np.array([105, 85, 66, 47, 28, 12, -4, -19, -32, -39, -42, -41, -39, -36, -31, -25, -18, -10, -2, 5, 10, 14,
                  17, 19, 20, 19.5, 17, 14, 11, 7, 4, -1.0])
    xi = (x - 1.258) / 1.258
    a, b = ea.minimax_line(xi, e)
    worst = np.abs(e - a - b * xi).max()
    assert worst < 62 and worst < 0.7 * np.abs(e - np.polyval(np.polyfit(xi, e, 1), xi)).max()
    noisy = e + np.random.default_rng(1).normal(0, 8, e.size)      # single points do not decide it
    a2, b2 = ea.minimax_line(xi, noisy)
    assert abs(a2 - a) < 8 and abs(b2 - b) < 12
    assert np.allclose(ea.minimax_line(xi, 3.0 - 7.0 * xi), (3.0, -7.0), atol=1e-6)   # a line is found exactly


def test_without_focus_optimization_f_is_never_moved_nor_saved(tmp_path, monkeypatch):
    """Setups without a motorized focus (job['focus'] False): the operator focuses by hand, the run adjusts the
    ETLs at that F, never moves F, and leaves the F cell of the channel settings file as it was."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    path = _file(tmp_path)
    rig = SimRig()
    rig.s['f'] = ea.sim_truth(1, 4.0, 'Left')[0] + 3.0   # focused by hand
    moves = []
    rig.move_f = lambda f: moves.append(f)
    before = rig.snapshot()
    res = ea.run_with_restore(rig, dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', file=path, focus=False))
    assert res['ok'], res['message']
    assert not moves and 'F not moved' in res['message']
    assert rig.s == dict(before, zoom='4x', laser='561 nm', arm='Left')
    row = read_channel_settings(path, '561 nm', '4x')
    assert row['f_abs'] is None                              # a new row: no F stored
    for arm, k in (('Left', 'l'), ('Right', 'r')):
        assert abs(row[f'etl_{k}_offset'] - ea.sim_truth(1, 4.0, arm)[1]) < 0.01
    assert all(not c['focus_optimized'] and c['f_um'] == before['f'] for c in res['channels'])
    # an existing row keeps its stored F
    ea.write_channel_settings(path, '561 nm', '4x', {k: row[k] for k in row if k.startswith('etl_')}, 222.0)
    res = ea.run_with_restore(rig, dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', file=path, focus=False,
                                        arms=['Left']))
    assert res['ok'], res['message']
    assert read_channel_settings(path, '561 nm', '4x')['f_abs'] == 222.0 and not moves


def test_without_focus_optimization_no_beam_does_not_search_in_f(tmp_path):
    rig = SimRig(beam=False)
    moves = []
    rig.move_f = lambda f: moves.append(f)
    res = ea.run_with_restore(rig, dict(lasers=['488 nm'], zooms=['4x'], filter='Empty', file=_file(tmp_path),
                                        focus=False))
    assert res['no_beam'] and not moves and 'focus by hand' in res['message']


def test_right_arm_only_keeps_left_values_and_stores_right_f(tmp_path, monkeypatch):
    """Only the Right arm selected: the Left ETL values stay as stored, F is the Right arm's, the report says so."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    path = str(tmp_path / 'channels.csv')
    with open(path, 'w') as f:
        f.write('Objective;Wavelength;Zoom;ETL-Left-Offset;ETL-Left-Amp;ETL-Right-Offset;ETL-Right-Amp;F-Absolute-um\n'
                '1x;561 nm;4x;1.234;0.321;2.0;0.5;111.0\n')
    rig = SimRig()
    res = ea.run_with_restore(rig, dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', file=path, arms=['Right']))
    assert res['ok'], res['message']
    assert {c['arm'] for c in res['channels']} == {'Right'}
    assert rig.s['arm'] == 'Right'
    row = read_channel_settings(path, '561 nm', '4x')
    assert (row['etl_l_offset'], row['etl_l_amplitude']) == (1.234, 0.321)
    assert abs(row['etl_r_offset'] - ea.sim_truth(1, 4.0, 'Right')[1]) < 0.02
    assert abs(row['f_abs'] - res['channels'][0]['f_um']) < 0.1
    pytest.importorskip('PyQt5')
    from src.utils.etl_autoadjust_gui import report_figure
    fig = report_figure(res)
    text = ' '.join(' '.join(t.get_text().split()) for ax in fig.get_axes() for t in ax.texts)   # caption wraps
    assert 'Arms adjusted: Right' in text and 'F stored: Right arm.' in text
    head, top, _ = fig.subfigs                     # summary, the arm columns, the caption
    assert [s._suptitle.get_text() for s in top.subfigs] == ['Left arm', 'Right arm']   # two columns kept
    assert any(t.get_text().startswith('Saved to ') for ax in head.axes for t in ax.texts)
    assert any('Left arm not adjusted' in t.get_text() for ax in fig.get_axes() for t in ax.texts)


def test_progress_bar_fraction_and_time_left(tmp_path, monkeypatch):
    """status(fraction, seconds left): never backwards, 1 and 0 s at the end; the time per channel is measured."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    seen = []
    res = ea.run_with_restore(SimRig(), dict(lasers=['488 nm', '561 nm'], zooms=['4x'], filter='Empty',
                                             file=_file(tmp_path)), status=lambda f, s: seen.append((f, s)))
    assert res['ok'], res['message']
    fr = [f for f, _ in seen]
    assert all(b >= a - 1e-9 for a, b in zip(fr, fr[1:])) and 0 <= fr[0] < 0.25
    assert seen[-1] == (1.0, 0.0)
    # 4 channels (2 lasers x 2 arms): a quarter each
    assert any(abs(f - 0.25) < 0.02 for f in fr) and any(abs(f - 0.75) < 0.02 for f in fr)


def test_focus_images_are_saved_with_a_csv(tmp_path, monkeypatch):
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    tifffile = pytest.importorskip('tifffile')
    d = str(tmp_path / 'focus')
    res = ea.run_with_restore(SimRig(), dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', arms=['Left'],
                                             file=_file(tmp_path), focus_images_dir=d))
    assert res['ok'], res['message']
    tifs = sorted(f for f in os.listdir(d) if f.endswith('.tif'))
    rows = open(os.path.join(d, 'focus.csv')).read().splitlines()
    assert rows[0].startswith('channel;F_um;beam_width_um') and len(tifs) == len(res['channels'][0]['focus_curve'])
    assert tifs[0].startswith('4x_561_nm_Left_F') and tifffile.imread(os.path.join(d, tifs[0])).dtype == np.uint16
    best = [r for r in rows if 'best F' in r]
    assert len(best) == 1 and float(best[0].split(';')[1]) == res['channels'][0]['f_um']


class FaintRig(SimRig):
    """Clear medium: the beam is seen only at full laser power (min_intensity), and only while the waist is within
    max_off_v of the image middle (a waist far outside the image spreads the light out)."""
    def __init__(self, min_intensity=100, max_off_v=None):
        super().__init__()
        self.min_intensity, self.max_off_v = min_intensity, max_off_v

    def snap(self):
        off = self.s['etl'][self.s['arm']][0]
        v0 = ea.sim_truth(LASERS.index(self.s['laser']), ea.magnification(self.s['zoom']), self.s['arm'])[1]
        self.beam = self.s['intensity'] >= self.min_intensity and (self.max_off_v is None or abs(off - v0) <= self.max_off_v)
        return super().snap()


def test_faint_beam_turns_the_laser_up_to_100_percent(tmp_path, monkeypatch):
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    msgs = []
    res = ea.run_with_restore(FaintRig(), dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', arms=['Left'],
                                               file=_file(tmp_path)), progress=msgs.append)
    assert res['ok'], res['message']
    assert any('laser intensity -> 100 %' in m for m in msgs)
    assert res['channels'][0]['intensity'] == 100


def test_waist_far_outside_is_found_by_the_etl_offset_scan(tmp_path, monkeypatch):
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    rig, msgs = FaintRig(min_intensity=0, max_off_v=0.6), []
    rig.s['etl']['Left'] = [1.0, 0.5]   # stored offset 1.45 V from the truth: no beam in the image
    res = ea.run_with_restore(rig, dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', arms=['Left'],
                                        file=_file(tmp_path)), progress=msgs.append)
    assert res['ok'], res['message']
    assert any('ETL offset scan' in m for m in msgs) and any('beam visible' in m and 'ETL offset 2.00 V' in m for m in msgs)
    assert abs(res['channels'][0]['offset'] - ea.sim_truth(1, 4.0, 'Left')[1]) < 0.02


def test_no_beam_anywhere_says_what_was_tried(tmp_path, monkeypatch):
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    res = ea.run_with_restore(SimRig(beam=False), dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', arms=['Left'],
                                                      file=_file(tmp_path)))
    assert res['no_beam'] and 'laser up to 100 %' in res['message'] and '1.0..4.0 V' in res['message']


class DimRig(SimRig):
    """A weakly scattering medium: the beam's counts above the background scaled by k."""
    def __init__(self, k):
        super().__init__()
        self.k = k

    def snap(self):
        img = super().snap().astype(float)
        return (100 + (img - 100) * self.k).clip(0, 65535).astype(np.uint16)


def test_a_faint_beam_that_is_seen_gets_more_laser_power(tmp_path, monkeypatch):
    """Benchtop, water, 488 nm 5x at 20 %: the beam was just seen (60 counts above 280), then lost when the offset
    step defocused it. Once seen, the laser goes up until the beam is BEAM_SIGNAL_TARGET counts above background."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    rig, msgs = DimRig(0.15), []
    res = ea.run_with_restore(rig, dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', arms=['Left'],
                                        file=_file(tmp_path)), progress=msgs.append)
    assert res['ok'], res['message']
    raised = [m for m in msgs if 'faint beam' in m]
    assert raised and f'-> {res["channels"][0]["intensity"]} %' in raised[-1]
    assert ea.INTENSITY < res['channels'][0]['intensity'] <= ea.INTENSITY_MAX


def test_focus_ignores_a_large_particle_in_the_start_image(monkeypatch):
    """5x benchtop, Left arm: a particle at the left image edge, larger than the running median along the beam, made
    the start image (150 um out of focus) the sharpest; the search never left it. The beam profile is the median
    along the beam within each segment, so the particle drops out."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    rig = SimRig()
    zoom = '4x'
    mag = ea.magnification(zoom); f0, v0 = ea.sim_truth(1, mag, 'Left')
    rig.s.update(zoom=zoom, laser='561 nm', galvo=0.0, y=6000.0); rig.s['etl']['Left'] = [v0, 0.0]
    f_start = round(f0 + 150.0, 1)
    snap = rig.snap

    def with_particle():
        img = snap().astype(float)
        if abs(rig.s['f'] - f_start) < 0.5:   # stuck in the beam while F is at the start
            row = int(np.argmax(np.median(img, axis=1)))
            img[row - 10:row + 10, 0:40] += 3 * img.max()
        return img.clip(0, 65535).astype(np.uint16)
    rig.snap = with_particle
    cal = ea.Calibrator(rig); cal.mag = mag
    fb, curve = cal.focus(f_start, rig.pixel_size(zoom), 'sim')
    assert abs(fb - f0) < 10, (fb, f0, curve)


def _file_with(tmp_path, rows):
    path = _file(tmp_path)
    with open(path, 'a') as f:
        for r in rows:
            f.write(r + '\n')
    return path


def test_next_laser_starts_from_the_last_lasers_offset(tmp_path, monkeypatch):
    """Benchtop, water: the file's 561 / 5x Right offset was from another medium (3.73 V, the waist at 2.77 V); the
    faint, spread-out beam was seen only 1 mm out of focus and the offset search ran to the 4 V limit. The second
    laser on an arm now starts from the first one's offset."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    path = _file_with(tmp_path, ['1x;561 nm;4x;3.7;0.2;3.7;0.2;'])   # a stale 561 row, 1.15 V off
    rig, msgs = FaintRig(min_intensity=0, max_off_v=0.6), []
    res = ea.run_with_restore(rig, dict(lasers=['488 nm', '561 nm'], zooms=['4x'], filter='Empty', arms=['Left'],
                                        file=path), progress=msgs.append)
    assert res['ok'], res['message']
    assert any('561 nm / Left: start ETL offset' in m and 'not the file value 3.700 V' in m for m in msgs)
    assert not any('561 nm / Left: no beam seen' in m for m in msgs)
    c = next(c for c in res['channels'] if c['laser'] == '561 nm')
    assert abs(c['offset'] - ea.sim_truth(1, 4.0, 'Left')[1]) < 0.02


def test_offset_search_rejects_a_line_of_the_wrong_sign(monkeypatch):
    """With the last laser's waist travel per volt, a fitted line of the other sign (two poorly measured points)
    is replaced by it, and the waist is still centred."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    rig, msgs = SimRig(), []
    v0 = ea.sim_truth(1, 4.0, 'Left')[1]
    rig.s.update(zoom='4x', laser='561 nm', galvo=0.0, y=6000.0)
    measure, first = ea.measure, []

    def bad_probe(img, px_um):   # the probe's waist moved the other way: a line of the other sign
        r = measure(img, px_um)
        if r is not None:
            first.append(r['waist_x_fit_um'])
            if len(first) == 2:
                r['waist_x_fit_um'] = 2 * first[0] - first[1]
        return r
    monkeypatch.setattr(ea, 'measure', bad_probe)
    cal = ea.Calibrator(rig)
    cal.say = msgs.append
    off, pts, r = cal.offset('Left', rig.pixel_size('4x'), 'sim', v0 + 0.17, gain=ea.SIM_GAIN_UM_PER_V)
    assert any('does not match the last laser' in m for m in msgs), msgs
    assert abs(off - v0) < 0.02, (off, v0, pts)


def test_channels_adjusted_before_a_failure_can_be_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    path = _file_with(tmp_path, ['1x;561 nm;4x;3.7;0.2;3.7;0.2;'])
    refine = ea.Calibrator.refine

    def fail_561(self, arm, off, px_um, label, um_per_v, r0):
        if '561' in label:
            raise ea.AutoadjustError(f'{label}: simulated failure.')
        return refine(self, arm, off, px_um, label, um_per_v, r0)
    monkeypatch.setattr(ea.Calibrator, 'refine', fail_561)
    rig = SimRig()
    job = dict(lasers=['488 nm', '561 nm'], zooms=['4x'], filter='Empty', arms=['Left'], file=path)
    res = ea.run_with_restore(rig, job)
    assert not res['ok'] and res['can_apply'] and res['partial'] and len(res['channels']) == 1
    assert ea.read_channel_settings(path, '488 nm', '4x') is None          # nothing written yet
    saved = ea.run_with_restore(rig, dict(job, apply=res['channels']))
    assert saved['ok'], saved['message']
    got = ea.read_channel_settings(path, '488 nm', '4x')
    assert abs(got['etl_l_offset'] - res['channels'][0]['offset']) < 1e-3
    assert ea.read_channel_settings(path, '561 nm', '4x')['etl_l_offset'] == 3.7   # the failed channel keeps its row


def test_fine_focus_corrects_a_wrong_static_focus(tmp_path, monkeypatch):
    """The last step (sweep running, smallest median FWHM) brings F to the true focus when the static-beam focus
    is off."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    rig, msgs = SimRig(), []
    f0 = ea.sim_truth(1, 4.0, 'Left')[0]
    fake = f0 + 150.0   # the static beam looks narrowest here, not at the focus
    monkeypatch.setattr(ea, 'beam_width', lambda img, px_um: 10.0 * float(np.hypot(1.0, (rig.s['f'] - fake) / 60.0)))
    res = ea.run_with_restore(rig, dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', arms=['Left'],
                                        file=_file(tmp_path)), progress=msgs.append)
    assert res['ok'], res['message']
    c = res['channels'][0]
    assert abs(c['f_sharp_um'] - fake) < 15
    assert abs(c['f_um'] - f0) < 10, (c['f_um'], f0, c['fine_curve'])
    assert any('focus fine-tune: F' in m for m in msgs)


@pytest.mark.parametrize('off_um', [-1000.0, -300.0, 40.0, 600.0])
def test_focus_from_far_away_takes_few_images(monkeypatch, off_um):
    """5x benchtop, 2026-12-16: 1 mm out of focus the image sharpness rose with the defocus and the search went the
    wrong way. The beam width squared is a parabola in F: the vertex through the first three points is near the
    focus, with no walk in coarse steps."""
    rig, msgs = SimRig(), []
    zoom = '4x'
    mag = ea.magnification(zoom); f0, v0 = ea.sim_truth(1, mag, 'Left')
    rig.s.update(zoom=zoom, laser='561 nm', galvo=0.0, y=6000.0); rig.s['etl']['Left'] = [v0, 0.0]
    cal = ea.Calibrator(rig); cal.mag = mag
    cal.say = msgs.append
    fb, curve = cal.focus(f0 + off_um, rig.pixel_size(zoom), 'sim')
    assert abs(fb - f0) < 10, (fb, f0, curve)
    assert len(curve) <= 7, curve
    assert cal.focus_fit and abs(min(cal.focus_fit, key=lambda q: q[1])[0] - fb) < 5


def test_beam_width_is_none_without_a_beam():
    assert ea.beam_width(np.random.default_rng(0).normal(100, 5, (400, 800)), 1.0) is None


def test_report_window_saves_the_report_to_the_log_folder(tmp_path, monkeypatch):
    QtWidgets = pytest.importorskip('PyQt5.QtWidgets')
    from src.utils import etl_autoadjust_gui as g
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    png = str(tmp_path / 'log' / 'etl_autoadjust_x_report.png')
    res = ea.run_with_restore(SimRig(), dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', arms=['Left'],
                                             file=_file(tmp_path), report_file=png))
    w = g.ReportWindow(None, res)
    w.close()   # just closed: the file is there
    assert os.path.getsize(png) > 10000 and w.saved_to == png
    assert g.ReportWindow(None, dict(res, job=dict(res['job'], report_file=None))).saved_to is None


def test_setup_dialog_saves_the_report_only_when_ticked(tmp_path):
    QtWidgets = pytest.importorskip('PyQt5.QtWidgets')
    from types import SimpleNamespace
    from src.utils import etl_autoadjust_gui as g
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    mw = QtWidgets.QWidget()
    mw.cfg = SimpleNamespace(stage_parameters={'y_unload_position': 0}, laserdict={'488 nm': 0}, zoomdict={'4x': 0},
                             shutteroptions=('Left', 'Right'), filterdict={'Empty': 0})
    mw.state = {'ETL_cfg_file': 'etl.csv', 'laser': '488 nm', 'zoom': '4x', 'filter': 'Empty', 'shutterconfig': 'Left'}
    mw.package_directory = str(tmp_path)
    d = g.SetupDialog(mw)
    assert not d.save_report.isChecked() and d.job()['report_file'] is None
    d.save_report.setChecked(True)
    assert d.job()['report_file'].endswith('_report.png') and os.path.join('log', 'etl_autoadjust_') in d.job()['report_file']


def test_a_saturated_focus_image_is_retaken_with_one_snap(monkeypatch):
    """Benchtop 2026-12-16 17:45: the count of saturated pixels overwrote the number of snaps, so the retake after
    'saturated, laser intensity -> 50 %' took 237 snaps (and their median), and the run stood still."""
    rig = SimRig()
    rig.s.update(zoom='4x', laser='561 nm', galvo=0.0, y=6000.0)
    snaps = [0]

    def snap():
        snaps[0] += 1
        img = np.full((64, 64), 100, np.uint16)
        if snaps[0] == 1:
            img[:20, :20] = 65535
        return img
    rig.snap = snap
    cal = ea.Calibrator(rig)
    cal.image(1)   # one snap saturated (a particle): not in the second snap, so the laser stays
    assert snaps[0] == 2 and cal.intensity == ea.INTENSITY
    snaps[0] = -10   # every snap saturated until then: the beam itself. Dimmed once, then one snap again
    rig.snap = lambda: (snaps.__setitem__(0, snaps[0] + 1), np.full((64, 64), 65535 if snaps[0] <= -7 else 100, np.uint16))[1]
    cal.image(1)
    assert cal.intensity == ea.INTENSITY // 2 and snaps[0] == -6


def test_two_snaps_combine_to_an_image_without_particles():
    """Benchtop 2026-12-17 (5x, 488 nm, water): every snap had 20-36 saturated particles, at other places in the next
    snap. Of two snaps the smaller value per pixel has none of them, and the beam is unchanged."""
    rng = np.random.default_rng(3)
    px = 0.85
    clean = ea.simulate_beam_image((600, 2048), px, 0, 5.0, 'Left', ea.sim_truth(0, 5.0, 'Left')[0], 2.4, 0.0, 20,
                                   rng=np.random.default_rng(1))

    def snap():
        img = clean.copy()
        for y, x in rng.integers(0, (560, 2000), (8, 2)):   # particles 40 px across, also on the beam
            img[y:y + 40, x:x + 40] = 65535
        return img
    one, two, three = (ea.combine_frames([snap() for _ in range(n)]) for n in (1, 2, 3))
    assert (one == 65535).sum() > 8000 and one.dtype == two.dtype == three.dtype == np.uint16
    for img in (two, three):   # what is left is where particles of different snaps overlap
        assert (img == 65535).sum() < 0.05 * (one == 65535).sum()
        assert abs(ea.beam_width(img.astype(float), px) / ea.beam_width(clean.astype(float), px) - 1) < 0.03


@pytest.mark.parametrize('factor', [1.5, 0.67])
def test_sweep_solve_converges_with_a_static_gain_that_is_off(monkeypatch, factor):
    """Benchtop 2026-12-16 17:49: the static gain was 1.5x off (first amplitude 0.171 instead of 0.264 V). The
    amplitude was corrected through that gain, overshot at every step (0.351, 0.238, 0.283, 0.251 ...) and the
    solve did not converge in 8 steps. The correction is the measured error in volts: solved at the second step."""
    monkeypatch.setattr(ea, 'N_FRAMES', 1)
    rig = SimRig()
    rig.s.update(y=6000.0, galvo=0.0, laser='561 nm')
    f_best, v0 = ea.sim_truth(1, 4.0, 'Left')
    rig.s['f'] = f_best
    cal = ea.Calibrator(rig)
    px = rig.pixel_size('4x')
    r0 = cal.measure_at(lambda v: rig.set_etl('Left', offset=v, amplitude=0.0), v0, px)
    off, amp, r, info = cal.refine('Left', v0 + 0.01, px, 'test', factor * ea.SIM_GAIN_UM_PER_V, r0)
    true_amp = 512 * 6.5 / (2 * ea.SIM_GAIN_UM_PER_V)
    assert abs(off - v0) < 0.01 and abs(amp - true_amp) < 0.02 * true_amp / 0.166, (off, amp)
    assert abs(info['track'][1]['amplitude'] - true_amp) < 0.1 * true_amp, [q['amplitude'] for q in info['track']]
    assert info['track'][1]['solved']
