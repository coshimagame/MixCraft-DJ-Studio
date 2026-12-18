"""Beep mitigation: late-callback fade-in + waveform paint stagger.

2026-12-17 real-machine report: a loud short beep after PR #29/#30.
Offline checks found no tone generation in the DSP chain (see
BEEP_2026-12-17.md); the remaining mechanism is a callback starting
a whole period late, where the driver repeats/drops a block and the
seam is heard as a click/beep. These tests pin the seam fade, its
counter, and that on-time blocks are bit-exact.
"""
import time
from types import SimpleNamespace

import numpy as np

from audio_diagnostics import AudioTelemetry, DeviceCallback


def _owner():
    return SimpleNamespace(audio_telemetry=AudioTelemetry())


def test_on_time_block_is_bit_exact_and_unfaded():
    owner = _owner()
    cb = DeviceCallback(lambda out, *a: out.fill(0.5), owner, 44100)
    out = np.zeros((512, 4), dtype=np.float32)
    cb(out, 512, None, None)
    assert np.all(out == np.float32(0.5))
    assert owner.audio_telemetry.late_fades == 0


def test_late_block_fades_in_and_counts():
    owner = _owner()
    cb = DeviceCallback(lambda out, *a: out.fill(0.5), owner, 44100)
    out = np.zeros((512, 4), dtype=np.float32)
    cb(out, 512, object(), None)
    # Force the next start to be more than one period late.
    meter = owner.audio_telemetry
    meter.previous_start -= 3 * 512 / 44100
    cb(out, 512, object(), None)
    assert meter.late_fades == 1
    assert out[0, 0] == 0.0
    fade = len(cb._late_ramp)
    assert np.all(np.diff(out[:fade, 0]) >= 0)
    assert np.all(out[fade:] == np.float32(0.5))
    snap = meter.snapshot()
    assert snap['late_callback_fades'] == 1


def test_slightly_late_block_is_not_faded():
    owner = _owner()
    cb = DeviceCallback(lambda out, *a: out.fill(0.5), owner, 44100)
    out = np.zeros((512, 4), dtype=np.float32)
    cb(out, 512, None, None)
    meter = owner.audio_telemetry
    meter.previous_start -= 0.5 * 512 / 44100
    cb(out, 512, object(), None)
    assert meter.late_fades == 0
    assert np.all(out == np.float32(0.5))
