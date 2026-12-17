"""Playback-load optimisations (2026-12-16): equivalence guards.

The real-machine symptom was deadline overruns during two-deck
key-locked playback (p99 3.81 ms, 119 misses) while silence was
clean. These tests pin the sound-identical claims of the fast
paths; timing itself is measured offline by
tools/measure_playback_callback.py, never asserted here.
"""
import numpy as np

from engine import Engine, Track, _OnePole, _smooth


def signal(n=20000, seed=5):
    rng = np.random.default_rng(seed)
    t = np.arange(n) / 48000
    return np.column_stack((
        .3 * np.sin(2 * np.pi * 220 * t) + rng.standard_normal(n) * .02,
        .25 * np.sin(2 * np.pi * 330 * t) + rng.standard_normal(n) * .02,
    )).astype(np.float32)


def test_onepole_advance_matches_run_state_across_block_sizes():
    x = signal().astype(np.float64)
    for cutoff in (20, 200, 4000, 20000):
        ran, advanced = _OnePole(cutoff), _OnePole(cutoff)
        pos = 0
        for n in (1, 7, 256, 279, 512, 4097, 63):
            block = x[pos:pos + n]
            ran.run(block)
            advanced.advance(block)
            pos += n
            np.testing.assert_allclose(advanced.state, ran.state,
                                       rtol=0, atol=1e-12)


def test_onepole_run_alpha_matches_constant_alpha_array():
    x = signal().astype(np.float64)
    a, b = _OnePole(20000), _OnePole(20000)
    alpha = 0.123
    expected = a.run(x, np.full(len(x), alpha))
    actual = b.run_alpha(x, alpha)
    np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-14)
    np.testing.assert_allclose(b.state, a.state, rtol=0, atol=1e-14)


def test_smooth_settled_constant_and_ramp_values_unchanged():
    state = {'v': 1.0}
    settled = _smooth(state, 'v', 1.0, 279)
    assert state['v_const'] == 1.0
    np.testing.assert_array_equal(settled, np.full(279, 1.0))
    # A changed target ramps over 240 frames exactly as before.
    ramp = _smooth(state, 'v', 0.0, 279)
    assert state['v_const'] is None
    expected = np.full(279, 0.0)
    expected[:240] = 1.0 - np.arange(240) / 240
    np.testing.assert_allclose(ramp, expected, rtol=0, atol=1e-15)
    # Once the ramp has finished the constant path returns.
    settled = _smooth(state, 'v', 0.0, 279)
    assert state['v_const'] == 0.0
    np.testing.assert_array_equal(settled, np.zeros(279))


def render_engine(eq_filter_at=None, blocks=60):
    """Two key-locked decks; optionally engage EQ/FILTER midway."""
    eng = Engine()
    eng.auto_sync = False
    eng.cue_decks = {0, 1}
    for deck, rate in enumerate((0.98, 1.03)):
        track = Track(f't{deck}', signal(200000, seed=deck + 1),
                      np.zeros(1), 128, 1)
        eng.command('load', deck, track)
        eng.command('tempo', deck, rate)
        eng.command('play', deck, True)
    master, cue_out = [], []
    for i in range(blocks):
        if eq_filter_at is not None and i == eq_filter_at:
            for deck in (0, 1):
                eng.command('eq_low', deck, 1.4)
                eng.command('eq_high', deck, 0.6)
                eng.command('filter', deck, 0.35)
        cue = np.empty((279, 2), np.float32)
        master.append(eng.render(279, cue))
        cue_out.append(cue)
    return np.concatenate(master), np.concatenate(cue_out)


def test_neutral_then_engaged_eq_filter_has_no_activation_jump():
    # Engaging EQ/FILTER after neutral playback must not click:
    # histories stayed warm through the closed-form advance.
    master, _ = render_engine(eq_filter_at=30)
    boundary = 30 * 279
    steps = np.max(np.abs(np.diff(master[boundary - 600:boundary + 600],
                                  axis=0)))
    steady = np.max(np.abs(np.diff(master[boundary - 6000:boundary - 600],
                                   axis=0)))
    assert steps < steady * 3 + 0.05


def test_neutral_render_is_deterministic_and_finite():
    first = render_engine()
    second = render_engine()
    np.testing.assert_array_equal(first[0], second[0])
    np.testing.assert_array_equal(first[1], second[1])
    assert np.isfinite(first[0]).all() and np.isfinite(first[1]).all()
    assert np.max(np.abs(first[0])) > 0.01  # actually audible material
