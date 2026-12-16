"""Streaming SRC equivalence, clocks, routing, and allocation regressions.

Tolerance note (2026-12-16 playback-load optimisation): the direct
polyphase matmul accumulates the same 96 kernel taps in a different
order than the frozen reference gather, so outputs differ at
float32 rounding level (measured max 4.2e-7, about -128 dBFS).
atol is 1e-6 for that reason; kernel, phase, history and source
clock assertions are unchanged and exact.

CI only under the hardware import guard. The frozen converter is independent
of the implementation under test; no audio device or actual callback is opened.
"""
import math
import numpy as np
import pytest

from app import _NativeRateCallback
from reference_output_src import ReferenceRateCallback


def make_source(audio):
    state = {'position': 0, 'calls': []}
    def read(out, count, info, status):
        start = state['position']
        out[:] = audio[start:start + count]
        state['position'] += count
        state['calls'].append((start, count, info, status))
    return read, state


def material(kind, n, channels):
    rng = np.random.default_rng(1208)
    audio = rng.uniform(-.7, .7, (n, channels)).astype('float32')
    if kind == 'silence':
        audio.fill(0)
    elif kind == 'impulse':
        audio.fill(0)
        for c in range(channels):
            audio[[0, 95+c, 511+c, 1023+c], c] = .8
    elif kind == 'dc':
        audio[:] = np.linspace(-.3, .3, channels)
    elif kind == 'separate':
        t = np.arange(n) / 48000
        for c in range(channels):
            audio[:, c] = .2*np.sin(2*np.pi*(440+317*c)*t)
        audio[:, 1] = 0
    elif kind == 'dynamic':
        audio[n//4:n//2] *= 1e-8
        audio[n//2:3*n//4] = 0
    return audio


@pytest.mark.parametrize('rates', [(48000,44100), (48000,32000), (96000,44100), (44100,22050)])
@pytest.mark.parametrize('channels', [2, 4])
@pytest.mark.parametrize('kind', ['silence', 'impulse', 'dc', 'separate', 'noise', 'dynamic'])
def test_pcm_history_phase_and_source_clock_match_reference(rates, channels, kind):
    sizes = [0, 1, 17, 256, 511, 557, 1024, 8193, 0, 63, 4097, 1]
    source_rate, output_rate = rates
    count = math.ceil(sum(sizes)*source_rate/output_rate)
    audio = material(kind, count, channels)
    read, state = make_source(audio)
    ref_read, ref_state = make_source(audio)
    actual = _NativeRateCallback(read, *rates, channels)
    reference = ReferenceRateCallback(ref_read, *rates, channels)
    np.testing.assert_array_equal(actual.kernel, reference.kernel)
    assert actual.delay_seconds == reference.delay_seconds
    for n in sizes:
        out, expected = np.empty((n, channels), np.float32), np.empty((n, channels), np.float32)
        actual(out, n, 'clock', 'status')
        reference(expected, n, 'clock', 'status')
        np.testing.assert_allclose(out, expected, rtol=0, atol=1e-6)
        np.testing.assert_array_equal(actual.history, reference.history)
        assert actual.phase == reference.phase
        assert np.isfinite(out).all()
        if kind == 'separate':
            np.testing.assert_array_equal(out[:, 1], 0)
    assert state == ref_state  # Same source calls, samples and time/status handoff.


def test_every_fractional_phase_and_chunk_partition():
    audio = material('noise', 5000, 4)
    outputs = []
    for cls, sizes in [(_NativeRateCallback, [1]*441),
                       (_NativeRateCallback, [441]),
                       (ReferenceRateCallback, [1]*441)]:
        read, state = make_source(audio)
        converter = cls(read, 48000, 44100, 4)
        pieces, phases = [], set()
        for n in sizes:
            phases.add(converter.phase)
            out = np.empty((n, 4), np.float32)
            converter(out, n, None, None)
            pieces.append(out)
        if len(sizes) > 1:
            assert len(phases) == 147
        assert state['position'] == 480
        outputs.append(np.concatenate(pieces))
    np.testing.assert_array_equal(outputs[0], outputs[1])
    np.testing.assert_allclose(outputs[0], outputs[2], rtol=0, atol=1e-6)


def test_engine_events_and_master_cue_match_through_converter():
    from engine import Engine, Track
    track = Track('generated SRC regression', material('separate', 100000, 2), np.zeros(1), 120, 1)
    def run(cls):
        eng = Engine()
        eng.auto_sync = False
        eng.cue_decks = {1}
        for deck in (0, 1):
            eng.command('load', deck, track)
            eng.command('tempo', deck, .95 if deck == 0 else 1.05)
            eng.command('play', deck, True)
        recorded, sizes, result = [], [], []
        def render(out, n, *_):
            cue = np.empty((n, 2), np.float32)
            master = eng.render(n, cue)
            recorded.append(master.copy())
            sizes.append(n)
            out[:, :2], out[:, 2:] = master, cue
        cb = cls(render, 48000, 44100, 4)
        for i in range(75):
            for deck in (0, 1):
                eng.command('filter', deck, .3 if i % 2 else .7)
                eng.command('volume', deck, 0 if deck == 1 else .8)
            eng.command('master', None, 0 if i > 50 else .7)
            n = [256, 557, 511][i % 3]
            out = np.empty((n, 4), np.float32)
            cb(out, n, None, None)
            result.append(out)
        events = []
        while not eng.events.empty():
            events.append(eng.events.get())
        return np.concatenate(result), np.concatenate(recorded), events, sizes
    actual, reference = run(_NativeRateCallback), run(ReferenceRateCallback)
    np.testing.assert_allclose(actual[0], reference[0], rtol=0, atol=1e-6)
    np.testing.assert_array_equal(actual[1], reference[1])  # WAV tap is before SRC.
    assert actual[2:] == reference[2:]  # Control timestamps and render sizes.
    assert np.max(np.abs(actual[0][-256:, 2:])) > .01  # Cue survives closed faders.
    np.testing.assert_array_equal(actual[0][-256:, :2], 0)


def test_temporary_allocation_peak_is_lower_than_frozen_reference():
    import tracemalloc
    audio = material('noise', 3000, 4)
    peaks = []
    for cls in (_NativeRateCallback, ReferenceRateCallback):
        read, _ = make_source(audio)
        cb = cls(read, 48000, 44100, 4)
        out = np.empty((512, 4), np.float32)
        cb(out, len(out), None, None)
        tracemalloc.start()
        try:
            cb(out, len(out), None, None)
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
    # Structural regression, not a shared-runner timing assertion. NumPy's
    # traced gather dominates the old path; native allocator memory is excluded.
    assert peaks[0] < peaks[1] / 2, peaks
