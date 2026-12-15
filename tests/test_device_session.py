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
