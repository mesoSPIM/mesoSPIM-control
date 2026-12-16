"""Automated ETL adjustment from images of a static (non-scanned) excitation beam.

For each zoom, arm (Left, Right) and laser the routine
1. with the ETL amplitude at 0, finds the ETL offset that puts the beam waist in the middle of the image
   (the waist position is linear in the offset: a line fit, 2-4 images),
2. focuses the detection (F) on the beam: the sharpest image within +/- F_RANGE_UM, by the DCT Shannon entropy
   (focus_metric(), as the Optimizer's autofocus; 7-10 images),
3. with the ETL sweep running, solves offset and amplitude from the waist TRACKING ERROR: three images, at the
   offset and at +/- a known step dV. For a Gaussian beam FWHM^2 = w0^2 + s^2 e^2 (e: distance of the waist from
   the exposed line), so the differences of FWHM^2 between the three images give e along the whole image, with
   its sign, in ETL volts - independent of w0, of the divergence s and of the ETL gain (tracking_error()). A line
   through it is the offset error (its value in the middle) and the amplitude error (its slope): one Newton step.
   2-3 steps of 3 images converge from a 20 % wrong amplitude and a waist 15 % of the field off.
4. keeps doing that while the ETL settles: a liquid lens creeps for minutes after its mean drive changed (on the
   benchtop the Right waist moved 70 um in 5 min after a 0.1 V offset change, enough to thicken the sheet by a
   third). The loop follows the ideal offset until it moves less than SETTLE_DRIFT_PER_MIN, or SETTLE_MAX_S
   have passed (then the result is the last solution, and the drift is a warning in the report).
The ETL settings hold for the camera exposure time and line interval of the run: the exposed line lags the
rolling-shutter front by half the exposure, so e.g. 20 -> 10 ms moves the best offset by amplitude x 5 ms / ramp time.
No grids: each search starts from the stored (or current) value and fits the physical model.
A beam that is not uniform enough (max/min FWHM > UNIFORMITY_MAX) is recorded and the run goes on with
the other arms, lasers and zooms, so the report shows all of them; the run then fails at the end. Any
other failure (no beam, no focus, waist not centred, ...) aborts the run at once. Nothing is written
after a failure; after a run that only failed on the uniformity the operator can save the values anyway
(result['can_apply'], apply_results()): they are still the best for that beam, and better than values set by eye. On success the ETL values and the Left-arm F positions are written to the channel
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
from scipy.optimize import linprog
from scipy.ndimage import median_filter, uniform_filter1d
from scipy.interpolate import make_smoothing_spline

from .beam_profile_gui_qt import analyse_beam, saturation, ASLM_UNIFORMITY_MAX
from .optimization import shannon_dct
from .channel_settings import read_channel_settings, write_channel_settings

logger = logging.getLogger(__name__)

# Calibration knobs. Change here if a rig needs other values.
F_RANGE_UM = 2000.0          # F search range around the start position, +/-
F_STEP_UM = 250.0            # coarse focus step at 2x zoom (x 2 / magnification at other zooms, F_STEP_LIMITS_UM)
F_STEP_LIMITS_UM = (50.0, 250.0)
F_TOL_UM = 10.0              # peak steps stop when the vertex is this close to a measured F
F_MAX_STEPS = 4
FOCUS_ROI_HALF_PX = 128      # focus metric: rows of the beam +/- this, the full image width
FOCUS_WIDTH_RATIO = 1.3      # focus search on the beam width (1/FWHM^2, narrowest beam) once it changes this much (max/min)
FOCUS_WIDTH_MAX_FOV = 0.05   # ... and the narrowest beam is below this fraction of the field of view (a real beam width)
FOCUS_SEGMENTS = 8           # the metric: median over the middle 3 of this many segments along the beam (see focus_metric())
FOCUS_DESPIKE_PX = 31        # focus metric on the running median along the beam: spots shorter than ~half this drop out
FOCUS_GAIN_MIN = 1.5         # the metric at the best F must be this x its lowest value seen, else "no focus found"
FOCUS_SPLINE_MIN_PTS = 5     # the peak is fitted with a smoothing spline: at least this many points (added near the peak)
FOCUS_NEIGHBOUR_MIN = 0.7    # a measured neighbour of the sharpest point below this x its metric: the peak is narrower than
                             # the spacing there, so the midpoint is measured (5x benchtop: 1.0 at the best F, 0.41 and 0.36
                             # one 100 um step away; the spline peak was then only known to about +/- 50 um)
FOCUS_REFINE_MIN_UM = 20.0   # ... down to this spacing
FOCUS_REFINE_MAX = 4         # at most this many such extra images
FINE_STEP = 0.5              # final focus fine-tune (sweep running, smallest median FWHM): step = this x the coarse step
FINE_MAX_EXTEND = 6          # ... outwards at most this many steps while the narrowest beam is at an end
FINE_MAX_EXTEND_WEAK = 10    # ... when the sharpness had no clear peak (a faint beam far out of focus)
FINE_GAIN_MIN = 1.1          # ... used only if the widest measured beam is this x the narrowest (else the F of the
                             # sharpness peak stays: at low zoom the beam hardly changes over the depth of focus)
CHECK_F_UM = (500.0, 1000.0)   # beam check: also look at the start F +/- these before handing back to the GUI
OFFSET_RANGE_V = (1.0, 4.0)  # allowed ETL offsets (amplitude 0)
OFFSET_GAIN_RATIO = 3.0      # offset step: a fitted waist travel per volt this far (or of the other sign) from the last laser's -> that one
OFFSET_PROBE_V = 0.25        # second offset, from the start one: the waist must move well beyond the noise
OFFSET_TOL = 0.005           # waist this close to the middle (fraction of the field): done
OFFSET_MAX_STEPS = 6
AMP_RANGE_V = (0.0, 1.0)     # allowed ETL amplitudes
ETL_V_LIMITS = (0.0, 5.0)    # hard ETL input limits: offset +/- amplitude must stay inside (damage beyond)
TRACK_SHIFT_FOV = (0.12, 0.3)   # sweep solve: images at the offset +/- the voltage that moves the waist by the
                             # beam length L (where FWHM^2 has doubled), within these limits x FOV
TRACK_TOL_FOV = 0.004        # solved: offset and amplitude errors move the waist by less than this x FOV (10 um at 5x) ...
TRACK_TOL_L = 0.1            # ... or this x L if that is more (0.1 L: the sheet is 0.5 % thicker)
TRACK_MAX_STEPS = 8          # Newton steps (3 images each) to get there; it takes 2-3
SETTLE_WINDOW_S = 40.0       # settled: the ideal offset, followed over this time (and >= 3 steps), ...
SETTLE_DRIFT_PER_MIN = 0.75  # ... moves the waist by less than this x the tolerance above per minute (8 um/min at 5x)
SETTLE_MAX_S = 120.0         # stop following a drifting ETL after this time per arm and channel (warning in the report)
UNIFORMITY_MAX = ASLM_UNIFORMITY_MAX   # max / min FWHM along the beam: 1.3, 30 % widening (Beam Profile tool, ASLM)
COVERAGE_MIN = 0.8           # the beam must be measured over this fraction of the field of view
CENTER_TOL = 0.05            # waist centring tolerance, fraction of the field of view
LR_F_WARN_UM = 20.0          # Left/Right focus difference above this: warning in the report
INTENSITY = 50               # start laser intensity, %; raised for a faint beam (BEAM_SIGNAL_TARGET), halved on saturation
BEAM_SIGNAL_TARGET = 2000    # counts above background at the beam's peak (median along it) to aim for once it is seen: a
                             # beam barely seen (on the benchtop in water, 488 nm 5x at 20 %: 60 counts on 280) vanishes when
                             # the next steps defocus it, and the offset search then fails ("beam waist not found next to")
INTENSITY_MAX = 100          # beam search: no beam at INTENSITY -> this (clear media, e.g. water, scatter little)
SEARCH_OFFSETS_V = (1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0)   # beam search, last: ETL offsets (amplitude 0) at each F
N_FRAMES = 3                 # snaps per setting, median
SATURATED_MIN_PX = 30        # the beam is saturated when at least this many pixels of the median image are at full scale
ARMS = ('Left', 'Right')
CHANNEL_S_GUESS = 90.0       # time per arm and channel for the progress estimate, until the first one is measured
# progress within a channel when its phase starts (fraction of the channel): beam check, offset, focus, sweep solve
PHASE_START = dict(beam=0.0, offset=0.05, focus=0.2, sweep=0.4)


class AutoadjustError(RuntimeError):
    """Calibration failed; the message is shown to the operator."""


class Aborted(AutoadjustError):
    pass


class NoBeam(AutoadjustError):
    pass


class NotUniform(AutoadjustError):
    """Every channel was adjusted, but a beam is less uniform than UNIFORMITY_MAX. Nothing is written, but the
    values are the best found and the operator may save them anyway (apply_results())."""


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
    signal = float(np.median((profs.max(axis=1) - bg)[found]))   # the beam's peak above background, counts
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
    res['signal'] = signal
    res['coverage'] = (res['x_um'][-1] - res['x_um'][0]) / res['fov_um'] if len(res['x_um']) > 1 else 0.0
    fw = median_filter(res['fwhm_um'], size=5, mode='nearest')
    res['fwhm_smooth_um'] = fw
    res['max_fwhm_um'] = float(fw.max())
    # the beam itself, for the report: rows around its axis, +/- 4 x the widest FWHM (at least 8 px)
    yc = np.polyval(res['axis_px'], W / 2)
    h = int(max(8, 4 * fw.max() / px_um))
    lo, hi = int(max(0, yc - h)), int(min(crop.shape[0], yc + h + 1))
    res['beam_img'] = crop[lo:hi].astype(np.float32)
    res['beam_y_um'] = ((lo - yc) * px_um, (hi - yc) * px_um)   # rows relative to the beam axis
    res['uniformity'] = float(fw.max() / fw.min())
    p = np.polyfit(res['x_um'], res['fwhm_um'] ** 2, 2)   # FWHM^2 along the beam: parabola (Gaussian beam)
    res['curv'] = float(p[0])                                # 0 for a uniform needle
    x = res['x_um']
    v = float(-p[1] / (2 * p[0])) if p[0] > 0 else np.nan
    half = (x[-1] - x[0]) / 2
    if not x[0] - half <= v <= x[-1] + half:
        # Waist more than half the measured range outside it: there the vertex of the parabola is a long
        # extrapolation of its curvature, which noise decides for a wide, dim, far-defocused beam (on the benchtop
        # it put a waist that was 1.3 fields outside into the image, and the offset search stopped there). Far
        # from the waist the FWHM grows linearly, FWHM = s |x - xw|: the root of a line, on the thin side.
        k = np.polyfit(x, res['fwhm_um'], 1)
        v = float(-k[1] / k[0]) if k[0] != 0 else np.nan
        if x[0] <= v <= x[-1]:
            v = np.nan
    res['waist_x_fit_um'] = v                                # also outside the image
    return res


def focus_metric(img, row=None):
    """Image sharpness for the detection focus: the normalized Shannon entropy of the 2D DCT (Royer et al. 2016,
    as the Optimizer's autofocus, utils/optimization.shannon_dct) of the beam rows, row +/- FOCUS_ROI_HALF_PX over
    the full width (row: the beam axis; None: the brightest row of the middle columns). Higher is sharper,
    independent of the laser power. Computed on the running median along the beam (FOCUS_DESPIKE_PX): the beam
    changes slowly along its axis, so its cross-section, which the focus sharpens, is kept, while small bright
    spots (particles stuck in the beam, which the median of the snaps keeps) drop out - DCT entropy rates any sharp
    structure as focus, and one such spot on the beam doubled it in a defocused image. Larger particles: the metric
    is the median over the 3 middle of FOCUS_SEGMENTS segments along the beam. Returns (metric, row).

    Not the beam FWHM: at low zoom the static beam is about as short as the 32 column bins of measure(), so its
    minimum FWHM is mostly the beam's own divergence and changes little with the focus (2x benchtop, 2026-12-16)."""
    a = np.asarray(img, dtype=float)
    H, W = a.shape
    if row is None:
        prof = np.median(a[:, max(0, W // 2 - 64):W // 2 + 64], axis=1)
        row = int(np.argmax(uniform_filter1d(prof, 9)))
    roi = a[max(0, row - FOCUS_ROI_HALF_PX):min(H, row + FOCUS_ROI_HALF_PX)]
    roi = median_filter(roi - np.median(roi), size=(1, FOCUS_DESPIKE_PX), mode='mirror')   # along the beam; mirror: an edge spot is not repeated
    # the median over the 3 middle segments along the beam: the offset step centres the waist there, and at 5x and
    # above only the waist region carries focus information (outside it the static beam is wide anyway); a particle
    # in one segment drops out (5x benchtop, Left: one at the image edge made a defocused image the sharpest)
    segs = np.array_split(roi, FOCUS_SEGMENTS, axis=1)
    mid = FOCUS_SEGMENTS // 2
    return float(np.median([shannon_dct(q) for q in segs[mid - 1:mid + 2]])), row


def focus_refine_points(pts, f_lo=-np.inf, f_hi=np.inf):
    """The F to measure next around a peak that is sharper than the point spacing: the midpoint between the
    sharpest point and each measured neighbour whose metric is below FOCUS_NEIGHBOUR_MIN x the peak, while that gap
    is wider than FOCUS_REFINE_MIN_UM. [] when the peak is resolved. pts: [(F, metric)]."""
    pts = sorted(pts)
    i = max(range(len(pts)), key=lambda j: pts[j][1])
    f0, top = pts[i]
    out = []
    for j in (i - 1, i + 1):
        if 0 <= j < len(pts) and pts[j][1] < FOCUS_NEIGHBOUR_MIN * top and abs(pts[j][0] - f0) > FOCUS_REFINE_MIN_UM:
            f = round((f0 + pts[j][0]) / 2, 1)
            if f_lo <= f <= f_hi:
                out.append(f)
    return out


def focus_peak(pts):
    """(F at the peak of the focus metric, the fitted curve [(F, metric)] or None). A cubic smoothing spline through
    all points, its smoothness chosen by generalized cross-validation (scipy make_smoothing_spline): no peak shape is
    assumed, and a flat or skewed top is followed. Its maximum is taken between the neighbours of the best measured
    point. With fewer than FOCUS_SPLINE_MIN_PTS points, or if the spline fails: the vertex of a Gaussian (parabola in
    log) through the points above half the peak, if among them; else the best measured point. On the simulated rig
    (40 searches, random starts) the spline was 2.8 um rms off the true focus, the Gaussian 5.3 um."""
    pts = sorted(pts)
    x, y = np.array(pts, dtype=float).T
    i = int(np.argmax(y))
    lo, hi = x[max(i - 1, 0)], x[min(i + 1, len(x) - 1)]
    if len(x) >= FOCUS_SPLINE_MIN_PTS:
        try:
            spl = make_smoothing_spline(x, y)
            g = np.linspace(lo, hi, 1001)
            curve = np.linspace(x[0], x[-1], 201)
            return float(g[np.argmax(spl(g))]), list(zip(curve, spl(curve)))
        except (ValueError, np.linalg.LinAlgError) as e:
            logger.debug(f'ETL autoadjust: focus spline failed ({e}), Gaussian instead')
    top = y[i]
    near = [(a, -np.log(b)) for a, b in pts if b >= top / 2]
    fit = _vertex(near) if len(near) >= 3 else None
    if fit and min(a for a, _ in near) <= fit[0] <= max(a for a, _ in near):
        # the curve too, for the report: the Gaussian (parabola in log) through the points above half the peak
        nx, ny = np.array(near).T
        k = np.polyfit(nx, ny, 2)
        curve = np.linspace(nx.min(), nx.max(), 201)
        return float(fit[0]), list(zip(curve, np.exp(-np.polyval(k, curve))))
    return float(x[i]), None


def _vertex(pts, w=None):
    """(x, y, coefficients) at the vertex of the least-squares parabola through pts [(x, y)], or None if not convex."""
    x, y = np.array(pts, dtype=float).T
    p = np.polyfit(x, y, 2, w=w)
    if p[0] <= 0:
        return None
    v = -p[1] / (2 * p[0])
    return float(v), float(np.polyval(p, v)), p


def tracking_error(r_mid, r_hi, r_lo, delta_v):
    """Waist tracking error of a swept (ASLM) beam, from three measure() results at ETL offsets V, V + delta_v and
    V - delta_v (same amplitude). Returns dict(x_um, err_v, alpha, beta, d2) or None if it cannot be measured.

    err_v(x) = V - (the offset that would put the waist on the exposed line at x). With e the waist distance from
    the exposed line and g the waist travel per volt, FWHM^2 = w0^2 + s^2 e^2 (Gaussian beam), so
        D+ = FWHM^2(V + dV) - FWHM^2(V) = s^2 (2 e g dV + g^2 dV^2),   D- likewise with -dV,
        e / g = dV / 2 x (D+ - D-) / (D+ + D-).
    w0, s, g and anything else common to the three images (detection blur, a bump in the beam) cancel; D+ + D- is
    the same everywhere, so its median is used. alpha, beta: the line err_v = alpha + beta xi, xi = -1..1 across
    the field of view, that leaves the smallest LARGEST error (minimax_line()): alpha is the offset error, beta the
    amplitude error seen at the image edge. A sweep that is not linear leaves a curved error whatever the offset
    and amplitude; the sheet is judged by its thickest place (max/min FWHM), so that curve is centred between its
    extremes, not on its mean. On the benchtop (488 nm, 5x, Left) the least-squares line left +105 um at one edge
    and -42 um inside: 9.3 um FWHM at that edge against 7.4 um."""
    rs = (r_mid, r_hi, r_lo)
    if any(r is None for r in rs):
        return None
    fov = r_mid['fov_um']
    lo, hi = max(r['x_um'][0] for r in rs), min(r['x_um'][-1] for r in rs)
    x = r_mid['x_um'][(r_mid['x_um'] >= lo) & (r_mid['x_um'] <= hi)]
    if len(x) < 8 or x[-1] - x[0] < 0.5 * fov:
        return None
    f2 = [np.interp(x, r['x_um'], r['fwhm_um']) ** 2 for r in rs]
    dp, dm = f2[1] - f2[0], f2[2] - f2[0]
    den = float(np.median(dp + dm))
    if den <= 0:
        return None
    err = delta_v / 2 * (dp - dm) / den
    xi = (x - fov / 2) / (fov / 2)
    alpha, beta = minimax_line(xi, err)
    return dict(x_um=x, err_v=err, alpha=alpha, beta=beta, d2=den / 2)   # d2 = (s g dV)^2


def minimax_line(xi, err):
    """(alpha, beta) of the line alpha + beta xi with the smallest largest distance to err(xi). The noise of the
    single points must not decide it, so the line is fitted to a smooth curve through them: a polynomial of
    degree <= 5 (one pass of outlier rejection), evaluated at the points."""
    xi, err = np.asarray(xi, dtype=float), np.asarray(err, dtype=float)
    deg = int(np.clip(len(xi) // 4, 1, 5))
    res = err - np.polyval(np.polyfit(xi, err, deg), xi)
    ok = np.abs(res) <= max(3 * 1.4826 * np.median(np.abs(res - np.median(res))), 1e-12)
    if ok.sum() < 8:
        ok[:] = True
    smooth = np.polyval(np.polyfit(xi[ok], err[ok], int(np.clip(ok.sum() // 4, 1, 5))), xi)
    # min t with |smooth - alpha - beta xi| <= t at every point
    one = np.ones_like(xi)
    sol = linprog([0, 0, 1], A_ub=np.vstack([np.c_[-one, -xi, -one], np.c_[one, xi, -one]]),
                  b_ub=np.r_[-smooth, smooth], bounds=[(None, None)] * 3)
    if not sol.success:   # never seen; the least-squares line then
        beta, alpha = np.polyfit(xi[ok], err[ok], 1)
        return float(alpha), float(beta)
    return float(sol.x[0]), float(sol.x[1])


class Calibrator:
    def __init__(self, rig, progress=None, abort=None, status=None):
        self.rig = rig
        self.progress = progress or (lambda text: None)
        self.status = status or (lambda fraction, seconds_left: None)   # progress bar and time estimate
        self.n_channels, self.i_channel, self.phase = 1, 0, 0.0
        self.channel_t0, self.channel_s = time.time(), []   # start of the current channel, durations of the done ones
        self.abort = abort or threading.Event()
        self.intensity = INTENSITY
        self.channels = []   # results so far, also kept when a later channel fails
        self.failures = []   # non-uniform channels: the run goes on, then fails at the end
        self.focus_enabled = True   # job['focus']: False = F is neither optimized nor moved
        self.focus_dir = None       # job['focus_images_dir']: every focus image is saved there (diagnosis)

    def say(self, text):
        logger.info(f'ETL autoadjust: {text}')
        self.progress(text)
        self.report_status()

    def start_phase(self, name):
        self.phase = max(self.phase, PHASE_START[name])   # never backwards (focus before offset: no beam at first)
        self.report_status()

    def report_status(self):
        """Fraction done and seconds left, to status(). A channel (arm, laser, zoom) is expected to take as long as
        the mean of the ones done (CHANNEL_S_GUESS before): within it, the time spent so far, but at least the start
        of its phase, and at most 97 % until it is done (the sweep solve follows the ETL until it holds still)."""
        per = float(np.mean(self.channel_s)) if self.channel_s else CHANNEL_S_GUESS
        spent = time.time() - self.channel_t0
        within = min(max(self.phase, spent / per), 0.97) if self.i_channel < self.n_channels else 0.0
        left = (self.n_channels - self.i_channel - within) * per if self.i_channel < self.n_channels else 0.0
        # never backwards: the time per channel is re-estimated when one is done
        self.fraction = max(getattr(self, 'fraction', 0.0), min((self.i_channel + within) / self.n_channels, 1.0))
        self.status(self.fraction, max(left, 0.0))

    def check_abort(self):
        if self.abort.is_set():
            raise Aborted('Aborted by the user.')

    def image(self):
        """Median of N_FRAMES snaps; halves the intensity and retakes while the BEAM is saturated: at least
        SATURATED_MIN_PX pixels at full scale in the median image. A bright particle drifting through the beam
        saturates a few pixels of one frame only, and must not dim the laser (on the benchtop two such particles
        took it from 33 to 8 %, and the defocused beam of the first image was then too faint to be found)."""
        while True:
            self.check_abort()
            frames = [self.rig.snap() for _ in range(N_FRAMES)]
            med = np.median(np.stack(frames), axis=0)
            saturated, _, n = saturation(med.astype(frames[0].dtype))
            if not (saturated and n >= SATURATED_MIN_PX):
                return med.astype(float)
            if self.intensity <= 1:
                raise AutoadjustError('Image saturated even at 1 % laser intensity: reduce the camera exposure.')
            self.intensity = max(1, self.intensity // 2)
            self.say(f'saturated, laser intensity -> {self.intensity} %')
            self.rig.set_intensity(self.intensity)

    def save_focus_image(self, label, f, img, r, metric=np.nan):
        """Diagnosis (job['focus_images_dir']): the image as 16-bit TIFF, <zoom>_<laser>_<arm>_F<F>um.tif, and a
        row in focus.csv (img None: the row of the best F). A failure is logged and does not stop the run."""
        if not self.focus_dir:
            return
        try:
            import tifffile
            os.makedirs(self.focus_dir, exist_ok=True)
            name = re.sub(r'[^0-9A-Za-z.]+', '_', label).strip('_') + f'_F{f:.1f}um.tif'
            csv = os.path.join(self.focus_dir, 'focus.csv')
            new = not os.path.isfile(csv)
            with open(csv, 'a') as out:
                if new:
                    out.write('channel;F_um;focus_metric;min_fwhm_um;min_x_um;max_fwhm_um;laser_intensity_pct;file\n')
                if img is None:
                    out.write(f'{label};{f:.1f};best F;;;;;;\n')
                    return
                tifffile.imwrite(os.path.join(self.focus_dir, name),
                                 np.clip(np.rint(img), 0, 65535).astype(np.uint16))
                stats = (f"{r['min_fwhm_um']:.2f};{r['min_x_um']:.0f};{r['max_fwhm_um']:.2f}" if r is not None
                         else 'no beam;;')
                out.write(f'{label};{f:.1f};{metric:.6f};{stats};{self.intensity};{name}\n')
        except Exception as e:
            logger.warning(f'ETL autoadjust: saving the focus image failed: {e}')

    def measure_at(self, setter, value, px_um):
        setter(value)
        return measure(self.image(), px_um)

    def brighten(self, label, px_um):
        """A beam just seen: raise the laser until its peak is BEAM_SIGNAL_TARGET counts above the background
        (proportional steps, the laser power is not linear in the setting near its threshold; at most INTENSITY_MAX).
        A faint beam is lost when the ETL offset and focus steps defocus it. image() halves it again on saturation."""
        for _ in range(4):
            r = measure(self.image(), px_um)
            if r is None or r['signal'] >= BEAM_SIGNAL_TARGET or self.intensity >= INTENSITY_MAX:
                return
            new = int(min(INTENSITY_MAX, np.ceil(self.intensity * min(4.0, BEAM_SIGNAL_TARGET / max(r['signal'], 1.0)))))
            if new <= self.intensity:
                return
            self.say(f'{label}: faint beam ({r["signal"]:.0f} counts above background): laser intensity '
                     f'{self.intensity} -> {new} %')
            self.intensity = new
            self.rig.set_intensity(new)

    def check_beam(self, arm, label, px_um, f_start, off_start):
        """Before optimizing: the beam must be visible in the image. Looks at the current F (where the operator may
        have focused it), the start F and CHECK_F_UM around it, at the start ETL offset (amplitude 0); then with
        the laser at INTENSITY_MAX; then, still at INTENSITY_MAX, at the ETL offsets SEARCH_OFFSETS_V at each of
        these F (in clear media such as water the beam is faint, and a waist far outside the image spreads it out).
        F is not moved when focus optimization is off. Returns (F, ETL offset) where the beam is seen; the laser
        intensity stays where it was found (halved again by image() if it saturates). If not seen anywhere, NoBeam:
        the run hands control back to the GUI with the microscope as it is, so the operator can fix it and repeat."""
        rig = self.rig
        if self.focus_enabled:
            lo, hi = rig.f_limits()
            f_start = float(np.clip(f_start, lo, hi))
            fs = [rig.f(), f_start] + [f_start + s * d for d in CHECK_F_UM for s in (-1, 1)]
            fs = [f for f in dict.fromkeys(round(f, 1) for f in fs) if lo <= f <= hi]
        else:   # F is not touched (no motorized focus)
            fs = [rig.f()]
        set_off = lambda v: rig.set_etl(arm, offset=v, amplitude=0.0)

        def seen(f, off, what):
            self.check_abort()
            if self.focus_enabled and abs(rig.f() - f) > 0.05:
                rig.move_f(f)
            set_off(off)
            self.say(f'{label}: looking for the beam ({what}F = {f:.0f} um, ETL offset {off:.2f} V, '
                     f'laser {self.intensity} %)')
            return measure(self.image(), px_um) is not None

        def found(f, off):
            self.say(f'{label}: beam visible (F = {f:.0f} um, ETL offset {off:.2f} V, laser {self.intensity} %)')
            self.brighten(label, px_um)
            return f, off

        for f in fs:                               # 1. as set up
            if seen(f, off_start, ''):
                return found(f, off_start)
        if self.intensity < INTENSITY_MAX:         # 2. a faint beam: the laser at full power
            self.intensity = INTENSITY_MAX
            rig.set_intensity(self.intensity)
            self.say(f'{label}: no beam seen: laser intensity -> {self.intensity} %')
            for f in fs:
                if seen(f, off_start, ''):
                    return found(f, off_start)
        offs = [v for v in SEARCH_OFFSETS_V if abs(v - off_start) > 1e-3]
        self.say(f'{label}: no beam seen: ETL offset scan {offs[0]:.1f}..{offs[-1]:.1f} V')
        for f in fs:                               # 3. the waist may be far outside the image: ETL offset scan
            for off in offs:
                if seen(f, off, 'offset scan, '):
                    return found(f, off)
        set_off(off_start)
        if self.focus_enabled:
            rig.move_f(f_start)
        where = (f'F = {", ".join(f"{f:.0f}" for f in sorted(fs))} um' if self.focus_enabled
                 else 'F not moved: focus optimization is off')
        raise NoBeam(f'{label}: no laser beam visible in the camera image (looked at {where}; ETL offset '
                     f'{off_start:.2f} V and {SEARCH_OFFSETS_V[0]:.1f}..{SEARCH_OFFSETS_V[-1]:.1f} V; laser up to '
                     f'{INTENSITY_MAX} %).\n\n'
                     'Control is back in the main window: Y unloaded, galvo parked, laser and filter set. '
                     'Please check:\n\n'
                     '  - Is the laser turned on?\n'
                     '  - Are the laser shutters open?\n'
                     '  - Is the immersion chamber in the correct position (the light sheet should be in its centre)?\n'
                     + ('  - Is the detection focused near the beam? Use Live and the F buttons on the Movement tab.\n\n'
                        if self.focus_enabled else
                        '  - Is the detection focused on the beam? Use Live and focus by hand.\n\n')
                     + 'When the beam is visible, press Repeat ETL optimization.')

    # ---------------------------------------------------------------- steps
    def focus(self, f_start, px_um, label):
        """Detection focus: the F with the sharpest beam image, by focus_metric() (DCT Shannon entropy; higher is
        sharper). Near its peak the metric is close to a Gaussian in F, so the search works on log(metric), a
        parabola there: the start F and +/- the coarse step (F_STEP_UM at 2x, x 2 / magnification), outwards while
        the best point is at an end, then the vertex of the parabola through the best point and its neighbours,
        measured, until it is within F_TOL_UM of a measured F; then at least FOCUS_SPLINE_MIN_PTS points (half
        steps next to the best one); midpoints next to a peak sharper than the spacing (focus_refine_points(), at most
        FOCUS_REFINE_MAX images); the peak of a smoothing spline through all of them (focus_peak()).
        The metric adapts: as soon as the static beam's narrowest FWHM changes by FOCUS_WIDTH_RATIO over the points
        measured (and is a real width, FOCUS_WIDTH_MAX_FOV), the search works on 1/FWHM^2 instead, for all points
        (self.focus_mode 'width'). DCT entropy is highest for white noise: a faint beam (water) that defocuses
        becomes noise and looks sharper (5x benchtop, Left: the beam widened from 64 to 238 um while the sharpness
        rose 5x, and the search went 900 um the wrong way). At low zoom the width hardly changes and the sharpness
        stays (2x: 1.06-1.14x over the first three images).
        Returns (best F, [(F, metric / its peak)]); the spline is in self.focus_fit."""
        self.start_phase('focus')
        lo, hi = self.rig.f_limits()
        f_lo, f_hi = max(lo, f_start - F_RANGE_UM), min(hi, f_start + F_RANGE_UM)
        step = float(np.clip(F_STEP_UM * 2.0 / getattr(self, 'mag', 2.0), *F_STEP_LIMITS_UM))
        seen, beam = {}, {}   # F -> focus metric; F -> beam found by measure()
        sharp, wid = {}, {}   # F -> sharpness; F -> narrowest beam FWHM (um, inf if not measured)
        row = None            # the beam rows of the metric: set at the first image with the beam, then the same
        self.focus_mode = 'sharpness'
        fov = [None]

        def value(f):
            if self.focus_mode == 'sharpness':
                return sharp[f]
            return 1.0 / wid[f] ** 2 if np.isfinite(wid[f]) and wid[f] > 0 else 0.0

        def adapt():   # the beam width changes clearly: search on it (in place: seen is shared)
            w = [wid[f] for f in seen if np.isfinite(wid[f])]
            if (self.focus_mode == 'sharpness' and len(w) >= 3 and fov[0] and min(w) < FOCUS_WIDTH_MAX_FOV * fov[0]
                    and max(w) >= FOCUS_WIDTH_RATIO * min(w)):
                self.focus_mode = 'width'
                self.say(f'{label}: the beam width changes {max(w) / min(w):.1f}x over the focus points: '
                         f'focusing on the narrowest beam')
                for f in seen:
                    seen[f] = value(f)

        def m(f):
            nonlocal row
            f = round(float(np.clip(f, f_lo, f_hi)), 1)
            if f not in seen:
                self.say(f'{label}: focus F = {f:.0f} um')
                self.rig.move_f(f)
                img = self.image()
                r = measure(img, px_um)
                if row is None and r is not None:
                    row = focus_metric(img)[1]
                sharp[f], beam[f] = (focus_metric(img, row)[0] if row is not None else 0.0), r is not None
                wid[f] = float(np.min(r['fwhm_smooth_um'])) if r is not None else np.inf
                if r is not None:
                    fov[0] = r['fov_um']
                seen[f] = value(f)
                self.save_focus_image(label, f, img, r, sharp[f])
            return seen[f]

        def edge_error():
            return AutoadjustError(f'{label}: no focused beam image within F {f_lo:.0f}..{f_hi:.0f} um '
                                   f'(sharpest at the range edge or no clear peak).')

        # 1. the beam: start F, then outwards until it is seen (the metric's rows are set on it)
        c = None
        for k in range(int(F_RANGE_UM // step) + 1):
            for f in ((f_start,) if k == 0 else (f_start - k * step, f_start + k * step)):
                if f_lo <= f <= f_hi:
                    m(f)
                    if beam[round(float(f), 1)]:
                        c = round(float(f), 1)
                        break
            if c is not None:
                break
        if c is None:
            raise AutoadjustError(f'{label}: no beam found while focusing (F {f_lo:.0f}..{f_hi:.0f} um). '
                                  'Is the laser on, the chamber in place and filled with medium?')
        seen = {c: seen[c]}   # images before the beam was seen have no metric rows: measured again if needed

        def best():
            adapt()
            pts = sorted(seen.items())
            return pts, max(range(len(pts)), key=lambda j: pts[j][1])

        # 2. coarse: the best point needs a measured neighbour on each side (outwards while it is at an end)
        m(c - step)
        m(c + step)
        for _ in range(int(2 * F_RANGE_UM // step)):
            pts, i = best()
            if 0 < i < len(pts) - 1:
                break
            f = pts[i][0] + (step if i else -step)
            if not f_lo <= f <= f_hi:
                raise edge_error()
            m(f)
        # 3. peak steps: vertex of the parabola in log(metric) through the best point and its neighbours
        for _ in range(F_MAX_STEPS):
            pts, i = best()
            if not 0 < i < len(pts) - 1:   # a later point topped it at an end: on outwards
                f = round(pts[i][0] + (step if i else -step), 1)
                if not f_lo <= f <= f_hi or f in seen:
                    raise edge_error()
                m(f)
                continue
            fit = _vertex([(x, -np.log(max(y, 1e-12))) for x, y in pts[i - 1:i + 2]])
            if fit is None:
                break
            f = round(float(np.clip(fit[0], pts[i - 1][0], pts[i + 1][0])), 1)
            if min(abs(f - x) for x, _ in pts) < F_TOL_UM:
                break
            m(f)
        pts, i = best()
        top = pts[i][1]
        if not 0 < i < len(pts) - 1:
            raise edge_error()
        self.focus_weak = False
        if top < FOCUS_GAIN_MIN * min(v for _, v in pts):
            for f in (pts[0][0] - 2 * step, pts[-1][0] + 2 * step):   # a shallow peak: look further out
                if f_lo <= f <= f_hi:
                    m(f)
            pts, i = best()
            top = pts[i][1]
            if not 0 < i < len(pts) - 1:
                raise edge_error()
            if top < FOCUS_GAIN_MIN * min(v for _, v in pts):
                # no clear sharpness peak (a faint beam far out of focus: 5x, Left arm in water): go on from the
                # sharpest point; the last step (fine_focus(), the narrowest swept sheet) searches further
                self.focus_weak = True
                self.say(f'{label}: no clear sharpness peak (peak {top / min(v for _, v in pts):.2f} x its lowest '
                         f'value): F from the beam width in the last step')
        # 4. enough points around the peak for the spline: half a coarse step on each side of the best one
        for _ in range(FOCUS_SPLINE_MIN_PTS):
            pts, i = best()
            if len(pts) >= FOCUS_SPLINE_MIN_PTS:
                break
            f = next((round(pts[i][0] + d, 1) for d in (-step / 2, step / 2)
                      if f_lo <= pts[i][0] + d <= f_hi and min(abs(pts[i][0] + d - x) for x, _ in pts) > step / 4),
                     None)
            if f is None:   # both half steps are next to points already measured (vertex steps landed there): the
                # middle of the widest gap between neighbouring points (4x simulated rig: -165, -38, 0, +88 um -> -101)
                xs = [x for x, _ in pts]
                gap, j = max((xs[k + 1] - xs[k], k) for k in range(len(xs) - 1))
                f = round((xs[j] + xs[j + 1]) / 2, 1) if gap > step / 4 else None
            if f is None:
                break
            m(f)
        # 5. a peak sharper than the point spacing (high zoom, or a coarse step for this objective): midpoints next to
        # it until both neighbours are within FOCUS_NEIGHBOUR_MIN of the peak (focus_refine_points())
        extra = 0
        while extra < FOCUS_REFINE_MAX:
            new = [f for f in focus_refine_points(best()[0], f_lo, f_hi) if f not in seen][:FOCUS_REFINE_MAX - extra]
            if not new:
                break
            for f in new:
                m(f)
            extra += len(new)
        pts, i = best()
        top = pts[i][1]
        # 6. the peak of a smoothing spline through all points (focus_peak())
        f_best, fit = focus_peak(pts)
        f_best = round(f_best, 1)
        self.save_focus_image(label, f_best, None, None)   # the CSV gets the F found
        self.rig.move_f(f_best)
        self.focus_fit = [(f, v / top) for f, v in fit] if fit else []   # for the report
        return f_best, [(f, v / top) for f, v in pts]

    def fine_focus(self, label, px_um, f0):
        """Last step: F for the narrowest light sheet, with the ETL sweep running at the solved offset and amplitude
        (the sheet is then uniform, and its median FWHM along the image is what an acquisition gets). Detection
        defocus adds in quadrature, so FWHM^2 is a parabola in F: f0 (the sharpness peak) and +/- FINE_STEP x the
        coarse step, outwards while the narrowest beam is at an end, then the vertex of a parabola through FWHM^2,
        measured, and fitted again. A faint beam can fool the sharpness metric (5x benchtop, Left arm in water: a
        spike in one image put F where the beam was 39-42 um wide; 207 um away it was 12 um). Returns
        (F, [(F, median FWHM)], beam measurement at F); F is f0 when the FWHM hardly changes (FINE_GAIN_MIN)."""
        lo, hi = self.rig.f_limits()
        step = FINE_STEP * float(np.clip(F_STEP_UM * 2.0 / getattr(self, 'mag', 2.0), *F_STEP_LIMITS_UM))
        seen, rs = {}, {}

        def m(f):
            f = round(float(np.clip(f, lo, hi)), 1)
            if f not in seen:
                self.check_abort()
                self.say(f'{label}: focus fine-tune, F = {f:.0f} um')
                self.rig.move_f(f)
                r = measure(self.image(), px_um)
                ok = r is not None and r['coverage'] >= COVERAGE_MIN
                seen[f] = float(np.median(r['fwhm_smooth_um'])) if ok else np.inf
                rs[f] = r
            return seen[f]

        for f in (f0, f0 - step, f0 + step):
            m(f)
        for _ in range(FINE_MAX_EXTEND_WEAK if getattr(self, 'focus_weak', False) else FINE_MAX_EXTEND):
            pts = sorted(seen.items())
            i = int(np.argmin([w for _, w in pts]))
            if 0 < i < len(pts) - 1:
                break
            f = pts[i][0] + (-step if i == 0 else step)
            if not lo <= f <= hi or round(f, 1) in seen:
                break
            m(f)
        for _ in range(2):   # vertex of FWHM^2 through the narrowest point and its neighbours (all finite points)
            pts = sorted((f, w) for f, w in seen.items() if np.isfinite(w))
            if len(pts) < 3:
                break
            i = int(np.argmin([w for _, w in pts]))
            near = pts[max(0, i - 2):i + 3]
            x, y = np.array(near).T
            k = np.polyfit(x, y ** 2, 2)
            if k[0] <= 0:
                break
            v = float(np.clip(-k[1] / (2 * k[0]), x.min(), x.max()))
            if min(abs(v - f) for f in seen) < F_TOL_UM:
                break
            m(v)
        pts = sorted((f, w) for f, w in seen.items() if np.isfinite(w))
        if len(pts) < 3 or max(w for _, w in pts) < FINE_GAIN_MIN * min(w for _, w in pts):
            self.say(f'{label}: focus fine-tune: the beam width hardly changes with F, F stays {f0:.0f} um')
            self.rig.move_f(f0)
            return f0, pts, rs.get(round(f0, 1))
        f_best = min(pts, key=lambda q: q[1])[0]
        x, y = np.array(pts).T
        i = int(np.argmin(y))
        near = slice(max(0, i - 2), i + 3)
        k = np.polyfit(x[near], y[near] ** 2, 2) if len(x[near]) >= 3 else (0, 0, 0)
        if k[0] > 0 and x[near].min() <= -k[1] / (2 * k[0]) <= x[near].max():
            f_best = round(float(-k[1] / (2 * k[0])), 1)
        if min(abs(f_best - f) for f in seen) >= F_TOL_UM:
            m(f_best)
        f_best = f_best if f_best in rs and rs[f_best] is not None else min(pts, key=lambda q: q[1])[0]
        self.rig.move_f(f_best)
        self.say(f'{label}: focus fine-tune: F {f0:.0f} -> {f_best:.0f} um, median FWHM {seen.get(round(f0, 1), np.nan):.1f} '
                 f'-> {seen[f_best]:.1f} um ({len(seen)} images)')
        return f_best, sorted(seen.items()), rs[f_best]

    def offset(self, arm, px_um, label, v_start, gain=None):
        """ETL offset (amplitude 0) that puts the waist in the middle of the image. The waist position (vertex
        of the FWHM^2 parabola along the beam, also outside the image) is linear in the offset: the start
        offset, one OFFSET_PROBE_V away (towards the middle of the range), then the zero of a line through all
        points, weighted towards those near the middle (a waist far outside the image is less certain). 3-4 images. Returns (offset, [(offset, waist x)], beam measurement at the offset).
        gain: the waist travel per volt (um/V, signed) of the last laser on this arm and zoom, or None. With it, the
        probe goes towards the middle, and a line whose slope has the other sign or is more than OFFSET_GAIN_RATIO
        off is replaced by the gain through the best point (561 Right, benchtop: two poorly measured points, a
        waist far outside the image imaged 1 mm out of focus, gave a line of the wrong sign, and the search ran to
        the 4 V limit)."""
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
        if gain:   # towards the middle, as the last laser's waist travel says
            probe = OFFSET_PROBE_V * float(np.sign((center - pts[0][1]) / gain) or 1.0)
        for _ in range(OFFSET_MAX_STEPS):
            best = sorted(pts, key=lambda q: abs(q[1] - center))
            if abs(best[0][1] - center) <= OFFSET_TOL * fov and len(best) > 1:   # 2 points: the gain (um/V)
                break
            if len(best) < 2:   # the probe: away from the start, the other side if that gave no waist
                v = next((v for v in (pts[0][0] + probe, pts[0][0] - probe) if round(v, 3) not in tried), None)
                if v is None:
                    raise AutoadjustError(f'{label}: beam waist not found next to ETL offset {pts[0][0]:.3f} V.')
            else:
                v, x = np.array(best).T
                k = np.polyfit(v, x, 1, w=1 / (np.abs(x - center) + fov / 4))
                if gain and not 1 / OFFSET_GAIN_RATIO < k[0] / gain < OFFSET_GAIN_RATIO:
                    self.say(f'{label}: waist travel {k[0] / 1000:+.2f} mm/V does not match the last laser\'s '
                             f'{gain / 1000:+.2f} mm/V: its value is used')
                    k = (gain, best[0][1] - gain * best[0][0])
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

    def refine(self, arm, off, px_um, label, um_per_v, r0):
        """Offset and amplitude with the sweep running, and settled (steps 3 and 4 of the module docstring).
        off: the static centring offset; um_per_v: waist travel per ETL volt, signed (both from the offset step);
        r0: the static, focused beam at that offset: its length L sets the size of the +/- dv step (the waist
        moves by L: FWHM^2 doubles, a clear signal also for a long beam at low zoom) and the tolerance.
        Each step: images at the offset and +/- dv -> tracking_error() -> offset -= alpha, and the amplitude
        scaled by G / (G + beta), G = fov / 2 / um_per_v being the volts the ETL must sweep from the middle to
        the edge of the image (the first amplitude is |G|: the ramp as long as the camera readout). Steps go on
        until the solution holds still (see SETTLE_*). Returns (offset, amplitude, measurement, info)."""
        fov = r0['fov_um']
        L = r0['min_fwhm_um'] / np.sqrt(r0['curv']) if r0['curv'] > 0 else fov   # FWHM^2 = w^2 (1 + (x / L)^2)

        def scales(g):   # G, the tolerance and the +/- step, in volts, for the gain g
            return (fov / 2 / g, max(TRACK_TOL_FOV * fov, TRACK_TOL_L * L) / abs(g),
                    float(np.clip(L, TRACK_SHIFT_FOV[0] * fov, TRACK_SHIFT_FOV[1] * fov)) / abs(g))
        G, tol, dv = scales(um_per_v)
        now = getattr(self.rig, 'now', time.time)
        set_etl = lambda v: self.rig.set_etl(arm, offset=v[0], amplitude=v[1])

        def fit(o, a):   # inside the allowed ranges, with room for the +/- dv images
            a = float(np.clip(a, 0.01, AMP_RANGE_V[1]))
            lo = max(OFFSET_RANGE_V[0], ETL_V_LIMITS[0] + a) + dv
            hi = min(OFFSET_RANGE_V[1], ETL_V_LIMITS[1] - a) - dv
            if lo > hi:
                raise AutoadjustError(f'{label}: ETL offset {o:.3f} V with amplitude {a:.3f} V does not fit in '
                                      f'{ETL_V_LIMITS} V.')
            return round(float(np.clip(o, lo, hi)), 4), round(a, 4)

        def cost(q):
            return q['max_fwhm_um'] if q is not None and q['coverage'] >= COVERAGE_MIN else np.inf

        o, a = fit(off, abs(G))
        a_start, t0, track, first_ok, drift, settled, regained = a, now(), [], None, np.nan, False, 0
        while True:
            self.check_abort()
            self.say(f'{label}: sweep solve {len(track) + 1}, offset {o:.3f} V, amplitude {a:.3f} V')
            rs = [self.measure_at(set_etl, v, px_um) for v in ((o, a), (o + dv, a), (o - dv, a))]
            e = tracking_error(*rs, dv)
            if e is None:
                raise AutoadjustError(f'{label}: beam not measurable with the sweep running '
                                      f'(ETL offset {o:.3f} V, amplitude {a:.3f} V).')
            # the gain seen by the three images: D+ + D- = 2 (s g dV)^2, s^2 = the static curvature. The static
            # gain of the offset step can be far off (a waist well outside the image is poorly located: 33 instead
            # of 7 um/mV on the benchtop, so the first amplitude was 5x too small and the +/- step invisible)
            g_seen = np.sqrt(e['d2'] / r0['curv']) / dv if r0['curv'] > 0 else abs(um_per_v)
            if not 0.6 < g_seen / abs(um_per_v) < 1.6 and regained < 3 and not track:
                self.say(f'{label}: waist travel {abs(um_per_v) / 1000:.1f} -> {g_seen / 1000:.1f} um/mV (seen with the sweep)')
                um_per_v, regained = float(np.sign(um_per_v) * g_seen), regained + 1
                G, tol, dv = scales(um_per_v)
                o, a = fit(off, abs(G))
                a_start = a
                continue
            ratio = (G + e['beta']) / G     # ETL volts swept / volts needed
            if ratio < 0.2:
                raise AutoadjustError(f'{label}: the beam waist does not follow the rolling shutter (it sweeps '
                                      f'{ratio:+.1f} x the needed way). Check the ETL ramp direction (rising/falling '
                                      'swapped between the arms), the camera scan direction and the timing.')
            ideal = (o - e['alpha'], a / ratio)
            # solved: both errors are small against the +/- dv images. Not < tol: a drifting ETL leaves an offset
            # error at every step, and the amplitude error of one step is noisy (+/- 2 % on the benchtop Right
            # arm); both are dealt with below, by following and by averaging, not by calling the step unsolved
            ok = abs(e['beta']) < dv / 4 and abs(e['alpha']) < dv / 4
            track.append(dict(t=now() - t0, offset=o, amplitude=a, ideal_offset=ideal[0], ideal_amplitude=ideal[1],
                              alpha=e['alpha'], beta=e['beta'], max_fwhm_um=cost(rs[0]), solved=ok,
                              x_um=e['x_um'], err_um=e['err_v'] * um_per_v, r=rs[0]))
            first_ok = (len(track) - 1 if first_ok is None else first_ok) if ok else None
            t = track[-1]['t']
            if first_ok is not None:   # the amplitude does not drift: median of the solved steps (noise), not the last one
                ideal = (ideal[0], float(np.median([q['ideal_amplitude'] for q in track[first_ok:]][-7:])))
            o, a = fit(*ideal)
            if first_ok is not None:   # solved: now follow the ideal offset until it holds still
                win = [q for q in track[first_ok:] if q['t'] >= t - SETTLE_WINDOW_S]
                if len(win) >= 3 and (len(win) < len(track) - first_ok or t - win[0]['t'] >= SETTLE_WINDOW_S):
                    span = win[-1]['t'] - win[0]['t']
                    slope = (np.polyfit([q['t'] - t for q in win], [q['ideal_offset'] for q in win], 1)[0]
                             if span >= 1.0 else 0.0)   # no time passed (simulated rig): no rate from the noise
                    drift = float(slope * um_per_v * 60)   # um/min, + towards larger x
                    settled = abs(drift) <= SETTLE_DRIFT_PER_MIN * tol * abs(um_per_v) and abs(e['alpha']) < tol
                    if settled:
                        break
            if t > SETTLE_MAX_S or (first_ok is None and len(track) >= TRACK_MAX_STEPS and not any(
                    q['solved'] for q in track)):
                break
        if not any(q['solved'] for q in track):
            raise AutoadjustError(f'{label}: the sweep solve did not converge in {len(track)} steps (last ETL '
                                  f'offset {o:.3f} V, amplitude {a:.3f} V).')
        r = self.measure_at(set_etl, (o, a), px_um)
        last = track[-1]
        if cost(last['r']) < 0.9 * cost(r):   # a poorly fitted last step can never make it worse than the one before
            o, a, r = last['offset'], last['amplitude'], last['r']
            set_etl((o, a))
        if not np.isfinite(cost(r)):
            raise AutoadjustError(f'{label}: beam not measurable across the field of view with the sweep running.')
        lin = last['err_um'] - np.polyval(np.polyfit(last['x_um'], last['err_um'], 1), last['x_um'])
        info = dict(track=[{k: v for k, v in q.items() if k != 'r'} for q in track], amplitude_start=a_start,
                    settled=settled, drift_um_per_min=drift, seconds=now() - t0, images=3 * len(track) + 1,
                    beam_length_um=float(L), tolerance_um=float(tol * abs(um_per_v)),
                    nonlinearity_rms_um=float(lin.std()))
        self.say(f'{label}: sweep solve: offset {off:.3f} -> {o:.3f} V, amplitude {a_start:.3f} -> {a:.3f} V, '
                 f'largest FWHM {cost(r):.1f} um, {len(track)} steps in {info["seconds"]:.0f} s, '
                 + ('settled' if settled else 'NOT settled') + f' (waist drift {drift:+.1f} um/min)')
        info['um_per_v'] = float(um_per_v)
        return o, a, r, info

    # ---------------------------------------------------------------- run
    def run(self, job):
        """job: lasers, zooms, filter, file (absolute path), focus (False: F is neither optimized nor moved, for
        setups without a motorized focus; default True). Returns the list of channel results."""
        rig, arms = self.rig, [a for a in ARMS if a in job.get('arms', ARMS)]
        self.focus_enabled = bool(job.get('focus', True))
        self.focus_dir = job.get('focus_images_dir')
        if self.focus_dir:
            self.say(f'focus images are saved to {self.focus_dir}')
        self.say('moving Y to the unload position')
        rig.move_y(rig.y_unload())
        rig.set_filter(job['filter'])
        rig.set_intensity(self.intensity)
        channels = self.channels
        self.n_channels = max(len(job['zooms']) * len(arms) * len(job['lasers']), 1)
        self.i_channel, self.phase, self.channel_t0, self.fraction = 0, 0.0, time.time(), 0.0
        for zoom in job['zooms']:
            self.check_abort()
            self.say(f'zoom -> {zoom}')
            rig.set_zoom(zoom)
            self.mag = magnification(zoom)   # the coarse focus step scales with it
            rig.set_galvo_amplitude(0.0)   # after the zoom: a zoom change can rescale the galvo amplitude
            px_um = rig.pixel_size(zoom)
            f_found = {}
            prev_off = {}   # arm -> (static centring offset, waist travel um/V) of the last laser adjusted at this zoom
            for arm in arms:
                rig.set_shutter(arm)
                for laser in job['lasers']:
                    label = f'{zoom} / {laser} / {arm}'
                    self.start_phase('beam')
                    rig.set_laser(laser)
                    stored = read_channel_settings(job['file'], laser, zoom) if os.path.isfile(job['file']) else None
                    key = 'etl_l_offset' if arm == 'Left' else 'etl_r_offset'
                    off_start = stored[key] if stored else rig.etl(arm)[0]
                    prior = prev_off.get(arm)
                    if prior:   # the waist position hardly depends on the laser (Left, 5x: 488 2.410 V, 561 2.412 V); a
                        # file value may be from another medium (561 Right, water: file 3.73 V, the waist was at 2.77 V)
                        if abs(prior[0] - off_start) > 0.05:
                            self.say(f'{label}: start ETL offset {prior[0]:.3f} V (as the last laser on this arm), '
                                     f'not the file value {off_start:.3f} V')
                        off_start = prior[0]
                    gain = prior[1] if prior else None
                    rig.set_etl(arm, offset=off_start, amplitude=0.0)
                    f_start = f_found.get(laser) or (stored or {}).get('f_abs') or rig.f()
                    t0 = time.time()
                    # offset first: the waist position does not depend on the focus (defocus adds the same to
                    # FWHM^2 everywhere), and focusing on the centred, narrow waist is more precise
                    lo, hi = rig.f_limits()
                    f_start, off_start = self.check_beam(arm, label, px_um, float(np.clip(f_start, lo, hi)),
                                                         off_start)   # Y unloaded, galvo parked, filter set, laser on
                    self.start_phase('offset')
                    if self.focus_enabled:
                        try:
                            off, off_curve, r0 = self.offset(arm, px_um, label, off_start, gain)
                        except NoBeam:   # not visible at the start F: find it by focusing first
                            f_start, _ = self.focus(f_start, px_um, label)
                            off, off_curve, r0 = self.offset(arm, px_um, label, off_start, gain)
                        f, f_curve = self.focus(f_start, px_um, label)
                        f_found.setdefault(laser, f)
                    else:   # the focus stays where the operator set it
                        off, off_curve, r0 = self.offset(arm, px_um, label, off_start, gain)
                        f, f_curve = f_start, []
                    pts = np.array(off_curve, dtype=float)   # gain: a waist far outside the image is poorly located
                    near = pts[np.abs(pts[:, 1] - r0['fov_um'] / 2) <= r0['fov_um']]
                    pts = near if len(near) > 1 and np.ptp(near[:, 0]) > 0.02 else pts
                    um_per_v = np.polyfit(pts[:, 0], pts[:, 1], 1)[0]
                    off_static = off
                    prev_off[arm] = (off_static, float(um_per_v))
                    r0 = self.measure_at(lambda v: rig.set_etl(arm, offset=v, amplitude=0.0), off, px_um) or r0   # focused
                    self.start_phase('sweep')
                    off, amp, r, info = self.refine(arm, off, px_um, label, um_per_v, r0)
                    track = info['track']
                    f_sharp, fine_curve = f, []
                    if self.focus_enabled:   # last: F for the narrowest swept sheet (fine_focus())
                        f, fine_curve, r_fine = self.fine_focus(label, px_um, f)
                        r = r_fine if r_fine is not None and r_fine['coverage'] >= COVERAGE_MIN else r
                        if f_found.get(laser) == f_sharp:
                            f_found[laser] = f
                    ch = dict(zoom=zoom, laser=laser, arm=arm, f_um=f, focus_optimized=self.focus_enabled,
                              f_sharp_um=f_sharp, fine_curve=[(a, b) for a, b in fine_curve if np.isfinite(b)],
                              offset=off, amplitude=amp,
                              offset_static=off_static, amplitude_search=info['amplitude_start'], track=track,
                              refine_curve=sorted((q['offset'], q['amplitude'], q['max_fwhm_um']) for q in track),
                              amp_curve=sorted((q['amplitude'], q['max_fwhm_um']) for q in track),
                              settled=info['settled'], drift_um_per_min=info['drift_um_per_min'],
                              um_per_v=info['um_per_v'], nonlinearity_rms_um=info['nonlinearity_rms_um'],
                              beam_length_um=info['beam_length_um'], tolerance_um=info['tolerance_um'],
                              intensity=self.intensity, focus_curve=f_curve, offset_curve=off_curve,
                              focus_fit=getattr(self, 'focus_fit', []) if self.focus_enabled else [],
                              focus_mode=getattr(self, 'focus_mode', 'sharpness'),
                              profile_x_um=r['x_um'], profile_fwhm_um=r['fwhm_um'],
                              profile_smooth_um=r['fwhm_smooth_um'], uniformity=r['uniformity'],
                              mean_fwhm_um=float(np.mean(r['fwhm_um'])), fov_um=r['fov_um'],
                              beam_img=r.get('beam_img'), beam_y_um=r.get('beam_y_um'),
                              seconds=time.time() - t0)
                    channels.append(ch)
                    self.channel_s.append(time.time() - self.channel_t0)   # incl. the Y move / zoom change before it
                    self.i_channel, self.phase, self.channel_t0 = self.i_channel + 1, 0.0, time.time()
                    self.say(f'{label}: F {f:.0f} um, offset {off:.3f} V, amplitude {amp:.3f} V, '
                             f'max/min FWHM {r["uniformity"]:.2f}')
                    if r['uniformity'] > UNIFORMITY_MAX:   # recorded; the other arms/lasers/zooms still run
                        self.failures.append(f'{label}: beam not uniform across the field of view: max/min FWHM '
                                             f'{r["uniformity"]:.2f} > {UNIFORMITY_MAX} at the best ETL amplitude '
                                             f'{amp} V.')
                        self.say(self.failures[-1])
        if self.failures:
            raise NotUniform('\n'.join(self.failures))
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


def drift_warnings(channels):
    """Channels whose ETL had not settled when the run moved on."""
    return [f"{c['zoom']} / {c['laser']} / {c['arm']}: the ETL was still drifting after {SETTLE_MAX_S:.0f} s "
            + (f"(waist {c['drift_um_per_min']:+.0f} um/min)" if np.isfinite(c['drift_um_per_min']) else
               '(too few steps in that time to measure the drift)') + ": let the microscope warm up with the ETLs at these "
            f"settings and repeat." for c in channels if not c.get('settled', True)]


def write_results(path, channels):
    """Write the ETL values and the Left-arm F (else the first arm's) of each (laser, zoom) to the file.
    An arm that was not calibrated keeps its stored values; so does F when it was not optimized in this run
    (channel['focus_optimized'] False)."""
    for zoom, laser in dict.fromkeys((c['zoom'], c['laser']) for c in channels):
        stored = read_channel_settings(path, laser, zoom) or {}
        params = {k: stored.get(k, 0.0) for k in ('etl_l_offset', 'etl_l_amplitude', 'etl_r_offset', 'etl_r_amplitude')}
        mine = [c for c in channels if c['zoom'] == zoom and c['laser'] == laser]
        for c in mine:
            s = 'l' if c['arm'] == 'Left' else 'r'
            params[f'etl_{s}_offset'], params[f'etl_{s}_amplitude'] = c['offset'], c['amplitude']
        if all(c.get('focus_optimized', True) for c in mine):
            f = next((c['f_um'] for c in mine if c['arm'] == 'Left'), mine[0]['f_um'])
        else:
            f = stored.get('f_abs')   # None: the F cell stays empty
        write_channel_settings(path, laser, zoom, params, f)
        logger.info(f'ETL autoadjust: written {laser} - {zoom}: {params}, F '
                    + ('not changed' if f is None else f'{f:.1f} um') + f' -> {path}')


def final_channel(channels):
    """The channel the microscope is left on after a successful run: the last (zoom, laser) adjusted, with its
    Left arm (the arm whose F is written to the file), else the arm that was adjusted."""
    if not channels:
        return None
    mine = [c for c in channels if (c['zoom'], c['laser']) == (channels[-1]['zoom'], channels[-1]['laser'])]
    return next((c for c in mine if c['arm'] == 'Left'), mine[0])


def go_to_final_channel(rig, last):
    """Leave the microscope on this channel and arm; in focus, if F was optimized (else F is not moved).
    Returns the line for the operator."""
    focused = last.get('focus_optimized', True)
    rig.go_to_channel(last['zoom'], last['laser'], last['arm'], last['f_um'] if focused else None)
    return (f"The microscope is at {last['zoom']} / {last['laser']}, {last['arm']} arm, "
            + (f"F {last['f_um']:.1f} um (the focus found)." if focused else 'F not moved (focus optimization was off).'))


def apply_results(rig, job):
    """Save the channels of a run that failed (job['apply'], the operator's choice in the report window): all of
    them when it failed only on the beam uniformity, or those adjusted before a channel failed (the others keep
    their stored values: write_results()). Leaves the microscope in focus on the last of them, as after a success."""
    channels = job.pop('apply')
    result = dict(ok=False, message='', channels=channels, warnings=[], job=job, no_beam=False, can_apply=False)
    try:
        write_results(job['file'], channels)
        result['ok'] = True
        result['message'] = f'ETL values saved to {job["file"]} at the request of the operator.'
        result['warnings'] = ([f"{c['zoom']} / {c['laser']} / {c['arm']}: beam not uniform, max/min FWHM "
                               f"{c['uniformity']:.2f} > {UNIFORMITY_MAX}; saved anyway."
                               for c in channels if c['uniformity'] > UNIFORMITY_MAX]
                              + lr_warnings(channels) + drift_warnings(channels))
        last = final_channel(channels)
        if last and hasattr(rig, 'go_to_channel'):
            result['message'] += '\n' + go_to_final_channel(rig, last)
    except Exception as e:
        logger.exception('ETL autoadjust: saving the values failed')
        result['message'] = f'Saving the ETL values failed: {type(e).__name__}: {e}'
    logger.info(f'ETL autoadjust: {result["message"]}')
    return result


def run_with_restore(rig, job, progress=None, abort=None, status=None):
    """Run the calibration, write the file on success, and restore the microscope state - except F, arm, zoom
    and laser after a successful run: the microscope is then left in focus on the last adjusted channel, Left arm
    selected (final_channel()), not at the F from before the run, which is out of focus - and except when no beam
    is visible: then result['no_beam'] is True and the microscope is left as it is (Y unloaded, galvo parked,
    laser on) for the operator to fix it in the GUI; job['saved'] = the state to restore after the repeat
    (or an abort). Returns dict(ok, message, channels, warnings, job, no_beam)."""
    if job.get('apply'):
        return apply_results(rig, job)
    cal = Calibrator(rig, progress, abort, status)   # status(fraction done, seconds left): the progress bar
    rig.focus_enabled = bool(job.get('focus', True))   # False: restore() does not move F either
    saved = job.get('saved') or rig.snapshot()   # a repeat after "no beam" restores the state from before the first run
    job['saved'] = saved
    rig.begin()
    result = dict(ok=False, message='', channels=[], warnings=[], job=job, no_beam=False, can_apply=False)
    try:
        result['channels'] = cal.run(job)
        result['warnings'] = lr_warnings(result['channels']) + drift_warnings(result['channels'])
        write_results(job['file'], result['channels'])
        result['ok'] = True
        result['message'] = f'ETL adjustment successful. Saved to {job["file"]}'
    except NoBeam as e:
        result['message'], result['no_beam'] = str(e), True
    except NotUniform as e:   # all channels are there: the operator may save them anyway
        result['message'], result['can_apply'] = str(e), True
        result['warnings'] = lr_warnings(cal.channels) + drift_warnings(cal.channels)
    except AutoadjustError as e:   # the channels adjusted before the failure may be saved (the others keep theirs)
        result['message'] = str(e)
        result['can_apply'] = result['partial'] = bool(cal.channels)
    except Exception as e:   # hardware errors: report, still restore
        logger.exception('ETL autoadjust failed')
        result['message'] = f'ETL adjustment failed: {type(e).__name__}: {e}'
    finally:
        result['channels'] = cal.channels
        try:
            if not result['no_beam']:   # no beam: leave it as it is for the operator (restored after the repeat)
                cal.say('restoring the microscope state')
                rig.restore(saved)
                last = final_channel(result['channels']) if result['ok'] else None
                if last and hasattr(rig, 'go_to_channel'):
                    cal.say(f"{last['zoom']} / {last['laser']} / {last['arm']}: selecting the adjusted channel")
                    result['message'] += '\n' + go_to_final_channel(rig, last)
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
        if getattr(self, 'focus_enabled', True):   # else F was never moved (no motorized focus)
            self._move('f', s['f'])
        self._move('y', s['y'])

    def go_to_channel(self, zoom, laser, arm, f):
        """After a successful run: this channel with its new ETL values from the file, this arm, in focus."""
        if self.state['zoom'] != zoom:
            self.core.set_zoom(zoom, wait_until_done=True, update_etl=False)
        self.core.set_shutterconfig(arm)
        self.core.set_laser(laser, wait_until_done=True, update_etl=True)
        if f is not None:   # None: F was not optimized, it stays
            self._move('f', f)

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

    now = staticmethod(time.time)   # clock of the settling check (a simulated rig has its own)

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
