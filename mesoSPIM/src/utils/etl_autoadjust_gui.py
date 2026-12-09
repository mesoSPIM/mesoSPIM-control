"""Dialogs of the automated ETL adjustment (logic in etl_autoadjust.py): setup with the safety warnings,
progress with Abort, and the report (Save PNG, Repeat)."""
import os
import textwrap
import threading
import datetime

import numpy as np
from PyQt5 import QtWidgets, QtCore

import matplotlib
matplotlib.use("Qt5Agg")
from matplotlib.figure import Figure
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas

from . import etl_autoadjust as ea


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
            '<ul><li>Adjusts ETL offset, amplitude and focus (F), both arms</li>'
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
                cb.setChecked(n == checked)
                gl.addWidget(cb)
                out.append(cb)
            lay.addWidget(group)
            return out

        self.lasers = boxes('Lasers', list(cfg.laserdict), state['laser'])
        self.zooms = boxes('Zooms', list(cfg.zoomdict), state['zoom'])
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
        buttons = QtWidgets.QDialogButtonBox()
        buttons.addButton('Start ETL adjustment', QtWidgets.QDialogButtonBox.AcceptRole)
        buttons.addButton('No, skip' if at_startup else 'Cancel', QtWidgets.QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.package_directory = main_window.package_directory
        self.state = state
        self.arms = [a for a in ea.ARMS if a in cfg.shutteroptions]

    def _accept(self):
        if not any(cb.isChecked() for cb in self.lasers) or not any(cb.isChecked() for cb in self.zooms):
            QtWidgets.QMessageBox.warning(self, 'ETL adjustment', 'Select at least one laser and one zoom.')
            return
        self.accept()

    def job(self):
        return dict(lasers=[cb.text() for cb in self.lasers if cb.isChecked()],
                    zooms=[cb.text() for cb in self.zooms if cb.isChecked()],
                    filter=self.filter.currentText(), arms=self.arms, focus=self.focus.isChecked(),
                    file=os.path.join(self.package_directory, self.state['ETL_cfg_file']))


class ProgressDialog(QtWidgets.QDialog):
    def __init__(self, parent, abort):
        super().__init__(parent)
        self.setWindowTitle('ETL adjustment running')
        self.setWindowModality(QtCore.Qt.WindowModal)   # blocks the main window only: the camera window stays usable
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowCloseButtonHint)
        lay = QtWidgets.QVBoxLayout(self)
        self.label = QtWidgets.QLabel('Starting...')
        self.label.setMinimumWidth(500)
        lay.addWidget(self.label)
        bar = QtWidgets.QProgressBar()
        bar.setRange(0, 0)
        lay.addWidget(bar)
        button = QtWidgets.QPushButton('Abort')
        button.clicked.connect(lambda: (abort.set(), self.label.setText('Aborting, restoring the state...')))
        lay.addWidget(button)

    def reject(self):   # Esc does not close it: only the run finishing does
        pass


THICKER_10 = float(np.sqrt(1.1 ** 2 - 1))   # distance from the waist, in beam lengths L, where the sheet is 10 % thicker


def report_figure(result):
    channels, job = result['channels'], result['job']
    lines = [f"{'Zoom':<12}{'Laser':<9}{'Arm':<7}{'F um':>9}{'Offset V':>10}{'Amp V':>8}"
             f"{'FWHM um':>9}{'max/min':>9}{'Int %':>7}"]
    for c in channels:
        lines.append(f"{c['zoom']:<12}{c['laser']:<9}{c['arm']:<7}{c['f_um']:>9.1f}{c['offset']:>10.3f}"
                     f"{c['amplitude']:>8.3f}{c['mean_fwhm_um']:>9.1f}{c['uniformity']:>9.2f}{c['intensity']:>7}")
    notes = ([result['message']] + result['warnings'] +
             [f"Pass: max/min FWHM <= {ea.UNIFORMITY_MAX}. Offset and amplitude: solved from the waist tracking error "
              f"with the sweep running (3 images per step), followed until the ETL holds still. They hold for the "
              f"camera exposure time and line interval of this run. "
              + ('F stored: Left arm.' if job.get('focus', True) else 'F: not optimized, not moved, not saved '
                 '(switched off).') + f" Filter: {job['filter']}.",
              "'Is the ETL still drifting?': a liquid lens creeps for minutes after its drive changed. Each point is "
              "one solve step; it shows where the waist would have to be shifted (along the beam) to be in the best "
              "place at that time, relative to the last step. A flat curve inside the grey band: the lens holds "
              "still. A slope: it was still creeping when the run ended, and the sheet gets thicker later; repeat "
              "the run with the microscope warmed up.",
              "'Focus error left along the image': with the final settings, how far the beam waist is from the "
              "camera line that is exposed at that moment, for each place along the beam. Zero everywhere would be "
              "a perfect ASLM. Inside the grey band the sheet is less than 10 % thicker than at its waist. A tilted "
              "line would mean a wrong amplitude and a shifted one a wrong offset (both are solved to zero); the "
              "curved rest is the ETL not following the linear ramp, typically at the image edges."])
    notes = [w for note in notes for line in note.splitlines() for w in (textwrap.wrap(line, 90) or [''])]
    arms = [a for a in ea.ARMS if any(c['arm'] == a for c in channels)] or list(job.get('arms', ea.ARMS))
    n = len(arms)
    table_in = 0.16 * (len(lines) + len(notes) + 1) + 0.2      # monospace 8 pt lines, inches
    width = max(5.5 * n, 0.075 * max(len(s) for s in lines + notes) + 0.5)
    # constrained layout keeps titles, labels and the table from overlapping
    fig = Figure(figsize=(width, 18.5 + table_in), layout='constrained')
    fig.suptitle(f"ETL adjustment {datetime.datetime.now():%Y-%m-%d %H:%M} - "
                 f"{'OK' if result['ok'] else 'FAILED'} - {os.path.basename(job['file'])}",
                 fontsize=13, fontweight='bold', color='black' if result['ok'] else '#b00000')
    top, bottom = fig.subfigures(2, 1, height_ratios=[18, table_in])
    cols = np.atleast_1d(top.subfigures(1, n))
    keys = list(dict.fromkeys((c['zoom'], c['laser']) for c in channels))   # same colour in both columns
    line = dict(lw=1.5, marker='o', ms=3.5, mew=0)
    static = dict(lw=1, ls=':', alpha=0.9)       # the static centring offset (amplitude 0)
    for sub, arm in zip(cols, arms):   # one column per arm: Left, Right
        mine = [c for c in channels if c['arm'] == arm]
        sub.suptitle(f'{arm} arm', fontsize=12, fontweight='bold')
        # top to bottom: focus, ETL offset, sweep solve, ETL settling, focus error left, optimized beam
        ax = sub.subplot_mosaic([['f'], ['o'], ['a'], ['ro'], ['ra'], ['p']],
                                height_ratios=[1, 1, 1, 1, 1, 1.15])
        a1, ao, a2, aro, ara, a0 = (ax[k] for k in ('f', 'o', 'a', 'ro', 'ra', 'p'))
        for c in mine:
            name = f"{c['zoom']} {c['laser']}"
            col = f"C{keys.index((c['zoom'], c['laser'])) % 10}"
            if len(c['focus_curve']):
                f, w = np.array(c['focus_curve'], dtype=float).T
                a1.plot(f - c['f_um'], w, color=col, label=name, **line)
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
            x_mm = np.asarray(c['profile_x_um']) / 1000
            a0.plot(x_mm, c['profile_fwhm_um'], 'o', ms=2, mew=0, alpha=0.35, color=col)
            a0.plot(x_mm, c['profile_smooth_um'], '-', lw=2, color=col,
                    label=f"{name}: offset {c['offset']:.3f} V, amp {c['amplitude']:.3f} V, F {c['f_um']:.0f} um")
        ao.axhline(0, color='0.4', lw=0.8)
        a1.set(title='Best focus (ETL amplitude 0)', xlabel='F - best F (um)', ylabel='min FWHM (um)')
        ao.set(title='ETL offset: waist to the image middle', xlabel='ETL offset (V)',
               ylabel='waist - middle (mm)')
        a2.set(title='Sweep solve: largest FWHM at each step', xlabel='time (s)', ylabel='largest FWHM (um)')
        aro.set(title='Is the ETL still drifting?',
                xlabel='time (s)', ylabel='best waist position - final (um)')
        ara.set(title='Focus error left along the image',
                xlabel='image x (mm)', ylabel='waist - exposed camera line (um)')
        for axx in (aro, ara):
            axx.axhline(0, color='0.4', lw=0.8)
        a0.set(title='Optimized beam FWHM along its axis (ASLM)', xlabel='image x, left to right (mm)',
               ylabel='FWHM (um)', xlim=(0, max(c['fov_um'] for c in mine) / 1000) if mine else None)
        a0.set_ylim(0, 1.6 * max([np.max(c['profile_fwhm_um']) for c in mine] or [1]))   # room for the legend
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
            a1.legend(fontsize=7, frameon=False)
            for axx in (aro, ara):
                if axx.get_legend_handles_labels()[0]:
                    lo, hi = axx.get_ylim()     # the legend goes above the data
                    axx.set_ylim(lo, hi + 0.12 * (1 + len(axx.get_legend_handles_labels()[0]) // 2) * (hi - lo))
                    axx.legend(fontsize=7, frameon=False, loc='upper center', ncol=2)
            a0.legend(fontsize=7, frameon=False, loc='upper center')
    t = bottom.subplots()
    t.axis('off')
    t.text(0.01, 1, '\n'.join(lines + [''] + notes), family='monospace', fontsize=8, va='top', transform=t.transAxes)
    return fig


class ReportWindow(QtWidgets.QDialog):
    def __init__(self, parent, result):
        super().__init__(parent)
        self.repeat = self.apply = False
        self.setWindowTitle('ETL adjustment report')
        self.fig = report_figure(result)
        lay = QtWidgets.QVBoxLayout(self)
        msg = QtWidgets.QLabel(result['message'] + ''.join('\n' + w for w in result['warnings']))
        msg.setWordWrap(True)
        msg.setStyleSheet('' if result['ok'] else 'color: #b00000; font-weight: bold')
        lay.addWidget(msg)
        can_apply = bool(result.get('can_apply') and result['channels'])
        if can_apply:
            note = QtWidgets.QLabel(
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
        row = QtWidgets.QHBoxLayout()
        for text, slot in ((('Save these values anyway', self._apply),) if can_apply else ()) + (
                ('Save as PNG...', self.save), ('Repeat ETL adjustment', self._repeat), ('Close', self.accept)):
            b = QtWidgets.QPushButton(text)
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

    def _on_done(self, result):
        if self.progress:
            self.progress.done(0)
            self.progress = None
        job = result['job']
        job.pop('abort', None)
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
        if report.apply:   # failed only on the uniformity: the operator saves the values anyway (Core thread)
            if self._idle():
                self._run(dict(job, apply=result['channels']))
        elif report.repeat:
            self.start()
