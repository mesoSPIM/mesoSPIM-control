'''Web page for the ASLM scan simulator window (Utils menu): its "Load mesoSPIM config" button also loads the
file the config's include() pulls in (the hardware file), so the operator selects only the user config.

A browser page cannot open a file next to the one it was given, so the file dialog of that button is taken
over here: the app shows it, reads the config and its include file (config_sources()), and hands both
texts to the page's loadConfigTexts(). Other file inputs keep the normal dialog.

Imports PyQtWebEngine: import this module only where that is available.
'''
import json
import logging
import os

from PyQt5 import QtWidgets
from PyQt5.QtWebEngineWidgets import QWebEnginePage

from .config_loader import config_sources

logger = logging.getLogger(__name__)


def is_config_input(accepted_types):
    '''True for the simulator's config input (<input type="file" accept=".py">).'''
    return any(t.strip().lower() in ('.py', 'text/x-python') for t in accepted_types)


def load_config_script(path):
    '''JavaScript that loads the config at `path`, and its include() file, into the simulator.'''
    return f'loadConfigTexts({json.dumps(config_sources(path))});'


class AslmSimulatorPage(QWebEnginePage):
    def __init__(self, start_dir='', parent=None):
        super().__init__(parent)
        self.start_dir = start_dir

    def chooseFiles(self, mode, old_files, accepted_types):
        if not is_config_input(accepted_types):
            return super().chooseFiles(mode, old_files, accepted_types)
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self.view(), 'Load mesoSPIM config', self.start_dir,
                                                        'mesoSPIM config (*.py)')
        if path:
            self.start_dir = os.path.dirname(path)
            try:
                self.runJavaScript(load_config_script(path))
            except Exception as e:   # unreadable file: say so instead of loading nothing silently
                logger.exception('ASLM simulator: reading the config failed')
                QtWidgets.QMessageBox.warning(self.view(), 'ASLM scan simulator', f'Could not read {path}:\n{e}')
        return []   # the page gets the files from loadConfigTexts(), not from the <input>
