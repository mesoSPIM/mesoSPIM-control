"""Automated ETL adjustment from images of a static (non-scanned) excitation beam.

For each zoom, arm (Left, Right) and laser the routine
1. with the ETL amplitude at 0, finds the ETL offset that puts the beam waist in the middle of the image
   (the waist position is linear in the offset: a line fit, 2-4 images),
2. focuses the detection (F) on the beam: smallest beam FWHM within +/- F_RANGE_UM (FWHM^2 is a parabola
   in F: parabola vertex steps, 6-8 images),
3. finds the ETL amplitude that makes the beam a uniform "needle" across the field of view (the waist
   follows the camera rolling shutter): the curvature of FWHM^2 along the beam is a parabola in the
   amplitude with its minimum at the needle (parabola vertex steps, 2-5 images),
4. refines offset and amplitude WITH THE SWEEP RUNNING, minimising the largest FWHM across the image (the
   worst z resolution): the static centring of step 1 is not the best swept offset when the ETL has not
   settled (it creeps for minutes after a voltage change) or its focus is not linear in the voltage, and the
   step-3 curvature is fooled by a bump in the profile. Line searches with expanding steps, bracketed, then
   parabola vertex steps (8-16 images). The final setting is the MEASURED one with the smallest largest FWHM.
   (Largest FWHM, not max/min: with a wrong offset and the right amplitude the sheet is evenly thicker, which
   max/min does not see.)
No grids: each search starts from the stored (or current) value and fits the physical model.
A beam that is not uniform enough (max/min FWHM > UNIFORMITY_MAX) is recorded and the run goes on with
the other arms, lasers and zooms, so the report shows all of them; the run then fails at the end. Any
other failure (no beam, no focus, waist not centred, ...) aborts the run at once. Nothing is written
after a failure. On success the ETL values and the Left-arm F positions are written to the channel
settings file.

The beam measurement is analyse_beam() of the Beam Profile tool: Gaussian fits across the beam in
column bins, with median profiles and outlier rejection, so dust and scatter spots do not bias it.
Each setting is measured on the median of N_FRAMES snaps (moving particles drop out).

Hardware goes through a "rig" (CoreRig here, a simulated one in the tests). Nothing in this module
touches Qt widgets; the dialogs are in etl_autoadjust_gui.py.
"""
import os
import re
import time
import logging
import threading

import numpy as np
from scipy.ndimage import median_filter, uniform_filter1d

from .beam_profile_gui_qt import analyse_beam, saturation
from .channel_settings import read_channel_settings, write_channel_settings

logger = logging.getLogger(__name__)

# Calibration knobs. Change here if a rig needs other values.
F_RANGE_UM = 2000.0          # F search range around the start position, +/-
F_STEP_UM = 250.0            # first points at the start F +/- this; the beam is searched outwards in these steps
F_TOL_UM = 10.0              # parabola steps stop when the vertex is this close to a measured F
F_MAX_STEPS = 4
F_FIT_MIN_UM = 20.0          # d: where FWHM^2 has doubled, at least this far from the vertex
CHECK_F_UM = (500.0, 1000.0)   # beam check: also look at the start F +/- these before handing back to the GUI
F_FIT_PAIRS = (1.0,)         # last points: vertex +/- these x d, least-squares parabola. More pairs: less noise
OFFSET_RANGE_V = (1.0, 4.0)  # allowed ETL offsets (amplitude 0)
OFFSET_PROBE_V = 0.25        # second offset, from the start one: the waist must move well beyond the noise
OFFSET_TOL = 0.005           # waist this close to the middle (fraction of the field): done
OFFSET_MAX_STEPS = 6
AMP_RANGE_V = (0.0, 1.0)     # allowed ETL amplitudes
AMP_START_V = 0.3            # start amplitude when none is stored
AMP_STEP_V = 0.05            # second amplitude: half the start one, or this above a start below 2x this
AMP_TOL_V = 0.005            # parabola steps stop when the vertex is this close to a measured amplitude
AMP_MAX_STEPS = 5
ETL_V_LIMITS = (0.0, 5.0)    # hard ETL input limits: offset +/- amplitude must stay inside (damage beyond)
REFINE_SHIFT_FOV = 0.02      # sweep refinement: first step = the voltage that moves the waist by this x FOV
REFINE_STEP_V = (0.003, 0.05)   # ... clipped to this range; it doubles while going downhill
REFINE_MAX_STEPS = 8         # per line search
UNIFORMITY_MAX = 1.3         # max / min FWHM along the beam: 30 % widening accepted (1.1 was not reachable at 5x on the benchtop)
COVERAGE_MIN = 0.8           # the beam must be measured over this fraction of the field of view
CENTER_TOL = 0.05            # waist centring tolerance, fraction of the field of view
FOCUS_CONTRAST = 0.8         # best focus FWHM must be below this x the widest valid one, else "no focus found"
LR_F_WARN_UM = 20.0          # Left/Right focus difference above this: warning in the report
INTENSITY = 20               # laser intensity, %; halved on saturation
N_FRAMES = 3                 # snaps per setting, median
ARMS = ('Left', 'Right')


class AutoadjustError(RuntimeError):
    """Calibration failed; the message is shown to the operator."""


class Aborted(AutoadjustError):
    pass


class NoBeam(AutoadjustError):
    pass


def magnification(zoom):
    """'5x Mitutoyo' -> 5.0"""
    m = re.match(r'\s*([\d.]+)\s*[xX]', str(zoom))
    return float(m.group(1)) if m else 1.0


def measure(img, px_um):
    """Beam analysis of one image (beam along x), or None if no beam is found.
    Crops rows around the brightest row of the column-median profile (robust to spots)."""
    a = np.asarray(img, dtype=float)
    H, W = a.shape
    # row profile per block of columns (median: spots drop out), so a slightly tilted narrow beam is still found
    profs = uniform_filter1d(np.stack([np.median(b, axis=1) for b in np.array_split(a, 16, axis=1)]), 5, axis=1)
    bg = np.median(profs, axis=1)
    noise = 1.4826 * np.median(np.abs(profs - bg[:, None]), axis=1) + 1e-9
    found = profs.max(axis=1) - bg > 5 * noise
    if found.sum() < 4:
        return None
    peaks = profs.argmax(axis=1)[found]
    r = int(np.median(peaks))
    half = max(32, H // 8) + int(peaks.max() - peaks.min()) // 2
    crop = a[max(0, r - half):min(H, r + half)]
    try:
        res = analyse_beam(crop, px_um, bin_cols=max(4, W // 32))
    except (ValueError, RuntimeError) as e:
        logger.debug(f'ETL autoadjust: no beam fit ({e})')
        return None
    res['fov_um'] = W * px_um
    res['coverage'] = (res['x_um'][-1] - res['x_um'][0]) / res['fov_um'] if len(res['x_um']) > 1 else 0.0
    fw = median_filter(res['fwhm_um'], size=5, mode='nearest')
    res['fwhm_smooth_um'] = fw
    res['max_fwhm_um'] = float(fw.max())
    res['uniformity'] = float(fw.max() / fw.min())
    p = np.polyfit(res['x_um'], res['fwhm_um'] ** 2, 2)   # FWHM^2 along the beam: parabola (Gaussian beam)
    res['curv'] = float(p[0])                                # 0 for a uniform needle
    res['waist_x_fit_um'] = float(-p[1] / (2 * p[0])) if p[0] > 0 else np.nan   # also outside the image
    return res


def _vertex(pts, w=None):
    """(x, y, coefficients) at the vertex of the least-squares parabola through pts [(x, y)], or None if not convex."""
    x, y = np.array(pts, dtype=float).T
    p = np.polyfit(x, y, 2, w=w)
    if p[0] <= 0:
        return None
    v = -p[1] / (2 * p[0])
    return float(v), float(np.polyval(p, v)), p


class Calibrator:
    def __init__(self, rig, progress=None, abort=None):
        self.rig = rig
        self.progress = progress or (lambda text: None)
        self.abort = abort or threading.Event()
        self.intensity = INTENSITY
        self.channels = []   # results so far, also kept when a later channel fails
        self.failures = []   # non-uniform channels: the run goes on, then fails at the end

    def say(self, text):
        logger.info(f'ETL autoadjust: {text}')
        self.progress(text)

    def check_abort(self):
        if self.abort.is_set():
            raise Aborted('Aborted by the user.')

    def image(self):
        """Median of N_FRAMES snaps; halves the intensity and retakes while saturated."""
        while True:
            self.check_abort()
            frames = [self.rig.snap() for _ in range(N_FRAMES)]
            if not any(saturation(f)[0] for f in frames):
                return np.median(np.stack(frames).astype(float), axis=0)
            if self.intensity <= 1:
                raise AutoadjustError('Image saturated even at 1 % laser intensity: reduce the camera exposure.')
            self.intensity = max(1, self.intensity // 2)
            self.say(f'saturated, laser intensity -> {self.intensity} %')
            self.rig.set_intensity(self.intensity)

    def measure_at(self, setter, value, px_um):
        setter(value)
        return measure(self.image(), px_um)

    def check_beam(self, label, px_um, f_start):
        """Before optimizing: the beam must be visible in the image, at the current F (where the operator may have
        focused it), the start F or CHECK_F_UM around it. Returns the F where it is seen. If not, NoBeam: the run
        hands control back to the GUI with the microscope as it is, so the operator can fix it and repeat."""
        lo, hi = self.rig.f_limits()
        f_start = float(np.clip(f_start, lo, hi))
        fs = [self.rig.f(), f_start] + [f_start + s * d for d in CHECK_F_UM for s in (-1, 1)]
        fs = [f for f in dict.fromkeys(round(f, 1) for f in fs) if lo <= f <= hi]
        for f in fs:
            self.say(f'{label}: looking for the beam at F = {f:.0f} um')
            if self.measure_at(self.rig.move_f, f, px_um) is not None:
                self.say(f'{label}: beam visible')
                return f
        self.rig.move_f(f_start)
        raise NoBeam(f'{label}: no laser beam visible in the camera image '
                     f'(looked at F = {", ".join(f"{f:.0f}" for f in sorted(fs))} um).\n\n'
                     'Control is back in the main window: Y unloaded, galvo parked, laser and filter set. '
                     'Please check:\n\n'
                     '  - Is the laser turned on?\n'
                     '  - Are the laser shutters open?\n'
                     '  - Is the immersion chamber in the correct position (the light sheet should be in its centre)?\n'
                     '  - Is the detection focused near the beam? Use Live and the F buttons on the Movement tab.\n\n'
                     'When the beam is visible, press Repeat ETL optimization.')

    # ---------------------------------------------------------------- steps
    def focus(self, f_start, px_um, label):
        """Detection focus: the F with the smallest beam FWHM. FWHM^2 is a parabola in F (Gaussian beam; the
        defocus blur adds in quadrature), so: the start F and +/- F_STEP_UM, then the vertex of the parabola
        through the lowest point and its neighbours, measured, until it is within F_TOL_UM of a measured F.
        Last, points where FWHM^2 has doubled and a weighted least-squares parabola. 6-8 images."""
        lo, hi = self.rig.f_limits()
        f_lo, f_hi = max(lo, f_start - F_RANGE_UM), min(hi, f_start + F_RANGE_UM)
        seen = {}   # F -> min FWHM^2 (inf: no beam); every F is measured once

        def w(f):
            f = round(float(np.clip(f, f_lo, f_hi)), 1)
            if f not in seen:
                self.say(f'{label}: focus F = {f:.0f} um')
                r = self.measure_at(self.rig.move_f, f, px_um)
                seen[f] = np.inf if r is None else r['min_fwhm_um'] ** 2
            return seen[f]

        def finite():
            return sorted((f, v) for f, v in seen.items() if np.isfinite(v))

        def edge_error():
            return AutoadjustError(f'{label}: no focused beam image within F {f_lo:.0f}..{f_hi:.0f} um '
                                   f'(best at the range edge or no clear minimum).')

        # 1. the beam: start F, then outwards until it is seen
        c = None
        for k in range(int(F_RANGE_UM // F_STEP_UM) + 1):
            for f in ((f_start,) if k == 0 else (f_start - k * F_STEP_UM, f_start + k * F_STEP_UM)):
                if f_lo <= f <= f_hi and np.isfinite(w(f)):
                    c = f
                    break
            if c is not None:
                break
        if c is None:
            raise AutoadjustError(f'{label}: no beam found while focusing (F {f_lo:.0f}..{f_hi:.0f} um). '
                                  'Is the laser on, the chamber in place and filled with scattering medium?')
        # 2. parabola steps: vertex of the lowest point and its neighbours (downhill while not bracketed)
        w(c - F_STEP_UM)
        w(c + F_STEP_UM)
        for _ in range(F_MAX_STEPS):
            pts = finite()
            if len(pts) < 2:
                raise edge_error()
            i = min(range(len(pts)), key=lambda j: pts[j][1])
            bracketed = 0 < i < len(pts) - 1
            fit = _vertex(pts[i - 1:i + 2]) if bracketed else None
            f = fit[0] if fit else pts[i][0] + (F_STEP_UM if i else -F_STEP_UM) * (not bracketed)
            f = round(float(np.clip(f, f_lo, f_hi)), 1)
            if bracketed and min(abs(f - x) for x, _ in pts) < F_TOL_UM:
                break
            if f in seen:
                raise edge_error()
            w(f)
        if fit is None:   # also after F_MAX_STEPS: the last bracketed vertex is refined below
            raise edge_error()
        f_best, y0, p = fit
        if y0 <= 0 or y0 > FOCUS_CONTRAST ** 2 * max(v for _, v in pts):
            for f in (f_best - 4 * F_STEP_UM, f_best + 4 * F_STEP_UM):   # shallow focus (low zoom): look further out
                w(f)
            if y0 <= 0 or y0 > FOCUS_CONTRAST ** 2 * max(v for _, v in finite()):
                raise edge_error()
        # 3. noise: points where FWHM^2 has doubled, weighted least squares (noise of FWHM^2 grows with it)
        d = float(np.clip(np.sqrt(y0 / p[0]), F_FIT_MIN_UM, F_STEP_UM))
        if f_best - F_FIT_PAIRS[-1] * d < f_lo or f_best + F_FIT_PAIRS[-1] * d > f_hi:
            raise edge_error()
        for k in F_FIT_PAIRS:
            w(f_best - k * d)
            w(f_best + k * d)
        near = [(f, v) for f, v in finite() if abs(f - f_best) <= 2.5 * d]
        if len(near) >= 4:
            fit = _vertex(near, w=1 / np.array(near)[:, 1])
            if fit and abs(fit[0] - f_best) <= d:
                f_best = fit[0]
        f_best = round(float(f_best), 1)
        self.rig.move_f(f_best)
        return f_best, [(f, np.sqrt(v) if np.isfinite(v) else np.nan) for f, v in sorted(seen.items())]

    def offset(self, arm, px_um, label, v_start):
        """ETL offset (amplitude 0) that puts the waist in the middle of the image. The waist position (vertex
        of the FWHM^2 parabola along the beam, also outside the image) is linear in the offset: the start
        offset, one OFFSET_PROBE_V away (towards the middle of the range), then the zero of a line through all
        points, weighted towards those near the middle (a waist far outside the image is less certain). 3-4 images. Returns (offset, [(offset, waist x)], beam measurement at the offset)."""
        lo, hi = max(OFFSET_RANGE_V[0], ETL_V_LIMITS[0]), min(OFFSET_RANGE_V[1], ETL_V_LIMITS[1])
        set_off = lambda v: self.rig.set_etl(arm, offset=v, amplitude=0.0)
        pts, rs, tried = [], {}, set()

        def at(v):
            v = round(float(v), 3)
            if not lo <= v <= hi:
                raise AutoadjustError(f'{label}: centring the waist needs ETL offset {v:.2f} V, '
                                      f'outside {lo}..{hi} V.')
            tried.add(v)
            self.say(f'{label}: ETL offset {v:.3f} V')
            r = self.measure_at(set_off, v, px_um)
            if r is not None and np.isfinite(r['waist_x_fit_um']):
                pts.append((v, r['waist_x_fit_um']))
                rs[v] = r

        at(v_start)
        if not pts:
            raise NoBeam(f'{label}: beam waist not found at ETL offset {v_start:.3f} V.')
        fov = rs[pts[0][0]]['fov_um']
        center = fov / 2
        probe = OFFSET_PROBE_V if pts[0][0] <= (lo + hi) / 2 else -OFFSET_PROBE_V
        for _ in range(OFFSET_MAX_STEPS):
            best = sorted(pts, key=lambda q: abs(q[1] - center))
            if abs(best[0][1] - center) <= OFFSET_TOL * fov:
                break
            if len(best) < 2:   # the probe: away from the start, the other side if that gave no waist
                v = next((v for v in (pts[0][0] + probe, pts[0][0] - probe) if round(v, 3) not in tried), None)
                if v is None:
                    raise AutoadjustError(f'{label}: beam waist not found next to ETL offset {pts[0][0]:.3f} V.')
            else:
                v, x = np.array(best).T
                k = np.polyfit(v, x, 1, w=1 / (np.abs(x - center) + fov / 4))
                if k[0] == 0:
                    raise AutoadjustError(f'{label}: the ETL offset does not move the beam waist.')
                v = float(np.clip((center - k[1]) / k[0], lo, hi))
                if round(v, 3) in tried:
                    break
            at(v)
        v, x = min(pts, key=lambda q: abs(q[1] - center))
        if abs(x - center) > CENTER_TOL * fov:
            raise AutoadjustError(f'{label}: waist not in the middle of the image (best ETL offset {v:.3f} V).')
        set_off(v)
        return v, sorted(pts), rs[v]

    def amplitude(self, arm, offset, px_um, label, a_start, r0):
        """ETL amplitude that makes the beam a uniform needle across the field of view. The curvature of FWHM^2
        along the beam is a parabola in the amplitude, with its minimum (0, flat) at the needle. Points:
        amplitude 0 (r0, the centred-waist image of the offset step), the start amplitude and half of it (or
        AMP_STEP_V above a small one); then the vertex of the parabola through the lowest point and its neighbours
        (AMP_STEP_V steps downhill while not bracketed), measured, until it is within AMP_TOL_V of a measured
        amplitude. 2-5 images. Returns (amplitude, [(amplitude, max FWHM)], measurement)."""
        a_min, a_max = AMP_RANGE_V[0], min(AMP_RANGE_V[1], offset - ETL_V_LIMITS[0], ETL_V_LIMITS[1] - offset)
        set_amp = lambda a: self.rig.set_etl(arm, offset=offset, amplitude=a)
        seen, rs = {0.0: r0['curv']}, {0.0: r0}

        def at(a):
            a = round(float(np.clip(a, a_min, a_max)), 3)
            if a not in seen:
                self.say(f'{label}: ETL amplitude {a:.3f} V')
                r = rs[a] = self.measure_at(set_amp, a, px_um)
                seen[a] = np.nan if r is None else r['curv']
            return a

        a = at(a_start if a_start >= AMP_STEP_V else AMP_START_V)
        at(a / 2 if a >= 2 * AMP_STEP_V else a + AMP_STEP_V)   # spread points: a robust first parabola
        for _ in range(AMP_MAX_STEPS):
            pts = sorted((x, y) for x, y in seen.items() if np.isfinite(y))
            if len(pts) < 3:
                raise AutoadjustError(f'{label}: beam not measurable in the ETL amplitude search.')
            i = min(range(len(pts)), key=lambda j: pts[j][1])
            if 0 < i < len(pts) - 1:   # bracketed: vertex of the lowest point and its neighbours
                fit = _vertex(pts[i - 1:i + 2])
                a = round(fit[0], 3) if fit else pts[i][0]
                if fit is None or min(abs(a - x) for x in seen) < AMP_TOL_V:
                    break
            else:                      # downhill
                a = round(float(np.clip(pts[i][0] + (AMP_STEP_V if i else -AMP_STEP_V), a_min, a_max)), 3)
                if a in seen:
                    break
            at(a)
        a = min((x for x in seen if np.isfinite(seen[x])), key=lambda x: abs(x - a))   # nearest measured
        r = rs[a]
        if r is None or r['coverage'] < COVERAGE_MIN:
            raise AutoadjustError(f'{label}: beam not measurable across the field of view at ETL amplitude {a} V.')
        return a, sorted((x, q['max_fwhm_um']) for x, q in rs.items() if q is not None), r

    def refine(self, arm, off, amp, r, px_um, label, um_per_v):
        """Offset and amplitude with the sweep running: minimise the largest (smoothed) FWHM across the image.
        Line search in the offset, then in the amplitude, then once more in the offset if the amplitude moved.
        um_per_v: waist travel per ETL volt (from the offset step), sets the first step. Returns
        (offset, amplitude, measurement, [(offset, amplitude, largest FWHM)]); the result is the best MEASURED
        setting, so a noisy or poorly fitted step can never make it worse than the step-3 result."""
        step0 = float(np.clip(REFINE_SHIFT_FOV * r['fov_um'] / max(abs(um_per_v), 1e-9), *REFINE_STEP_V))
        tol = max(REFINE_STEP_V[0] / 2, step0 / 4)
        seen = {(round(off, 3), round(amp, 3)): r}

        def cost(q):
            return q['max_fwhm_um'] if q is not None and q['coverage'] >= COVERAGE_MIN else np.inf

        def at(o, a):
            key = (round(o, 3), round(a, 3))
            if key not in seen:
                self.say(f'{label}: sweep refinement, offset {key[0]:.3f} V, amplitude {key[1]:.3f} V')
                seen[key] = self.measure_at(lambda v: self.rig.set_etl(arm, offset=v[0], amplitude=v[1]), key, px_um)
            return cost(seen[key])

        def line(f, x0, lo, hi):
            """Minimise f over [lo, hi] from x0: x0 +/- step0; downhill with doubling steps until bracketed;
            then the vertex of the parabola through the best point and its neighbours, until it is within tol of
            a measured point. Returns the best measured x."""
            xs = {}

            def go(x):
                x = round(float(np.clip(x, lo, hi)), 3)
                if x not in xs:
                    xs[x] = f(x)
                return x
            for x in (x0, x0 - step0, x0 + step0):
                go(x)
            step = step0
            for _ in range(REFINE_MAX_STEPS):
                pts = sorted((x, y) for x, y in xs.items() if np.isfinite(y))
                if len(pts) < 2:
                    break
                i = min(range(len(pts)), key=lambda j: pts[j][1])
                if 0 < i < len(pts) - 1:      # bracketed
                    fit = _vertex(pts[i - 1:i + 2])
                    if fit is None:
                        break
                    x = round(fit[0], 3)
                    if min(abs(x - q) for q in xs) < tol:
                        break
                else:                         # best at an end: go further that way, doubling the step
                    step *= 2
                    x = round(float(np.clip(pts[i][0] + (step if i else -step), lo, hi)), 3)
                    if x in xs:               # at the range limit
                        break
                go(x)
            finite = [(y, x) for x, y in xs.items() if np.isfinite(y)]
            return min(finite)[1] if finite else x0

        def off_range(a):
            return (max(OFFSET_RANGE_V[0], ETL_V_LIMITS[0] + a), min(OFFSET_RANGE_V[1], ETL_V_LIMITS[1] - a))

        def amp_range(o):
            return AMP_RANGE_V[0], min(AMP_RANGE_V[1], o - ETL_V_LIMITS[0], ETL_V_LIMITS[1] - o)

        o = line(lambda v: at(v, amp), off, *off_range(amp))
        a = line(lambda v: at(o, v), amp, *amp_range(o))
        if abs(a - amp) > step0:   # the amplitude moved a lot: the best offset may have too
            o = line(lambda v: at(v, a), o, *off_range(a))
        finite = [(cost(q), k) for k, q in seen.items() if np.isfinite(cost(q))]
        if not finite:
            raise AutoadjustError(f'{label}: beam not measurable in the sweep refinement.')
        best = min(finite)[1]
        self.rig.set_etl(arm, offset=best[0], amplitude=best[1])
        curve = sorted((k[0], k[1], cost(q)) for k, q in seen.items())
        self.say(f'{label}: sweep refinement: offset {off:.3f} -> {best[0]:.3f} V, amplitude {amp:.3f} -> '
                 f'{best[1]:.3f} V, largest FWHM {cost(r):.1f} -> {cost(seen[best]):.1f} um ({len(seen) - 1} images)')
        return best[0], best[1], seen[best], curve

    # ---------------------------------------------------------------- run
    def run(self, job):
        """job: lasers, zooms, filter, file (absolute path). Returns the list of channel results."""
        rig, arms = self.rig, [a for a in ARMS if a in job.get('arms', ARMS)]
        self.say('moving Y to the unload position')
        rig.move_y(rig.y_unload())
        rig.set_filter(job['filter'])
        rig.set_intensity(self.intensity)
        channels = self.channels
        for zoom in job['zooms']:
            self.check_abort()
            self.say(f'zoom -> {zoom}')
            rig.set_zoom(zoom)
            rig.set_galvo_amplitude(0.0)   # after the zoom: a zoom change can rescale the galvo amplitude
            px_um = rig.pixel_size(zoom)
            f_found = {}
            for arm in arms:
                rig.set_shutter(arm)
                for laser in job['lasers']:
                    label = f'{zoom} / {laser} / {arm}'
                    rig.set_laser(laser)
                    stored = read_channel_settings(job['file'], laser, zoom) if os.path.isfile(job['file']) else None
                    key = 'etl_l_offset' if arm == 'Left' else 'etl_r_offset'
                    off_start, amp_start = ((stored[key], stored[key.replace('offset', 'amplitude')]) if stored
                                            else rig.etl(arm))
                    rig.set_etl(arm, offset=off_start, amplitude=0.0)
                    f_start = f_found.get(laser) or (stored or {}).get('f_abs') or rig.f()
                    t0 = time.time()
                    # offset first: the waist position does not depend on the focus (defocus adds the same to
                    # FWHM^2 everywhere), and focusing on the centred, narrow waist is more precise
                    lo, hi = rig.f_limits()
                    f_start = self.check_beam(label, px_um, float(np.clip(f_start, lo, hi)))   # Y unloaded, galvo parked, filter set, laser on
                    try:
                        off, off_curve, r0 = self.offset(arm, px_um, label, off_start)
                    except NoBeam:   # not visible at the start F: find it by focusing first
                        f_start, _ = self.focus(f_start, px_um, label)
                        off, off_curve, r0 = self.offset(arm, px_um, label, off_start)
                    f, f_curve = self.focus(f_start, px_um, label)
                    f_found.setdefault(laser, f)
                    amp, amp_curve, r = self.amplitude(arm, off, px_um, label, amp_start, r0)
                    um_per_v = np.polyfit(*np.array(off_curve, dtype=float).T, 1)[0] if len(off_curve) > 1 else 1e4
                    off_static, amp_search = off, amp
                    off, amp, r, refine_curve = self.refine(arm, off, amp, r, px_um, label, um_per_v)
                    ch = dict(zoom=zoom, laser=laser, arm=arm, f_um=f, offset=off, amplitude=amp,
                              offset_static=off_static, amplitude_search=amp_search, refine_curve=refine_curve,
                              intensity=self.intensity, focus_curve=f_curve, offset_curve=off_curve,
                              amp_curve=amp_curve, profile_x_um=r['x_um'], profile_fwhm_um=r['fwhm_um'],
                              profile_smooth_um=r['fwhm_smooth_um'], uniformity=r['uniformity'],
                              mean_fwhm_um=float(np.mean(r['fwhm_um'])), fov_um=r['fov_um'],
                              seconds=time.time() - t0)
                    channels.append(ch)
                    self.say(f'{label}: F {f:.0f} um, offset {off:.3f} V, amplitude {amp:.3f} V, '
                             f'max/min FWHM {r["uniformity"]:.2f}')
                    if r['uniformity'] > UNIFORMITY_MAX:   # recorded; the other arms/lasers/zooms still run
                        self.failures.append(f'{label}: beam not uniform across the field of view: max/min FWHM '
                                             f'{r["uniformity"]:.2f} > {UNIFORMITY_MAX} at the best ETL amplitude '
                                             f'{amp} V.')
                        self.say(self.failures[-1])
        if self.failures:
            raise AutoadjustError('\n'.join(self.failures))
        return channels


def lr_warnings(channels):
    """Left/Right focus differences above LR_F_WARN_UM."""
    out = []
    by = {(c['zoom'], c['laser'], c['arm']): c['f_um'] for c in channels}
    for (zoom, laser, arm), f in by.items():
        if arm == 'Left' and (zoom, laser, 'Right') in by:
            d = by[(zoom, laser, 'Right')] - f
            if abs(d) > LR_F_WARN_UM:
                out.append(f'{zoom} / {laser}: Right-arm focus differs from Left by {d:+.0f} um '
                           f'(> {LR_F_WARN_UM:.0f} um): light sheets not coplanar?')
    return out


def write_results(path, channels):
    """Write the ETL values and the Left-arm F (else the first arm's) of each (laser, zoom) to the file.
    An arm that was not calibrated keeps its stored values."""
    for zoom, laser in dict.fromkeys((c['zoom'], c['laser']) for c in channels):
        stored = read_channel_settings(path, laser, zoom) or {}
        params = {k: stored.get(k, 0.0) for k in ('etl_l_offset', 'etl_l_amplitude', 'etl_r_offset', 'etl_r_amplitude')}
        mine = [c for c in channels if c['zoom'] == zoom and c['laser'] == laser]
        for c in mine:
            s = 'l' if c['arm'] == 'Left' else 'r'
            params[f'etl_{s}_offset'], params[f'etl_{s}_amplitude'] = c['offset'], c['amplitude']
        f = next((c['f_um'] for c in mine if c['arm'] == 'Left'), mine[0]['f_um'])
        write_channel_settings(path, laser, zoom, params, f)
        logger.info(f'ETL autoadjust: written {laser} - {zoom}: {params}, F {f:.1f} um -> {path}')


def run_with_restore(rig, job, progress=None, abort=None):
    """Run the calibration, write the file on success, and restore the microscope state - except when no beam
    is visible: then result['no_beam'] is True and the microscope is left as it is (Y unloaded, galvo parked,
    laser on) for the operator to fix it in the GUI; job['saved'] = the state to restore after the repeat
    (or an abort). Returns dict(ok, message, channels, warnings, job, no_beam)."""
    cal = Calibrator(rig, progress, abort)
    saved = job.get('saved') or rig.snapshot()   # a repeat after "no beam" restores the state from before the first run
    job['saved'] = saved
    rig.begin()
    result = dict(ok=False, message='', channels=[], warnings=[], job=job, no_beam=False)
    try:
        result['channels'] = cal.run(job)
        result['warnings'] = lr_warnings(result['channels'])
        write_results(job['file'], result['channels'])
        result['ok'] = True
        result['message'] = f'ETL adjustment successful. Saved to {job["file"]}'
    except NoBeam as e:
        result['message'], result['no_beam'] = str(e), True
    except AutoadjustError as e:
        result['message'] = str(e)
    except Exception as e:   # hardware errors: report, still restore
        logger.exception('ETL autoadjust failed')
        result['message'] = f'ETL adjustment failed: {type(e).__name__}: {e}'
    finally:
        result['channels'] = cal.channels
        try:
            if not result['no_beam']:   # no beam: leave it as it is for the operator (restored after the repeat)
                cal.say('restoring the microscope state')
                rig.restore(saved)
        except Exception as e:
            logger.exception('ETL autoadjust: restoring the state failed')
            result['message'] += f'\nRestoring the microscope state failed: {e}. Check Y, F, zoom and filter.'
        rig.end()
    logger.info(f'ETL autoadjust: {result["message"]}')
    return result


class CoreRig:
    """The microscope, through mesoSPIM_Core. All calls run in the Core thread."""
    ETL_KEYS = ('etl_l_offset', 'etl_l_amplitude', 'etl_r_offset', 'etl_r_amplitude')

    def __init__(self, core):
        self.core, self.state, self.cfg = core, core.state, core.cfg

    def _move(self, axis, value):
        if not self.core.move_absolute({f'{axis}_abs': value}, wait_until_done=True, use_internal_position=False):
            raise AutoadjustError(f'Stage move refused: {axis.upper()} -> {value:.0f} um (outside the soft limits?)')

    def _pos(self, axis):
        return float(self.state['position_absolute'][f'{axis}_pos'])

    def snapshot(self):
        keys = ('filter', 'zoom', 'laser', 'intensity', 'shutterconfig', 'galvo_l_amplitude') + self.ETL_KEYS
        return dict({k: self.state[k] for k in keys}, y=self._pos('y'), f=self._pos('f'))

    def begin(self):
        self.core.camera_worker.bypass_processing = True
        self.state['state'] = 'etl_autoadjust'

    def end(self):
        self.core.camera_worker.bypass_processing = False
        self.state['state'] = 'idle'
        self.core.sig_update_gui_from_state.emit()

    def restore(self, s):
        if self.state['zoom'] != s['zoom']:
            self.core.set_zoom(s['zoom'], wait_until_done=True, update_etl=False)
        self.core.set_filter(s['filter'], wait_until_done=True)
        self.core.set_shutterconfig(s['shutterconfig'])
        self.core.set_intensity(s['intensity'], wait_until_done=True)
        self.core.sig_state_request.emit({k: s[k] for k in ('galvo_l_amplitude',) + self.ETL_KEYS})
        # reload the ETL values of the original channel from the file (new ones after a successful run)
        self.core.set_laser(s['laser'], wait_until_done=True, update_etl=True)
        self._move('f', s['f'])
        self._move('y', s['y'])

    def y_unload(self):
        return float(self.cfg.stage_parameters['y_unload_position'])

    def move_y(self, y):
        self._move('y', y)

    def f(self):
        return self._pos('f')

    def f_limits(self):
        sp = self.cfg.stage_parameters
        return float(sp.get('f_min', -np.inf)), float(sp.get('f_max', np.inf))

    def move_f(self, f):
        self._move('f', f)

    def set_filter(self, name):
        self.core.set_filter(name, wait_until_done=True)

    def set_zoom(self, zoom):
        self.core.set_zoom(zoom, wait_until_done=True, update_etl=False)

    def set_laser(self, laser):
        self.core.set_laser(laser, wait_until_done=True, update_etl=False)

    def set_intensity(self, value):
        self.core.set_intensity(value, wait_until_done=True)

    def set_shutter(self, arm):
        self.core.set_shutterconfig(arm)

    def set_galvo_amplitude(self, value):
        self.core.sig_state_request.emit({'galvo_l_amplitude': value})   # the right galvo follows the left

    def etl(self, arm):
        s = 'l' if arm == 'Left' else 'r'
        return self.state[f'etl_{s}_offset'], self.state[f'etl_{s}_amplitude']

    def set_etl(self, arm, offset, amplitude):
        if not (ETL_V_LIMITS[0] <= offset - amplitude and offset + amplitude <= ETL_V_LIMITS[1]):
            raise AutoadjustError(f'ETL {offset:.3f} +/- {amplitude:.3f} V outside {ETL_V_LIMITS} V: refused.')
        s = 'l' if arm == 'Left' else 'r'
        self.core.sig_state_request.emit({f'etl_{s}_offset': offset, f'etl_{s}_amplitude': amplitude})

    def pixel_size(self, zoom):
        px = getattr(self.cfg, 'pixelsize', {}).get(zoom)
        return float(px) if px else self.cfg.camera_parameters['x_pixel_size_in_microns'] / magnification(zoom)

    def snap(self, timeout_s=10.0):
        """One full-resolution frame (processor chain bypassed), as shown in the camera window."""
        queue = self.core.frame_queue_display
        queue.clear()
        self.core.snap(write_flag=False)
        deadline = time.time() + timeout_s
        while not queue:
            if time.time() > deadline:
                raise AutoadjustError('No image from the camera.')
            time.sleep(0.005)
        return np.asarray(queue[0])


# ---------------------------------------------------------------- simulation (demo camera, tests)
SIM_GAIN_UM_PER_V = 10000.0    # waist travel per ETL volt
SIM_W0_UM, SIM_ZR_UM = 8.0, 600.0


def sim_truth(laser_index, mag, arm):
    """(best F um, ETL offset centring the waist V, needle amplitude for a 1 mm FOV per V) of the simulated rig."""
    f_best = 5000.0 + 30.0 * laser_index + 10.0 * mag + (8.0 if arm == 'Right' else 0.0)
    v0 = 2.4 + 0.05 * laser_index + (0.15 if arm == 'Right' else 0.0)
    return f_best, v0


def simulate_beam_image(shape, px_um, laser_index, mag, arm, f_um, offset, amplitude, intensity, rng=None):
    """Displayed-orientation uint16 image of a static beam along x, imaged with a rolling shutter that runs
    with the ETL ramp: column c sees ETL voltage offset + amplitude * (2c/W - 1). Includes defocus blur,
    background, noise, and bright moving and static spots (dust, scatter)."""
    rng = rng or np.random.default_rng()
    H, W = shape
    f_best, v0 = sim_truth(laser_index, mag, arm)
    c = np.arange(W)
    x = (c - W / 2) * px_um
    xw = (offset + amplitude * (2 * c / W - 1) - v0) * SIM_GAIN_UM_PER_V
    w = SIM_W0_UM * np.sqrt(1 + ((x - xw) / SIM_ZR_UM) ** 2)
    fwhm_px = np.sqrt(w ** 2 + (0.2 * (f_um - f_best)) ** 2 + (2 * px_um) ** 2) / px_um
    peak = 9000.0 * intensity / 20 / fwhm_px      # same power per column: narrower is brighter
    y = np.arange(H)[:, None] - (H / 2 + 0.01 * (c - W / 2))[None, :]
    img = 100 + peak[None, :] * np.exp(-4 * np.log(2) * y ** 2 / fwhm_px[None, :] ** 2)
    img += rng.normal(0, 5, img.shape)
    spots = np.vstack([np.random.default_rng(1).integers(0, (H, W), (10, 2)), rng.integers(0, (H, W), (20, 2))])
    for yy, xx in spots:
        img[max(0, yy - 1):yy + 2, max(0, xx - 1):xx + 2] += 2 * peak.max()
    return np.clip(img, 0, 65535).astype(np.uint16)


def sim_image_from_state(state, cfg, shape, rng=None):
    """simulate_beam_image() for the demo camera, from the mesoSPIM state."""
    zoom, laser = state['zoom'], state['laser']
    lasers = list(getattr(cfg, 'laserdict', {laser: None}))
    arm = 'Right' if state['shutterconfig'] == 'Right' else 'Left'
    s = 'l' if arm == 'Left' else 'r'
    px = getattr(cfg, 'pixelsize', {}).get(zoom) or cfg.camera_parameters['x_pixel_size_in_microns'] / magnification(zoom)
    return simulate_beam_image(shape, float(px), lasers.index(laser) if laser in lasers else 0, magnification(zoom), arm,
                               float(state['position_absolute']['f_pos']), state[f'etl_{s}_offset'],
                               state[f'etl_{s}_amplitude'], state['intensity'], rng)
