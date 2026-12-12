"""2026-12-12 DDJ-RB operability work (Codex investigation
request P1): MIDI performance gestures no longer wait for the
window's 40 ms GUI tick, toggle-shaped gestures resolve at
engine application time (rapid PLAY presses each count once),
knob/fader values keep full 7-bit resolution, and the CUE
button's release is plumbed (counted, no audible change — the
hold-preview decision is the user's).

Latency numbers here are a deterministic MODEL of dispatch +
audio-block quantisation only: they exclude USB/MIDI transport,
the ASIO buffer and the DAC, and are not real-machine
measurements. The render-based checks prove the mechanism
(a gesture injected mid-block is audible in the next rendered
block); the model quantifies old-vs-new dispatch wait.
"""
import numpy as np
import pytest

from engine import Engine, RATE, Track
from midi_input import (MidiController, centre_value, linear_value,
                        translate)


def make_track(seconds=10, freq=440.0, name='t.wav'):
    frames = int(seconds * RATE)
    t = np.arange(frames) / RATE
    audio = np.repeat(
        (0.5 * np.sin(2 * np.pi * freq * t)).astype('float32')[:, None],
        2, axis=1)
    return Track(name, audio, np.ones(16, dtype='float32'), 120.0, 1.0,
                 beat_offset=0, beat_confidence=0.0)


class FakePort:
    def close(self):
        pass


class FakeBackend:
    available = True

    def __init__(self):
        self.callback = None
        self.out_port = None

    def input_names(self):
        return ['DDJ-RB']

    def output_names(self):
        return ['DDJ-RB']

    def open_input(self, name, callback):
        self.callback = callback
        return FakePort()

    def open_output(self, name):
        self.out_port = FakePort()
        return self.out_port

    def send_note(self, port, channel, note, velocity):
        pass

    def inject(self, message):
        self.callback(message)


class FakeWindow:
    """The slice of Window the controller touches. Performance
    gestures must not need any of the GUI methods below."""

    def __init__(self):
        self.engine = Engine()
        self._diagnostic_busy = False
        self.monitor_decks = set()
        self.gui_calls = []
        self.set_bpm_now = 120.0
        self._set_bpm_base = 120.0
        self.lang = 'ja'

    def toggle_monitor(self, index):
        self.gui_calls.append(('monitor', index))
        self.monitor_decks.symmetric_difference_update({index})

    def move_setlist_cursor(self, steps):
        self.gui_calls.append(('browse', steps))

    def load_cursor_row(self, deck):
        self.gui_calls.append(('load_row', deck))

    def set_set_bpm(self, bpm):
        self.set_bpm_now = bpm
        self.engine.command('set_bpm', None, bpm)

    def _apply_status(self):
        pass


@pytest.fixture()
def rig():
    window = FakeWindow()
    backend = FakeBackend()
    ctl = MidiController(window, backend=backend)
    ctl.connect()
    assert ctl.connected
    yield window, backend, ctl
    ctl.close()


def load_both(window):
    window.engine.command('load', 0, make_track(name='a.wav'))
    window.engine.command('load', 1, make_track(name='b.wav'))
    window.engine.apply_pending()
    drain(window)


def drain(window):
    out = []
    while not window.engine.events.empty():
        out.append(window.engine.events.get())
    return out


# ------------------------------------------------------------------
# Mapping resolution
# ------------------------------------------------------------------

def test_centre_value_exact_detent_and_ends():
    assert centre_value(0) == 0.0
    assert centre_value(64) == 0.5          # detent is exact neutral
    assert centre_value(127) == 1.0
    values = [centre_value(v) for v in range(128)]
    assert all(b > a for a, b in zip(values, values[1:]))  # 128 steps
    steps = [b - a for a, b in zip(values, values[1:])]
    assert max(steps) < 0.008               # finer than widget 0.01


def test_linear_value_full_range():
    assert linear_value(0) == 0.0
    assert linear_value(127) == 1.0
    assert linear_value(64) == pytest.approx(64 / 127)


def test_translate_cue_release_plumbed_others_dropped():
    assert translate('note', 0, 12, 0) == ('cue_release', 0)
    assert translate('note', 1, 12, 0) == ('cue_release', 1)
    assert translate('note', 0, 11, 0) is None     # PLAY release: no-op
    assert translate('note', 7, 0, 0) is None      # pad release: no-op


# ------------------------------------------------------------------
# Lane split: performance now, GUI on poll
# ------------------------------------------------------------------

def test_performance_gesture_dispatches_without_poll(rig):
    window, backend, ctl = rig
    load_both(window)
    backend.inject(('note', 0, 11, 127))    # PLAY A, no poll()
    window.engine.apply_pending()
    assert window.engine.decks[0]['playing'] is True
    assert [e['action'] for e in drain(window)] == ['play']


def test_gui_gesture_waits_for_poll(rig):
    window, backend, ctl = rig
    backend.inject(('note', 1, 84, 127))    # headphone CUE 2
    backend.inject(('cc', 6, 64, 3))        # BROWSE +3
    assert window.gui_calls == []           # nothing yet
    ctl.poll()
    assert window.gui_calls == [('monitor', 1), ('browse', 3)]


def test_stale_generation_messages_never_dispatch(rig):
    # Audit F6: a message received just before disconnect must
    # not dispatch into the next connection, in either lane.
    window, backend, ctl = rig
    load_both(window)
    old_generation = ctl._generation
    ctl.disconnect()
    ctl.connect()
    assert ctl.connected
    ctl.route(('note', 0, 11, 127), old_generation)   # performance
    ctl.route(('note', 1, 84, 127), old_generation)   # GUI lane
    ctl.poll()
    window.engine.apply_pending()
    assert window.engine.decks[0]['playing'] is False
    assert window.gui_calls == []
    assert drain(window) == []


def test_cue_release_ends_hold_preview_without_poll(rig):
    # 2026-12-13 user-approved hold-preview: press on a stopped
    # deck previews from the cue, release returns and stops.
    # Both dispatch on receipt (performance lane, no poll()).
    window, backend, ctl = rig
    load_both(window)
    backend.inject(('note', 0, 12, 127))    # CUE press
    window.engine.apply_pending()
    assert window.engine.decks[0]['playing'] is True
    assert window.engine.decks[0]['cue_preview'] is True
    backend.inject(('note', 0, 12, 0))      # CUE release
    window.engine.apply_pending()
    assert ctl.cue_releases == [1, 0]
    assert window.engine.decks[0]['playing'] is False
    assert window.engine.decks[0]['cue_preview'] is False
    actions = [e['action'] for e in drain(window)]
    assert actions == ['cue_preview_start', 'cue_preview_end']


# ------------------------------------------------------------------
# Rapid presses: every press counts once
# ------------------------------------------------------------------

def test_play_rapid_presses_toggle_each_time(rig):
    window, backend, ctl = rig
    load_both(window)
    for _ in range(2):
        backend.inject(('note', 0, 11, 127))
    window.engine.apply_pending()
    assert window.engine.decks[0]['playing'] is False
    assert [e['value'] for e in drain(window)
            if e['action'] == 'play'] == [True, False]
    for _ in range(3):
        backend.inject(('note', 0, 11, 127))
    window.engine.apply_pending()
    assert window.engine.decks[0]['playing'] is True


def test_play_both_decks_simultaneous(rig):
    window, backend, ctl = rig
    load_both(window)
    backend.inject(('note', 0, 11, 127))
    backend.inject(('note', 1, 11, 127))
    backend.inject(('note', 0, 11, 127))    # A again: stops A only
    window.engine.apply_pending()
    assert window.engine.decks[0]['playing'] is False
    assert window.engine.decks[1]['playing'] is True


def test_quantize_pad_rapid_presses(rig):
    window, backend, ctl = rig
    load_both(window)
    assert window.engine.decks[0]['quantize'] is False
    backend.inject(('note', 7, 4, 127))     # pad 5 = quantize
    backend.inject(('note', 7, 4, 127))
    window.engine.apply_pending()
    assert window.engine.decks[0]['quantize'] is False
    assert [e['value'] for e in drain(window)
            if e['action'] == 'quantize'] == [True, False]


def test_sync_pad_modal_rapid_presses(rig):
    window, backend, ctl = rig
    load_both(window)
    eng = window.engine
    assert eng.auto_sync is True
    # Press 1 (AUTO on): mode off. Press 2 before application:
    # manual engage — NOT a second mode-off (the old collapse).
    backend.inject(('note', 7, 5, 127))
    backend.inject(('note', 7, 5, 127))
    eng.apply_pending()
    assert eng.auto_sync is False
    assert eng.decks[0]['sync'] is True
    # Press 3: manual disengage.
    backend.inject(('note', 7, 5, 127))
    eng.apply_pending()
    assert eng.decks[0]['sync'] is False
    seq = [(e['action'], e['value']) for e in drain(window)
           if e['action'] in ('auto_sync', 'sync')]
    assert seq == [('auto_sync', False), ('sync', True),
                   ('sync', False)]


# ------------------------------------------------------------------
# Values and journal order
# ------------------------------------------------------------------

def test_knob_and_fader_values_full_resolution(rig):
    window, backend, ctl = rig
    load_both(window)
    backend.inject(('cc', 0, 4, 64))        # GAIN detent
    backend.inject(('cc', 0, 7, 127))       # EQ HI full
    backend.inject(('cc', 0, 19, 90))       # channel fader
    backend.inject(('cc', 6, 31, 0))        # cross hard A
    backend.inject(('cc', 6, 8, 127))       # master full
    window.engine.apply_pending()
    events = {(e['action'], e['deck']): e['value']
              for e in drain(window)}
    assert events[('gain', 0)] == pytest.approx(1.0)     # exact unity
    assert events[('eq_high', 0)] == pytest.approx(1.0)
    assert events[('volume', 0)] == pytest.approx(90 / 127)
    assert events[('cross', None)] == 0.0
    assert events[('master', None)] == 1.0
    assert window.engine.decks[0]['gain'] == pytest.approx(1.0)
    assert window.engine.decks[0]['eq_high'] == pytest.approx(2.0)


def test_journal_order_is_receive_order(rig):
    window, backend, ctl = rig
    load_both(window)
    backend.inject(('cc', 0, 19, 10))
    backend.inject(('note', 0, 11, 127))
    backend.inject(('cc', 0, 34, 5))        # jog
    backend.inject(('cc', 0, 19, 20))
    window.engine.apply_pending()
    assert [e['action'] for e in drain(window)] == \
        ['volume', 'play', 'jog', 'volume']


def test_jog_burst_accumulates_immediately(rig):
    window, backend, ctl = rig
    load_both(window)
    window.engine.command('seek', 0, RATE * 5)
    window.engine.apply_pending()
    drain(window)
    for _ in range(10):
        backend.inject(('cc', 0, 34, 1))    # +1 tick each
    window.engine.apply_pending()
    # Pass-24 inverted sign: +ticks move backward, 1 ms each.
    assert window.engine.decks[0]['position'] == \
        RATE * 5 - 10 * (RATE // 1000)


# ------------------------------------------------------------------
# Latency: mechanism (render) + model (old vs new dispatch wait)
# ------------------------------------------------------------------

def test_gesture_audible_in_next_rendered_block(rig):
    window, backend, ctl = rig
    load_both(window)
    eng = window.engine
    block = 256
    silent = eng.render(block)
    assert np.max(np.abs(silent)) == 0.0
    backend.inject(('note', 0, 11, 127))    # PLAY, mid-block arrival
    out = eng.render(block)                 # next block: sound
    assert np.max(np.abs(out)) > 0.1


def _latency_model(block):
    """Dispatch+block-quantisation wait in frames, arrival phase
    uniform over the 40 ms tick. Old: dispatch at next tick,
    apply at next block boundary after that. New: apply at next
    block boundary after arrival. Excludes transport/driver/DAC
    and the 240-frame parameter smoothing ramp."""
    tick = int(0.040 * RATE)
    old, new = [], []
    for arrival in range(0, tick, 8):
        dispatch_old = arrival + (tick - arrival % tick) % tick
        apply_old = dispatch_old + (block - dispatch_old % block) % block
        apply_new = arrival + (block - arrival % block) % block
        old.append(apply_old - arrival)
        new.append(apply_new - arrival)
    def stats(xs):
        xs = np.array(xs) / RATE * 1000.0
        return xs.mean(), np.percentile(xs, 99), xs.max()
    return stats(old), stats(new)


@pytest.mark.parametrize('block', [256, 512])
def test_dispatch_latency_model_old_vs_new(block):
    (old_mean, old_p99, old_max), (new_mean, new_p99, new_max) = \
        _latency_model(block)
    block_ms = block / RATE * 1000.0
    # New path: bounded by one audio block, mean half a block.
    assert new_max <= block_ms + 1e-9
    assert new_mean == pytest.approx(block_ms / 2, abs=0.2)
    # Old path: the 40 ms tick dominates (mean ~20 ms + block).
    assert old_mean > 18.0
    assert old_max > 38.0
    assert new_mean < old_mean / 4
