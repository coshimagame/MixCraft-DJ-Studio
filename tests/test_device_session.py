"""Windows CI only: exercise the real window with inert paired endpoints."""
import json
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

import app


@pytest.fixture
def rig(monkeypatch, tmp_path):
    application = QApplication.instance() or QApplication([])
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    window = app.Window()
    events = []
    devices = [dict(name='DDJ-RB', hostapi=0, max_input_channels=0,
                    max_output_channels=2) for _ in range(2)]
    fake = SimpleNamespace(fail=None, callbacks=[], blocks=[],
        query_hostapis=lambda: [dict(name='Windows WASAPI', default_output_device=0)],
        query_devices=lambda: devices, WasapiSettings=lambda **kw: kw)

    def event(action, device):
        events.append((action, device))
        if fake.fail == (action, device):
            raise OSError('simulated failure')

    def factory(device, callback, **settings):
        event('open', device)
        fake.callbacks.append(callback)

        def start():
            block = np.full((32, 2), np.nan, np.float32)
            callback(block, len(block), None, None)
            fake.blocks.append(block)
            event('start', device)

        return SimpleNamespace(start=start, stop=lambda: event('stop', device),
                               close=lambda: event('close', device), latency=0.01)

    fake.OutputStream = factory
    monkeypatch.setattr(app, 'sd', fake)
    yield window, fake, events
    window.close()
    assert application is not None


def test_pair_starts_muted_then_publishes_together(rig):
    window, fake, events = rig
    window.start_audio()
    assert window.audio_mode == 'paired'
    assert events == [('open', 0), ('open', 1), ('start', 0), ('start', 1)]
    assert len(fake.blocks) == 2 and all(np.all(block == 0) for block in fake.blocks)
    assert window.engine.frame == 0
    fake.callbacks[0](np.empty((32, 2), np.float32), 32, None, None)
    assert window.engine.frame == 32
    window.show_audio_diagnostics()
    buttons = window.audio_diagnostic_dialog.connection_buttons
    assert not buttons['Scan outputs'].isEnabled() and not buttons['Connect audio'].isEnabled()
    assert buttons['Disconnect audio'].isEnabled()
    window.disconnect_audio()
    assert events[4:] == [('stop', 1), ('close', 1), ('stop', 0), ('close', 0)]
    records = [json.loads(line) for line in (window.data_dir / 'device-lifecycle.jsonl')
               .read_text(encoding='utf-8').splitlines()]
    for action, index in events:
        matching = [row for row in records if row['operation'] == 'audio.' + action
                    and row['device'] == index]
        assert [row['phase'] for row in matching] == ['begin', 'complete']
        for row in matching:
            assert row['name'] == 'DDJ-RB' and row['hostapi'] == 'Windows WASAPI'
            assert row['role'] == ('master', 'cue')[index]


@pytest.mark.parametrize('failure, expected', [
    (('open', 1), [('close', 0)]),
    (('start', 0), [('start', 0), ('close', 1), ('stop', 0), ('close', 0)]),
    (('start', 1), [('start', 0), ('start', 1), ('stop', 1), ('close', 1), ('stop', 0), ('close', 0)]),
])
def test_partial_pair_cannot_consume_audio_or_double_close(rig, failure, expected):
    window, fake, events = rig
    fake.fail = failure
    window.start_audio()
    assert window.stream is window.cue_stream is None
    assert not window._cue_live and window.audio_diag['outcome'] == 'silent'
    for callback in fake.callbacks:
        output = np.full((32, 2), np.nan, np.float32)
        callback(output, len(output), None, None)
        assert np.all(output == 0)
    assert window.engine.frame == 0
    window.disconnect_audio()
    window.close()
    assert events == [('open', 0), ('open', 1)] + expected


@pytest.mark.parametrize('phase', ['begin', 'complete'])
def test_failed_start_record_closes_every_handle_and_blocks_scans(rig, phase):
    window, fake, events = rig
    write = window.device_journal.write

    def fail(operation, step, token, **details):
        if (operation, step) == ('audio.start', phase):
            raise OSError('disk full')
        write(operation, step, token, **details)

    window.device_journal.write = fail
    window.start_audio()
    fake.query_devices = lambda: pytest.fail('unexpected rescan')
    window.refresh_audio_devices()
    window.start_audio()
    assert window.audio_diagnostic_snapshot()['reconnect_blocked']
    expected = [('open', 0), ('open', 1)]
    if phase == 'complete':
        expected.append(('start', 0))
    expected.append(('close', 1))
    if phase == 'complete':
        expected.append(('stop', 0))
    assert events == expected + [('close', 0)]


@pytest.mark.parametrize('attribute, index, teardown', [
    ('samplerate', 1, [('close', 1), ('close', 0)]),
    ('latency', 0, [('start', 0), ('start', 1), ('stop', 1), ('close', 1),
                    ('stop', 0), ('close', 0)]),
])
def test_endpoint_metadata_failure_retires_both_streams(rig, attribute, index, teardown):
    window, fake, events = rig
    factory = fake.OutputStream

    class Broken(SimpleNamespace):
        def __getattribute__(self, key):
            if key == attribute:
                raise OSError('metadata unavailable')
            return super().__getattribute__(key)

    def wrapped(device, **kwargs):
        endpoint = factory(device=device, **kwargs)
        return Broken(**vars(endpoint)) if device == index else endpoint

    fake.OutputStream = wrapped
    window.start_audio()
    assert window.stream is window.cue_stream is None
    assert not window._cue_live and not window._audio_on_rb
    assert window.audio_diag['outcome'] == 'silent'
    assert 'metadata unavailable' in window.status.text()
    for callback in fake.callbacks:
        output = np.full((32, 2), np.nan, np.float32)
        callback(output, len(output), None, None)
        assert np.all(output == 0)
    assert window.engine.frame == 0
    window.disconnect_audio()
    assert events == [('open', 0), ('open', 1)] + teardown


@pytest.mark.parametrize('connecting', ['audio', 'midi'])
def test_busy_connection_rejects_recording_and_audition(rig, monkeypatch, connecting):
    window, fake, events = rig
    window.start_audio()
    window.show_audio_diagnostics()
    dialog = window.audio_diagnostic_dialog
    monkeypatch.setattr(app, 'WavRecorder', lambda: pytest.fail('unexpected recorder'))
    with monkeypatch.context() as busy:
        if connecting == 'audio':
            busy.setattr(window, '_audio_busy', True)
        else:
            busy.setattr(window.midi, '_connecting', True)
        dialog.refresh_connections()
        assert not dialog.play.isEnabled()
        window.toggle_recording()
        dialog.start_original()
        expected = app.i18n.tr('device_change_busy', window.lang)
        assert window.status.text() == dialog.message.text() == expected
        assert not window._recording and not window.rec_button.isChecked()
        assert dialog.future is None and not window._diagnostic_busy
    dialog.refresh_connections()
    assert dialog.play.isEnabled()


def test_audition_and_recording_are_mutually_exclusive(rig, monkeypatch):
    window, fake, events = rig
    window.start_audio()
    window.show_audio_diagnostics()
    dialog = window.audio_diagnostic_dialog
    monkeypatch.setattr(app, 'WavRecorder', lambda: pytest.fail('unexpected recorder'))
    with monkeypatch.context() as busy:
        busy.setattr(window, '_diagnostic_busy', True)
        window.toggle_recording()
        assert not window._recording
        assert window.status.text() == app.i18n.tr('original_busy', window.lang)
    with monkeypatch.context() as busy:
        busy.setattr(window, '_recording', True)
        dialog.start_original()
        assert dialog.future is None and not window._diagnostic_busy
        assert dialog.message.text() == app.i18n.tr('recording_busy', window.lang)


def test_failed_audition_submit_releases_busy_flag(rig, monkeypatch):
    window, fake, events = rig
    window.start_audio()
    window.show_audio_diagnostics()
    dialog = window.audio_diagnostic_dialog
    window.stream.active = True
    window.stream.samplerate = 48000
    def fail(*args):
        raise RuntimeError('pool unavailable')
    with monkeypatch.context() as setup:
        setup.setattr(window.decks[0].wave, 'track', SimpleNamespace(path='unused'))
        setup.setattr(window.pool, 'submit', fail)
        dialog.start_original()
    assert dialog.message.text() == 'pool unavailable'
    assert dialog.future is None and not window._diagnostic_busy
    assert dialog.play.isEnabled()


def test_double_failure_reaches_status_and_diagnostics(rig):
    window, fake, events = rig
    fake.fail = ('open', 1)
    write = window.device_journal.write
    def fail(operation, phase, token, **details):
        if phase == 'error':
            raise OSError('disk full')
        write(operation, phase, token, **details)
    window.device_journal.write = fail
    window.start_audio()
    report = window.audio_diagnostic_snapshot()
    assert 'simulated failure' in window.status.text()
    assert 'simulated failure' in report['device_operation_error']
    assert 'disk full' in report['device_log_failure']
    assert report['reconnect_blocked']
    assert events == [('open', 0), ('open', 1), ('close', 0)]


@pytest.mark.parametrize('failure', ['write', 'raised'])
def test_master_latency_and_report_failure_keep_original_error(rig, monkeypatch, failure):
    window, fake, events = rig
    factory = fake.OutputStream
    report_file = window.data_dir / app.AUDIO_DIAG_FILENAME
    report_file.parent.mkdir(exist_ok=True, parents=True)
    report_file.write_text('{"outcome": "opened"}', encoding='utf-8')
    saved = []

    class BadLatency(SimpleNamespace):
        @property
        def latency(self):
            raise OSError('master latency unavailable')

    def open_endpoint(device, **settings):
        stream = factory(device=device, **settings)
        return BadLatency(**vars(stream)) if device == 0 else stream

    fake.OutputStream = open_endpoint
    if failure == 'raised':
        def fail_save(directory, diag):
            saved.append(diag['outcome'])
            raise OSError('injected save failure')
        monkeypatch.setattr(app, 'save_audio_diagnostics', fail_save)
    else:
        write = app.Path.write_text
        def fail_write(path, text, *args, **kwargs):
            if path == report_file:
                saved.append(json.loads(text)['outcome'])
                raise OSError('injected save failure')
            return write(path, text, *args, **kwargs)
        monkeypatch.setattr(app.Path, 'write_text', fail_write)

    window.start_audio()
    assert not window._audio_starting and not window._audio_busy
    assert window.stream is window.cue_stream is None
    assert not window._cue_live and window.engine.frame == 0
    assert all(np.all(block == 0) for block in fake.blocks)
    assert saved == ['silent']
    assert 'master latency unavailable' in window.status.text()
    snapshot = window.audio_diagnostic_snapshot()
    assert snapshot['startup_error'] == 'master latency unavailable'
    assert snapshot['diagnostic_save_error'] == 'injected save failure'
    assert snapshot['device_log_failure'] is None
    monkeypatch.setattr(app, 'copy_audio_diagnostics',
                        lambda *args: pytest.fail('stale report copied'))
    messages = []
    monkeypatch.setattr(app.QMessageBox, 'information',
                        lambda parent, title, msg: messages.append(msg))
    window.export_diagnostics()
    assert messages == [app.i18n.tr('diag_unsaved', window.lang)]
    window.disconnect_audio()
    assert events == [('open', 0), ('open', 1), ('start', 0), ('start', 1),
                      ('stop', 1), ('close', 1), ('stop', 0), ('close', 0)]
