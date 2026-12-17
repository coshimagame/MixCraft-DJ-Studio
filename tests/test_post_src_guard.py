"""Hardware-free regression coverage of the final native-rate boundary."""
import json
from types import SimpleNamespace

import numpy as np
import pytest

from app import _NativeRateCallback
import audio_diagnostics as diag
from engine import _soft_limit


def owner():
    decks = [dict(playing=True, key_lock=True, sync=False),
             dict(playing=False, key_lock=False, sync=True)]
    return SimpleNamespace(audio_telemetry=diag.AudioTelemetry(),
                           engine=SimpleNamespace(decks=decks, apply_pending=lambda: None))


def run(sizes, channels, hot):
    # A steep transient, already limited by the real 48 kHz mixer knee.
    x = np.zeros((5000, channels), np.float32)
    x[165:986, hot] = 2
    x[1348:2390, hot] = -2
    x[:, 1] = .18 * np.sin(np.arange(len(x)) * .12)
    _soft_limit(x)
    assert np.max(np.abs(x)) <= np.float32(.98) + 1e-7

    def source():
        pos = 0

        def fill(out, frames, *_):
            nonlocal pos
            out[:] = x[pos:pos+frames]
            pos += frames
        return _NativeRateCallback(fill, 48000, 44100, channels)

    win = owner()
    raw, protected = source(), diag.DeviceCallback(source(), win, 44100)
    blocks = []
    for frames in sizes:
        before = np.empty((frames, channels), np.float32)
        after = np.empty_like(before)
        raw(before, frames, None, None)
        protected(after, frames, None, None)
        blocks.append((before, after))
    before, after = (np.concatenate(p) for p in zip(*blocks))
    snap = win.audio_telemetry.snapshot()
    assert snap['callback_exceptions'] == snap['hard_clipped_samples'] == 0
    assert snap['peak'] == np.max(np.abs(before)) > 1
    assert snap['output_peak'] == np.max(np.abs(after)) < 1
    assert np.min(before[:, hot]) < -1 and np.max(before[:, hot]) > 1
    assert snap['over_full_scale_samples'] == np.count_nonzero(np.abs(before) > 1)
    counts = np.count_nonzero(np.abs(before) > 1, axis=0).tolist()
    assert snap['over_full_scale_by_channel'] == counts + [0] * (4-channels)
    assert counts[hot] == sum(counts)
    large = np.abs(before) > np.float32(.98)
    assert snap['post_src_knee_samples'] == np.count_nonzero(large)
    np.testing.assert_array_equal(after[~large], before[~large])
    a = before[large].astype(np.float64)
    expected = np.sign(a) * (.98 + .019 * np.tanh((np.abs(a) - .98) / .019))
    np.testing.assert_allclose(after[large], expected, rtol=0, atol=2e-7)
    history = snap['overload_history']
    assert history['total'] > 0 and not history['dropped']
    assert sum(e['over_full_scale_samples'] for e in history['events']) == sum(counts)
    for event in history['events']:
        assert event['deck_a'] == win.engine.decks[0]
        assert event['deck_b'] == win.engine.decks[1]
        assert event['src_ms'] >= 0 and event['render_ms'] >= 0
    return after, snap


@pytest.mark.parametrize('channels,hot', [(2, 0), (4, 0), (4, 3)])
def test_src_only_rounds_transients_without_crossfeed_or_block_gain(channels, hot, capsys):
    x, snap = run([512]*8, channels, hot)
    for sizes in ([256]*16, [1, 511, 17, 1007, 256, 768, 1536]):
        y, _ = run(sizes, channels, hot)
        np.testing.assert_allclose(x, y, rtol=0, atol=1e-6)
    with capsys.disabled():
        print('SRC step: channels=%d hot=%d pre=%.7f post=%.7f over=%d hard=%d' %
              (channels, hot, snap['peak'], snap['output_peak'],
               snap['over_full_scale_samples'], snap['hard_clipped_samples']))


@pytest.mark.parametrize('audition', [False, True])
def test_original_and_non_src_paths_preserve_near_full_scale_and_safety_clamp(audition):
    x = np.array([[.981, -.999], [-1., 1.], [1.02, -1.03]], dtype=np.float32)
    win = owner()
    def copy(out, *_):
        out[:] = x
    if audition:
        win.diagnostic_original = diag.OriginalAudio(x, 44100, 44100, 'FLOAT', 0, 1.03, level=1.)
        source = _NativeRateCallback(lambda *_: pytest.fail('DJ path'), 48000, 44100, 2)
    else:
        source = copy
    out = np.empty_like(x)
    diag.DeviceCallback(source, win, 44100)(out, len(x), None, None)
    np.testing.assert_array_equal(out, np.clip(x, -1, 1))
    snap = win.audio_telemetry.snapshot()
    assert snap['post_src_knee_samples'] == 0
    assert snap['over_full_scale_samples'] == snap['hard_clipped_samples'] == 2
    assert snap['output_peak'] == 1
    event, = snap['overload_history']['events']
    assert event['original'] is audition
    assert event['src_ms'] is event['render_ms'] is event['deck_a'] is None
    if audition:
        assert win.diagnostic_original.receipt()['channel_peaks'] == [1., 1.]


def test_near_ceiling_and_nonfinite_with_guard_and_reused_scratch():
    win = owner()
    samples = np.array([[np.nan, np.inf, -np.inf, .98],
                        [-.98, -.981, -.99, -.997],
                        [.99, .998, -1.02, np.finfo(np.float32).max]], np.float32)

    def fill(out, *_):
        out[:] = samples
    fill.post_src_guard = True
    cb = diag.DeviceCallback(fill, win, 44100)
    out = np.empty_like(samples)
    with np.errstate(over='raise', invalid='raise'):
        cb(out, len(out), None, None)
    assert np.isfinite(out).all() and np.max(np.abs(out)) < 1
    np.testing.assert_array_equal(out[0, :3], 0)
    assert out[0, 3] == samples[0, 3] and out[1, 0] == samples[1, 0]
    assert np.all(np.diff(out[1]) < 0)
    assert win.audio_telemetry.nonfinite == 3
    assert win.audio_telemetry.over_one == 2
    assert win.audio_telemetry.exceptions == win.audio_telemetry.hard_clips == 0
    samples.fill(.15)
    cb(out, len(out), None, None)
    np.testing.assert_array_equal(out, samples)


def test_fault_histories_survive_slow_ring_churn_and_report_wrap(monkeypatch):
    win = owner()
    # One 12 ms callback, one 30 ms start interval, then 600 slow (3 ms)
    # callbacks within their 10 ms budgets. 140 overloaded blocks.
    blocks = 602
    times = []
    for i in range(blocks):
        start = 10 + i*.01 + (.02 if i else 0.)
        times.extend((start, start + (.012 if not i else .003)))
    clock = iter(times)
    monkeypatch.setattr(diag, 'time', SimpleNamespace(perf_counter=lambda: next(clock)))
    callback = diag.DeviceCallback(lambda out, *_: out.fill(1.1 if win.audio_telemetry.count < 140 else 0),
                                   win, 48000)
    for _ in range(blocks):
        callback(np.empty((480, 2), np.float32), 480, None, None)
    report = win.audio_telemetry.snapshot()
    json.dumps(report, allow_nan=False)
    assert report['slow_callback_count'] == blocks
    assert report['slow_callback_events'][0]['at_seconds'] > .5
    assert report['deadline_history']['total'] == report['deadline_misses'] == 1
    assert report['start_gap_history']['total'] == report['extra_block_gap_count'] == 1
    miss, = report['deadline_history']['events']
    gap, = report['start_gap_history']['events']
    assert miss['first_frame'] == 0 and miss['elapsed_ms'] == pytest.approx(12.)
    assert gap['first_frame'] == 480 and gap['extra_start_gap_ms'] == pytest.approx(20.)
    history = report['overload_history']
    assert history['total'] == 140 and history['dropped'] == 12
    assert [r['first_frame'] for r in history['events']] == list(range(12*480, 140*480, 480))
    assert 'deadline_history' not in win.audio_telemetry.summary()
