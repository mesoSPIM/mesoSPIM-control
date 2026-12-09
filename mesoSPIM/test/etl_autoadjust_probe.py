"""Accuracy and image count of the automated ETL adjustment on the simulated beam, with injected FWHM noise.

Not a pytest test (takes ~1 min per noise level). From the mesoSPIM/ folder:

    python test/etl_autoadjust_probe.py --noise 0 0.01 0.03 --seeds 0 1 --report probe_report.png

Noise model: per image, all FWHM values are scaled by (1 + noise * N(0,1)) (correlated, e.g. beam
pointing or vibration) and each column bin gets another noise / 3 (uncorrelated). The simulated beam
itself (Gaussian beam, rolling shutter following the ETL ramp, defocus blur, dust spots) is
simulate_beam_image() in src/utils/etl_autoadjust.py; the demo camera shows the same beam.
"""
import argparse
import collections
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.dirname(__file__))
from src.utils import etl_autoadjust as ea
from test_etl_autoadjust import SimRig, LASERS

STARTS = [(5000, 2.0, 0.5), (4300, 2.6, 0.1), (5600, 2.3, 0.0), (5040, 2.45, 0.17)]   # F um, ETL offset V, amp V


def probe(noise, seed, report=None):
    rng = np.random.default_rng(seed)
    analyse = ea.analyse_beam

    def noisy(*a, **k):
        r = analyse(*a, **k)
        g = 1 + noise * rng.normal()
        r['fwhm_um'] = r['fwhm_um'] * g * (1 + noise / 3 * rng.normal(size=len(r['fwhm_um'])))
        r['min_fwhm_um'] *= g
        return r

    ea.analyse_beam = noisy
    errs, fails = [], 0
    try:
        for start_f, start_off, start_amp in STARTS:
            rig = SimRig()
            rig.s['f'] = start_f
            rig.s['etl'] = {'Left': [start_off, start_amp], 'Right': [start_off, start_amp]}
            images = collections.Counter()
            cal = ea.Calibrator(rig, lambda m: images.update(k for k in ('ETL offset', 'focus F', 'sweep solve') if k in m))
            try:
                channels = cal.run(dict(lasers=['561 nm'], zooms=['4x'], filter='Empty', file='no-such-file.csv'))
            except ea.AutoadjustError as e:
                fails += 1
                print(f'  start F {start_f}, offset {start_off}: FAILED: {e}')
                continue
            for c in channels:
                f_true, v_true = ea.sim_truth(LASERS.index(c['laser']), ea.magnification(c['zoom']), c['arm'])
                needle = 512 * rig.pixel_size(c['zoom']) / (2 * ea.SIM_GAIN_UM_PER_V)
                errs.append(c['f_um'] - f_true)
                print(f"  start F {start_f}, offset {start_off}, amp {start_amp}, {c['arm']:<5}: "
                      f"dF {c['f_um'] - f_true:+6.1f} um  dOffset {c['offset'] - v_true:+.3f} V  "
                      f"dAmp {c['amplitude'] - needle:+.3f} V  max/min {c['uniformity']:.2f}")
            print('    settings per arm (a sweep solve step is 3 images):', {k: v / len(channels) for k, v in images.items()})
            if report:
                from PyQt5 import QtWidgets
                from src.utils.etl_autoadjust_gui import report_figure
                QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
                report_figure(dict(ok=True, message='simulation', warnings=[], channels=channels,
                                   job=dict(file='simulation', filter='Empty'))).savefig(report, dpi=100)
                report = None   # first start only
    finally:
        ea.analyse_beam = analyse
    if errs:
        print(f'  F error: max {np.abs(errs).max():.1f} um, rms {np.sqrt(np.mean(np.square(errs))):.1f} um; '
              f'{fails} failed')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--noise', type=float, nargs='+', default=[0.0, 0.01, 0.03], help='relative FWHM noise per image')
    p.add_argument('--seeds', type=int, nargs='+', default=[0])
    p.add_argument('--report', help='save the report figure of the first run to this PNG')
    a = p.parse_args()
    ea.N_FRAMES = 1
    for noise in a.noise:
        for seed in a.seeds:
            print(f'noise {noise:.0%}, seed {seed}')
            probe(noise, seed, a.report)
            a.report = None
