"""Frozen WSOLA reference from 9bb59ff for output and same-host CPU comparisons.

Keep this implementation unchanged when optimizing the production engine.
It contains no application, GUI, or device initialization.
"""
import numpy as np
import math
from scipy.signal import lfilter
RATE = 48000
# Geometry updated 2026-12-16 with the intentional KEY LOCK
# quality change (2048/512/512 -> 1024/256/256, see
# KEYLOCK_QUALITY_2026-12-16.md). The implementation below is
# otherwise the frozen reference; equivalence tests now prove
# the production stage matches this geometry exactly.
STRETCH_WINDOW = 1024
STRETCH_HOP = 256
STRETCH_TOL = 256

class ReferenceTimeStretcher:
    """Incremental WSOLA state for one deck (pass 33).

    `reset(position)` primes the stage at a source position; any
    discontinuity (seek / cue / hotcue jump, sync_align nudge,
    loop-state change of position, track load, key-lock toggle)
    is detected by the deck read comparing the live position
    against `expected` — the position the previous read left —
    and resets here, so no audio is ever smeared across a jump.
    """

    def __init__(self):
        self.win = np.hanning(STRETCH_WINDOW).astype(np.float64)
        self.expected = None
        self.reset(0.0)

    def reset(self, position):
        self.ana = float(position)   # nominal source start of the next window
        self.out = np.zeros((0, 2), dtype=np.float64)
        self.env = np.zeros(0, dtype=np.float64)
        self.head = 0                # frames of `out` already emitted
        self.synth = 0               # output index the next window lands on
        self.primed = False
        # `expected` is deliberately NOT set here: the deck read
        # owns it (it knows the position it last left behind).

    @staticmethod
    def _source(audio, start, count, loop):
        """`count` source frames from integer `start`, as float64.
        Loop-active reads wrap at the loop end exactly like the
        resample path's index mapping; non-loop reads past the
        track end (and before 0) come back as silence."""
        total = len(audio)
        idx = start + np.arange(count)
        if loop is not None:
            lo, hi = loop
            idx = np.where(idx >= hi, lo + (idx - lo) % (hi - lo), idx)
            return audio[np.clip(idx, 0, total - 1)].astype(np.float64)
        out = np.zeros((count, 2), dtype=np.float64)
        valid = (idx >= 0) & (idx < total)
        if np.any(valid):
            out[valid] = audio[idx[valid]]
        return out

    def _place_window(self, audio, rate, loop):
        W, HOP, TOL = STRETCH_WINDOW, STRETCH_HOP, STRETCH_TOL
        overlap = W - HOP
        nominal = self.ana
        chosen = int(round(nominal))
        if self.primed:
            # Similarity search: the candidate window whose head
            # best continues the already-synthesised overlap wins.
            # Correlation is normalised by candidate energy so a
            # loud passage cannot win on level alone.
            ref = np.zeros(overlap, dtype=np.float64)
            env = self.env[self.synth:self.synth + overlap]
            seg = self.out[self.synth:self.synth + overlap]
            ok = env > 1e-4
            if np.any(ok):
                ref[ok] = seg.mean(axis=1)[ok] / env[ok]
            if np.max(np.abs(ref)) > 1e-9:
                cand = self._source(audio, int(round(nominal)) - TOL,
                                    overlap + 2 * TOL, loop).mean(axis=1)
                scores = np.correlate(cand, ref, mode='valid')
                energy = np.sqrt(np.convolve(
                    cand * cand, np.ones(overlap), mode='valid'))
                scores = scores / (energy + 1e-9)
                chosen += int(np.argmax(scores)) - TOL
        src = self._source(audio, chosen, W, loop)
        end = self.synth + W
        if len(self.out) < end:
            pad = end - len(self.out)
            self.out = np.concatenate(
                [self.out, np.zeros((pad, 2), dtype=np.float64)])
            self.env = np.concatenate(
                [self.env, np.zeros(pad, dtype=np.float64)])
        self.out[self.synth:end] += src * self.win[:, None]
        self.env[self.synth:end] += self.win
        self.ana = nominal + HOP * rate
        self.synth += HOP
        self.primed = True

    def read(self, audio, rate, frames, loop):
        """`frames` pitch-preserved output frames. Source is
        consumed at `rate` source frames per output frame (the
        caller advances the deck position by frames * rate, the
        same accounting as the resample path)."""
        while self.synth < self.head + frames:
            self._place_window(audio, rate, loop)
        seg = self.out[self.head:self.head + frames]
        env = self.env[self.head:self.head + frames]
        out = np.zeros((frames, 2), dtype=np.float64)
        ok = env > 1e-4
        if np.any(ok):
            out[ok] = seg[ok] / env[ok, None]
        self.head += frames
        if self.head >= 16384:   # compact the consumed prefix
            self.out = self.out[self.head:].copy()
            self.env = self.env[self.head:].copy()
            self.synth -= self.head
            self.head = 0
        return out.astype(np.float32)


class ReferenceOnePole:
    """Stateful one-pole low-pass used for EQ crossovers / filter."""
    def __init__(self, cutoff):
        self.alpha = 1 - math.exp(-2 * math.pi * cutoff / RATE)
        self.state = np.zeros(2, dtype=np.float64)
    def run(self, x, alpha=None):
        if not len(x): return x.astype(np.float64)
        if alpha is None:
            a = self.alpha
            y, _ = lfilter([a], [1, -(1-a)], x, axis=0,
                           zi=((1-a)*self.state)[None, :])
            self.state = y[-1].copy()
            return y
        # Only parameter transitions require sample-wise coefficient changes.
        changed = np.flatnonzero(np.diff(alpha))
        prefix = int(changed[-1]+2) if len(changed) else 0
        y = np.empty_like(x, dtype=np.float64)
        state = self.state
        for i in range(prefix):
            state = state + alpha[i] * (x[i] - state)
            y[i] = state
        if prefix < len(x):
            a = float(alpha[-1])
            y[prefix:], _ = lfilter([a], [1, -(1-a)], x[prefix:], axis=0,
                                    zi=((1-a)*state)[None, :])
        self.state = y[-1].copy()
        return y
