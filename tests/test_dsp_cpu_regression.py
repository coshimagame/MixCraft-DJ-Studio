"""Acoustic equivalence to the pre-optimization implementation, not timing gates.

CPU measurements run separately on the same CI host; shared-runner timing is
not a deterministic unit test and is not proof of real-device deadlines.
"""
import numpy as np
import pytest

from engine import _OnePole, _TimeStretcher, STRETCH_WINDOW, STRETCH_HOP
from reference_wsola import ReferenceTimeStretcher


class CorrectedOnsetReference(ReferenceTimeStretcher):
    """Keep the frozen oracle, replacing only its known erased frames.

    Four frames at the 1024 window (seven at the old 2048):
    the Hann envelope stays under the division threshold for
    that long at the very start.
    """

    def reset(self, position):
        super().reset(position)
        self.start = int(round(position))
        self.emitted = 0

    def read(self, audio, rate, frames, loop):
        result = super().read(audio, rate, frames, loop)
        n = min(frames, 4 - self.emitted)
        if n > 0:
            np.testing.assert_array_equal(result[:n], 0)
            result[:n] = self._source(audio, self.start + self.emitted, n, loop)
        self.emitted += frames
        return result


def signal(kind, n=100000):
    t = np.arange(n) / 48000
    if kind == 'silence':
        return np.zeros((n, 2), np.float32)
    if kind == 'dc':
        x = np.full((n, 2), .2, np.float32)
        x[n//2:, 1] = -.3
        return x
    if kind == 'periodic':
        return np.column_stack((.3*np.sin(2*np.pi*1000*t), .2*np.sin(2*np.pi*2000*t))).astype('float32')
    if kind == 'chirp':
        return np.column_stack((.3*np.sin(2*np.pi*(80*t + 2000*t*t)),
                                .2*np.sin(2*np.pi*(200*t + 3000*t*t)))).astype('float32')
    rng = np.random.default_rng(20261207)
    x = rng.uniform(-.4, .4, (n, 2)).astype('float32')
    if kind == 'left_only':
        x[:, 1] = 0
    elif kind == 'opposite':
        x[:, 1] = -x[:, 0]
    elif kind == 'dynamic':
        x[n//4:n//2] *= 1e-8
        x[n//2:3*n//4] = 0
    return x


@pytest.mark.parametrize('kind', ['silence', 'dc', 'periodic', 'chirp', 'noise', 'left_only', 'opposite', 'dynamic'])
@pytest.mark.parametrize('rate', [.85, 1.05, 1.18])
def test_stretch_matches_frozen_reference_across_boundaries(kind, rate):
    audio = signal(kind)
    actual, reference = _TimeStretcher(), CorrectedOnsetReference()
    # The frozen mono search is blind to exact polarity cancellation.
    # The reference for [x, -x] is [x, x] with R inverted after stretching.
    oracle_audio = audio.copy() if kind == 'opposite' else audio
    if kind == 'opposite':
        oracle_audio[:, 1] *= -1
    for size in [0, 1, 7, 256, 557, 16383, 20000, 63, 17000, 20000]:
        result = actual.read(audio, rate, size, None)
        expected = reference.read(oracle_audio, rate, size, None)
        if kind == 'opposite':
            expected[:, 1] *= -1
        np.testing.assert_allclose(result, expected, atol=2e-7, rtol=0)
        assert np.isfinite(result).all()
        if kind == 'left_only':
            np.testing.assert_array_equal(result[:, 1], 0)


def test_stretch_rate_changes_loop_and_seek_preserve_reference():
    audio = signal('noise', 12000)
    actual, reference = _TimeStretcher(), CorrectedOnsetReference()
    for position, loop in [(0, None), (11000, None), (500, (200, 1400)), (11900, None)]:
        actual.reset(position)
        reference.reset(position)
        for i in range(12):
            n = [1, 256, 557, 4097][i % 4]
            rate = [.95, 1.18, .85, 1.05][i % 4]
            np.testing.assert_allclose(actual.read(audio, rate, n, loop),
                                       reference.read(audio, rate, n, loop), atol=2e-7, rtol=0)


def test_working_storage_is_bounded_and_returned_blocks_are_owned():
    audio = signal('noise')
    st = _TimeStretcher()
    buffers = st.out, st.env
    first = st.read(audio, .95, 557, None)
    saved = first.copy()
    st.read(audio, .95, 70000, None)
    st.reset(250)
    st.read(audio, 1.05, 100, None)
    assert st.out is buffers[0] and st.env is buffers[1]
    assert len(st.out) <= 16384 + STRETCH_WINDOW + STRETCH_HOP
    np.testing.assert_array_equal(first, saved)


def test_stretch_chunk_partition_does_not_drop_or_repeat_samples():
    audio = signal('noise')
    whole, split = _TimeStretcher(), _TimeStretcher()
    expected = whole.read(audio, .95, 70000, None)
    parts, remaining, i = [], len(expected), 0
    while remaining:
        n = min(remaining, [1, 7, 256, 557, 4097][i % 5])
        parts.append(split.read(audio, .95, n, None))
        remaining -= n
        i += 1
    np.testing.assert_array_equal(np.concatenate(parts), expected)


def test_moving_filter_matches_scalar_recurrence_and_block_partition():
    x = signal('noise', 1900).astype('float64')
    alpha = np.r_[np.linspace(.0001, .95, 240), np.full(450, .95),
                  np.linspace(.95, .001, 333), np.full(877, .001)]
    expected = np.empty_like(x)
    state = np.array([.1, -.2])
    for i in range(len(x)):
        state = state + alpha[i] * (x[i] - state)
        expected[i] = state
    for chunks in [(1900,), (1, 7, 256, 557)]:
        filt = _OnePole(200)
        filt.state = np.array([.1, -.2])
        outputs, pos, i = [], 0, 0
        while pos < len(x):
            n = min(chunks[i % len(chunks)], len(x)-pos)
            outputs.append(filt.run(x[pos:pos+n], alpha[pos:pos+n]))
            pos += n
            i += 1
        np.testing.assert_allclose(np.concatenate(outputs), expected, rtol=0, atol=2e-14)


def test_two_decks_controls_cue_and_event_timestamps_match_reference(monkeypatch):
    import engine
    from reference_wsola import ReferenceOnePole
    track = engine.Track('generated regression', signal('noise'), np.zeros(1), 120, 1)
    def render():
        eng = engine.Engine()
        eng.auto_sync = False
        eng.cue_decks = {0, 1}
        for deck, rate in enumerate((.95, 1.05)):
            eng.command('load', deck, track)
            eng.command('tempo', deck, rate)
            eng.command('play', deck, True)
        master, headphones = [], []
        for i in range(80):
            n = [256, 557, 512][i % 3]
            if i % 5 == 0:
                value = .3 if i % 2 else .7
                for deck in (0, 1):
                    for control in ('eq_low', 'eq_mid', 'eq_high', 'filter', 'gain', 'volume'):
                        eng.command(control, deck, value)
                eng.command('cross', None, value)
                eng.command('master', None, value)
            cue = np.empty((n, 2), np.float32)
            master.append(eng.render(n, cue))
            headphones.append(cue)
        events = []
        while not eng.events.empty():
            events.append(eng.events.get())
        return np.concatenate(master), np.concatenate(headphones), events
    current = render()
    monkeypatch.setattr(engine, '_TimeStretcher', CorrectedOnsetReference)
    monkeypatch.setattr(engine, '_OnePole', ReferenceOnePole)
    baseline = render()
    np.testing.assert_allclose(current[0], baseline[0], atol=2e-7, rtol=0)
    np.testing.assert_allclose(current[1], baseline[1], atol=2e-7, rtol=0)
    assert current[2] == baseline[2]
