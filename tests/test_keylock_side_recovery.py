"""Inverse polarity must not turn a key-locked read into an unaligned overlap."""
import json
import os
from pathlib import Path

import numpy as np
import pytest

from engine import RATE, SMOOTH_FRAMES, _TimeStretcher
from tools import measure_engine_stages as mes
from test_stereo_stretch_probe import MeanOnly, spectrum


def test_opposed_decks_keep_pitch_level_position_and_cue():
    rows = []
    t = np.arange(5 * RATE) / RATE
    x = .5 * np.sin(2 * np.pi * 440 * t)
    center = .002 * np.cos(2 * np.pi * 661 * t)
    for name, left, right in [('inverse', x, -x), ('uneven', x, -.98 * x),
                              ('quiet_mid', x + center, -x + center)]:
        audio = np.column_stack((left, right)).astype('float32')
        audio.flags.writeable = False
        for rate in (.92, .95, 1.05, 1.08):
            stage = dict(rate=rate, key_lock=True, cmds=[])
            e = mes.single_deck_engine(audio, stage, RATE)
            e.cue_decks = {0}
            output, cue = mes.render_blocks(e, 3 * RATE, 512, cue=True)
            assert np.isfinite(output).all()
            np.testing.assert_array_equal(output, cue)
            assert abs(e.decks[0]['position'] - (RATE + 3 * RATE * rate)) < 1e-5
            if name == 'inverse':
                np.testing.assert_array_equal(output[:, 0], -output[:, 1])
            channels = []
            for c in (0, 1):
                y = output[RATE // 2:, c]
                metrics = spectrum(y, 440)
                source = audio[RATE + RATE // 2:4 * RATE, c].astype(float)
                metrics['gain'] = float(np.sqrt(np.mean(y.astype(float)**2) / np.mean(source**2)))
                assert abs(metrics['error_hz']) <= .1, (name, rate, c, metrics)
                assert .98 <= metrics['gain'] <= 1.02, (name, rate, c, metrics)
                assert metrics['fitted_db'] <= -30, (name, rate, c, metrics)
                channels.append(metrics)
            rows.append(dict(signal=name, rate=rate, channels=channels))
    if os.environ.get('MIXABLE_CI_EVIDENCE'):
        target = Path('artifacts/cpu/side-recovery.json')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(dict(checkout=os.environ.get('GITHUB_SHA'), rows=rows),
                                     allow_nan=False, indent=1), encoding='utf-8')


@pytest.mark.parametrize('freq', [997, 1000, 1234.5])
def test_independent_channels_still_match_original_mean(freq):
    t = np.arange(2 * RATE) / RATE
    audio = (.5 * np.sin(2 * np.pi * t[:, None] * [440, freq])).astype('float32')
    old, new = MeanOnly(), _TimeStretcher()
    for speed in (.92, 1.05, .95, 1.08):
        np.testing.assert_array_equal(new.read(audio, speed, 18401, None),
                                      old.read(audio, speed, 18401, None))


def test_reset_loop_tiny_reads_and_side_to_mid_restore():
    noise = np.random.default_rng(19).uniform(-.25, .25, RATE).astype('float32')
    mono = np.column_stack((noise, noise))
    inverse = np.column_stack((-noise, noise))
    target, reference = _TimeStretcher(), MeanOnly()
    for start, loop in [(0, None), (1960, (200, 2000))]:
        target.reset(start)
        reference.reset(start)
        with np.errstate(divide='raise', invalid='raise'):
            np.testing.assert_array_equal(target.continuation(), np.zeros((SMOOTH_FRAMES, 2)))
        for n in (1, 7, 17, 256, 512, 17003):
            y = target.read(inverse, 1.08, n, loop)
            ref = reference.read(mono, 1.08, n, loop)
            np.testing.assert_array_equal(y[:, 0], -ref[:, 0])
            np.testing.assert_array_equal(y[:, 1], ref[:, 1])
    target.reset(0)
    ref = MeanOnly().read(mono, .95, 19000, None)
    np.testing.assert_array_equal(target.read(mono, .95, 19000, None), ref)
