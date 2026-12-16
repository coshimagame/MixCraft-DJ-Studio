"""KEY LOCK quality geometry + start fade (2026-12-16).

Criteria and measurements: KEYLOCK_QUALITY_2026-12-16.md. The
user isolated wobble / momentary-filter character to the WSOLA
stage inside the deadline; the 1024/256/256 geometry must keep
the AM-sideband and transient-concentration gains, and playback
start must not step from silence to full waveform amplitude.
"""
import numpy as np

import engine
from engine import Engine, RATE, Track, _TimeStretcher

SR = RATE
_t = np.arange(SR * 8) / SR
_freqs = [110, 220, 331, 440, 554, 880, 1320, 2210]
_amps = [.25, .18, .1, .12, .07, .06, .04, .02]
_chord = sum(a * np.sin(2 * np.pi * f * _t + i)
             for i, (f, a) in enumerate(zip(_freqs, _amps)))
_rng = np.random.default_rng(1)
_music = (_chord * (0.8 + 0.2 * np.sin(2 * np.pi * 0.5 * _t))
          + (np.sin(2 * np.pi * 2 * _t) > 0) * 0.1 * np.sin(2 * np.pi * 55 * _t)
          + _rng.standard_normal(len(_t)) * 0.02)
MUSIC = np.stack([_music, _music * 0.95], 1).astype(np.float32)


def _am_ratio(rate):
    st = _TimeStretcher()
    st.reset(SR)
    m = np.concatenate([st.read(MUSIC, rate, 512, None)
                        for _ in range(200)])[:, 0]
    env = np.sqrt(np.convolve(m * m, np.ones(240) / 240, mode='same'))
    env = env[4800:] - env[4800:].mean()
    spec = np.abs(np.fft.rfft(env * np.hanning(len(env)))) ** 2
    fr = np.fft.rfftfreq(len(env), 1 / SR)
    return spec[(fr > 5) & (fr < 60)].sum() / spec[fr < 200].sum()


def test_am_sideband_ratio_keeps_quality_gain():
    # Old 2048/512/512 geometry measured mean 0.145 over these
    # rates; the adopted geometry measured 0.123.
    ratios = [_am_ratio(rate) for rate in (0.92, 0.95, 1.05, 1.08)]
    assert np.mean(ratios) < 0.135, ratios


def test_transient_concentration():
    y = np.zeros(SR * 8)
    for s in np.arange(0.25, 8, 0.5):
        i = int(s * SR)
        n = 3000
        y[i:i + n] += (0.8 * np.exp(-np.arange(n) / 400)
                       * np.sin(2 * np.pi * 150 * np.arange(n) / SR))
    audio = np.stack([y, y], 1).astype(np.float32)
    st = _TimeStretcher()
    st.reset(SR)
    out = np.concatenate([st.read(audio, 1.08, 512, None)
                          for _ in range(300)])[:, 0]
    fracs = []
    for s in np.arange(1.25, 4, 0.5):
        c = int((s - 1) / 1.08 * SR)
        e = out[c - 1920:c + 1920] ** 2
        fracs.append(e[1680:2160].sum() / e.sum())
    # Old geometry measured 0.48; adopted measured 0.55.
    assert np.mean(fracs) > 0.52, fracs


def test_play_start_fades_in_instead_of_stepping():
    eng = Engine()
    eng.auto_sync = False
    eng.cross = eng._cur['cross'] = 0.0
    audio = np.full((SR * 2, 2), 0.8, np.float32)
    eng.command('load', 0, Track('dc', audio, np.zeros(1), 120, 1))
    eng.command('seek', 0, RATE)  # mid-track start
    eng.command('play', 0, True)
    out = eng.render(512)
    assert out[0, 0] == 0.0
    assert np.abs(np.diff(out[:240, 0])).max() < 0.01
    assert out[240, 0] == np.float32(0.8)
    # The track audio itself was not scaled in place.
    assert np.all(audio == 0.8)
