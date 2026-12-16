"""Offscreen CI. No driver, audio playback or device enumeration."""
import json
from types import SimpleNamespace
import time

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication, QFileDialog

import app
from audio_diagnostics import AudioTelemetry


@pytest.fixture
def live(monkeypatch, tmp_path):
    application = QApplication.instance() or QApplication([])
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    win = app.Window(audio=False)
    win.timer.stop()
    win.audio_device_name = 'DDJ-RB ASIO'
    win.hostapi_name = 'ASIO'
    win.stream = SimpleNamespace(samplerate=44100, channels=4, latency=.006,
                                 blocksize=0, stop=lambda: None, close=lambda: None)
    meter = win.audio_telemetry
    meter.rate = 44100
    meter.first_start = time.perf_counter() - 80.
    meter.min_frames = meter.last_frames = meter.max_frames = 256
    meter.count = 14004
    meter.frames = meter.count * 256
    meter.timings[:] = .001
    meter.max_seconds = .008
    meter.slow_count = 32
    meter.slow_events[:, 0] = np.arange(512) / 10.
    meter.slow_events[:, 1] = .003
    meter.slow_events[:, 2] = 256
    win.show_audio_diagnostics()
    dialog = win.audio_diagnostic_dialog
    dialog.timer.stop()
    try:
        yield win, dialog, meter
    finally:
        dialog.close()
        win.close()
        assert application is not None


def test_250ms_display_does_not_expand_histories_or_render_json(live, monkeypatch):
    win, dialog, meter = live
    assert dialog.details.isHidden() and not dialog.live.isHidden()
    meter.slow_count = 620
    meter.deadline_misses = 7
    meter.underflows = 9
    meter.extra_block_gaps = 3
    meter.peak = .125
    meter.exceptions = 2
    win.last_original = dict(output_pair='MASTER 1/2', frames=264600,
                             channel_peaks=[.00763, .00763, 0., 0.])
    def fail(*args, **kwargs):
        pytest.fail('full snapshot or JSON rewrite on the connected timer')
    with monkeypatch.context() as locked:
        locked.setattr(win, 'audio_diagnostic_snapshot', fail)
        locked.setattr(AudioTelemetry, 'snapshot', fail)
        locked.setattr(dialog, '_maybe_update_details', fail)
        for _ in range(12):
            dialog.refresh()
    assert '7' in dialog.summary.text() and '9' in dialog.summary.text()
    assert '0.125000' in dialog.live.text() and 'MASTER 1/2' in dialog.live.text()
    assert '264600' in dialog.live.text()
    assert len(meter.display_refreshes) >= 12
    assert not any(row[2] for row in meter.display_refreshes)
    assert not dialog.details.toPlainText()


def test_snapshot_is_manual_save_is_fresh_and_disconnect_restores_json(live, tmp_path, monkeypatch):
    win, dialog, meter = live
    dialog.inspect.click()
    shown = json.loads(dialog.details.toPlainText())
    assert shown['connected'] and shown['telemetry']['deadline_misses'] == 0
    assert not dialog.details.isHidden()
    assert meter.display_refreshes[-1][2]
    meter.deadline_misses = 2
    meter.slow_count = 33
    dialog.refresh()
    assert json.loads(dialog.details.toPlainText()) == shown
    path = tmp_path / 'diagnosis.json'
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *a: (str(path), ''))
    dialog.save_report()
    report = json.loads(path.read_text(encoding='utf-8'))
    assert report['telemetry']['deadline_misses'] == 2
    assert len(report['telemetry']['slow_callback_events']) == 33
    assert any(e['manual'] for e in report['telemetry']['diagnostic_refresh_events'])
    win.disconnect_audio()
    dialog.refresh()
    assert dialog.live.isHidden() and dialog.inspect.isHidden()
    assert json.loads(dialog.details.toPlainText())['connected'] is False


def test_refresh_history_bounded_aligned_and_outside_callback():
    meter = AudioTelemetry()
    meter.note_display_refresh(1., 1.1)
    meter.first_start = 50.
    meter.note_display_refresh(49., 51.)
    assert not meter.display_refreshes
    for i in range(600):
        start = 50. + i / 4
        meter.note_display_refresh(start, start + .002, manual=i == 599)
    assert 'diagnostic_refresh_events' not in meter.summary()
    rows = meter.snapshot()['diagnostic_refresh_events']
    assert len(rows) == 512
    assert rows[0]['at_seconds'] == 88 / 4
    assert rows[-1]['at_seconds'] == 599 / 4 and rows[-1]['manual']
    assert rows[-1]['elapsed_ms'] == pytest.approx(2.)
    assert meter.count == meter.deadline_misses == 0


def test_offscreen_cost_of_full_json_tick_and_live_tick(live, capsys):
    """Compare UI work per detail update, not a callback/driver benchmark.

    Legacy approximation uses the same dialog plus the old full snapshot
    and setPlainText path. Exclude the new UI timer history on both sides.
    Only deterministic behavior is gated, never wall time on shared runners.
    """
    win, dialog, meter = live
    samples = {}
    for history in (32, 512):
        meter.slow_count = history
        for label in ('full_json', 'live'):
            dialog.details.setVisible(label == 'full_json')
            timings = []
            for i in range(35):
                meter.count += 43
                meter.frames += 43 * 256
                meter.display_refreshes.clear()
                meter.timings[:] = .001 + (i % 2) * .0001
                start = time.perf_counter()
                if label == 'full_json':
                    # Include the summary but do not compute the percentile twice.
                    dialog.refresh_connections()
                    snapshot = win.audio_diagnostic_snapshot()
                    dialog.summary.setText(str(snapshot['telemetry']['callback_p99_ms']))
                    assert dialog._maybe_update_details(snapshot, now=10000. + history + i)
                else:
                    dialog.refresh()
                end = time.perf_counter()
                if i >= 5:
                    timings.append((end - start) * 1000)
            samples[f'{history}_{label}'] = [round(float(v), 4) for v in
                np.percentile(timings, [50, 95, 100])]
    with capsys.disabled():
        print('C1_UI_MS_MEDIAN_P95_MAX ' + json.dumps(samples), flush=True)
