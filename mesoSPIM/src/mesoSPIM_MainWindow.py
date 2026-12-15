# mesoSPIM MainWindow
import os
import re
import sys
import subprocess
import tifffile
import logging
import time
from PyQt5 import QtWidgets, QtCore, QtGui
from PyQt5.QtCore import Qt, QTimer
from PyQt5.uic import loadUi


''' Disabled taskbar button progress display due to problems with Anaconda default'''
# if sys.platform == 'win32':
#     from PyQt5.QtWinExtras import QWinTaskbarButton

from .mesoSPIM_CameraWindow import mesoSPIM_CameraWindow
from .mesoSPIM_AcquisitionManagerWindow import mesoSPIM_AcquisitionManagerWindow
from .mesoSPIM_Optimizer import mesoSPIM_Optimizer
from .WebcamWindow import WebcamWindow
from .mesoSPIM_ContrastWindow import mesoSPIM_ContrastWindow
from .mesoSPIM_WaveformWindow import mesoSPIM_WaveformWindow
from .mesoSPIM_ProcessorChainWindow import ProcessorChainWindow
from .mesoSPIM_ScriptWindow import mesoSPIM_ScriptWindow # do not delete this line, it is actually used in exec()
from .mesoSPIM_TileViewWindow import mesoSPIM_TileViewWindow
from . import mesoSPIM_VolumeViewer
from .mesoSPIM_State import mesoSPIM_StateSingleton
from .mesoSPIM_Core import mesoSPIM_Core
from .remote_control.gui import RemoteControlGUI
from .ai_assistant.gui import AiAssistantGUI
from .devices.joysticks.mesoSPIM_JoystickHandlers import mesoSPIM_JoystickHandler
from .utils.stage_limits import limit_status
from .utils.acquisitions import TimeLapseNames
from .utils.utility_functions import log_cpu_core, fit_window_to_screen, move_window_into_screen, convert_seconds_to_string
from .utils.config_loader import check_zoom_keys, is_demo, retired_writer_warnings
from .utils.channel_settings import channel_f_offer_key
from .utils.etl_autoadjust_gui import EtlAutoadjust

logger = logging.getLogger(__name__)

# discontinued to increase performance. Not actually useful for the user.
# class LogDisplayHandler(QtCore.QObject, logging.Handler):
#     """ Handler class to display log in a TextDisplay widget. A thread-safe version, callable from non-GUI threads."""
#     new_record = QtCore.pyqtSignal(object)

#     def __init__(self, parent):
#         super().__init__(parent)
#         super(logging.Handler).__init__()
#         formatter = Formatter('%(levelname)s:%(module)s:%(funcName)s:%(message)s')
#         self.setFormatter(formatter)

#     def emit(self, record):
#         msg = self.format(record)
#         self.new_record.emit(msg)  # <---- emit signal here


# class Formatter(logging.Formatter):
#     """ Formatter of the LogDisplayHandler class."""
#     def formatException(self, ei):
#         result = super(Formatter, self).formatException(ei)
#         return result

#     def format(self, record):
#         s = super(Formatter, self).format(record)
#         if record.exc_text:
#             s = s.replace('\n', '')
#         return s


class mesoSPIM_MainWindow(QtWidgets.QMainWindow):
    """ Main application window which instantiates worker objects and moves them to a thread. """
    showing_state = False   # True while update_gui_from_state shows Core's state (request_state_from_combobox)
    # sig_live = QtCore.pyqtSignal()
    sig_stop = QtCore.pyqtSignal()
    sig_finished = QtCore.pyqtSignal()
    sig_enable_gui = QtCore.pyqtSignal(bool)
    sig_state_request = QtCore.pyqtSignal(dict)
    sig_execute_script = QtCore.pyqtSignal(str)
    sig_move_relative = QtCore.pyqtSignal(dict)
    sig_move_absolute = QtCore.pyqtSignal(dict)
    sig_zero_axes = QtCore.pyqtSignal(list)
    sig_unzero_axes = QtCore.pyqtSignal(list)
    sig_stop_movement = QtCore.pyqtSignal()
    sig_load_sample = QtCore.pyqtSignal()
    sig_unload_sample = QtCore.pyqtSignal()
    sig_center_sample = QtCore.pyqtSignal()

    sig_save_etl_config = QtCore.pyqtSignal()
    sig_apply_channel_f_position = QtCore.pyqtSignal(dict) # user-approved channel settings F move -> Core.apply_channel_f_position
    sig_poke_demo_thread = QtCore.pyqtSignal()
    sig_launch_optimizer = QtCore.pyqtSignal(dict)
    sig_launch_contrast_window = QtCore.pyqtSignal()
    sig_launch_processor_chain_window = QtCore.pyqtSignal()
    sig_run_time_lapse = QtCore.pyqtSignal(int, int)
    sig_stop_time_lapse = QtCore.pyqtSignal()

    def __init__(self, package_directory, config, title="mesoSPIM Main Window"):
        super().__init__()
        # Initial housekeeping
        self.cfg = config
        self.package_directory = package_directory

        # Instantiate the one and only mesoSPIM state '''
        self.state = mesoSPIM_StateSingleton()
        self.state.set_parameters(self.cfg.startup)

        # Setting up the user interface windows
        loadUi(self.package_directory + '/gui/mesoSPIM_MainWindow.ui', self)
        self.setWindowTitle(title)
        fit_window_to_screen(self)

        # Discontinued
        # Connect log display widget
#        self.log_display_handler = LogDisplayHandler(self)
#        self.log_display_handler.new_record.connect(self.LogTextDisplay.appendPlainText)

        self.camera_window = mesoSPIM_CameraWindow(self)
        self.camera_window.show()

        self.acquisition_manager_window = mesoSPIM_AcquisitionManagerWindow(self)
        self.acquisition_manager_window.show()

        # The Tile Overview is the Volume Viewer's map of the acquisition table (View > Tile
        # Overview). The old window of its own is made only where the Volume Viewer cannot
        # be (PyQtWebEngine missing), and only when it is asked for.
        self.tile_view_window = None

        self.webcam_window = None
        self.check_config_file()
        self.open_webcam_window()

        self.scriptwindow = None

        self.timelapse_in_progress = False
        # Takes the '_Time003' marks off the table's file names when a time lapse is over.
        self.timelapse_names = TimeLapseNames(
            lambda: self.acquisition_manager_window.remove_time_index_from_filenames())
        self.timelapse_total_timepoints = 1
        self.timelapse_current_timepoint = 0
        self.timelapse_start_time = 0

        # arrange the windows on the screen, tiled
        if hasattr(self.cfg, 'ui_options') and 'window_pos' in self.cfg.ui_options.keys():
            window_pos = self.cfg.ui_options['window_pos']
        else:
            window_pos = (100, 100)
        move_window_into_screen(self, window_pos[0], window_pos[1])
        move_window_into_screen(self.camera_window, window_pos[0] + self.width() + 50, window_pos[1])
        move_window_into_screen(self.acquisition_manager_window, window_pos[0], window_pos[1] + self.height() + 50)

        # The Webcam window occupies the right-most quarter of the screen, in its lower half
        # (where the old Tile Overview window sat above it)
        available = QtWidgets.QApplication.primaryScreen().availableGeometry()
        quarter_width = available.width() // 4
        half_height = available.height() // 2
        right_x = available.right() - quarter_width + 1
        if self.webcam_window:
            self.webcam_window.move(right_x, available.top() + half_height)

        # set up some Acq manager signals
        self.acquisition_manager_window.sig_warning.connect(self.display_warning)
        self.acquisition_manager_window.sig_move_absolute.connect(self.sig_move_absolute.emit)

        # Setting up the threads
        logger.debug('Ideal thread count: '+str(int(QtCore.QThread.idealThreadCount())))
        self.core_thread = QtCore.QThread()
        # Entry point: Work on thread affinity here
        self.core = mesoSPIM_Core(self.cfg, self)
        self.core.moveToThread(self.core_thread)
        self.core.waveformer.moveToThread(self.core_thread)
        self.core.serial_worker.moveToThread(self.core_thread) # depending of signal source, some commands are still executed in main (GUI) thread, eg move_relative() from button press

        # Load processor chain configuration from file
        self._load_processor_chain_config()

        # Move-button state: axes switched off in the config, axes waiting after a click
        # (button_sleep_ms_xyzft), and buttons pointing at a soft limit the axis is at.
        self._move_axes_disabled, self._move_axes_waiting, self._limit_blocked_buttons = set(), set(), set()

        # Get buttons & connections ready
        self.initialize_and_connect_menubar()
        self.initialize_and_connect_widgets()

        # launch the channel settings (ETL) file menu, unless there is no ETL to tune: the waveform generator has
        # already loaded startup['ETL_cfg_file'], so demo mode starts without the dialog
        if is_demo(self.cfg.waveformgeneration):
            logger.info(f"Demo mode: using channel settings file {self.state['ETL_cfg_file']}")
        else:
            self.choose_etl_config()

        # Widget list for blockSignals during status updates
        self.widgets_to_block = []
        self.parent_widgets_to_block = [self.ETLTabWidget, self.ParameterTabWidget, self.ControlGroupBox]
        self.create_widget_list(self.parent_widgets_to_block, self.widgets_to_block)

        # The signal switchboard, Core -> MainWindow
        # Memo: with type=QtCore.Qt.DirectConnection the slot is invoked immediately when the signal is emitted. The slot is executed in the signalling thread (Core).
        self.core.sig_finished.connect(self.finished)
        self.core.sig_position.connect(self.update_position_indicators)
        self.core.sig_update_gui_from_state.connect(self.update_gui_from_state)
        self.core.sig_status_message.connect(self.display_status_message)
        self.core.sig_progress.connect(self.update_progressbars)
        self.core.sig_warning.connect(self.display_warning)
        self.core.sig_offer_channel_f_position.connect(self.offer_channel_f_position)
        self.sig_apply_channel_f_position.connect(self.core.apply_channel_f_position)
        self.core.sig_zoom_in_progress.connect(self.set_zoom_change_in_progress)
        self.core.sig_time_lapse_finished.connect(self.on_time_lapse_finished)
        self.core.sig_time_lapse_cancelled.connect(self.on_time_lapse_cancelled)
        self.core.camera_worker.sig_snap_image_ready.connect(self.save_snap_image)
        self._last_snap_prefix = ''

        self.sig_move_absolute.connect(self.core.move_absolute, type=QtCore.Qt.QueuedConnection)

        # Automated ETL adjustment: Utils menu, and offered at startup once the zoom reached its initial position
        self.etl_autoadjust = EtlAutoadjust(self)
        if self.cfg.startup.get('etl_autoadjust_prompt', False):
            self.core.sig_zoom_in_progress.connect(self._offer_etl_autoadjust_at_startup)
        # Set stages, revolver, filter to initialization positions defined in the config file:
        #self.sig_move_to_ini_position.connect(self.core.move_to_initial_positions, type=QtCore.Qt.QueuedConnection)

        self.optimizer = None
        self.contrast_window = None
        self.waveform_window = None
        self.processor_chain_window = None

        # Signal from state to GUI
        #self.state.sig_updated.connect(self.update_gui_from_state) # too frequent updates because of stage polling
        # The signal switchboard, MainWindow -> Core
        self.sig_launch_optimizer.connect(self.launch_optimizer)
        self.sig_launch_contrast_window.connect(self.launch_contrast_window)
        self.sig_launch_processor_chain_window.connect(self.launch_processor_chain_window)

        ''' Start the thread '''
        self.core_thread.start(QtCore.QThread.HighestPriority)
        try:
            self.thread().setPriority(QtCore.QThread.HighestPriority)
            logger.debug('Main Window Thread priority: '+str(self.thread().priority()))
        except:
            logger.error(f'Main Window: Printing Thread priority failed.')

        logger.debug(f'Main Window: Core thread priority: {self.core_thread.priority()}')

        self.acquisition_manager_window.mark_all_current_parameters() # initialize the first dummy raw with the current state
        self.joystick = mesoSPIM_JoystickHandler(self)

    def check_config_file(self):
        """Checks missing blocks in config file and gives suggestions.
        Todo: all new config options
        """
        logger.info(f"Config format: {getattr(self.cfg, 'config_format', 1)}")
        check_zoom_keys(self.cfg)
        if 'etl_autoadjust_prompt' not in self.cfg.startup:
            msg = ("WARNING: config file: startup['etl_autoadjust_prompt'] (True, False) is missing. Default is False: "
                   "no automated ETL adjustment offered at startup (still available in the Utils menu).")
            logger.warning(msg)
            print(msg)
        for warning in retired_writer_warnings(self.cfg):
            print(warning)
        gen_msg = "You are using outdated config file, check project github with the most recent template (demo_config.py):"
        if not hasattr(self.cfg, 'ui_options'):
            spec_msg = "\n - 'ui_options' is missing"
            logger.info(gen_msg + spec_msg)
            print(gen_msg + spec_msg)
        else:
            if not ('button_sleep_ms_xyzft' in self.cfg.ui_options.keys()):
                spec_msg = "\n - 'button_sleep_ms_xyzft' is missing"
                logger.info(gen_msg + spec_msg)
                print(gen_msg + spec_msg)

        if not hasattr(self.cfg, 'scale_galvo_amp_with_zoom'):
            print("INFO: Config file: parameter 'scale_galvo_amp_with_zoom' (True, False) is missing. Default is False.")
            self.state['galvo_amp_scale_w_zoom'] = False
        else:
            self.state['galvo_amp_scale_w_zoom'] = self.cfg.scale_galvo_amp_with_zoom
        self.checkBoxScaleWZoom.setChecked(self.state['galvo_amp_scale_w_zoom'])

        if self.cfg.stage_parameters.get('f_objective_exchange') is not None:
            msg = f"Objective exchange in f-position {self.cfg.stage_parameters['f_objective_exchange']} ('f_objective_exchange' in stage parameters of the config file)."
            if self.cfg.stage_parameters['f_min'] <= self.cfg.stage_parameters['f_objective_exchange'] <= self.cfg.stage_parameters['f_max']:
                pass
            else:
                msg = "ERROR: 'f_objective_exchange' is not within the allowed range of 'f_min' and 'f_max'"
                logger.error(msg), print(msg)
        else:
            msg = "Objective exchange in the current f-position. To set the safe f-position for objective exchange, add 'f_objective_exchange' to the stage parameters in the config file."
        logger.warning(msg)
        print(msg)

    def open_webcam_window(self):
        """Open USB webcam window using cam ID specified in config file."""
        if self.webcam_window is None: # first call
            if hasattr(self.cfg, 'ui_options') and ('usb_webcam_ID' in self.cfg.ui_options.keys()):
                self.webcam_window = WebcamWindow(self.cfg.ui_options['usb_webcam_ID'])
            else: # create a dummy 
                self.webcam_window = WebcamWindow(None)
        else: # open previously closed window
            self.webcam_window.show()

    def open_tile_view_window(self):
        """View > Tile Overview: the Volume Viewer with the map of the acquisition table
        unfolded (the tiles planned, the camera's field of view, the rows selected). Without
        PyQtWebEngine, the old Tile Overview window instead."""
        if mesoSPIM_VolumeViewer.webengine_available():
            mesoSPIM_VolumeViewer.open_window(self, unfold_table=True)
            return
        if self.tile_view_window is None:
            self.tile_view_window = mesoSPIM_TileViewWindow(self)
        self.tile_view_window.show()
        self.tile_view_window.raise_()


    def __del__(self):
        """Cleans the threads up after deletion, waits until the threads
        have truly finished their life.

        Make sure to keep this up to date with the number of threads
        """
        try:
            self.core_thread.quit()
            self.core_thread.wait()
        except:
            pass

    def close_app(self):
        #self.log_display_handler.flushOnClose = False #discontinued
        logger.info('Closing the application')
        self.remote_control.shutdown()
        self.ai_assistant.shutdown()
        self.camera_window.close()
        self.acquisition_manager_window.close()
        if self.optimizer:
            self.optimizer.close()
        try:
            self.webcam_window.close()
        except:
            pass
        if self.contrast_window:
            self.contrast_window.close()
        if self.waveform_window:
            self.waveform_window.close()
        if self.tile_view_window is not None:
            self.tile_view_window.close()
        mesoSPIM_VolumeViewer.close_window(self)
        if self.scriptwindow:
            self.scriptwindow.close()
        self.close()

    def open_tiff(self):
        """Open and display a TIFF file (stack), eg for demo and debugging purposes."""
        tiff_path, _ = QtWidgets.QFileDialog.getOpenFileName(None, 'Open TIFF', "./", "TIFF files (*tif; *tiff)")
        if tiff_path:
            try:
                stack = tifffile.imread(tiff_path)
                self.camera_window.set_image(stack)
                logger.info(f"Loaded TIFF file from {tiff_path}, dimensions {stack.shape}")
            except Exception as e:
                logger.exception(f"{e}")
        else:
            logger.info(f"Loaded TIFF file path is None")

    def get_state_parameter(self, state_parameter):
        return self.state[state_parameter]

    def check_instances(self, widget):
        ''' 
        Method to check whether a widget belongs to one of the Qt Classes specified.

        Args:
            widget (QtWidgets.QWidget): Widget to check 

        Returns:
            return_value (bool): True if widget is in the list, False if not.
        '''
        if isinstance(widget, (QtWidgets.QSpinBox, 
                                QtWidgets.QDoubleSpinBox,
                                QtWidgets.QSlider,
                                QtWidgets.QComboBox,
                                QtWidgets.QPushButton)):
            return True 
        else:
            return False

    def create_widget_list(self, list, widget_list):
        """
        Helper method to recursively loop through all the widgets in a list and their children.
        Args:
            list (list): List of QtWidgets.QWidget objects
        """
        for widget in list:
            if list != ([] or None):
                if self.check_instances(widget):
                    widget_list.append(widget)
                list = widget.children()
                self.create_widget_list(list, widget_list)
            else:
                return None

    @QtCore.pyqtSlot(bool)
    def set_zoom_change_in_progress(self, in_progress):
        """Lock the zoom dropdown while the zoom changes.

        The f-axis drives to the objective exchange position and back, and picking a
        second zoom in between would interrupt that.
        """
        self.ZoomComboBox.setEnabled(not in_progress)

    @QtCore.pyqtSlot(str)
    def display_status_message(self, string):
        """
        Displays a message in the status bar for a time in ms
        """
        self.statusBar().showMessage(string)
        if (string == 'Acquisition list closed' and self.timelapse_in_progress
                and self.timelapse_current_timepoint + 1 < self.timelapse_total_timepoints):
            # Another time point is still to come: the next one only starts once the
            # Acquisition Interval wait (after this acquisition's end) has elapsed.
            self.statusBar().showMessage('Waiting for next time point to start')

    def pos2str(self, position):
        """ Little helper method for converting positions to strings """
        return '%.1f' % position

    @QtCore.pyqtSlot(dict)
    def update_position_indicators(self, dict):
        for key, pos_dict in dict.items():
            if key == 'position':
                self.x_position, self.y_position, self.z_position = pos_dict['x_pos'], pos_dict['y_pos'], pos_dict['z_pos']
                self.f_position, self.theta_position = pos_dict['f_pos'], pos_dict['theta_pos']
                self.X_Position_Indicator.setText(self.pos2str(self.x_position)+' µm')
                self.Y_Position_Indicator.setText(self.pos2str(self.y_position)+' µm')
                self.Z_Position_Indicator.setText(self.pos2str(self.z_position)+' µm')
                self.Focus_Position_Indicator.setText(self.pos2str(self.f_position)+' µm')
                self.Rotation_Position_Indicator.setText(self.pos2str(self.theta_position)+'°')
                self.update_relative_indicators(pos_dict)
                self.update_limit_cues()
                #self.state['position'] = dict['position'] # this must be done in the core thread

    def create_relative_indicators(self):
        """Blue relative read-outs under the (absolute) position indicators, shown only for zeroed axes."""
        indicators = {'x': self.X_Position_Indicator, 'y': self.Y_Position_Indicator, 'z': self.Z_Position_Indicator,
                      'theta': self.Rotation_Position_Indicator, 'f': self.Focus_Position_Indicator}
        self.relative_indicators = {}
        for axis, indicator in indicators.items():
            rel = QtWidgets.QLineEdit(indicator.parentWidget())
            rel.setObjectName(f'{axis}_Relative_Indicator')
            rel.setReadOnly(True)
            rel.setFont(indicator.font())
            rel.setAlignment(QtCore.Qt.AlignCenter)
            rel.setStyleSheet('QLineEdit { color: #e8f1f8; background-color: #2f5f86; font-weight: bold; }')
            rel.setToolTip('Relative to the position where ZERO was pressed (display only). '
                           'Stage moves and the acquisition table use the absolute position on the left.')
            rel.hide()
            # Stack the relative read-out under its absolute indicator, so the row keeps its width.
            layout = self.horizontalLayout_3
            index = layout.indexOf(indicator)
            layout.removeWidget(indicator)
            column = QtWidgets.QVBoxLayout()
            column.setSpacing(2)
            column.addWidget(indicator)
            column.addWidget(rel)
            layout.insertLayout(index, column)
            self.relative_indicators[axis] = rel
        self.zero_buttons = {'x': self.xyZeroButton, 'y': self.xyZeroButton, 'z': self.zZeroButton,
                             'f': self.focusZeroButton, 'theta': self.rotZeroButton}

    def update_relative_indicators(self, pos_dict):
        """Show 'absolute - reference' in red for every zeroed axis (state['position_reference'])."""
        if not hasattr(self, 'relative_indicators'):
            return
        reference = self.state['position_reference'] or {}
        for axis, rel in self.relative_indicators.items():
            zeroed = axis in reference and f'{axis}_pos' in pos_dict
            if zeroed:
                unit = '°' if axis == 'theta' else ' µm'
                rel.setText('Δ ' + self.pos2str(pos_dict[f'{axis}_pos'] - reference[axis]) + unit)
            if rel.isVisible() != zeroed:
                rel.setVisible(zeroed)
        if reference != getattr(self, '_shown_reference', {}):
            # Keep the ZERO buttons in step when the reference changes elsewhere (remote zero/unzero).
            # Only on a change, so a click is not undone before Core has stored its reference.
            self._shown_reference = dict(reference)
            for button in set(self.zero_buttons.values()):
                checked = any(axis in reference for axis, b in self.zero_buttons.items() if b is button)
                if button.isChecked() != checked:
                    button.blockSignals(True)
                    button.setChecked(checked)
                    button.blockSignals(False)

    @QtCore.pyqtSlot(dict)
    def update_progressbars(self,dict):
        cur_acq = dict['current_acq']
        tot_acqs = dict['total_acqs']
        cur_image = dict['current_image_in_acq']
        images_in_acq = dict['images_in_acq']
        tot_images = dict['total_image_count']
        image_count = dict['image_counter']
        time_passed_string = dict['time_passed_string']
        remaining_time_string = dict['remaining_time_string']
        fps = self.state['current_framerate']

        self.AcquisitionProgressBar.setValue(int(cur_image/images_in_acq*100))
        self.AcquisitionProgressBar.setFormat('%p% Image: '+ str(cur_image) + '/' + str(images_in_acq) + '  FPS: ' + '{:.1f}'.format(fps))

        if self.timelapse_in_progress:
            ''' Total Progress spans the whole timelapse: every time point contributes
            an equal share, assuming each time point runs the same acquisition list.
            "Time:" is the real wall-clock time since the timelapse started. "Remaining:"
            is modeled the same way as the Timelapse tab's estimate label: the current
            time point's remaining acquisition time (from the measured framerate) plus,
            for each full time point still to come, its own acquisition time PLUS one
            Acquisition Interval wait (which happens between the end of one time point's
            acquisition and the start of the next, not between their start times). '''
            tp = self.timelapse_current_timepoint
            total_tp = self.timelapse_total_timepoints
            fraction_done = (tp*tot_images + image_count) / (total_tp*tot_images)
            total_progress_value = int(fraction_done * 100)
            timelapse_time_passed = time.time() - self.timelapse_start_time

            total_time = self.state['predicted_acq_list_time']  # estimated duration of one time point's acquisition list
            interval_sec = self.get_timelapse_interval_sec()
            remaining_images_in_current_tp = max(tot_images - image_count, 0)
            remaining_time_current_tp = remaining_images_in_current_tp / fps if fps > 0 else 0
            remaining_full_timepoints = max(total_tp - tp - 1, 0)
            timelapse_time_remaining = (remaining_time_current_tp
                                         + remaining_full_timepoints * (total_time + interval_sec))
            self.TotalProgressBar.setValue(total_progress_value)
            self.TotalProgressBar.setFormat('%p% Time Point: '+ str(tp+1) +\
                                            '/' + str(total_tp) +\
                                             ' Acq: '+ str(cur_acq+1) +\
                                            '/' + str(tot_acqs) + ' ' +\
                                                'Time: ' + convert_seconds_to_string(timelapse_time_passed) + \
                                                ' Remaining: ' + convert_seconds_to_string(timelapse_time_remaining))
        else:
            self.TotalProgressBar.setValue(int(image_count/tot_images*100))
            self.TotalProgressBar.setFormat('%p% Acq: '+ str(cur_acq+1) +\
                                            '/' + str(tot_acqs) + ' ' +\
                                                'Time: ' + time_passed_string + \
                                                ' Remaining: ' + remaining_time_string)

        ''' Disabled taskbar button progress display due to problems with Anaconda default
        if sys.platform == 'win32':
            self.win_taskbar_button.progress().setValue(int(image_count/tot_images*100))
        '''

    def create_script_window(self):
        """
        Creates a script window for the user to input Python code.
        """
        self.scriptwindow = mesoSPIM_ScriptWindow(self)
        self.scriptwindow.setWindowTitle("Script Window")
        self.scriptwindow.show()
        self.scriptwindow.sig_execute_script.connect(self.execute_script)

    def initialize_and_connect_menubar(self):
        self.actionExit.triggered.connect(self.close_app)
        self.actionOpen_TIFF.triggered.connect(self.open_tiff)
        self.actionOpen_Camera_Window.triggered.connect(self.camera_window.show)
        self.actionOpen_Webcam_Window.triggered.connect(self.open_webcam_window)
        self.actionOpen_Acquisition_Manager.triggered.connect(self.acquisition_manager_window.show)
        self.actionOpen_Tile_Overview.triggered.connect(self.open_tile_view_window)
        self.actionOpen_Volume_Viewer.triggered.connect(lambda: mesoSPIM_VolumeViewer.open_window(self))
        self.actionCascade_windows.triggered.connect(self.cascade_all_windows)

        # Add Processor Chain menu item to Plugins menu
        self.actionProcessor_Chain = QtWidgets.QAction("Processor Chain", self)
        self.actionProcessor_Chain.setShortcut(QtGui.QKeySequence("Ctrl+Shift+P"))
        self.menuPlugins.addAction(self.actionProcessor_Chain)
        self.actionProcessor_Chain.triggered.connect(self.launch_processor_chain_window)

        # Add PSF analysis menu item to Utils menu
        self.actionPSF_Analysis = QtWidgets.QAction("PSF (beads) analysis from a stack", self)
        self.menuUtils.addAction(self.actionPSF_Analysis)
        self.actionPSF_Analysis.triggered.connect(self.launch_psf_analysis_window)

        # Add field curvature analysis menu item to Utils menu
        self.actionField_Curvature = QtWidgets.QAction("Field curvature / chromatic shift from Z-stacks", self)
        self.menuUtils.addAction(self.actionField_Curvature)
        self.actionField_Curvature.triggered.connect(self.launch_field_curvature_window)

        # Add TIFF -> OME-Zarr converter to Utils menu
        self.actionTiff_To_OmeZarr = QtWidgets.QAction("Convert TIFF stacks to OME-Zarr", self)
        self.menuUtils.addAction(self.actionTiff_To_OmeZarr)
        self.actionTiff_To_OmeZarr.triggered.connect(self.launch_tiff_to_omezarr_window)

        # Automated ETL adjustment (static beam, Y at the unload position)
        self.actionEtl_Autoadjust = QtWidgets.QAction("Automated ETL adjustment...", self)
        self.menuUtils.addAction(self.actionEtl_Autoadjust)
        self.actionEtl_Autoadjust.triggered.connect(lambda: self.etl_autoadjust.start())

        # Add beam profile analysis to Utils menu
        self.actionBeam_Profile = QtWidgets.QAction("Analyse Beam Profile (snap: ASLM or static beam)", self)
        self.menuUtils.addAction(self.actionBeam_Profile)
        self.actionBeam_Profile.triggered.connect(self.launch_beam_profile_window)

        # ASLM scan simulator: self-contained HTML page in the docs, opened in the default browser
        self.actionASLM_Simulator = QtWidgets.QAction("ASLM scan simulator (beta)", self)
        self.menuUtils.addAction(self.actionASLM_Simulator)
        self.actionASLM_Simulator.triggered.connect(self.open_aslm_simulator)

        # Help menu: project website, online docs, ZMB Dozuki guides
        self.menuHelp = self.menuBar.addMenu("Help")  # menuBar is the widget from the .ui file
        self.menuHelp.addAction("About",
                                lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl("http://mesospim.org/")))
        self.menuHelp.addAction("Online documentation",
                                lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl("https://mesospim.github.io/mesoSPIM-control/")))
        self.menuHelp.addAction("ZMB Dozuki guides",
                                lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl("https://zmb.dozuki.com/c/Lightsheet_microscopy#Section_MesoSPIM")))
        self.menuHelp.addAction("YouTube videos",
                                lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl("https://www.youtube.com/@mesoSPIM/videos")))

    def initialize_and_connect_widgets(self):
        """ Connecting the menu actions """
        self.openScriptEditorButton.clicked.connect(self.create_script_window)

        ''' Connecting the movement & zero buttons '''
        if 'flip_XYZFT_button_polarity' in self.cfg.ui_options.keys():
            x_sign = -1 if self.cfg.ui_options['flip_XYZFT_button_polarity'][0] else 1
            y_sign = -1 if self.cfg.ui_options['flip_XYZFT_button_polarity'][1] else 1
            z_sign = -1 if self.cfg.ui_options['flip_XYZFT_button_polarity'][2] else 1
            f_sign = -1 if self.cfg.ui_options['flip_XYZFT_button_polarity'][3] else 1
            t_sign = -1 if self.cfg.ui_options['flip_XYZFT_button_polarity'][4] else 1
        else:
            x_sign, y_sign, z_sign, f_sign, t_sign = 1, 1, 1, 1, 1
            logger.warning('flip_XYZFT_button_polarity key not found in config file. Assuming all buttons are positive.')
        # (button, axis, direction of its physical move, step spin box)
        self.move_buttons = [
            (self.xPlusButton, 'x', -x_sign, self.xyzIncrementSpinbox),
            (self.xMinusButton, 'x', x_sign, self.xyzIncrementSpinbox),
            (self.yPlusButton, 'y', y_sign, self.xyzIncrementSpinbox),
            (self.yMinusButton, 'y', -y_sign, self.xyzIncrementSpinbox),
            (self.zPlusButton, 'z', z_sign, self.xyzIncrementSpinbox),
            (self.zMinusButton, 'z', -z_sign, self.xyzIncrementSpinbox),
            (self.focusPlusButton, 'f', f_sign, self.focusIncrementSpinbox),
            (self.focusMinusButton, 'f', -f_sign, self.focusIncrementSpinbox),
            (self.rotPlusButton, 'theta', t_sign, self.rotIncrementSpinbox),
            (self.rotMinusButton, 'theta', -t_sign, self.rotIncrementSpinbox),
        ]
        for button, axis, direction, spinbox in self.move_buttons:
            button.pressed.connect(lambda axis=axis, direction=direction, spinbox=spinbox:
                                   self.move_relative({axis + '_rel': direction * spinbox.value()}))
        for spinbox in (self.xyzIncrementSpinbox, self.focusIncrementSpinbox, self.rotIncrementSpinbox):
            spinbox.valueChanged.connect(lambda _value: self.update_limit_cues())

        self.xyzrotStopButton.pressed.connect(self.sig_stop_movement.emit)

        self.create_relative_indicators()
        self.xyZeroButton.clicked.connect(lambda bool: self.sig_zero_axes.emit(['x','y']) if bool is True else self.sig_unzero_axes.emit(['x','y']))
        self.zZeroButton.clicked.connect(lambda bool: self.sig_zero_axes.emit(['z']) if bool is True else self.sig_unzero_axes.emit(['z']))
        self.focusZeroButton.clicked.connect(lambda bool: self.sig_zero_axes.emit(['f']) if bool is True else self.sig_unzero_axes.emit(['f']))
        self.focusAutoButton.clicked.connect(lambda: self.sig_launch_optimizer.emit({'mode': 'focus', 'amplitude': 300}))
        self.rotZeroButton.clicked.connect(lambda bool: self.sig_zero_axes.emit(['theta']) if bool is True else self.sig_unzero_axes.emit(['theta']))
        self.xyzLoadButton.clicked.connect(self.sig_load_sample.emit)
        self.xyzUnloadButton.clicked.connect(self.sig_unload_sample.emit)
        self.centerButton.clicked.connect(self.sig_center_sample.emit)
        self.ContrastWindowButton.clicked.connect(lambda: self.sig_launch_contrast_window.emit())
        self.ShowWaveformsButton.clicked.connect(self.show_waveform_window)

        # Keyboard shortcut for processor chain window (Ctrl+Shift+P)
        self.processor_chain_shortcut = QtWidgets.QShortcut(QtGui.QKeySequence("Ctrl+Shift+P"), self)
        self.processor_chain_shortcut.activated.connect(self.launch_processor_chain_window)

        ''' Disabling UI buttons if necessary '''
        if hasattr(self.cfg, 'ui_options'):
            if self.cfg.ui_options['enable_x_buttons'] is False:
                self.enable_move_buttons('x', False)

            if self.cfg.ui_options['enable_y_buttons'] is False:
                self.enable_move_buttons('y', False)

            if self.cfg.ui_options['enable_x_buttons'] is False and self.cfg.ui_options['enable_y_buttons'] is False:
                self.xyZeroButton.setEnabled(False)

            if self.cfg.ui_options['enable_z_buttons'] is False:
                self.enable_move_buttons('z', False)
                self.zZeroButton.setEnabled(False)

            if self.cfg.ui_options['enable_f_buttons'] is False:
                self.enable_move_buttons('f', False)
                self.focusZeroButton.setEnabled(False)

            if 'enable_f_zero_button' in self.cfg.ui_options.keys():
                self.focusZeroButton.setEnabled(self.cfg.ui_options['enable_f_zero_button'])

            if self.cfg.ui_options['enable_rotation_buttons'] is False:
                self.enable_move_buttons('theta', False)
                self.rotZeroButton.setEnabled(False)

            if self.cfg.ui_options['enable_loading_buttons'] is False:
                self.xyzLoadButton.setEnabled(False)
                self.xyzUnloadButton.setEnabled(False)

        ''' Connecting state-changing buttons '''
        self.LiveButton.clicked.connect(self.run_live)
        self.SnapButton.clicked.connect(self.run_snap)
        self.RunSelectedAcquisitionButton.clicked.connect(self.run_selected_acquisition_pressed)
        self.RunAcquisitionListButton.clicked.connect(self.run_acquisition_list_pressed)
        self.StopButton.clicked.connect(self.stop_acquisition_and_timelapse)
        self.LightsheetSwitchingModeButton.clicked.connect(self.run_lightsheet_alignment_mode)
        self.VisualModeButton.clicked.connect(self.run_visual_mode)

        self.ETLIncrementSpinBox.valueChanged.connect(self.update_etl_increments)
        self.ZeroLeftETLButton.toggled.connect(self.zero_left_etl)
        self.ZeroRightETLButton.toggled.connect(self.zero_right_etl)
        self.freezeGalvoButton.toggled.connect(self.zero_galvo_amp)
        self.etlAutoadjustButton.clicked.connect(lambda: self.etl_autoadjust.start())
        self.LaserHoldButton.toggled.connect(self.set_laser_hold)

        self.ChooseETLcfgButton.clicked.connect(self.choose_etl_config)
        self.SaveETLParametersButton.clicked.connect(self.save_etl_config)

        self.ChooseSnapFolderButton.clicked.connect(self.choose_snap_folder)
        self.SaveToConfigButton.clicked.connect(self.save_parameters_to_config)
        self.SnapFolderIndicator.setText(self.state['snap_folder'])
        self.ETLconfigIndicator.setText(self.state['ETL_cfg_file'])
        self._pending_channel_f = None
        self._channel_f_dialog_open = False
        self._channel_f_shown_key = None  # offer on screen
        self._channel_f_last_key = None   # offer answered last
        self.LoadChannelFCheckBox.setChecked(bool(self.state['load_f_from_channel_file']))
        self.LoadChannelFCheckBox.toggled.connect(self.set_load_f_from_channel_file)
        logger.info(f"Loading F positions from channel settings files: {'ON' if self.state['load_f_from_channel_file'] else 'OFF'}")

        self.ShutterComboBox.currentIndexChanged.connect(self.update_GUI_by_shutter_state)

        self.widget_to_state_parameter_assignment=(
            (self.FilterComboBox, 'filter',1),
            (self.FilterComboBox, 'filter',1),
            (self.ZoomComboBox, 'zoom',1),
            (self.ShutterComboBox, 'shutterconfig',1),
            (self.LaserComboBox, 'laser',1),
            (self.LaserIntensitySlider, 'intensity', 1),
            (self.LaserIntensitySpinBox, 'intensity', 1),
            (self.CameraExposureTimeSpinBox, 'camera_exposure_time',1000),
            #(self.CameraLineIntervalSpinBox,'camera_line_interval',1000000),
            (self.CameraTriggerDelaySpinBox,'camera_delay_%',1),
            (self.CameraTriggerPulseLengthSpinBox, 'camera_pulse_%',1),
            (self.SweeptimeSpinBox,'sweeptime',1000),
            (self.LeftLaserPulseDelaySpinBox,'laser_l_delay_%',1),
            (self.RightLaserPulseDelaySpinBox,'laser_r_delay_%',1),
            (self.LeftLaserPulseLengthSpinBox,'laser_l_pulse_%',1),
            (self.RightLaserPulseLengthSpinBox,'laser_r_pulse_%',1),
            (self.LeftLaserPulseMaxAmplitudeSpinBox,'laser_l_max_amplitude_%',1),
            (self.RightLaserPulseMaxAmplitudeSpinBox,'laser_r_max_amplitude_%',1),
            (self.GalvoFrequencySpinBox,'galvo_r_frequency',1),
            (self.GalvoFrequencySpinBox,'galvo_l_frequency',1),
            (self.LeftGalvoAmplitudeSpinBox,'galvo_l_amplitude',1),
            #(self.LeftGalvoAmplitudeSpinBox,'galvo_r_amplitude',1),
            (self.LeftGalvoPhaseSpinBox,'galvo_l_phase',1),
            (self.RightGalvoPhaseSpinBox,'galvo_r_phase',1),
            (self.LeftGalvoOffsetSpinBox, 'galvo_l_offset',1),
            (self.RightGalvoOffsetSpinBox, 'galvo_r_offset',1),
            (self.LeftETLOffsetSpinBox,'etl_l_offset',1),
            (self.RightETLOffsetSpinBox,'etl_r_offset',1),
            (self.LeftETLAmplitudeSpinBox,'etl_l_amplitude',1),
            (self.RightETLAmplitudeSpinBox,'etl_r_amplitude',1),
            (self.LeftETLDelaySpinBox,'etl_l_delay_%',1),
            (self.RightETLDelaySpinBox,'etl_r_delay_%',1),
            (self.LeftETLRampRisingSpinBox,'etl_l_ramp_rising_%',1),
            (self.RightETLRampRisingSpinBox, 'etl_r_ramp_rising_%',1),
            (self.LeftETLRampFallingSpinBox, 'etl_l_ramp_falling_%',1),
            (self.RightETLRampFallingSpinBox, 'etl_r_ramp_falling_%',1),
        )

        for widget, state_parameter, conversion_factor in self.widget_to_state_parameter_assignment:
            self.connect_widget_to_state_parameter(widget, state_parameter, conversion_factor)

        ''' Connecting the microscope controls '''

        ''' List for subsampling factors - comboboxes need a list of strings'''
        subsampling_list = [str(i) for i in self.cfg.camera_parameters['subsampling']]

        self.connect_combobox_to_state_parameter(self.FilterComboBox,self.cfg.filterdict.keys(),'filter')
        self.connect_combobox_to_state_parameter(self.ZoomComboBox,self.cfg.zoomdict.keys(),'zoom')
        self.connect_combobox_to_state_parameter(self.ShutterComboBox,self.cfg.shutteroptions,'shutterconfig')
        self.connect_combobox_to_state_parameter(self.LaserComboBox,self.cfg.laserdict.keys(),'laser')
        self.connect_combobox_to_state_parameter(self.LiveSubSamplingComboBox,subsampling_list,'camera_display_live_subsampling', int_conversion = True)
        self.connect_combobox_to_state_parameter(self.AcquisitionSubSamplingComboBox,subsampling_list,'camera_display_acquisition_subsampling', int_conversion = True)
        self.connect_combobox_to_state_parameter(self.BinningComboBox, self.cfg.binning_dict.keys(),'camera_binning')

        self.checkBoxScaleWZoom.stateChanged.connect(self.scale_galvo_amp_w_zoom)

        # The Remote Control and AI Assistant tabs; all their code is in their own modules.
        self.remote_control = RemoteControlGUI(self)
        self.ai_assistant = AiAssistantGUI(self)

        ''' Timelapse tab '''
        self.AsFastAsPossibleCheckBox.toggled.connect(self.toggle_timelapse_interval)
        self.toggle_timelapse_interval(self.AsFastAsPossibleCheckBox.isChecked())  # sync initial state set in the .ui file
        self.EnableTimelapseCheckBox.toggled.connect(self.RunTimelapseButton.setEnabled)
        self.RunTimelapseButton.clicked.connect(self.run_timelapse)

        # Refresh the estimated acquisition rate / timelapse duration label every 2 s.
        self.timelapse_estimate_timer = QTimer(self)
        self.timelapse_estimate_timer.timeout.connect(self.update_timelapse_estimate)
        self.timelapse_estimate_timer.start(2000)
        self.update_timelapse_estimate()

        self.LaserIntensitySlider.valueChanged.connect(self.set_laser_intensity)
        self.LaserIntensitySpinBox.valueChanged.connect(self.set_laser_intensity)
        self.LaserIntensitySlider.setValue(self.cfg.startup['intensity'])

    def _refresh_move_buttons(self, axis):
        '''Enable the buttons of an axis unless switched off in the config, waiting after a
        click (button_sleep_ms_xyzft), or pointing at a soft limit the axis is at.'''
        for button, button_axis, _direction, _spinbox in getattr(self, 'move_buttons', []):
            if button_axis == axis:
                button.setEnabled(axis not in self._move_axes_disabled and axis not in self._move_axes_waiting
                                  and button not in self._limit_blocked_buttons)

    def update_limit_cues(self):
        '''Soft-limit cue: amber position read-out within one step of a limit, and the move
        button that points at a limit greyed out once the axis is at it (physical coordinates).'''
        if not hasattr(self, 'move_buttons'):
            return
        try:
            guard = self.core.serial_worker.limit_guard
            physical = self.state['position_absolute']
        except (AttributeError, KeyError, TypeError):
            return
        indicators = {'x': self.X_Position_Indicator, 'y': self.Y_Position_Indicator, 'z': self.Z_Position_Indicator,
                      'f': self.Focus_Position_Indicator, 'theta': self.Rotation_Position_Indicator}
        steps = {axis: spinbox.value() for _b, axis, _d, spinbox in self.move_buttons}
        blocked = set()
        for axis, indicator in indicators.items():
            if axis not in guard.limits or f'{axis}_pos' not in physical:
                continue
            low, high = guard.limits[axis]
            position = physical[f'{axis}_pos']
            at_low, at_high, near = limit_status(position, low, high, steps.get(axis, 0), guard._guard(axis))
            for button, button_axis, direction, _spinbox in self.move_buttons:
                if button_axis == axis and ((direction > 0 and at_high) or (direction < 0 and at_low)):
                    blocked.add(button)
            if near != getattr(indicator, '_limit_near', None):
                indicator._limit_near = near
                indicator.setStyleSheet('QLineEdit { color: #ffb000; font-weight: bold; }' if near else '')
            unit = '°' if axis == 'theta' else ' µm'
            tip = (f'Soft limits {low:g} … {high:g}{unit} (physical); physical position {position:.1f}{unit}.'
                   + (' Within one step of a limit.' if near else ''))
            if indicator.toolTip() != tip:
                indicator.setToolTip(tip)
        if blocked != self._limit_blocked_buttons:
            changed = {axis for button, axis, _d, _s in self.move_buttons if button in blocked ^ self._limit_blocked_buttons}
            self._limit_blocked_buttons = blocked
            for axis in changed:
                self._refresh_move_buttons(axis)

    def enable_move_buttons(self, axis='x', state=True):
        '''Switch the move buttons of an axis on or off (config ui_options['enable_<axis>_buttons']).'''
        if axis not in ('x', 'y', 'z', 'f', 'theta'):
            raise ValueError(f'axis = {axis} is unknown.')
        if state:
            self._move_axes_disabled.discard(axis)
        else:
            self._move_axes_disabled.add(axis)
        if hasattr(self, 'move_buttons'):
            self._refresh_move_buttons(axis)
            return
        if axis == 'x':
            self.xPlusButton.setEnabled(state)
            self.xMinusButton.setEnabled(state)
        elif axis == 'y':
            self.yPlusButton.setEnabled(state)
            self.yMinusButton.setEnabled(state)
        elif axis == 'z':
            self.zPlusButton.setEnabled(state)
            self.zMinusButton.setEnabled(state)
        elif axis == 'f':
            self.focusPlusButton.setEnabled(state)
            self.focusMinusButton.setEnabled(state)
        elif axis == 'theta':
            self.rotPlusButton.setEnabled(state)
            self.rotMinusButton.setEnabled(state)
        else:
            raise ValueError(f'axis = {axis} is unknown.')

    @QtCore.pyqtSlot(dict)
    def move_relative(self, pos_dict):
        assert len(pos_dict) == 1, f"Position dictionary expects only one entry, got {pos_dict}"
        key, value = list(pos_dict.keys())[0], list(pos_dict.values())[0]
        #self.sig_move_relative.emit(pos_dict)
        # direct call to ensure execution in main thread during live mode and avoid conflicts with core thread (stage freezing);
        # clamp: a step that would cross a soft limit stops just inside it
        self.core.serial_worker.move_relative(pos_dict, clamp=True)
        if hasattr(self.cfg, 'ui_options') and ('button_sleep_ms_xyzft' in self.cfg.ui_options.keys()):
            axis = key[:-4]
            index = ['x', 'y', 'z', 'f', 'theta'].index(axis)
            sleep_ms = self.cfg.ui_options['button_sleep_ms_xyzft'][index]
            if sleep_ms > 0:
                self._move_axes_waiting.add(axis)
                self._refresh_move_buttons(axis)
                QtCore.QTimer().singleShot(sleep_ms, lambda: (self._move_axes_waiting.discard(axis),
                                                              self._refresh_move_buttons(axis)))
            else:
                pass

    @QtCore.pyqtSlot(int)
    def set_laser_intensity(self, value):
        self.sig_state_request.emit({'intensity': value})
        self.LaserIntensitySlider.setValue(value)
        self.LaserIntensitySpinBox.setValue(value)

    @QtCore.pyqtSlot()
    def scale_galvo_amp_w_zoom(self):
        self.state['galvo_amp_scale_w_zoom'] = self.checkBoxScaleWZoom.isChecked()

    @QtCore.pyqtSlot(bool)
    def toggle_timelapse_interval(self, checked):
        ''' Disables the Acquisition Interval spinboxes when 'As fast as possible' is checked '''
        self.TimelapseHoursSpinBox.setEnabled(not checked)
        self.TimelapseMinutesSpinBox.setEnabled(not checked)
        self.TimelapseSecondsSpinBox.setEnabled(not checked)

    @QtCore.pyqtSlot()
    def update_GUI_by_shutter_state(self):
        ''' Disables controls for the opposite ETL to avoid overriding parameters '''
        if self.ShutterComboBox.currentText() == 'Left':
            self.LeftETLOffsetSpinBox.setEnabled(True)
            self.LeftETLAmplitudeSpinBox.setEnabled(True)
            self.ZeroLeftETLButton.setEnabled(True)
            self.RightETLOffsetSpinBox.setEnabled(False)
            self.RightETLAmplitudeSpinBox.setEnabled(False)
            self.ZeroRightETLButton.setEnabled(False)
        elif self.ShutterComboBox.currentText() == 'Right':
            self.RightETLOffsetSpinBox.setEnabled(True)
            self.RightETLAmplitudeSpinBox.setEnabled(True)
            self.ZeroRightETLButton.setEnabled(True)
            self.LeftETLOffsetSpinBox.setEnabled(False)
            self.LeftETLAmplitudeSpinBox.setEnabled(False)
            self.ZeroLeftETLButton.setEnabled(False)
        else: # In case of "Both" (or if something completely different is in the config file)
            self.RightETLOffsetSpinBox.setEnabled(True)
            self.RightETLAmplitudeSpinBox.setEnabled(True)
            self.ZeroRightETLButton.setEnabled(True)
            self.LeftETLOffsetSpinBox.setEnabled(True)
            self.LeftETLAmplitudeSpinBox.setEnabled(True)
            self.ZeroLeftETLButton.setEnabled(True)

    def connect_widget_to_state_parameter(self, widget, state_parameter, conversion_factor):
        '''
        Helper method to (currently) connect spinboxes
        '''
        if isinstance(widget, (QtWidgets.QSpinBox, QtWidgets.QDoubleSpinBox)): 
            self.connect_spinbox_to_state_parameter(widget, state_parameter, conversion_factor)

    def connect_combobox_to_state_parameter(self, combobox, option_list, state_parameter, int_conversion = False):
        '''
        Helper method to connect and initialize a combobox from the config

        Args:
            combobox (QtWidgets.QComboBox): Combobox in the GUI to be connected
            option_list (list): List of selection options
            state_parameter (str): State parameter (has to exist in the config)
        '''
        combobox.addItems(option_list)
        if not int_conversion:
            self.sig_state_request.emit({state_parameter: self.cfg.startup[state_parameter]})  # force update of the state
            combobox.setCurrentText(self.cfg.startup[state_parameter])
            combobox.currentTextChanged.connect(lambda currentText: self.request_state_from_combobox(state_parameter, currentText))

        else:
            self.sig_state_request.emit({state_parameter: int(self.cfg.startup[state_parameter])})  # force update of the state
            combobox.setCurrentText(str(self.cfg.startup[state_parameter]))
            combobox.currentTextChanged.connect(lambda currentParameter: self.request_state_from_combobox(state_parameter, int(currentParameter)))

    def request_state_from_combobox(self, state_parameter, value):
        ''' A combo box change the operator or the joystick makes is a state request to Core. A change
        that only shows Core's state (update_gui_from_state) is not: sending it back made Core redo its
        own change (a second zoom change, with a second trip of the focus to the objective exchange
        position). Called directly, not queued, so that it still sees showing_state. A refresh queued
        behind the request shows the state after it, so no older refresh leaves the box wrong. '''
        if not self.showing_state:
            self.sig_state_request.emit({state_parameter: value})
            QtCore.QMetaObject.invokeMethod(self.core, 'sig_update_gui_from_state', QtCore.Qt.QueuedConnection)


    def connect_spinbox_to_state_parameter(self, spinbox, state_parameter, conversion_factor=1):
        '''
        Helper method to connect and initialize a spinbox from the config

        Args:
            spinbox (QtWidgets.QSpinBox or QtWidgets.QDoubleSpinbox): Spinbox in
                    the GUI to be connected
            state_parameter (str): State parameter (has to exist in the config)
            conversion_factor (float): Conversion factor. If the config is in
                                       seconds, the spinbox displays ms:
                                       conversion_factor = 1000. If the config is
                                       in seconds and the spinbox displays
                                       microseconds: conversion_factor = 1000000
        '''
        spinbox.valueChanged.connect(lambda new_value: self.spinbox_to_state_parameter(new_value, spinbox, state_parameter, conversion_factor))

    def spinbox_to_state_parameter(self, new_value, spinbox, state_parameter, conversion_factor):
        self.sig_state_request.emit({state_parameter : new_value/conversion_factor})
        self.slow_down_spinbox(spinbox)

    def slow_down_spinbox(self, spinbox):
        spinbox.setReadOnly(True)  # Disable the spinbox to allow state take change
        QTimer.singleShot(250, lambda: spinbox.setReadOnly(False))  # Re-enable after 250 ms to prevent looping between state->GUI and GUI->state updates

    @QtCore.pyqtSlot(str)
    def execute_script(self, script):
        self.sig_execute_script.emit(script)

    def update_widget_from_state(self, widget, state_parameter_string, conversion_factor):
        if isinstance(widget, QtWidgets.QComboBox):
            widget.setCurrentText(self.state[state_parameter_string])
        elif isinstance(widget, (QtWidgets.QSlider, QtWidgets.QSpinBox)):
            widget.setValue(int(self.state[state_parameter_string]*conversion_factor))
        elif isinstance(widget, (QtWidgets.QDoubleSpinBox)):
            widget.setValue(float(self.state[state_parameter_string]*conversion_factor))
    
    @QtCore.pyqtSlot()
    def update_gui_from_state(self):
        showing, self.showing_state = self.showing_state, True   # Core's own state: the combo boxes do not send it back to Core
        try:
            for widget, state_parameter, conversion_factor in self.widget_to_state_parameter_assignment:
                self.update_widget_from_state(widget, state_parameter, conversion_factor)
        finally:
            self.showing_state = showing
        self.acquisition_manager_window.set_selected_row(self.state['selected_row'])
        logger.debug('GUI updated from state')

    def run_snap(self):
        self.sig_state_request.emit({'state':'snap'})
        self.set_progressbars_to_busy()
        self.enable_mode_control_buttons(False)
        self.enable_stop_button(True)

    @QtCore.pyqtSlot()
    def save_snap_image(self):
        """Show a prefix dialog after snap, then save the image from the display queue."""
        if not self.core.frame_queue_display:
            return
        snap_folder = self.state['snap_folder']
        if not os.path.exists(snap_folder):
            QtWidgets.QMessageBox.critical(
                self, "Snap folder not found",
                f"Snap folder does not exist:\n{snap_folder}\n\nPlease choose a valid folder from the menu."
            )
            return
        image = self.core.frame_queue_display[0]
        prefix, ok = QtWidgets.QInputDialog.getText(
            self, 'Save snap image', 'File name prefix (leave empty to skip):',
            text=self._last_snap_prefix
        )
        if not ok:
            return
        self._last_snap_prefix = prefix
        self.core.image_writer.write_snap_image(image, prefix=prefix)
        
    def run_live(self):
        self.TimePointProgressBar.setValue(0)
        self.TimePointProgressBar.setFormat('%p%')
        self.sig_state_request.emit({'state':'live'})
        logger.debug('Thread name during live: '+ QtCore.QThread.currentThread().objectName())
        self.sig_poke_demo_thread.emit()
        self.set_progressbars_to_busy()
        self.enable_mode_control_buttons(False)
        self.enable_stop_button(True)

    def run_selected_acquisition_pressed(self):
        ''' The Run Selected Acquisition button: the operator is first asked whether to open the
        Volume Viewer. Only a press of the button asks, not a script or the remote control. '''
        if self.acquisition_manager_window.get_first_selected_row() is not None:
            mesoSPIM_VolumeViewer.offer_window(self)
        self.run_selected_acquisition()

    def run_acquisition_list_pressed(self):
        ''' The Run Acquisition List button: as run_selected_acquisition_pressed. A time lapse
        runs the list once per time point and does not ask. '''
        mesoSPIM_VolumeViewer.offer_window(self)
        self.run_acquisition_list()

    def run_selected_acquisition(self):
        row = self.acquisition_manager_window.get_first_selected_row()

        if row is None:
            self.display_warning('No row selected - stopping!')
        else:
            # print('selected row:', row)
            self.state['selected_row'] = row
            self.sig_state_request.emit({'state':'run_selected_acquisition'})
            self.enable_mode_control_buttons(False)
            self.enable_stop_button(True)
            self.enable_gui(False)
            ''' Disabled taskbar button progress display due to problems with Anaconda default
            if sys.platform == 'win32':
                self.win_taskbar_button.progress().setVisible(True)
            '''

    def run_acquisition_list(self):
        self.state['selected_row'] = -1
        self.sig_state_request.emit({'state':'run_acquisition_list'})
        self.enable_mode_control_buttons(False)
        self.enable_stop_button(True)
        self.enable_gui(False)
        ''' Disabled taskbar button progress display due to problems with Anaconda default
        if sys.platform == 'win32':
            self.win_taskbar_button.progress().setVisible(True)
        '''

    def get_timelapse_interval_sec(self):
        ''' Reads the acquisition interval from the Timelapse tab, in seconds.
        Returns 0 if "As fast as possible" is checked (no waiting between time points). '''
        if self.AsFastAsPossibleCheckBox.isChecked():
            return 0
        return (self.TimelapseHoursSpinBox.value() * 3600
                + self.TimelapseMinutesSpinBox.value() * 60
                + self.TimelapseSecondsSpinBox.value())

    def run_timelapse(self):
        ''' Starts a basic timelapse sequence (see scripts/timelapse.py) using the
        parameters set on the Timelapse tab. The acquisition list is run once per
        time point; time points are scheduled by mesoSPIM_Core.run_time_lapse(). '''
        tpoints = self.TimelapseTimepointsSpinBox.value()
        interval_sec = self.get_timelapse_interval_sec()
        self.timelapse_total_timepoints = tpoints
        self.timelapse_current_timepoint = 0
        self.timelapse_in_progress = True
        self.timelapse_start_time = time.time()
        self.TimePointProgressBar.setValue(0)
        self.TimePointProgressBar.setFormat(f'%p% (0/{tpoints})')
        self.RunTimelapseButton.setEnabled(False)
        self.sig_run_time_lapse.emit(tpoints, interval_sec)

    def update_timelapse_estimate(self):
        ''' Refreshes the Timelapse tab's estimated start-to-start interval and total
        timelapse duration. Called every 2 s by self.timelapse_estimate_timer.

        Uses the Acquisition Manager's predicted per-timepoint acquisition time
        (state['predicted_acq_list_time'], from update_acquisition_time_prediction()),
        which is itself based on state['current_framerate'] - seeded at startup from
        cfg.startup['average_frame_rate'] and refined from real measurements once
        acquisitions are running. '''
        total_time = self.state['predicted_acq_list_time']
        if not total_time or total_time <= 0:
            self.TimelapseEstimateLabel.setText(
                "Est. interval between START of acquisitions (hh:mm:ss): --:--:--\n"
                "Est. timelapse duration (hh:mm:ss): --:--:--"
            )
            return

        tpoints = self.TimelapseTimepointsSpinBox.value()
        interval_sec = self.get_timelapse_interval_sec()
        # Time between the start of one stack and the start of the next: with "As fast
        # as possible" interval_sec is 0, so this is just the stack's own duration.
        period_sec = total_time + interval_sec
        total_duration = tpoints * total_time + max(tpoints - 1, 0) * interval_sec

        self.TimelapseEstimateLabel.setText(
            f"Est. interval between START of acquisitions (hh:mm:ss): {convert_seconds_to_string(period_sec)}\n"
            f"Est. timelapse duration (hh:mm:ss): {convert_seconds_to_string(total_duration)}"
        )

    def stop_acquisition_and_timelapse(self):
        ''' Aborts the current acquisition and cancels any further timelapse time points. '''
        self.sig_state_request.emit({'state':'idle'})
        self.sig_stop_time_lapse.emit()

    @QtCore.pyqtSlot()
    def on_time_lapse_finished(self):
        ''' Re-enables the Run Timelapse button once a timelapse sequence has
        completed normally. The Time Point progress bar is left showing 100%. '''
        self.timelapse_in_progress = False
        self.timelapse_names.time_lapse_ended()
        self.RunTimelapseButton.setEnabled(self.EnableTimelapseCheckBox.isChecked())

    @QtCore.pyqtSlot()
    def on_time_lapse_cancelled(self):
        ''' Re-enables the Run Timelapse button and resets the Time Point progress
        bar to 0 once a timelapse sequence has been cancelled via the Stop button. '''
        self.timelapse_in_progress = False
        self.timelapse_names.time_lapse_ended()
        self.RunTimelapseButton.setEnabled(self.EnableTimelapseCheckBox.isChecked())
        self.TimePointProgressBar.setValue(0)
        self.TimePointProgressBar.setFormat('%p%')

    def run_lightsheet_alignment_mode(self):
        self.sig_state_request.emit({'state':'lightsheet_alignment_mode'})
        self.set_progressbars_to_busy()
        self.enable_mode_control_buttons(False)
        self.enable_stop_button(True)
        ''' Disabled taskbar button progress display due to problems with Anaconda default
        if sys.platform == 'win32':
            self.win_taskbar_button.progress().setVisible(False)
        '''
    
    def run_visual_mode(self):
        self.sig_state_request.emit({'state':'visual_mode'})
        self.set_progressbars_to_busy()
        self.enable_mode_control_buttons(False)
        self.enable_stop_button(True)
        ''' Disabled taskbar button progress display due to problems with Anaconda default
        if sys.platform == 'win32':
            self.win_taskbar_button.progress().setVisible(False)
        '''

    @QtCore.pyqtSlot(int)
    def run_timepoint(self, timepoint):
        self.acquisition_manager_window.append_time_index_to_filenames(timepoint)
        self.timelapse_names.time_point_started()
        total = getattr(self, 'timelapse_total_timepoints', 1)
        self.timelapse_current_timepoint = timepoint
        self.TimePointProgressBar.setValue(int((timepoint + 1) / total * 100))
        self.TimePointProgressBar.setFormat(f'%p% ({timepoint + 1}/{total})')
        self.run_acquisition_list()

    @QtCore.pyqtSlot(dict)
    def launch_optimizer(self, ini_dict=None):
        self.sig_move_relative.emit({'f_rel': 5})  # a hack to fix Galil stage coupling, between F and X/Y stages.
        time.sleep(0.1)
        self.sig_move_relative.emit({'f_rel': -5})  # a hack to fix Galil stage coupling, between F and X/Y stages.
        if not self.optimizer:
            self.optimizer = mesoSPIM_Optimizer(self)
            self.optimizer.set_parameters(ini_dict)
        else:
            self.optimizer.set_parameters(ini_dict)
            self.optimizer.show()

    @QtCore.pyqtSlot()
    def show_waveform_window(self):
        '''Waveforms tab: plot the current waveforms of one sweep (read-only).'''
        if not self.waveform_window:
            self.waveform_window = mesoSPIM_WaveformWindow(self)
        self.waveform_window.show()
        self.waveform_window.raise_()
        self.waveform_window.activateWindow()

    @QtCore.pyqtSlot()
    def launch_contrast_window(self):
        if not self.contrast_window:
            self.contrast_window = mesoSPIM_ContrastWindow(self)
            self.core.camera_worker.sig_camera_frame.connect(self.contrast_window.set_image)
        else:
            self.contrast_window.active = True
            self.contrast_window.show()

    @QtCore.pyqtSlot()
    def launch_processor_chain_window(self):
        if not self.processor_chain_window:
            self.processor_chain_window = ProcessorChainWindow(
                self, 
                processor_chain=self.core.camera_worker.processor_chain,
                config_filepath=self.processor_chain_config_path
            )
        else:
            self.processor_chain_window.refresh_from_chain()
        self.processor_chain_window.show()

    @QtCore.pyqtSlot()
    def launch_psf_analysis_window(self):
        """
        Launch the PSF (beads) analysis tool as a separate OS process (not an
        in-process window), so a long-running bead detection/fitting run can't
        block mesoSPIM_control's own GUI thread. Lets the user choose whether to
        preload the most recently completed acquisition's stack (re-read from
        disk by the child process, since acquisitions stream straight to disk
        and are never kept in RAM as a full 3D array), or browse for an
        arbitrary TIFF stack instead.
        """
        msg_box = QtWidgets.QMessageBox(self)
        msg_box.setWindowTitle("PSF (beads) analysis")
        msg_box.setText("Load the most recently acquired stack, or browse for a TIFF file yourself?")
        last_button = msg_box.addButton("Last acquired stack", QtWidgets.QMessageBox.AcceptRole)
        msg_box.addButton("Browse for TIFF file...", QtWidgets.QMessageBox.ActionRole)
        cancel_button = msg_box.addButton(QtWidgets.QMessageBox.Cancel)
        font = msg_box.font()
        font.setPointSize(12)
        msg_box.setFont(font)
        for button in msg_box.buttons():
            button.setFont(font)
        msg_box.exec_()
        clicked = msg_box.clickedButton()

        if clicked is None or clicked == cancel_button:
            return

        filename = None
        # Camera pixel pitch is fixed by hardware, independent of the acquisition's zoom setting.
        pixel_pitch_micron = self.cfg.camera_parameters['x_pixel_size_in_microns']
        mag, z_step_micron = None, None

        if clicked == last_button:
            # self.core.image_writer.acq/.path always reflect the acquisition it most
            # recently wrote, whether that came from "Run Acquisition List" or
            # "Run Selected Acquisition" - unlike self.state['selected_row'], which is
            # reset to 0 for single-acquisition runs and would point at the wrong row.
            acq = getattr(self.core.image_writer, 'acq', None)
            path = getattr(self.core.image_writer, 'path', None)
            if acq is None or path is None or not os.path.isfile(path):
                QtWidgets.QMessageBox.warning(self, "PSF analysis", "No completed acquisition found yet.")
                return
            mag = self._parse_zoom_magnification(acq['zoom'])
            z_step_micron = acq['z_step']
            filename = path
        else:
            # "Browse...": no file passed, the PSF window opens empty and the user
            # picks a file via its own File > Open TIF..., but still prefill mag from
            # the microscope's current live zoom setting.
            mag = self._parse_zoom_magnification(self.state['zoom'])

        self._launch_psf_analysis_subprocess(filename, mag, pixel_pitch_micron, z_step_micron)

    def _launch_psf_analysis_subprocess(self, filename, mag, pixel_pitch_micron, z_step_micron):
        """Start mesoSPIM/src/utils/psf_gui_qt.py as an independent process."""
        args = [filename] if filename else []
        args += self._system_parameter_args(mag, pixel_pitch_micron, z_step_micron)
        self._launch_utils_tool('psf_gui_qt.py', args, "PSF analysis")

    @QtCore.pyqtSlot()
    def launch_field_curvature_window(self):
        """
        Launch the field curvature / chromatic shift tool as a separate OS process, for
        the same reason as the PSF tool: the analysis streams through multi-GB stacks and
        must not block mesoSPIM_control's GUI thread. The window opens with an empty
        channel table (the user adds one stack per channel there), but with the system
        parameters prefilled from the current zoom and camera settings.
        """
        mag = self._parse_zoom_magnification(self.state['zoom'])
        pixel_pitch_micron = self.cfg.camera_parameters['x_pixel_size_in_microns']
        args = self._system_parameter_args(mag, pixel_pitch_micron, None)
        self._launch_utils_tool('field_curvature_gui_qt.py', args, "Field curvature analysis")

    def launch_tiff_to_omezarr_window(self):
        """Open the TIFF -> OME-Zarr converter (utils/tiff_to_omezarr.py) as a separate process,
        so a long conversion never blocks the GUI. Its file dialogs start in the acquisition folder."""
        args = ['--gui']
        try:
            folder = self.state['folder']
        except Exception:
            folder = None
        if folder and os.path.isdir(folder):
            args += ['--start-dir', folder]
        self._launch_utils_tool('tiff_to_omezarr.py', args, "TIFF to OME-Zarr")

    @staticmethod
    def _system_parameter_args(mag, pixel_pitch_micron, z_step_micron):
        """Command-line arguments shared by the utils GUI tools, skipping unknown values."""
        args = []
        if mag is not None:
            args += ['--mag', str(mag)]
        if pixel_pitch_micron is not None:
            args += ['--pixel-pitch', str(pixel_pitch_micron)]
        if z_step_micron is not None:
            args += ['--z-step', str(z_step_micron)]
        return args

    def _launch_utils_tool(self, script_name, args, title):
        """Start a mesoSPIM/src/utils/*.py GUI tool as an independent process."""
        script_path = os.path.join(os.path.dirname(__file__), 'utils', script_name)

        if not hasattr(self, '_utils_tool_processes'):
            self._utils_tool_processes = []
        try:
            proc = subprocess.Popen([sys.executable, script_path] + args)
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, title, f"Failed to launch {title} tool:\n{e}")
            return
        self._utils_tool_processes.append(proc)

    @QtCore.pyqtSlot(bool)
    def _offer_etl_autoadjust_at_startup(self, zoom_in_progress):
        """Once, after the initial zoom change: offer the automated ETL adjustment (startup['etl_autoadjust_prompt'])."""
        if zoom_in_progress:
            return
        self.core.sig_zoom_in_progress.disconnect(self._offer_etl_autoadjust_at_startup)
        self.etl_autoadjust.start(at_startup=True)

    @QtCore.pyqtSlot()
    def launch_beam_profile_window(self):
        """Start mesoSPIM/src/utils/beam_profile_gui_qt.py as an independent process, preloaded
        with the last snap (beam images are taken with the Snap button), or empty (browse or
        drag and drop a file there). Magnification comes from the snap's zoom or the current zoom."""
        msg_box = QtWidgets.QMessageBox(self)
        msg_box.setWindowTitle("Beam profile")
        msg_box.setText("Load the most recent snap (taken with the Snap button), or browse for a TIFF file yourself?")
        last_button = msg_box.addButton("Last snap", QtWidgets.QMessageBox.AcceptRole)
        msg_box.addButton("Browse for TIFF file...", QtWidgets.QMessageBox.ActionRole)
        cancel_button = msg_box.addButton(QtWidgets.QMessageBox.Cancel)
        msg_box.exec_()
        clicked = msg_box.clickedButton()
        if clicked is None or clicked == cancel_button:
            return

        filename, zoom = None, self.state['zoom']
        if clicked == last_button:
            path = getattr(self.core.image_writer, 'last_snap_path', None)
            if path is None or not os.path.isfile(path):
                QtWidgets.QMessageBox.warning(self, "Beam profile",
                                              "No snap taken in this session yet.\n"
                                              "Take one with the Snap button, or browse for a TIFF file.")
                return
            filename, zoom = path, self.core.image_writer.last_snap_zoom or zoom

        script_path = os.path.join(os.path.dirname(__file__), 'utils', 'beam_profile_gui_qt.py')
        cmd = [sys.executable, script_path,
               '--pixel-pitch', str(self.cfg.camera_parameters['x_pixel_size_in_microns']),
               '--mag', str(self._parse_zoom_magnification(zoom)),
               '--dir', str(self.state['snap_folder']),
               '--laser', str(self.state['laser'])]
        if filename:
            cmd.append(filename)
        try:
            subprocess.Popen(cmd)
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Beam profile", f"Failed to launch beam profile tool:\n{e}")

    @QtCore.pyqtSlot()
    def open_aslm_simulator(self):
        """Open the ASLM scan simulator (docs/source/_static/aslm_simulator.html) in a built-in Chromium window
        (PyQtWebEngine), so it never lands in an old system browser such as Internet Explorer.
        Falls back to the default browser if PyQtWebEngine is missing, and to the online docs copy
        when the local docs folder is not there."""
        path = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', '..', 'docs', 'source',
                                             '_static', 'aslm_simulator.html'))
        if os.path.isfile(path):
            url = QtCore.QUrl.fromLocalFile(path)
        else:
            url = QtCore.QUrl("https://mesospim.github.io/mesoSPIM-control/_static/aslm_simulator.html")
        try:
            from PyQt5.QtWebEngineWidgets import QWebEngineView
            from .utils.aslm_simulator_page import AslmSimulatorPage
        except ImportError as e:
            logger.warning(f"PyQtWebEngine not available ({e}), opening the ASLM simulator in the default browser")
        else:
            self.aslm_simulator_view = QWebEngineView()  # kept on self so it is not garbage-collected
            # "Load mesoSPIM config" also loads the config's include() file; the dialog opens in the config folder
            self.aslm_simulator_view.setPage(AslmSimulatorPage(os.path.dirname(os.path.abspath(self.cfg.__file__)),
                                                               self.aslm_simulator_view))
            self.aslm_simulator_view.setWindowTitle("ASLM scan simulator (beta)")
            self.aslm_simulator_view.load(url)
            self.aslm_simulator_view.resize(1400, 900)
            fit_window_to_screen(self.aslm_simulator_view)
            self.aslm_simulator_view.show()
            return
        if not QtGui.QDesktopServices.openUrl(url):
            QtWidgets.QMessageBox.warning(self, "ASLM scan simulator", f"Could not open:\n{url.toString()}")

    @staticmethod
    def _parse_zoom_magnification(zoom_string):
        """Extract the numeric magnification from a zoom label, e.g. '5x Mitutoyo' -> 5.0."""
        match = re.match(r'\s*([\d.]+)\s*[xX]', zoom_string)
        return float(match.group(1)) if match else 1.0

    def _load_processor_chain_config(self):
        """Load processor chain configuration from config file."""
        import os
        config_dir = os.path.dirname(self.cfg.__file__)
        self.processor_chain_config_path = os.path.join(config_dir, 'processor_chain.json')
        
        from mesoSPIM_ProcessorChain import ProcessorChain
        config = ProcessorChain.load_from_file(self.processor_chain_config_path)
        if config:
            self.core.camera_worker.processor_chain.set_config(config)
            logger.info(f"Loaded processor chain: {config}")

    def enable_stop_button(self, boolean):
        self.StopButton.setEnabled(boolean)
    
    def enable_gui(self, boolean):
        self.TabWidget.setEnabled(boolean)
        self.ControlGroupBox.setEnabled(boolean)
        self.sig_enable_gui.emit(boolean)

    def enable_mode_control_buttons(self, boolean):
        self.LiveButton.setEnabled(boolean)
        self.SnapButton.setEnabled(boolean)
        self.RunSelectedAcquisitionButton.setEnabled(boolean)
        self.RunAcquisitionListButton.setEnabled(boolean)
        self.VisualModeButton.setEnabled(boolean)
        self.LightsheetSwitchingModeButton.setEnabled(boolean)
        # Only re-enable Run Timelapse if 'Enable Timelapse' is still checked
        self.RunTimelapseButton.setEnabled(boolean and self.EnableTimelapseCheckBox.isChecked())

    def finished(self):
        self.timelapse_names.acquisition_finished()
        self.enable_stop_button(False)
        self.enable_mode_control_buttons(True)
        self.enable_gui(True)
        self.set_progressbars_to_standard()

    def set_progressbars_to_busy(self):
        '''If min and max of a progress bar are 0, it shows a "busy" indicator'''
        self.AcquisitionProgressBar.setMinimum(0)
        self.AcquisitionProgressBar.setMaximum(0)
        self.TotalProgressBar.setMinimum(0)
        self.TotalProgressBar.setMaximum(0)
        ''' Disabled taskbar button progress display due to problems with Anaconda default
        if sys.platform == 'win32':
            self.win_taskbar_button.progress().setVisible(False)
        '''
    
    def set_progressbars_to_standard(self):
        self.AcquisitionProgressBar.setMinimum(0)
        self.AcquisitionProgressBar.setMaximum(100)
        self.TotalProgressBar.setMinimum(0)
        self.TotalProgressBar.setMaximum(100)
        ''' Disabled taskbar button progress display due to problems with Anaconda default
        if sys.platform == 'win32':
            self.win_taskbar_button.progress().setValue(0)
            self.win_taskbar_button.progress().setVisible(False)
        '''

    def update_etl_increments(self):
        increment = self.ETLIncrementSpinBox.value()

        self.LeftETLOffsetSpinBox.setSingleStep(increment)
        self.RightETLOffsetSpinBox.setSingleStep(increment)
        self.LeftETLAmplitudeSpinBox.setSingleStep(increment)
        self.RightETLAmplitudeSpinBox.setSingleStep(increment)
   
    def zero_left_etl(self):
        ''' Zeros the amplitude of the left ETL for faster alignment '''
        if self.ZeroLeftETLButton.isChecked():
            self.ETL_L_amp_backup = self.LeftETLAmplitudeSpinBox.value()
            self.LeftETLAmplitudeSpinBox.setValue(0)
            self.LeftETLAmplitudeSpinBox.setEnabled(False)
            self.SaveETLParametersButton.setEnabled(False)
            self.ChooseETLcfgButton.setEnabled(False)
            if self.ShutterComboBox.currentText() == 'Both':
                self.RightETLOffsetSpinBox.setEnabled(False)
                self.RightETLAmplitudeSpinBox.setEnabled(False)
                self.ZeroRightETLButton.setEnabled(False)
        else:
            self.LeftETLAmplitudeSpinBox.setValue(self.ETL_L_amp_backup)
            self.LeftETLAmplitudeSpinBox.setEnabled(True)
            self.SaveETLParametersButton.setEnabled(True)
            self.ChooseETLcfgButton.setEnabled(True)
            if self.ShutterComboBox.currentText() == 'Both':
                self.RightETLOffsetSpinBox.setEnabled(True)
                self.RightETLAmplitudeSpinBox.setEnabled(True)
                self.ZeroRightETLButton.setEnabled(True)

    def zero_right_etl(self):
        ''' Zeros the amplitude of the right ETL for faster alignment '''
        if self.ZeroRightETLButton.isChecked():
            self.ETL_R_amp_backup = self.RightETLAmplitudeSpinBox.value()
            self.RightETLAmplitudeSpinBox.setValue(0)
            self.RightETLAmplitudeSpinBox.setEnabled(False)
            self.SaveETLParametersButton.setEnabled(False)
            self.ChooseETLcfgButton.setEnabled(False)
            if self.ShutterComboBox.currentText() == 'Both':
                self.LeftETLOffsetSpinBox.setEnabled(False)
                self.LeftETLAmplitudeSpinBox.setEnabled(False)
                self.ZeroLeftETLButton.setEnabled(False)
        else:
            self.RightETLAmplitudeSpinBox.setValue(self.ETL_R_amp_backup)
            self.RightETLAmplitudeSpinBox.setEnabled(True)
            self.SaveETLParametersButton.setEnabled(True)
            self.ChooseETLcfgButton.setEnabled(True)
            if self.ShutterComboBox.currentText() == 'Both':
                self.LeftETLOffsetSpinBox.setEnabled(True)
                self.LeftETLAmplitudeSpinBox.setEnabled(True)
                self.ZeroLeftETLButton.setEnabled(True)

    def set_laser_hold(self, checked):
        '''Other tab: hold the laser continuously on (no per-frame pulsing) while Live runs.
        Read by mesoSPIM_Core.live() every frame, so it also switches on/off during a running Live.'''
        self.state['laser_hold_on'] = bool(checked)
        if checked:
            self.LaserHoldButton.setText('Laser held ON in Live (click to release)')
            self.LaserHoldButton.setStyleSheet('QPushButton {background-color: #c0392b; color: white;}')
        else:
            self.LaserHoldButton.setText('⚠ Hold laser ON in Live')
            self.LaserHoldButton.setStyleSheet('')
        logger.info(f"Hold laser ON in Live: {bool(checked)}")

    def zero_galvo_amp(self):
        '''Set the amplitude of both galvos to zero, or back to where it was, depending on button state'''
        if self.freezeGalvoButton.isChecked():
            self.galvo_amp_backup = self.LeftGalvoAmplitudeSpinBox.value()
            self.state['galvo_l_amplitude'] = 0
            #self.state['galvo_r_amplitude'] = 0
            self.freezeGalvoButton.setText('Unfreeze galvos')
        else:
            self.state['galvo_l_amplitude'] = self.galvo_amp_backup
            #self.state['galvo_r_amplitude'] = self.galvo_amp_backup
            self.freezeGalvoButton.setText('⚠ Freeze galvos')
        self.sig_state_request.emit({'galvo_l_amplitude': self.state['galvo_l_amplitude']})
        self.update_gui_from_state()
        #self.sig_state_request.emit({'galvo_r_amplitude': self.state['galvo_r_amplitude']})

    def choose_etl_config(self):
        ''' File dialog for choosing the channel settings (former ETL config) file
        '''
        path , _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Open channel settings (ETL) file, specific for immersion medium and stationary cuvette size',
                                                         self.state['ETL_cfg_file'],  filter='CSV file (*.csv)')
        ''' To avoid crashes, only set the cfg file when a file has been selected:'''
        if path:
            self.state['ETL_cfg_file'] = path
            self.ETLconfigIndicator.setText(path)
            logger.info(f'Main Window: Chose channel settings file: {path}')
            self._channel_f_last_key = None  # a deliberately (re)loaded file asks again
            self.sig_state_request.emit({'ETL_cfg_file' : path})
        else:
            logger.debug(f'Choose channel settings file cancelled')

    def save_etl_config(self):
        ''' Save the current channel settings (ETL parameters and absolute F) of the current laser and zoom '''
        self.sig_save_etl_config.emit()

    @QtCore.pyqtSlot(bool)
    def set_load_f_from_channel_file(self, enabled):
        ''' GUI switch for using F positions from channel settings files (config: startup['load_f_from_channel_file']) '''
        self.state['load_f_from_channel_file'] = bool(enabled)
        self._channel_f_last_key = None  # ask again, even for the channel answered last
        logger.info(f"Loading F positions from channel settings files switched {'ON' if enabled else 'OFF'} in the GUI")

    @QtCore.pyqtSlot(dict)
    def offer_channel_f_position(self, proposal):
        ''' Ask the user to approve an F move to the position stored in the channel settings file.

        The Core only offers positions that passed its safety checks; it checks them again when the
        approval arrives. "No" is the default button. If a newer offer arrives while the dialog is
        open, the open one is discarded whatever the answer and the newer one is asked instead.

        An offer identical to the one on screen, or to the one answered last (same laser, zoom, file,
        stored F and current F), is not asked again: at startup, the zoom and the laser initialization
        each reload the channel settings and would otherwise ask the same question twice. Choosing a
        file or toggling the "Load F positions" checkbox forgets the last answer.
        '''
        key = channel_f_offer_key(proposal)
        if key in (getattr(self, '_channel_f_shown_key', None), getattr(self, '_channel_f_last_key', None)):
            logger.info(f"Channel settings: duplicate F offer for {proposal['laser']} / {proposal['zoom']} not asked again")
            return
        self._pending_channel_f = proposal
        if self._channel_f_dialog_open:
            return  # asked as soon as the open dialog closes
        self._channel_f_dialog_open = True
        try:
            while self._pending_channel_f is not None:
                p, self._pending_channel_f = self._pending_channel_f, None
                if not self.state['load_f_from_channel_file']:
                    logger.info('Channel settings: F offer dropped, F loading was switched off')
                    break
                self._channel_f_shown_key = channel_f_offer_key(p)
                delta = p['f_abs'] - p['f_current']
                text = (f"The channel settings file stores an F position for {p['laser']} / {p['zoom']}.\n\n"
                        f"Current F (absolute): {p['f_current']:.1f} um\n"
                        f"Stored F (absolute): {p['f_abs']:.1f} um\n"
                        f"Move: {delta:+.1f} um\n\n"
                        f"Move F to the stored position now?\n\n"
                        f"File: {p['file']}")
                box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Question, 'Move focus (F)?', text,
                                            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, self)
                box.setDefaultButton(QtWidgets.QMessageBox.No)
                answer = box.exec_()
                self._channel_f_shown_key, self._channel_f_last_key = None, channel_f_offer_key(p)
                if self._pending_channel_f is not None:
                    logger.info('Channel settings: F offer superseded by a newer one, answer discarded')
                    continue
                if answer == QtWidgets.QMessageBox.Yes:
                    logger.info(f"Channel settings: user approved F move to {p['f_abs']} um for {p['laser']} / {p['zoom']}")
                    self.sig_apply_channel_f_position.emit(p)
                else:
                    logger.info(f"Channel settings: user declined F move to {p['f_abs']} um for {p['laser']} / {p['zoom']}")
        finally:
            self._channel_f_dialog_open = False
            self._channel_f_shown_key = None

    def save_parameters_to_config(self):
        """Save current Waveforms-tab values and the display subsampling (Other tab) back into the startup dict of a config file.
        Opens a Save-As dialog pre-filled with the current config path.
        If the chosen file already exists the user is asked to confirm overwrite.
        """
        config_file = getattr(self.cfg, '__file__', None)
        if config_file is None:
            QtWidgets.QMessageBox.warning(self, 'Error',
                'Config file path is not available (module has no __file__ attribute).')
            return

        save_path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, 'Save parameters to config file', config_file,
            'Python config file (*.py)', options=QtWidgets.QFileDialog.DontConfirmOverwrite)
        if not save_path:
            return

        if os.path.exists(save_path):
            answer = QtWidgets.QMessageBox.question(
                self, 'Overwrite?',
                f'File already exists:\n{save_path}\n\nOverwrite it?',
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
            if answer != QtWidgets.QMessageBox.Yes:
                return

        params = {
            'sweeptime':                         self.state['sweeptime'],
            'camera_exposure_time':              self.state['camera_exposure_time'],
            'camera_delay_%':                    self.state['camera_delay_%'],
            'camera_pulse_%':                    self.state['camera_pulse_%'],
            'laser_l_delay_%':                   self.state['laser_l_delay_%'],
            'laser_r_delay_%':                   self.state['laser_r_delay_%'],
            'laser_l_pulse_%':                   self.state['laser_l_pulse_%'],
            'laser_r_pulse_%':                   self.state['laser_r_pulse_%'],
            'laser_l_max_amplitude_%':           self.state['laser_l_max_amplitude_%'],
            'laser_r_max_amplitude_%':           self.state['laser_r_max_amplitude_%'],
            'galvo_l_frequency':                 self.state['galvo_l_frequency'],
            'galvo_r_frequency':                 self.state['galvo_r_frequency'],
            'galvo_l_offset':                    self.state['galvo_l_offset'],
            'galvo_r_offset':                    self.state['galvo_r_offset'],
            'galvo_l_phase':                     self.state['galvo_l_phase'],
            'galvo_r_phase':                     self.state['galvo_r_phase'],
            'etl_l_delay_%':                     self.state['etl_l_delay_%'],
            'etl_r_delay_%':                     self.state['etl_r_delay_%'],
            'etl_l_ramp_rising_%':               self.state['etl_l_ramp_rising_%'],
            'etl_r_ramp_rising_%':               self.state['etl_r_ramp_rising_%'],
            'etl_l_ramp_falling_%':              self.state['etl_l_ramp_falling_%'],
            'etl_r_ramp_falling_%':              self.state['etl_r_ramp_falling_%'],
            'camera_binning':                    self.state['camera_binning'],
            'camera_display_live_subsampling':        self.state['camera_display_live_subsampling'],
            'camera_display_acquisition_subsampling': self.state['camera_display_acquisition_subsampling'],
        }

        with open(config_file, 'r', encoding='utf-8') as f:
            content = f.read()

        skipped_keys = []
        for key, value in params.items():
            # Match 'key' : value or "key" : value anywhere in the file;
            # stops before a comma, newline, or inline comment.
            pattern = r"(['\"]" + re.escape(key) + r"['\"]\s*:\s*)([^,\n#]+)"
            new_content, count = re.subn(pattern, r'\g<1>' + repr(value), content)
            if count > 0:
                content = new_content
            else:
                skipped_keys.append(key)

        if skipped_keys:
            # Format 2: these keys live in the hardware file, so append them as overrides.
            # The next save finds them with the regex above and substitutes in place.
            content += ('\n\nstartup.update({\n'
                        + ''.join(f'    {k!r}: {params[k]!r},\n' for k in skipped_keys)
                        + '})\n')

        with open(save_path, 'w', encoding='utf-8') as f:
            f.write(content)

        result_msg = f'Saved {len(params)} parameters to:\n{save_path}'
        if skipped_keys:
            result_msg += '\n\nAppended as startup.update() overrides:\n' + ', '.join(skipped_keys)
        logger.info(f'Saved parameters to config file: {save_path}')
        QtWidgets.QMessageBox.information(self, 'Saved', result_msg)

    def display_warning(self, string):
        warning = QtWidgets.QMessageBox.warning(None,'mesoSPIM Warning', string, QtWidgets.QMessageBox.Ok)

    def choose_snap_folder(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, 'Open csv File', self.state['snap_folder'])
        if path:
            self.state['snap_folder'] = path
            self.SnapFolderIndicator.setText(path)
            print('Chosen Snap Folder:', path)

    def cascade_all_windows(self):
        if hasattr(self.cfg, 'ui_options') and 'window_pos' in self.cfg.ui_options.keys():
            window_pos = self.cfg.ui_options['window_pos']
        else:
            window_pos = (100, 100)
        move_window_into_screen(self, window_pos[0], window_pos[1])
        move_window_into_screen(self.camera_window, window_pos[0] + 100, window_pos[1] + 100)
        move_window_into_screen(self.acquisition_manager_window, window_pos[0] + 200, window_pos[1] + 200)
        if self.webcam_window:
            move_window_into_screen(self.webcam_window, window_pos[0] + 300, window_pos[1] + 300)
