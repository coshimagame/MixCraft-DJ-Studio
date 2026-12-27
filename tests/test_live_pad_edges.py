"""Replaying DDJ top jog and hot cue on read-only PCM. No GUI or hardware."""
import numpy as np
import pytest

from engine import Engine, RATE, Track


def prepare(rate=1., frequency=440., deck=0, key_lock=True):
    e = Engine()
    e.auto_sync = False
    e.cue_decks = {deck}
    e.cross = e._cur['cross'] = float(deck)
    t = np.arange(2*RATE)/RATE
    x = np.column_stack([.36*np.sin(2*np.pi*frequency*t+p)
                         for p in (0., np.pi/2)]).astype(np.float32)
    x.flags.writeable = False
    e.command('load', deck, Track('probe', x, np.zeros(1), 120., 1.))
    e.command('key_lock', deck, key_lock)
    e.command('tempo', deck, rate)
    e.command('play', deck, True)
    before = e.render(1018, np.empty((1018, 2), np.float32))
    e.decks[deck]['hotcues'][1] = 17000
    return e, x, before


@pytest.mark.parametrize('action,value', [('jog', 48), ('jog', -480), ('hotcue_jump', 1)])
@pytest.mark.parametrize('rate,lock', [(1., True), (1.08, True), (.92, False)])
@pytest.mark.parametrize('frequency', [440., 1000.])
def test_active_jump_keeps_the_clock_and_bounds_step(action, value, rate, lock, frequency):
    e, x, before = prepare(rate, frequency, key_lock=lock)
    pos = e.decks[0]['position']
    e.command(action, 0, value)
    cue = np.empty((512, 2), np.float32)
    y = e.render(len(cue), cue)
    np.testing.assert_array_equal(y, cue)
    np.testing.assert_array_equal(y[0], before[-1])
    assert np.max(np.abs(np.diff(y, axis=0))) < (.05 if frequency == 440 else .078)
    assert .20 < np.sqrt(np.mean(y**2)) < .29
    assert e.frame == 1530
    start = pos+value if action == 'jog' else 17000
    assert e.decks[0]['position'] == pytest.approx(start + len(cue)*rate)
    if rate == 1.:
        np.testing.assert_array_equal(y[48:], x[int(start)+48:int(start)+512])
    while not e.events.empty():
        event = e.events.get()
    assert (event['action'], event['frame'], event['value']) == (action, 1018, value)


def test_short_callbacks_and_repeated_touches_keep_deltas_and_level():
    def run(chunks):
        e, x, before = prepare(deck=1)
        e.command('jog', 1, 96)
        e.command('jog', 1, -48)
        result = np.concatenate([e.render(n) for n in chunks])
        assert e.decks[1]['position'] == 1018 + 48 + sum(chunks)
        return result
    np.testing.assert_array_equal(run([1, 7, 16, 23, 1, 464]), run([512]))
    e, x, before = prepare()
    blocks = [before[-1:]]
    for i in range(40):
        e.command('jog', 0, 48 if i % 2 else -48)
        blocks.append(e.render(32))
    blocks.append(e.render(512))
    y = np.concatenate(blocks)
    assert np.max(np.abs(np.diff(y, axis=0))) < .05
    assert np.sqrt(np.mean(y[:-512]**2)) > .12
    assert e.decks[0]['position'] == len(before)+40*32+512
    np.testing.assert_array_equal(y[-464:], x[1018+40*32+48:1018+40*32+512])


def test_opposing_commands_and_cancelled_jump_are_transparent():
    e, x, before = prepare()
    e.command('jog', 0, 480)
    e.command('jog', 0, -480)
    np.testing.assert_array_equal(e.render(256), x[1018:1274])
    e.command('hotcue_jump', 0, 1)
    e.render(5)
    e.command('seek', 0, 0)
    np.testing.assert_array_equal(e.render(512), x[:512])
    e.command('jog', 0, 48)
    e.render(4)
    e.command('load', 0, Track('silence', np.zeros_like(x), np.zeros(1), 120., 1.))
    e.command('play', 0, True)
    np.testing.assert_array_equal(e.render(512), 0.)


def test_jump_on_cued_deck_does_not_leak_into_master():
    e, x, before = prepare()
    e.command('load', 1, Track('other', np.full_like(x,.13), np.zeros(1), 120., 1.))
    e.command('play', 1, True)
    e.cross = e._cur['cross'] = 1.
    e.command('volume', 0, 0.)
    e.command('eq_low', 0, .75)
    e.command('filter', 0, .4)
    cue = np.empty((512, 2), np.float32)
    e.render(512, cue)
    last = cue[-1].copy()
    e.command('hotcue_jump', 0, 1)
    master = e.render(512, cue)
    np.testing.assert_array_equal(master, np.float32(.13))
    np.testing.assert_array_equal(last, cue[0])
    assert np.isfinite(cue).all() and np.max(np.abs(cue)) > .1
    assert e.decks[1]['position'] == 1024
