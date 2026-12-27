"""2026-12-13 user-approved spec five:

1. CUE hold-preview state table (engine + journal replay).
2. Jog top/side split + true nudge rate bend (engine, SYNC,
   KEY LOCK, journal replay -> Live warp plan, discontinuity).
3. SYNC double-press decided behaviour.
4. LED following faster than the 40 ms tick.
5. Mouse widget 127-step resolution with exact centre detent.

All offline/headless. Latency figures are models, not
real-machine measurements; real DDJ-RB feel is unverified.
"""
import math
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
import pytest

import performance
from engine import (Engine, RATE, Track, compute_peaks,
                    NUDGE_BEND_MAX, NUDGE_BEND_PER_TICK,
                    NUDGE_TAU_FRAMES)
from midi_input import MidiController, centre_value, translate


def make_track(seconds=30, freq=440.0, name='t.wav', bpm=120.0,
               confidence=1.0):
    frames = int(seconds * RATE)
    t = np.arange(frames) / RATE
    audio = np.repeat(
        (0.5 * np.sin(2 * np.pi * freq * t)).astype('float32')[:, None],
        2, axis=1)
    return Track(name, audio, compute_peaks(audio), bpm, 1.0,
                 beat_offset=0, beat_confidence=confidence)


def engine_with_tracks():
    eng = Engine()
    eng.command('load', 0, make_track(name='a.wav'))
    eng.command('load', 1, make_track(name='b.wav'))
    eng.apply_pending()
    drain(eng)
    return eng


def drain(eng):
    out = []
    while not eng.events.empty():
        out.append(eng.events.get())
    return out


def park_at_cue(eng, deck=0, cue=5 * RATE):
    eng.command('seek', deck, cue)
    eng.command('cue_set', deck)
    eng.command('seek', deck, 12 * RATE)
    eng.apply_pending()
    drain(eng)
    return cue


# ------------------------------------------------------------------
# 1. CUE hold-preview state table
# ------------------------------------------------------------------

def test_cue_hold_preview_press_release():
    eng = engine_with_tracks()
    cue = park_at_cue(eng)
    eng.command('cue_press', 0)
    eng.render(4800)
    deck = eng.decks[0]
    assert deck['playing'] is True and deck['cue_preview'] is True
    assert cue < deck['position'] <= cue + 4800
    eng.command('cue_release', 0)
    eng.render(512)
    assert deck['playing'] is False and deck['cue_preview'] is False
    assert deck['position'] == cue
    assert [e['action'] for e in drain(eng)] == [
        'cue_preview_start', 'cue_preview_end']


def test_cue_press_while_playing_returns_and_stops_release_noop():
    eng = engine_with_tracks()
    cue = park_at_cue(eng)
    eng.command('play', 0, True)
    eng.render(4800)
    drain(eng)
    eng.command('cue_press', 0)
    eng.render(512)
    deck = eng.decks[0]
    assert deck['playing'] is False and deck['position'] == cue
    assert deck['cue_preview'] is False
    eng.command('cue_release', 0)
    eng.render(512)
    assert deck['playing'] is False and deck['position'] == cue
    assert [e['action'] for e in drain(eng)] == [
        'cue_jump', 'cue_release']


def test_play_during_cue_preview_converts_to_playback():
    eng = engine_with_tracks()
    cue = park_at_cue(eng)
    eng.command('cue_press', 0)
    eng.render(2400)
    eng.command('play', 0, True)
    eng.render(2400)
    deck = eng.decks[0]
    assert deck['playing'] is True and deck['cue_preview'] is False
    pos = deck['position']
    eng.command('cue_release', 0)      # must NOT return/stop now
    eng.render(2400)
    assert deck['playing'] is True
    assert deck['position'] > pos > cue


def test_cue_preview_does_not_engage_auto_sync():
    eng = engine_with_tracks()
    park_at_cue(eng)
    eng.command('play', 1, True)       # other deck playing
    eng.render(512)
    drain(eng)
    eng.command('cue_press', 0)
    eng.render(512)
    actions = [e['action'] for e in drain(eng)]
    assert 'sync' not in actions and 'sync_align' not in actions
    assert eng.decks[0]['position'] == 5 * RATE + 512


def _ev(frame, action, deck=None, value=None):
    return dict(frame=frame, sample_rate=RATE, action=action,
                deck=deck, value=value)


def test_reconstruct_cue_preview_span_and_reprise():
    events = [
        _ev(0, 'load', 0, '/music/a.wav'),
        _ev(100, 'seek', 0, 5 * RATE),
        _ev(200, 'cue_set', 0),
        _ev(RATE, 'cue_preview_start', 0, 5 * RATE),
        _ev(3 * RATE, 'cue_preview_end', 0, 5 * RATE),
        _ev(4 * RATE, 'cue_preview_start', 0, 5 * RATE),
        _ev(5 * RATE, 'play', 0, True),   # converts, keeps playing
        _ev(8 * RATE, 'play', 0, False),
    ]
    recon = performance.reconstruct(
        events, durations={'/music/a.wav': 300.0},
        bpms={'/music/a.wav': 120.0}, set_bpm=120.0)
    segs = recon['segments'][0]
    assert len(segs) == 2                  # both previews kept
    first, second = segs
    assert first['offset_frames'] == 5 * RATE
    assert first['end_offset_frames'] == pytest.approx(7 * RATE)
    assert second['offset_frames'] == 5 * RATE
    assert second['end_offset_frames'] == pytest.approx(9 * RATE)


# ------------------------------------------------------------------
# 2. Jog top/side split + true nudge
# ------------------------------------------------------------------

def test_translate_jog_top_side_split():
    assert translate('cc', 0, 34, 3) == ('jog_top', 0, 3)
    assert translate('cc', 0, 33, 3) == ('jog_side', 0, 3)
    assert translate('cc', 1, 34, 125) == ('jog_top', 1, -3)
    assert translate('cc', 1, 33, 125) == ('jog_side', 1, -3)


def test_nudge_bend_curve_and_return_to_rate():
    eng = engine_with_tracks()
    eng.command('seek', 0, 5 * RATE)
    eng.command('play', 0, True)
    eng.render(512)
    start = eng.decks[0]['position']
    eng.command('nudge', 0, 10)        # +10 ticks of bend
    eng.apply_pending()
    bend0 = 10 * NUDGE_BEND_PER_TICK
    assert eng.decks[0]['nudge_bend'] == pytest.approx(bend0)
    assert eng.decks[0]['position'] == start   # no position jump
    blocks = int(2.0 * RATE) // 256
    for _ in range(blocks):
        eng.render(256)
    deck = eng.decks[0]
    travelled = deck['position'] - start
    expected = blocks * 256 + bend0 * NUDGE_TAU_FRAMES * (
        1 - math.exp(-blocks * 256 / NUDGE_TAU_FRAMES))
    assert travelled == pytest.approx(expected, abs=2.0)
    assert abs(deck['nudge_bend']) < 1e-4      # eased back to set rate
    # Cap: a huge burst cannot exceed the bend ceiling.
    eng.command('nudge', 0, 10000)
    eng.apply_pending()
    assert eng.decks[0]['nudge_bend'] == NUDGE_BEND_MAX


def test_nudge_stopped_side_ring_fine_moves_position():
    eng = engine_with_tracks()
    eng.command('seek', 0, 5 * RATE)
    eng.apply_pending()
    eng.command('nudge', 0, 10)
    eng.apply_pending()
    assert eng.decks[0]['position'] == 5 * RATE + 10 * (RATE // 1000)
    assert eng.decks[0]['nudge_bend'] == 0.0


def test_nudge_boundary_discontinuity_vs_position_jump():
    # Offline measurement: max sample-to-sample step across the
    # gesture boundary. Compare the bend to the original hard step at
    # +10 ms directly in the source. Live top-jog now smooths that edge
    # too, so it is no longer a proxy for the old side-jog behaviour.
    def boundary_step(command):
        eng = engine_with_tracks()
        eng.command('seek', 0, 5 * RATE)
        eng.command('play', 0, True)
        before = eng.render(256)[:, 0]
        eng.command(*command)
        after = eng.render(256)[:, 0]
        return abs(float(after[0]) - float(before[-1])), eng

    bend, eng = boundary_step(('nudge', 0, 10))
    start = 5 * RATE + 256
    pcm = eng.decks[0]['track'].audio[:, 0]
    jump = abs(float(pcm[start + 480]) - float(pcm[start - 1])) * math.cos(eng.cross * math.pi/2)
    edge, jogged = boundary_step(('jog', 0, 480))
    assert bend < 0.05 and edge < 0.05
    assert jump > 5 * bend
    assert jogged.decks[0]['position'] == start + 480 + 256
    assert start + 256 < eng.decks[0]['position'] < start + 480 + 256


def test_nudge_with_key_lock_keeps_pitch_and_travel():
    eng = engine_with_tracks()
    eng.decks[0]['key_lock'] = True
    eng.command('tempo', 0, 0.95)
    eng.command('seek', 0, 5 * RATE)
    eng.command('play', 0, True)
    eng.render(4800)
    start = eng.decks[0]['position']
    eng.command('nudge', 0, 10)
    out = np.concatenate([eng.render(512)[:, 0] for _ in range(40)])
    assert np.all(np.isfinite(out))
    spectrum = np.abs(np.fft.rfft(out * np.hanning(len(out))))
    peak_hz = np.argmax(spectrum) * RATE / len(out)
    assert peak_hz == pytest.approx(440.0, abs=15.0)
    assert eng.decks[0]['position'] > start


def test_nudge_while_synced_shifts_phase_and_lock_holds_it():
    eng = engine_with_tracks()
    eng.command('seek', 0, 5 * RATE)
    eng.command('seek', 1, 5 * RATE)
    eng.command('play', 1, True)
    eng.command('play', 0, True)       # AUTO SYNC engages deck A
    eng.render(512)
    assert eng.decks[0]['sync'] is True
    drain(eng)
    eng.command('nudge', 0, 20)
    for _ in range(int(RATE) // 256):
        eng.render(256)
    actions = [e['action'] for e in drain(eng)]
    assert 'sync_align' not in actions     # lock did not fight it
    assert eng.decks[0]['sync_phase_offset'] > 100
    # After the bend decays the lock holds the nudged phase:
    # further rendering still needs no correction seek.
    for _ in range(int(RATE) // 256):
        eng.render(256)
    assert 'sync_align' not in [e['action'] for e in drain(eng)]
    assert abs(eng._phase_shift(eng.decks[0], eng.decks[1])) < 200


def test_reconstruct_nudge_integral_and_warp_plan():
    events = [
        _ev(0, 'load', 0, '/music/a.wav'),
        _ev(0, 'seek', 0, 5 * RATE),
        _ev(RATE, 'play', 0, True),
        _ev(2 * RATE, 'nudge', 0, 10),
        _ev(5 * RATE, 'play', 0, False),
    ]
    recon = performance.reconstruct(
        events, durations={'/music/a.wav': 300.0},
        bpms={'/music/a.wav': 120.0}, set_bpm=120.0)
    (seg,) = recon['segments'][0]
    bend0 = 10 * NUDGE_BEND_PER_TICK
    expected_end = 9 * RATE + bend0 * NUDGE_TAU_FRAMES * (
        1 - math.exp(-3 * RATE / NUDGE_TAU_FRAMES))
    assert seg['end_offset_frames'] == pytest.approx(
        expected_end, abs=2.0)
    plan = performance.build_perf_plan(
        recon, 120.0,
        {'/music/a.wav': {'bpm': 120.0, 'name': 'a',
                          'duration_seconds': 300.0}})
    (clip,) = plan['clips']['A']
    assert len(clip['warp_points']) > 2    # bend curve sampled
    assert any('ナッジ' in w for w in plan['warnings'])


# ------------------------------------------------------------------
# 3. SYNC double-press (decided 2026-12-13)
# ------------------------------------------------------------------

def test_sync_double_press_on_synced_deck_disengages():
    eng = engine_with_tracks()
    eng.command('play', 1, True)
    eng.command('play', 0, True)       # AUTO SYNC engages A
    eng.render(512)
    assert eng.auto_sync is True and eng.decks[0]['sync'] is True
    drain(eng)
    eng.command('sync_pad', 0)         # press 1: AUTO mode off
    eng.apply_pending()
    assert eng.auto_sync is False
    assert eng.decks[0]['sync'] is True    # still synced
    eng.command('sync_pad', 0)         # press 2: manual disengage
    eng.apply_pending()
    assert eng.decks[0]['sync'] is False   # NOT a re-engage
    seq = [(e['action'], e['value']) for e in drain(eng)
           if e['action'] in ('auto_sync', 'sync')]
    assert seq == [('auto_sync', False), ('sync', False)]


# ------------------------------------------------------------------
# 4/5. LED speed + widget resolution (Qt)
# ------------------------------------------------------------------

try:
    from PySide6.QtWidgets import QApplication
    import app as appmod
    HAVE_QT = True
except Exception:
    HAVE_QT = False

qt_only = pytest.mark.skipif(not HAVE_QT, reason='PySide6 unavailable')


@pytest.fixture(scope='module')
def window():
    qapp = QApplication.instance() or QApplication([])
    try:
        win = appmod.Window(audio=False)
    except Exception as exc:
        pytest.skip(f'Window cannot be built here: {exc}')
    yield win
    win.close()


@qt_only
def test_led_timer_is_faster_than_gui_tick(window):
    assert window.timer.interval() == 40
    assert window.led_timer.interval() == 5
    assert window.led_timer.isActive()


@qt_only
def test_widget_resolution_127_steps_exact_centre(window):
    for deck in window.decks:
        assert deck.volume.minimum() == 0
        assert deck.volume.maximum() == 127
        for action, knob in deck.controls.items():
            assert knob._min == 0 and knob._max == 127
            knob.blockSignals(True)
            knob.setValue(64)
            knob.blockSignals(False)
            assert knob._fraction() == 0.5     # exact detent
            assert centre_value(64) == 0.5
    assert window.master._max == 127
    # A one-step mouse move journals the true applied value.
    knob = window.decks[0].controls['eq_high']
    knob.setValue(65)
    window.engine.apply_pending()
    window.journal.drain(window.engine)
    values = [e['value'] for e in window.journal.history
              if e['action'] == 'eq_high' and e['deck'] == 0]
    assert values[-1] == pytest.approx(centre_value(65))
    assert values[-1] != 0.51                  # not the old 101 grid
    knob.setValue(64)
    window.engine.apply_pending()
    window.journal.drain(window.engine)


@qt_only
def test_screen_cue_button_hold_preview(window):
    eng = window.engine
    eng.command('load', 0, make_track(name='screen.wav'))
    eng.command('seek', 0, 5 * RATE)
    eng.command('cue_set', 0)
    eng.command('seek', 0, 9 * RATE)
    eng.apply_pending()
    window.decks[0].pad_cue.pressed.emit()
    eng.render(2400)
    assert eng.decks[0]['cue_preview'] is True
    assert eng.decks[0]['playing'] is True
    window.decks[0].pad_cue.released.emit()
    eng.render(512)
    assert eng.decks[0]['playing'] is False
    assert eng.decks[0]['position'] == 5 * RATE
