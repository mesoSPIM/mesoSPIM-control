'''
Simple webcam display widget, can be used stand-alone
author: Nikita Vladimirov, @nvladimus, 2022
License: GPL-3
'''

import os
import numpy as np
import pyqtgraph as pg
import sys

import logging
logger = logging.getLogger(__name__)

from PyQt5 import QtWidgets, QtCore, QtGui
from PyQt5.uic import loadUi
from PyQt5.QtMultimedia import QCameraInfo, QCamera, QCameraViewfinderSettings
from PyQt5.QtMultimediaWidgets import QCameraViewfinder
from .utils.utility_functions import fit_window_to_screen

# The .ui files, found from this file rather than from the working folder, so mesoSPIM starts from any folder
GUI_DIRECTORY = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'gui')


def qt_message_handler(mode, context, message):
    """Print Qt messages as Qt does, minus the DirectShow 'Unsupported media type:' warnings.
    Qt 5.15 prints one per webcam format it skips (e.g. YUY2/MJPG); harmless, supported formats are still used.
    They are plain qWarning()s in the 'default' category, so a logging filter rule cannot target them."""
    if not message.startswith('Unsupported media type:'):
        sys.stderr.write(message + '\n')


class WebcamWindow(QtWidgets.QWidget):
    sig_state_request = QtCore.pyqtSignal(dict)
    sig_move_absolute = QtCore.pyqtSignal(dict)

    def __init__(self, webcam_id=None):
        super().__init__()
        #self.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        self.WEBCAM_ID = webcam_id
        loadUi(os.path.join(GUI_DIRECTORY, 'WebcamWindow.ui'), self)
        self.setWindowTitle(f'Webcam view, camera ID {self.WEBCAM_ID}')
        fit_window_to_screen(self)
        self.show()
        if self.WEBCAM_ID is not None:
            self.start_capture()
        else:
            print("Webcam ID is None, cannot start capture")

    def start_capture(self):
        QtCore.qInstallMessageHandler(qt_message_handler)
        webcams = QCameraInfo.availableCameras()
        print(f"Webcams found: {len(webcams)}")
        if len(webcams) > 0:
            self.webcam = QCamera(webcams[self.WEBCAM_ID])
            self.webcam.setCaptureMode(QCamera.CaptureViewfinder)
            self.vf_settings = QCameraViewfinderSettings()
            #self.vf_settings.setResolution(960, 720)
            self.webcam.setViewfinderSettings(self.vf_settings)
            self.webcam.setViewfinder(self.viewfinder)
            #self.viewfinder = QCameraViewfinder() # this object is defined inside the WebcamWindow.ui file
            self.webcam.start()
            #print(f"Supported webcam viewfinder resolutions {self.webcam.supportedViewfinderResolutions()}")
            self.viewfinder.show()
        else:
            pass


if __name__ == '__main__':
    app = QtWidgets.QApplication([])
    window = WebcamWindow()
    sys.exit(app.exec_())