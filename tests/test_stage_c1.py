"""Isolated CI only. No real outputs, MIDI backend, or driver calls."""
from concurrent.futures import Future
from types import SimpleNamespace
import json
import wave

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

import app
import audio_diagnostics as diag
from tools.make_c1_reference import write_reference


@pytest.fixture
def reference(tmp_path):
    path = tmp_path / 'c1.wav'
    write_reference(path)
    return path


def test_reference_is_bounded_and_identifiable(reference):
    with pytest.raises(FileExistsError):
        write_reference(reference)
    with wave.open(str(reference), 'rb') as wav:
        assert wav.getparams()[:4] == (2, 2, 44100, 264600)
        samples = np.frombuffer(wav.readframes(264600), '<i2').reshape(-1, 2)
    allowed = np.zeros_like(samples, dtype=bool)
    for second, lane, hz in [(1, 0, 440), (3, 1, 660), (4, 1, 660)]:
        span = slice(second * 44100, second * 44100 + 22050)
        allowed[span, lane] = True
        x = samples[span, lane].astype(float)
        assert x[0] == x[-1] == 0 and 990 <= np.abs(x).max() <= 1000
        assert np.argmax(np.abs(np.fft.rfft(x))) * 2 == hz
    assert not samples[~allowed].any()


@pytest.fixture
def session(monkeypatch, tmp_path, reference):
    application = QApplication.instance() or QApplication([])
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    window = app.Window(audio=False)
    window.loaded(0, app.load_track(reference), '')
    window.engine.apply_pending()
    window.stream = SimpleNamespace(active=True, channels=4, samplerate=44100,
                                    blocksize=256, latency=.006, stop=lambda: None,
                                    close=lambda: None)
    window.show_audio_diagnostics()
    dialog = window.audio_diagnostic_dialog
    future = Future()
    monkeypatch.setattr(window.pool, 'submit', lambda *args: future)
    try:
        yield window, dialog, future, diag.prepare_original(reference, 44100)
    finally:
        dialog.close()
        window.close()
        assert application is not None


@pytest.mark.parametrize('bus', [0, 2])
def test_c1_full_path_with_final_partial_block(session, bus):
    win, dialog, future, original = session
    dialog.bus.setCurrentIndex(bus // 2)
    dialog.start_original()
    assert not dialog.bus.isEnabled() and not dialog.deck.isEnabled()
    assert dialog.stop.isEnabled() and dialog.level.isEnabled()
    assert not dialog.play.isEnabled()
    future.set_result(original)
    dialog.refresh()
    assert win.diagnostic_original is original
    assert not dialog.bus.isEnabled() and not dialog.deck.isEnabled()
    cb = diag.DeviceCallback(lambda *args: pytest.fail('unexpected DJ processing'), win, 44100)
    output = np.full((1034 * 256, 4), np.nan, np.float32)
    for block in output.reshape(-1, 256, 4):
        cb(block, 256, None, None)
    expected = np.zeros_like(output)
    expected[:264600, bus:bus+2] = original.audio * .25
    np.testing.assert_array_equal(output, expected)
    assert win.audio_telemetry.exceptions == 0
    dialog.refresh()
    assert dialog.bus.isEnabled() and dialog.deck.isEnabled()
    snap = json.loads(json.dumps(win.audio_diagnostic_snapshot()))
    assert snap['original'] is None
    receipt = snap['last_completed_original']
    assert receipt['output_pair'] == ('MASTER 1/2' if bus == 0 else 'CUE 3/4')
    np.testing.assert_array_equal(receipt['channel_peaks'], np.max(np.abs(expected), axis=0))
    assert receipt['frames'] == 264600 and not receipt['physical_output_verified']
    dialog.start_original()
    assert win.audio_diagnostic_snapshot()['last_completed_original'] is None


@pytest.mark.parametrize('change', ['stream', 'generation', 'channels', 'inactive',
                                    'deck', 'bus', 'track', 'stop', 'escape', 'disconnect'])
def test_stale_decode_cannot_start(session, change):
    win, dialog, future, original = session
    dialog.bus.setCurrentIndex(1)
    assert future.set_running_or_notify_cancel()
    dialog.start_original()
    if change == 'stream':
        win.stream = SimpleNamespace(**vars(win.stream))
    elif change == 'generation':
        win._audio_generation = 1
    elif change == 'channels':
        win.stream.channels = 2
    elif change == 'inactive':
        win.stream.active = False
    elif change == 'deck':
        dialog.deck.setCurrentIndex(1)
    elif change == 'bus':
        dialog.bus.setCurrentIndex(0)
    elif change == 'track':
        win.decks[0].wave.track = None
    elif change == 'stop':
        dialog.stop.click()
    elif change == 'escape':
        dialog.reject()
    else:
        win.disconnect_audio()
    future.set_result(original)
    dialog.refresh()
    assert dialog.future is None and win.diagnostic_original is None
    assert not win._diagnostic_busy and dialog.bus.isEnabled()
    assert not win.audio_diagnostic_snapshot()['last_completed_original']


def test_stop_while_rendering_silences_in_flight_block(session, monkeypatch):
    win, dialog, future, original = session
    dialog.start_original()
    future.set_result(original)
    dialog.refresh()
    original.position = 50000
    render = original.render

    def interrupt(out):
        render(out)
        assert out.any()
        dialog.stop_original()

    monkeypatch.setattr(original, 'render', interrupt)
    out = np.empty((256, 4), np.float32)
    diag.DeviceCallback(win.callback_cue4, win, 44100)(out, 256, None, None)
    assert not out.any() and not win.audio_telemetry.exceptions
    assert win.diagnostic_original is None and win.last_original is None


def test_start_gap_is_separate_from_elapsed_and_uses_previous_frames(monkeypatch):
    owner = SimpleNamespace(audio_telemetry=diag.AudioTelemetry())
    times = iter([10., 10.0005, 10.005, 10.0055, 10.03, 10.0305])
    monkeypatch.setattr(diag, 'time', SimpleNamespace(perf_counter=lambda: next(times)))
    cb = diag.DeviceCallback(lambda out, *args: out.fill(0), owner, 48000)
    for frames in (240, 480, 960):
        cb(np.empty((frames, 4), np.float32), frames, None, None)
    snap = owner.audio_telemetry.snapshot()
    assert snap['callback_p99_window'] == 3
    assert snap['extra_block_gap_count'] == 1
    assert snap['max_extra_gap_at_seconds'] == pytest.approx(.03)
    assert snap['max_extra_callback_start_gap_ms'] == pytest.approx(15)
    assert snap['deadline_misses'] == snap['output_underflows'] == 0


@pytest.mark.parametrize('change', ['name', 'host', 'channels', 'gone', 'rescan', 'same'])
def test_scanned_endpoint_is_checked_before_open(monkeypatch, tmp_path, change):
    application = QApplication.instance() or QApplication([])
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    devices = [dict(name='DDJ-RB ASIO', hostapi=0, max_input_channels=0,
                    max_output_channels=4)]
    calls = []

    def open_fake(**opts):
        calls.append(opts)
        return SimpleNamespace(latency=.01, active=True, samplerate=44100, channels=4,
                               start=lambda: None, stop=lambda: None, close=lambda: None)

    monkeypatch.setattr(app, 'sd', SimpleNamespace(
        query_devices=lambda: devices, OutputStream=open_fake,
        query_hostapis=lambda: [dict(name=host, default_output_device=0)
                                for host in ('ASIO', 'Windows WASAPI')]))
    win = app.Window(audio=False)
    try:
        win.refresh_audio_devices()
        win.devices.setCurrentIndex(2)
        assert win.devices.currentData() == 0
        if change == 'gone':
            devices.clear()
        elif change == 'channels':
            devices[0]['max_output_channels'] = 2
        elif change == 'host':
            devices[0]['hostapi'] = 1
        elif change in ('name', 'rescan'):
            devices[0]['name'] = 'Other ASIO'
        if change == 'rescan':
            win.refresh_audio_devices()
        win.start_audio()
        if change == 'same':
            assert len(calls) == 1 and calls[0]['channels'] == 4
            assert win.audio_mode == 'single4'
        else:
            assert not calls and win.stream is None and win.devices.currentIndex() == -1
            assert win.status.text() == app.i18n.tr('output_changed', win.lang)
            if change != 'rescan':
                assert win.audio_diagnostic_snapshot()['startup_error'] == win.status.text()
            win.start_audio()
            assert not calls  # Blank selection must not mean system default.
    finally:
        win.close()
        assert application is not None


def test_escape_during_playback(session):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    win, dialog, future, original = session
    dialog.start_original()
    future.set_result(original)
    dialog.refresh()
    assert win.diagnostic_original is original
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    assert not dialog.isVisible() and not dialog.timer.isActive()
    assert not win._diagnostic_busy and win.diagnostic_original is None
    assert win.last_original is None


def test_bad_output_cannot_produce_a_success_receipt(session):
    win, dialog, future, original = session
    dialog.bus.setCurrentIndex(1)
    dialog.start_original()
    future.set_result(original)
    dialog.refresh()
    original.position = len(original.audio) - 10
    out = np.full((256, 2), np.nan, np.float32)
    diag.DeviceCallback(win.callback_cue4, win, 44100)(out, 256, None, None)
    assert not out.any() and win.audio_telemetry.exceptions == 1
    dialog.refresh()
    assert win.last_original is None and not win._diagnostic_busy
    assert dialog.bus.isEnabled() and win.diagnostic_original is None
