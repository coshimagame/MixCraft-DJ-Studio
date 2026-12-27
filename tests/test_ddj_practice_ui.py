"""Windows CI only. Real widgets, isolated profile and simulated DDJ input."""
import json
import os
from pathlib import Path
from PySide6.QtWidgets import QApplication
import app
from ddj_practice import practice_window
from test_ddj_practice import Inputs


def test_practice_window_single_input_no_audio_or_leds(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    qt = QApplication.instance() or QApplication([])
    backend = Inputs()
    ms = [0]
    w = practice_window(backend=backend, now=lambda: ms[0]*1_000_000)
    try:
        w.timer.stop()
        w.setStyleSheet(app.STYLE)
        w.resize(1440, 975)
        w.tick()
        assert backend.scans == 0 and w.midi.backend is backend
        w.refresh_audio_devices()
        w.start_audio()
        assert app.sd is None and w.stream is None and w.cue_stream is None
        assert w.utility_bar.isHidden() and w.audio_settings_button.isHidden()
        assert len(w.setlist_data['tracks']) == 3
        w.connect_input.click()
        assert backend.opened == 1
        assert w.midi.connected and not w.connect_input.isEnabled()
        assert w.disconnect_input.isEnabled()
        first_rows = [w.setlist_rows.itemAt(i).widget() for i in range(3)]
        for msg in [('cc',6,64,2),('note',6,71,127),('note',0,11,127),
                    ('cc',1,19,42),('cc',1,15,21),('cc',6,31,57),
                    ('note',1,84,127),('cc',0,33,126)]:
            ms[0] += 10
            backend.inject(msg)
        ms[0] = 8840
        w.tick()
        assert not w.midi.error
        assert w.engine.decks[0]['playing']
        assert w.engine.decks[1]['track'].bpm == 128
        assert w.monitor_decks == {1}
        assert w.decks[0].wave.position > 8*48000
        assert w.decks[1].controls['eq_low'].value() == 21
        assert w.decks[1].volume.value() == 42
        assert 'JOG_SIDE' in w.badge.text()
        assert all(old.isHidden() for old in first_rows)
        assert w.setlist_rows.count() == 3
        assert 'nudge' in [e['action'] for e in w.journal.history]
        if os.environ.get('MIXABLE_CI_EVIDENCE'):
            folder = Path(os.environ['MIXABLE_CI_EVIDENCE'])
            folder.mkdir(parents=True, exist_ok=True)
            assert w.grab().save(str(folder/'ddj-simulated-input.png'))
        backend.inject(('note',0,12,127))
        w.tick()
        assert w.decks[0].wave.position == 0
        assert not w.engine.decks[0]['playing']
        w.disconnect_input.click()
        w.connect_input.click()
        assert not w.midi.connected and backend.scans == 1
    finally:
        w.close()
    assert w._close_complete and w.trace.closed and backend.closed == 1
    records = [json.loads(s) for s in (w.data_dir/'device-lifecycle.jsonl').read_text('utf8').splitlines()]
    assert [(r['operation'],r['phase']) for r in records] == [
        ('midi.'+k, phase) for k in ('enumerate_inputs','open_input','close_input')
        for phase in ('begin','complete')]


def test_journal_write_failure_stops_input_and_cannot_complete(tmp_path, monkeypatch):
    from ddj_practice import PracticeResult
    from tools.review_ddj_practice import review
    import pytest
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    qt = QApplication.instance() or QApplication([])
    backend = Inputs()
    evidence = PracticeResult(tmp_path)
    w = practice_window(backend=backend, evidence=evidence)
    try:
        w.timer.stop()
        w.tick()
        w.connect_input.click()
        assert w.midi.connected
        def fail_write(engine):
            raise OSError('simulated full disk')
        monkeypatch.setattr(w.journal._journal, 'drain', fail_write)
        backend.inject(('note',0,11,127))
        w.tick()
        assert not w.midi.connected and not w.engine.decks[0]['playing']
        assert 'STOP' in w.status.text() and not w.connect_input.isEnabled()
        assert (tmp_path/'fault.json').is_file()
    finally:
        w.close()
    assert backend.closed == 1 and w._close_complete
    assert evidence.finish(w, 0) != 0
    with pytest.raises(ValueError, match='Fault recorded'):
        review(tmp_path)
