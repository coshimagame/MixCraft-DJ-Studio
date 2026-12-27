"""Input rehearsal. No GUI, no hardware imports, deterministic timestamps."""
from io import StringIO
import json
import sys
import pytest
import ddj_practice as dp
from test_midi_operability import FakeBackend, FakeWindow, drain, load_both


class Inputs(FakeBackend):
    def __init__(self):
        super().__init__()
        self.opened = self.closed = self.scans = 0
        self.names = ['Pioneer DDJ-RB 1']

    def input_names(self):
        pytest.fail('Mixed input and output enumeration forbidden')

    def input_only_names(self):
        self.scans += 1
        return self.names

    def open_input(self, name, callback):
        assert name == self.names[0]
        self.opened += 1
        self.callback = callback
        return self

    def close(self):
        self.closed += 1

    def output_names(self):
        pytest.fail('Output enumeration forbidden')

    def open_output(self, name):
        pytest.fail('LED port forbidden')

    def send_note(self, *args):
        pytest.fail('LED feedback forbidden')


def rig(evidence=None):
    w = FakeWindow()
    w.device_journal = None
    load_both(w)
    backend = Inputs()
    trace = StringIO()
    ms = [0]
    controller = dp.make_controller(w, trace, backend=backend, now=lambda: ms[0]*10**6, evidence=evidence)
    return w, backend, trace, ms, controller


def test_audio_import_guard(monkeypatch):
    guard = dp.NoAudio()
    monkeypatch.setattr(sys, 'meta_path', list(sys.meta_path))
    guard.install()
    for name in ('sounddevice', '_sounddevice', '_sounddevice_data.tools', 'pyaudio'):
        with pytest.raises(ImportError):
            guard.find_spec(name)
    assert guard.find_spec('mido') is None
    monkeypatch.setitem(sys.modules, 'sounddevice', object())
    with pytest.raises(RuntimeError):
        guard.install()


@pytest.mark.parametrize('inputs', [[], ['Other'], ['DDJ-RBX'], ['DDJ-RB', 'DDJ-RB 2']])
def test_no_guess_or_rescan(inputs):
    w, b, _, _, m = rig()
    b.names = inputs
    m.poll()
    assert b.scans == 0
    m.connect()
    m.connect()
    m.poll()
    assert b.scans == 1 and b.opened == 0 and not m.connected


def test_press_release_within_same_gui_tick_writes_distinct_frames():
    w, b, trace, ms, m = rig()
    m.connect()
    assert m.connected and b.opened == 1
    ms[0] = 1
    b.inject(('note', 0, 12, 127))
    ms[0] = 14
    b.inject(('note', 0, 12, 0))
    ms[0] = 35
    b.inject(('note', 0, 11, 127))
    assert not w.engine.decks[0]['playing']
    ms[0] = 40
    m.pump()
    assert not m.error
    assert [(x['frame'], x['action']) for x in drain(w)] == [
        (48,'cue_preview_start'), (672,'cue_preview_end'), (1680,'play')]
    assert w.engine.decks[0]['position'] == 240
    ms[0] = 60
    b.inject(('cc', 0, 33, 127))
    ms[0] = 80
    m.pump()
    assert w.engine.decks[0]['position'] > 45*48
    assert m.max_wait_ms == 39
    rows = [json.loads(line) for line in trace.getvalue().splitlines()]
    assert rows[-1]['intent'] == ['jog_side', 0, -1]
    assert rows[-1]['frame'] == 2880
    m.disconnect()
    b.inject(('note', 0, 11, 127))
    m.connect()
    m.pump()
    m.close()
    assert b.closed == 1 and b.scans == 1 and m.count == 4
    assert not w.engine.decks[0]['playing']


def test_browse_mixer_monitor_and_unmapped_input():
    w, b, trace, ms, m = rig()
    m.connect()
    for packet in [('cc', 6, 64, 1),('note', 6, 71, 127),('note', 1, 84, 127),
                   ('cc', 1, 4, 64), ('cc', 0, 7, 127), ('cc', 6, 31, 127),
                   ('cc', 1, 19, 0), ('cc', 6, 24, 0), ('cc', 1, 11, 0),
                   ('cc', 1, 15, 64), ('cc', 0, 0, 127), ('cc', 0, 0, 64),
                   ('note', 8, 7, 127)]:
        ms[0] += 2
        b.inject(packet)
    m.pump()
    assert not m.error
    assert m.count == 13 and m.mapped == 12
    assert w.gui_calls == [('browse', 1), ('load_row', 1), ('monitor', 1)]
    assert w.engine.decks[1]['filter'] == 0
    assert w.engine.decks[0]['eq_high'] == 2
    assert w.engine.decks[1]['volume'] == 0 and w.engine.cross == 1
    assert w.set_bpm_now == 120
    assert json.loads(trace.getvalue().splitlines()[-1])['intent'] is None


@pytest.mark.parametrize('reason', ['queue','trace'])
def test_fault_stops_once(reason):
    w, b, trace, ms, m = rig()
    m.connect()
    if reason == 'trace':
        trace.close()
    for _ in range(2049 if reason == 'queue' else 1):
        b.inject(('note', 0, 11, 127))
    m.pump()
    m.pump()
    m.close()
    assert b.closed == 1 and m.error and not m.connected
    assert not w.engine.decks[0]['playing']


def test_demo_is_in_memory_and_clock_stops_at_end():
    w, b, trace, ms, m = rig()
    tracks = dp.training_tracks()
    assert [t.bpm for t in tracks.values()] == [120,125,128]
    m.connect()
    b.inject(('note', 1, 11, 127))
    m.pump()
    ms[0] = 12000
    m.pump()
    assert w.engine.decks[1]['position'] == 480000
    assert not w.engine.decks[1]['playing']


@pytest.mark.parametrize("failure", [True, False])
def test_input_probe_releases_without_constructing_midiout(monkeypatch, failure):
    from types import SimpleNamespace
    from midi_input import MidoBackend
    calls = []
    def names():
        calls.append("ports")
        if failure:
            raise OSError("input enumeration failed")
        return ["DDJ-RB"]
    simulated = SimpleNamespace(MidiIn=lambda: SimpleNamespace(
        get_ports=names, delete=lambda: calls.append("delete")))
    monkeypatch.setitem(sys.modules, "rtmidi", simulated)
    backend = object.__new__(MidoBackend)
    if failure:
        with pytest.raises(OSError):
            backend.input_only_names()
    else:
        assert backend.input_only_names() == ["DDJ-RB"]
    assert calls == ["ports","delete"]


def finish_run(w, m, trace, j, evidence, code=0):
    w.midi, w.trace, w.journal, w.device_journal = m, trace, j, m.journal
    w.stream = w.cue_stream = None
    m.close()
    j.drain(w.engine)
    j.file.close()
    if not trace.closed:
        (evidence.directory/'MixCraftDJStudio'/'ddj-input.jsonl').write_text(
            trace.getvalue(), encoding='utf8')
        trace.close()
    w._close_complete = True
    return evidence.finish(w, code)


def test_review_rejects_mixed_sessions_and_missing_actions(tmp_path):
    from tools.review_ddj_practice import review
    from device_journal import DeviceJournal
    from engine import Journal
    folder = tmp_path/'MixCraftDJStudio'
    evidence = dp.PracticeResult(tmp_path)
    w,b,trace,ms,m = rig(evidence)
    m.journal = DeviceJournal(folder)
    m.journal.run('midi.import', lambda: b)
    j = Journal(folder/'sessions'/'single.jsonl')
    m.connect()
    for packet in [('note',0,11,127),('cc',0,7,64),('cc',6,31,50)]:
        ms[0] += 2
        b.inject(packet)
    m.pump()
    m.disconnect()
    assert finish_run(w,m,trace,j,evidence) == 0
    report = review(tmp_path)
    assert report['mapped']=={'play':1, 'knob':1, 'cross':1}
    assert 'jog_top' in report['missing']
    rows = j.path.read_text(encoding='utf8').splitlines()
    j.path.write_text(rows[0]+'\n',encoding='utf8')
    with pytest.raises(ValueError,match='journal'):
        review(tmp_path)
    m.journal.run('audio.import', lambda: None)
    with pytest.raises(ValueError, match='forbidden'):
        review(tmp_path)


@pytest.mark.parametrize('fault', ['none', 'ambiguous', 'overflow', 'trace', 'journal',
                                  'backlog', 'aborted', 'no_attempt', 'no_receipt'])
def test_run_outcome_cannot_hide_input_faults(tmp_path, fault, monkeypatch):
    from device_journal import DeviceJournal
    from engine import Journal
    from tools.review_ddj_practice import review
    folder = tmp_path/'MixCraftDJStudio'
    evidence = dp.PracticeResult(tmp_path)
    w, b, trace, ms, m = rig(evidence)
    m.journal = DeviceJournal(folder)
    m.journal.run('midi.import', lambda: b)
    j = dp.PracticeJournal(Journal(folder/'sessions'/'single.jsonl'), m)
    if fault == 'ambiguous':
        b.names = ['DDJ-RB', 'DDJ-RB 2']
    if fault != 'no_attempt':
        m.connect()
    if fault == 'ambiguous':
        assert m.error and not m.connected and b.opened == 0
    elif fault != 'no_attempt':
        w.load_cursor_row = lambda deck: w.engine.command('load', deck, w.engine.decks[0]['track'])
        for msg in [('note',0,11,127), ('note',0,12,127), ('note',0,12,0),
                    ('cc',0,34,126), ('cc',0,33,125), ('cc',0,15,50),
                    ('cc',0,19,42), ('cc',6,31,57), ('cc',6,64,2), ('note',6,71,127)]:
            ms[0] += 10
            b.inject(msg)
        m.pump()
        j.drain(w.engine)
        assert m.mapped == 10 and not m.error
        if fault == 'trace':
            trace.close()
        if fault == 'journal':
            def disk_full(engine):
                raise OSError('disk full')
            monkeypatch.setattr(j._journal, 'drain', disk_full)
        if fault == 'no_receipt':
            (tmp_path/'complete.tmp').mkdir()
        if fault in ('overflow', 'trace', 'journal', 'backlog'):
            for _ in range(3000 if fault == 'overflow' else 1):
                b.inject(('cc',0,19,63))
            if fault != 'backlog':
                m.pump()
                j.drain(w.engine)
        m.disconnect()
        assert b.closed == 1
    if fault in ('ambiguous','overflow','trace','journal','backlog'):
        marker = json.loads((tmp_path/'fault.json').read_text(encoding='utf8'))
        assert marker['reason'] == m.error != ''
    result = finish_run(w, m, trace, j, evidence, int(fault == 'aborted'))
    if fault != 'none':
        assert result != 0 and not (tmp_path/'complete.json').exists()
        with pytest.raises(ValueError, match='Fault recorded'):
            review(tmp_path)
        return
    assert result == 0 and review(tmp_path)['missing'] == []
    receipt = tmp_path/'complete.json'
    receipt.rename(tmp_path/'simulated_crash.tmp')
    with pytest.raises(ValueError, match='Missing completion'):
        review(tmp_path)
    (tmp_path/'simulated_crash.tmp').rename(receipt)
    evidence.fail('late failure')
    with pytest.raises(ValueError, match='Fault recorded'):
        review(tmp_path)


def test_unwritable_fault_marker_never_implies_success(tmp_path):
    from tools.review_ddj_practice import review
    evidence = dp.PracticeResult(tmp_path/'unavailable')
    assert evidence.fail('fault') != 0
    assert 'unavailable' in evidence.failure
    with pytest.raises(ValueError, match='Missing completion'):
        review(evidence.directory)
