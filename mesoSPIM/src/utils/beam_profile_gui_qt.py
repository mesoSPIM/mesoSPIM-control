#!/usr/bin/env python3
"""
Beam profile analysis from an image of an excitation beam. Two modes (drop-down):

ASLM (default): the beam waist swept with the rolling shutter. FWHM along the beam measured as in the
lowest panels of the ETL adjustment report (32 column bins, 5-bin running median), reported as
min, max and their difference in % (max / min - 1).

Gaussian: a static (non-scanned) beam:
- Open a TIF (snap or stack; a stack is averaged over up to 10 central frames),
  from the file dialog, by drag and drop, or preloaded by mesoSPIM-control
- The beam runs horizontally. Crop rows around it by dragging on the image
- Gaussian fit across the beam in bins of columns, then a hyperbola along it:
    FWHM(x)^2 = FWHM_waist^2 + (1.1774 theta (x - x_waist))^2
- Reports effective NA = n sin(theta), waist FWHM and beam length
  (2zR: the range where FWHM <= sqrt2 x waist FWHM)
- Profile shape up- and downstream of the focus (FWHM / 1/e^2 width) and, from its
  asymmetry, the sign of the spherical aberration. Needs the side the beam enters from.

Assumptions: Gaussian beam; the detection is focused on the beam. Detection blur and
pixel size are part of the measured waist and length (upper bounds); theta, and so
the NA, does not depend on the pixel size.
"""
import os
import sys

import numpy as np
from scipy.optimize import curve_fit
from scipy.ndimage import median_filter, uniform_filter1d
from tifffile import TiffFile

from PyQt5 import QtWidgets

import matplotlib
matplotlib.use("Qt5Agg")
from matplotlib.figure import Figure
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.widgets import SpanSelector

FWHM_PER_W = np.sqrt(2 * np.log(2))   # intensity FWHM / 1/e^2 radius = 1.1774
FULL_SCALE = (255, 4095, 16383, 65535)  # 8/12/14/16-bit ADC full scale
MAX_FRAMES = 10
OUTLIER_REL = 0.3   # bin FWHM off its 5-bin running median by more than this fraction: excluded
TILT_WARN_DEG = 2.0
GAUSS_SHAPE = 0.5887              # FWHM / 1/e^2 full width of a Gaussian: sqrt(ln2 / 2)
SHAPE_DIST = (1.0, 1.5, 2.0)      # distances from the focus where the shape is measured, x measured length
SA_NONE, SA_STRONG = 0.10, 0.25   # |upstream - downstream| shape: below: no SA seen; above: strong
# ASLM: max / min FWHM along the beam accepted, 30 % widening (1.1 was not reachable at 5x on the benchtop).
# The ETL adjustment's pass limit (etl_autoadjust.UNIFORMITY_MAX) is this value.
ASLM_UNIFORMITY_MAX = 1.3
# Min / max markers and level lines of the ASLM FWHM plot, shared with the ETL adjustment report: red triangles
# (shape tells them apart), level lines in the profile's colour told apart by their dash style.
MIN_MARK = dict(marker="v", ms=9, color="tab:red", mec="k", mew=0.6, ls="none", zorder=4)
MAX_MARK = dict(marker="^", ms=9, color="tab:red", mec="k", mew=0.6, ls="none", zorder=4)
TOL_LS = "-."   # the tolerance line, min x ASLM_UNIFORMITY_MAX (the min / max levels are not drawn: too many lines)


def aslm_levels(ax, fmin, fmax, color):
    """The tolerance line, min x ASLM_UNIFORMITY_MAX (dash-dot). fmax: unused, kept for the callers."""
    ax.axhline(ASLM_UNIFORMITY_MAX * fmin, color=color, ls=TOL_LS, lw=1.3)


def aslm_key(min_label="min FWHM", max_label="max FWHM", color="0.3"):
    """Legend handles and labels that explain the min / max markers and the tolerance line."""
    from matplotlib.lines import Line2D
    tol = (ASLM_UNIFORMITY_MAX - 1) * 100
    h = [Line2D([], [], **MIN_MARK), Line2D([], [], **MAX_MARK), Line2D([], [], color=color, ls=TOL_LS, lw=1.3)]
    return h, [min_label, max_label, f"tolerance: min + {tol:.0f} %"]


def _gauss(y, A, y0, s, c):
    return A * np.exp(-0.5 * ((y - y0) / s) ** 2) + c


def _observed_fwhm(x, f0, xw, theta):
    return np.sqrt(f0 ** 2 + (FWHM_PER_W * theta * (x - xw)) ** 2)


def saturation(raw):
    """(saturated, max value, pixels at max) for an integer image.
    Saturated: the max is the dtype maximum, or a full-scale ADC value shared by >= 5 pixels."""
    raw = np.asarray(raw)
    if raw.dtype.kind not in "ui":
        return False, float(raw.max()), 0
    m = int(raw.max())
    n = int((raw == m).sum())
    return bool(m == np.iinfo(raw.dtype).max or (m in FULL_SCALE and n >= 5)), m, n


def read_image(path):
    """Return (mean image as float, per-pixel max of the raw frames, number of frames, pixel size in um or None)."""
    with TiffFile(path) as tf:
        series = tf.series[0]
        central = lambda n: list(range(max(0, n // 2 - MAX_FRAMES // 2), min(n, n // 2 + MAX_FRAMES // 2)))
        if len(series.shape) == 2 and len(tf.pages) > 1:      # one series per page (page-per-frame writers)
            frames = np.stack([tf.pages[i].asarray() for i in central(len(tf.pages))])
        else:
            n = int(np.prod(series.shape[:-2])) if len(series.shape) > 2 else 1
            frames = tf.asarray(key=central(n), series=0) if n > MAX_FRAMES else series.asarray()
        px = None
        xres = tf.pages[0].tags.get("XResolution")
        unit = (tf.imagej_metadata or {}).get("unit", "")
        if xres is not None and unit in ("um", "micron", "µm", "\\u00B5m"):
            num, den = xres.value
            px = den / num if num else None
    frames = np.asarray(frames).reshape((-1,) + np.asarray(frames).shape[-2:])
    return frames.mean(0), frames.max(0), frames.shape[0], px


def read_sidecar_laser(path):
    """Laser (e.g. '488 nm') from the mesoSPIM metadata sidecar '<path>_meta.txt', or None."""
    try:
        with open(path + "_meta.txt", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("[Laser]"):
                    return line[len("[Laser]"):].strip() or None
    except OSError:
        pass
    return None


def measured_range(xs, fw, ib):
    """Model-free beam range: walk out from the narrowest bin ib to where the measured FWHM first
    exceeds sqrt2 x fw[ib], interpolating the crossings. Returns (x_left, x_right, reaches_edge)."""
    thr = np.sqrt(2) * fw[ib]
    ends, edge = [], False
    for step in (-1, 1):
        i = ib
        while 0 <= i + step < len(fw) and fw[i + step] <= thr:
            i += step
        j = i + step
        if 0 <= j < len(fw):                    # crossing between bins i (inside) and j (outside)
            ends.append(xs[i] + (xs[j] - xs[i]) * (thr - fw[i]) / (fw[j] - fw[i]))
        else:                                   # still inside at the end of the analysed range
            ends.append(xs[i])
            edge = True
    return ends[0], ends[1], edge


def _background(a):
    """Background level: median of the top and bottom rows of the crop."""
    edge = max(1, min(20, a.shape[0] // 10))
    return np.median(np.concatenate([a[:edge].ravel(), a[-edge:].ravel()]))


def profile_widths(prof):
    """(width at 50 %, width at 13.5 % = 1/e^2, centre at 50 %) of a background-free 1D profile,
    in samples, walking out from the peak. None if a level is not reached inside the profile."""
    p = uniform_filter1d(np.asarray(prof, dtype=float), 3, mode="nearest")
    i = int(np.argmax(p))
    if p[i] <= 0:
        return None
    out = []
    for lev in (0.5, np.exp(-2)):
        t = lev * p[i]
        l = r = i
        while l > 0 and p[l] > t:
            l -= 1
        while r < len(p) - 1 and p[r] > t:
            r += 1
        if p[l] > t or p[r] > t:        # level not reached before the crop edge
            return None
        out.append((l + (t - p[l]) / (p[l + 1] - p[l]), r - (t - p[r]) / (p[r - 1] - p[r])))
    (l50, r50), (l13, r13) = out
    return r50 - l50, r13 - l13, (l50 + r50) / 2


def analyse_shape(img, res, enters_from="right", bin_cols=10):
    """Profile shape up- and downstream of the focus, and the sign of the spherical aberration.

    Shape = FWHM / 1/e^2 width of the profile across the beam: 0.59 for a Gaussian, higher for a
    flat top with bright edges, lower for a sharp core with wide wings. Without aberrations the
    profile is the same at equal distances before and after the focus. With spherical aberration,
    rays through the edge of the lens cross the axis before (positive, under-corrected) or after
    (negative, over-corrected) the central rays: the beam is flat-topped on the side where the edge
    rays have not crossed yet, and sharp with wings on the other side.
    Measured at 1, 1.5 and 2 x the measured length from the narrowest point, where inside the image.
    `res` is the result of analyse_beam() on the same image."""
    a = np.asarray(img, dtype=float)
    W = a.shape[1]
    bg = _background(a)
    px = res["px_um"]
    up = 1 if enters_from == "right" else -1       # image-x direction pointing upstream
    xc = res["min_x_um"] / px
    h = bin_cols // 2
    rows = []
    for k in SHAPE_DIST:
        d = k * res["meas_length_um"] / px
        row = dict(dist_um=d * px)
        for side, sgn in (("up", up), ("down", -up)):
            x0 = int(round(xc + sgn * d))
            r = None
            if h <= x0 <= W - h:
                prof = np.median(a[:, x0 - h:x0 + h], axis=1) - bg
                w = profile_widths(prof)
                if w is not None and w[1] > 0:
                    r = dict(x_um=x0 * px, fwhm_um=w[0] * px, ratio=w[0] / w[1])
            row[side] = r
        rows.append(row)
    # Two-sided fit: where the incoming and the outgoing cone point. The spread is > 0 for SA of either
    # sign: the FWHM follows the edge rays on the flat-top side and the central rays on the side with
    # wings, so the incoming cone always points upstream of the outgoing one. A size, not a sign.
    sides = res.get("sides") or {}
    s_up = sides.get("right" if up > 0 else "left")
    s_dn = sides.get("left" if up > 0 else "right")
    spread = None
    if s_up and s_dn:
        spread = (s_up["apex_x_um"] - s_dn["apex_x_um"]) * up / np.cos(np.radians(res["tilt_deg"]))
    out = dict(enters_from=enters_from, rows=rows, side_up=s_up, side_down=s_dn, spread_um=spread)
    pairs = [(r["up"]["ratio"], r["down"]["ratio"]) for r in rows if r["up"] and r["down"]]
    if not pairs:
        return dict(out, asym=None, sa_sign=0, sa_strength="")
    asym = float(np.mean([u - dn for u, dn in pairs]))
    sign = 0 if abs(asym) < SA_NONE else (1 if asym > 0 else -1)
    strength = "" if sign == 0 else ("strong" if abs(asym) >= SA_STRONG else "weak")
    return dict(out, asym=asym, sa_sign=sign, sa_strength=strength)


def shape_report(shape):
    lines = [f"Beam enters    from the {shape['enters_from']} of the image",
             f"Profile shape  width at 50% / width at 13.5% of the peak (Gaussian {GAUSS_SHAPE:.2f};",
             "               flat top > 0.7; sharp core + wings < 0.5). Equal on both sides without SA."]
    f = lambda r: f"{r['ratio']:.2f}" if r else " n/a"
    for row in shape["rows"]:
        lines.append(f"  +/-{row['dist_um']:5.0f} um   upstream {f(row['up'])}   downstream {f(row['down'])}")
    lines.append("Two-sided fit  each side of the focus alone (outside the measured length, waist = min FWHM)")
    for name, s in (("upstream  ", shape["side_up"]), ("downstream", shape["side_down"])):
        lines.append(f"  {name}   NA {s['na']:.3f}, cone points to x = {s['apex_x_um']:.0f} um   ({s['n_bins']} bins)"
                     if s else f"  {name}   n/a (fewer than 5 bins outside the measured length)")
    if shape["spread_um"] is not None:
        lines += [f"Focus spread   {shape['spread_um']:+.0f} um along the beam, from where the incoming cone points",
                  "               to where the outgoing cone starts. ~0 without SA, > 0 with SA of either sign",
                  "               (size, not sign: a lower bound of the edge-to-centre ray focus distance)."]
    if shape["asym"] is None:
        lines.append("Spherical ab.  not estimated: no upstream/downstream pair inside the image")
    elif shape["sa_sign"] == 0:
        lines.append(f"Spherical ab.  none detected (up - down {shape['asym']:+.2f}, below {SA_NONE})")
    elif shape["sa_sign"] > 0:
        lines += [f"Spherical ab.  POSITIVE, {shape['sa_strength']} (up - down {shape['asym']:+.2f}, under-corrected):",
                  "               rays through the lens edge focus first (upstream).",
                  "               Typical of a lens: singlet, or an achromat facing the wrong way."]
    else:
        lines += [f"Spherical ab.  NEGATIVE, {shape['sa_strength']} (up - down {shape['asym']:+.2f}, over-corrected):",
                  "               rays through the lens edge focus last (downstream).",
                  "               Typical of focusing through a flat window into a higher-index medium."]
    return lines


def _fit_columns(a, bin_cols):
    """Gaussian fit across the beam in bins of columns, outliers removed, widths corrected for the beam tilt.
    Returns (xs, fw, power, yc, out_x, out_fw, n_dropped, axis, tilt), x and widths in px."""
    H, W = a.shape
    bg = _background(a)
    y = np.arange(H)
    xs, fw, power, yc = [], [], [], []
    for x0 in range(0, W - bin_cols + 1, bin_cols):
        prof = np.median(a[:, x0:x0 + bin_cols], axis=1) - bg
        i = int(np.argmax(np.convolve(prof, np.ones(5) / 5, "same")))
        try:
            p, _ = curve_fit(_gauss, y, prof, p0=[max(prof[i], 1e-3), i, 5, 0],
                             bounds=([0, 0, 0.3, -np.inf], [np.inf, H - 1, H, np.inf]), maxfev=5000)
        except (RuntimeError, ValueError):
            continue
        xs.append(x0 + bin_cols / 2)
        fw.append(2 * np.sqrt(2 * np.log(2)) * p[2])
        power.append(p[0] * p[2])
        yc.append(p[1])
    xs, fw, power, yc = map(np.array, (xs, fw, power, yc))
    keep = fw < H / 4                       # wider than 1/4 of the crop: tails clipped, FWHM biased low
    n_dropped = int((~keep).sum())
    xs, fw, power, yc = xs[keep], fw[keep], power[keep], yc[keep]
    if len(xs) < 5:
        raise ValueError("Beam not found: fewer than 5 column bins could be fitted (crop too narrow?).")
    # Outlier bins (fit locked on dust or a hot pixel): FWHM far from the running median of its neighbours
    med = median_filter(fw, size=5, mode="nearest")
    out = np.abs(fw - med) > OUTLIER_REL * med
    out_x, out_fw = xs[out], fw[out]
    xs, fw, power, yc = xs[~out], fw[~out], power[~out], yc[~out]
    if len(xs) < 5:
        raise ValueError("Beam not found: fewer than 5 consistent column bins.")

    # Beam axis in the image: line through the bin centres (one pass of residual rejection).
    # Widths are measured along y, so the width perpendicular to the beam is FWHM_y x cos(tilt),
    # and lengths along the beam are image-x lengths / cos(tilt).
    axis = np.polyfit(xs, yc, 1)
    r = yc - np.polyval(axis, xs)
    ok = np.abs(r) <= max(3 * 1.4826 * np.median(np.abs(r - np.median(r))), 2.0)
    if ok.sum() >= 5:
        axis = np.polyfit(xs[ok], yc[ok], 1)
    tilt = np.arctan(axis[0])
    c = np.cos(tilt)
    return xs, fw * c, power, yc, out_x, out_fw * c, n_dropped, axis, tilt


def analyse_beam(img, px_um, n=1.0, bin_cols=10):
    """Analyse a 2D image of a beam running along x. Lengths in um."""
    a = np.asarray(img, dtype=float)
    H, W = a.shape
    xs, fw, power, yc, out_x, out_fw, n_dropped, axis, tilt = _fit_columns(a, bin_cols)
    c = np.cos(tilt)
    fs = uniform_filter1d(fw, size=3, mode="nearest")    # light smoothing: the min of noisy bins is biased low
    ib = int(np.argmin(fs))
    far = max(np.abs(xs - xs[ib]).max(), 1)
    th0 = min(max((fw.max() - fw[ib]) / FWHM_PER_W / far, 1e-3), 0.5)
    pm, _ = curve_fit(_observed_fwhm, xs, fw, p0=[fw[ib], xs[ib], th0],
                      bounds=([0.05, 0, 1e-4], [20 * fw[ib], W, 1.0]), maxfev=20000)
    f0, xw, theta_x = pm                    # theta_x: divergence per image-x distance
    theta = theta_x * c                     # per distance along the beam
    length_x = 2 * f0 / (FWHM_PER_W * theta_x)   # in image x; along the beam: / c
    m0, m1, m_edge = measured_range(xs, fs, ib)
    sides = {name: _fit_side(xs[sel], fw[sel], fs[ib], xs[ib], c, px_um, n)
             for name, sel in (("left", xs < m0), ("right", xs > m1))}
    return dict(
        x_um=xs * px_um, fwhm_um=fw * px_um, fit_params_px=pm, px_um=px_um,
        outlier_x_um=out_x * px_um, outlier_fwhm_um=out_fw * px_um,
        tilt_deg=np.degrees(tilt), axis_px=axis,
        min_fwhm_um=fs[ib] * px_um, min_x_um=xs[ib] * px_um,
        meas_x0_um=m0 * px_um, meas_x1_um=m1 * px_um, meas_length_um=(m1 - m0) / c * px_um,
        meas_length_at_edge=m_edge,
        waist_fwhm_um=f0 * px_um, waist_x_um=xw * px_um, theta_rad=theta, na_eff=n * np.sin(theta), n=n,
        two_zR_um=length_x / c * px_um, two_zR_x_um=length_x * px_um, waist_in_image=bool(xs[0] < xw < xs[-1]),
        length_in_image=bool(xw - length_x / 2 > xs[0] and xw + length_x / 2 < xs[-1]),
        power_cv=power.std() / power.mean(), n_dropped=n_dropped, sides=sides,
    )


def aslm_bin_cols(width_px):
    """Column bin of the ETL adjustment report: 32 bins across the image."""
    return max(4, width_px // 32)


def analyse_aslm(img, px_um, bin_cols=None):
    """FWHM along an ASLM-scanned beam (the waist follows the exposed camera line, so the sheet should be
    uniform), measured as in the ETL adjustment report: Gaussian fits in 32 column bins across the image,
    smoothed with a 5-bin running median. Min, max and their difference over the whole profile."""
    a = np.asarray(img, dtype=float)
    H, W = a.shape
    bc = bin_cols or aslm_bin_cols(W)
    xs, fw, power, yc, out_x, out_fw, n_dropped, axis, tilt = _fit_columns(a, bc)
    fs = median_filter(fw, size=5, mode="nearest")
    i0, i1 = int(np.argmin(fs)), int(np.argmax(fs))
    return dict(
        x_um=xs * px_um, fwhm_um=fw * px_um, fwhm_smooth_um=fs * px_um, px_um=px_um,
        outlier_x_um=out_x * px_um, outlier_fwhm_um=out_fw * px_um,
        tilt_deg=np.degrees(tilt), axis_px=axis,
        min_fwhm_um=fs[i0] * px_um, min_x_um=xs[i0] * px_um,
        max_fwhm_um=fs[i1] * px_um, max_x_um=xs[i1] * px_um,
        mean_fwhm_um=float(np.mean(fw)) * px_um, diff_pct=100 * (fs[i1] / fs[i0] - 1),
        coverage=(xs[-1] - xs[0] + bc) / W, bin_cols=bc,
        power_cv=power.std() / power.mean(), n_dropped=n_dropped,
    )


def aslm_report(res, warnings=()):
    lines = [
        f"Min FWHM       {res['min_fwhm_um']:.2f} um   at x = {res['min_x_um']:.0f} um",
        f"Max FWHM       {res['max_fwhm_um']:.2f} um   at x = {res['max_x_um']:.0f} um",
        f"Difference     {res['diff_pct']:.1f} %   (max / min - 1; ETL adjustment passes at max/min <= 1.3)",
        f"Mean FWHM      {res['mean_fwhm_um']:.2f} um",
        f"Beam tilt      {res['tilt_deg']:+.2f} deg in the image   (widths corrected)",
        "",
        "ASLM mode: the beam waist is swept with the rolling shutter, so the sheet should be",
        "equally thin across the image. Measured as in the ETL adjustment report:",
        f"Gaussian fits across the beam in bins of {res['bin_cols']} columns (32 across the image),",
        "smoothed with a 5-bin running median; min and max are of the smoothed profile.",
        "Widths include detection blur and pixel size (upper bounds).",
    ]
    warnings = list(warnings)
    if abs(res["tilt_deg"]) > TILT_WARN_DEG:
        warnings.append(f"Beam tilted {res['tilt_deg']:+.1f} deg in the image: check the alignment.")
    if res["coverage"] < 0.9:
        warnings.append(f"Beam found over {100 * res['coverage']:.0f}% of the image width only: "
                        "min and max cover that part.")
    if res["power_cv"] > 0.2:
        warnings.append(f"Light per column varies {100 * res['power_cv']:.0f}% along the beam (expected constant).")
    if len(res["outlier_x_um"]):
        warnings.append(f"{len(res['outlier_x_um'])} column bins excluded as outliers "
                        "(FWHM inconsistent with neighbours: dust, hot pixel?).")
    if res["n_dropped"]:
        warnings.append(f"{res['n_dropped']} column bins skipped: beam wider than 1/4 of the crop.")
    if warnings:
        lines += ["", "WARNINGS:"] + [f"- {w}" for w in warnings]
    return "\n".join(lines)


def _fit_side(x, fw, f_min, x_min, c, px_um, n, min_bins=5):
    """Hyperbola fitted to one side of the focus only (bins outside the measured length), with the waist
    width fixed to the measured minimum: that side's divergence and where its cone points (apex).
    x, fw in px, fw already tilt-corrected. Returns dict(na, theta_rad, apex_x_um, n_bins) or None."""
    if len(x) < min_bins:
        return None
    slope = abs(np.polyfit(x, fw, 1)[0])
    th0 = min(max(slope / FWHM_PER_W, 2e-4), 0.5)
    try:
        p, _ = curve_fit(lambda xx, xw, th: _observed_fwhm(xx, f_min, xw, th), x, fw, p0=[x_min, th0],
                         bounds=([x_min - 20 * (abs(x - x_min).max() + 1), 1e-4],
                                 [x_min + 20 * (abs(x - x_min).max() + 1), 1.0]), maxfev=20000)
    except (RuntimeError, ValueError):
        return None
    return dict(theta_rad=p[1] * c, na=n * np.sin(p[1] * c), apex_x_um=p[0] * px_um, n_bins=len(x))


def report(res, warnings=(), shape=None):
    lines = [
        f"Effective NA   {res['na_eff']:.3f}   (n = {res['n']:.3f})",
        f"Waist FWHM     {res['waist_fwhm_um']:.2f} um   (fit)",
        f"Min FWHM       {res['min_fwhm_um']:.2f} um   (measured, 3-bin mean, at x = {res['min_x_um']:.0f} um)",
        f"Beam length    {res['two_zR_um']:.0f} um   (fit, 2zR: FWHM <= sqrt2 x waist FWHM)",
        f"Beam length    {'>= ' if res['meas_length_at_edge'] else ''}{res['meas_length_um']:.0f} um   "
        "(measured: FWHM <= sqrt2 x min FWHM)",
        f"Beam tilt      {res['tilt_deg']:+.2f} deg in the image   (widths, lengths and NA corrected)",
        "",
    ]
    if shape is not None:
        lines += shape_report(shape) + [""]
    lines += [
        "Fit values assume a Gaussian beam; with aberrations (e.g. spherical)",
        "trust the measured values. All assume the detection is focused on the beam.",
        "Waist and length include detection blur and pixel size (upper bounds);",
        "the NA does not depend on them.",
    ]
    if abs(res["tilt_deg"]) > TILT_WARN_DEG:
        warnings = list(warnings) + [f"Beam tilted {res['tilt_deg']:+.1f} deg in the image: check the alignment "
                                     "(a tilt out of the focal plane is not visible here and defocuses the ends)."]
    if res["meas_length_at_edge"]:
        warnings = list(warnings) + ["Measured length reaches the end of the image: it is a lower bound."]
    if not res["waist_in_image"]:
        warnings = list(warnings) + ["Waist outside the analysed range: values are extrapolated."]
    elif not res["length_in_image"]:
        warnings = list(warnings) + ["Beam length extends past the image: length is extrapolated."]
    if res["power_cv"] > 0.2:
        warnings = list(warnings) + [f"Light per column varies {100 * res['power_cv']:.0f}% along the beam "
                                     "(expected constant)."]
    if len(res["outlier_x_um"]):
        warnings = list(warnings) + [f"{len(res['outlier_x_um'])} column bins excluded as outliers "
                                     "(FWHM inconsistent with neighbours: dust, hot pixel?)."]
    if res["n_dropped"]:
        warnings = list(warnings) + [f"{res['n_dropped']} column bins skipped: beam wider than 1/4 of the crop."]
    if warnings:
        lines += ["", "WARNINGS:"] + [f"- {w}" for w in warnings]
    return "\n".join(lines)


class BeamProfileWindow(QtWidgets.QMainWindow):
    def __init__(self, pixel_pitch_um=4.25, mag=5.0, start_dir="", laser="", enters_from="right", mode="ASLM"):
        super().__init__()
        self.setWindowTitle("Beam profile analysis")
        self.setStyleSheet("* { font-size: 12pt }")   # mesoSPIM app font size, not the Qt default (7.8 pt)
        self.setAcceptDrops(True)
        self.start_dir = start_dir
        self.img = self.raw_max = self.file_px = None
        self.path = None
        self.n_frames = 0

        self.pitch = QtWidgets.QDoubleSpinBox(decimals=3, minimum=0.1, maximum=100, value=pixel_pitch_um)
        self.pitch.setToolTip("Camera pixel pitch, um")
        self.mag = QtWidgets.QDoubleSpinBox(decimals=3, minimum=0.01, maximum=1000, value=mag)
        self.mag.setToolTip("Detection magnification; sample pixel = camera pixel / magnification")
        self.n = QtWidgets.QDoubleSpinBox(decimals=3, minimum=1.0, maximum=2.0, singleStep=0.01, value=1.56)
        self.n.setToolTip("Refractive index of the immersion medium (for the NA)")
        self.mode = QtWidgets.QComboBox()
        self.mode.addItems(["ASLM", "Gaussian"])
        self.mode.setCurrentText(mode)
        self.mode.setToolTip("ASLM: beam swept with the rolling shutter, should be uniform. Min, max and difference "
                             "of the FWHM across the image, as in the ETL adjustment report.\n"
                             "Gaussian: static beam. Waist, NA, beam length and profile shape.")
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.laser = QtWidgets.QLineEdit(laser)
        self.laser.setMaximumWidth(80)
        self.laser.setToolTip("Excitation wavelength, shown in the plot title and report. "
                              "Taken from the file's mesoSPIM metadata (_meta.txt) when present.")
        self.laser.editingFinished.connect(self.run)
        self.enters = QtWidgets.QComboBox()
        self.enters.addItems(["right", "left"])
        self.enters.setCurrentText(enters_from)
        self.enters.setToolTip("Side of the image the beam enters from. "
                               "Sets which side of the focus is upstream, for the sign of the spherical aberration.")
        self.enters.currentIndexChanged.connect(self.run)
        self.crop0 = QtWidgets.QSpinBox(minimum=0, maximum=0)
        self.crop1 = QtWidgets.QSpinBox(minimum=0, maximum=0)
        for w in (self.crop0, self.crop1):
            w.setToolTip("Rows to analyse (px). Or drag vertically on the image. "
                         "Keep some background above and below the beam: the background is taken from the crop edges.")
            w.editingFinished.connect(self.run)
        open_btn = QtWidgets.QPushButton("Open TIF...")
        run_btn = QtWidgets.QPushButton("Analyse")
        save_btn = QtWidgets.QPushButton("Save PNG...")
        open_btn.clicked.connect(self.open_tif)
        run_btn.clicked.connect(self.run)
        save_btn.clicked.connect(self.save_png)

        bar = QtWidgets.QHBoxLayout()
        bar.addWidget(open_btn)
        self.gauss_only = []        # n and beam direction: Gaussian mode only
        for label, w in (("Analysis", self.mode), ("Camera pixel (um)", self.pitch), ("Magnification", self.mag),
                         ("n", self.n), ("Laser", self.laser), ("Beam enters from", self.enters),
                         ("Rows from", self.crop0), ("to", self.crop1)):
            lab = QtWidgets.QLabel(label)
            bar.addWidget(lab)
            bar.addWidget(w)
            if w in (self.n, self.enters):
                self.gauss_only += [lab, w]
        bar.addWidget(run_btn)
        bar.addWidget(save_btn)
        bar.addStretch()

        self.fig = Figure(figsize=(10, 7))
        self.canvas = FigureCanvas(self.fig)
        self.text = QtWidgets.QPlainTextEdit(readOnly=True)
        self.text.setLineWrapMode(QtWidgets.QPlainTextEdit.NoWrap)
        self.text.setStyleSheet("font-family: Consolas, monospace;")
        self.text.setPlainText("Open a TIF, or drag and drop one here.")
        split = QtWidgets.QSplitter()
        split.addWidget(self.canvas)
        split.addWidget(self.text)
        split.setSizes([950, 450])

        lay = QtWidgets.QVBoxLayout()
        lay.addLayout(bar)
        lay.addWidget(split)
        central = QtWidgets.QWidget()
        central.setLayout(lay)
        self.setCentralWidget(central)
        self.resize(1400, 800)
        self._mode_changed()

    def aslm(self):
        return self.mode.currentText() == "ASLM"

    def _mode_changed(self):
        for w in self.gauss_only:
            w.setEnabled(not self.aslm())
        self.setWindowTitle(f"Beam profile analysis ({self.mode.currentText()})"
                            + (f" - {os.path.basename(self.path)}" if self.path else ""))
        self.run()

    def px(self):
        return self.pitch.value() / self.mag.value()

    def open_tif(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open beam image", self.start_dir, "TIFF (*.tif *.tiff)")
        if path:
            self.load(path)

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        if any(url.toLocalFile().lower().endswith((".tif", ".tiff")) for url in urls):
            event.acceptProposedAction()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if path.lower().endswith((".tif", ".tiff")):
                self.load(path)
                return

    def load(self, path):
        try:
            self.img, self.raw_max, self.n_frames, self.file_px = read_image(path)
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Beam profile", f"Failed to open file:\n{e}")
            return
        self.path = path
        laser = read_sidecar_laser(path)
        if laser:
            self.laser.setText(laser)
        H = self.img.shape[0]
        for w, v in ((self.crop0, 0), (self.crop1, H)):
            w.blockSignals(True)
            w.setMaximum(H)
            w.setValue(v)
            w.blockSignals(False)
        self._mode_changed()      # title, then run

    def _on_span(self, y_min_um, y_max_um):
        for w, v in ((self.crop0, y_min_um / self.px()), (self.crop1, y_max_um / self.px())):
            w.blockSignals(True)
            w.setValue(int(round(v)))
            w.blockSignals(False)
        self.run()

    def run(self):
        if self.img is None:
            return
        a, b = sorted((self.crop0.value(), self.crop1.value()))
        if b - a < 10:
            self.text.setPlainText("Crop too narrow: select at least 10 rows.")
            return
        warnings = []
        sat, vmax, nmax = saturation(self.raw_max[a:b])
        if sat:
            warnings.append(f"SATURATED: {nmax} pixels at {vmax}. Results unreliable: "
                            "lower the laser power or exposure.")
        if self.file_px and abs(self.file_px / self.px() - 1) > 0.05:
            warnings.append(f"The TIF stores {self.file_px:.3f} um/px; using {self.px():.3f} um/px "
                            "(camera pixel / magnification).")
        try:
            if self.aslm():
                res, shape = analyse_aslm(self.img[a:b], self.px()), None
            else:
                res = analyse_beam(self.img[a:b], self.px(), self.n.value())
                shape = analyse_shape(self.img[a:b], res, self.enters.currentText())
        except Exception as e:
            self.text.setPlainText(f"Analysis failed: {e}")
            return
        laser = self.laser.text().strip()
        self.text.setPlainText(
            f"Analysis       {self.mode.currentText()}\n" +
            (f"Laser          {laser}\n" if laser else "") +
            (aslm_report(res, warnings) if self.aslm() else report(res, warnings, shape)) + "\n\n" +
            f"Pixel {self.px():.3f} um ({self.pitch.value():g} um / {self.mag.value():g}x), "
            f"rows {a}-{b}, {self.n_frames} frame(s) averaged")
        self.plot(res, a, b, shape)

    def plot(self, res, a, b, shape=None):
        self.fig.clear()
        ax = self.fig.subplots(2, 1, sharex=True)
        px = res["px_um"]
        H, W = self.img.shape
        ax[0].imshow(self.img, cmap="gray", aspect="auto", extent=(0, W * px, H * px, 0),
                     vmin=np.percentile(self.img, 1), vmax=np.percentile(self.img, 99.9))
        ax[0].axhspan(0, a * px, color="k", alpha=0.6)
        ax[0].axhspan(b * px, H * px, color="k", alpha=0.6)
        xa = np.array([0, W])                                  # fitted beam axis (crop rows start at a)
        ax[0].plot(xa * px, (np.polyval(res["axis_px"], xa) + a) * px, "--", color="tab:cyan", lw=0.8)
        ax[0].set_xlim(0, W * px)
        ax[0].set_ylim(H * px, 0)
        ax[0].set_ylabel("y (um)")
        laser = self.laser.text().strip()
        ax[0].set_title(f"{os.path.basename(self.path or '')}" + (f", laser {laser}" if laser else "")
                        + "  (drag vertically to crop)")
        self._span = SpanSelector(ax[0], self._on_span, "vertical", useblit=True, minspan=10 * px,
                                  props=dict(facecolor="tab:orange", alpha=0.3))
        if "fit_params_px" not in res:          # ASLM mode
            self._plot_aslm(ax[1], res)
            self.fig.tight_layout()
            self.canvas.draw()
            return
        ax[1].plot(res["x_um"], res["fwhm_um"], "o", ms=5, color="C0", mec="0.15", mew=0.6, alpha=0.9, zorder=3,
                   label="FWHM across the beam")
        xx = np.linspace(0, W, 1000)
        ax[1].plot(xx * px, _observed_fwhm(xx, *res["fit_params_px"]) * px, "-",
                   label=f"fit: NA {res['na_eff']:.3f}, waist FWHM {res['waist_fwhm_um']:.2f} um, "
                         f"length {res['two_zR_um']:.0f} um")
        if len(res["outlier_x_um"]):
            ax[1].plot(res["outlier_x_um"], res["outlier_fwhm_um"], "x", color="gray", ms=5,
                       label=f"outlier bins, excluded ({len(res['outlier_x_um'])})")
        ax[1].plot(res["min_x_um"], res["min_fwhm_um"], "v", color="tab:red", ms=7,
                   label=f"min measured FWHM {res['min_fwhm_um']:.2f} um")
        ax[1].axhline(np.sqrt(2) * res["min_fwhm_um"], color="tab:red", ls=":", lw=1)
        ax[1].axvspan(res["meas_x0_um"], res["meas_x1_um"], facecolor="none", edgecolor="tab:red",
                      hatch="//", alpha=0.5,
                      label=f"measured length {'>= ' if res['meas_length_at_edge'] else ''}"
                            f"{res['meas_length_um']:.0f} um")
        ax[1].axhline(np.sqrt(2) * res["waist_fwhm_um"], color="gray", ls=":", lw=1)
        ax[1].axvspan(res["waist_x_um"] - res["two_zR_x_um"] / 2, res["waist_x_um"] + res["two_zR_x_um"] / 2,
                      color="tab:green", alpha=0.15)
        if shape is not None:                   # beam direction (it sets which side is upstream)
            right = shape["enters_from"] == "right"
            ax[0].text(0.99 if right else 0.01, 0.06, "<- beam enters" if right else "beam enters ->",
                       transform=ax[0].transAxes, color="w", fontsize=9, ha="right" if right else "left")
        ax[1].set_ylabel("FWHM (um)")
        ax[1].set_xlabel("x along the beam (um)")
        ax[1].set_ylim(0, None)
        ax[1].legend(fontsize=8)
        self.fig.tight_layout()
        self.canvas.draw()

    @staticmethod
    def _plot_aslm(ax, res):
        """As the lowest panels of the ETL adjustment report: bins as dots, the 5-bin running median as a line;
        min and max marked (red triangles), and the tolerance, min + 30 % (dash-dot)."""
        ax.plot(res["x_um"], res["fwhm_um"], "o", ms=5, color="C0", mec="0.15", mew=0.6, alpha=0.9, zorder=3,
                label="FWHM, per bin")
        ax.plot(res["x_um"], res["fwhm_smooth_um"], "-", lw=2, color="C0", label="5-bin running median")
        if len(res["outlier_x_um"]):
            ax.plot(res["outlier_x_um"], res["outlier_fwhm_um"], "x", color="gray", ms=5,
                    label=f"outlier bins, excluded ({len(res['outlier_x_um'])})")
        aslm_levels(ax, res["min_fwhm_um"], res["max_fwhm_um"], "C0")
        ax.plot(res["min_x_um"], res["min_fwhm_um"], **MIN_MARK)
        ax.plot(res["max_x_um"], res["max_fwhm_um"], **MAX_MARK)
        tol = (ASLM_UNIFORMITY_MAX - 1) * 100
        h, l = ax.get_legend_handles_labels()
        kh, kl = aslm_key(f"min FWHM {res['min_fwhm_um']:.2f} um", f"max FWHM {res['max_fwhm_um']:.2f} um", "C0")
        h.append(ax.plot([], [], " ")[0])
        l.append(f"difference {res['diff_pct']:.1f} % (max / min - 1): "
                 f"{'PASS' if res['diff_pct'] <= tol + 1e-9 else 'FAIL'}, <= {tol:.0f} %")
        ax.set_title(f"Beam FWHM along its axis (ASLM): min {res['min_fwhm_um']:.2f} um, "
                     f"max {res['max_fwhm_um']:.2f} um, difference {res['diff_pct']:.1f} %",
                     fontsize=10, fontweight="bold")
        ax.set_ylabel("FWHM (um)")
        ax.set_xlabel("x along the beam (um)")
        top = max(np.max(res["fwhm_um"]), ASLM_UNIFORMITY_MAX * res["min_fwhm_um"])
        ax.set_ylim(0, 1.75 * top)   # room for the legend
        ax.legend(h + kh, l + kl, fontsize=8, loc="upper center", ncol=3, frameon=False)

    def save_png(self):
        if self.img is None:
            return
        default = os.path.splitext(self.path)[0] + "_beam_profile.png" if self.path else ""
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save figure", default, "PNG (*.png)")
        if path:
            self.fig.savefig(path, dpi=120)
            with open(os.path.splitext(path)[0] + ".txt", "w", encoding="utf-8") as f:
                f.write(f"{self.path}\n\n{self.text.toPlainText()}\n")


def main():
    """Standalone entry point; mesoSPIM_control launches it as a separate process."""
    import argparse
    parser = argparse.ArgumentParser(description="Beam profile analysis from an image of a static beam")
    parser.add_argument("tiff_path", nargs="?", default=None, help="TIF to preload")
    parser.add_argument("--pixel-pitch", type=float, default=4.25, dest="pixel_pitch",
                        help="Camera pixel pitch in um")
    parser.add_argument("--mag", type=float, default=5.0, help="Detection magnification")
    parser.add_argument("--dir", default="", help="Start folder of the file dialog")
    parser.add_argument("--laser", default="", help="Excitation laser, e.g. '488 nm' (a file's _meta.txt overrides it)")
    parser.add_argument("--beam-from", default="right", choices=("right", "left"), dest="beam_from",
                        help="Side of the image the beam enters from (for the sign of the spherical aberration)")
    parser.add_argument("--mode", default="ASLM", choices=("ASLM", "Gaussian"),
                        help="ASLM: FWHM min, max and difference across a swept beam; Gaussian: static beam fit")
    args = parser.parse_args()

    app = QtWidgets.QApplication(sys.argv)
    win = BeamProfileWindow(args.pixel_pitch, args.mag, args.dir, args.laser, args.beam_from, args.mode)
    win.show()
    if args.tiff_path:
        win.load(args.tiff_path)
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
