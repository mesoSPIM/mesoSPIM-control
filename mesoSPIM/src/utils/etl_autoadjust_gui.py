"""Dialogs of the automated ETL adjustment (logic in etl_autoadjust.py): setup with the safety warnings,
progress with Abort, and the report (Save PNG, Repeat)."""
import os
import time
import textwrap
import threading
import datetime
import logging

import numpy as np
from PyQt5 import QtWidgets, QtCore

import matplotlib
matplotlib.use("Qt5Agg")
from matplotlib.figure import Figure
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas

from . import etl_autoadjust as ea
from .beam_profile_gui_qt import MIN_MARK, MAX_MARK, aslm_levels, aslm_key

logger = logging.getLogger(__name__)


class SetupDialog(QtWidgets.QDialog):
    """Asks whether to adjust the ETLs, and for which lasers, zooms and filter. job() after exec_() == Accepted."""

    def __init__(self, main_window, at_startup=False):
        super().__init__(main_window)
        cfg, state = main_window.cfg, main_window.state
        self.setWindowTitle('Automated ETL adjustment')
        self.setStyleSheet('* { font-size: 13pt } QCheckBox { padding: 2px 6px }')   # checked style: app-wide (dark mode)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel(
            ('<b>Optimize the ETL settings automatically?</b>' if at_startup else '') +
            '<ul><li>Adjusts ETL offset, amplitude and focus (F) of the selected arms</li>'
            f'<li>Uses optimized settings and saves to {os.path.basename(state["ETL_cfg_file"])} if all succeed</li></ul>'))
        warn = QtWidgets.QLabel(
            '<b>Before you start:</b><ul>'
            '<li>Chamber in place, filled with medium</li>'
            f'<li>Stage moves to Y unload ({cfg.stage_parameters["y_unload_position"]} um): check for collisions</li>'
            '<li><b>LASER SAFETY:</b> lasers turn on. Close the enclosure</li></ul>')
        warn.setStyleSheet('color: #b00000')
        lay.addWidget(warn)

        def boxes(title, names, checked):
            group = QtWidgets.QGroupBox(title)
            gl = QtWidgets.QHBoxLayout(group)
            out = []
            for n in names:
                cb = QtWidgets.QCheckBox(n)
                cb.setChecked(n in checked if isinstance(checked, list) else n == checked)
                gl.addWidget(cb)
                out.append(cb)
            lay.addWidget(group)
            return out

        self.lasers = boxes('Lasers', list(cfg.laserdict), state['laser'])
        self.zooms = boxes('Zooms', list(cfg.zoomdict), state['zoom'])
        arms = [a for a in ea.ARMS if a in cfg.shutteroptions]
        self.arms = boxes('Arms', arms, arms)   # default: all arms
        for cb in self.arms:
            cb.setToolTip('An arm left out keeps its stored ETL values in the channel settings file.')
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel('Filter:'))
        self.filter = QtWidgets.QComboBox()
        self.filter.addItems(list(cfg.filterdict))
        self.filter.setCurrentText('Empty' if 'Empty' in cfg.filterdict else state['filter'])
        row.addWidget(self.filter)
        row.addStretch()
        lay.addLayout(row)
        self.focus = QtWidgets.QCheckBox('Optimize the focus position (F) - needs a motorized focus')
        self.focus.setChecked(True)
        self.focus.setToolTip('Off: F is not moved, not optimized and not saved; focus on the beam by hand before '
                              'the start. For setups without a motorized detection focus.')
        lay.addWidget(self.focus)
        self.save_focus = QtWidgets.QCheckBox('Save the focus images (diagnosis: full 16-bit frames, ~30 MB each, 4-6 per channel)')
        self.save_focus.setToolTip('Every image of the focus search as 16-bit TIFF, with focus.csv (F, beam width), '
                                   'in the log folder: log/etl_autoadjust_<date-time>')
        lay.addWidget(self.save_focus)
        self.focus.toggled.connect(self.save_focus.setEnabled)
        self.save_report = QtWidgets.QCheckBox('Save the report in the log folder (PNG)')
        self.save_report.setToolTip('The report of this run as log/etl_autoadjust_<date-time>_report.png, written '
                                    'when it is shown. Off: only on "Save as PNG..." in the report window.')
        lay.addWidget(self.save_report)
        buttons = QtWidgets.QDialogButtonBox()
        buttons.addButton('Start ETL adjustment', QtWidgets.QDialogButtonBox.AcceptRole)
        buttons.addButton('No, skip' if at_startup else 'Cancel', QtWidgets.QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.package_directory = main_window.package_directory
        self.state = state

    def _accept(self):
        if not all(any(cb.isChecked() for cb in g) for g in (self.lasers, self.zooms, self.arms)):
            QtWidgets.QMessageBox.warning(self, 'ETL adjustment', 'Select at least one laser, one zoom and one arm.')
            return
        self.accept()

    def job(self):
        stamp = os.path.join(self.package_directory, 'log', f'etl_autoadjust_{datetime.datetime.now():%Y%m%d-%H%M%S}')
        return dict(report_file=stamp + '_report.png' if self.save_report.isChecked() else None,
                    lasers=[cb.text() for cb in self.lasers if cb.isChecked()],
                    zooms=[cb.text() for cb in self.zooms if cb.isChecked()],
                    filter=self.filter.currentText(), arms=[cb.text() for cb in self.arms if cb.isChecked()],
                    focus=self.focus.isChecked(),
                    focus_images_dir=stamp
                    if self.focus.isChecked() and self.save_focus.isChecked() else None,
                    file=os.path.join(self.package_directory, self.state['ETL_cfg_file']))


class ProgressDialog(QtWidgets.QDialog):
    def __init__(self, parent, abort):
        super().__init__(parent)
        self.setWindowTitle('ETL adjustment running')
        self.setStyleSheet('* { font-size: 12pt }')   # mesoSPIM app font size, not the Qt default (7.8 pt)
        self.setWindowModality(QtCore.Qt.WindowModal)   # blocks the main window only: the camera window stays usable
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowCloseButtonHint)
        lay = QtWidgets.QVBoxLayout(self)
        self.label = QtWidgets.QLabel('Starting...')
        self.label.setMinimumWidth(500)
        lay.addWidget(self.label)
        self.bar = QtWidgets.QProgressBar()
        self.bar.setRange(0, 0)          # busy until the first estimate
        self.bar.setMinimumHeight(28)
        lay.addWidget(self.bar)
        self.time_label = QtWidgets.QLabel('Estimating the time...')
        lay.addWidget(self.time_label)
        self.t_start, self.left, self.t_left = time.time(), None, time.time()
        self.timer = QtCore.QTimer(self)   # counts down between the updates of the run (a sweep step takes seconds)
        self.timer.timeout.connect(self._show_time)
        self.timer.start(1000)
        button = QtWidgets.QPushButton('Abort')
        button.clicked.connect(lambda: (abort.set(), self.label.setText('Aborting, restoring the state...')))
        lay.addWidget(button)

    def reject(self):   # Esc does not close it: only the run finishing does
        pass

    def set_status(self, fraction, seconds_left):
        """From the run: fraction done (0-1) and the estimated seconds left."""
        self.bar.setRange(0, 1000)
        self.bar.setValue(int(round(1000 * fraction)))
        self.bar.setFormat(f'{100 * fraction:.0f} %')
        self.left, self.t_left = seconds_left, time.time()
        self._show_time()

    def _show_time(self):
        elapsed = time.time() - self.t_start
        text = f'Elapsed {fmt_duration(elapsed)}'
        if self.left is not None:
            left = self.left - (time.time() - self.t_left)
            text += ('   -   about ' + fmt_duration(left) + ' left' if left > 5 else '   -   almost done')
            text += f'   (finishes about {time.strftime("%H:%M", time.localtime(time.time() + max(left, 0)))})'
        self.time_label.setText(text)


def fmt_duration(seconds):
    """'45 s', '3 min 20 s', '1 h 05 min'"""
    s = int(round(max(seconds, 0)))
    if s < 60:
        return f'{s} s'
    if s < 3600:
        return f'{s // 60} min {s % 60:02d} s'
    return f'{s // 3600} h {s % 3600 // 60:02d} min'


THICKER_10 = float(np.sqrt(1.1 ** 2 - 1))   # distance from the waist, in beam lengths L, where the sheet is 10 % thicker


def keys_of(channels):
    """(zoom, laser) of the channels, in run order: one colour each."""
    return list(dict.fromkeys((c['zoom'], c['laser']) for c in channels))


def beam_stats(c):
    """Min, max (with where, um) and difference in % of the smoothed beam FWHM, as the Beam Profile tool's ASLM mode."""
    x, fs = np.asarray(c['profile_x_um']), np.asarray(c['profile_smooth_um'])
    i0, i1 = int(np.argmin(fs)), int(np.argmax(fs))
    return dict(min=fs[i0], min_x=x[i0], max=fs[i1], max_x=x[i1], diff_pct=100 * (fs[i1] / fs[i0] - 1),
                mean=float(np.mean(c['profile_fwhm_um'])))


def plot_beam_profile(ax, c, name, col):
    """Bins as dots, the 5-bin running median as a line; min and max as red triangles, and in the channel colour
    the tolerance, min + 30 % (dash-dot): as the Beam Profile tool."""
    st = beam_stats(c)
    tol = (ea.UNIFORMITY_MAX - 1) * 100
    x_mm = np.asarray(c['profile_x_um']) / 1000
    ax.plot(x_mm, c['profile_fwhm_um'], 'o', ms=5, color=col, mec='0.15', mew=0.6, alpha=0.9, zorder=3)
    aslm_levels(ax, st['min'], st['max'], col)
    ax.plot(st['min_x'] / 1000, st['min'], **MIN_MARK)
    ax.plot(st['max_x'] / 1000, st['max'], **MAX_MARK)
    ok = st['diff_pct'] <= tol + 1e-9
    ax.plot(x_mm, c['profile_smooth_um'], '-', lw=2, color=col,
            label=f"{name}: min {st['min']:.2f}, max {st['max']:.2f} um\n"
                  f"difference {st['diff_pct']:.1f} % ({'PASS' if ok else 'FAIL'}, <= {tol:.0f} %)")


CAPTION_PT = 11          # figure caption (below the plots) and table font size
LINE_IN = CAPTION_PT * 1.4 / 72   # one caption line, inches


def caption_blocks(result, arms_run):
    """The figure caption: (bold heading, text) per panel, top to bottom, then the settings."""
    job = result['job']
    tol = (ea.UNIFORMITY_MAX - 1) * 100
    return [
        ("Best focus (ETL amplitude 0).",
         "ETL ramp off (static beam). Focus measure: the width of the beam where it is narrowest. The image is cut "
         "into 8 segments along the beam; in each, the profile across the beam is the median along the beam (noise "
         "and particles drop out) and its width is area / peak; the narrowest segment counts. Detection defocus adds "
         "in quadrature, so width^2 is a parabola in F with one minimum, also far from focus (where the image "
         "sharpness used before went wrong: a faint defocused beam is noise, which rates as sharp). Search: the start "
         "F and +/- one coarse step (250 um at 2x, x 2 / zoom), then the vertex of the parabola, measured, and fitted "
         "again, until it holds (4-6 images, one snap each). Dots: measured; dashed: the fitted parabola (points "
         "within 2x the narrowest). Last step, with the ETL sweep "
         "running at the solved offset and amplitude: F for the narrowest light sheet (median FWHM along the image): "
         "steps of half the coarse step, outwards while the narrowest is at an end, "
         "then the vertex of a parabola through FWHM^2; used only when the widest beam "
         "is 10 % wider than the narrowest, else the static-beam focus stays. Circle with a black edge, in the "
         "channel's colour: the best F found. F is relative to the best F of the arm's first channel (the axis label "
         "gives it). "
         + (f"F stored: {arms_run[0]} arm." if job.get('focus', True)
            else "F: not optimized, not moved, not saved (switched off).")),
        ("ETL offset: waist to the image middle.",
         "Waist position along the beam against the static ETL offset. Dotted vertical: the static centring offset "
         "(amplitude 0), the start of the sweep solve."),
        ("Sweep solve: largest FWHM at each step.",
         "Offset and amplitude are solved from the waist tracking error with the ETL ramp on (ASLM, rolling "
         "shutter), 3 images per step (offset, +dV, -dV), and followed until the ETL holds still. They hold for the camera exposure time and "
         "line interval of this run."),
        ("Is the ETL still drifting?",
         "A liquid lens creeps for minutes after its drive changed. Each point is one solve step: where the waist "
         "would have to be shifted (along the beam) to be in the best place at that time, relative to the last "
         "step. Flat inside the grey band: the lens holds still. A slope: it was still creeping when the run "
         "ended, and the sheet gets thicker later; repeat the run with the microscope warmed up."),
        ("Error in beam waist tracking rolling shutter.",
         "How far the beam waist is from the camera line exposed at that moment, one point per column bin along "
         "the beam. Zero everywhere would be a perfect ASLM. How it is measured, with the ETL ramp on (ASLM, "
         "rolling shutter): (1) One image already holds the tracking, column by column: each column is exposed only "
         "while the shutter line passes it, so the beam FWHM there shows how far the waist was from it at that "
         "moment - thin: on the line, thick: off. (2) But not on which side: the beam widens the same way ahead of "
         "the line and behind it. (3) Two more images, with the ETL offset shifted by +dV and -dV (the waist moves "
         "a little one way, then the other, for the whole ramp), give the side: in a column where the waist lagged "
         "behind the line, one shift brings it onto the line and the beam there gets thinner, the other takes it "
         "further away and it gets thicker; where the waist ran ahead, the reverse. (4) For a Gaussian beam "
         "FWHM^2 = w0^2 + s^2 e^2 (e: the waist distance from the line), so the difference of the two changes "
         "divided by their sum gives e with its sign; the beam's own width w0 and divergence s cancel. Volts are "
         "turned into um by the waist travel per volt of the offset panel. The 3 images are the last solve step "
         "(the final settings differ only by its small correction). Reading the curve: shifted, a wrong offset; "
         "tilted, a wrong amplitude (both are solved to zero); the curved rest is the ETL not following the linear "
         "ramp, typically at the image edges. Grey band: the sheet is less than 10 % thicker than at its waist."),
        ("Optimized beam FWHM along its axis (ASLM).",
         "Dots: Gaussian fits across the beam in 32 column bins; line: their 5-bin running median, as in the Beam "
         "Profile tool's ASLM mode. Red down / up triangle: min / max of the running median. In the channel's "
         f"colour, dash-dot: the tolerance, min + {tol:.0f} %. Difference = max / min - 1; pass: <= {tol:.0f} % "
         f"(max/min <= {ea.UNIFORMITY_MAX}). Strip below the panel: the beam itself, cropped around its axis "
         "(+/- 4 x the largest FWHM), one band per channel: the last image of the sweep solve, at the final settings."),
        ("Settings.",
         f"Arms adjusted: {', '.join(arms_run)} (an arm left out keeps its stored ETL values). "
         f"Filter: {job['filter']}. "
         + (f"Focus images: {job['focus_images_dir']} (focus.csv: F, beam width). " if job.get('focus_images_dir') else '')
         + "Table: Mean FWHM, of the per-bin FWHM along the beam; "
         "max/min, of the running median; Laser %, the laser intensity used (lowered automatically when an image "
         "saturated)."),
    ]


def wrap_columns(blocks, chars):
    """Wrap (heading, text) blocks to `chars` per line and split them into two columns of about equal height.
    Returns two lists of (line, bold); a blank line separates blocks."""
    wrapped = []
    for head, text in blocks:
        # the heading is drawn bold: keep it on its own first line(s)
        head_lines = textwrap.wrap(head, chars)
        body = textwrap.wrap(text, chars)
        wrapped.append([(h, True) for h in head_lines] + [(b, False) for b in body] + [('', False)])
    total = sum(len(w) for w in wrapped)
    left, right, n = [], [], 0
    for w in wrapped:
        (left if n + len(w) / 2 <= total / 2 or not left else right).extend(w)
        n += len(w)
    return left, right


SUMMARY_PT = 13         # the result summary under the title
SUMMARY_LINE_IN = SUMMARY_PT * 1.4 / 72
CHECK_IN = 0.55          # room for the green check mark of a successful run, inches


PASS_MARK, FAIL_MARK = ('\u2714', '#1a9e1a'), ('\u2718', '#c00000')   # heavy check mark / ballot X, colour
MARK_IN = 0.3            # room for a channel's pass / fail mark, inches


def summary_rows(result, chars):
    """The summary under the title, as (text, mark, style) rows, wrapped to `chars`: the result message, one row
    per arm and channel with its pass / fail mark (max/min FWHM against UNIFORMITY_MAX), then the warnings.
    The run's own per-channel 'beam not uniform' lines are left out: the channel rows show that."""
    channels, u_max = result['channels'], ea.UNIFORMITY_MAX
    own = lambda line: 'beam not uniform' not in line
    message = [l for l in result['message'].replace('. Saved to ', '.\nSaved to ').splitlines() if own(l)]
    n_fail = sum(c['uniformity'] > u_max for c in channels)
    if result.get('partial'):
        message.insert(0, f'The run stopped at a channel that failed: nothing was saved yet. The {len(channels)} '
                          f'channel(s) adjusted before it can be saved.')
    elif result.get('can_apply'):
        message.insert(0, f'Beam not uniform in {n_fail} of {len(channels)} channels (max/min FWHM > {u_max}): '
                          'nothing was saved yet.')
    rows = [(w, None, 'head' if i == 0 else 'text')
            for i, line in enumerate(message) for w in (textwrap.wrap(line, chars) or [''])]
    for c in channels:
        ok = c['uniformity'] <= u_max
        rows.append((f"{c['zoom']} / {c['laser']} / {c['arm']} arm:  max/min FWHM {c['uniformity']:.2f}, "
                     f"difference {100 * (c['uniformity'] - 1):.0f} %  -  "
                     + (f"PASS (<= {100 * (u_max - 1):.0f} %)" if ok else f"FAIL (> {100 * (u_max - 1):.0f} %)"),
                     'pass' if ok else 'fail', 'channel'))
    rows += [(w, None, 'text') for note in result['warnings'] for line in note.splitlines() if own(line)
             for w in (textwrap.wrap(line, chars) or [''])]
    return rows


def draw_summary(sub, height_in, width_in, rows, ok):
    """The summary rows under the figure title, left-aligned, after a big green check mark if the values were
    saved (none if not). Channel rows start with their own
    pass / fail mark."""
    ax = sub.add_axes((0, 0, 1, 1))
    ax.axis('off')
    if ok:   # no big cross for a failed run: most of its channels are usually fine, their rows say which
        ax.text(0.01, 1 - 0.02 / height_in, PASS_MARK[0], transform=ax.transAxes, va='top',
                fontsize=2.6 * SUMMARY_PT, color=PASS_MARK[1], fontweight='bold')
    x = 0.01 + CHECK_IN / width_in
    for i, (line, mark, style) in enumerate(rows):
        y = 1 - (0.05 + i * SUMMARY_LINE_IN) / height_in
        tx = x
        if mark:
            m, mc = PASS_MARK if mark == 'pass' else FAIL_MARK
            ax.text(x, y, m, transform=ax.transAxes, va='top', fontsize=SUMMARY_PT, color=mc, fontweight='bold')
            tx += MARK_IN / width_in
        ax.text(tx, y, line, transform=ax.transAxes, va='top', fontsize=SUMMARY_PT,
                fontweight='bold' if style == 'head' else 'normal')   # black: the channel marks say pass / fail


def draw_caption(sub, height_in, table, left, right):
    """The table across the width, then the caption in two columns. Positions in inches."""
    ax = sub.add_axes((0, 0, 1, 1))
    ax.axis('off')
    y = 0.15
    def put(x, text, **kw):
        ax.text(x, 1 - y / height_in, text, transform=ax.transAxes, va='top', fontsize=CAPTION_PT, **kw)
    for line in table:
        put(0.01, line, family='monospace')
        y += LINE_IN
    y += LINE_IN / 2
    y0 = y
    for x, col in ((0.01, left), (0.51, right)):
        y = y0
        for line, bold in col:
            if line:
                put(x, line, fontweight='bold' if bold else 'normal')
            y += LINE_IN


def draw_beam_strip(ax, mine, keys):
    """The cropped beam of each channel (the last solve image, at the final settings), one band each, stacked under
    the optimized-beam panel on the same x axis (mm), labelled with the channel in its colour."""
    ax.set_yticks([])
    ax.set_xlabel('image x, left to right (mm)', fontsize=9)
    n = 0
    for c in mine:
        img = c.get('beam_img')
        if img is None or not np.size(img):
            continue
        lo, hi = np.percentile(img, (1, 99.8))
        y0 = len(mine) - 1 - n               # first channel on top
        ax.imshow(img, cmap='gray', vmin=lo, vmax=max(hi, lo + 1), aspect='auto', interpolation='antialiased',
                  extent=(0, c['fov_um'] / 1000, y0, y0 + 1))
        ax.text(0.005, y0 + 0.5, f"{c['zoom']} {c['laser']}", transform=ax.get_yaxis_transform(),
                color=f"C{keys.index((c['zoom'], c['laser'])) % 10}", fontsize=8, fontweight='bold', va='center',
                bbox=dict(facecolor='black', alpha=0.6, lw=0, pad=1.5))
        n += 1
    ax.set_ylim(0, max(len(mine), 1))
    if not n:
        ax.text(0.5, 0.5, 'no beam image', transform=ax.transAxes, ha='center', va='center', fontsize=8, color='0.4')


def report_figure(result):
    channels, job = result['channels'], result['job']
    arms_run = [a for a in ea.ARMS if a in job.get('arms', ea.ARMS)]   # F is stored from the first: Left, if run
    lines = [f"{'Zoom':<12}{'Laser':<9}{'Arm':<7}{'F um':>9}{'Offset V':>10}{'Amp V':>8}"
             f"{'Mean FWHM um':>14}{'max/min':>9}{'Laser %':>9}"]
    for c in channels:
        lines.append(f"{c['zoom']:<12}{c['laser']:<9}{c['arm']:<7}{c['f_um']:>9.1f}{c['offset']:>10.3f}"
                     f"{c['amplitude']:>8.3f}{c['mean_fwhm_um']:>14.1f}{c['uniformity']:>9.2f}{c['intensity']:>9}")
    arms = [a for a in ea.ARMS if any(c['arm'] == a for c in channels)] or list(job.get('arms', ea.ARMS))
    # always one column per arm, Left then Right, also when one arm only was run: the plots keep their width
    shown = list(ea.ARMS) if set(arms) <= set(ea.ARMS) else arms
    n = len(shown)
    width = max(6.5 * n, 0.11 * max(len(s) for s in lines) + 0.5, 11.0)
    chars = int((width / 2 - 0.3) / (0.55 * CAPTION_PT / 72))    # sans-serif: ~0.55 em per character
    left, right = wrap_columns(caption_blocks(result, arms_run), chars)
    chars_summary = int((width - 0.3 - CHECK_IN - MARK_IN) / (0.7 * SUMMARY_PT / 72))   # bold: ~0.7 em per char
    summary = summary_rows(result, chars_summary)
    head_in = max(SUMMARY_LINE_IN * len(summary), 0.5) + 0.15
    table_in = LINE_IN * (len(lines) + max(len(left), len(right)) + 1) + 0.4
    # constrained layout keeps titles, labels and the legends from overlapping
    fig = Figure(figsize=(width, 18.5 + head_in + table_in), layout='constrained')
    fig.suptitle(f"ETL adjustment {datetime.datetime.now():%Y-%m-%d %H:%M} - "
                 f"{'OK' if result['ok'] else 'NOT SAVED'} - {os.path.basename(job['file'])}",
                 fontsize=13, fontweight='bold')
    head, top, bottom = fig.subfigures(3, 1, height_ratios=[head_in, 18, table_in])
    draw_summary(head, head_in, width, summary, result['ok'])
    cols = np.atleast_1d(top.subfigures(1, n))
    keys = keys_of(channels)   # same colour in both columns
    line = dict(lw=1.5, marker='o', ms=3.5, mew=0)
    static = dict(lw=1, ls=':', alpha=0.9)       # the static centring offset (amplitude 0)
    # optimized-beam FWHM panels: one y range for both arms, room on top for the legends
    per_arm = max([sum(c['arm'] == a for c in channels) for a in shown] or [0])
    fwhm_top = (1.75 + 0.12 * max(per_arm - 2, 0)) * max(
        [max(np.max(c['profile_fwhm_um']), ea.UNIFORMITY_MAX * np.min(c['profile_smooth_um'])) for c in channels] or [1])
    for sub, arm in zip(cols, shown):   # one column per arm: Left, Right
        mine = [c for c in channels if c['arm'] == arm]
        sub.suptitle(f'{arm} arm', fontsize=12, fontweight='bold')
        if arm not in arms:            # not run: a note in its place
            t = sub.add_subplot()
            t.axis('off')
            t.text(0.5, 0.97, f'{arm} arm not adjusted in this run:\nits stored ETL values are unchanged.',
                   ha='center', va='top', fontsize=12, color='0.35', transform=t.transAxes)
            continue
        # top to bottom: focus, ETL offset, sweep solve, ETL settling, waist tracking error, optimized beam
        ax = sub.subplot_mosaic([['f'], ['o'], ['a'], ['ro'], ['ra'], ['p']],
                                height_ratios=[1, 1, 1, 1, 1, 1.15 + 0.12 * max(len(mine), 1)])
        a1, ao, a2, aro, ara, a0 = (ax[k] for k in ('f', 'o', 'a', 'ro', 'ra', 'p'))
        # the beam images: an inset right under the optimized-beam panel, its full width, on its x axis
        strip = 0.1 * max(len(mine), 1)
        ab = a0.inset_axes((0, -0.03 - strip, 1, strip), sharex=a0)
        # one F axis for all channels of the arm: relative to the first one's best F (best F differs by channel)
        f_ref = next((c['f_um'] for c in mine if len(c['focus_curve'])), 0.0)
        ref_name = next((f"{c['zoom']} {c['laser']}" for c in mine if len(c['focus_curve'])), '')
        for c in mine:
            name = f"{c['zoom']} {c['laser']}"
            col = f"C{keys.index((c['zoom'], c['laser'])) % 10}"
            if len(c['focus_curve']):
                f, w = np.array(c['focus_curve'], dtype=float).T
                a1.plot(f - f_ref, w, color=col, label=name, ls='none', marker='o', ms=4)   # measured
                if c.get('focus_fit'):   # the parabola (in width^2) whose vertex is the best F
                    f, w = np.array(c['focus_fit'], dtype=float).T
                    a1.plot(f - f_ref, w, color=col, ls='--', lw=1.3)
                # the best F after the final fine-tune (F - best F = 0), on the fitted curve
                fx, fy = (np.array(c['focus_fit'], dtype=float).T if c.get('focus_fit')
                          else np.array(sorted(c['focus_curve']), dtype=float).T)
                a1.plot([c['f_um'] - f_ref], [float(np.interp(c['f_um'], fx, fy))], ls='none', marker='o', ms=9,
                        mfc=col, mec='black', mew=1.2, zorder=5)
            else:   # F optimization was off
                a1.plot([], [], color=col, label=f'{name}: F not optimized (switched off)', **line)
            v, x = np.array(c['offset_curve'], dtype=float).T
            ao.plot(v, (x - c['fov_um'] / 2) / 1000, color=col, **line)
            ao.axvline(c.get('offset_static', c['offset']), color=col, **static)
            tr = c.get('track') or []
            if tr:   # the sweep solve: every step is 3 images (offset, +dV, -dV), followed until the ETL holds still
                t = [q['t'] for q in tr]
                a2.plot(t, [q['max_fwhm_um'] for q in tr], color=col, **line)
                drift = c.get('drift_um_per_min', np.nan)
                aro.plot(t, [(q['ideal_offset'] - c['offset']) * c['um_per_v'] for q in tr], color=col, **line,
                         label=f"{name}: " + ('settled' if c.get('settled') else 'NOT settled')
                               + (f', drift at the end {drift:+.0f} um/min' if np.isfinite(drift) else ''))
                err = np.asarray(tr[-1]['err_um'], dtype=float)
                ara.plot(np.asarray(tr[-1]['x_um']) / 1000, err, color=col, **line,
                         label=f"{name}: rms {np.sqrt(np.mean(err ** 2)):.0f} um, worst {np.max(np.abs(err)):.0f} um")
                if c.get('tolerance_um'):      # grey bands: what is good enough
                    aro.axhspan(-c['tolerance_um'], c['tolerance_um'], color='0.85', lw=0,
                                label=None if aro.patches else 'grey: tolerance of the adjustment')
                if c.get('beam_length_um'):    # FWHM^2 = w^2 (1 + (x / L)^2): 10 % thicker at 0.46 L from the waist
                    ara.axhspan(-THICKER_10 * c['beam_length_um'], THICKER_10 * c['beam_length_um'], color='0.85', lw=0,
                                label=None if ara.patches else 'grey: sheet < 10 % thicker than at the waist')
            plot_beam_profile(a0, c, name, col)
        ao.axhline(0, color='0.4', lw=0.8)
        a1.set(title='Best focus', ylabel='narrowest beam width (um)',
               xlabel=f'F - {f_ref:.0f} um (best F of {ref_name}) (um)' if ref_name else 'F (um)')
        ao.set(title='ETL offset: waist to the image middle', xlabel='ETL offset (V)',
               ylabel='waist - middle (mm)')
        a2.set(title='Sweep solve: largest FWHM at each step', xlabel='time (s)', ylabel='largest FWHM (um)')
        aro.set(title='Is the ETL still drifting?',
                xlabel='time (s)', ylabel='best waist position - final (um)')
        ara.set(title='Error in beam waist tracking rolling shutter',
                xlabel='image x (mm)', ylabel='waist - exposed camera line (um)')
        for axx in (aro, ara):
            axx.axhline(0, color='0.4', lw=0.8)
        draw_beam_strip(ab, mine, keys)
        a0.tick_params(labelbottom=False)
        a0.set(title='Optimized beam FWHM along its axis (ASLM)',
               ylabel='FWHM (um)', xlim=(0, max(c['fov_um'] for c in mine) / 1000) if mine else None)
        a0.set_ylim(0, fwhm_top)   # the same in both arms: Left and Right compare at a glance
        for ax in (a1, ao, a2, aro, ara, a0):
            ax.title.set_fontweight('bold')
            ax.title.set_fontsize(10)
            ax.xaxis.label.set_fontsize(9)
            ax.yaxis.label.set_fontsize(9)
            ax.tick_params(labelsize=8)
            ax.grid(True, color='0.9', lw=0.8)
            ax.set_axisbelow(True)
            for side in ('top', 'right'):
                ax.spines[side].set_visible(False)
        if mine:
            h, l = a1.get_legend_handles_labels()
            if any(c.get('focus_fit') for c in mine):   # what the marks mean, in grey
                h += [a1.plot([], [], ls='none', marker='o', ms=4, color='0.4')[0],
                      a1.plot([], [], ls='--', lw=1.3, color='0.4')[0]]
                l += ['measured (ETL static)', 'fitted parabola (width^2)']
            if any(len(c['focus_curve']) for c in mine):
                h += [a1.plot([], [], ls='none', marker='o', ms=9, mfc='0.6', mec='black', mew=1.2)[0]]
                l += ['best F (after the fine-tune, thinnest swept sheet)']
            a1.legend(h, l, fontsize=7, frameon=False)
            for axx in (aro, ara):
                if axx.get_legend_handles_labels()[0]:
                    lo, hi = axx.get_ylim()     # the legend goes above the data
                    axx.set_ylim(lo, hi + 0.12 * (1 + len(axx.get_legend_handles_labels()[0]) // 2) * (hi - lo))
                    axx.legend(fontsize=7, frameon=False, loc='upper center', ncol=2)
            # two legends: the channels (upper left) and what the markers and lines mean (upper right)
            kh, kl = aslm_key()
            key = a0.legend(kh, kl, fontsize=8, frameon=False, loc='upper right')
            a0.legend(fontsize=8, frameon=False, loc='upper left')
            a0.add_artist(key)
    draw_caption(bottom, table_in, lines, left, right)
    return fig


class ReportWindow(QtWidgets.QDialog):
    def __init__(self, parent, result):
        super().__init__(parent)
        self.repeat = self.apply = False
        self.setWindowTitle('ETL adjustment report')
        self.setStyleSheet('* { font-size: 12pt }')   # mesoSPIM app font size, not the Qt default (7.8 pt)
        self.fig = report_figure(result)
        self.saved_to = None
        path = result.get('job', {}).get('report_file')
        if path:   # asked for in the setup dialog: in the log folder also when the window is just closed
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                self.fig.savefig(path, dpi=120)
                self.saved_to = path
                logger.info(f'ETL autoadjust: report saved to {path}')
            except Exception as e:
                logger.warning(f'ETL autoadjust: saving the report to {path} failed: {e}')
        lay = QtWidgets.QVBoxLayout(self)
        can_apply = bool(result.get('can_apply') and result['channels'])
        partial = bool(result.get('partial'))
        apply_text = 'Save the adjusted channels' if partial else 'Save these values anyway'
        if can_apply:
            note = QtWidgets.QLabel(
                ('Nothing was saved yet. The run stopped at a channel that failed (see the top of the report). '
                 f'"{apply_text}" writes the {len(result["channels"])} channel(s) adjusted before it (ETL values and '
                 'the Left-arm F) to the channel settings file; the other channels keep their stored values. The '
                 'microscope then moves to the focus found.') if partial else
                'Nothing was saved yet. The beam is less uniform than the pass limit, but the ETL values found are '
                'the best for this beam. "Save these values anyway" writes them (and the Left-arm F) to the channel '
                'settings file and moves the microscope to the focus found.')
            note.setWordWrap(True)
            lay.addWidget(note)
        elif not result['ok']:
            lay.addWidget(QtWidgets.QLabel('Nothing was saved. Fix the hardware (laser on? chamber in place and '
                                           'filled with scattering medium?) and press Repeat.'))
        scroll = QtWidgets.QScrollArea()
        canvas = FigureCanvas(self.fig)
        w, h = self.fig.get_size_inches() * self.fig.dpi
        canvas.setMinimumSize(int(w), int(h))   # full size, scrolls; wider windows stretch it
        scroll.setWidgetResizable(True)
        scroll.setWidget(canvas)
        lay.addWidget(scroll)
        if self.saved_to:
            lay.addWidget(QtWidgets.QLabel(f'This report is saved as {self.saved_to}'))
        row = QtWidgets.QHBoxLayout()
        for text, slot in (((apply_text, self._apply),) if can_apply else ()) + (
                ('Save as PNG...', self.save), ('Repeat ETL adjustment', self._repeat), ('Close', self.accept)):
            b = QtWidgets.QPushButton(text)
            b.setStyleSheet('font-size: 14pt')
            b.setMinimumHeight(40)
            b.clicked.connect(slot)
            row.addWidget(b)
        lay.addLayout(row)
        self.resize(1200, 900)

    def _repeat(self):
        self.repeat = True
        self.accept()

    def _apply(self):
        self.apply = True
        self.accept()

    def save(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, 'Save report', f'ETL_adjustment_{datetime.datetime.now():%Y%m%d_%H%M}.png', 'PNG (*.png)')
        if path:
            self.fig.savefig(path, dpi=120)


class NoBeamWindow(QtWidgets.QDialog):
    """No beam visible: the run has stopped and left the microscope as it is (Y unloaded, galvo parked, laser and
    filter set). Non-modal, so the operator can use the main window (Live, F buttons) to fix it, then repeat."""

    def __init__(self, parent, message, repeat, abort):
        super().__init__(parent)
        self.setWindowTitle('ETL adjustment: no beam visible')
        self.setStyleSheet('* { font-size: 12pt }')   # mesoSPIM app font size, not the Qt default (7.8 pt)
        self.setModal(False)
        self.setWindowFlags(self.windowFlags() | QtCore.Qt.WindowStaysOnTopHint)
        lay = QtWidgets.QVBoxLayout(self)
        msg = QtWidgets.QLabel(message)
        msg.setWordWrap(True)
        msg.setMinimumWidth(560)
        lay.addWidget(msg)
        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton('Repeat ETL optimization')
        b.setDefault(True)
        b.clicked.connect(lambda: repeat() and self.accept())   # stays open if it cannot start (e.g. Live on)
        row.addWidget(b)
        b = QtWidgets.QPushButton('Abort (restore the settings)')
        b.clicked.connect(self.reject)
        row.addWidget(b)
        lay.addLayout(row)
        self.rejected.connect(abort)   # also the window's close button


class EtlAutoadjust(QtCore.QObject):
    """Runs the dialogs; the calibration itself runs in the Core thread (mesoSPIM_Core.run_etl_autoadjust)."""
    sig_run = QtCore.pyqtSignal(object)

    def __init__(self, main_window):
        super().__init__(main_window)
        self.mw = main_window
        self.progress = None
        self.no_beam = None
        self.sig_run.connect(main_window.core.run_etl_autoadjust)   # queued: Core lives in its own thread
        main_window.core.sig_etl_autoadjust_progress.connect(self._on_progress)
        main_window.core.sig_etl_autoadjust_status.connect(self._on_status)
        main_window.core.sig_etl_autoadjust_done.connect(self._on_done)

    def _idle(self, parent=None):
        if self.mw.state['state'] != 'idle':
            QtWidgets.QMessageBox.warning(parent or self.mw, 'ETL adjustment', 'Stop Live or the acquisition first.')
            return False
        return True

    def start(self, at_startup=False):
        if not self._idle():
            return
        dialog = SetupDialog(self.mw, at_startup)
        if dialog.exec_() == QtWidgets.QDialog.Accepted:
            self._run(dialog.job())

    def _run(self, job, restore_only=False):
        abort = threading.Event()
        if restore_only:   # stops at the first check and restores the state saved in the job
            abort.set()
        self.progress = ProgressDialog(self.mw, abort)
        self.progress.show()
        self.sig_run.emit(dict(job, abort=abort, restore_only=restore_only))
        return True

    def _on_progress(self, text):
        if self.progress:
            self.progress.label.setText(text)

    def _on_status(self, fraction, seconds_left):
        if self.progress:
            self.progress.set_status(fraction, seconds_left)

    def _on_done(self, result):
        if self.progress:
            self.progress.done(0)
            self.progress = None
        job = result['job']
        job.pop('abort', None)
        if job.pop('applied', False):   # "Save these values anyway": no second report, the status bar says it
            if result['ok']:
                self.mw.statusBar().showMessage(result['message'].replace('\n', '  '), 60000)
            else:
                QtWidgets.QMessageBox.warning(self.mw, 'ETL adjustment', result['message'])
            return
        if job.pop('restore_only', False):
            QtWidgets.QMessageBox.information(self.mw, 'ETL adjustment', 'ETL adjustment aborted, nothing saved. '
                                              'The microscope settings are restored.')
            return
        if result.get('no_beam'):   # control back to the GUI; repeat when the beam is visible
            self.no_beam = NoBeamWindow(self.mw, result['message'],
                                        repeat=lambda: self._idle(self.no_beam) and self._run(job),
                                        abort=lambda: self._run(job, restore_only=True))
            self.no_beam.show()
            return
        report = ReportWindow(self.mw, result)
        report.exec_()
        if report.apply:   # the operator saves the values anyway, or the channels adjusted before a failure (Core thread)
            if self._idle():
                self._run(dict(job, apply=result['channels'], applied=True))
        elif report.repeat:
            self.start()
