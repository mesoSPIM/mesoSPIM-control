"""The focus metric choice: shannon_dct reads the whole image, get_frame takes focus_metric, and the
Assistant's focus curve never mixes two metrics. No PyQt5, no hardware.

Run from mesoSPIM/: python -m pytest test/test_focus_metric.py -q
"""

import numpy as np
import pytest
from scipy.ndimage import gaussian_filter

from src.utils.optimization import shannon_dct
from src.remote_control.commands import _accept_get_frame
from src.remote_control.dispatcher import ValidationError
from src.remote_control.frame import frame_stats
from src.ai_assistant.frames import _focus


def _sample(seed=0):
    rng = np.random.default_rng(seed)
    image = np.zeros((512, 512))
    image[rng.integers(0, 512, 400), rng.integers(0, 512, 400)] = 1000.0
    return image, rng


def test_shannon_dct_reads_the_whole_image():
    image, _ = _sample()
    corner = image.copy()
    corner[256:, :] = 0
    corner[:, 256:] = 0
    assert shannon_dct(image) != shannon_dct(corner)    # was equal: only the top-left quarter counted


def test_both_metrics_fall_with_blur():
    image, rng = _sample()
    for metric in ("laplacian", "dct_shannon"):
        values = [frame_stats((gaussian_filter(image, s) + rng.normal(100, 3, image.shape)).astype(np.float32),
                              metric)["focus_measure"] for s in (1, 3, 8)]
        assert values[0] > values[2] and values[0] >= values[1] >= values[2], (metric, values)   # the Laplacian reads 0 under its noise floor


def test_get_frame_focus_metric():
    assert _accept_get_frame(None, {})["focus_metric"] == "laplacian"
    assert _accept_get_frame(None, {"focus_metric": "dct_shannon"})["focus_metric"] == "dct_shannon"
    with pytest.raises(ValidationError):
        _accept_get_frame(None, {"focus_metric": "brenner"})


def test_focus_curve_uses_the_newest_frames_metric():
    def frame(f, focus, metric):
        return {"t": 0, "position": {"x": 0, "y": 0, "z": 0, "f": f},
                "measures": {"focus": focus, "focus_metric": metric}}
    # The DCT frame at f=20 has a small value that would lose against the Laplacian ones if mixed.
    usable = [frame(0, 50.0, "laplacian"), frame(10, 90.0, "laplacian"),
              frame(10, 0.002, "dct_shannon"), frame(20, 0.003, "dct_shannon")]
    best = _focus(usable, now=0)
    assert best["focus_metric"] == "dct_shannon" and best["f"] == 20 and best["frames_used"] == 2


def _legacy_shannon_dct(img):
    """The metric before the per-axis cutoff: half the shorter side on both axes, support x + y < r."""
    from scipy.fftpack import dct
    r = min(img.shape) / 2
    spec = dct(dct(img.astype(np.float64).T, norm='ortho').T, norm='ortho')[:int(r), :int(r)]
    y, x = np.ogrid[:spec.shape[0], :spec.shape[1]]
    t = spec[x + y < r] / np.sqrt(np.sum(spec[x + y < r] ** 2))
    t = np.abs(t[t != 0])
    return -2 / r ** 2 * np.sum(t * np.log2(t))


def test_square_images_give_the_same_metric_as_before():
    image, _ = _sample()
    assert shannon_dct(image) == pytest.approx(_legacy_shannon_dct(image), rel=1e-12)


def test_blur_along_either_axis_of_a_long_image_counts_the_same():
    # before: half the shorter side cut both axes, so in 256 x 2048 a blur along the long axis hardly counted
    rng = np.random.default_rng(0)
    image = np.zeros((256, 2048))
    image[rng.integers(0, 256, 3000), rng.integers(0, 2048, 3000)] = 1000.0
    sharp = shannon_dct(image)
    short = shannon_dct(gaussian_filter(image, (2, 0))) / sharp
    long_ = shannon_dct(gaussian_filter(image, (0, 2))) / sharp
    assert short < 0.95 and abs(short - long_) < 0.02, (short, long_)


def test_psf_radius_below_and_above_one_pixel():
    image, _ = _sample()
    assert shannon_dct(image, 0.5) == shannon_dct(image, 1.0)            # below 1 px counts as 1 px
    assert shannon_dct(image, 1.0) != shannon_dct(image, 1.2) != shannon_dct(image, 2.0)   # 1.2 was rounded to 2


@pytest.mark.parametrize('baseline', [0.3, 0.6, 0.85, 0.95])
def test_gaussian_fit_finds_the_centre_of_a_shallow_curve(baseline):
    from src.utils.optimization import fit_gaussian_1d
    x = np.linspace(-3, 3, 9)
    f = baseline + (1 - baseline) * np.exp(-(x - 0.8) ** 2 / 2)
    xc, sigma, amp, offset = fit_gaussian_1d(f, x)
    assert xc == pytest.approx(0.8, abs=0.01) and offset == pytest.approx(baseline, abs=0.01)


def test_gaussian_fit_of_a_flat_curve_returns_the_guess():
    from src.utils.optimization import fit_gaussian_1d
    x = np.linspace(-3, 3, 7)
    assert fit_gaussian_1d(np.full(7, 2.0), x)[0] == x[0]
