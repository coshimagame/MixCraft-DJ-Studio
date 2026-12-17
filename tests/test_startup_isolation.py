"""GUI integration for the isolated CI runner, under conftest's hardware guard."""
from PySide6.QtWidgets import QApplication
import os
from pathlib import Path
import pytest
import app as appmod


@pytest.fixture
def window(monkeypatch, tmp_path):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    qapp = QApplication.instance() or QApplication([])
    win = appmod.Window(audio=True)  # legacy argument must not bypass isolation
    yield win
    win.close()


def test_boot_tick_settings_and_close_stay_disconnected(window):
    # Use the production stylesheet for CI evidence; do not inherit the
    # runner's default white Qt theme or its 800px offscreen desktop size.
    window.setStyleSheet(appmod.STYLE)
    window.resize(1440, 1000)
    assert appmod.sd is None
    assert window.midi.backend is None
    for _ in range(10):
        window.tick()
    window.show_audio_diagnostics()
    window.audio_diagnostic_dialog.refresh()
    evidence = os.environ.get('MIXABLE_CI_EVIDENCE')
    if evidence:
        directory = Path(evidence)
        directory.mkdir(parents=True, exist_ok=True)
        assert window.grab().save(str(directory / 'disconnected-window.png'))
        assert window.audio_diagnostic_dialog.grab().save(str(directory / 'disconnected-settings.png'))
    window.audio_diagnostic_dialog.stop_original()
    window.audio_diagnostic_dialog.close()
    assert appmod.sd is None
    assert window.midi.backend is None
    assert window.stream is None


def test_export_does_not_even_import_backend(window, monkeypatch):
    def forbidden():
        pytest.fail('diagnostic export attempted to connect')
    monkeypatch.setattr(window, 'start_audio', forbidden)
    monkeypatch.setattr(appmod.QMessageBox, 'information', lambda *a: None)
    window.export_diagnostics()
    assert appmod.sd is None


def test_close_failure_blocks_manual_reopen(window, monkeypatch):
    events = []
    class Stream:
        def stop(self):
            events.append('stop')
            raise RuntimeError('stop failed')
        def close(self):
            events.append('close')
    window.stream = Stream()
    window.disconnect_audio()
    monkeypatch.setattr(window, '_ensure_audio_backend', lambda: pytest.fail('must not reopen'))
    window.start_audio()
    assert events == ['stop', 'close']
    assert window._audio_close_failed


def test_import_failure_is_reported_without_timer_retry(window, monkeypatch):
    calls = []
    def fail():
        calls.append('import')
        raise OSError('backend unavailable')
    monkeypatch.setattr(appmod, '_import_audio_backend', fail)
    window.start_audio()
    for _ in range(10):
        window.tick()
    assert calls == ['import']
    assert 'backend unavailable' in window.status.text()
    assert window.stream is None


def test_enumeration_failure_never_opens_default_output(window, monkeypatch):
    class BrokenInventory:
        def query_hostapis(self):
            raise OSError('enumeration failed')
        def OutputStream(self, **kwargs):
            pytest.fail('failed inventory must not fall back to another driver')
    monkeypatch.setattr(appmod, 'sd', BrokenInventory())
    window.start_audio()
    assert window.stream is None
    assert 'enumeration failed' in window.status.text()


def test_uncertain_factory_cleanup_blocks_connection(window, monkeypatch):
    from device_journal import DeviceCleanupError
    resource = object()
    def fail(*args, **kwargs):
        raise DeviceCleanupError(resource, OSError('close failed'))
    monkeypatch.setattr(window.device_journal, 'run', fail)
    with pytest.raises(RuntimeError, match='cleanup failed'):
        window._open_stream(None, None)
    assert window._audio_close_failed
    assert window._failed_audio_streams == [resource]


def test_failed_disconnect_retires_callbacks_and_gui_does_not_take_engine(window, monkeypatch):
    import numpy as np
    from audio_diagnostics import DeviceCallback
    calls = []
    callback = DeviceCallback(lambda *args: calls.append('render'), window, 48000)
    class Stream:
        def stop(self):
            raise OSError('stop uncertain')
        def close(self):
            raise OSError('close uncertain')
    window.stream = Stream()
    window.disconnect_audio()
    monkeypatch.setattr(window.engine, 'apply_pending', lambda: calls.append('apply'))
    window.tick()
    out = np.full((256, 2), np.nan, np.float32)
    callback(out, len(out), None, None)
    np.testing.assert_array_equal(out, 0)
    assert calls == []
    assert window._audio_close_failed
    assert window.status.text() == appmod.i18n.tr('audio_close_failed', window.lang)


def test_close_applies_final_controls_only_after_stopping_stream(window, monkeypatch):
    order = []
    class Stream:
        def stop(self):
            order.append('stop')
        def close(self):
            order.append('close')
    window.stream = Stream()
    monkeypatch.setattr(window.engine, 'apply_pending', lambda: order.append('apply'))
    window.close()
    assert order[:3] == ['stop', 'close', 'apply']
    window.close()
    assert order == ['stop', 'close', 'apply']
