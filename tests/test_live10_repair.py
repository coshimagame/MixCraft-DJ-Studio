"""Regressions from Live 10.1.43 open/edit/save checks, 2026-12-01.

The shape below was compared with a Live-authored EQ envelope. No user
music, paths or project XML is distributed in these tests.
"""
import xml.etree.ElementTree as ET

import numpy as np
import pytest

import als_writer
import perf_als
import performance
from engine import RATE
from test_perf_als import _write_base, _make_wav, _envelope_for
from test_pass37_cue_bus import _rig_engine, _render


def ev(seconds, action, deck=None, value=None):
    return dict(frame=int(seconds * RATE), action=action, deck=deck, value=value)


def test_midi_burst_has_one_breakpoint_per_time_and_live_initial_point():
    root = ET.fromstring('<Ableton><LiveSet><NextPointeeId Value="1"/></LiveSet></Ableton>')
    envelope = perf_als._make_envelope(42,
        [(0, 1), (8, .9), (8, .8), (8, .2), (16, .5)],
        als_writer._IdAllocator(root))
    assert envelope.tag == 'AutomationEnvelope'
    assert envelope.find('EnvelopeTarget/PointeeId').get('Value') == '42'
    events = envelope.findall('Automation/Events/FloatEvent')
    assert [(float(e.get('Time')), float(e.get('Value'))) for e in events] == [
        (-63072000, 1), (0, 1), (8, .2), (16, .5)]
    assert envelope.find('Automation/AutomationTransformViewState/IsTransformPending').get('Value') == 'false'


def test_variable_tempo_controls_and_late_clip_keep_performed_seconds(tmp_path):
    wav = _make_wav(tmp_path / 'tone.wav', seconds=20)
    events = [ev(0, 'load', 0, str(wav)), ev(0, 'load', 1, str(wav)),
        ev(0, 'set_bpm_anchor', value=120), ev(0, 'play', 0, True),
        ev(2, 'set_bpm', value=60), ev(2, 'tempo', 0, .5),
        ev(3, 'play', 1, True), ev(3, 'master', value=.4),
        ev(3, 'volume', 1, .5), ev(3, 'gain', 0, 1.5),
        ev(3, 'eq_low', 0, .2), ev(3, 'eq_mid', 0, .3),
        ev(3, 'eq_high', 0, .4), ev(3, 'filter', 0, .25),
        ev(4, 'cross', value=1), ev(6, 'play', 0, False),
        ev(6, 'play', 1, False)]
    base = _write_base(tmp_path)
    before = base.read_bytes()
    out = tmp_path / 'performance.als'
    report = perf_als.generate(base, events, out, set_bpm=125,
                               bpms={str(wav): 120})
    assert base.read_bytes() == before
    root = als_writer.load_als(out).getroot()
    a, b = als_writer._audio_tracks(root)
    master = root.find('LiveSet/MasterTrack')
    # 0..2 sec at 120 = 4 beats; 2..6 sec at 60 = 4 beats.
    for track, start in [(a, 0), (b, 5)]:
        clip = track.find('DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events/AudioClip')
        assert float(clip.get('Time')) == start
        assert float(clip.find('CurrentStart').get('Value')) == start
        assert float(clip.find('CurrentEnd').get('Value')) == 8
        assert track.find('SavedPlayingSlot').get('Value') == '-1'
        assert not track.findall('.//ArrangerAutomation/Envelopes/Envelope')
    curve = _envelope_for(master, 302)
    assert (5, .4) in curve
    assert curve[-1] == (8, .4)
    assert (4, 60) in _envelope_for(master, 301)
    # Parameter moves are separate editable lanes, including master.
    assert (5, 1.5) in _envelope_for(a, 101)
    assert (5, .4) in _envelope_for(a, 102)
    assert (5, .6) in _envelope_for(a, 103)
    assert (5, .8) in _envelope_for(a, 104)
    assert (5, .5 * 2 ** -.5) == pytest.approx(
        next(p for p in _envelope_for(b, 200) if p[0] == 5))
    assert (6, .5) in _envelope_for(b, 200)
    assert 'master' in report['envelopes_written']
    markers = a.findall('.//Sample/ArrangerAutomation/Events/AudioClip/WarpMarkers/WarpMarker')
    assert [(float(m.get('SecTime')), float(m.get('BeatTime'))) for m in markers] == [
        (0, 0), (2, 4), (4, 8)]


def test_sparse_knob_move_does_not_fade_during_untouched_seconds():
    points = performance._to_beats([(0, 1), (10 * RATE, .25)], 120, 12 * RATE)
    assert points[1] == (pytest.approx(20 - 2 / RATE), 1)
    assert points[2] == (20, .25)


def test_template_crossfader_does_not_attenuate_baked_mix_again(tmp_path):
    base = _write_base(tmp_path)
    tree = als_writer.load_als(base)
    for track in als_writer._audio_tracks(tree.getroot()):
        state = ET.SubElement(track.find('DeviceChain/Mixer'), 'CrossFadeState')
        ET.SubElement(state, 'Manual', Value='2')
    als_writer.write_als(tree, base)
    wav = _make_wav(tmp_path / 'tone.wav')
    out = tmp_path / 'export.als'
    perf_als.generate(base, [ev(0, 'load', 0, str(wav)),
        ev(0, 'play', 0, True), ev(2, 'play', 0, False)], out,
        set_bpm=120, bpms={str(wav): 120})
    for track in als_writer._audio_tracks(als_writer.load_als(out).getroot()):
        assert track.find('DeviceChain/Mixer/CrossFadeState/Manual').get('Value') == '1'


def test_export_starts_before_clips_instead_of_inheriting_template_cursor(tmp_path):
    base = _write_base(tmp_path)
    tree = als_writer.load_als(base)
    transport = ET.SubElement(tree.getroot().find('LiveSet'), 'Transport')
    ET.SubElement(transport, 'CurrentTime', Value='86483.97')
    for name in ('LoopOn', 'PunchIn', 'PunchOut'):
        ET.SubElement(transport, name, Value='true')
    als_writer.write_als(tree, base)
    original = base.read_bytes()
    wav = _make_wav(tmp_path / 'tone.wav')
    out = tmp_path / 'export.als'
    perf_als.generate(base, [ev(0, 'load', 0, str(wav)),
        ev(0, 'play', 0, True), ev(2, 'play', 0, False)], out,
        set_bpm=120, bpms={str(wav): 120})
    result = als_writer.load_als(out).find('LiveSet/Transport')
    assert result.find('CurrentTime').get('Value') == '0'
    assert all(result.find(name).get('Value') == 'false'
               for name in ('LoopOn', 'PunchIn', 'PunchOut'))
    assert base.read_bytes() == original


def test_headphone_pfl_works_with_channel_cross_and_master_closed():
    eng = _rig_engine()
    eng.cue_decks = {1}
    eng.command('volume', 1, 0)
    eng.command('cross', None, 0)
    eng.command('master', None, 0)
    out, cue = _render(eng)
    assert np.allclose(out, 0, atol=1e-6)
    assert np.allclose(cue, .2, atol=.02)
