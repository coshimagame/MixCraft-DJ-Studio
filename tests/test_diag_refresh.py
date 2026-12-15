"""Diagnostics-dialog refresh lightening + slow-callback ring.

Stage B on the real machine showed steady-state deadline misses
while the diagnostics dialog was open; its 250 ms full-JSON
setPlainText is the prime suspect. These tests pin the lighter
refresh, the journal flush condition, and the slow-event ring.
"""
import queue
import time
from types import SimpleNamespace

import numpy as np
import pytest

from audio_diagnostics import AudioTelemetry, DeviceCallback
from engine import Journal


# --- slow-callback ring -------------------------------------------------

def _owner():
    return SimpleNamespace(audio_telemetry=AudioTelemetry())


def test_fast_callbacks_record_no_slow_events():
    owner = _owner()
    cb = DeviceCallback(lambda out, *a: out.fill(0), owner, 44100)
    out = np.zeros((256, 4), dtype=np.float32)
    for _ in range(50):
        cb(out, 256, None, None)
    snap = owner.audio_telemetry.snapshot()
    assert snap['slow_callback_count'] == 0
    assert snap['slow_callback_events'] == []


def test_slow_callback_is_recorded_with_relative_time():
    owner = _owner()

    def slow(out, *a):
        time.sleep(0.004)
        out.fill(0)

    cb = DeviceCallback(slow, owner, 44100)
    out = np.zeros((256, 4), dtype=np.float32)
    cb(out, 256, None, SimpleNamespace(output_underflow=False))
    snap = owner.audio_telemetry.snapshot()
    assert snap['slow_callback_count'] == 1
    (event,) = snap['slow_callback_events']
    assert event['at_seconds'] == pytest.approx(0.0, abs=0.01)
    assert event['elapsed_ms'] > 2.0
    assert event['frames'] == 256
    assert event['status'] is True


def test_slow_ring_wraps_and_snapshot_stays_chronological():
    meter = AudioTelemetry()
    total = len(meter.slow_events) + 10
    for i in range(total):
        row = meter.slow_events[meter.slow_count % len(meter.slow_events)]
        row[:] = (float(i), 0.01, 256, 0)
        meter.slow_count += 1
    snap = meter.snapshot()
    assert snap['slow_callback_count'] == total
    events = snap['slow_callback_events']
    assert len(events) == len(meter.slow_events)
    ats = [e['at_seconds'] for e in events]
    assert ats == sorted(ats)
    assert ats[0] == 10.0 and ats[-1] == total - 1


# --- journal flush condition ---------------------------------------------

class _CountingFile:
    def __init__(self):
        self.writes = []
        self.flushes = 0

    def write(self, text):
        self.writes.append(text)

    def flush(self):
        self.flushes += 1


def test_journal_flushes_only_when_it_wrote(tmp_path):
    journal = Journal(tmp_path / 'session.jsonl')
    journal.file.close()
    journal.file = _CountingFile()
    engine = SimpleNamespace(events=queue.SimpleQueue())
    journal.drain(engine)
    journal.drain(engine)
    assert journal.file.flushes == 0
    engine.events.put({'type': 'play', 'deck': 0})
    journal.drain(engine)
    assert len(journal.file.writes) == 1
    assert journal.file.flushes == 1
    journal.drain(engine)
    assert journal.file.flushes == 1


# --- diagnostics dialog details refresh ----------------------------------

@pytest.fixture(scope='module')
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _dialog(qapp):
    from audio_diagnostic_ui import AudioDiagnosticDialog
    dialog = AudioDiagnosticDialog.__new__(AudioDiagnosticDialog)
    from PySide6.QtWidgets import QPlainTextEdit, QDialog
    QDialog.__init__(dialog)
    dialog.details = QPlainTextEdit(dialog)
    dialog._details_text = None
    dialog._details_updated_at = None
    return dialog


def test_details_update_at_most_once_per_second(qapp):
    dialog = _dialog(qapp)
    assert dialog._maybe_update_details({'a': 1}, now=100.0) is True
    # Changed content inside the 1 s window: no re-render.
    assert dialog._maybe_update_details({'a': 2}, now=100.25) is False
    assert '"a": 1' in dialog.details.toPlainText()
    # After 1 s the changed content lands.
    assert dialog._maybe_update_details({'a': 2}, now=101.0) is True
    assert '"a": 2' in dialog.details.toPlainText()


def test_details_not_reset_when_unchanged(qapp):
    dialog = _dialog(qapp)
    assert dialog._maybe_update_details({'a': 1}, now=0.0) is True
    assert dialog._maybe_update_details({'a': 1}, now=5.0) is False
    assert dialog._maybe_update_details({'a': 1}, now=10.0) is False


def test_details_scroll_position_preserved(qapp):
    dialog = _dialog(qapp)
    dialog.resize(400, 200)
    dialog.show()
    big = {'rows': list(range(500))}
    assert dialog._maybe_update_details(big, now=0.0) is True
    bar = dialog.details.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    position = bar.value()
    big2 = {'rows': list(range(500)), 'extra': 1}
    assert dialog._maybe_update_details(big2, now=2.0) is True
    assert bar.value() == position
    dialog.hide()
