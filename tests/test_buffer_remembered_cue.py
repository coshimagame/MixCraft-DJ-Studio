"""2026-12-16 follow-ups after the PR #27 real-machine remeasure.

Real machine: DDJ-RB ASIO 44.1 kHz/256, two decks playing —
46 deadline overruns, p99/max 5.22/31.91 ms, audible wobble and
a short beep when adjusting values. Offline findings pinned here:

- ASIO opens request 512 frames explicitly (host-selected landed
  on 256); a refusal fails visibly, never silently retries.
- The last chosen output is remembered and shown pre-selected
  WITHOUT touching a device at startup (isolation unchanged);
  connecting re-verifies name/host/channels against a fresh
  inventory and opens nothing when the identity is absent or
  ambiguous.
- Waveform column rasterisation is pixel-identical to the old
  RGBA build (the uint32 packing is a speed change only).
- The fader-side CUE lamp follows the same monitor state as the
  deck strip's MONITOR chip, per deck, both may be lit.
"""
import json
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
import pytest
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

import app as appmod


@pytest.fixture(scope='module')
def _qapp():
    return QApplication.instance() or QApplication([])


HOSTS = [dict(name='MME', default_output_device=0),
         dict(name='Windows WASAPI', default_output_device=0),
         dict(name='ASIO', default_output_device=-1)]


def _device(name, hostapi, channels=2):
    return dict(name=name, hostapi=hostapi,
                max_input_channels=0, max_output_channels=channels)


class _FakeStream:
    samplerate = 44100.0
    blocksize = 512
    channels = 4
    latency = 0.0116

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


class _FakeSD:
    def __init__(self, devices):
        self._devices = devices
        self.calls = []

    @staticmethod
    def WasapiSettings(exclusive=False):
        return ('wasapi', bool(exclusive))

    @staticmethod
    def AsioSettings(channel_selectors):
        return ('asio', tuple(channel_selectors))

    def query_hostapis(self):
        return HOSTS

    def query_devices(self, device=None, kind=None):
        if device is not None:
            return self._devices[device]
        if kind == 'output':
            return self._devices[0]
        return self._devices

    def OutputStream(self, **kwargs):
        self.calls.append(kwargs)
        return _FakeStream()


def _window(monkeypatch, tmp_path, remembered=None):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    if remembered is not None:
        data = tmp_path / 'MixCraftDJStudio'
        data.mkdir(parents=True, exist_ok=True)
        (data / 'settings.json').write_text(
            json.dumps({'audio_output': remembered}), encoding='utf-8')
    return appmod.Window(audio=False)


REMEMBERED = dict(name='DDJ-RB ASIO', host='ASIO', channels=4)


def test_remembered_output_preselected_without_backend(
        _qapp, monkeypatch, tmp_path):
    monkeypatch.setattr(appmod, 'sd', None)
    win = _window(monkeypatch, tmp_path, REMEMBERED)
    try:
        # Shown pre-selected from settings alone; construction
        # imported/enumerated/connected nothing.
        assert appmod.sd is None
        assert win.devices.currentData() == (
            'remembered', 'DDJ-RB ASIO', 'ASIO', 4)
        assert win.devices.currentText() == 'DDJ-RB ASIO / ASIO'
        assert win.stream is None
    finally:
        win.close()


def test_remembered_output_connects_at_512_without_scan(
        _qapp, monkeypatch, tmp_path):
    win = _window(monkeypatch, tmp_path, REMEMBERED)
    fake = _FakeSD([_device('Speakers', 0),
                    _device('DDJ-RB ASIO', 2, channels=4)])
    monkeypatch.setattr(appmod, 'sd', fake)
    try:
        win.start_audio()   # no refresh_audio_devices() first
        assert win.audio_mode == 'single4' and win._cue_live
        assert len(fake.calls) == 1
        call = fake.calls[0]
        assert call['device'] == 1
        assert call['samplerate'] == 44100
        assert call['blocksize'] == 512
        assert call['channels'] == 4
        # Status reports the actual block/latency.
        status = win._status_fn(win.lang)
        assert '512' in status and '12' in status
        # The choice stays remembered for the next launch.
        saved = json.loads(
            (win.data_dir / 'settings.json').read_text(encoding='utf-8'))
        assert saved['audio_output'] == REMEMBERED
    finally:
        win.disconnect_audio()
        win.close()


def test_remembered_output_missing_opens_nothing(
        _qapp, monkeypatch, tmp_path):
    win = _window(monkeypatch, tmp_path, REMEMBERED)
    fake = _FakeSD([_device('Speakers', 0),
                    _device('Headphones', 1)])
    monkeypatch.setattr(appmod, 'sd', fake)
    try:
        win.start_audio()
        assert fake.calls == []          # nothing opened, no fallback
        assert win.stream is None
        assert '見つからない' in win.status.text()
        assert win.audio_diag['outcome'] == 'silent'
    finally:
        win.close()


def test_remembered_output_ambiguous_opens_nothing(
        _qapp, monkeypatch, tmp_path):
    win = _window(monkeypatch, tmp_path, REMEMBERED)
    fake = _FakeSD([_device('DDJ-RB ASIO', 2, channels=4),
                    _device('DDJ-RB ASIO', 2, channels=4)])
    monkeypatch.setattr(appmod, 'sd', fake)
    try:
        win.start_audio()
        assert fake.calls == []
        assert win.stream is None
    finally:
        win.close()


def test_scan_resolves_remembered_row(_qapp, monkeypatch, tmp_path):
    win = _window(monkeypatch, tmp_path, REMEMBERED)
    fake = _FakeSD([_device('Speakers', 0),
                    _device('DDJ-RB ASIO', 2, channels=4)])
    monkeypatch.setattr(appmod, 'sd', fake)
    try:
        win.refresh_audio_devices()
        assert win.devices.currentData() == 1
        assert win.devices.currentText() == 'DDJ-RB ASIO / ASIO'
    finally:
        win.close()


def test_explicit_selection_is_remembered(_qapp, monkeypatch, tmp_path):
    win = _window(monkeypatch, tmp_path)
    fake = _FakeSD([_device('Speakers', 0),
                    _device('DDJ-RB ASIO', 2, channels=4)])
    monkeypatch.setattr(appmod, 'sd', fake)
    try:
        win.refresh_audio_devices()
        win.devices.setCurrentIndex(win.devices.findData(1))
        saved = json.loads(
            (win.data_dir / 'settings.json').read_text(encoding='utf-8'))
        assert saved['audio_output'] == REMEMBERED
    finally:
        win.close()


def test_wave_columns_image_pixels_unchanged(_qapp):
    cols = np.linspace(0, 1, 64, dtype=np.float32)
    image = appmod._wave_columns_image(cols, 21, 10, 8, 32, minimum=1)
    assert image.format() == QImage.Format.Format_RGBA8888
    # Played side: opaque ink; ahead side: ghost alpha, same RGB.
    centre_played = image.pixelColor(31, 10)
    centre_ahead = image.pixelColor(32, 10)
    assert (centre_played.red(), centre_played.green(),
            centre_played.blue(), centre_played.alpha()) == (34, 43, 28, 255)
    assert (centre_ahead.red(), centre_ahead.green(),
            centre_ahead.blue(), centre_ahead.alpha()) == (34, 43, 28, 100)
    # Outside the column radius: fully transparent.
    assert image.pixelColor(0, 0).alpha() == 0


def test_cue_lamp_follows_monitor_state(_qapp, monkeypatch, tmp_path):
    win = _window(monkeypatch, tmp_path)
    try:
        lamps = [deck.cue_lamp for deck in win.decks]
        assert [lamp.text() for lamp in lamps] == ['○ CUE', '○ CUE']
        win.toggle_monitor(0)
        assert lamps[0].text() == '● CUE'
        assert lamps[1].text() == '○ CUE'
        # The deck strip chip agrees with the lamp.
        assert win.decks[0].monitor_on is True
        win.toggle_monitor(1)   # both may be monitored at once
        assert [lamp.text() for lamp in lamps] == ['● CUE', '● CUE']
        win.toggle_monitor(0)
        assert lamps[0].text() == '○ CUE'
        assert lamps[1].text() == '● CUE'
        # The lamp sits in the fader box, above the fader.
        for deck in win.decks:
            layout = deck.fader_box.layout()
            widgets = [layout.itemAt(i).widget()
                       for i in range(layout.count())]
            assert widgets.index(deck.cue_lamp) < widgets.index(deck.volume)
    finally:
        win.close()
