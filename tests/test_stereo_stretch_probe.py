"""P0-2 F4. Isolated, non-shipping comparisons; no device or Qt required."""
import json
import os
from pathlib import Path
from unittest.mock import patch

import numpy as np
from scipy.optimize import minimize_scalar
from scipy.signal import correlate

import engine
from engine import RATE, STRETCH_WINDOW, STRETCH_HOP, _TimeStretcher
from tools import measure_engine_stages as mes


class MeanOnly(_TimeStretcher):
    """Keep the #20 control arm on its original, unconditional mono search."""
    @staticmethod
    def _use_side(mid, stereo):
        return False


class LinkedStereo(_TimeStretcher):
    """Experimental shared lag: sum L/R correlations without cross-terms."""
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
        if np.max(np.abs(ref)) > 1e-9:
            cand = self._source(audio, chosen - tol, n + 2 * tol, loop)
            scores = sum(correlate(cand[:, c], ref[:, c], mode='valid', method='fft')
                         for c in (0, 1))
            power = np.sum(cand * cand, axis=1)
            sums = np.r_[0., np.cumsum(power)]
            energy = np.sqrt(np.maximum(sums[n:] - sums[:-n], 0))
            normalized = scores / (energy + 1e-9)
            best = normalized.max()
            if np.count_nonzero(normalized >= best - 1e-10 * max(1., abs(best))) > 1:
                direct = sum(np.correlate(cand[:, c], ref[:, c], 'valid') for c in (0, 1))
                normalized = direct / (np.sqrt(np.convolve(power, np.ones(n), 'valid')) + 1e-9)
            chosen += int(normalized.argmax()) - tol
        src = self._source(audio, chosen, STRETCH_WINDOW, loop)
        self.out[base:base + STRETCH_WINDOW] += src * self.win[:, None]
        self.env[base:base + STRETCH_WINDOW] += self.win
        self.ana += STRETCH_HOP * rate
        self.synth += STRETCH_HOP


def spectrum(samples, nominal):
    x = np.asarray(samples, dtype=np.float64)
    windowed = (x - x.mean()) * np.hanning(len(x))
    bins = np.abs(np.fft.rfft(windowed))
    peak = int(bins.argmax())
    width = RATE / len(x)
    # Estimate the actual fundamental instead of treating pitch drift as noise.
    time = (2 * np.pi / RATE) * np.arange(len(x))
    def objective(hz):
        return -np.hypot(np.sum(windowed * np.cos(time * hz)),
                         np.sum(windowed * np.sin(time * hz)))
    fit = minimize_scalar(objective, bounds=((peak - 1) * width, (peak + 1) * width),
                          method='bounded', options={'xatol': 1e-7})
    assert fit.success and peak > 3 and bins[peak] > 0
    main = bins[peak]
    bins[peak - 3:peak + 4] = 0
    spur = int(bins.argmax())
    return dict(nominal_hz=nominal, error_hz=float(fit.x - nominal),
                fixed_db=mes.thd_n_db(x, nominal), fitted_db=mes.thd_n_db(x, fit.x),
                spur_hz=spur * width, spur_dbc=float(20 * np.log10(max(bins[spur] / main, 1e-15))),
                gain=float(np.sqrt(8 * np.mean(x * x))))


def test_residual_separates_detuning_from_unwanted_components():
    t = np.arange(int(2.5 * RATE)) / RATE
    sine = 0.5 * np.sin(2 * np.pi * 440.17 * t)
    clean = spectrum(sine, 440)
    assert abs(clean['error_hz'] - .17) < .001
    assert clean['fixed_db'] > -10 and clean['fitted_db'] < -80
    mixed = spectrum(sine + .005 * np.sin(2 * np.pi * 637.2 * t), 440)
    assert abs(mixed['fitted_db'] + 40) < .05
    assert abs(mixed['spur_hz'] - 637.2) < .01


def test_linked_stereo_comparison():
    rows = []
    t = np.arange(5 * RATE) / RATE
    left = .5 * np.sin(2 * np.pi * 440 * t)
    fixture = [('same', 440, left), ('opposite', 440, -left),
               ('independent', 1000, .5 * np.sin(2 * np.pi * 1000 * t)),
               ('off_period', 997, .5 * np.sin(2 * np.pi * 997 * t))]
    for name, freq, right in fixture:
        audio = np.column_stack((left, right)).astype('float32')
        audio.flags.writeable = False
        for rate in (.92, .95, 1.05, 1.08):
            stage = dict(rate=rate, key_lock=True, cmds=[])
            for mode, reader in [('mean', MeanOnly), ('stereo', LinkedStereo)]:
                for tol in (512, 1200):
                    with patch.object(engine, '_TimeStretcher', reader), \
                            patch.object(engine, 'STRETCH_TOL', tol):
                        deck = mes.single_deck_engine(audio, stage, RATE)
                        output, _ = mes.render_blocks(deck, 3 * RATE, 512)
                    assert abs(deck.decks[0]['position'] - (RATE + 3 * RATE * rate)) < 1e-5
                    assert np.isfinite(output).all() and np.max(np.abs(output)) <= .5001
                    if name in ('same', 'opposite'):
                        sign = 1 if name == 'same' else -1
                        np.testing.assert_array_equal(output[:, 0], sign * output[:, 1])
                    channels = [spectrum(output[RATE // 2:, c], f) for c, f in enumerate((440, freq))]
                    assert all(ch['gain'] > .1 for ch in channels)
                    rows.append(dict(signal=name, rate=rate, mode=mode, tol=tol, channels=channels))
    assert len(rows) == 64
    if os.environ.get('MIXABLE_CI_EVIDENCE'):
        path = Path('artifacts/cpu/stereo-stretch.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        report = dict(checkout=os.environ.get('GITHUB_SHA'), rate_hz=RATE, rows=rows)
        path.write_text(json.dumps(report, allow_nan=False, indent=1), encoding='utf-8')
