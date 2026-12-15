"""Offline-only stress fixtures for P0-2 F4. No shipping algorithm choices."""
import json
import os
import time
from pathlib import Path
from unittest.mock import patch

import numpy as np
from scipy.signal import correlate

import engine
from engine import RATE, STRETCH_HOP, STRETCH_WINDOW, _TimeStretcher
from test_stereo_stretch_probe import LinkedStereo, spectrum
from tools import measure_engine_stages as mes


class Balanced(_TimeStretcher):
    """One common lag, but quieter channels have an equal vote, not equal gain."""
    def _place_window(self, audio, rate, loop):
        if not self.primed:
            return super()._place_window(audio, rate, loop)
        n = STRETCH_WINDOW - STRETCH_HOP
        tol = engine.STRETCH_TOL
        chosen = int(round(self.ana))
        base = self.synth
        env = self.env[base:base + n, None]
        segment = self.out[base:base + n]
        ref = np.divide(segment, env, out=np.zeros_like(segment), where=env > 1e-4)
        cand = self._source(audio, chosen - tol, n + 2 * tol, loop)
        scores = np.zeros(2 * tol + 1)
        for c in (0, 1):
            reference = ref[:, c]
            norm = np.sqrt(np.sum(reference * reference))
            if norm <= 1e-9:
                continue
            x = cand[:, c]
            sums = np.r_[0., np.cumsum(x * x)]
            energy = np.sqrt(np.maximum(sums[n:] - sums[:-n], 0))
            dot = correlate(x, reference, mode='valid', method='fft')
            scores += np.divide(dot, norm * energy, out=np.zeros_like(dot), where=energy > 1e-9)
        if scores.max() > 1e-9:
            chosen += int(scores.argmax()) - tol
        src = self._source(audio, chosen, STRETCH_WINDOW, loop)
        self.out[base:base + STRETCH_WINDOW] += src * self.win[:, None]
        self.env[base:base + STRETCH_WINDOW] += self.win
        self.ana += STRETCH_HOP * rate
        self.synth += STRETCH_HOP


MODES = [('current', _TimeStretcher, 512), ('joint', LinkedStereo, 1200),
         ('balanced512', Balanced, 512), ('balanced1200', Balanced, 1200)]
RATES = (.92, .95, 1.05, 1.08)
LENGTH = 3 * RATE


def render(audio, rate, mode):
    name, reader, tol = mode
    stage = dict(rate=rate, key_lock=True, cmds=[])
    blocks, durations = [], []
    with patch.object(engine, '_TimeStretcher', reader), patch.object(engine, 'STRETCH_TOL', tol):
        deck = mes.single_deck_engine(audio, stage, RATE)
        for i in range(0, LENGTH, 512):
            size = min(512, LENGTH - i)
            start = time.perf_counter_ns()
            block = deck.render(size)
            elapsed = (time.perf_counter_ns() - start) / 1e6
            if i >= 16 * 512 and size == 512:
                durations.append(elapsed)
            blocks.append(block)
    out = np.concatenate(blocks)
    assert np.isfinite(out).all() and out.shape == (LENGTH, 2)
    assert abs(deck.decks[0]['position'] - (RATE + LENGTH * rate)) < 1e-5
    return out, dict(p99_ms=float(np.percentile(durations, 99)), max_ms=max(durations),
                     over_budget=sum(x > 512000 / RATE for x in durations), blocks=len(durations))


def hits():
    t = np.arange(5 * RATE) / RATE
    audio = .025 * np.sin(2 * np.pi * t[:, None] * [173, 257])
    offsets = np.arange(16) * 7200 + 9600
    pulse = .72 * np.exp(-np.arange(160) / 28) * np.cos(np.arange(160) * .13)
    for i in offsets:
        audio[RATE + i:RATE + i + len(pulse)] += pulse[:, None]
    return audio.astype('float32'), offsets


def match_hits(audio, expected):
    peak = np.max(np.abs(audio), axis=1)
    idx = np.flatnonzero(peak > .20)
    groups = np.split(idx, np.flatnonzero(np.diff(idx) > 200) + 1)
    centers = np.array([g[peak[g].argmax()] for g in groups if g.size])
    errors = []
    for target in expected:
        nearby = np.abs(centers - target)
        if nearby.size and nearby.min() <= .06 * RATE:
            errors.append(float(nearby.min()))
    return dict(missing=len(expected) - len(errors), extra=len(centers) - len(errors),
                worst_ms=max(errors) * 1000 / RATE if errors else None)


def test_transient_counter_distinguishes_drops_and_duplicates():
    source, offsets = hits()
    out = source[RATE:RATE + LENGTH].copy()
    assert match_hits(out, offsets) == dict(missing=0, extra=0, worst_ms=0.)
    out[offsets[5]:offsets[5] + 160] = 0
    out[offsets[7] + 1000] = .7
    assert match_hits(out, offsets) == dict(missing=1, extra=1, worst_ms=0.)


def test_stereo_challenge():
    t = np.arange(5 * RATE) / RATE
    rows, blows = [], []
    for f1, f2, a1, a2 in [(440, 661, .5, .5), (330, 554, .5, .5),
                           (440, 1234.5, .5, .5), (440, 997, .5, .5),
                           (440, 997, .5, .1), (997, 440, .1, .5)]:
        source = np.sin(2 * np.pi * t[:, None] * [f1, f2]) * [a1, a2]
        audio = source.astype('float32')
        audio.flags.writeable = False
        for rate in RATES:
            for mode in MODES:
                out, _ = render(audio, rate, mode)
                channels = []
                for c, hz in enumerate((f1, f2)):
                    x = out[RATE // 2:, c].astype('float64')
                    info = spectrum(x, hz)
                    # The #20 gain assumes a 0.5-amplitude reference. Use
                    # the actual input RMS here, including the quieter side.
                    original = source[RATE + RATE // 2:RATE + LENGTH, c]
                    info['gain'] = float(np.sqrt(np.mean(x*x) / np.mean(original*original)))
                    channels.append(info)
                rows.append(dict(pair=[f1, f2], levels=[a1, a2], rate=rate,
                                 mode=mode[0], channels=channels))
    source, offsets = hits()
    for i, rate in enumerate(RATES):
        for mode in (MODES if i % 2 == 0 else reversed(MODES)):
            out, timing = render(source, rate, mode)
            blows.append(dict(rate=rate, mode=mode[0], timing=timing,
                              **match_hits(out, offsets / rate)))
    assert len(rows) == 96 and len(blows) == 16
    if os.environ.get('MIXABLE_CI_EVIDENCE'):
        path = Path('artifacts/cpu/stereo-challenge.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        report = dict(checkout=os.environ.get('GITHUB_SHA'), rows=rows, hits=blows)
        path.write_text(json.dumps(report, allow_nan=False, indent=1), encoding='utf-8')
