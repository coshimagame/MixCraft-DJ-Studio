"""Recovery must never undo fail-silent output or replay an original audition."""
from types import SimpleNamespace

import numpy as np
import pytest

from audio_diagnostics import AudioTelemetry, DeviceCallback, OriginalAudio


class Probe:
    def __init__(self, channels=4):
        self.channels = channels
        self.owner = SimpleNamespace(audio_telemetry=AudioTelemetry(),
                                     engine=SimpleNamespace(apply_pending=lambda: None))
        self.cb = DeviceCallback(self.render, self.owner, 44100)

    def render(self, out, *_):
        out.fill(self.value)
        if self.fail:
            raise RuntimeError('test render failure')

    def block(self, value, *, late=False, fail=False, timestamp=0.):
        self.value, self.fail = value, fail
        out = np.full((64, self.channels), np.nan, np.float32)
        if late:
            self.owner.audio_telemetry.previous_start -= .05
        self.cb(out, len(out), SimpleNamespace(outputBufferDacTime=timestamp),
                SimpleNamespace(output_underflow=True) if late else None)
        return out


@pytest.mark.parametrize('channels', [2, 4])
@pytest.mark.parametrize('during', [True, False])
@pytest.mark.parametrize('fault', ['render', 'nonfinite', 'fade'])
def test_recovery_cannot_resurrect_audio_after_a_fault(channels, during, fault, monkeypatch):
    p = Probe(channels)
    p.block(.6)
    if during:
        assert p.block(-.2, late=True)[0, 0] == np.float32(.6)
    if fault == 'fade':
        def fail(*args, **kwargs):
            raise RuntimeError('fade error')
        monkeypatch.setattr(p.cb, '_recover_underflow', fail)
    y = p.block(np.nan if fault == 'nonfinite' else .7, late=not during, fail=fault=='render')
    np.testing.assert_array_equal(y, 0)
    meter = p.owner.audio_telemetry
    assert meter.exceptions == int(fault != 'nonfinite')
    assert meter.nonfinite == (64 * channels if fault == 'nonfinite' else 0)
    monkeypatch.undo()
    np.testing.assert_array_equal(p.block(-.2, late=True), np.float32(-.2))
    assert meter.late_fades == int(during)


@pytest.mark.parametrize('bus', [0, 2])
def test_no_crossfade_into_or_out_of_direct_diagnostic(bus):
    p = Probe()
    p.block(.6)
    p.block(-.2, late=True)
    p.owner.diagnostic_original = OriginalAudio(
        np.ones((64, 2), np.float32), 44100, 44100, 'FLOAT', 0, 1, level=.4, bus=bus)
    y = p.block(.5, late=True)
    expected = np.zeros_like(y)
    expected[:, bus:bus+2] = .4
    np.testing.assert_array_equal(y, expected)
    assert p.owner.diagnostic_original.output_complete
    p.owner.diagnostic_original = None
    for _ in range(5):
        np.testing.assert_array_equal(p.block(0., late=True), 0.)


def test_layout_change_cancels_pending_fade_and_stale_channels():
    p = Probe()
    p.block(.6)
    p.block(.1, late=True)
    for p.channels in (2, 4):
        np.testing.assert_array_equal(p.block(0., late=True), 0.)


def test_missing_dac_timestamp_breaks_delta_chain():
    p = Probe()
    p.block(.1, timestamp=100.)
    p.block(.2, timestamp=None)
    p.block(.3, late=True, timestamp=100.5)
    event = p.owner.audio_telemetry.snapshot()['start_gap_history']['events'][-1]
    assert event['dac_extra_gap_ms'] is None
    assert event['dac_at_seconds'] == pytest.approx(.5)
