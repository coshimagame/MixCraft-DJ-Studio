"""Windows CI only: exercise the real observation loop without opening devices."""
import json
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize('action,reason', [('button', 'button'), ('escape', 'settings'),
                                            ('close', 'settings'), ('main', 'main')])
def test_cancel_is_accessible_and_never_a_pass(tmp_path, action, reason):
    # Keep QApplication, the exception hook and the isolated profile private.
    # The same import guard as the real observer is installed before Qt.
    root = Path(__file__).resolve().parents[1]
    code = r"""
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import startup_guard
startup_guard.install()
from tools import check_disconnected_window as check
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton, QAbstractButton
action = sys.argv[2]
check.__file__ = str(Path(sys.argv[3]) / 'tools' / 'check_disconnected_window.py')
sys.argv = [check.__file__]
prepare = check.prepare_observation
def observed(window, abort):
    dialog = prepare(window, abort)
    def cancel():
        dialog.refresh()
        stop = dialog.findChild(QPushButton, 'abortStageA')
        assert stop.isVisible() and stop.isEnabled()
        assert not window.centralWidget().isEnabled()
        assert [button for button in dialog.findChildren(QAbstractButton)
                if button.isEnabled()] == [stop]
        if action == 'button':
            QTest.mouseClick(stop, Qt.MouseButton.LeftButton)
        elif action == 'escape':
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
        elif action == 'close':
            dialog.close()
        else:
            window.close()
    QTimer.singleShot(50, cancel)
    return dialog
check.prepare_observation = observed
sys.exit(check.main())
"""
    process = subprocess.run([sys.executable, '-I', '-c', code, str(root), action, str(tmp_path)],
                             capture_output=True, timeout=30)
    assert process.returncode == 1, process.stderr[-1000:]
    reports = list(tmp_path.glob('artifacts/stage-a/run-*/result.json'))
    assert len(reports) == 1, process.stderr[-1000:]
    report = json.loads(reports[0].read_text(encoding='utf-8'))
    assert report['stage'] == 'aborted' and report['aborted'] == reason, (report, process.stderr[-1000:])
    assert not report['ok'] and report['close_complete'] and not report['close_failed']
    assert report['devices'] == dict(active=True, blocked_attempts=[], loaded_modules=[])
    assert not any(report[key] for key in ('audio_attempted', 'audio_stream', 'midi_backend',
                                           'callbacks', 'device_journal'))
