"""Restart before a deck's 2 ms release reaches silence. No Qt or device."""
import numpy as np
import pytest

from engine import Engine, RATE, Track


def playing():
    e = Engine()
    e.auto_sync = False
    e.cross = e._cur['cross'] = 0.
    e.cue_decks = {0}
    t = np.arange(RATE)/RATE
    audio = np.column_stack([.36*np.sin(2*np.pi*440*t+p)
                             for p in (0., np.pi/2)]).astype(np.float32)
    audio.flags.writeable = False
    e.command('load', 0, Track('probe', audio, np.zeros(1), 120., 1.))
    e.command('play', 0, True)
    cue = np.empty((1018, 2), np.float32)
    before = e.render(1018, cue)
    return e, audio, before[-1:]


@pytest.mark.parametrize('gap', [0, 1, 8, 32, 64, 95, 96, 512])
@pytest.mark.parametrize('stop', ['play_toggle', 'cue_press'])
def test_immediate_restart_smooth_and_in_time(gap, stop):
    e, audio, before = playing()
    e.command(stop, 0)
    pieces = [before]
    def render(n):
        cue = np.empty((n, 2), np.float32)
        y = e.render(n, cue)
        np.testing.assert_array_equal(y, cue)
        pieces.append(y)
    if gap:
        render(gap)
    e.command('play_toggle', 0)
    for n in (1, 7, 16, 32, 40, 416):
        render(n)
    y = np.concatenate(pieces)
    # CUE restarts at source frame 0, which is deliberately PCM exact
    # after a fully finished release, including non-zero first samples.
    if gap < 96 or stop == 'play_toggle':
        assert np.max(np.abs(np.diff(y, axis=0))) < .035
    else:
        np.testing.assert_array_equal(y[-512:], audio[:512])
    pos = 1018 if stop == 'play_toggle' else 0
    assert e.frame == 1018+gap+512
    assert e.decks[0]['position'] == pos+512
    np.testing.assert_array_equal(y[-272:], audio[pos+240:pos+512])
    events = []
    while not e.events.empty():
        events.append(e.events.get())
    assert [x['frame'] for x in events[-2:]] == [1018, 1018+gap]
    assert events[-1]['action'] == 'play' and events[-1]['value'] is True


def test_restart_cannot_reintroduce_an_unmonitored_tail_or_unmute_master():
    e, _, _ = playing()
    e.command('volume', 0, 0.)
    # Request the CUE bus on the block preceding STOP as well.
    e.render(512, np.empty((512, 2), np.float32))
    e.command('play', 0, False)
    cue = np.empty((16, 2), np.float32)
    assert not e.render(16, cue).any()
    assert cue.any()
    e.cue_decks.clear()
    e.command('play', 0, True)
    for _ in range(7):
        assert not e.render(16, cue).any()
        assert not cue.any()


def test_repeated_restart_uses_current_bus_level_and_does_not_accumulate():
    e, _, before = playing()
    blocks = [before]
    for _ in range(16):
        for n in (7, 33):
            e.command('play_toggle', 0)
            blocks.append(e.render(n))
    e.command('play', 0, False)
    blocks.append(e.render(128))
    y = np.concatenate(blocks)
    assert np.isfinite(y).all()
    assert np.max(np.abs(y)) <= .361
    assert np.max(np.abs(np.diff(y, axis=0))) < .035
    assert not y[-32:].any()
    assert e.decks[0]['position'] == 1018+16*33
