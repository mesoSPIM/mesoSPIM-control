'''
Core for the mesoSPIM project
'''
import os
import ctypes
import time
import platform
import io
import traceback
from collections import deque
import logging
logger = logging.getLogger(__name__)

'''PyQt5 Imports'''
from PyQt5 import QtWidgets, QtCore, QtGui

'''National Instruments Imports'''
# import nidaqmx
# from nidaqmx.constants import AcquisitionType, TaskMode
# from nidaqmx.constants import LineGrouping, DigitalWidthUnits
# from nidaqmx.types import CtrTime

''' Import mesoSPIM modules '''

from .devices.shutters.Demo_Shutter import Demo_Shutter
from .devices.shutters.NI_Shutter import NI_Shutter

from .mesoSPIM_Camera import mesoSPIM_Camera

from .devices.lasers.Demo_LaserEnabler import Demo_LaserEnabler
from .devices.lasers.mesoSPIM_LaserEnabler import mesoSPIM_LaserEnabler
from .utils.stage_limits import limits_from_cfg, acquisition_limit_violations, format_violations
from .utils.ni_daqmx import require_nidaqmx
from .utils.config_loader import is_demo

from .mesoSPIM_Serial import mesoSPIM_Serial
from .mesoSPIM_WaveFormGenerator import mesoSPIM_WaveFormGenerator, mesoSPIM_DemoWaveFormGenerator
from .mesoSPIM_ImageWriter import mesoSPIM_ImageWriter

from .utils.acquisitions import AcquisitionList, Acquisition
from .utils.utility_functions import convert_seconds_to_string, format_data_size, write_line, replace_with_underscores, log_cpu_core
from .utils.channel_settings import evaluate_f_target, F_DISABLED, F_IN_PLACE, F_OFFER

# Microscope states in which an F position from a channel settings file may be offered to the user and,
# after explicit approval, moved to. Never during acquisitions, previews, scripts or tiling.
CHANNEL_F_INTERACTIVE_STATES = ('idle', 'live', 'visual_mode', 'lightsheet_alignment_mode')
# If F changed by more than this (um) between the offer and the approval, the approval is not used.
CHANNEL_F_APPROVAL_DRIFT_UM = 10.0


class mesoSPIM_Core(QtCore.QObject):
    '''This class is the pacemaker of a mesoSPIM'''

    sig_finished = QtCore.pyqtSignal()
    sig_update_gui_from_state = QtCore.pyqtSignal()
    sig_update_gui_from_shutter_state = QtCore.pyqtSignal() # dirty hack to update the shutter state in the GUI
    # These signals have slots in both mesoSPIM_Serial and mesoSPIM_WaveFormGenerator classes. Potentially dangerous.
    sig_state_request = QtCore.pyqtSignal(dict)
    sig_state_request_and_wait_until_done = QtCore.pyqtSignal(dict)
    sig_stop_aquisition = QtCore.pyqtSignal() # STOP signal to both Camera and ImageWriter threads
    sig_position = QtCore.pyqtSignal(dict)
    sig_status_message = QtCore.pyqtSignal(str)
    sig_warning = QtCore.pyqtSignal(str)
    sig_zoom_in_progress = QtCore.pyqtSignal(bool)  # True while the zoom change runs
    sig_progress = QtCore.pyqtSignal(dict)
    sig_run_timepoint = QtCore.pyqtSignal(int)
    sig_time_lapse_finished = QtCore.pyqtSignal()    # emitted when all time points completed normally
    sig_time_lapse_cancelled = QtCore.pyqtSignal()   # emitted when stop_time_lapse() cancels a running time lapse

    ''' Camera-related signals '''
    sig_prepare_image_series = QtCore.pyqtSignal(Acquisition, AcquisitionList)
    sig_add_images_to_image_series = QtCore.pyqtSignal(Acquisition, AcquisitionList)
    # sig_add_images_to_image_series_and_wait_until_done = QtCore.pyqtSignal(Acquisition, AcquisitionList)
    sig_end_image_series = QtCore.pyqtSignal(Acquisition, AcquisitionList)
    sig_write_metadata = QtCore.pyqtSignal(Acquisition, AcquisitionList)
    sig_prepare_live = QtCore.pyqtSignal()
    sig_get_live_image = QtCore.pyqtSignal()
    sig_get_snap_image = QtCore.pyqtSignal(bool)
    sig_end_live = QtCore.pyqtSignal()

    ''' Movement-related signals: '''
    sig_move_relative = QtCore.pyqtSignal(dict)
    sig_move_relative_and_wait_until_done = QtCore.pyqtSignal(dict)
    sig_move_absolute = QtCore.pyqtSignal(dict)
    #sig_move_absolute_and_wait_until_done = QtCore.pyqtSignal(dict)
    sig_zero_axes = QtCore.pyqtSignal(list)
    sig_unzero_axes = QtCore.pyqtSignal(list)
    sig_stop_movement = QtCore.pyqtSignal()
    sig_load_sample = QtCore.pyqtSignal()
    sig_unload_sample = QtCore.pyqtSignal()
    sig_center_sample = QtCore.pyqtSignal()

    sig_polling_stage_position_start, sig_polling_stage_position_stop = QtCore.pyqtSignal(), QtCore.pyqtSignal()

    ''' ETL-related signals '''
    sig_save_etl_config = QtCore.pyqtSignal()
    # Channel settings F position that passed the safety checks -> MainWindow.offer_channel_f_position (asks the user)
    sig_offer_channel_f_position = QtCore.pyqtSignal(dict)
    # Automated ETL adjustment (utils/etl_autoadjust.py): progress text, and the result dict at the end
    sig_etl_autoadjust_progress = QtCore.pyqtSignal(str)
    sig_etl_autoadjust_status = QtCore.pyqtSignal(float, float)   # fraction done, seconds left (estimate)
    sig_etl_autoadjust_done = QtCore.pyqtSignal(object)

    sig_remote_control_started = QtCore.pyqtSignal(bool, str)  # Remote Control tab: a transport started (ok, message)

    def __init__(self, config, parent):
        super().__init__()

        ''' Assign the parent class to a instance variable for callbacks '''
        self.parent = parent # mesoSPIM_MainWindow class
        self.package_directory = self.parent.package_directory
        self.cfg = self.parent.cfg

        self.state = self.parent.state # mesoSPIM_StateSingleton class
        self.state['state'] = 'init'

        ''' If the config file asks for NI hardware, fail here rather than half-way through
        device setup, when the camera and image writer threads are already running. The NI
        device classes guard themselves as well, this is only about failing before side effects. '''
        ni_selected = [key for key in ('waveformgeneration', 'shutter', 'laser')
                       if getattr(self.cfg, key, None) in ('NI', 'cDAQ')]
        if ni_selected:
            require_nidaqmx(f"NI hardware selected in the config file ({', '.join(ni_selected)})")

        self.frame_queue = deque([])
        self.frame_queue_display = deque([], maxlen=1)
        # The last dict send_progress() emitted, for clients that poll instead of listening
        # to sig_progress (remote control get_progress). None until an acquisition list reports.
        self.last_progress = None    

        # Remote Control and AI Assistant: the session they share, and the one controller holding it.
        self._remote_session = {"operation": None, "counter": 0}
        self._remote_control = None
        self._assistant_acceptor = None

        ''' The signal-slot switchboard '''
        # Note the name duplication (shadowing)!!
        # parent.sig_state_request -> self.state_request_handler
        # self.sig_state_request -> self.waveformer.state_request_handler
        self.sig_run_timepoint.connect(self.parent.run_timepoint, type=QtCore.Qt.QueuedConnection)
        self.sig_time_lapse_finished.connect(self.parent.on_time_lapse_finished, type=QtCore.Qt.QueuedConnection)
        self.sig_time_lapse_cancelled.connect(self.parent.on_time_lapse_cancelled, type=QtCore.Qt.QueuedConnection)
        self.sig_finished.connect(self._on_acquisition_finished_during_time_lapse, type=QtCore.Qt.QueuedConnection)
        self.parent.sig_run_time_lapse.connect(self.run_time_lapse, type=QtCore.Qt.QueuedConnection)
        self.parent.sig_stop_time_lapse.connect(self.stop_time_lapse, type=QtCore.Qt.QueuedConnection)
        self.parent.sig_state_request.connect(self.state_request_handler, type=QtCore.Qt.QueuedConnection)
        self.parent.sig_execute_script.connect(self.execute_script, type=QtCore.Qt.QueuedConnection)
        self.parent.sig_move_relative.connect(self.move_relative, type=QtCore.Qt.QueuedConnection)
        #self.parent.sig_move_absolute.connect(self.move_absolute, type=QtCore.Qt.QueuedConnection)
        self.parent.sig_zero_axes.connect(self.zero_axes, type=QtCore.Qt.QueuedConnection)
        self.parent.sig_unzero_axes.connect(self.unzero_axes, type=QtCore.Qt.QueuedConnection)
        self.parent.sig_stop_movement.connect(self.stop_movement, type=QtCore.Qt.QueuedConnection)
        self.parent.sig_load_sample.connect(self.sig_load_sample.emit, type=QtCore.Qt.QueuedConnection)
        self.parent.sig_unload_sample.connect(self.sig_unload_sample.emit, type=QtCore.Qt.QueuedConnection)
        self.parent.sig_center_sample.connect(self.sig_center_sample.emit, type=QtCore.Qt.QueuedConnection)
        self.parent.sig_save_etl_config.connect(self.sig_save_etl_config.emit, type=QtCore.Qt.QueuedConnection)
        self.sig_update_gui_from_shutter_state.connect(self.parent.update_GUI_by_shutter_state, type=QtCore.Qt.QueuedConnection)

        self.camera_thread = QtCore.QThread()
        self.camera_worker = mesoSPIM_Camera(parent=self, frame_queue=self.frame_queue, frame_queue_display=self.frame_queue_display)
        self.camera_worker.moveToThread(self.camera_thread)
        self.camera_worker.sig_update_gui_from_state.connect(self.sig_update_gui_from_state.emit)
        self.camera_worker.sig_status_message.connect(self.send_status_message_to_gui)
        self.camera_worker.sig_camera_frame.connect(self.parent.camera_window.update_image_from_deque)
        # Use QueuedConnection instead of BlockingQueuedConnection to avoid blocking the Core
        # thread while Camera/ImageWriter finish cleanup. The Core polls for completion via
        # _wait_for_end_image_series() which keeps processEvents() alive.
        self.sig_end_image_series.connect(self.camera_worker.end_image_series, type=QtCore.Qt.QueuedConnection)
        self.sig_stop_aquisition.connect(self.camera_worker.stop, type=QtCore.Qt.QueuedConnection)
        self.camera_worker.sig_end_image_series_done.connect(self._on_camera_end_image_series_done, type=QtCore.Qt.QueuedConnection)

        self.image_writer_thread = QtCore.QThread()
        self.image_writer = mesoSPIM_ImageWriter(self, self.frame_queue)
        self.image_writer.moveToThread(self.image_writer_thread)
        self.sig_write_metadata.connect(self.image_writer.write_metadata, type=QtCore.Qt.BlockingQueuedConnection)
        self.sig_stop_aquisition.connect(self.image_writer.abort_writing, type=QtCore.Qt.QueuedConnection)
        self.image_writer.sig_end_acquisition_done.connect(self._on_writer_end_acquisition_done, type=QtCore.Qt.QueuedConnection)

        self.camera_worker.sig_write_images.connect(self.image_writer.write_images, type=QtCore.Qt.QueuedConnection)
        # end_acquisition must be triggered by the Camera thread, NOT by the Core thread. Qt only
        # guarantees the delivery order of queued signals emitted by the *same* sender thread, so a
        # Core-thread emit could overtake the sig_write_images of the last plane and close the file
        # before that frame was written (frame then leaked into the next acquisition's file).
        self.camera_worker.sig_end_acquisition.connect(self.image_writer.end_acquisition, type=QtCore.Qt.QueuedConnection)

        #self.serial_thread = QtCore.QThread() # The serial_worker remains in the Core thread, not separate thread for serial_worker
        self.serial_worker = mesoSPIM_Serial(self)
        # self.serial_worker.moveToThread(self.serial_thread) #legacy
        # If the stage (including the timer) is not manually moved to the serial thread, it will execute within the mesoSPIM_Core event loop - Fabian
        #self.serial_worker.stage.moveToThread(self.serial_thread)
        #self.serial_worker.stage.pos_timer.moveToThread(self.serial_thread)

        self.serial_worker.sig_position.connect(self.sig_position.emit)
        self.serial_worker.sig_status_message.connect(self.send_status_message_to_gui)
        #self.serial_worker.sig_pause.connect(self.pause)
        self.sig_polling_stage_position_start.connect(self.serial_worker.stage.pos_timer.start)
        self.sig_polling_stage_position_stop.connect(self.serial_worker.stage.pos_timer.stop)
        self.sig_move_absolute.connect(self.serial_worker.move_absolute)
        self.serial_worker.sig_move_refused.connect(self.handle_move_refused)
        self.sig_move_relative.connect(self.serial_worker.move_relative)
        self.sig_move_relative_and_wait_until_done.connect(lambda sdict: self.serial_worker.move_relative(sdict, wait_until_done=True))
        self.sig_state_request.connect(self.serial_worker.state_request_handler)
        self.sig_state_request_and_wait_until_done.connect(lambda sdict: self.serial_worker.state_request_handler(sdict, wait_until_done=True))
        #self.sig_move_absolute_and_wait_until_done.connect(lambda sdict: self.serial_worker.move_absolute(sdict, wait_until_done=True))

        ''' Start the threads '''
        self.camera_thread.start(QtCore.QThread.HighPriority)
        self.image_writer_thread.start(QtCore.QThread.HighPriority)
        # The serial_worker remains in the Core thread, not separate thread for serial_worker
        #self.serial_thread.start() # legacy

        ''' Setting waveform generation up '''
        if self.cfg.waveformgeneration in ('NI', 'cDAQ'):
            self.waveformer = mesoSPIM_WaveFormGenerator(self)
        elif is_demo(self.cfg.waveformgeneration):
            self.waveformer = mesoSPIM_DemoWaveFormGenerator(self)

        self.waveformer.sig_update_gui_from_state.connect(self.sig_update_gui_from_state.emit)
        self.waveformer.sig_channel_f_position.connect(self.handle_channel_f_position)
        # Signals from Core
        self.sig_state_request.connect(self.waveformer.state_request_handler)
        self.sig_state_request_and_wait_until_done.connect(self.waveformer.state_request_handler)
        ''' If this line is activated while the waveformer and the core live in the same thread, a deadlock results '''
        #self.sig_state_request_and_wait_until_done.connect(self.waveformer.state_request_handler, type=3)

        ''' Setting the shutters up '''
        left_shutter_line = self.cfg.shutterdict['shutter_left']
        right_shutter_line = self.cfg.shutterdict['shutter_right']

        if self.cfg.shutter in ('NI','cDAQ'):
            self.shutter_left = NI_Shutter(left_shutter_line) if left_shutter_line is not None else Demo_Shutter(left_shutter_line)
            self.shutter_right = NI_Shutter(right_shutter_line) if right_shutter_line is not None else Demo_Shutter(right_shutter_line)
        elif is_demo(self.cfg.shutter):
            self.shutter_left = Demo_Shutter(left_shutter_line)
            self.shutter_right = Demo_Shutter(right_shutter_line)

        self.shutter_left.close()
        self.shutter_right.close()
        self.shutterswitch = self.cfg.shutterswitch if hasattr(self.cfg, 'shutterswitch') else False # backward compatibility with older config files
        self.state['shutterstate'] = False
        self.state['max_laser_voltage'] = self.cfg.startup['max_laser_voltage']

        ''' Setting the laser enabler up '''
        if self.cfg.laser in ('NI', 'cDAQ'):
            self.laserenabler = mesoSPIM_LaserEnabler(self.cfg.laserdict)
        elif is_demo(self.cfg.laser):
            self.laserenabler = Demo_LaserEnabler(self.cfg.laserdict)

        self.state['current_framerate'] = self.cfg.startup['average_frame_rate']
        self.state['snap_folder'] = self.cfg.startup['snap_folder']
        self.state['camera_display_live_subsampling'] = self.cfg.startup['camera_display_live_subsampling']
        self.state['camera_display_acquisition_subsampling'] = self.cfg.startup['camera_display_acquisition_subsampling']
        self.state['samplerate'] = self.cfg.startup['samplerate']

        self.start_time = 0
        self.stopflag = False
        #self.pauseflag = False

        if 'asi' in self.cfg.stage_parameters['stage_type'].lower() or self.cfg.stage_parameters['stage_type'].lower() == 'mixed': # TTL option for ASI stages
            assert hasattr(self.cfg,  'asi_parameters'), "Config file for ASI Stages must contain 'asi_parameters' dict."
            self.TTL_mode_enabled_in_cfg = self.read_config_parameter('ttl_motion_enabled', self.cfg.asi_parameters)
        else: # Default all other stages to TTL False
            self.TTL_mode_enabled_in_cfg = False

        # Continuous-regeneration waveform mode, selected by
        # cfg.acquisition_hardware['waveform_mode'] == 'continuous'. The whole stack is
        # launched by one master trigger, so the stage must step on hardware TTL:
        # requires ASI TTL stepping, otherwise falls back to the default 'stepped' mode.
        self.continuous_acq_mode = False
        if self.cfg.acquisition_hardware.get('waveform_mode', 'stepped') == 'continuous':
            if self.TTL_mode_enabled_in_cfg is True:
                self.continuous_acq_mode = True
                logger.info("Waveform mode: CONTINUOUS regeneration (one hardware launch per stack).")
            else:
                logger.warning("waveform_mode='continuous' requires ASI TTL stepping "
                               "(asi_parameters['ttl_motion_enabled']=True). Falling back to 'stepped'.")

        self.metadata_file = None
        # self.acquisition_list_rotation_position = {}
        self.state['state'] = 'idle'
        self.time_counter = 0
        self.timelapse_active = False
        self.timelapse_table_saved = False
        self.timelapse_waiting_for_finish = False
        self.timelapse_tpoints = 0
        self.timelapse_interval_sec = 0

        # Flags for non-blocking end-of-image-series synchronisation.
        # Set to True when the corresponding "done" signal is received.
        self._camera_end_done = False
        self._writer_end_done = False

    def __del__(self):
        '''Cleans the threads up after deletion, waits until the threads
        have truly finished their life.

        Make sure to keep this up to date with the number of threads
        '''
        try:
            self.camera_thread.quit()
            self.camera_thread.wait()
            self.image_writer_thread.quit()
            self.image_writer_thread.wait()
        except:
            pass

    @QtCore.pyqtSlot()
    def _on_camera_end_image_series_done(self):
        """Callback: Camera has finished end_image_series cleanup."""
        self._camera_end_done = True

    @QtCore.pyqtSlot()
    def _on_writer_end_acquisition_done(self):
        """Callback: ImageWriter has finished end_acquisition cleanup."""
        self._writer_end_done = True

    def _wait_for_end_image_series(self, timeout_s=30.0, give_up_s=None):
        """Poll the event loop until Camera and ImageWriter both signal completion.

        This replaces the old BlockingQueuedConnection on sig_end_image_series.
        The Core thread stays responsive (processEvents is called in the loop)
        so that stop signals and GUI updates are still delivered.

        Args:
            timeout_s (float): Number of seconds to wait before printing a warning
            give_up_s (float | None): Stop waiting after this many seconds (None: wait forever)
        """
        total_time_elapsed = 0
        start_time = time.time()
        deadline = time.time() + timeout_s
        while not (self._camera_end_done and self._writer_end_done):
            if give_up_s is not None and time.time() - start_time > give_up_s:
                raise TimeoutError(f'camera_done={self._camera_end_done}, writer_done={self._writer_end_done} '
                                   f'after {give_up_s:.0f} s')
            QtWidgets.QApplication.processEvents(QtCore.QEventLoop.AllEvents, 50)

            if time.time() > deadline:
                total_time_elapsed = round(time.time() - start_time, 2)
                logger.warning(
                    '_wait_for_end_image_series %.1f s warning'
                    '(camera_done=%s, writer_done=%s)',
                    total_time_elapsed, self._camera_end_done, self._writer_end_done)

                # Do NOT continue to the next acquisition while writer is busy.
                # Reset the warning timer and continue waiting.
                deadline = time.time() + timeout_s

            time.sleep(0.01)

    @QtCore.pyqtSlot(dict)
    def state_request_handler(self, dict):
        _dispatch = {
            'filter':               self.set_filter,
            'zoom':                 self.set_zoom,
            'laser':                self.set_laser,
            'intensity':            self.set_intensity,
            'shutterconfig':        self.set_shutterconfig,
            'state':                self.set_state,
            'camera_exposure_time': self.set_camera_exposure_time,
            'camera_line_interval': self.set_camera_line_interval,
        }
        for key, value in zip(dict.keys(),dict.values()):
            logger.info(f'State request: Key: {key}, Value: {value}')
            if key in _dispatch:
                _dispatch[key](value)

            elif key in ('samplerate',
                       'sweeptime',
                       'ETL_cfg_file',
                       'etl_l_delay_%',
                       'etl_l_ramp_rising_%',
                       'etl_l_ramp_falling_%',
                       'etl_l_amplitude',
                       'etl_l_offset',
                       'etl_r_delay_%',
                       'etl_r_ramp_rising_%',
                       'etl_r_ramp_falling_%',
                       'etl_r_amplitude',
                       'etl_r_offset',
                       'galvo_l_frequency',
                       'galvo_l_amplitude',
                       'galvo_l_offset',
                       'galvo_l_duty_cycle',
                       'galvo_l_phase',
                       'galvo_r_frequency',
                       #'galvo_r_amplitude',
                       'galvo_r_offset',
                       'galvo_r_duty_cycle',
                       'galvo_r_phase',
                       'laser_l_delay_%',
                       'laser_l_pulse_%',
                       'laser_l_max_amplitude',
                       'laser_r_delay_%',
                       'laser_r_pulse_%',
                       'laser_r_max_amplitude',
                       'camera_delay_%',
                       'camera_pulse_%',
                       'camera_display_live_subsampling',
                       'camera_display_acquisition_subsampling',
                       'camera_binning',
                       'galvo_amp_scale_w_zoom',
                       ):
                self.sig_state_request.emit({key : value})

    def set_state(self, state):
        """Dispatch a high-level state string to the appropriate acquisition method.

        Accepted values and their effect:

        * ``'live'`` — start continuous live preview.
        * ``'snap'`` — acquire and save a single snap image.
        * ``'run_selected_acquisition'`` — run the row currently selected in the
          Acquisition Manager table.
        * ``'run_acquisition_list'`` — run every acquisition in the list.
        * ``'preview_acquisition_with_z_update'`` / ``'preview_acquisition_without_z_update'``
          — drive stages to the start/end of an acquisition without recording.
        * ``'idle'`` — stop all ongoing activities.
        * ``'lightsheet_alignment_mode'`` / ``'visual_mode'`` — special live modes.

        Args:
            state (str): One of the state strings listed above.
        """
        if state == 'live':
            self.state['state'] = 'live'
            self.sig_state_request.emit({'state':'live'})
            logger.debug('Thread name during live: '+ QtCore.QThread.currentThread().objectName())
            self.live()

        if state == 'snap':
            self.state['state']='snap'
            self.sig_state_request.emit({'state':'snap'})
            self.snap()

        elif state == 'run_selected_acquisition':
            self.state['state']= 'run_selected_acquisition'
            self.sig_state_request.emit({'state':'run_selected_acquisition'})
            self.start(row = self.state['selected_row'])

        elif state == 'run_acquisition_list':
            self.state['state'] = 'run_acquisition_list'
            self.sig_state_request.emit({'state':'run_acquisition_list'})
            self.start(row = None)

        elif state == 'preview_acquisition_with_z_update':
            self.state['state'] = 'preview_acquisition'
            self.preview_acquisition(z_update=True)

        elif state == 'preview_acquisition_without_z_update':
            self.state['state'] = 'preview_acquisition'
            self.preview_acquisition(z_update=False)

        elif state == 'idle':
            self.sig_state_request.emit({'state':'idle'})
            self.stop()

        elif state == 'lightsheet_alignment_mode':
            self.state['state'] = 'lightsheet_alignment_mode'
            self.sig_state_request.emit({'state':'live'})
            self.lightsheet_alignment_mode()

        elif state == 'visual_mode':
            self.state['state'] = 'visual_mode'
            self.sig_state_request.emit({'state':'live'})
            self.visual_mode()

    def stop(self):
        """Abort any ongoing acquisition, reset state to ``'idle'``, and clear the frame queue.

        Note: sig_finished is NOT emitted here.  Each acquisition/live loop is
        responsible for emitting sig_finished on its own exit path, *after* all
        cleanup (including the non-blocking wait on sig_end_image_series) has
        completed.  Emitting sig_finished here would re-enable the GUI while
        the Core is still busy with cleanup, leading to apparent lockups.
        """
        self.stopflag = True # This stopflag is a bit risky, needs to be updated to a more robust solution
        if self.state['state'] in ('run_selected_acquisition', 'run_acquisition_list'):
            # The writers still save what was acquired, which can take some seconds for a large stack.
            self.sig_status_message.emit('Stopped: saving what was acquired so far...')
        self.sig_stop_aquisition.emit() # send STOP signal to both Camera and ImageWriter threads
        if self.TTL_mode_enabled_in_cfg is True:
            self.sig_state_request.emit({'ttl_movement_enabled_during_acq': False})
        self.sig_polling_stage_position_start.emit()
        self.state['state'] = 'idle'
        self.sig_update_gui_from_state.emit()
        self.frame_queue.clear() # clear the frame queue


#    @QtCore.pyqtSlot(bool)
#    def pause(self, boolean):
#        self.pauseflag = boolean

    def send_progress(self,
                      cur_acq,
                      tot_acqs,
                      cur_image,
                      images_in_acq,
                      total_image_count,
                      image_counter,
                      time_passed_string,
                      remaining_time_string):

        dict = {'current_acq':cur_acq,
                'total_acqs' :tot_acqs,
                'current_image_in_acq':cur_image,
                'images_in_acq': images_in_acq,
                'total_image_count':total_image_count,
                'image_counter':image_counter,
                'time_passed_string': time_passed_string,
                'remaining_time_string': remaining_time_string,
        }
        self.last_progress = dict
        self.sig_progress.emit(dict)

    def _channel_f_check(self, f_target):
        """evaluate_f_target() against the current physical F, the F-loading switch and the stage F limits."""
        enabled = bool(self.state['load_f_from_channel_file'])
        f_current = self.state['position_absolute']['f_pos']
        stage_parameters = getattr(self.cfg, 'stage_parameters', {})
        f_limits = None
        if 'f_min' in stage_parameters and 'f_max' in stage_parameters:
            f_limits = (stage_parameters['f_min'], stage_parameters['f_max'])
        outcome, message = evaluate_f_target(f_target, f_current, enabled, f_limits)
        return outcome, message, f_current

    @QtCore.pyqtSlot(dict)
    def handle_channel_f_position(self, report):
        """Safety gate for an F position read from the channel settings file. Never moves F.

        Called after the waveformer loaded the settings of a channel (laser, zoom), e.g. after the user
        changed laser or zoom or chose another channel settings file. If F loading is switched on, the
        microscope is in an interactive state and the stored F passes the checks (present, within the
        stage limits, at most MAX_F_JUMP_UM from the current F), the position is *offered* to the user
        via sig_offer_channel_f_position; the move needs the user's explicit approval
        (apply_channel_f_position). Missing or too distant positions are flagged in the GUI and the log.

        Args:
            report (dict): {'f_abs': float or None, 'laser': str, 'zoom': str, 'file': str}
        """
        channel = f"{report['laser']} / {report['zoom']}"
        outcome, message, f_current = self._channel_f_check(report['f_abs'])
        if outcome == F_DISABLED:
            logger.debug(f'Channel settings: F loading is off, stored F {report["f_abs"]} of {channel} ignored')
            return
        microscope_state = self.state['state']
        if microscope_state not in CHANNEL_F_INTERACTIVE_STATES:
            logger.info(f'Channel settings: F of {channel} not offered in state {microscope_state!r}')
            return
        if outcome == F_IN_PLACE:
            logger.info(f'Channel settings: F already at the stored {report["f_abs"]} um for {channel}')
            return
        if outcome != F_OFFER:
            text = f'Channel {channel}: {message}\nChannel settings file: {report["file"]}'
            logger.warning(f'Channel settings: {outcome}: {text}')
            self.sig_warning.emit(text)
            return
        proposal = dict(report, f_current=f_current)
        logger.info(f'Channel settings: offering F move for {channel}: {f_current} -> {report["f_abs"]} um (waits for the user)')
        self.sig_offer_channel_f_position.emit(proposal)

    @QtCore.pyqtSlot(object)
    def run_etl_autoadjust(self, job):
        """Automated ETL adjustment in the Core thread; job from etl_autoadjust_gui.SetupDialog plus 'abort'
        (threading.Event). Restores the microscope state and emits sig_etl_autoadjust_done(result)."""
        from .utils.etl_autoadjust import CoreRig, run_with_restore
        result = run_with_restore(CoreRig(self), job, self.sig_etl_autoadjust_progress.emit, job.get('abort'),
                                  self.sig_etl_autoadjust_status.emit)
        self.sig_etl_autoadjust_done.emit(result)

    @QtCore.pyqtSlot(dict)
    def apply_channel_f_position(self, proposal):
        """Move F to a channel settings F position the user has explicitly approved.

        Every check of handle_channel_f_position is repeated, because laser, zoom, file, F or the
        microscope state may have changed while the confirmation dialog was open. Additionally, the
        approval is only used if F did not move by more than CHANNEL_F_APPROVAL_DRIFT_UM since the
        offer. The move uses physical stage coordinates (use_internal_position=False).

        Args:
            proposal (dict): as emitted by sig_offer_channel_f_position, including 'f_current'.

        Returns:
            bool: True if F was moved.
        """
        channel = f"{proposal['laser']} / {proposal['zoom']}"
        reasons = []
        if self.state['state'] not in CHANNEL_F_INTERACTIVE_STATES:
            reasons.append(f"the microscope is busy ({self.state['state']})")
        if (proposal['laser'], proposal['zoom'], proposal['file']) != \
                (self.state['laser'], self.state['zoom'], self.state['ETL_cfg_file']):
            reasons.append('laser, zoom or channel settings file changed since the offer')
        outcome, message, f_current = self._channel_f_check(proposal['f_abs'])
        if outcome == F_IN_PLACE and not reasons:
            logger.info(f'Channel settings: F already at {proposal["f_abs"]} um for {channel}, no move')
            return False
        if outcome == F_DISABLED:
            reasons.append('loading F positions from channel settings files was switched off')
        elif outcome not in (F_OFFER, F_IN_PLACE):
            reasons.append(message)
        if abs(f_current - proposal['f_current']) > CHANNEL_F_APPROVAL_DRIFT_UM:
            reasons.append(f"F moved from {proposal['f_current']:.1f} to {f_current:.1f} um since the offer")
        if reasons:
            text = f'Channel {channel}: F was not moved to {proposal["f_abs"]} um: ' + '; '.join(reasons)
            logger.warning(f'Channel settings: {text}')
            self.sig_warning.emit(text)
            return False
        logger.info(f'Channel settings: moving F (approved by the user) for {channel}: {f_current} -> {proposal["f_abs"]} um (absolute)')
        self.send_status_message_to_gui(f'Moving F to the channel settings position {proposal["f_abs"]:.1f} um')
        self.move_absolute({'f_abs': proposal['f_abs']}, wait_until_done=True, use_internal_position=False)
        self.send_status_message_to_gui('F at the channel settings position')
        return True

    @QtCore.pyqtSlot(dict)
    def set_filter(self, filter, wait_until_done=False):
        """Switch the emission filter wheel to the named filter position.

        Args:
            filter (str): Filter name as defined in ``cfg.filterdict``.
            wait_until_done (bool): If ``True``, block until the wheel is settled.
        """
        self.send_status_message_to_gui('Filter changed to '+filter)
        if wait_until_done:
            logger.debug('Setting filter to '+filter)
            self.serial_worker.set_filter(filter, wait_until_done=True)
            logger.debug('Done setting filter to '+filter)
        else:
            self.sig_state_request.emit({'filter': filter})
        # The request was applied above (serial worker and waveformer live in this thread); show it,
        # so a filter set remotely or by an acquisition row reaches the main window's box.
        self.sig_update_gui_from_state.emit()
        self.send_status_message_to_gui('')

    @QtCore.pyqtSlot(dict)
    def set_zoom(self, zoom, wait_until_done=True, update_etl=True):
        """Move the zoom body / objective revolver and optionally update ETL calibration.

        If ``f_objective_exchange`` is configured in the stage parameters, the focus
        axis is first driven to the exchange position before the zoom changes, then
        returned to its previous value.

        Args:
            zoom (str): Zoom designation as defined in ``cfg.zoomdict`` (e.g. ``'2x'``).
            wait_until_done (bool): Block until the zoom mechanism has settled.
            update_etl (bool): Emit a state request to reload ETL parameters for the
                new zoom value from the calibration CSV.
        """
        # The zoom dropdown stays disabled until the f-axis is back where it started,
        # so the progress is visible in the status bar instead of a modal dialog.
        self.sig_zoom_in_progress.emit(True)
        try:
            self.send_status_message_to_gui('Changing magnification (zoom) to '+str(zoom))
            # Move to the objective exchange position if necessary
            f_pos_old = None
            if self.cfg.stage_parameters.get('f_objective_exchange') is not None:
                f_pos_old = self.state['position']['f_pos']
                logger.debug('f_pos_old: '+str(f_pos_old))
                self.send_status_message_to_gui('Zoom change: moving to objective exchange position')
                self.move_absolute({'f_abs': self.cfg.stage_parameters['f_objective_exchange']}, wait_until_done=wait_until_done, use_internal_position=False)
                self.send_status_message_to_gui('Zoom change: at the objective exchange position')
            # Set the zoom/revolver
            self.sig_state_request_and_wait_until_done.emit({'zoom': zoom})
            # Return to the previous f_pos
            if f_pos_old is not None:
                self.send_status_message_to_gui('Zoom change: moving back to the focus position')
                self.move_absolute({'f_abs': f_pos_old}, wait_until_done=wait_until_done, use_internal_position=True)
            self.send_status_message_to_gui('Magnification (zoom) changed')
        finally:
            # Also on failure: a permanently disabled dropdown would need a restart.
            self.sig_zoom_in_progress.emit(False)
        if update_etl:
            self.sig_state_request.emit({'set_etls_according_to_zoom': zoom})
        

    @QtCore.pyqtSlot(str)
    def set_laser(self, laser, wait_until_done=False, update_etl=True):
        """Select the active laser line and optionally reload ETL parameters for it.

        Args:
            laser (str): Laser designation as defined in ``cfg.laserdict`` (e.g. ``'488 nm'``).
            wait_until_done (bool): If ``True``, use a blocking signal so the waveformer
                applies the change before this call returns.
            update_etl (bool): Whether to update ETL parameters from calibration for the
                new laser.
        """
        if wait_until_done:
            self.sig_state_request_and_wait_until_done.emit({'laser' : laser})
            if update_etl:
                self.sig_state_request_and_wait_until_done.emit({'set_etls_according_to_laser' : laser})
        else:
            self.sig_state_request.emit({'laser':laser})
            if update_etl:
                #print("ETL updated")
                self.sig_state_request.emit({'set_etls_according_to_laser' : laser})

    @QtCore.pyqtSlot(str)
    def set_intensity(self, intensity, wait_until_done=False):
        """Set the laser intensity (analogue voltage) via the waveform generator.

        Args:
            intensity (int | float): Intensity value 0–100 (%).
            wait_until_done (bool): If ``True``, block until the waveformer has applied it.
        """
        if wait_until_done:
            self.sig_state_request_and_wait_until_done.emit({'intensity': intensity})
        else:
            self.sig_state_request.emit({'intensity':intensity})

    @QtCore.pyqtSlot(float)
    def set_camera_exposure_time(self, time):
        """Forward a new exposure time (in seconds) to the waveform generator state.

        Args:
            time (float): Exposure duration in seconds.
        """
        self.sig_state_request.emit({'camera_exposure_time' : time})

    @QtCore.pyqtSlot(float)
    def set_camera_line_interval(self, time):
        """Forward a new camera line interval (sCMOS rolling-shutter timing) to the waveform generator state.

        Args:
            time (float): Line interval in seconds.
        """
        self.sig_state_request.emit({'camera_line_interval' : time})

    @QtCore.pyqtSlot(dict)
    def move_relative(self, dict, wait_until_done=False):
        """Move one or more stage axes by a relative offset.

        Args:
            dict (dict): Axis → step mapping, e.g. ``{'x_rel': 100.0}`` (in μm).
            wait_until_done (bool): If ``True``, block until the move is complete.
        """
        if wait_until_done:
            self.sig_move_relative_and_wait_until_done.emit(dict)
        else:
            self.sig_move_relative.emit(dict)

    @QtCore.pyqtSlot(dict)
    def move_absolute(self, sdict, wait_until_done=False, use_internal_position=True):
        """Move one or more stage axes to an absolute position.

        Args:
            sdict (dict): Axis → target mapping, e.g. ``{'z_abs': 5000.0}`` (in μm).
            wait_until_done (bool): If ``True``, calls the serial worker directly
                (bypassing the signal) to block until the move completes.
            use_internal_position (bool): When ``True``, the stage applies the
                user-visible offset stored in :class:`mesoSPIM_StateSingleton`.
        """
        if wait_until_done:
            #self.sig_move_absolute_and_wait_until_done.emit(sdict) # THIS was running in MainWindow thread, very stubbornly, unless changed to direct call. Otherwise it was causing a lot of synchronization problems.
            return self.serial_worker.move_absolute(sdict, wait_until_done=True, use_internal_position=use_internal_position)
        else:
            self.sig_move_absolute.emit(sdict)

    @QtCore.pyqtSlot(list)
    def zero_axes(self, list):
        """Remember the current absolute position of the given axes as a reference for the
        relative read-outs. Display only: stage moves, the acquisition table and the
        position read-outs stay in absolute (physical) coordinates.

        Args:
            list (list[str]): Axis names to zero, e.g. ``['x', 'y']``.
        """
        reference = dict(self.state['position_reference'] or {})
        absolute = self.state['position_absolute']
        for axis in list:
            if f'{axis}_pos' in absolute:
                reference[axis] = absolute[f'{axis}_pos']
        self.state['position_reference'] = reference
        logger.info(f'Zero (relative read-out) set: {reference}')

    @QtCore.pyqtSlot(list)
    def unzero_axes(self, list):
        """Drop the relative-read-out reference of the given axes.

        Args:
            list (list[str]): Axis names to unzero, e.g. ``['x', 'z']``.
        """
        reference = {axis: value for axis, value in (self.state['position_reference'] or {}).items() if axis not in list}
        self.state['position_reference'] = reference
        logger.info(f'Zero (relative read-out) cleared for {list}')

    @QtCore.pyqtSlot()
    def stop_movement(self):
        """Send an emergency stop signal to all stage axes."""
        self.sig_stop_movement.emit()

    @QtCore.pyqtSlot(str)
    def set_shutterconfig(self, shutterconfig):
        """Select which light-sheet shutter(s) are opened during illumination.

        Args:
            shutterconfig (str): One of ``'Left'``, ``'Right'``, ``'Both'``, or
                ``'Interleaved'``.
        """
        self.sig_state_request.emit({'shutterconfig': shutterconfig})
        # Show the applied state: the shutter box follows a remote change, and its change enables
        # the ETL controls of the side now in use (update_GUI_by_shutter_state reads the box).
        self.sig_update_gui_from_state.emit()
        self.sig_update_gui_from_shutter_state.emit()

    @QtCore.pyqtSlot()
    def open_shutters(self):
        '''Here the left/right mode is hacked in
        If shutterswitch = True in the config:
        Assumes that the shutter_left line is the general shutter 
        and the shutter_right line is the left/right switch (Right==True)
        '''
        shutterconfig = self.state['shutterconfig']
        if shutterconfig == 'Both':
            if self.shutterswitch is False:
                self.shutter_left.open()
                self.shutter_right.open()
        elif shutterconfig == 'Left':
            if self.shutterswitch is False:
                self.shutter_left.open()
                self.shutter_right.close()
            else:
                self.shutter_left.open() # open the general shutter
                self.shutter_right.close() # set side-switch to false 

        elif shutterconfig == 'Right':
            if self.shutterswitch is False:
                self.shutter_right.open()
                self.shutter_left.close()
            else:
                self.shutter_left.open() # open the general shutter
                self.shutter_right.open() # set side-switch to true
        else: # BOTH open
            self.shutter_right.open()
            self.shutter_left.open()

        self.state['shutterstate'] = True

    @QtCore.pyqtSlot()
    def close_shutters(self):
        '''
        If shutterswitch = True in the config:
        Assumes that the shutter_left line is the general shutter 
        and the shutter_right line is the left/right switch (Right==True)
        '''
        if self.shutterswitch is False:
          #  self.shutter_left.close()
            self.shutter_right.close()
        else:
            self.shutter_left.close()
        
        self.state['shutterstate'] = False

    '''
    Sub-Imaging modes
    '''
    def snap(self, write_flag=True, laser_blanking=True):
        self.sig_prepare_live.emit()
        self.open_shutters()
        self.snap_image(laser_blanking)
        self.sig_get_snap_image.emit(write_flag)
        self.close_shutters()
        self.sig_end_live.emit()
        self.sig_finished.emit()
        QtWidgets.QApplication.processEvents()

    @log_cpu_core
    def snap_image(self, laser_blanking=True):
        '''Snaps a single image after updating the waveforms.

        Can be used in acquisitions where changing waveforms are required,
        but there is additional overhead due to the need to write the
        waveforms into the buffers of the NI cards.
        '''
        self.waveformer.create_tasks()
        self.waveformer.write_waveforms_to_tasks()
        laser = self.state['laser']
        if laser_blanking:
            self.laserenabler.enable(laser)
        self.waveformer.start_tasks()
        self.waveformer.run_tasks()
        if laser_blanking:
            self.laserenabler.disable_all()
        self.waveformer.stop_tasks()
        self.waveformer.close_tasks()

    def prepare_image_series(self, n_planes=None):
        '''Prepares an image series without waveform update.

        Stepped mode: the tasks are created here and started/triggered/stopped once per plane.
        Continuous mode: the tasks for the whole stack are created, written and armed here,
        and launched later by a single master trigger in _run_acquisition_continuous().
        '''
        if self.continuous_acq_mode and n_planes is not None:
            self.waveformer.create_tasks_continuous(n_planes)
            self.waveformer.write_waveforms_to_tasks()
            self.waveformer.start_tasks()  # arm AO and counters; nothing runs until the master trigger
        else:
            self.waveformer.create_tasks()
            self.waveformer.write_waveforms_to_tasks()

    @log_cpu_core
    def snap_image_in_series(self, laser_blanking=True):
        '''Snaps and image from a series without waveform update'''
        laser = self.state['laser']
        if laser_blanking:
            self.laserenabler.enable(laser)
        self.waveformer.start_tasks()
        logger.debug("start_tasks() finished")
        self.waveformer.run_tasks()
        logger.debug("run_tasks() finished")
        self.waveformer.stop_tasks()
        logger.debug("stop_tasks() finished")
        if laser_blanking:
            self.laserenabler.disable_all()

    @log_cpu_core
    def close_image_series(self):
        '''Cleans up after series without waveform update'''
        if self.continuous_acq_mode:
            # The AO task may still be regenerating: stop it first (stopping twice is harmless),
            # then hold the outputs at the sweep end, as a finished stepped sweep would.
            self.waveformer.stop_tasks()
            self.waveformer.close_tasks()
            try:
                self.waveformer.park_ao_outputs()
            except Exception as e:
                logger.error(f"Parking the AO outputs after a continuous stack failed: {e}")
        else:
            self.waveformer.close_tasks()
        logger.debug("close_image_series() finished")

    def live(self):
        """Run a continuous live-preview loop using the current state parameters.

        Starts the camera in live mode, streams frames to the camera window
        via ``frame_queue_display``, and drives NI-DAQ waveforms repeatedly
        until :meth:`stop` sets ``self.stopflag = True``.
        """
        self.stopflag = False
        self.sig_prepare_live.emit()
        laser = self.state['laser']
        laser_blanking = False if (hasattr(self.cfg, 'laser_blanking') and (self.cfg.laser_blanking in ('stack', 'stacks'))) else True
        self.laserenabler.enable(laser)
        held_laser = None # laser currently held on (Other tab > Hold laser ON), None if not holding
        while self.stopflag is False:
            held_laser = self._update_live_laser_hold(held_laser)
            ''' How to handle a possible shutter switch?'''
            self.open_shutters()
            ''' Needs update to use snap image in series '''
            self.snap_image(laser_blanking and held_laser is None)
            self.sig_get_live_image.emit()

#            while self.pauseflag is True:
#                time.sleep(0.1)
#                QtWidgets.QApplication.processEvents()

            QtWidgets.QApplication.processEvents()

        if held_laser is not None:
            self._release_live_laser_hold()
        self.laserenabler.disable_all()
        self.close_shutters()
        self.sig_end_live.emit()
        self.sig_finished.emit()

    def _update_live_laser_hold(self, held_laser):
        """Follow the 'laser_hold_on' state in Live: hold the laser continuously on, or release it.

        While held, the laser AO waveform is constant over the whole sweep (no pulse) and the
        digital enable line is not toggled per frame, so the laser does not blink between frames.
        Returns the laser now held on, or None.
        """
        want = bool(self.state['laser_hold_on'])
        if want:
            laser = self.state['laser']
            if held_laser is None:
                self.waveformer.laser_hold = True
                self.waveformer.create_laser_waveforms()
                logger.info(f"Live: laser {laser} held ON (no blanking)")
            if laser != held_laser:
                self.laserenabler.enable(laser) # also switches the other lines off
            return laser
        if held_laser is not None:
            self.waveformer.laser_hold = False
            self.waveformer.create_laser_waveforms()
            logger.info("Live: laser hold released, back to pulsed laser")
            # The next snap_image() writes the pulsed waveform (starting at 0 V) and re-enables the laser
        return None

    def _release_live_laser_hold(self):
        """End of Live with the laser held: restore the pulsed waveform and drive the laser AO to 0 V.

        The constant waveform ends at the full laser voltage, which an AO line keeps after its task closes.
        """
        self.waveformer.laser_hold = False
        self.waveformer.create_laser_waveforms()
        try:
            self.waveformer.park_ao_outputs() # all AO lines to the last sample of the pulsed sweep: laser 0 V
        except Exception as e:
            logger.error(f"Parking the AO outputs after Live with the laser held failed: {e}")
        logger.info("Live stopped: laser hold released")

    def start(self, row=None):
        """Entry point for running one selected acquisition or the full acquisition list.

        Performs pre-flight checks (disk space, motion limits), then delegates to
        :meth:`run_acquisition_list` or :meth:`run_selected_acquisition`.

        Args:
            row (int | None): Table row index to run, or ``None`` to run all rows.
        """
        self.stopflag = False
        if row is None:
            acq_list = self.state['acq_list']
        else:
            acquisition = self.state['acq_list'][row]
            acq_list = AcquisitionList([acquisition])
            
        nonexisting_folders_list = acq_list.check_for_nonexisting_folders()
        filename_list = acq_list.check_for_existing_filenames()
        duplicates_list = acq_list.check_for_duplicated_filenames()
        files_without_extensions = acq_list.check_filename_extensions()
        too_long_paths = acq_list.check_for_too_long_paths(self.cfg)
        free_disk_space_bytes = self.get_free_disk_space(acq_list)
        total_required_bytes = self.get_required_disk_space(acq_list)
        acqusitions_outside_motion_limits = self.check_motion_limits(acq_list)

        if nonexisting_folders_list:
            self.sig_warning.emit('The following folders do not exist - stopping! \n'+self.list_to_string_with_carriage_return(nonexisting_folders_list))
            self.sig_finished.emit()
        elif filename_list:
            self.sig_warning.emit('The following files already exist - stopping! \n'+self.list_to_string_with_carriage_return(filename_list))
            self.sig_finished.emit()
        elif duplicates_list:
            self.sig_warning.emit('The following filenames are duplicated - stopping! \n' +self.list_to_string_with_carriage_return(duplicates_list))
            self.sig_finished.emit()
        elif files_without_extensions:
            self.sig_warning.emit('Some files have no extensions (.raw, .tiff, .h5) - stopping! \n' + self.list_to_string_with_carriage_return(files_without_extensions))
            self.sig_finished.emit()
        elif too_long_paths:
            logger.error('Acquisition list not started: the writer would create file paths too long for Windows:\n'
                         + self.list_to_string_with_carriage_return(too_long_paths))
            shown = too_long_paths[:5] + ([f'... and {len(too_long_paths) - 5} more'] if len(too_long_paths) > 5 else [])
            self.sig_warning.emit('The writer would create file paths too long for Windows - '
                                  'shorten the folder or filename. Stopping! \n' + self.list_to_string_with_carriage_return(shown))
            self.sig_finished.emit()
        elif free_disk_space_bytes < total_required_bytes * 1.1:
            self.sig_warning.emit(f'Insufficient disk space: \n'
                                  f'Free {format_data_size(free_disk_space_bytes)} \n'
                                  f'Required {format_data_size(total_required_bytes)}. \n'
                                  f'Stopping! \n')
            self.sig_finished.emit()
        elif len(acqusitions_outside_motion_limits) > 0:
            text = format_violations(acqusitions_outside_motion_limits)
            logger.error(f'Acquisition list outside the soft limits, not started:\n{text}')
            self.sig_warning.emit('The acquisition list has positions outside the stage soft limits '
                                  '(stage_parameters in the config) - stopping!\n' + text)
            self.sig_finished.emit()
        else:
            if row is None:
                self.save_acquisition_table(acq_list)
            self._current_acq = None
            try:
                self.prepare_acquisition_list(acq_list)
                self.run_acquisition_list(acq_list)
                self.close_acquisition_list(acq_list)
            except Exception as e:
                # Uncaught, the error reaches only the console: the log just ends and the GUI
                # keeps showing the last status message, which looks like a hang.
                self._fail_acquisition_list(e, acq_list)
            self.sig_update_gui_from_state.emit()

    def _fail_acquisition_list(self, error, acq_list):
        '''An error ended the acquisition list: log it, tell the user, and clean up as Stop does.

        Every cleanup step is attempted even if an earlier one fails: the error may have come
        before the DAQ tasks or the camera series were set up.
        '''
        acq = self._current_acq
        where = (f' (acquisition {self.acquisition_count + 1} of {self.total_acquisition_count}: '
                 f'{acq["filename"]})') if acq is not None else ''
        logger.exception(f'Acquisition list failed{where}: {error!r}')

        def attempt(step, what):
            try:
                step()
            except Exception as e:
                logger.error(f'After the failed acquisition, {what} failed: {e!r}')

        attempt(self.laserenabler.disable_all, 'disabling the lasers')
        attempt(self.close_shutters, 'closing the shutters')
        # Same order as Stop: stop() tells the camera and writer to abort (queued), then the
        # series is ended so that both threads release their buffers and files.
        self.sig_state_request.emit({'state': 'idle'})
        attempt(self.stop, 'stopping')
        if acq is not None:
            attempt(self.close_image_series, 'closing the DAQ tasks')
            self._camera_end_done = False
            self._writer_end_done = False
            self.sig_end_image_series.emit(acq, acq_list)
            attempt(lambda: self._wait_for_end_image_series(give_up_s=60.0), 'ending the image series')

        self.send_status_message_to_gui('Acquisition failed: see the warning and the log')
        self.sig_warning.emit(f'The acquisition failed and was stopped{where}:\n\n'
                              f'{type(error).__name__}: {error}\n\n'
                              f'The full traceback is in the log file.')
        self.sig_finished.emit()


    def get_free_disk_space(self, acq_list):
        """Take the disk location of the first file and compute the free disk space"""
        filename0 = os.path.realpath(acq_list.get_all_filenames()[0])
        disk_name = os.path.splitdrive(filename0)[0]
        if platform.system() == 'Windows':
            free_bytes = ctypes.c_ulonglong(0)
            ctypes.windll.kernel32.GetDiskFreeSpaceExW(ctypes.c_wchar_p(disk_name), None, None, ctypes.pointer(free_bytes))
            print(f"Free disk {disk_name} space {format_data_size(free_bytes.value)}")
            return free_bytes.value
        else: # non-Windows case, untested!
            st = os.statvfs(disk_name)
            return st.f_bavail * st.f_frsize

    def get_required_disk_space(self, acq_list):
        """"Compute total image data size from the acquisition list, in bytes"""
        BYTES_PER_PIXEL = 2 # 16-bit camera
        px_per_image = self.camera_worker.x_pixels * self.camera_worker.y_pixels
        total_bytes_required = acq_list.get_image_count() * px_per_image * BYTES_PER_PIXEL
        return total_bytes_required
    
    def check_motion_limits(self, acq_list):
        """Positions of the acquisition list outside the stage soft limits.

        Checks X, Y, Z start/end, F start/end and rotation of every row against
        cfg.stage_parameters (physical coordinates; the ZERO offsets are taken into account).

        Returns:
            list: (row, key, value, physical value, limit name, limit) per violation; empty if all fine.
        """
        stage = self.serial_worker.stage
        offsets = {axis: getattr(stage, f'int_{axis}_pos_offset', 0) for axis in ('x', 'y', 'z', 'f', 'theta')}
        return acquisition_limit_violations(acq_list, limits_from_cfg(self.cfg.stage_parameters), offsets)

    @QtCore.pyqtSlot(str)
    def handle_move_refused(self, message):
        """A programmatic stage move was refused by the soft limits (mesoSPIM_Serial).

        During an acquisition this would image the wrong planes, so the acquisition is stopped.
        """
        if self.state['state'] in ('run_selected_acquisition', 'run_acquisition_list') and not self.stopflag:
            logger.error(f'Acquisition stopped: {message}')
            self.sig_warning.emit(f'Acquisition stopped: a stage move was refused by the soft limits.\n{message}')
            self.stop()

    def save_acquisition_table(self, acq_list):
        ''' Keeps a copy of the acquisition table beside the dataset, so the table that made a
        dataset can be loaded again with Load Table. A time lapse keeps one table, without the
        time points' marks in its file names, saved at its first time point. A failure is
        logged and does not stop the run. '''
        if self.timelapse_active:
            if self.timelapse_table_saved:
                return
            self.timelapse_table_saved = True
        try:
            table = acq_list.without_time_index()
            path = table.table_path()
            table.save_csv(path)
            logger.info(f'Acquisition table saved: {path}')
        except Exception as e:
            logger.error(f'Saving the acquisition table failed: {e}')

    def prepare_acquisition_list(self, acq_list):
        ''' Housekeeping: Prepare the acquisition list '''
        self.image_count = 0
        self.acquisition_count = 0
        self.last_progress = None
        self.total_acquisition_count = len(acq_list)
        self.total_image_count = acq_list.get_image_count()
        self.start_time = time.time()

    def run_acquisition_list(self, acq_list):
        """Iterate over every acquisition in *acq_list* and image each one.

        For each :class:`~mesoSPIM.src.utils.acquisitions.Acquisition`, calls
        :meth:`prepare_acquisition`, :meth:`run_acquisition`, and
        :meth:`close_acquisition` sequentially, unless ``self.stopflag`` is set.

        Args:
            acq_list (AcquisitionList): The list of acquisitions to execute.
        """
        for acq in acq_list:
            if not self.stopflag:
                self._current_acq = acq  # for _fail_acquisition_list()
                self.prepare_acquisition(acq, acq_list)
                self.run_acquisition(acq, acq_list)
                self.close_acquisition(acq, acq_list)

    def close_acquisition_list(self, acq_list):
        self.sig_status_message.emit('Closing Acquisition List')
        if not self.stopflag:
            current_rotation = self.state['position']['theta_pos']
            startpoint = acq_list.get_startpoint()
            target_rotation = startpoint['theta_abs']

            if current_rotation > target_rotation+0.1 or current_rotation < target_rotation-0.1:
                self._move_absolute_responsive({'theta_abs':target_rotation})

            self.state['state'] = 'idle'
            self._move_absolute_responsive(acq_list.get_startpoint())
            self.sig_polling_stage_position_start.emit()  # resume asking stages about their position

            self.set_filter(acq_list[0]['filter'])
            self.set_laser(acq_list[0]['laser'], wait_until_done=False, update_etl=False)
            if self.state['zoom'] != acq_list[0]['zoom']:
                self.set_zoom(acq_list[0]['zoom'], update_etl=False)
            ''' This is for the GUI to update properly'''
            QtWidgets.QApplication.processEvents()

            self.sig_state_request.emit({'etl_l_amplitude' : acq_list[0]['etl_l_amplitude']})
            self.sig_state_request.emit({'etl_r_amplitude' : acq_list[0]['etl_r_amplitude']})
            self.sig_state_request.emit({'etl_l_offset' : acq_list[0]['etl_l_offset']})
            self.sig_state_request.emit({'etl_r_offset' : acq_list[0]['etl_r_offset']})
            self.set_intensity(acq_list[0]['intensity'])
            time.sleep(0.1) # tiny sleep period to allow Main Window indicators to catch up
            self.sig_finished.emit()
            self.send_status_message_to_gui('Acquisition list closed')
        else:
            self.send_status_message_to_gui('Acquisition stopped')
            self.sig_finished.emit()

    def _move_absolute_responsive(self, sdict, timeout_s=120.0):
        """Move stages to an absolute position while keeping the Core event loop alive.

        Falls back to a blocking move_absolute(wait_until_done=True) but wraps it
        in a way that processEvents() is called periodically so the stop button
        remains responsive.  If the move exceeds *timeout_s*, a warning is logged
        and execution continues (the stage may still be moving).

        Args:
            sdict (dict): Axis-target mapping, e.g. ``{'z_abs': 5000.0}``.
            timeout_s (float): Maximum wait time in seconds.
        """
        # Issue the move as blocking since all stage drivers expect it.
        # We run it in a short-lived thread so the Core can pump events.
        import threading as _threading

        move_done = _threading.Event()

        def _do_move():
            try:
                self.serial_worker.move_absolute(sdict, wait_until_done=True)
            except Exception as e:
                logger.error(f'_move_absolute_responsive: stage move failed: {e}')
            finally:
                move_done.set()

        t = _threading.Thread(target=_do_move, daemon=True)
        t.start()

        deadline = time.time() + timeout_s
        while not move_done.is_set():
            QtWidgets.QApplication.processEvents(QtCore.QEventLoop.AllEvents, 50)
            if self.stopflag:
                logger.warning('_move_absolute_responsive: stop requested during stage move')
                break
            if time.time() > deadline:
                logger.warning('_move_absolute_responsive: timed out after %.1f s', timeout_s)
                break
            time.sleep(0.01)

    def preview_acquisition(self, z_update=True):
        """Drive the stages along the start/end positions of the selected acquisition without acquiring images.

        Useful for visually verifying sample placement and focus before a full run.

        Args:
            z_update (bool): If ``True``, move z to the acquisition start z; if
                ``False``, keep z at its current position and only update x/y/f/theta.
        """
        self.stopflag = False
        row = self.state['selected_row']
        acq = self.state['acq_list'][row]

        ''' Rotation handling goes here '''
        current_rotation = self.state['position']['theta_pos']
        startpoint = acq.get_startpoint()
        target_rotation = startpoint['theta_abs']

        ''' Create a flag when rotation is required: '''
        rotationflag = True if current_rotation > target_rotation+0.1 or current_rotation < target_rotation-0.1 else False

        ''' Remove z-coordinate from dict so that z is not updated during preview. If rotation necessary, z_abs is updated'''
        if not z_update and not rotationflag:
                del startpoint['z_abs']

        ''' Check if sample has to be rotated, allow some tolerance '''
        if rotationflag:
            self.sig_status_message.emit('Rotating sample')
            self.move_absolute({'theta_abs': target_rotation}, wait_until_done=False)

        self.sig_status_message.emit('Setting Filter')
        self.set_filter(acq['filter'], wait_until_done=False)

        self.sig_status_message.emit('Going to start position')
        self.move_absolute(startpoint, wait_until_done=False)

        self.sig_status_message.emit('Setting Shutter')
        self.set_shutterconfig(acq['shutterconfig'])
        self.sig_status_message.emit('Setting Zoom & Laser')
        if self.state['zoom'] != acq['zoom']:
            self.sig_status_message.emit('Setting magnification (zoom)')
            self.set_zoom(acq['zoom'], update_etl=False)
        self.set_intensity(acq['intensity'], wait_until_done=False)
        self.set_laser(acq['laser'], wait_until_done=False, update_etl=False)

        self.sig_state_request.emit({'etl_l_amplitude' : acq['etl_l_amplitude']})
        self.sig_state_request.emit({'etl_r_amplitude' : acq['etl_r_amplitude']})
        self.sig_state_request.emit({'etl_l_offset' : acq['etl_l_offset']})
        self.sig_state_request.emit({'etl_r_offset' : acq['etl_r_offset']})

        self.sig_status_message.emit('Ready for preview...')
        self.sig_update_gui_from_state.emit()
        self.state['state'] = 'idle'

    def prepare_acquisition(self, acq, acq_list):
        ''' Housekeeping: Prepare the acquisition  '''
        logger.info(f'Core: Running Acquisition #{self.acquisition_count} with Filename: {acq["filename"]}')
        self.state['selected_row'] = self.acquisition_count # this make sure that the correct row is selected in the GUI
        self.sig_status_message.emit('Going to start position')
        current_rotation = self.state['position']['theta_pos']
        startpoint = acq.get_startpoint()
        target_rotation = startpoint['theta_abs']
        self.acq_start_time = time.time()
        self.acq_start_time_string = time.strftime("%Y%m%d-%H%M%S")
        # stop asking stages about their positions, to avoid messing up serial comm during acquisition. Position polling runs in MainWindow GUI thread, not in Core thread!
        self.sig_polling_stage_position_stop.emit()
        self.sig_status_message.emit('Going to start position')
        ''' Check if sample has to be rotated, allow some tolerance '''
        if current_rotation > target_rotation+0.1 or current_rotation < target_rotation-0.1:
            self.move_absolute({'theta_abs': target_rotation}, wait_until_done=True)
        
        self.move_absolute(startpoint, wait_until_done=True)
        # The move above can take tens of seconds and pumps no events, so the GUI is
        # frozen throughout it. Pump here so a Stop pressed during the move is seen
        # (run_acquisition() acts on it); no early return, or close_acquisition()
        # would run against an image series that was never opened.
        QtWidgets.QApplication.processEvents()
        self.serial_worker.stage.report_position() # Last Position update before acquisition starts for proper tile view display, directly from the Core thread
        self.sig_status_message.emit('Setting Filter & Shutter')
        self.set_shutterconfig(acq['shutterconfig'])
        self.set_filter(acq['filter'], wait_until_done=True)
        if self.state['zoom'] != acq['zoom']:
            self.sig_status_message.emit('Setting magnification (zoom)')
            self.set_zoom(acq['zoom'], update_etl=False)
        self.set_intensity(acq['intensity'], wait_until_done=True)
        self.set_laser(acq['laser'], wait_until_done=True, update_etl=False)
        ''' This is for the GUI to update properly'''
        QtWidgets.QApplication.processEvents()

        self.sig_state_request.emit({'etl_l_amplitude' : acq['etl_l_amplitude']})
        self.sig_state_request.emit({'etl_r_amplitude' : acq['etl_r_amplitude']})
        self.sig_state_request.emit({'etl_l_offset' : acq['etl_l_offset']})
        self.sig_state_request.emit({'etl_r_offset' : acq['etl_r_offset']})
        self.f_step_generator = acq.get_focus_stepsize_generator()

        if self.TTL_mode_enabled_in_cfg is True:
            ''' The relative movement has to be carried out once with the ASI-controller '''
            self.move_relative(acq.get_delta_z_and_delta_f_dict(inverted=True))
            time.sleep(0.1)
            self.move_relative(acq.get_delta_z_and_delta_f_dict())
            self.sig_state_request.emit({'ttl_movement_enabled_during_acq': True})
            delta_dict = acq.get_delta_z_and_delta_f_dict()
            logger.debug(f"ASI Z- and F- stages moved ({{{', '.join([f'{k!r}: {v:.3f}' if isinstance(v, (int, float)) else f'{k!r}: {v!r}' for k, v in delta_dict.items()])}}}) at the start position and TTL mode set to True")

        self.sig_status_message.emit('Preparing camera: Allocating memory')
        self.sig_prepare_image_series.emit(acq, acq_list) # signal to the Camera
        self.image_writer.prepare_acquisition(acq, acq_list)
        if self.continuous_acq_mode:
            self._warn_if_camera_slower_than_sweep()
        self.prepare_image_series(acq.get_image_count())
        self.sig_write_metadata.emit(acq, acq_list)

    def _warn_if_camera_slower_than_sweep(self):
        '''Continuous mode triggers the camera every sweeptime with no slack: warn if a frame cannot fit.

        Only knows the Photometrics line-delay scan mode, where a frame takes at least
        exposure + rows x scan_line_delay x 10.26 us. A camera still busy when the next
        trigger arrives drops it, and the stack then ends short.
        '''
        cp = getattr(self.cfg, 'camera_parameters', {})
        if getattr(self.cfg, 'camera', '') != 'Photometrics' or cp.get('scan_mode') != 1:
            return
        try:
            y_binning = int(str(self.state['camera_binning']).split('x')[-1])
            rows = cp['y_pixels'] // y_binning
            frame_time = self.state['camera_exposure_time'] + rows * cp['scan_line_delay'] * 10.26e-6
            period = self.state['sweeptime']
        except Exception as e:
            logger.debug(f"Camera timing check skipped: {e}")
            return
        if frame_time > period:
            logger.warning(f"Continuous mode: a camera frame takes at least {frame_time * 1e3:.1f} ms "
                           f"(exposure {self.state['camera_exposure_time'] * 1e3:.0f} ms + {rows} rows x "
                           f"scan_line_delay {cp['scan_line_delay']}), longer than the {period * 1e3:.1f} ms sweep. "
                           f"The camera will miss triggers; shorten the exposure or scan_line_delay.")

    def run_acquisition(self, acq, acq_list):
        """Execute a single acquisition: start waveforms, trigger the camera, and collect frames.

        Steps the z (and optionally f) axis ``acq.get_image_count()`` times,
        emitting ``sig_add_images_to_image_series`` at each plane so the
        ImageWriter receives frames in order.  Honours ``self.stopflag`` for
        mid-acquisition abort.

        Args:
            acq (Acquisition): Acquisition descriptor for the current volume.
            acq_list (AcquisitionList): Full list (provides tile/channel/rotation context).
        """
        # Deliver a Stop queued during the long, pump-free prepare phase before any light
        # is switched on. sig_state_request is a QueuedConnection and the Core thread's
        # event loop is not running here, so without this pump a continuous stack would
        # be launched in full and only then aborted.
        QtWidgets.QApplication.processEvents()
        if self.stopflag:
            logger.info('Acquisition aborted before launch (Stop pending).')
            self.image_acq_start_time = self.image_acq_end_time = time.time()
            self.image_acq_start_time_string = self.image_acq_end_time_string = time.strftime("%Y%m%d-%H%M%S")
            self._abort_image_series(acq, acq_list)
            return
        if self.continuous_acq_mode:
            self._run_acquisition_continuous(acq, acq_list)
            return
        steps = acq.get_image_count()
        self.sig_status_message.emit('Running Acquisition')
        self.open_shutters()
        self.image_acq_start_time = time.time()
        self.image_acq_start_time_string = time.strftime("%Y%m%d-%H%M%S")

        move_dict = acq.get_delta_dict()
        laser = self.state['laser']
        self.laserenabler.enable(laser) # counter-intuitively the TTL laser enabler is slow here. Starts well before and ends well after actual AO waveforms.
        laser_blanking = False if (hasattr(self.cfg, 'laser_blanking') and (self.cfg.laser_blanking in ('stack', 'stacks'))) else True
        for i in range(steps):
            if self.stopflag is True:
                self.close_image_series()
                self._camera_end_done = False
                self._writer_end_done = False
                self.sig_end_image_series.emit(acq, acq_list)
                self._wait_for_end_image_series()
                break
            else:
                self.snap_image_in_series(laser_blanking)
                self.sig_add_images_to_image_series.emit(acq, acq_list)

                if i == steps - 1:
                    pass  # last plane: no step beyond z_end (it could cross a soft limit set at z_end)
                elif not self.state['ttl_movement_enabled_during_acq']:
                    # Z and F moves via serial commands at each plane
                    f_step = self.f_step_generator.__next__()
                    if f_step != 0:
                        move_dict.update({'f_rel':f_step})
                    else: # clear key if no F-step is required
                        move_dict.pop('f_rel', None)

                    logger.debug(f"move_dict: {{{', '.join([f'{k!r}: {v:.3f}' if isinstance(v, (int, float)) else f'{k!r}: {v!r}' for k, v in move_dict.items()])}}}")
                    self.move_relative(move_dict)

                else:
                    logger.debug(f'Z and F steps of ASI stages triggered by TTL')

                ''' The pauseflag allows:
                    - pausing running acquisitions
                    - wait for slow hardware to catch up (e.g. slow stages)
                '''
#                while self.pauseflag is True:
#                    time.sleep(0.02)
#                    QtWidgets.QApplication.processEvents()
                
                QtWidgets.QApplication.processEvents(QtCore.QEventLoop.AllEvents, 50)
                self.image_count += 1

                ''' Keep track of passed time and predict remaining time '''
                time_passed = time.time() - self.start_time
                time_remaining = time_passed / self.image_count * (self.total_image_count - self.image_count)

                ''' Every 100 images, update the frame rate'''
                if self.image_count % 100 == 0:
                    self.state['current_framerate'] = self.image_count / time_passed

                if (self.image_count % 5 == 0) or (self.image_count == self.total_image_count):
                    self.send_progress(self.acquisition_count,
                                    self.total_acquisition_count,
                                    i + 1,
                                    steps,
                                    self.total_image_count,
                                    self.image_count,
                                    convert_seconds_to_string(time_passed),
                                    convert_seconds_to_string(time_remaining))
        self.laserenabler.disable_all()
        self.image_acq_end_time = time.time()
        self.image_acq_end_time_string = time.strftime("%Y%m%d-%H%M%S")

        self.close_shutters()

    def _abort_image_series(self, acq, acq_list):
        '''On Stop: release the DAQ tasks and let the camera and writer close the series.

        Same sequence as the stepped loop's Stop branch; close_acquisition() skips the
        series cleanup when stopflag is set, so it has to happen here.
        '''
        self.close_image_series()
        self._camera_end_done = False
        self._writer_end_done = False
        self.sig_end_image_series.emit(acq, acq_list)
        self._wait_for_end_image_series()

    def _run_acquisition_continuous(self, acq, acq_list):
        """Run one stack in continuous-regeneration mode.

        The DAQ tasks were created and armed in prepare_image_series(). Open the shutters,
        enable the laser once for the whole stack, fire ONE master trigger, then drain
        camera frames until every plane has arrived. The stage steps on its TTL pulse
        train: no per-plane waveform start/stop and no per-plane serial move.

        Args:
            acq (Acquisition): Acquisition descriptor for the current volume.
            acq_list (AcquisitionList): Full acquisition list.
        """
        steps = acq.get_image_count()
        period = getattr(self.waveformer, 'continuous_plane_period', self.state['sweeptime'])
        self.sig_status_message.emit('Running Acquisition (continuous)')
        self.open_shutters()
        self.image_acq_start_time = time.time()
        self.image_acq_start_time_string = time.strftime("%Y%m%d-%H%M%S")
        self.laserenabler.enable(self.state['laser'])  # once for the whole stack

        base_count = self.image_count
        try:
            self.waveformer.launch_continuous()
            # The hardware finishes after steps * period; allow for the last frame's
            # readout and the writer hand-off before declaring frames missing.
            deadline = time.time() + steps * period + 10.0
            requests = getattr(self.camera_worker, 'drain_requests_done', 0)
            while self.camera_worker.cur_image < steps and not self.stopflag:
                # Exactly one drain request outstanding at a time: each call takes every
                # frame already buffered, and a request queued behind a slow one would
                # only wait out the camera's poll timeout once the frames have stopped.
                requests += 1
                self.sig_add_images_to_image_series.emit(acq, acq_list)
                while getattr(self.camera_worker, 'drain_requests_done', requests) < requests and not self.stopflag:
                    QtWidgets.QApplication.processEvents(QtCore.QEventLoop.AllEvents, 50)
                    time.sleep(0.002)
                    if time.time() > deadline + 30.0:  # backstop: the camera call itself is bounded by its poll timeout
                        logger.error("Continuous acquisition: camera drain request did not return")
                        break

                cur = min(self.camera_worker.cur_image, steps)
                self.image_count = base_count + cur
                time_passed = time.time() - self.start_time
                if self.image_count > 0 and self.image_count % 100 == 0 and time_passed > 0:
                    self.state['current_framerate'] = self.image_count / time_passed
                if cur % 5 == 0 or cur >= steps:
                    time_remaining = time_passed / max(self.image_count, 1) * (self.total_image_count - self.image_count)
                    self.send_progress(self.acquisition_count, self.total_acquisition_count,
                                       cur, steps, self.total_image_count, self.image_count,
                                       convert_seconds_to_string(time_passed),
                                       convert_seconds_to_string(time_remaining))
                if time.time() > deadline:
                    # The trigger trains are hardware-timed, so the stage stepped on every TTL
                    # regardless: with frames missing, the z position of each delivered frame
                    # is no longer known. Say where the frames went if the camera can tell.
                    delivered = self.camera_worker.cur_image
                    captured = getattr(self.camera_worker.camera, 'max_frame_count', 0)
                    if captured > delivered:
                        where = (f"the camera captured at least {captured}, so {captured - delivered} were overwritten "
                                 f"in its circular buffer before they were drained (raise "
                                 f"camera_parameters['series_buffer_frames'])")
                    else:
                        where = "the camera did not report capturing more, so it most likely missed triggers"
                    logger.error(f"Continuous acquisition: {delivered} of {steps} frames delivered; {where}. "
                                 f"The z positions of this stack are not reliable.")
                    break
        except Exception:
            # Uncaught, this reaches only the console: the log would just end after stop_tasks.
            logger.exception("Continuous acquisition failed")
            raise
        finally:
            try:
                self.waveformer.stop_tasks()  # stop the free-running AO regeneration
            except Exception as e:
                logger.error(f"stop_tasks() in continuous mode failed: {e}")
            self.laserenabler.disable_all()

        self.image_count = base_count + min(self.camera_worker.cur_image, steps)
        self.image_acq_end_time = time.time()
        self.image_acq_end_time_string = time.strftime("%Y%m%d-%H%M%S")
        self.close_shutters()
        if self.stopflag:
            self._abort_image_series(acq, acq_list)

    def close_acquisition(self, acq, acq_list):
        """Finalise a single acquisition: flush the image series, collect timing, and increment the counter.

        Also disables TTL motion if it was enabled for ASI stages, and appends
        timing metadata to the sidecar file.

        Args:
            acq (Acquisition): The just-completed acquisition.
            acq_list (AcquisitionList): Full list being executed.
        """
        self.sig_status_message.emit('Closing Acquisition: Saving data & freeing up memory')
        if self.stopflag is False:
            self.close_image_series()
            self._camera_end_done = False
            self._writer_end_done = False
            self.sig_end_image_series.emit(acq, acq_list)
            self._wait_for_end_image_series()

        if self.TTL_mode_enabled_in_cfg is True:
            self.sig_state_request.emit({'ttl_movement_enabled_during_acq' : False})
            logger.debug('TTL mode set to False')

        self.serial_worker.stage.report_position() # Position update when acquisition ends, for logging. Executes in Core thread, direct call.

        self.acq_end_time = time.time()
        self.acq_end_time_string = time.strftime("%Y%m%d-%H%M%S")
        stack_elapsed = self.image_acq_end_time - self.image_acq_start_time
        if stack_elapsed > 0:  # zero when Stop arrived before launch
            self.state['current_framerate'] = acq.get_image_count() / stack_elapsed
        self.append_timing_info_to_metadata(acq)
        self.acquisition_count += 1

    @QtCore.pyqtSlot(str)
    def execute_script(self, script):
        """Execute a user-provided Python script string inside the Core event loop.

        The script runs with access to ``self`` (the Core object) so it can call
        any public API method.  Errors are caught via ``traceback.print_exc()``.

        Args:
            script (str): Valid Python source code to execute.
        """
        self.state['state'] = 'running_script'
        try:
            exec(script)
        except:
            traceback.print_exc()
        self.sig_finished.emit()
        self.state['state']='idle'
        self.sig_update_gui_from_state.emit()

    # Remote Control and AI Assistant: their controllers live on Core's thread, so the tabs start and
    # stop them through these slots. The code is in remote_control/ and ai_assistant/.
    @QtCore.pyqtSlot(str, str, int, str)
    def start_remote_control(self, mode, host, port, token):
        from .remote_control.servers import start_for_core
        start_for_core(self, mode, host, port, token)

    @QtCore.pyqtSlot()
    def stop_remote_control(self):
        from .remote_control.servers import stop_for_core
        stop_for_core(self)

    @QtCore.pyqtSlot()
    def start_ai_assistant(self):
        from .ai_assistant.assistant import start_assistant_for_core
        start_assistant_for_core(self)

    @QtCore.pyqtSlot()
    def stop_ai_assistant(self):
        from .ai_assistant.assistant import stop_assistant_for_core
        stop_assistant_for_core(self)

    def lightsheet_alignment_mode(self):
        """Continuous live mode that alternates left/right shutters for dual-lightsheet co-alignment.

        Loops until ``self.stopflag`` is set, alternating ``'Left'`` and ``'Right'`` shutter configs between snaps.
        """
        '''Switches shutters after each image to allow coalignment of both lightsheets'''
        self.stopflag = False
        self.sig_prepare_live.emit()
        while self.stopflag is False:
            for shutter in ('Left', 'Right'):
                self.set_shutterconfig(shutter)
                self.open_shutters()
                self.snap_image()
                self.sig_get_live_image.emit()
                self.close_shutters()
                time.sleep(0.1)
            QtWidgets.QApplication.processEvents()

        self.sig_end_live.emit()
        self.sig_finished.emit()

    def visual_mode(self):
        """Continuous live mode with ETL amplitude set to zero for widefield-style illumination.

        ETL amplitudes are temporarily zeroed so the light-sheet does not sweep,
        giving a fixed illumination plane for visual inspection.  The previous ETL
        amplitudes are restored on exit.
        """
        old_l_amp = self.state['etl_l_amplitude']
        old_r_amp = self.state['etl_r_amplitude']
        self.sig_state_request.emit({'etl_l_amplitude' : 0})
        self.sig_state_request.emit({'etl_r_amplitude' : 0})
        time.sleep(0.05)

        self.sig_prepare_live.emit()

        self.stopflag = False

        self.open_shutters()
        while self.stopflag is False:
            ''' Needs update to use snap image in series '''
            self.snap_image()
            self.sig_get_live_image.emit()
            QtWidgets.QApplication.processEvents()

            ''' How to handle a possible shutter switch?'''
            self.open_shutters()

        self.close_shutters()
        self.sig_end_live.emit()

        self.sig_finished.emit()

        self.sig_state_request.emit({'etl_l_amplitude' : old_l_amp})
        self.sig_state_request.emit({'etl_r_amplitude' : old_r_amp})

    def execute_galil_program(self):
        '''Little helper method to execute the program loaded onto the Galil stage:
        allows hand controller to operate'''
        self.sig_state_request.emit({'stage_program' : 'execute'})

    @QtCore.pyqtSlot(str)
    def send_status_message_to_gui(self, string):
        """Emit a status string to the main window status bar.

        Args:
            string (str): Human-readable message to display.
        """
        self.sig_status_message.emit(string)

    def list_to_string_with_carriage_return(self, input_list):
        """Join list items into a newline-separated string for warning dialogs or logs.

        Args:
            input_list (list): Items to join.

        Returns:
            str: All items joined by ``' \\n '``.
        """
        mystring = ''
        for i in input_list:
            mystring = mystring + ' \n ' + i    
        return mystring

    def read_config_parameter(self, key, dictionary):
        """Helper method to check if key exists in the dictionary and read its value, or throw a meaningful error"""
        if key not in dictionary.keys():
            message = f"Mandatory parameter {key} not found in dictionary: \n {dictionary} \n" \
                      f"Check config file for missing parameter {key}."
            logger.error(message)
            raise ValueError(message)
        else:
            return dictionary[key]

    def append_timing_info_to_metadata(self, acq):
        '''
        Appends a metadata.txt file
        Path contains the file to be written
        '''
        metadata_path = self.image_writer.writer.metadata_file
        # path = acq['folder'] + '/' + replace_with_underscores(acq['filename'])
        # metadata_path = os.path.dirname(path) + '/' + os.path.basename(path) + '_meta.txt'
        with open(metadata_path, 'a') as file:
            write_line(file, 'TIMING INFORMATION')
            write_line(file, 'Started stack', self.acq_start_time_string)
            write_line(file, 'Started taking images', self.image_acq_start_time_string)
            write_line(file, 'Stopped taking images', self.image_acq_end_time_string)
            write_line(file, 'Stopped stack', self.acq_end_time_string)
            write_line(file, 'Total time of taking images, s', str(round(self.image_acq_end_time - self.image_acq_start_time, 2)))
            write_line(file, 'Total time of stack acquisition, s', str(round(self.acq_end_time - self.acq_start_time, 2)))
            write_line(file, 'Frame rate during taking images, img/s:', str(round(self.state['current_framerate'], 2)))
            write_line(file, '===================== END OF ACQUISITION ======================')
            write_line(file)

    def run_time_lapse(self, tpoints=1, time_interval_sec=60):
        '''Starts (or restarts) a time lapse: runs the acquisition list once per
        time point. Each time point only starts once the previous one has fully
        finished (tracked via sig_finished), then waits time_interval_sec before
        starting the next one (0 = "as fast as possible"). This avoids starting
        overlapping acquisitions, which would otherwise race on the acquisition
        list's filenames.'''
        self.time_counter = 0
        self.timelapse_active = True
        self.timelapse_table_saved = False
        self.timelapse_tpoints = tpoints
        self.timelapse_interval_sec = time_interval_sec
        self.timelapse_waiting_for_finish = False
        self._start_next_time_lapse_timepoint()

    def _start_next_time_lapse_timepoint(self):
        '''A quick and dirty implementation of time lapse via recursive,
        completion-driven scheduling.'''
        if not self.timelapse_active:
            return  # cancelled via stop_time_lapse(), which already emitted sig_time_lapse_cancelled
        if self.time_counter >= self.timelapse_tpoints:
            print("Timer sequence finished")
            self.time_counter = 0
            self.timelapse_active = False
            self.timelapse_waiting_for_finish = False
            self.sig_time_lapse_finished.emit()
            return
        print(f"Running time point {self.time_counter} out of {self.timelapse_tpoints - 1}...")
        self.timelapse_waiting_for_finish = True
        self.sig_run_timepoint.emit(self.time_counter)
        self.time_counter += 1

    def _on_acquisition_finished_during_time_lapse(self):
        '''Connected to sig_finished. If the just-finished acquisition was the
        one started for the current time lapse time point, schedule the next
        time point after the configured interval.'''
        if self.timelapse_active and self.timelapse_waiting_for_finish:
            self.timelapse_waiting_for_finish = False
            QtCore.QTimer.singleShot(self.timelapse_interval_sec*1000, self._start_next_time_lapse_timepoint)

    def stop_time_lapse(self):
        '''Cancels a running time lapse. The currently running acquisition list
        (if any) is not aborted by this alone; use stop() for that. No further
        time points will be started.'''
        was_active = self.timelapse_active
        self.timelapse_active = False
        self.timelapse_waiting_for_finish = False
        self.time_counter = 0
        if was_active:
            self.sig_time_lapse_cancelled.emit()