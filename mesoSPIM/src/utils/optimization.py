'''
Utilities for fast image-based optimization (auto-focus, etc)
Auto-focus is based on Autopilot paper (Royer at al, Nat Biotechnol. 2016 Dec;34(12):1267-1278. doi: 10.1038/nbt.3708.)
author: Nikita Vladimirov, @nvladimus, 2021
License: GPL-3
'''

from scipy.fftpack import dct
import numpy as np
import scipy.optimize

def _otf_radius(img, psf_radius_px):
    """OTF support radius in DCT index units, per axis: (rows, columns). A DCT index k of an axis of length n is the
    spatial frequency k / (2 n) cycles/px, so the same optical cutoff is a cutoff proportional to each axis's length.
    (Before, both axes took half the shorter side: in a 256 x 2048 image, the long axis was cut at 1/8 of its
    frequencies, and a blur along it hardly changed the metric.)"""
    assert len(img.shape) == 2, "Image must be 2D array"
    assert psf_radius_px > 0, "PSF radius must be positive"
    psf_radius_px = max(1.0, float(psf_radius_px))  # radii below 1 px count as 1 px (np.ceil also turned 1.2 into 2)
    h, w = img.shape
    return h / (2 * psf_radius_px), w / (2 * psf_radius_px)

def _normL2(x):
    """L2 norm of n-dimensional array"""
    return np.sqrt(np.sum(x.flatten() ** 2))

def _abslog2(x):
    x_abs = abs(x)
    res = np.zeros(x_abs.shape)
    res[x_abs > 0] = np.log2(x_abs[x_abs > 0].astype(np.float64))
    return res

def _shannon(spectrum_2d, otf_radius=100):
    """Normalized shannon entropy of an image spectrum, bound by OTF support radius: one number (both axes) or
    (rows, columns). The support is the triangle x / rx + y / ry < 1 (for rx = ry = r: x + y < r)."""
    ry, rx = (otf_radius, otf_radius) if np.isscalar(otf_radius) else otf_radius
    h, w = spectrum_2d.shape
    y, x = np.ogrid[:h, :w]
    support = (x / rx + y / ry < 1)
    norm = _normL2(spectrum_2d[support])
    if norm != 0:
        terms = spectrum_2d[support].flatten() / norm
        entropy = -2 / (rx * ry) * np.sum(abs(terms) * _abslog2(terms))
    else:
        entropy = 0
    return entropy

def _dct_2d(img, cutoff=100):
    """2D DCT of the whole image, the lowest `cutoff` frequencies on each axis: one number or (rows, columns).
    (dct's `n` would truncate the image itself, so the slice is taken after the transform.)"""
    cy, cx = (cutoff, cutoff) if np.isscalar(cutoff) else cutoff
    assert len(img.shape) == 2, 'dct_2d(img): image must be 2D'
    return dct(dct(img.astype(np.float64).T, norm='ortho').T, norm='ortho')[:int(np.ceil(cy)), :int(np.ceil(cx))]

def shannon_dct(img, psf_radius_px=1):
    """Shannon entropy of discreet cosine transform, for 2D images."""
    cutoff = _otf_radius(img, psf_radius_px)
    return _shannon(_dct_2d(img, cutoff), cutoff)

def gaussian_1d(x_arr, xo, sigma, amplitude=1, offset=0):
    """"Return 1D gaussian function as array"""
    g = offset + amplitude * np.exp(- ((x_arr - float(xo)) ** 2) / (2 * sigma ** 2))
    return g.ravel()

def _parabola_1d(x_arr, xcenter, amplitude=1, offset=0):
    """"Return 1D parabola function as array, with minus sign (e.g. reaching max at `xcenter`)"""
    g = offset - amplitude * (x_arr - float(xcenter)) ** 2
    return g.ravel()

def sigma2fwhm(sigma):
    """Convert gaussian std (sigma) to full-width half-maximum (FWHM)"""
    return 2.0 * sigma * np.sqrt(2 * np.log(2))

def _normalize_1d(arr, low_percentile=5.0):
    """Rescale the 1d array amplitude to [0,1] using percentile as a background value"""
    bg = np.percentile(arr, low_percentile)
    arr_normalized = np.clip((arr - bg) / (arr.max() - bg), 0, 1)
    return arr_normalized

def fit_gaussian_1d(f_arr, x_arr):
    """Fit measured values f_arr(x_arr) with a gaussian function.
    The true gaussian peak must lie withing the `x_arr` limits,
    so the measurements must 'clamp' the gaussian from left and right.

    Parameters:
    -----------
    f_arr: 1d-array
        Measured function values.
    x_arr: 1d-array
        Positions where the function was measured.

    Returns:
    --------
    (xcenter, sigma, f_amp, f_offset): tuple
        Parameters of gaussian fit: `f = f_offset + f_amp * np.exp(-((x_arr - xcenter)**2) / (2 * sigma ** 2))`
    """
    assert len(f_arr.shape) == len(x_arr.shape) == 1, f"Arrays must be 1d, got {f_arr.shape}, {x_arr.shape} instead"
    assert len(f_arr) >= 3, f"At least 3 points are needed for gaussian fit, received {len(f_arr)}."
    x_peak = x_arr[np.argmax(f_arr)]  # initial guess for gaussian peak position
    sigma_guess = x_arr.std()
    f_min, f_max = float(f_arr.min()), float(f_arr.max())
    span = f_max - f_min
    # Parameters: xpos, sigma, amp, offset. The offset may be anywhere up to the curve's maximum: a focus metric is
    # often shallow (the DCT Shannon entropy: peak only 1.2-4x its lowest value). Before, the offset was capped at
    # half the maximum and the amplitude kept above it, which biased the centre of a shallow curve (baseline 0.85 x
    # the peak: off by a third of the point spacing).
    initial_guess = (x_peak, sigma_guess, span, f_min)
    if span <= 0 or sigma_guess <= 0:   # a flat curve or a single position: nothing to fit
        return initial_guess
    try:
        popt, pcov = scipy.optimize.curve_fit(gaussian_1d, (x_arr), f_arr,
                                              p0=initial_guess,
                                              bounds=((x_arr.min(), # min position of the peak
                                                       0.2 * sigma_guess,  # min sigma
                                                       1e-3 * span, f_min - span),  # min amp, min offset
                                                      (x_arr.max(), # max position of the peak
                                                       20 * sigma_guess,  # max sigma
                                                       3 * span, f_max)))  # max amp, max offset
    except (RuntimeError, ValueError) as e:
        popt = initial_guess
        print(f"{e}")
    xcenter, sigma, f_amp, f_offset = popt
    return xcenter, sigma, f_amp, f_offset

def fit_parabola_1d(f_arr, x_arr):
    """Fit measured values f_arr(x_arr) with a parabola function f=a(x-x0)**2 + b.
    The true peak must lie withing the `x_arr` limits,
    so the measurements must 'clamp' the function from left and right.

    Parameters:
    -----------
    f_arr: 1d-array
        Measured function values.
    x_arr: 1d-array
        Positions where the function was measured.

    Returns:
    --------
    (xcenter, f_amp, f_offset): tuple
        Parameters of parabola fit: `f = f_offset + f_amp(x-xcenter)**2`
    """
    assert len(f_arr.shape) == len(x_arr.shape) == 1, f"Arrays must be 1d, got {f_arr.shape}, {x_arr.shape} instead"
    assert len(f_arr) >= 3, f"At least 3 points are needed for fit, received {len(f_arr)}."
    x_peak = x_arr[np.argmax(f_arr)]  # initial guess for peak position
    amp_guess, offset_guess = f_arr.max()/((x_arr.max() - x_arr.min()) / 2)**2, f_arr.max()
    initial_guess = (x_peak, amp_guess, offset_guess)  # Parameters: xpos, amp, offset
    try:
        popt, pcov = scipy.optimize.curve_fit(_parabola_1d, (x_arr), f_arr,
                                              p0=initial_guess,
                                              bounds=((x_arr.min(), # min position of the peak
                                                       0.001 * amp_guess, 0.001 * offset_guess),  # min amp, min offset
                                                      (x_arr.max(), # max position of the peak
                                                       1000 * amp_guess, 1000 * offset_guess)))  # max amp, offset
    except RuntimeError as e:
        popt = initial_guess
        print(f"{e}")
    xcenter,  f_amp, f_offset = popt
    return xcenter, f_amp, f_offset
