"""Frozen output SRC from 69578f4; independent PCM/CPU reference.
Keep this unchanged when editing the production converter.
"""
import math
import numpy as np

class ReferenceRateCallback:
    """Streaming band-limited conversion at the output device boundary.

    Engine callbacks still see their original sample clock, including cue
    routing and WAV recording. Rational phase and FIR history survive
    arbitrary hardware block sizes; no block-local stretching or drift.
    """
    def __init__(self, callback, source_rate, device_rate, channels):
        if not 0 < device_rate < source_rate:
            raise ValueError('expected a lower positive device rate')
        self.callback = callback
        self.channels = channels
        gcd = math.gcd(source_rate, device_rate)
        self.step = source_rate // gcd
        self.den = device_rate // gcd
        self.phase = 0
        self.taps = 96
        self.delay_seconds = (self.taps-1) / (2*source_rate)
        self.history = np.zeros((self.taps - 1, channels), np.float32)
        offsets = np.arange(self.taps) - (self.taps - 1)
        frac = np.arange(self.den)[:, None] / self.den
        cutoff = 0.90 * device_rate / source_rate
        distance = offsets[None, :] + (self.taps - 1) / 2 - frac
        # The window must follow the fractional phase with the sinc.
        # The previous fixed Hamming window created phase-periodic sidebands
        # (~-73 dB on 440/1000 Hz). A shifted Kaiser window measured below
        # -110 dB, with >100 dB attenuation of a 23 kHz input.
        radius = self.taps / 2
        window = np.i0(10 * np.sqrt(np.maximum(0, 1-(distance/radius)**2))) / np.i0(10)
        window[np.abs(distance) > radius] = 0
        kernel = cutoff * np.sinc(cutoff * distance) * window
        self.kernel = (kernel / kernel.sum(axis=1, keepdims=True)
                       ).astype(np.float32)
        self.offsets = np.arange(self.taps)

    def __call__(self, outdata, frames, time_info, status):
        if frames == 0:
            return
        positions = self.phase + np.arange(frames) * self.step
        end = self.phase + frames * self.step
        count, self.phase = divmod(end, self.den)
        block = np.empty((count, self.channels), np.float32)
        self.callback(block, count, time_info, status)
        data = np.concatenate((self.history, block), axis=0)
        indices = positions[:, None] // self.den + self.offsets
        weights = self.kernel[positions % self.den]
        outdata[:] = np.einsum('ntc,nt->nc', data[indices], weights)
        self.history = data[-(self.taps - 1):].copy()
