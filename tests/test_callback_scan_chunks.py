"""Large native buffers use the same final scan storage as 512 frames."""
from types import SimpleNamespace
import tracemalloc

import numpy as np
import pytest
import audio_diagnostics as diag


def make_owner():
    return SimpleNamespace(audio_telemetry=diag.AudioTelemetry(),
                           engine=SimpleNamespace(apply_pending=lambda: None))


@pytest.mark.parametrize('frames,channels', [(513, 2), (1536, 4), (4096, 4), (4097, 2)])
@pytest.mark.parametrize('converted', [False, True])
def test_scan_uses_fixed_storage_and_one_callback(monkeypatch, frames, channels, converted):
    owner = make_owner()
    x = np.full((frames, channels), -.2, np.float32)
    x[0, 0], x[511, 1] = 1.2, -.99
    x[512, 0], x[-1, -1] = np.inf, -1.03
    x[200, 1] = np.nan
    calls = []

    def render(out, n, *_):
        calls.append(n)
        out[:] = x
    render.post_src_guard = converted
    callback = diag.DeviceCallback(render, owner, 44100)
    out = np.empty_like(x)
    storage = callback._scan[channels]
    checked = []
    finite = np.isfinite

    def inspect(block, *, out):
        checked.append(len(block))
        assert block.shape == out.shape and len(block) <= 512
        assert np.shares_memory(out, storage[0])
        return finite(block, out=out)

    def fail(*args, **kwargs):
        pytest.fail('scan created a new block array')

    with monkeypatch.context() as guard:
        guard.setattr(np, 'isfinite', inspect)
        for method in ('empty', 'empty_like', 'zeros', 'zeros_like', 'nan_to_num'):
            guard.setattr(np, method, fail)
        callback(out, frames, None, None)
    assert calls == [frames] and sum(checked) == frames
    assert all(n == 512 for n in checked[:-1])
    meter = owner.audio_telemetry
    assert meter.count == 1 and meter.frames == frames
    assert meter.exceptions == 0 and meter.nonfinite == 2
    assert meter.peak == x[0, 0] and meter.output_peak == np.max(np.abs(out))
    assert meter.over_one == 2
    assert meter.channel_over == ([1, 0, 0, 1] if channels == 4 else [1, 1, 0, 0])
    assert meter.post_src_samples == (3 if converted else 0)
    assert meter.hard_clips == (0 if converted else 2)
    event, = meter.snapshot()['overload_history']['events']
    assert event['first_frame'] == 0 and event['frames'] == frames
    assert event['over_full_scale_samples'] == 2 and event['peak'] == x[0, 0]
    expected = np.nan_to_num(x, posinf=0)
    if converted:
        m = np.abs(expected) > .98
        expected[m] = np.sign(expected[m]) * (.98 + .019*np.tanh((np.abs(expected[m])-.98)/.019))
    np.testing.assert_array_equal(out, np.clip(expected, -1, 1))


def test_chunked_original_receipt_covers_first_and_last_chunks():
    x = np.zeros((4103, 2), np.float32)
    x[2, 0], x[-1, 1] = -.992, 1.1
    owner = make_owner()
    original = owner.diagnostic_original = diag.OriginalAudio(
        x, 44100, 44100, 'FLOAT', 0, 1.1, level=1., bus=2)
    out = np.empty((len(x), 4), np.float32)
    cb = diag.DeviceCallback(lambda *_: pytest.fail('unexpected DJ render'), owner, 44100)
    cb(out, len(out), None, None)
    assert original.output_complete
    assert original.receipt()['channel_peaks'] == pytest.approx([0, 0, .992, 1.])
    assert original.receipt()['frames'] == len(x)
    assert owner.audio_telemetry.hard_clips == 1
    np.testing.assert_array_equal(out[:, :2], 0)
    np.testing.assert_array_equal(out[:, 2:], np.clip(x, -1, 1))


def test_scan_peak_memory_does_not_scale_with_host_buffer(capsys):
    # Fixed-size mock source, no converter or DSP in the timed region.
    # Trace Python/NumPy peaks, including views, not total native memory.
    def render(out, *_):
        out.fill(.1)
    cb = diag.DeviceCallback(render, make_owner(), 44100)
    peaks = []
    for n in (512, 4096, 16385):
        out = np.empty((n, 4), np.float32)
        cb(out, n, None, None)
        tracemalloc.start()
        try:
            cb(out, n, None, None)
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
    with capsys.disabled():
        print('SCAN 512/4096/16385 x4 traced bytes:', peaks)
    assert not cb.telemetry.exceptions
    assert max(peaks[1:]) < peaks[0] + 16384
