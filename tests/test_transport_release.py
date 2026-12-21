"""An explicit PLAY stop/CUE return must not introduce a full-scale edge."""
import numpy as np
import pytest

from app import _NativeRateCallback
from engine import Engine, Track, RATE


def deck():
    e = Engine()
    e.cross = e._cur['cross'] = 0.
    e.auto_sync = False
    e.cue_decks = {0}
    t = np.arange(RATE * 2) / RATE
    x = np.column_stack([.36*np.sin(2*np.pi*440*t+phase)
                         for phase in (0., np.pi/2)]).astype(np.float32)
    x.flags.writeable = False
    e.command('load', 0, Track('test', x, np.zeros(1), 120, 1))
    return e


@pytest.mark.parametrize('stop', ['play', 'cue_press', 'cue_release', 'cue_jump'])
def test_transport_stop_native_boundary_and_journal(stop):
    e = deck()
    e.command('cue_press' if stop == 'cue_release' else 'play', 0, True)
    def render(out, frames, *_):
        out[:, :2] = e.render(frames, out[:, 2:])
    cb = _NativeRateCallback(render, RATE, 44100, 4)
    before, after = (np.empty((512, 4), np.float32) for _ in range(2))
    for i in range(50):
        cb(before, 512, None, None)
    position, when = e.decks[0]['position'], e.frame
    e.command(stop, 0, False if stop == 'play' else None)
    cb(after, 512, None, None)
    assert not e.decks[0]['playing']
    assert e.decks[0]['position'] == (position if stop == 'play' else 0)
    assert np.max(np.abs(np.diff(np.vstack([before[-1:], after]), axis=0))) < .03
    assert not after[200:].any()
    np.testing.assert_array_equal(after[:, :2], after[:, 2:])
    while not e.events.empty():
        event = e.events.get()
    assert event['frame'] == when
    assert event['action'] == {'play':'play', 'cue_release':'cue_preview_end'}.get(stop, 'cue_jump')


def test_split_release_is_independent_and_does_not_unmute_bus():
    e = deck()
    e.command('volume', 0, 0)
    e.command('play', 0, True)
    e.command('load', 1, Track('other', np.full((4000, 2), .25, np.float32), np.zeros(1), 120, 1))
    e.command('play', 1, True)
    e.cross = e._cur['cross'] = 1.
    cue = np.zeros((512, 2), np.float32)
    e.render(512, cue)
    last = cue[-1].copy()
    e.command('play', 0, False)
    tail = []
    for n in (1, 23, 71, 17, 512):
        cue = np.zeros((n, 2), np.float32)
        np.testing.assert_array_equal(e.render(n, cue), .25)
        tail.append(cue)
    y = np.concatenate(tail)
    np.testing.assert_array_equal(y[0], last)
    assert not y[95:].any()
    assert np.all(np.diff(np.abs(y), axis=0) <= 0)
    assert e.decks[0]['position'] == 512
    assert e.decks[1]['position'] == 512 + len(y)


def test_monitor_change_does_not_reveal_previous_audio_and_reload_cancels_tail():
    e = deck()
    e.cue_decks.clear()
    e.command('play', 0, True)
    e.render(512)
    e.cue_decks = {0}
    e.command('play', 0, False)
    cue = np.ones((32, 2), np.float32)
    assert e.render(32, cue).any()
    assert not cue.any()
    e.command('load', 0, e.decks[0]['track'])
    assert not e.render(32, cue).any()
    assert not cue.any()


def test_rapid_play_stop_play_preserves_transport_clock():
    e = deck()
    e.command('play', 0, True)
    e.render(1024)
    e.command('play_toggle', 0)
    e.command('play_toggle', 0)
    e.render(32)
    assert e.decks[0]['position'] == 1056 and e.decks[0]['playing']
    assert e.decks[0]['_release'] is None
