"""P0-2 offline stage-by-stage noise / overrun measurement for MixAble.

Independent measurement harness (not a fix): renders known signals through
engine.Engine stages in order -- raw unity, EQ extremes, FILTER positions,
KEY LOCK (WSOLA) vs key-lock-off resample at several rates, SYNC
(tempo + phase), two decks + crossfader -- and reports, per stage/signal
where meaningful:

- PCM diff vs the raw-unity reference (raw itself vs the source slice:
  bit-exactness), FFT peak-frequency error, sine-fit THD+N, DC offset
- block-boundary behaviour: the same render in 256-frame blocks,
  512-frame blocks and one long block, compared sample for sample;
  max sample-to-sample jump at block boundaries vs the interior
- NaN/Inf count, |x|>1 count, soft-limiter engagement (|out|>0.90 can
  only happen through the limiter knee), overload-counter delta
- output-length / position accounting and impulse-train position tracking
  (sample drop/dup evidence)
- L/R crosstalk (L-only and R-only signals through every stage)
- MASTER/CUE separation matrix (cue_decks x channel fader x crossfader
  x master), checked against the analytic pre-fader expectation
- per-block processing time at 256/512 frames (mean/p99/max over
  >=2000 blocks after warmup) as % of the 48 kHz block deadline

Hard scope limits, by design:
- engine-only imports (numpy/scipy via engine); no Qt, no real
  audio/MIDI backend is imported or touched, no device is opened.
- Timing numbers are measured on whatever host runs this script
  (recorded in the JSON: platform, CPU model if readable, nproc).
  They are NOT the user's PC, include no GUI/GIL contention, no
  driver, no OS audio scheduling, and cannot certify a real-time
  deadline or explain the kernel incident.
- Nothing here fixes engine code; anomalies are reported as findings
  with the numbers that evidence them.

Usage:
    python tools/measure_engine_stages.py [--out results.json] [--quick]

--quick shortens renders and timing blocks for a smoke run; the
default run is the measurement of record.
"""
import argparse
import gc
import json
import math
import os
import platform
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np

from engine import Engine, RATE, Track

# ---------------------------------------------------------------- signals

SIGNAL_SECONDS = 10.0
SWEEP_SECONDS = 4.5


def make_signals(seconds=SIGNAL_SECONDS):
    """Known stereo float32 signals, all <=0.99 peak except as noted.

    Sine amplitudes are 0.5 (below the 0.90 soft-limiter knee) so the
    raw path has a chance to be bit-exact; near_full_scale (0.99) and
    tiny (1e-5) probe the knee and the float32 floor separately.
    """
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    sig = {}

    def stereo(left, right=None):
        if right is None:
            right = left
        return np.ascontiguousarray(
            np.column_stack([left, right]), dtype=np.float32)

    sig['silence'] = stereo(np.zeros(n))
    sig['sine440'] = stereo(0.5 * np.sin(2 * np.pi * 440 * t))
    sig['sine1000'] = stereo(0.5 * np.sin(2 * np.pi * 1000 * t))
    # Log sweep 20 Hz -> 20 kHz over SWEEP_SECONDS, so the measured
    # window (start 1 s, render 3 s) covers ~93 Hz to ~9.3 kHz.
    f0, f1 = 20.0, 20000.0
    phase = 2 * np.pi * f0 * SWEEP_SECONDS / math.log(f1 / f0) * (
        (f1 / f0) ** (t / SWEEP_SECONDS) - 1.0)
    sig['sweep'] = stereo(0.5 * np.sin(phase))
    imp = np.zeros((n, 2), dtype=np.float32)
    imp[::4800] = 0.8          # impulse every 100 ms, both channels
    sig['impulse'] = np.ascontiguousarray(imp)
    sig['lr_independent'] = stereo(0.5 * np.sin(2 * np.pi * 440 * t),
                                   0.5 * np.sin(2 * np.pi * 1000 * t))
    rng = np.random.default_rng(20261212)
    sig['noise'] = stereo(0.3 * rng.standard_normal(n),
                          0.3 * rng.standard_normal(n))
    sig['near_full_scale'] = stereo(0.99 * np.sin(2 * np.pi * 440 * t))
    sig['tiny'] = stereo(1e-5 * np.sin(2 * np.pi * 440 * t))
    sig['left_only'] = stereo(0.5 * np.sin(2 * np.pi * 440 * t),
                              np.zeros(n))
    sig['right_only'] = stereo(np.zeros(n),
                               0.5 * np.sin(2 * np.pi * 440 * t))
    return sig


# Nominal sine frequency per signal/channel, for peak/THD expectations.
SINE_FREQ = {
    'sine440': (440.0, 440.0),
    'sine1000': (1000.0, 1000.0),
    'lr_independent': (440.0, 1000.0),
    'near_full_scale': (440.0, 440.0),
    'tiny': (440.0, 440.0),
    'left_only': (440.0, None),
    'right_only': (None, 440.0),
}

# ---------------------------------------------------------------- stages

# Each stage: deck-0 commands applied before play, plus rate/key_lock.
# EQ commands take UI values 0..1 (0.5 neutral, engine stores x2).
STAGES = [
    dict(name='raw_keylock_on', rate=1.0, key_lock=True, cmds=[]),
    dict(name='raw_keylock_off', rate=1.0, key_lock=False, cmds=[]),
    dict(name='eq_low_kill', rate=1.0, key_lock=True,
         cmds=[('eq_low', 0.0)]),
    dict(name='eq_low_max', rate=1.0, key_lock=True,
         cmds=[('eq_low', 1.0)]),
    dict(name='eq_mid_kill', rate=1.0, key_lock=True,
         cmds=[('eq_mid', 0.0)]),
    dict(name='eq_mid_max', rate=1.0, key_lock=True,
         cmds=[('eq_mid', 1.0)]),
    dict(name='eq_high_kill', rate=1.0, key_lock=True,
         cmds=[('eq_high', 0.0)]),
    dict(name='eq_high_max', rate=1.0, key_lock=True,
         cmds=[('eq_high', 1.0)]),
    dict(name='eq_all_kill', rate=1.0, key_lock=True,
         cmds=[('eq_low', 0.0), ('eq_mid', 0.0), ('eq_high', 0.0)]),
    dict(name='eq_all_max', rate=1.0, key_lock=True,
         cmds=[('eq_low', 1.0), ('eq_mid', 1.0), ('eq_high', 1.0)]),
    dict(name='filter_0.00', rate=1.0, key_lock=True,
         cmds=[('filter', 0.0)]),
    dict(name='filter_0.25', rate=1.0, key_lock=True,
         cmds=[('filter', 0.25)]),
    dict(name='filter_0.375', rate=1.0, key_lock=True,
         cmds=[('filter', 0.375)]),
    dict(name='filter_0.45', rate=1.0, key_lock=True,
         cmds=[('filter', 0.45)]),
    dict(name='filter_0.55', rate=1.0, key_lock=True,
         cmds=[('filter', 0.55)]),
    dict(name='filter_0.625', rate=1.0, key_lock=True,
         cmds=[('filter', 0.625)]),
    dict(name='filter_0.75', rate=1.0, key_lock=True,
         cmds=[('filter', 0.75)]),
    dict(name='filter_1.00', rate=1.0, key_lock=True,
         cmds=[('filter', 1.0)]),
]
for _r in (0.92, 0.95, 1.05, 1.08):
    STAGES.append(dict(name=f'keylock_{_r}', rate=_r, key_lock=True,
                       cmds=[]))
    STAGES.append(dict(name=f'resample_{_r}', rate=_r, key_lock=False,
                       cmds=[]))


def make_track(audio, bpm=120.0, beat_offset=0, beat_confidence=1.0):
    return Track('measure', audio, np.zeros(1, dtype=np.float32), bpm, 1.0,
                 beat_offset=beat_offset, beat_confidence=beat_confidence)


def render_blocks(engine, frames, block, cue=None):
    """Render `frames` in `block`-sized calls; returns (master, cue)."""
    outs, cues = [], []
    left = frames
    while left > 0:
        n = min(block, left)
        c = np.zeros((n, 2), dtype=np.float32) if cue else None
        outs.append(engine.render(n, c))
        if cue:
            cues.append(c)
        left -= n
    master = np.concatenate(outs) if outs else np.zeros((0, 2), np.float32)
    cue_out = (np.concatenate(cues) if cues
               else np.zeros((0, 2), np.float32))
    return master, cue_out


def single_deck_engine(audio, stage, start):
    """Deck 0 only, crossfader hard left (gain exactly 1), master 1,
    channel volume/gain 1: the raw path is then source -> soft limiter
    and nothing else, so bit-exactness is a meaningful question."""
    e = Engine()
    e.auto_sync = False
    e.cross = e._cur['cross'] = 0.0
    e.command('load', 0, make_track(audio))
    e.command('key_lock', 0, stage['key_lock'])
    e.command('tempo', 0, stage['rate'])
    for action, value in stage['cmds']:
        e.command(action, 0, value)
    if start:
        e.command('seek', 0, start)
    e.command('play', 0, True)
    # Raw-stage measurements exclude the 5 ms mid-track start
    # fade (2026-12-16); they measure the steady path.
    e.apply_pending()
    e.decks[0]['_start_fade'] = 0
    return e


# ---------------------------------------------------------------- metrics

def peak_freq(x):
    """Parabolic-interpolated FFT peak of a mono float array."""
    x = np.asarray(x, dtype=np.float64)
    x = x - x.mean()
    if not np.any(x):
        return None
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    k = int(np.argmax(spec[5:])) + 5
    if k >= len(spec) - 1:
        return float(k * RATE / len(x))
    a, b, c = spec[k - 1], spec[k], spec[k + 1]
    denom = a - 2 * b + c
    delta = 0.5 * (a - c) / denom if denom != 0 else 0.0
    return float((k + delta) * RATE / len(x))


def thd_n_db(x, freq):
    """Sine-fit THD+N (dB) at a known frequency, DC fitted separately."""
    x = np.asarray(x, dtype=np.float64)
    t = np.arange(len(x)) / RATE
    basis = np.column_stack([np.sin(2 * np.pi * freq * t),
                             np.cos(2 * np.pi * freq * t),
                             np.ones(len(x))])
    fit = basis @ np.linalg.lstsq(basis, x, rcond=None)[0]
    resid = np.mean((x - fit) ** 2)
    power = np.mean(fit ** 2)
    if power <= 0:
        return None
    return float(10 * np.log10((resid + 1e-30) / power))


def boundary_stats(y, block):
    """Max |sample jump| at block boundaries vs the interior."""
    if len(y) < 3:
        return dict(boundary_jump_max=0.0, interior_jump_max=0.0)
    jumps = np.max(np.abs(np.diff(y.astype(np.float64), axis=0)), axis=1)
    idx = np.arange(block - 1, len(jumps), block)
    interior = np.ones(len(jumps), dtype=bool)
    interior[idx] = False
    return dict(
        boundary_jump_max=float(jumps[idx].max()) if len(idx) else 0.0,
        interior_jump_max=float(jumps[interior].max())
        if interior.any() else 0.0,
        interior_jump_p999=float(np.percentile(jumps[interior], 99.9))
        if interior.any() else 0.0)


def basic_stats(y, steady_from):
    ys = y[steady_from:]
    return dict(
        frames=int(len(y)),
        nan_inf_count=int(np.count_nonzero(~np.isfinite(y))),
        clip_count=int(np.count_nonzero(np.abs(y) > 1.0)),
        soft_limit_count=int(np.count_nonzero(np.abs(y) > 0.90)),
        peak=float(np.max(np.abs(y))) if len(y) else 0.0,
        rms_steady=float(np.sqrt(np.mean(ys.astype(np.float64) ** 2)))
        if len(ys) else 0.0,
        dc_steady=[float(np.mean(ys[:, c])) for c in range(2)]
        if len(ys) else [0.0, 0.0],
        channel_rms_steady=[float(np.sqrt(np.mean(
            ys[:, c].astype(np.float64) ** 2))) for c in range(2)]
        if len(ys) else [0.0, 0.0],
        # Head behaviour: a stage that mutes its first samples then
        # steps to full level clicks on every reset (seek/cue/start).
        first_nonzero_index=(int(np.flatnonzero(
            np.any(y != 0, axis=1))[0])
            if len(y) and np.any(y != 0) else None),
        head_jump=(float(np.max(np.abs(
            y[int(np.flatnonzero(np.any(y != 0, axis=1))[0])].astype(
                np.float64)
            - (y[int(np.flatnonzero(np.any(y != 0, axis=1))[0]) - 1]
               .astype(np.float64)
               if np.flatnonzero(np.any(y != 0, axis=1))[0] > 0
               else 0.0))))
            if len(y) and np.any(y != 0) else 0.0),
        steady_jump_max=(float(np.max(np.abs(np.diff(
            ys.astype(np.float64), axis=0)))) if len(ys) > 1 else 0.0),
    )


def impulse_clusters(y, threshold=0.2):
    idx = np.flatnonzero(np.abs(y[:, 0]) > threshold)
    clusters = []
    for i in idx:
        if not clusters or i - clusters[-1][-1] > 200:
            clusters.append([int(i)])
        else:
            clusters[-1].append(int(i))
    return [int(np.mean(c)) for c in clusters]


def measure_stage_signal(audio, signal_name, stage, frames, start,
                         reference=None):
    """One stage x signal cell: renders at 512 / 256 / one long block."""
    renders = {}
    positions = {}
    overloads = {}
    for label, block in (('512', 512), ('256', 256), ('long', frames)):
        e = single_deck_engine(audio, stage, start)
        y, _ = render_blocks(e, frames, block)
        renders[label] = y
        positions[label] = float(e.decks[0]['position'])
        overloads[label] = int(e.overloads)
    y = renders['512']
    steady = RATE // 2
    row = dict(stage=stage['name'], signal=signal_name, rate=stage['rate'],
               key_lock=stage['key_lock'])
    row.update(basic_stats(y, steady))
    row['overload_blocks'] = overloads['512']
    row['boundary'] = boundary_stats(y, 512)
    row['block256_vs_512_maxdiff'] = float(
        np.max(np.abs(renders['256'] - y))) if len(y) else 0.0
    row['long_vs_512_maxdiff'] = float(
        np.max(np.abs(renders['long'] - y))) if len(y) else 0.0
    # Position accounting: consumed source frames vs frames*rate.
    row['position_advanced'] = positions['512'] - start
    row['position_expected'] = frames * stage['rate']
    row['position_error_frames'] = (row['position_advanced']
                                    - row['position_expected'])
    # Diff vs the raw-unity render of the same signal (or, for raw
    # itself, vs the exact source slice).
    if reference is not None:
        d = y.astype(np.float64) - reference.astype(np.float64)
        row['diff_vs_raw_max'] = float(np.max(np.abs(d))) if len(d) else 0.0
        row['diff_vs_raw_rms'] = float(np.sqrt(np.mean(d ** 2))) \
            if len(d) else 0.0
    # Sine expectations: key lock holds pitch, resample scales it.
    freqs = SINE_FREQ.get(signal_name)
    if freqs:
        row['channels'] = []
        for c in range(2):
            f = freqs[c]
            if f is None:
                # Silent channel: crosstalk energy.
                row['channels'].append(dict(
                    expected_hz=None,
                    crosstalk_rms=row['channel_rms_steady'][c]))
                continue
            expected = f if stage['key_lock'] else f * stage['rate']
            seg = y[steady:, c]
            pf = peak_freq(seg)
            row['channels'].append(dict(
                expected_hz=expected,
                peak_hz=pf,
                peak_error_hz=(pf - expected) if pf is not None else None,
                peak_error_pct=(100.0 * (pf - expected) / expected)
                if pf is not None else None,
                thd_n_db=thd_n_db(seg, expected),
                gain_steady=(row['channel_rms_steady'][c]
                             / (float(np.sqrt(np.mean(
                                 audio[start + steady:start + frames, c]
                                 .astype(np.float64) ** 2))) + 1e-30)),
            ))
    if signal_name == 'impulse':
        centers = impulse_clusters(y)
        spacings = np.diff(centers) if len(centers) > 1 else []
        row['impulse'] = dict(
            clusters=len(centers),
            first_center=centers[0] if centers else None,
            expected_spacing=4800.0 / stage['rate'],
            spacing_mean=float(np.mean(spacings)) if len(spacings) else None,
            spacing_min=float(np.min(spacings)) if len(spacings) else None,
            spacing_max=float(np.max(spacings)) if len(spacings) else None,
            # Offset of each detected centre from the nearest ideal
            # grid point k*4800/rate (first impulse sits at source
            # `start`, itself a multiple of 4800, so grid origin 0).
            grid_offset_max_abs=float(np.max(np.abs(
                np.array(centers)
                - np.round(np.array(centers)
                           / (4800.0 / stage['rate']))
                * (4800.0 / stage['rate'])))) if centers else None)
    if signal_name == 'sweep':
        # Peak frequency in 16 steady segments vs the log-sweep law.
        # A chirp segment's spectrum is broad; the expectation is the
        # geometric mean of the segment's start/end frequencies
        # (source time = start + output_time * rate; pitch held under
        # key lock, scaled under resample), so ratios near 1.0 are
        # the pass condition, not exact equality.
        seg_peaks = []
        for i in range(16):
            a = steady + i * (frames - steady) // 16
            b = steady + (i + 1) * (frames - steady) // 16
            def sweep_freq(out_frame):
                src_t = (start + out_frame * stage['rate']) / RATE
                f = 20.0 * (1000.0 ** (src_t / SWEEP_SECONDS))
                return f if stage['key_lock'] else f * stage['rate']
            expected = math.sqrt(sweep_freq(a) * sweep_freq(b))
            pf = peak_freq(y[a:b, 0])
            seg_peaks.append(dict(segment=i, expected_hz=float(expected),
                                  peak_hz=pf,
                                  ratio=(pf / expected) if pf else None))
        row['sweep_segments'] = seg_peaks
    return row


# ---------------------------------------------------------------- sync

def phase_error_frames(engine, slave=1, master=0):
    ds, dm = engine.decks[slave], engine.decks[master]
    gs, gm = ds['track'].grid(), dm['track'].grid()
    ph_s = ((ds['position'] - ds['track'].beat_offset)
            / gs.beat_frames) % 1.0
    ph_m = ((dm['position'] - dm['track'].beat_offset)
            / gm.beat_frames) % 1.0
    err = (ph_m - ph_s) % 1.0
    if err > 0.5:
        err -= 1.0
    return err * gs.beat_frames


def measure_sync(signals, frames=RATE * 2):
    """SYNC engage (tempo+phase), phase-lock corrections, fallbacks."""
    out = {}
    sine = signals['sine440']
    # Engage while both play, trusted grids (120 vs 124 BPM, offset).
    e = Engine()
    e.auto_sync = False
    e.command('load', 0, make_track(sine, 120.0, 0, 0.9))
    e.command('load', 1, make_track(sine, 124.0, 9000, 0.9))
    e.command('seek', 0, 200000)
    e.command('play', 0, True)
    e.command('seek', 1, 100000)
    e.command('play', 1, True)
    y1, _ = render_blocks(e, RATE, 512)
    err_before = phase_error_frames(e)
    pos_before = float(e.decks[1]['position'])
    e.command('sync', 1, True)
    e.apply_pending()
    shift = float(e.decks[1]['position']) - pos_before
    err_after = phase_error_frames(e)
    y2, _ = render_blocks(e, frames, 512)
    y = np.concatenate([y1, y2])
    jumps = np.abs(np.diff(y[:, 0].astype(np.float64)))
    out['engage'] = dict(
        sync_mode=e.decks[1]['sync_mode'],
        slave_rate=float(e.decks[1]['rate']),
        expected_rate=120.0 / 124.0,
        phase_error_before_frames=float(err_before),
        position_shift_frames=float(shift),
        phase_error_after_frames=float(err_after),
        phase_error_after_ms=float(err_after / RATE * 1000),
        engage_boundary_jump=float(jumps[RATE - 1]),
        interior_jump_max=float(np.max(np.delete(jumps, RATE - 1))),
        nan_inf_count=int(np.count_nonzero(~np.isfinite(y))),
        slave_peak_hz=None,  # mix of both decks; pitch checked below
    )
    # Slave pitch alone under sync rate + key lock (crossfader to B).
    e.cross = e._cur['cross'] = 1.0
    y3, _ = render_blocks(e, RATE * 2, 512)
    out['engage']['slave_peak_hz'] = peak_freq(y3[RATE // 2:, 0])
    out['engage']['slave_thd_n_db_at_440'] = thd_n_db(y3[RATE // 2:, 0],
                                                      440.0)
    # Phase lock under a post-sync tempo perturbation (+2% slave):
    # count corrections and measure jumps both at and after the splice.
    e = Engine()
    e.auto_sync = False
    e.command('load', 0, make_track(sine, 120.0, 0, 0.9))
    e.command('load', 1, make_track(sine, 120.0, 0, 0.9))
    e.command('seek', 0, 200000)
    e.command('play', 0, True)
    e.command('seek', 1, 200000)
    e.command('play', 1, True)
    e.command('sync', 1, True)
    render_blocks(e, RATE // 2, 512)
    while not e.events.empty():
        e.events.get()
    e.command('tempo', 1, 1.02)
    blocks = []
    for _ in range(200):
        blocks.append(e.render(512))
    y = np.concatenate(blocks)
    aligns = []
    while not e.events.empty():
        ev = e.events.get()
        if ev['action'] == 'sync_align':
            aligns.append(ev)
    jumps = np.abs(np.diff(y[:, 0].astype(np.float64)))
    boundary = [float(jumps[i * 512 - 1]) for i in range(1, 200)]
    out['phase_lock_tempo_plus2pct'] = dict(
        corrections=len(aligns),
        correction_frames=[int(ev['frame']) for ev in aligns],
        boundary_jump_max=max(boundary),
        boundary_jump_median=float(np.median(boundary)),
        interior_jump_max=float(np.max(jumps)),
        nan_inf_count=int(np.count_nonzero(~np.isfinite(y))),
    )
    # Untrusted grid: tempo-only, position never shifted.
    e = Engine()
    e.auto_sync = False
    e.command('load', 0, make_track(sine, 120.0, 0, 0.9))
    e.command('load', 1, make_track(sine, 124.0, 9000, 0.2))
    e.command('seek', 0, 200000)
    e.command('play', 0, True)
    e.command('seek', 1, 100000)
    e.command('play', 1, True)
    e.apply_pending()
    e.command('sync', 1, True)
    e.apply_pending()
    out['untrusted_grid'] = dict(
        sync_mode=e.decks[1]['sync_mode'],
        slave_rate=float(e.decks[1]['rate']),
        position_unchanged=bool(e.decks[1]['position'] == 100000))
    # AUTO SYNC start against a playing deck (bar info absent).
    e = Engine()  # auto_sync defaults on
    e.command('load', 0, make_track(sine, 120.0, 0, 0.9))
    e.command('load', 1, make_track(sine, 124.0, 9000, 0.9))
    e.command('seek', 0, 200000)
    e.command('play', 0, True)
    render_blocks(e, RATE // 2, 512)
    e.command('seek', 1, 100000)
    e.command('play', 1, True)
    e.apply_pending()
    out['auto_sync_start'] = dict(
        sync=bool(e.decks[1]['sync']),
        sync_mode=e.decks[1]['sync_mode'],
        sync_bar=e.decks[1]['sync_bar'],
        slave_rate=float(e.decks[1]['rate']),
        phase_error_frames=float(phase_error_frames(e)))
    return out


# ---------------------------------------------------------------- two decks

def measure_two_decks(signals, frames=RATE * 3):
    """Both decks playing (A: signal, B: 660 Hz 0.25) x crossfader."""
    t = np.arange(len(signals['sine440'])) / RATE
    deck_b = np.ascontiguousarray(
        np.column_stack([0.25 * np.sin(2 * np.pi * 660 * t)] * 2),
        dtype=np.float32)
    rows = []
    for name in ('sine440', 'silence', 'noise', 'near_full_scale',
                 'left_only'):
        audio = signals[name]
        for cross in (0.0, 0.5, 1.0):
            e = Engine()
            e.auto_sync = False
            e.cross = e._cur['cross'] = cross
            e.command('load', 0, make_track(audio))
            e.command('load', 1, make_track(deck_b))
            e.command('seek', 0, RATE)
            e.command('seek', 1, RATE)
            e.command('play', 0, True)
            e.command('play', 1, True)
            y, _ = render_blocks(e, frames, 512)
            y256_e = Engine()
            y256_e.auto_sync = False
            y256_e.cross = y256_e._cur['cross'] = cross
            y256_e.command('load', 0, make_track(audio))
            y256_e.command('load', 1, make_track(deck_b))
            y256_e.command('seek', 0, RATE)
            y256_e.command('seek', 1, RATE)
            y256_e.command('play', 0, True)
            y256_e.command('play', 1, True)
            y256, _ = render_blocks(y256_e, frames, 256)
            row = dict(signal=name, cross=cross,
                       gain_a=float(np.cos(cross * np.pi / 2)),
                       gain_b=float(np.sin(cross * np.pi / 2)))
            row.update(basic_stats(y, RATE // 2))
            row['overload_blocks'] = int(e.overloads)
            row['block256_vs_512_maxdiff'] = float(np.max(np.abs(y256 - y)))
            row['boundary'] = boundary_stats(y, 512)
            if name == 'sine440':
                seg = y[RATE // 2:, 0]
                row['peak_hz'] = peak_freq(seg)
                # Energy at each deck's tone via sine fit amplitude.
                for label, f in (('amp_440', 440.0), ('amp_660', 660.0)):
                    tt = np.arange(len(seg)) / RATE
                    basis = np.column_stack([np.sin(2 * np.pi * f * tt),
                                             np.cos(2 * np.pi * f * tt)])
                    coef = np.linalg.lstsq(basis, seg.astype(np.float64),
                                           rcond=None)[0]
                    row[label] = float(np.hypot(*coef))
            rows.append(row)
    # Identical in-phase near-full-scale on both decks, centre:
    # 0.99*cos45 + 0.99*sin45 = 1.40 pre-limiter.
    e = Engine()
    e.auto_sync = False
    e.cross = e._cur['cross'] = 0.5
    for d in (0, 1):
        e.command('load', d, make_track(signals['near_full_scale']))
        e.command('seek', d, RATE)
        e.command('play', d, True)
    y, _ = render_blocks(e, frames, 512)
    row = dict(signal='near_full_scale_both_decks_identical', cross=0.5)
    row.update(basic_stats(y, RATE // 2))
    row['overload_blocks'] = int(e.overloads)
    row['thd_n_db_at_440'] = thd_n_db(y[RATE // 2:, 0], 440.0)
    rows.append(row)
    return rows


# ---------------------------------------------------------------- cue matrix

def measure_cue_matrix():
    """cue_decks x fader A x crossfader x master, constant decks.

    A = 0.4, B = 0.2 (volume B = 1 here; fader varied on A), gains 1.
    Analytic expectation: cue = sum of monitored decks' constants
    (pre-fader/cross/master, post-gain); master = master_gain *
    (cos(cross*pi/2)*vol_a*0.4 + sin(cross*pi/2)*0.2). No soft-limit
    engagement at these levels (max cue 0.6, max master 0.4)."""
    rows = []
    max_err = 0.0
    for cue_decks in (set(), {0}, {1}, {0, 1}):
        for vol_a in (0.0, 1.0):
            for cross in (0.0, 0.5, 1.0):
                for master in (0.0, 1.0):
                    e = Engine()
                    e.auto_sync = False
                    e.cue_decks = set(cue_decks)
                    e.cross = e._cur['cross'] = cross
                    e.master = e._cur['master'] = master
                    a = np.full((RATE * 5, 2), 0.4, dtype=np.float32)
                    b = np.full((RATE * 5, 2), 0.2, dtype=np.float32)
                    e.command('load', 0, make_track(a))
                    e.command('load', 1, make_track(b))
                    e.command('volume', 0, vol_a)
                    e.command('play', 0, True)
                    e.command('play', 1, True)
                    # Settle the 240-frame parameter ramps.
                    master_y = cue_y = None
                    for _ in range(6):
                        cue_buf = np.zeros((512, 2), dtype=np.float32)
                        master_y = e.render(512, cue_buf)
                        cue_y = cue_buf
                    exp_cue = (0.4 if 0 in cue_decks else 0.0) + \
                        (0.2 if 1 in cue_decks else 0.0)
                    exp_master = master * (
                        np.cos(cross * np.pi / 2) * vol_a * 0.4
                        + np.sin(cross * np.pi / 2) * 0.2)
                    got_cue = float(np.mean(cue_y))
                    got_master = float(np.mean(master_y))
                    err = max(abs(got_cue - exp_cue),
                              abs(got_master - exp_master))
                    max_err = max(max_err, err)
                    rows.append(dict(
                        cue_decks=sorted(cue_decks), volume_a=vol_a,
                        cross=cross, master=master,
                        cue_mean=got_cue, cue_expected=exp_cue,
                        master_mean=got_master,
                        master_expected=float(exp_master),
                        max_abs_error=float(err)))
    extras = {}
    # Cue follows deck GAIN and EQ/filter (post-EQ tap), not fader.
    t = np.arange(RATE * 5) / RATE
    sine = np.ascontiguousarray(
        np.column_stack([0.5 * np.sin(2 * np.pi * 440 * t)] * 2),
        dtype=np.float32)
    for label, cmds in (('gain_0.5', [('gain', 0.5)]),
                        ('gain_2.0', [('gain', 2.0)]),
                        ('eq_low_kill', [('eq_low', 0.0)]),
                        ('filter_0', [('filter', 0.0)])):
        e = Engine()
        e.auto_sync = False
        e.cue_decks = {0}
        e.cross = e._cur['cross'] = 1.0   # master hears deck B (empty)
        e.command('load', 0, make_track(sine))
        for action, value in cmds:
            e.command(action, 0, value)
        e.command('seek', 0, RATE)
        e.command('play', 0, True)
        cue_buf = np.zeros((512, 2), dtype=np.float32)
        ys, cs = [], []
        for _ in range(RATE * 2 // 512):
            c = np.zeros((512, 2), dtype=np.float32)
            ys.append(e.render(512, c))
            cs.append(c)
        y, cue_y = np.concatenate(ys), np.concatenate(cs)
        extras[label] = dict(
            cue_rms_steady=float(np.sqrt(np.mean(
                cue_y[RATE // 2:].astype(np.float64) ** 2))),
            cue_peak_steady=float(np.max(np.abs(cue_y[RATE // 2:]))),
            master_peak=float(np.max(np.abs(y))),
            cue_soft_limit_count=int(np.count_nonzero(
                np.abs(cue_y) > 0.90)))
    # Monitored but paused deck: cue contribution?
    e = Engine()
    e.auto_sync = False
    e.cue_decks = {0}
    e.command('load', 0, make_track(sine))
    cue_buf = np.zeros((512, 2), dtype=np.float32)
    e.render(512, cue_buf)
    extras['paused_monitored_deck'] = dict(
        cue_peak=float(np.max(np.abs(cue_buf))))
    return dict(rows=rows, max_abs_error=float(max_err), extras=extras)



# ---------------------------------------------------------------- response

def measure_eq_filter_response(freqs=(50, 200, 1000, 4000, 10000, 16000)):
    """Steady-state gain of each EQ-extreme / FILTER position at spot
    frequencies (0.2-amplitude sine, below the limiter knee even at
    EQ-all-max gain 2). One-pole crossovers are shallow: this table is
    the evidence for how much 'kill' actually kills."""
    rows = []
    t = np.arange(RATE * 4) / RATE
    stages = [s for s in STAGES if s['name'].startswith(('eq_', 'filter_'))]
    for stage in stages:
        gains = {}
        for freq in freqs:
            audio = np.ascontiguousarray(np.column_stack(
                [0.2 * np.sin(2 * np.pi * freq * t)] * 2), dtype=np.float32)
            e = single_deck_engine(audio, stage, 0)
            y, _ = render_blocks(e, RATE * 2, 512)
            seg = y[RATE:, 0].astype(np.float64)
            gains[str(freq)] = float(
                np.sqrt(np.mean(seg ** 2)) / (0.2 / np.sqrt(2)))
        rows.append(dict(stage=stage['name'], gain_by_freq=gains))
    return rows


# ---------------------------------------------------------------- discontinuities

def measure_discontinuities(signals):
    """Mid-play control events: does the output click?

    For each event, render 1 s, apply the event at a block boundary,
    render 1 s more; report the sample jump across the event boundary
    and the max jump inside the first post-event block, against the
    pre-event interior jump max (the signal's own slope). A jump well
    above the interior max is click energy the de-zippering / stage
    reset did not absorb."""
    sine = signals['sine440']
    results = {}

    def run_event(label, setup, event, deck_b=False):
        e = Engine()
        e.auto_sync = False
        e.cross = e._cur['cross'] = 0.0
        e.command('load', 0, make_track(sine))
        if deck_b:
            e.command('load', 1, make_track(sine))
            e.command('play', 1, True)
        setup(e)
        e.command('seek', 0, RATE * 2)
        e.command('play', 0, True)
        y1, _ = render_blocks(e, RATE, 512)
        event(e)
        y2, _ = render_blocks(e, RATE, 512)
        y = np.concatenate([y1, y2])
        jumps = np.abs(np.diff(y[:, 0].astype(np.float64)))
        results[label] = dict(
            event_boundary_jump=float(jumps[RATE - 1]),
            first_block_jump_max=float(np.max(jumps[RATE - 1:RATE + 511])),
            pre_interior_jump_max=float(np.max(jumps[:RATE - 1])),
            pre_steady_jump_max=float(np.max(
                jumps[RATE // 2:RATE - 1])),
            nan_inf_count=int(np.count_nonzero(~np.isfinite(y))),
            peak=float(np.max(np.abs(y))))

    run_event('volume_step_1_to_0', lambda e: None,
              lambda e: e.command('volume', 0, 0.0))
    run_event('master_step_1_to_0', lambda e: None,
              lambda e: e.command('master', None, 0.0))
    run_event('cross_step_0_to_1', lambda e: None,
              lambda e: e.command('cross', None, 1.0), deck_b=True)
    run_event('filter_step_center_to_0', lambda e: None,
              lambda e: e.command('filter', 0, 0.0))
    run_event('filter_step_center_to_1', lambda e: None,
              lambda e: e.command('filter', 0, 1.0))
    run_event('eq_low_step_neutral_to_kill', lambda e: None,
              lambda e: e.command('eq_low', 0, 0.0))
    run_event('gain_step_1_to_2', lambda e: None,
              lambda e: e.command('gain', 0, 2.0))
    run_event('tempo_step_1_to_1.08_keylock', lambda e: None,
              lambda e: e.command('tempo', 0, 1.08))
    run_event('tempo_step_1.08_to_1_keylock',
              lambda e: e.command('tempo', 0, 1.08),
              lambda e: e.command('tempo', 0, 1.0))
    run_event('keylock_toggle_off_at_1.08',
              lambda e: e.command('tempo', 0, 1.08),
              lambda e: e.command('key_lock', 0, False))
    run_event('keylock_toggle_on_at_1.08',
              lambda e: (e.command('key_lock', 0, False),
                         e.command('tempo', 0, 1.08)),
              lambda e: e.command('key_lock', 0, True))
    run_event('seek_jump_plus_1s', lambda e: None,
              lambda e: e.command('seek', 0, RATE * 4 + 12345))
    run_event('seek_jump_plus_1s_keylock_1.08',
              lambda e: e.command('tempo', 0, 1.08),
              lambda e: e.command('seek', 0, RATE * 4 + 12345))
    # Loop wrap: 0.91 s loop of a 440 Hz sine (400.4 cycles,
    # not period-aligned).
    def loop_setup(e):
        e.command('seek', 0, RATE * 2)
        e.apply_pending()
        e.command('loop_in', 0)
        e.apply_pending()
        e.decks[0]['position'] = RATE * 2 + int(0.91 * RATE)
        e.command('loop_out', 0)
        e.apply_pending()
        e.decks[0]['position'] = RATE * 2
    e = Engine()
    e.auto_sync = False
    e.cross = e._cur['cross'] = 0.0
    e.command('load', 0, make_track(sine))
    loop_setup(e)
    e.command('play', 0, True)
    y, _ = render_blocks(e, RATE * 3, 512)
    jumps = np.abs(np.diff(y[:, 0].astype(np.float64)))
    results['loop_wrap_unaligned_0.91s'] = dict(
        jump_max=float(np.max(jumps)),
        jump_p999=float(np.percentile(jumps, 99.9)),
        nan_inf_count=int(np.count_nonzero(~np.isfinite(y))),
        peak=float(np.max(np.abs(y))))
    return results

# ---------------------------------------------------------------- timing

def timing_track(seconds=60):
    t = np.arange(int(seconds * RATE)) / RATE
    rng = np.random.default_rng(7)
    mono = (0.2 * np.sin(2 * np.pi * 440 * t)
            + 0.1 * np.sin(2 * np.pi * 1234 * t)
            + 0.04 * rng.standard_normal(len(t)))
    audio = np.ascontiguousarray(np.column_stack([mono, mono[::-1]]),
                                 dtype=np.float32)
    return make_track(audio)


def measure_timing(blocks=2000, warmup=200):
    """Per-block render time per scenario at 256/512 frames.

    Host-measured only (see module docstring). GC left enabled, as in
    the app; commands for the moving-knob scenario are queued before
    each timed render, so command application inside render() is
    included, queue insertion is not."""
    track = timing_track()
    scenarios = []

    def build(kind):
        e = Engine()
        e.auto_sync = False
        if kind == 'idle_no_decks':
            return e, None
        decks = (0,) if kind.startswith('one_deck') else (0, 1)
        for d in decks:
            e.command('load', d, track)
            if 'wsola' in kind:
                e.command('tempo', d, 0.95 if d == 0 else 1.05)
            if 'resample' in kind:
                e.command('key_lock', d, False)
                e.command('tempo', d, 0.95 if d == 0 else 1.05)
            if 'eq_filter' in kind or 'knobs' in kind:
                e.command('eq_low', d, 0.3)
                e.command('eq_mid', d, 0.6)
                e.command('eq_high', d, 0.4)
                e.command('filter', d, 0.3)
            e.command('play', d, True)
        if 'cue' in kind:
            e.cue_decks = {0, 1}
        return e, ('cue' if 'cue' in kind else None)

    kinds = ['idle_no_decks', 'one_deck_unity', 'one_deck_wsola',
             'two_deck_unity', 'two_deck_wsola', 'two_deck_resample',
             'two_deck_wsola_eq_filter', 'two_deck_wsola_cue',
             'two_deck_wsola_knobs_moving']
    for kind in kinds:
        for frames in (256, 512):
            e, cue_mode = build(kind)
            cue_buf = np.zeros((frames, 2), dtype=np.float32) \
                if cue_mode else None

            def one_block(i):
                if kind == 'two_deck_wsola_knobs_moving':
                    phase = i % 2
                    for d in (0, 1):
                        e.command('filter', d, 0.35 if phase else 0.65)
                        e.command('eq_low', d, 0.3 if phase else 0.6)
                        e.command('volume', d, 0.8 if phase else 1.0)
                    e.command('cross', None, 0.2 if phase else 0.8)
                    e.command('master', None, 0.9 if phase else 1.0)
                return e.render(frames, cue_buf)

            for i in range(warmup):
                one_block(i)
            elapsed = np.empty(blocks, dtype=np.float64)
            cpu = np.empty(blocks, dtype=np.float64)
            for i in range(blocks):
                start = time.perf_counter_ns()
                cpu_start = time.process_time_ns()
                one_block(i)
                cpu[i] = (time.process_time_ns() - cpu_start) / 1e6
                elapsed[i] = (time.perf_counter_ns() - start) / 1e6
            deadline = frames / RATE * 1000.0
            scenarios.append(dict(
                scenario=kind, frames=frames, blocks=blocks,
                warmup_blocks=warmup, deadline_ms=deadline,
                mean_ms=float(np.mean(elapsed)),
                p50_ms=float(np.percentile(elapsed, 50)),
                p99_ms=float(np.percentile(elapsed, 99)),
                max_ms=float(np.max(elapsed)),
                mean_pct_of_deadline=float(
                    100 * np.mean(elapsed) / deadline),
                p99_pct_of_deadline=float(
                    100 * np.percentile(elapsed, 99) / deadline),
                max_pct_of_deadline=float(
                    100 * np.max(elapsed) / deadline),
                blocks_over_deadline=int(np.count_nonzero(
                    elapsed > deadline)),
                # CPU time excludes host preemption of this process;
                # on a shared VM wall outliers appear even when idle,
                # so CPU mean/p99 is the DSP-load figure and wall
                # over-deadline count is host-scheduling evidence.
                cpu_mean_ms=float(np.mean(cpu)),
                cpu_p99_ms=float(np.percentile(cpu, 99)),
                cpu_max_ms=float(np.max(cpu)),
                cpu_mean_pct_of_deadline=float(
                    100 * np.mean(cpu) / deadline),
                cpu_p99_pct_of_deadline=float(
                    100 * np.percentile(cpu, 99) / deadline)))
    return scenarios


# ---------------------------------------------------------------- findings

def collect_flags(cells, cue, sync, two_deck, timing):
    """Mechanical anomaly flags; the written report curates these."""
    flags = []
    for c in cells:
        tag = f"{c['stage']}/{c['signal']}"
        if c['nan_inf_count']:
            flags.append(f"{tag}: NaN/Inf count {c['nan_inf_count']}")
        if c['clip_count']:
            flags.append(f"{tag}: |x|>1 count {c['clip_count']}")
        if c['block256_vs_512_maxdiff'] > 1e-6:
            flags.append(f"{tag}: 256-vs-512 maxdiff "
                         f"{c['block256_vs_512_maxdiff']:.3g}")
        if c['long_vs_512_maxdiff'] > 1e-6:
            flags.append(f"{tag}: long-vs-512 maxdiff "
                         f"{c['long_vs_512_maxdiff']:.3g}")
        b = c['boundary']
        if c['signal'] != 'impulse' and \
                b['boundary_jump_max'] > 2.0 * max(b['interior_jump_p999'],
                                              1e-9) \
                and b['boundary_jump_max'] > 0.05:
            flags.append(f"{tag}: boundary jump {b['boundary_jump_max']:.4f}"
                         f" vs interior p99.9 {b['interior_jump_p999']:.4f}")
        if (c.get('first_nonzero_index') or 0) > 0 and \
                c.get('head_jump', 0) > 2.0 * max(
                c.get('steady_jump_max', 0), 1e-9) \
                and c['head_jump'] > 0.05:
            flags.append(
                f"{tag}: head step {c['head_jump']:.4f} at sample "
                f"{c['first_nonzero_index']} vs steady jump max "
                f"{c['steady_jump_max']:.4f} (stage priming mute)")
        for ci, ch in enumerate(c.get('channels', [])):
            if ch.get('crosstalk_rms', 0) > 1e-6:
                flags.append(f"{tag} ch{ci}: crosstalk RMS "
                             f"{ch['crosstalk_rms']:.3g}")
            if ch.get('thd_n_db') is not None and ch['thd_n_db'] > -40 \
                    and c['signal'] not in ('near_full_scale', 'tiny'):
                note = ' (soft limiter engaged)' \
                    if c['soft_limit_count'] else ''
                flags.append(f"{tag} ch{ci}: THD+N {ch['thd_n_db']:.1f} dB{note}")
            if ch.get('peak_error_pct') is not None \
                    and abs(ch['peak_error_pct']) > 0.5:
                flags.append(f"{tag} ch{ci}: peak error "
                             f"{ch['peak_error_pct']:.3f}%")
    if cue['max_abs_error'] > 1e-6:
        flags.append(f"cue matrix max error {cue['max_abs_error']:.3g}")
    eng = sync['engage']
    if eng['engage_boundary_jump'] > 2 * eng['interior_jump_max']:
        flags.append(
            f"sync engage boundary jump {eng['engage_boundary_jump']:.4f}"
            f" vs interior max {eng['interior_jump_max']:.4f}")
    pl = sync['phase_lock_tempo_plus2pct']
    if pl['boundary_jump_max'] > 2 * pl['boundary_jump_median']:
        flags.append(
            f"phase-lock correction boundary jump max "
            f"{pl['boundary_jump_max']:.4f} vs median boundary "
            f"{pl['boundary_jump_median']:.4f} "
            f"({pl['corrections']} corrections)")
    for t in timing:
        if t['blocks_over_deadline']:
            flags.append(
                f"timing {t['scenario']}/{t['frames']}: "
                f"{t['blocks_over_deadline']}/{t['blocks']} blocks over "
                f"deadline on this host (max {t['max_ms']:.3f} ms)")
    return flags


# ---------------------------------------------------------------- main

def host_context():
    model = None
    try:
        for line in Path('/proc/cpuinfo').read_text().splitlines():
            if line.startswith('model name'):
                model = line.split(':', 1)[1].strip()
                break
    except OSError:
        pass
    return dict(platform=platform.platform(),
                python=platform.python_version(),
                numpy=np.__version__,
                cpu_model=model,
                nproc=os.cpu_count(),
                gc_enabled=gc.isenabled(),
                note='Timing is host-measured (VM/CI), NOT the user PC; '
                     'no GUI/GIL contention, driver, or OS audio '
                     'scheduling included.')


def run(quick=False):
    frames = RATE * (1 if quick else 3)
    start = RATE
    signals = make_signals()
    cells = []
    references = {}
    for name, audio in signals.items():
        raw_stage = STAGES[0]
        e = single_deck_engine(audio, raw_stage, start)
        ref, _ = render_blocks(e, frames, 512)
        references[name] = ref
    for stage in STAGES:
        for name, audio in signals.items():
            ref = None
            if stage['name'].startswith('raw_'):
                # Reference is the exact source slice.
                ref = audio[start:start + frames]
            elif stage['rate'] == 1.0:
                ref = references[name]
            cells.append(measure_stage_signal(
                audio, name, stage, frames, start, reference=ref))
    response = measure_eq_filter_response()
    discontinuities = measure_discontinuities(signals)
    sync = measure_sync(signals)
    two_deck = measure_two_decks(signals, frames=RATE * (1 if quick else 3))
    cue = measure_cue_matrix()
    timing = measure_timing(blocks=300 if quick else 2000,
                            warmup=50 if quick else 200)
    flags = collect_flags(cells, cue, sync, two_deck, timing)
    return dict(
        scope='P0-2 offline engine measurement; no hardware, no GUI, '
              'no real audio/MIDI backend imported',
        host=host_context(),
        conditions=dict(rate=RATE, render_frames=frames, start_frame=start,
                        steady_skip_frames=RATE // 2,
                        signals=sorted(signals),
                        stages=[s['name'] for s in STAGES],
                        quick=quick),
        cells=cells, eq_filter_response=response,
        discontinuities=discontinuities,
        sync=sync, two_deck=two_deck, cue_matrix=cue,
        timing=timing, flags=flags)


def print_table(report):
    cells = {(c['stage'], c['signal']): c for c in report['cells']}
    print('== raw unity vs source slice (max abs diff) ==')
    for name in report['conditions']['signals']:
        for stage in ('raw_keylock_on', 'raw_keylock_off'):
            c = cells[(stage, name)]
            print(f"  {stage:16s} {name:16s} diff={c['diff_vs_raw_max']:.3g}"
                  f" peak={c['peak']:.4f} nan={c['nan_inf_count']}"
                  f" softlimit={c['soft_limit_count']}")
    print('== sine440 pitch / THD+N by rate stage ==')
    for stage in ('raw_keylock_on', 'keylock_0.92', 'keylock_0.95',
                  'keylock_1.05', 'keylock_1.08', 'resample_0.92',
                  'resample_0.95', 'resample_1.05', 'resample_1.08'):
        c = cells[(stage, 'sine440')]
        ch = c['channels'][0]
        print(f"  {stage:16s} peak={ch['peak_hz']:.3f} Hz "
              f"err={ch['peak_error_pct']:+.4f}% "
              f"THD+N={ch['thd_n_db']:.1f} dB "
              f"blk256diff={c['block256_vs_512_maxdiff']:.3g} "
              f"longdiff={c['long_vs_512_maxdiff']:.3g}")
    print('== EQ/filter steady gain at 440 Hz (sine440) ==')
    for stage in [s['name'] for s in STAGES if s['name'].startswith(
            ('eq_', 'filter_'))]:
        c = cells[(stage, 'sine440')]
        print(f"  {stage:16s} gain={c['channels'][0]['gain_steady']:.4f} "
              f"rms={c['rms_steady']:.4f} dc={c['dc_steady'][0]:.3g}")
    print('== EQ/filter steady gain by frequency ==')
    for row in report['eq_filter_response']:
        gains = ' '.join(f"{f}Hz={g:.3f}"
                         for f, g in row['gain_by_freq'].items())
        print(f"  {row['stage']:16s} {gains}")
    print('== mid-play discontinuities (jump vs pre-event interior max) ==')
    for label, d in report['discontinuities'].items():
        print(f"  {label:36s} {json.dumps(d)}")
    print('== cue matrix ==')
    print(f"  combos={len(report['cue_matrix']['rows'])} "
          f"max_abs_error={report['cue_matrix']['max_abs_error']:.3g} "
          f"extras={json.dumps(report['cue_matrix']['extras'])}")
    print('== sync ==')
    print(' ', json.dumps(report['sync']))
    print('== timing (host-measured, NOT user PC) ==')
    print(f"  host: {report['host']}")
    for t in report['timing']:
        print(f"  {t['scenario']:32s} {t['frames']:4d}f "
              f"mean={t['mean_ms']:.3f}ms ({t['mean_pct_of_deadline']:.1f}%)"
              f" p99={t['p99_ms']:.3f}ms ({t['p99_pct_of_deadline']:.1f}%)"
              f" max={t['max_ms']:.3f}ms ({t['max_pct_of_deadline']:.1f}%)"
              f" over={t['blocks_over_deadline']}/{t['blocks']}"
              f" cpu_mean={t['cpu_mean_ms']:.3f}ms"
              f" ({t['cpu_mean_pct_of_deadline']:.1f}%)"
              f" cpu_p99={t['cpu_p99_ms']:.3f}ms"
              f" ({t['cpu_p99_pct_of_deadline']:.1f}%)")
    print('== flags ==')
    for f in report['flags']:
        print('  !', f)
    if not report['flags']:
        print('  (none)')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--out', default='measure_engine_stages_results.json',
                    help='JSON output path')
    ap.add_argument('--quick', action='store_true',
                    help='shortened smoke run (not the measurement '
                         'of record)')
    args = ap.parse_args(argv)
    report = run(quick=args.quick)
    Path(args.out).write_text(json.dumps(report, indent=2),
                              encoding='utf-8')
    print_table(report)
    print(f'JSON written to {args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
