"""Offline two-deck engine. Commands take effect at audio block boundaries.

Phase 2 additions:
- de-zippered (smoothed) volume / cross / master / gain / EQ / filter:
  every parameter ramps linearly over SMOOTH_FRAMES so abrupt moves do not
  click.  Steady-state values are unchanged, so mixes render identically
  once a ramp has settled (~5 ms).
- 3-band EQ (crossover design; neutral EQ is bit-transparent), channel
  GAIN and a resonant-free one-pole FILTER (LP below centre, HP above).
- soft-knee limiter above 0.90 instead of a bare hard clip at 0.98.
- CUE / HOT CUE / LOOP / Quantize (beat-grid snapping), SYNC and tempo
  (rate playback).
- Pass 33 (user request 2026-11-28: 「bpm変えても音変わらないように
  できる？」): KEY LOCK — a per-deck WSOLA time-stretch stage in the
  read path, ON by default. With it on, a deck's rate changes its
  tempo only; the pitch stays at the song's own. With it off, the
  deck is the original resampler (pitch follows rate, vinyl-style).
- beat grid, key and analysis cache via analysis.py.
- Pass 26: SYNC is tempo match + BEAT-PHASE alignment when both
  tracks' beat grids are confident (analysis.GRID_CONFIDENT) — a
  one-shot position shift on engage and on a synced deck's start,
  held by a render-loop phase lock; untrusted grids fall back to
  tempo-only and the deck's sync_mode says which happened. Master
  SET BPM moves ('set_bpm') scale all deck rates together.
- Pass 35 (user request 2026-11-28: 「オートシンク」「拍子を
  あわせるのとかできないの？」): AUTO SYNC — while the mode is
  on (Engine.auto_sync, default on), a deck that STARTS playing
  against a playing deck engages sync by itself: tempo match,
  beat-phase align, and — when BOTH tracks carry bar
  information (a user-stepped bar offset, or a rekordbox anchor
  cue) — a whole-beat shift on top so the bar lines coincide
  too. Bar correction happens only at that engage moment; the
  ongoing hold is still the pass-26 beat-level phase lock. A
  trusted grid without bar information aligns the beat phase
  only and the deck's sync_bar says so (False) — the app posts
  the 「小節情報なし」 note; an untrusted grid stays tempo-only.
  With the mode off, SYNC is exactly the pass-26 manual pad.
"""
from dataclasses import dataclass, field
from pathlib import Path
from queue import SimpleQueue
import json
import math
import numpy as np
import soundfile as sf
from scipy.signal import resample_poly, correlate, find_peaks, lfilter
from analysis import BeatGrid, GRID_CONFIDENT, estimate_beat_grid, estimate_key
from audio_resampling import convert_audio

RATE = 48000
SMOOTH_FRAMES = 240  # 5 ms at 48 kHz
# 2 ms to silence at a transport edge. No extra source read or lookahead.
_STOP_WEIGHTS = (.5 + .5 * np.cos(np.linspace(0., np.pi, 96))).astype(np.float32)[:, None]
_RESUME_WEIGHTS = 1. - _STOP_WEIGHTS
# 2026-12-13 user-approved jog split: the DDJ-RB jog SIDE is a
# true pitch/tempo nudge, not a position jump. Each signed tick
# adds a small relative-rate impulse; the bend then decays
# exponentially back to the deck's set rate. The constants are
# shared with performance.py so journal replay integrates the
# same curve the engine rendered (block-average rate in render,
# exact integral in replay; both use this tau).
NUDGE_BEND_PER_TICK = 0.0035
NUDGE_BEND_MAX = 0.08
NUDGE_TAU_SECONDS = 0.22
NUDGE_TAU_FRAMES = NUDGE_TAU_SECONDS * RATE

@dataclass
class Track:
    path: str
    audio: np.ndarray
    peaks: np.ndarray
    bpm: float | None
    confidence: float
    beat_offset: int = 0
    beat_confidence: float = 0.0
    key: str | None = None
    camelot: str | None = None
    key_confidence: float = 0.0
    # Pass 26 (rekordbox anchor): frame of the track's first
    # rekordbox hot cue, when cue data was attached to the track
    # (see apply_cue_anchor). The user's own cue outranks the
    # analysed grid phase — see _anchored_offset.
    anchor_cue: int | None = None
    # Pass 28 (user report 2026-11-28: 「小節があってない」):
    # which beat of the analysed grid starts the bar (0..3).
    # Analysis finds the BEAT phase only, so the downbeat is
    # ambiguous by whole beats; the user sets this per track
    # (deck stepper), it persists in the analysis cache, moves
    # the waveform's bar ticks, and the Live export aligns the
    # first track's downbeat to a bar line with it. Beat phase
    # (sync, quantize) never depends on it. (Declared last so
    # the existing positional constructions keep their meaning.)
    bar_offset: int = 0
    # Pass 35: whether bar_offset is INFORMATION — the user
    # stepped it (the cache row is marked known) — as opposed to
    # the analysis default of 0, which says nothing about bars.
    # AUTO SYNC's bar alignment trusts only this flag (or a
    # rekordbox anchor cue, whose beat is a downbeat by the
    # user's own marking). Declared last, like bar_offset.
    bar_offset_known: bool = False
    source_rate: int = RATE
    source_subtype: str = ''
    invalid_samples: int = 0
    def grid(self):
        return BeatGrid(self.bpm, self.beat_offset) if self.bpm else None

def apply_cue_anchor(track, cues):
    """Anchor a track's beat grid to its first rekordbox hot cue.

    `cues` is the rekordbox-style cue list (library.py's
    import_rekordbox_xml output, carried on set-list entries):
    dicts with 'start' in seconds and 'num' (-1 = memory cue,
    0.. = hot cue A, B, C...). The lowest-numbered hot cue wins —
    Hot Cue A is where DJs mark the first beat. Memory cues and
    cue-less tracks leave the track unanchored. Returns the
    anchor frame, or None."""
    hot = [c for c in (cues or [])
           if isinstance(c, dict)
           and isinstance(c.get('num'), int) and c['num'] >= 0
           and isinstance(c.get('start'), (int, float))
           and c['start'] >= 0]
    if not hot:
        return None
    first = min(hot, key=lambda c: c['num'])
    track.anchor_cue = int(round(first['start'] * RATE))
    return track.anchor_cue

def load_track(path, cache=None):
    cached = cache.get(path) if cache else None
    info = sf.info(path)
    if info.duration > 1800:
        raise ValueError('Phase 1: maximum track length is 30 minutes')
    audio, rate = sf.read(path, dtype='float32', always_2d=True)
    if not len(audio):
        raise ValueError('Empty audio file')
    audio = np.repeat(audio, 2, axis=1) if audio.shape[1] == 1 else audio[:, :2]
    invalid_samples = int(np.count_nonzero(~np.isfinite(audio)))
    audio = np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0)
    if rate != RATE:
        audio = convert_audio(audio, rate, RATE)
    audio = np.ascontiguousarray(np.nan_to_num(
        audio, nan=0.0, posinf=0.0, neginf=0.0), dtype=np.float32)
    peaks = compute_peaks(audio)
    if cached:
        beat_conf = cached.get('beat_confidence')
        bpm, offset = cached['bpm'], cached['beat_offset'] or 0
        bar_offset = cached.get('bar_offset') or 0
        # Pass 35: a bar offset the user stepped (cache-marked)
        # is information AUTO SYNC may align bars with; the
        # analysis default of 0 is not.
        bar_known = bool(cached.get('bar_offset_known'))
        if beat_conf is None:
            # Pass 26: a pre-pass-26 cache row has no grid
            # confidence. Measure the grid once (adopting the
            # refined BPM when the grid is confident, exactly as
            # a fresh analysis would) and enrich the row, so
            # later loads stay instant.
            offset, beat_conf, refined = estimate_beat_grid(audio, bpm)
            if beat_conf >= GRID_CONFIDENT and refined:
                bpm = refined
            cache.put(path, dict(bpm=bpm, confidence=cached['confidence'],
                                 beat_offset=offset, key=cached['key'],
                                 camelot=cached['camelot'],
                                 key_confidence=cached['key_confidence'],
                                 beat_confidence=beat_conf,
                                 bar_offset=bar_offset,
                                 bar_offset_known=bar_known))
        return Track(str(Path(path).resolve()), audio, peaks, bpm, cached['confidence'],
                     offset, beat_conf or 0.0, cached['key'], cached['camelot'],
                     cached['key_confidence'] or 0.0,
                     bar_offset=bar_offset, bar_offset_known=bar_known,
                     source_rate=rate, source_subtype=info.subtype,
                     invalid_samples=invalid_samples)
    bpm, confidence = estimate_bpm(audio)
    offset, beat_conf, refined = estimate_beat_grid(audio, bpm)
    if beat_conf >= GRID_CONFIDENT and refined:
        # The fold's refined BPM is the better tempo estimate
        # (the autocorrelation lag alone is up to ~0.3% off);
        # adopt it as THE track BPM so tempo sync, the dial and
        # the export all share one number. Only when confident —
        # a shaky grid must not corrupt a sound coarse BPM.
        bpm = refined
    key, camelot, key_conf = estimate_key(audio)
    if cache:
        cache.put(path, dict(bpm=bpm, confidence=confidence, beat_offset=offset,
                             key=key, camelot=camelot, key_confidence=key_conf,
                             beat_confidence=beat_conf, bar_offset=0))
    return Track(str(Path(path).resolve()), audio, peaks, bpm, confidence,
                 offset, beat_conf, key, camelot, key_conf,
                 source_rate=rate, source_subtype=info.subtype,
                 invalid_samples=invalid_samples)

# Peak data (pass 24, user report 2026-11-27: 「波形がまだガタガタの
# まま」). Passes up to 23 split the whole track into at most 1400
# buckets — for a 5-minute track each bucket spanned ~0.2 s, so the
# ±8 s window held ~75 fat bars and the waveform read as a staircase.
# Peaks are now computed at a FIXED hop (256 frames ≈ 5 ms at
# 48 kHz, ~188 buckets per second), independent of track length:
# the same window holds ~3000 buckets, several per pixel column.
# Standing rule (pass 23): this resolution may only ever go UP.
PEAK_HOP = 256    # frames per peak bucket

def compute_peaks(audio, hop=PEAK_HOP):
    """Per-bucket peak (max |sample| over channels) at a fixed hop.

    Vectorized: a per-frame channel max, zero-padded to a whole
    number of buckets, reshaped and reduced. Zero padding cannot
    raise a max, so the tail bucket stays honest."""
    frames = len(audio)
    if frames == 0:
        return np.zeros(0, dtype=np.float32)
    mono = np.abs(audio).max(axis=1) if audio.ndim == 2 else np.abs(audio)
    count = (frames + hop - 1) // hop
    if count * hop != frames:
        mono = np.pad(mono, (0, count * hop - frames))
    return mono.reshape(count, hop).max(axis=1).astype(np.float32)

def window_columns(peaks, total, start, end, width):
    """Per-pixel-column peak values for the frame window [start, end].

    Column x covers the window's x-th slice; its value is the TRUE
    max of the peak buckets intersecting that slice (never a sampled
    single bucket, so transients cannot fall between columns).
    Columns whose slice holds no bucket (window narrower than one
    bucket per column) take the nearest bucket's value; columns
    outside the track (the window is deliberately unclamped) stay 0.
    Qt-free and unit-tested; the paint code draws one 1px line per
    column from this array."""
    count = len(peaks)
    width = int(width)
    cols = np.zeros(max(0, width), dtype=np.float32)
    if count == 0 or total <= 0 or width <= 0:
        return cols
    if (end - start) * count / total < width:
        # Fewer buckets than columns (a very short track, or the
        # whole-track overview of one): each column takes the
        # bucket it sits in — upsampling, so no holes and nothing
        # to alias. Columns centred outside the track stay 0.
        centres = start + (np.arange(width) + 0.5) * (end - start) / width
        inside = (centres >= 0) & (centres < total)
        idx = np.floor(centres * count / total).astype(np.int64)
        cols[inside] = peaks[np.clip(idx[inside], 0, count - 1)]
        return cols
    # One or more buckets per column (constant advance >= 1 bucket,
    # so every column's range is non-empty and consecutive starts
    # strictly increase). Column i's true range is [floor(b_i),
    # ceil(b_{i+1})) in bucket space: it may reach ONE bucket past
    # the next column's start (the bucket the boundary falls in),
    # which the tail fix below adds back.
    bounds = (start + np.arange(width + 1) * (end - start) / width) \
        * count / total
    starts = np.clip(np.floor(bounds[:-1]).astype(np.int64), 0, count)
    stops = np.clip(np.ceil(bounds[1:]).astype(np.int64), 0, count)
    nonempty = stops > starts
    if not nonempty.any():
        return cols
    nstarts, nstops = starts[nonempty], stops[nonempty]
    # reduceat reduces [idx[i], idx[i+1]); appending the last
    # column's stop (into a zero-padded array, so an index equal
    # to count is valid) keeps its range from running to the
    # end of the track.
    idx = np.concatenate([nstarts, [nstops[-1]]])
    padded = np.concatenate([peaks, np.zeros(1, dtype=peaks.dtype)])
    vals = np.maximum.reduceat(padded, idx)[:-1]
    vals = np.maximum(vals, peaks[np.clip(nstops - 1, 0, count - 1)])
    cols[nonempty] = vals
    return cols

# Scrolling-waveform window math (pass 7, user direction 2026-11-26:
# 「波形データが流れるのもだいじ」). The deck waveform shows a zoomed
# window of WAVE_WINDOW_SECONDS centred on the play position, flowing
# past a fixed centre playhead, rekordbox-style. Pure functions, kept
# here (Qt-free) so the tests can pin them like the other engine math.
WAVE_WINDOW_SECONDS = 16.0    # total visible span (±8 s around the playhead)

def scroll_window(position, half_seconds=WAVE_WINDOW_SECONDS / 2, rate=RATE):
    """(start, end) frames of the visible waveform window, centred on
    `position`. Deliberately NOT clamped to the track: the playhead
    stays at the centre and the track's start/end scroll through the
    window, leaving empty space beyond the edges."""
    half = half_seconds * rate
    return position - half, position + half

def frame_to_x(frame, start, end, width):
    """Pixel x of `frame` inside the window [start, end] across `width` px."""
    return (frame - start) * width / max(1.0, end - start)

def peak_span(count, total, start, end):
    """[lo, hi) indices of the `count` peak buckets (evenly split over
    `total` frames) whose buckets intersect the window [start, end]."""
    if count <= 0 or total <= 0:
        return 0, 0
    lo = min(count, max(0, int(start * count / total)))
    hi = min(count, max(0, int(end * count / total) + 1))
    return lo, max(lo, hi)

def seek_fraction(x, y, width, height, overview_height, position, total,
                  rate=RATE):
    """Track fraction (0..1) for a waveform click at pixel (x, y).
    A click in the overview strip seeks by track fraction directly;
    a click in the scrolling area seeks to the time shown at that x
    inside the current window. Result clamped to [0, 1]."""
    if width <= 0 or total <= 0:
        return 0.0
    if y > height - overview_height:
        frac = x / width
    else:
        start, end = scroll_window(position, rate=rate)
        frac = (start + x / width * (end - start)) / total
    return min(1.0, max(0.0, frac))

# Mix timer math (pass 8, user direction 2026-11-27:
# 「今何分ミックスしたとかもわかるといいね」). The window's 40 ms tick
# drives these with time.monotonic(); the functions are pure (the
# caller passes `now` in), so the tests can pin the accumulation,
# start/stop/reset semantics and the remaining/overage formatting
# without a clock. Elapsed only ever accumulates from monotonic
# deltas while running — no wall-clock reads inside.
DEFAULT_TARGET_MINUTES = 60   # set target when no set list is loaded

def new_mix_timer():
    """Fresh mix-timer state: stopped, untouched, zeroed."""
    return dict(running=False, started=False, elapsed=0.0, last=None)

def mix_timer_update(timer, now):
    """Accumulate the monotonic delta since the last update while
    running; returns the elapsed seconds. A stopped timer is frozen:
    its elapsed never moves and `last` stays cleared."""
    if timer['running'] and timer['last'] is not None:
        timer['elapsed'] += max(0.0, now - timer['last'])
        timer['last'] = now
    return timer['elapsed']

def mix_timer_start(timer, now):
    timer['running'] = True
    timer['started'] = True
    timer['last'] = now

def mix_timer_stop(timer, now):
    """Freeze the timer at its current elapsed (accumulating up to
    `now` first). `started` stays set, so a later deck play does not
    silently auto-restart a timer the user stopped on purpose."""
    mix_timer_update(timer, now)
    timer['running'] = False
    timer['last'] = None

def mix_timer_reset(timer):
    timer['running'] = False
    timer['started'] = False
    timer['elapsed'] = 0.0
    timer['last'] = None

def mix_timer_auto_start(timer, any_playing, now):
    """Start on the first deck play, from the untouched state only
    (never started since the last reset). Returns True if it fired."""
    if any_playing and not timer['started']:
        mix_timer_start(timer, now)
        return True
    return False

def format_mix_clock(seconds):
    """mm:ss for the mix readouts; minutes keep counting past 59
    (a 75-minute mix reads 75:00, never 1:15:00)."""
    total = max(0, int(seconds))
    return f'{total // 60:02}:{total % 60:02}'

def format_mix_remaining(elapsed, target_seconds):
    """Time left to the target as mm:ss; once the performance runs
    past the target, the overage with a leading '+' (+02:30) instead
    of a negative remainder."""
    remaining = target_seconds - elapsed
    if remaining >= 0:
        return format_mix_clock(remaining)
    return '+' + format_mix_clock(-remaining)

def estimate_bpm(audio):
    mono = audio[:RATE * 180].mean(axis=1)
    hop = 480
    count = len(mono) // hop
    if count < 400:
        return None, 0.0
    energy = np.sqrt(np.mean(mono[:count*hop].reshape(count, hop)**2, axis=1))
    onset = np.maximum(0, np.diff(energy))
    if np.max(onset) < 1e-5:
        return None, 0.0
    ac = correlate(onset, onset, mode='full', method='fft')[len(onset)-1:]
    lo, hi = 30, 100  # 60–200 BPM, 100 Hz onset envelope
    candidates, _ = find_peaks(ac[lo:hi])
    if not len(candidates):
        return None, 0.0
    lag = int(candidates[np.argmax(ac[lo:hi][candidates])] + lo)
    bpm = 6000 / lag
    if bpm < 90: bpm *= 2  # dance-music prior; not a reliable meter detector
    return round(bpm, 1), float(np.clip(ac[lag] / (ac[0]+1e-12), 0, 1))

_RAMP_INDEX = np.arange(SMOOTH_FRAMES, dtype=np.float64)

def _smooth(state, key, target, frames):
    """A 240-frame linear ramp, independent of callback block size.

    A settled parameter returns a cached constant array (callers
    must not mutate it) and records `state[key + '_const']` so the
    render path can take scalar fast paths; while ramping the
    constant is None. Values are identical either way."""
    ramps = state.setdefault('_ramps', {})
    previous, remaining, step = ramps.get(key, (state[key], 0, 0.0))
    if target != previous:
        remaining = SMOOTH_FRAMES
        step = (target - state[key]) / remaining
    if not remaining:
        state[key] = target
        ramps[key] = (target, 0, step)
        state[key + '_const'] = target
        cached = state.get(key + '_settled')
        if cached is None or len(cached) != frames or cached[0] != target:
            cached = np.full(frames, target, dtype=np.float64)
            state[key + '_settled'] = cached
        return cached
    n = min(frames, remaining)
    values = np.full(frames, target, dtype=np.float64)
    values[:n] = state[key] + step * _RAMP_INDEX[:n]
    state[key] = state[key] + step*n if n < remaining else target
    ramps[key] = (target, remaining-n, step)
    state[key + '_const'] = None
    return values

def _soft_limit(out):
    a = np.abs(out)
    over = a > 0.90
    if np.any(over):
        limited = 0.90 + 0.08 * np.tanh((a[over] - 0.90) / 0.08)
        out[over] = np.sign(out[over]) * limited
    return out

class _OnePole:
    """Stateful one-pole low-pass used for EQ crossovers / filter."""
    def __init__(self, cutoff):
        self.alpha = 1 - math.exp(-2 * math.pi * cutoff / RATE)
        self.state = np.zeros(2, dtype=np.float64)
        self._b = np.array([self.alpha])
        self._a = np.array([1.0, -(1.0 - self.alpha)])
        self._advance_weights = {}
    def advance(self, x):
        """Warm the history without producing output.

        The end state of the recurrence over a block has a closed
        form — decayed old state plus a fixed-weight dot product —
        so a bypassed crossover/filter (neutral EQ, centred
        FILTER) no longer pays a full lfilter call per deck per
        callback just to stay warm. The state matches run()'s to
        float64 rounding (~1e-16 relative); engaging the control
        afterwards sounds identical."""
        n = len(x)
        if not n:
            return
        cached = self._advance_weights.get(n)
        if cached is None:
            decay = (1.0 - self.alpha) ** n
            weights = self.alpha * (1.0 - self.alpha) ** np.arange(
                n - 1, -1, -1, dtype=np.float64)
            cached = (decay, weights)
            if len(self._advance_weights) < 8:
                self._advance_weights[n] = cached
        decay, weights = cached
        self.state = decay * self.state + weights @ x
    def run_alpha(self, x, a):
        """run() with one constant coefficient for the whole block
        (a settled FILTER knob), skipping the per-sample alpha
        array and its transition scan."""
        if not len(x): return x.astype(np.float64)
        y, _ = lfilter([a], [1, -(1-a)], x, axis=0,
                       zi=((1-a)*self.state)[None, :])
        self.state = y[-1].copy()
        return y
    def run(self, x, alpha=None):
        if not len(x): return x.astype(np.float64)
        if alpha is None:
            a = self.alpha
            y, _ = lfilter(self._b, self._a, x, axis=0,
                           zi=((1-a)*self.state)[None, :])
            self.state = y[-1].copy()
            return y
        # Only parameter transitions require sample-wise coefficient changes.
        changed = np.flatnonzero(np.diff(alpha))
        prefix = int(changed[-1]+2) if len(changed) else 0
        y = np.empty_like(x, dtype=np.float64)
        state = self.state
        # A moving knob used to create several two-element arrays per sample.
        # Scalar stereo state preserves the recurrence without those temporaries.
        left, right = float(state[0]), float(state[1])
        for i in range(prefix):
            a = float(alpha[i])
            left += a * (float(x[i, 0]) - left)
            right += a * (float(x[i, 1]) - right)
            y[i, 0], y[i, 1] = left, right
        if prefix:
            state = np.array([left, right])
        if prefix < len(x):
            a = float(alpha[-1])
            y[prefix:], _ = lfilter([a], [1, -(1-a)], x[prefix:], axis=0,
                                    zi=((1-a)*state)[None, :])
        self.state = y[-1].copy()
        return y


# Pass 33: KEY LOCK time-stretch (WSOLA). A window of
# STRETCH_WINDOW frames is overlap-added every STRETCH_HOP output
# frames; the similarity search may move a window's source start by
# at most ±STRETCH_TOL frames from its nominal position. The
# nominal analysis cursor advances by exactly STRETCH_HOP * rate
# per window regardless of the offset chosen, so the
# source->output time mapping is anchored and cannot drift:
# output frame t renders the source around start + t * rate, and
# the deck's reported position advances exactly as it does in the
# resample path — sync, phase lock and the journal keep their
# existing source-frame semantics untouched. Both decks run the
# identical stage, so the read-ahead (~STRETCH_WINDOW frames,
# ≈21 ms) is the same on both and no position compensation is
# needed anywhere. Cleanest in the 0.85–1.18 rate range (SET BPM
# ±6 plus track-vs-set differences); outside it the stage still
# runs — quality degrades, nothing drops or crashes.
#
# 2026-12-16 quality pass (KEYLOCK_QUALITY_2026-12-16.md): the
# user isolated an audible wobble / momentary-filter character
# to this stage on the real machine, inside the deadline. The
# old 2048/512/512 geometry smeared transients over ~43 ms and
# modulated the envelope at the hop rate. Halving the window
# and hop (1024/256, search ±256) measured ~17% less AM
# sideband energy (5-60 Hz envelope spectrum, rates
# 0.92-1.08), tighter transient concentration and peak-offset
# spread, at +~0.13 ms VM CPU per deck-block. Continuity
# penalties, envelope-weighted and stereo correlation, and
# rate-change smoothing measured no consistent gain and were
# not adopted.
STRETCH_WINDOW = 1024
STRETCH_HOP = 256
STRETCH_TOL = 256
# Complementary weights preserve the level of correlated material. Only
# path switches and automatic sync corrections use this short splice.
_SPLICE = (0.5 - 0.5 * np.cos(np.linspace(0, np.pi, SMOOTH_FRAMES)))[:, None]

class _TimeStretcher:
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
        # Fixed working storage, including room for a final partial hop.
        # Large offline reads are emitted in hops instead of growing this area.
        capacity = 16384 + STRETCH_WINDOW + STRETCH_HOP
        self.out = np.zeros((capacity, 2), dtype=np.float64)
        self.env = np.zeros(capacity, dtype=np.float64)
        self.expected = None
        self.reset(0.0)

    def reset(self, position):
        self.ana = float(position)   # nominal source start of the next window
        self.out.fill(0)
        self.env.fill(0)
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
        # The common read is contiguous; avoid building and gathering indices.
        if 0 <= start and start + count <= total and (loop is None or start + count <= loop[1]):
            return audio[start:start + count].astype(np.float64)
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

    @staticmethod
    def _use_side(mid, stereo):
        # A silent mid can hide a strong stereo signal. Decide on the
        # weighted overlap, before dividing out the shared Hann envelope.
        peak = max(stereo.max(), -stereo.min())
        return peak > 1e-9 and max(mid.max(), -mid.min()) * 32 <= peak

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
            mid = (seg[:, 0] + seg[:, 1]) * .5
            side = self._use_side(mid, seg)
            if side:
                mid = (seg[:, 0] - seg[:, 1]) * .5
            np.divide(mid, env, out=ref, where=ok)
            if max(ref.max(), -ref.min()) > 1e-9:
                # Only the search signal changes. Both channels still use
                # one lag and the original stereo samples below. The
                # common contiguous read builds the mono candidate
                # directly instead of copying a float64 stereo block.
                cand_start = int(round(nominal)) - TOL
                cand_count = overlap + 2 * TOL
                if (0 <= cand_start and cand_start + cand_count <= len(audio)
                        and (loop is None or cand_start + cand_count <= loop[1])):
                    pair = audio[cand_start:cand_start + cand_count]
                    cand = ((pair[:, 0].astype(np.float64)
                             - pair[:, 1]) if side else
                            (pair[:, 0].astype(np.float64)
                             + pair[:, 1])) * .5
                else:
                    pair = self._source(audio, cand_start, cand_count, loop)
                    cand = ((pair[:, 0] - pair[:, 1]) if side else
                            (pair[:, 0] + pair[:, 1])) * .5
                squared = cand * cand
                cumulative = np.empty(len(cand) + 1, dtype=np.float64)
                cumulative[0] = 0
                np.cumsum(squared, out=cumulative[1:])
                energy_squared = np.maximum(cumulative[overlap:] - cumulative[:-overlap], 0)
                energy = np.sqrt(energy_squared)
                # Playback-load optimisation (2026-12-16): the FFT
                # correlation was the single largest callback cost.
                # A float32 direct correlation is ~2.6x cheaper in
                # the VM measurement; its rounding (~1e-7 relative)
                # can only flip the winner when the top candidates
                # are near-tied, so any near-tie inside a widened
                # band falls back to the exact float64 direct
                # correlation below and the chosen lag is unchanged.
                scores = np.correlate(cand.astype(np.float32),
                                      ref.astype(np.float32),
                                      mode='valid') / (energy + 1e-9)
                # A quiet window following a loud one can lose its energy in
                # prefix-sum subtraction. Use direct sums in that condition;
                # a wrong winner here can shift the next audible transient.
                uncertain_energy = np.any(energy_squared <=
                    32 * np.finfo(np.float64).eps * len(cand) * cumulative[-1])
                # Periodic/DC passages may also have numerically tied candidates.
                # Preserve the reference's tie decision instead of allowing
                # float32/cumulative-sum rounding to choose a different
                # source jump.
                best = float(np.max(scores))
                if uncertain_energy or np.count_nonzero(scores >= best - 1e-4 * max(1.0, abs(best))) > 1:
                    scores = np.correlate(cand, ref, mode='valid') / (
                        np.sqrt(np.convolve(squared, np.ones(overlap), mode='valid')) + 1e-9)
                chosen += int(np.argmax(scores)) - TOL
        if (0 <= chosen and chosen + W <= len(audio)
                and (loop is None or chosen + W <= loop[1])):
            # float32 samples times the float64 window upcast
            # elementwise to exactly the float64 product the
            # converted copy produced.
            src = audio[chosen:chosen + W]
        else:
            src = self._source(audio, chosen, W, loop)
        end = self.synth + W
        self.out[self.synth:end] += src * self.win[:, None]
        self.env[self.synth:end] += self.win
        if not self.primed:
            # No earlier window overlaps the first hop. A Hann fade here
            # needlessly erases seven samples below the division threshold.
            # The next correlation starts at HOP and is unchanged.
            self.out[:HOP] = src[:HOP]
            self.env[:HOP] = 1.0
        self.ana = nominal + HOP * rate
        self.synth += HOP
        self.primed = True

    def continuation(self):
        """Peek into existing overlap; no correlation or cursor advance."""
        if not self.primed:
            return np.zeros((SMOOTH_FRAMES, 2), dtype=np.float64)
        sl = slice(self.head, self.head + SMOOTH_FRAMES)
        # A primed reader always has at least WINDOW - HOP buffered frames.
        return self.out[sl] / self.env[sl, None]

    def read(self, audio, rate, frames, loop):
        """`frames` pitch-preserved output frames. Source is
        consumed at `rate` source frames per output frame (the
        caller advances the deck position by frames * rate, the
        same accounting as the resample path)."""
        out = np.zeros((frames, 2), dtype=np.float32)
        written = 0
        while written < frames:
            count = min(STRETCH_HOP, frames - written)
            while self.synth < self.head + count:
                self._place_window(audio, rate, loop)
            seg = self.out[self.head:self.head + count]
            env = self.env[self.head:self.head + count]
            np.divide(seg, env[:, None], out=out[written:written + count],
                      where=(env > 1e-4)[:, None])
            written += count
            self.head += count
            if self.head >= 16384:
                remaining = self.synth + STRETCH_WINDOW - STRETCH_HOP - self.head
                self.out[:remaining] = self.out[self.head:self.head + remaining].copy()
                self.env[:remaining] = self.env[self.head:self.head + remaining].copy()
                self.out[remaining:] = 0
                self.env[remaining:] = 0
                self.synth -= self.head
                self.head = 0
        return out


def _new_deck():
    # Pass 28: volume starts at unity (1.0). The old 0.8 start,
    # stacked on the master's 0.8 start, cost ~3.9 dB before the
    # crossfader — part of the user's 「音が小さい」 report
    # (measured in tests/test_pass28_gain_chain.py).
    # Pass 33: key_lock defaults ON (the user asked for the
    # behaviour itself) and persists across loads (see _apply).
    return dict(track=None, position=0, playing=False, volume=1.0,
                gain=1.0, eq_low=1.0, eq_mid=1.0, eq_high=1.0, filter=0.5,
                cue=0, hotcues={}, loop_start=None, loop_end=None, loop_active=False,
                quantize=False, rate=1.0, sync=False, sync_mode=None,
                sync_bar=None,
                key_lock=True, cue_preview=False, cue_held=False,
                nudge_bend=0.0, sync_phase_offset=0.0, _stretch=None,
                _read_end=None, _read_rate=1.0, _splice=None, _sync_move=False,
                _start_fade=0, _release=None, _audible=False, _monitored=False,
                _resume=None, _resume_cue=False,
                _lp_low=None, _lp_high=None, _lp_filter=None, _hp_filter=None)

# Pass 26 (REAL SYNC): phase alignment constants. The lock corrects
# only when the phase error exceeds 0.03 beats (~15 ms at 120 BPM)
# and always corrects fully, so corrections are rare, small seeks —
# never a continuous rate wobble. A cue point anchors the grid only
# when it already sits within 0.15 beats of a grid line: a cue the
# user placed ON a beat then repairs a slightly-off grid phase,
# while a cue placed on a vocal or a pickup (far from any beat)
# is left alone.
PHASE_LOCK_THRESHOLD_BEATS = 0.03
CUE_ANCHOR_MAX_SHIFT_BEATS = 0.15

def grid_offset_through(grid, point, max_shift_beats=None):
    """The grid offset shifted (by at most half a beat) so a beat
    line passes exactly through `point` (a frame). With
    max_shift_beats, a point farther than that from every beat
    line leaves the offset untouched — the gate that keeps an
    off-beat cue from dragging a good grid away."""
    beat = grid.beat_frames
    shift = (point - grid.offset) % beat
    if shift > beat / 2:
        shift -= beat
    if max_shift_beats is not None \
            and abs(shift) > max_shift_beats * beat:
        return grid.offset
    return grid.offset + shift

def _anchored_offset(deck, grid):
    """The grid offset a deck's phase is judged against, in
    priority order:
    1. the track's rekordbox hot-cue anchor (apply_cue_anchor) —
       the user's own cue, trusted FULLY: the grid is re-phased
       through it however far the analysis was off;
    2. the deck's live cue point, but only as a hint — it
       corrects the phase when it already sits near a grid beat
       (CUE_ANCHOR_MAX_SHIFT_BEATS);
    3. the analysed offset itself."""
    track = deck['track']
    if track is not None and track.anchor_cue is not None:
        return grid_offset_through(grid, track.anchor_cue)
    if deck['cue']:
        return grid_offset_through(
            grid, deck['cue'], CUE_ANCHOR_MAX_SHIFT_BEATS)
    return grid.offset

class Engine:
    def __init__(self):
        self.decks = [_new_deck() for _ in range(2)]
        self._last_mix = np.zeros((2, 2), np.float32)
        self._last_cue = np.zeros((2, 2), np.float32)
        self._release_buffer = np.empty((len(_STOP_WEIGHTS), 2), np.float32)
        self._resume_mix = np.zeros_like(self._last_mix)
        self._resume_cue = np.zeros_like(self._last_cue)
        self.cross = 0.5
        self.master = 1.0   # pass 28: unity start (was 0.8)
        self._cur = dict(cross=0.5, master=1.0)
        self._deck_cur = [dict(volume=1.0, gain=1.0, eq_low=1.0, eq_mid=1.0, eq_high=1.0, filter=0.5) for _ in range(2)]
        self.commands = SimpleQueue()
        self.events = SimpleQueue()
        self.frame = 0
        self.peak = 0.0
        self.overloads = 0
        self.preview = None
        self.master_deck = 0
        # Pass 26 (SET BPM follow): the set's master tempo. None
        # until the window anchors it (set list / Deck A BPM);
        # 'set_bpm' moves scale every deck rate proportionally.
        self.set_bpm = None
        # Pass 35 (AUTO SYNC): while on (the default), a deck
        # starting against a playing deck engages sync by itself
        # — tempo, beat phase and, with bar information on both
        # tracks, the bar line too (see _engage_sync). The
        # 'auto_sync' command toggles it and is journalled, so a
        # replay knows the mode the performance ran under.
        self.auto_sync = True
        # Pass 37: the headphone cue bus's monitor set — deck
        # indices whose post-EQ / post-gain, pre-crossfader
        # signal render() also writes into a cue buffer when the
        # caller provides one. The window mirrors its per-deck
        # monitor state (pass 28) into this set; with no cue
        # buffer requested, rendering costs nothing extra.
        self.cue_decks = set()

    def command(self, action, deck=None, value=None):
        self.commands.put((action, deck, value))

    def apply_pending(self):
        """Apply queued commands without rendering audio. The
        journal events are minted in _apply, which the audio
        callback normally drives; pass 21 (performance capture
        robustness): when no audio stream is running (device
        failed / not started), Window.tick pumps this so a
        performance still lands in the journal instead of
        sitting unlogged in the queue."""
        self._apply()

    def _snap(self, d, frame):
        if d['quantize'] and d['track'] is not None and d['track'].grid():
            frame = d['track'].grid().nearest_beat(frame)
        return int(np.clip(frame, 0, len(d['track'].audio))) if d['track'] else 0

    # -- pass 26: beat-phase sync ------------------------------------
    @staticmethod
    def _track_trusted(track):
        """A track's grid may drive phase alignment when the
        analysis is confident — OR when the user anchored it
        with a rekordbox hot cue: the anchor fixes the phase by
        hand, so the anchored grid is treated as confident even
        when the estimator was not (the tempo spacing still
        comes from the analysis BPM)."""
        return (track is not None and track.grid() is not None
                and (track.beat_confidence >= GRID_CONFIDENT
                     or track.anchor_cue is not None))

    def _grids_trusted(self, d, other):
        """Phase alignment is offered only when BOTH tracks'
        grids are trusted (see _track_trusted). Anything less —
        a beatless intro, a drifting live recording — and SYNC
        stays tempo-only rather than faking an alignment."""
        return (self._track_trusted(d['track'])
                and self._track_trusted(other['track']))

    def _phase_shift(self, d, other):
        """Frames to ADD to d's position so d's beats coincide
        with the other deck's, in (-beat/2, beat/2] of d's grid.
        The phases are compared in track-frame space; once the
        tempo match has equalised the two decks' beat rates the
        shift stays correct as both play. Caller checks trust."""
        gs, gm = d['track'].grid(), other['track'].grid()
        ph_s = ((d['position'] - _anchored_offset(d, gs))
                / gs.beat_frames) % 1.0
        ph_m = ((other['position'] - _anchored_offset(other, gm))
                / gm.beat_frames) % 1.0
        # A side-jog nudge (or top-jog scratch) while SYNC is on
        # deliberately moves the deck's phase; sync_phase_offset
        # records that performed offset so the phase lock holds
        # the NEW phase instead of seeking the nudge back out.
        # Re-engaging SYNC clears it and aligns to the master.
        err = (ph_m + d.get('sync_phase_offset', 0.0) / gs.beat_frames
               - ph_s) % 1.0
        if err > 0.5:
            err -= 1.0
        return err * gs.beat_frames

    # -- pass 35: bar (downbeat) alignment ---------------------------
    @staticmethod
    def _bar_phase(deck, pos):
        """(phase, known): the deck's position inside its bar
        cycle, in beats [0, 4), and whether the track carries
        bar information at all. Two sources, in priority order:
        a bar offset the user stepped (bar_offset_known) counts
        beats from the anchored grid offset, exactly as the
        waveform's bar ticks do; a rekordbox anchor cue counts
        beats from the cue itself — Hot Cue A is the user's own
        downbeat marking. Anything else (the analysis default)
        is NOT information: known=False, and AUTO SYNC must not
        pretend to align bars with it."""
        track = deck['track']
        grid = track.grid() if track is not None else None
        if grid is None:
            return 0.0, False
        beat = grid.beat_frames
        if track.bar_offset_known:
            return ((pos - _anchored_offset(deck, grid)) / beat
                    - track.bar_offset) % 4.0, True
        if track.anchor_cue is not None:
            return ((pos - track.anchor_cue) / beat) % 4.0, True
        return 0.0, False

    def _bar_shift_frames(self, d, other, slave_pos, floor_pos):
        """Whole-beat frames to ADD to the slave's (already
        beat-phase-aligned) position so its bar lines coincide
        with the master's, plus whether the shift could be
        computed at all. The forward shift is 0–3 beats; the
        equivalent backward shift (forward − 4) wins only when
        it is strictly smaller AND would not cross floor_pos —
        the position the slave started from. A start must never
        be dragged back before its own cue: there the next bar
        forward is taken instead."""
        ph_s, known_s = self._bar_phase(d, slave_pos)
        ph_m, known_m = self._bar_phase(other, other['position'])
        if not (known_s and known_m):
            return 0.0, False
        beat = d['track'].grid().beat_frames
        fwd = int(round((ph_m - ph_s) % 4.0)) % 4
        if fwd == 0:
            return 0.0, True
        beats = fwd if fwd <= 2 else fwd - 4
        if beats < 0 and slave_pos + beats * beat < floor_pos:
            beats = fwd
        return beats * beat, True

    def _on_deck_start(self, index, extra_events):
        """A deck has just started (PLAY, or a hot-cue fire —
        pass 41): if the other deck is playing, pass 35's AUTO
        SYNC engages (tempo, beat phase, bar line); otherwise a
        synced deck aligns its phase at this exact moment (pass
        26's start-quantize — an alignment computed earlier,
        while the deck sat stopped, would have gone stale)."""
        if not self.decks[1 - index]['playing']:
            return
        if self.auto_sync:
            self._engage_sync(index, extra_events,
                              bar_align=True, journal_sync=True)
        elif self.decks[index]['sync']:
            self._align_phase(index, extra_events)

    def _align_phase(self, index, extra_events, bar_align=False):
        """Shift the deck onto the other deck's beat phase and
        record the result as an explicit 'sync_align' journal
        event (absolute position), so performance.py's replay
        reproduces the aligned performance exactly instead of
        having to re-derive it. Sets sync_mode: 'phase' when the
        grids carried it, 'tempo' when SYNC could only match
        tempo (the UI says so in the status bar).

        Pass 35: with bar_align (an AUTO SYNC engage), a whole-
        beat shift rides on top of the phase shift so the bar
        lines coincide too, and sync_bar records the outcome:
        True (bars aligned), False (beat phase only — a track
        has no bar information; the UI posts the note), None
        (not an auto engage / nothing to say)."""
        d = self.decks[index]
        other = self.decks[1 - index]
        if not self._grids_trusted(d, other):
            d['sync_mode'] = 'tempo' if (
                d['track'] and other['track']
                and d['track'].bpm and other['track'].bpm) else None
            d['sync_bar'] = None
            return
        start_pos = d['position']
        shift = self._phase_shift(d, other)
        new_pos = start_pos + shift
        d['sync_bar'] = None
        if bar_align:
            bar_shift, known = self._bar_shift_frames(
                d, other, new_pos, start_pos)
            new_pos += bar_shift
            d['sync_bar'] = known
        new_pos = float(np.clip(new_pos, 0, len(d['track'].audio)))
        if new_pos != d['position']:
            d['_sync_move'] = True
            d['position'] = new_pos
            extra_events.append(('sync_align', index, int(round(new_pos))))
        d['sync_mode'] = 'phase'

    def _engage_sync(self, index, extra_events, bar_align=False,
                     journal_sync=False):
        """The SYNC engagement itself: flag the deck synced,
        match its tempo to the other deck's effective tempo
        (which is the SET BPM whenever the master follows it),
        then align. Shared by the manual 'sync' command (pass
        26: beat phase only, the command's own journal event
        already records the engagement) and by AUTO SYNC's
        play-start engage (pass 35: bar alignment on top, and a
        'sync' journal event is minted as an extra — the replay
        recomputes the tempo match from it, exactly as it does
        for a manual engagement)."""
        d = self.decks[index]
        other = self.decks[1 - index]
        d['sync'] = True
        d['nudge_bend'] = 0.0
        d['sync_phase_offset'] = 0.0
        if journal_sync:
            extra_events.append(('sync', index, True))
        if d['track'] and other['track'] \
                and d['track'].bpm and other['track'].bpm:
            d['rate'] = float(np.clip(
                other['track'].bpm * other['rate'] / d['track'].bpm,
                0.5, 2.0))
            self._align_phase(index, extra_events,
                              bar_align=bar_align)
        else:
            d['sync_mode'] = None
            d['sync_bar'] = None

    def _phase_lock(self):
        """Ongoing drift correction, run once per render block:
        a synced, playing deck whose phase has drifted past the
        threshold against the playing other deck is nudged back
        onto the beat with one small seek (journalled like any
        other sync_align). Rate ratios never change here, so the
        lock cannot wobble or fight the tempo match — and a
        master SET BPM move scales both decks together, leaving
        the phase error untouched."""
        if self.preview is not None:
            return
        for index, d in enumerate(self.decks):
            if not (d['sync'] and d['playing']) or d['loop_active'] \
                    or d.get('cue_preview') \
                    or abs(d.get('nudge_bend', 0.0)) > 0.0005:
                continue
            other = self.decks[1 - index]
            if not other['playing'] or not self._grids_trusted(d, other):
                continue
            if other['sync']:
                # Pass 27: BOTH decks SYNC'd — each lock pass would
                # nudge each deck against the other's just-moved
                # position, and the pair chases its own tail (the
                # real-machine journal showed bursts of sync_align
                # events ~50 ms apart on BOTH decks at once, which
                # the export then sliced into sliver clips). With
                # mutual sync the engage-time alignment is the
                # reference; the lock only ever corrects a deck
                # whose partner is NOT itself sync-locked.
                continue
            shift = self._phase_shift(d, other)
            beat = d['track'].grid().beat_frames
            if abs(shift) > PHASE_LOCK_THRESHOLD_BEATS * beat:
                new_pos = float(np.clip(d['position'] + shift, 0,
                                        len(d['track'].audio)))
                if new_pos != d['position']:
                    d['_sync_move'] = True
                    d['position'] = new_pos
                    self.events.put(dict(
                        frame=self.frame, sample_rate=RATE,
                        action='sync_align', deck=index,
                        value=int(round(new_pos))))

    def _apply(self):
        while not self.commands.empty():
            action, index, value = self.commands.get()
            d = self.decks[index] if index is not None else None
            # Toggle-shaped commands resolve against the state at
            # APPLICATION time, in queue order — never against a
            # snapshot taken when the gesture was queued. The old
            # PLAY button computed `not decks[i]['playing']` at
            # click time, so two presses landing before the next
            # audio block both queued the same absolute value and
            # the second press vanished (Codex's 2026-12-12
            # finding). Resolving here makes rapid presses toggle
            # once per press, for mouse and DDJ-RB alike. The
            # journal still records the resolved absolute action
            # ('play' / 'quantize' / 'sync' / 'auto_sync' with a
            # bool), so performance replay and the Live export
            # see exactly the event shapes they always have.
            if action == 'play_toggle' and d is not None:
                action, value = 'play', not d['playing']
            elif action == 'quantize_toggle' and d is not None:
                action, value = 'quantize', not d['quantize']
            elif action == 'sync_pad' and d is not None:
                # Pass 35 modal semantics, decided at application
                # time: AUTO SYNC on -> the press is the mode's
                # off-switch; off -> the press toggles this deck's
                # manual sync engage/disengage.
                if self.auto_sync:
                    action, index, value, d = 'auto_sync', None, False, None
                else:
                    action, value = 'sync', not d['sync']
            # Pass 26: side-effect journal events a handler mints
            # (sync_align positions, per-deck tempo events of a
            # master SET BPM move). They are emitted right after
            # the command's own event, at the same frame, in order.
            extra_events = []
            if d is not None and d['_audible'] and d['playing'] and (
                    (action == 'play' and not value) or action == 'cue_jump'
                    or (action == 'cue_press' and not d['cue_preview'])
                    or (action == 'cue_release' and d['cue_preview'])):
                d['_release'] = 0
                d['_start_fade'] = 0
            if action == 'load':
                keep = {k: d[k] for k in ('volume','gain','eq_low','eq_mid','eq_high','filter','quantize','key_lock')}
                d.update(_new_deck()); d.update(keep)
                self._deck_cur[index] = {k: d[k] for k in ('volume','gain','eq_low','eq_mid','eq_high','filter')}
                d['track'] = value
                value = value.path
            elif action == 'play':
                if d['track'] is not None:
                    if value and d.get('cue_preview'):
                        # PLAY while CUE is held converts the
                        # preview into ordinary playback from the
                        # previewed position; releasing CUE after
                        # this must not return/stop. This is a play
                        # start for AUTO SYNC purposes.
                        d['cue_preview'] = False
                        d['cue_held'] = False
                        if d['position'] >= len(d['track'].audio):
                            d['position'] = 0
                        d['playing'] = True
                        self._on_deck_start(index, extra_events)
                    else:
                        if d['position'] >= len(d['track'].audio): d['position'] = 0
                        d['playing'] = bool(value)
                        if not value:
                            self._clear_splice(d)
                            d['cue_preview'] = False
                            d['cue_held'] = False
                            d['nudge_bend'] = 0.0
                        elif value:
                            # 2026-12-16: 5 ms start fade when
                            # starting mid-track. Playback used
                            # to begin at whatever waveform
                            # amplitude the position held — an
                            # audible crackle/beep on the button
                            # press (real-machine report). A
                            # start at frame 0 keeps the raw
                            # unity path bit-exact.
                            if d['position'] > 0:
                                d['_start_fade'] = SMOOTH_FRAMES
                            self._on_deck_start(index, extra_events)
            elif action == 'seek':
                if d['track'] is not None:
                    self._clear_splice(d)
                    d['_resume'] = None
                    d['position'] = self._snap(d, int(np.clip(value, 0, len(d['track'].audio))))
                    d['cue_preview'] = False
                    d['cue_held'] = False
                    d['nudge_bend'] = 0.0
            elif action == 'jog':
                # Pass 28 (user report 2026-11-28: 「タンテの解像度を
                # もっとあげて」): the jog sends a signed DELTA in
                # frames, applied to the live position. The delta
                # form is the fix for the real resolution limit:
                # pass 23-27 computed each seek target in the MIDI
                # layer from the engine position of that instant,
                # so every message drained in one poll burst aimed
                # at nearly the same place and only the last one's
                # step survived — a fast spin lost most of its
                # travel and a slow one stepped coarsely. Deltas
                # accumulate in the command queue itself. NO
                # quantize snap: snapping a continuous control to
                # beats would destroy the resolution outright
                # (seek / cue_set keep their snap — those are
                # deliberate jumps).
                if d['track'] is not None:
                    self._clear_splice(d)
                    before = d['position']
                    d['position'] = float(np.clip(
                        d['position'] + float(value), 0,
                        len(d['track'].audio)))
                    if d['sync'] and d['playing'] \
                            and not d.get('cue_preview'):
                        d['sync_phase_offset'] = d.get(
                            'sync_phase_offset', 0.0) + \
                            (d['position'] - before)
            elif action == 'nudge':
                # Jog SIDE (2026-12-13): while playing, signed
                # ticks bend the rate temporarily (see constants
                # at module top); position itself never jumps.
                # While stopped there is no rate to bend, so the
                # side ring fine-moves position like the top at
                # the established 1 ms/tick. The journal keeps
                # the signed tick count either way; replay knows
                # the deck state and mirrors both branches.
                if d['track'] is not None:
                    ticks = float(value or 0)
                    if d['playing']:
                        d['nudge_bend'] = float(np.clip(
                            d.get('nudge_bend', 0.0)
                            + ticks * NUDGE_BEND_PER_TICK,
                            -NUDGE_BEND_MAX, NUDGE_BEND_MAX))
                    else:
                        d['position'] = float(np.clip(
                            d['position'] + ticks * (RATE // 1000), 0,
                            len(d['track'].audio)))
            elif action == 'volume': d['volume'] = float(np.clip(value, 0, 1))
            elif action == 'gain': d['gain'] = float(np.clip(value, 0, 2))
            elif action in ('eq_low', 'eq_mid', 'eq_high'):
                d[action] = float(np.clip(value, 0, 1)) * 2.0  # UI 0..1, 0.5 = neutral
            elif action == 'filter': d['filter'] = float(np.clip(value, 0, 1))
            elif action == 'cross': self.cross = float(np.clip(value, 0, 1))
            elif action == 'master': self.master = float(np.clip(value, 0, 1))
            elif action == 'cue_set': d['cue'] = self._snap(d, d['position'])
            elif action == 'cue_press':
                # 2026-12-13 user-approved rekordbox CUE state
                # table:
                #   stopped + press  -> jump to cue, preview-play
                #                       while held (cue_preview)
                #   preview + press  -> idempotent (already held)
                #   playing + press  -> return to cue and stop
                #                       (pass-41 behaviour; the
                #                       following release is a no-op)
                #   preview + release-> return to cue and stop
                #   preview + PLAY   -> ordinary playback; the
                #                       later CUE release is a no-op
                # Preview deliberately does NOT engage AUTO SYNC:
                # it must sound from the cue point itself. The
                # journal records cue_preview_start/end (with the
                # cue position) so replay/export reproduce the
                # previewed span; a playing press journals the
                # established cue_jump instead.
                if d['track'] is not None:
                    if d.get('cue_preview'):
                        action, value = 'cue_press', d['cue']
                    elif d['playing']:
                        self._clear_splice(d)
                        d['position'] = d['cue']
                        d['playing'] = False
                        d['cue_held'] = False
                        d['nudge_bend'] = 0.0
                        action, value = 'cue_jump', None
                    else:
                        self._clear_splice(d)
                        d['position'] = d['cue']
                        d['playing'] = True
                        d['cue_preview'] = True
                        d['cue_held'] = True
                        d['nudge_bend'] = 0.0
                        if d['position'] > 0:
                            d['_start_fade'] = SMOOTH_FRAMES
                        action, value = 'cue_preview_start', d['cue']
            elif action == 'cue_release':
                if d['track'] is not None and d.get('cue_preview'):
                    self._clear_splice(d)
                    d['position'] = d['cue']
                    d['playing'] = False
                    d['cue_preview'] = False
                    d['cue_held'] = False
                    d['nudge_bend'] = 0.0
                    action, value = 'cue_preview_end', d['cue']
                else:
                    d['cue_held'] = False
                    value = d['cue'] if d['track'] is not None else None
            elif action == 'cue_jump':
                if d['track'] is not None:
                    self._clear_splice(d)
                    d['position'] = d['cue']
                    # Pass 41 (rekordbox feel — the user's
                    # headline principle, 2026-11-28): the CUE
                    # button RETURNS AND STOPS. Pressing it
                    # mid-play lands on the cue point paused,
                    # ready to fire again — it does not keep
                    # playing through the point.
                    d['playing'] = False
                    d['cue_preview'] = False
                    d['cue_held'] = False
                    d['nudge_bend'] = 0.0
            elif action == 'hotcue_set':
                if d['track'] is not None: d['hotcues'][int(value)] = self._snap(d, d['position'])
            elif action == 'hotcue_jump':
                if int(value) in d['hotcues']:
                    was_playing = d['playing'] and not d.get('cue_preview')
                    d['cue_preview'] = False
                    d['cue_held'] = False
                    d['nudge_bend'] = 0.0
                    self._clear_splice(d)
                    d['position'] = d['hotcues'][int(value)]
                    # Pass 41: a hot cue FIRES — rekordbox starts
                    # playback from the hot cue on the press,
                    # whether the deck was playing or paused.
                    d['playing'] = True
                    if not was_playing and d['position'] > 0:
                        d['_start_fade'] = SMOOTH_FRAMES
                        # A hot-cue start is a play start: AUTO
                        # SYNC / start-quantize apply exactly as
                        # for the PLAY button.
                        self._on_deck_start(index, extra_events)
            elif action == 'loop_in':
                d['loop_active'] = False
                d['loop_start'] = self._snap(d, d['position'])
            elif action == 'loop_out':
                d['loop_end'] = self._snap(d, d['position'])
                d['loop_active'] = d['loop_start'] is not None and d['loop_end'] > d['loop_start']
            elif action == 'loop_exit': d['loop_active'] = False
            elif action == 'quantize': d['quantize'] = bool(value)
            elif action == 'key_lock':
                # Keep the outgoing reader until the next audible block:
                # several toggles can cancel each other in the same queue.
                d['key_lock'] = bool(value)
            elif action == 'tempo': d['rate'] = float(np.clip(value, 0.5, 2.0))
            elif action == 'sync':
                if value:
                    # Pass 26: tempo match PLUS beat-phase align
                    # (one-shot shift of at most half a beat; the
                    # render loop's phase lock holds it from
                    # here). Untrusted grids degrade this to the
                    # tempo match alone — see _align_phase. The
                    # manual pad never bar-aligns (pass 35: bars
                    # are AUTO SYNC's job).
                    self._engage_sync(index, extra_events)
                else:
                    d['sync'] = False
                    d['rate'] = 1.0
                    d['nudge_bend'] = 0.0
                    d['sync_phase_offset'] = 0.0
                    d['sync_mode'] = None
                    d['sync_bar'] = None
            elif action == 'auto_sync':
                # Pass 35: the AUTO SYNC mode toggle (set-level,
                # deck is None). Bookkeeping only — engagements
                # happen on later 'play' commands; decks already
                # synced keep their state either way.
                self.auto_sync = bool(value)
            elif action == 'set_bpm_anchor':
                # Pass 26: the window names the set's base tempo
                # (set list / Deck A). Bookkeeping only — no deck
                # moves, nothing scales.
                if value: self.set_bpm = float(value)
            elif action == 'set_bpm':
                # Pass 26: a master tempo move (DDJ-RB TEMPO
                # fader / SET BPM dial). Every deck rate scales
                # by the same ratio — sync ratios and phase
                # alignment are preserved — and each deck's new
                # rate is journalled as an ordinary 'tempo' event
                # so the replay follows exactly.
                new = float(value) if value else None
                old = self.set_bpm
                if new and old:
                    ratio = new / old
                    for j, dd in enumerate(self.decks):
                        rate = float(np.clip(dd['rate'] * ratio, 0.5, 2.0))
                        if rate != dd['rate']:
                            dd['rate'] = rate
                            extra_events.append(('tempo', j, rate))
                if new: self.set_bpm = new
            elif action == 'beat_offset':
                if d['track'] is not None: d['track'].beat_offset = int(value)
            elif action == 'preview':
                self._restore_preview()
                if all(x['track'] is not None for x in self.decks):
                    # Pass 15: the command's deck is the audition's
                    # TARGET — the deck the transition runs INTO
                    # (the app's monitored deck). deck=None keeps
                    # the original A -> B direction (target = 1).
                    target = index if index in (0, 1) else 1
                    source = 1 - target
                    duration = min(int(value * RATE), *(len(x['track'].audio) for x in self.decks))
                    self.preview = [0, duration, [{k: x[k] for k in ('position', 'playing', 'rate', 'sync', 'loop_active')} for x in self.decks], self.cross, target]
                    for deck in self.decks:
                        self._clear_splice(deck)
                        deck.update(_release=None, _resume=None, _audible=False, _monitored=False)
                    self.decks[source]['position'] = len(self.decks[source]['track'].audio)-duration
                    self.decks[target]['position'] = 0
                    for x in self.decks: x.update(playing=True, rate=1.0, sync=False, loop_active=False, cue_preview=False, cue_held=False, nudge_bend=0.0)
            elif action == 'stop_preview': self._restore_preview()
            elif action in ('rec_start', 'rec_stop'):
                # Pass 39: the master WAV recorder lives in the
                # window; the engine only journals the toggle
                # (the generic events.put below) so the
                # performance record shows when a take ran. The
                # Live export ignores these events.
                pass
            self.events.put(dict(frame=self.frame, sample_rate=RATE, action=action, deck=index, value=value))
            for e_action, e_deck, e_value in extra_events:
                self.events.put(dict(frame=self.frame, sample_rate=RATE,
                                     action=e_action, deck=e_deck,
                                     value=e_value))

    def _restore_preview(self):
        if self.preview:
            for d, state in zip(self.decks, self.preview[2]):
                self._clear_splice(d)
                d.update(_release=None, _resume=None, _audible=False, _monitored=False)
                d.update(state)
            self.cross = self.preview[3]
            self._cur['cross'] = self.preview[3]
            self._cur.get('_ramps', {}).pop('cross', None)
            self.preview = None

    @staticmethod
    def _advance_history(filt, x):
        advance = getattr(filt, 'advance', None)
        if advance is not None:
            advance(x)
        else:
            filt.run(x)

    def _process_deck(self, d, cur, block, frames):
        # Settled controls are known constants (see _smooth), so
        # neutrality needs no per-block array scans. A missing
        # constant (direct callers that never smoothed) falls back
        # to scanning the arrays, as before.
        eq_const = [cur.get(k + '_const') for k in ('eq_low','eq_mid','eq_high')]
        if all(c is not None for c in eq_const):
            eq_active = any(c != 1 for c in eq_const)
        else:
            eq_active = any(np.any(cur[k + '_arr'][:frames] != 1)
                            for k in ('eq_low','eq_mid','eq_high'))
        filter_const = cur.get('filter_const')
        if filter_const is not None:
            filter_active = filter_const != 0.5
        else:
            filter_active = bool(np.any(cur['filter_arr'][:frames] != 0.5))
        if d['_lp_low'] is None:
            d['_lp_low'], d['_lp_high'] = _OnePole(200), _OnePole(4000)
        if d['_lp_filter'] is None:
            d['_lp_filter'], d['_hp_filter'] = _OnePole(20000), _OnePole(20)
        if not eq_active and not filter_active and d['_splice'] is None:
            # Fully neutral: the dry block is the output. Only the
            # crossover/filter histories advance (closed form), so
            # engaging a control later has no activation transient
            # and no callback-length dependence.
            for filt in (d['_lp_low'], d['_lp_high'],
                         d['_lp_filter'], d['_hp_filter']):
                self._advance_history(filt, block)
            return block
        x = block.astype(np.float64)
        if d['_splice'] is not None:
            self._blend_splice(d, x)
        # Keep crossover history warm even while the dry signal bypasses it.
        # Otherwise neutral first samples get processed or discarded solely
        # according to callback length, causing an activation transient.
        if eq_active:
            low = d['_lp_low'].run(x)
            upper = d['_lp_high'].run(x)
            if all(c is not None for c in eq_const):
                x = (low*eq_const[0] + (upper-low)*eq_const[1]
                     + (x-upper)*eq_const[2])
            else:
                eq = [cur[k + '_arr'][:frames, None]
                      for k in ('eq_low','eq_mid','eq_high')]
                x = low*eq[0] + (upper-low)*eq[1] + (x-upper)*eq[2]
        else:
            self._advance_history(d['_lp_low'], x)
            self._advance_history(d['_lp_high'], x)
        if filter_active and filter_const is not None:
            # Settled FILTER knob: scalar coefficients instead of
            # per-sample pow/exp arrays. Same values elementwise.
            f = filter_const
            low_cut = 100 * 200**(min(f, .5)*2)
            high_cut = 20 * 200**(max(f-.5, 0)*2)
            run_alpha = getattr(d['_lp_filter'], 'run_alpha', None)
            if run_alpha is not None:
                low = run_alpha(x, 1-math.exp(-2*math.pi*low_cut/RATE))
                high = x - d['_hp_filter'].run_alpha(
                    x, 1-math.exp(-2*math.pi*high_cut/RATE))
            else:
                low = d['_lp_filter'].run(
                    x, np.full(frames, 1-math.exp(-2*math.pi*low_cut/RATE)))
                high = x - d['_hp_filter'].run(
                    x, np.full(frames, 1-math.exp(-2*math.pi*high_cut/RATE)))
            wet = min(abs(f-.5)/.05, 1)
            filtered = low if f < .5 else high
            x = x*(1-wet) + filtered*wet
        elif filter_active:
            f = cur['filter_arr'][:frames]
            low_cut = 100 * 200**(np.minimum(f, .5)*2)
            high_cut = 20 * 200**(np.maximum(f-.5, 0)*2)
            low = d['_lp_filter'].run(x, 1-np.exp(-2*np.pi*low_cut/RATE))
            high = x-d['_hp_filter'].run(x, 1-np.exp(-2*np.pi*high_cut/RATE))
            wet = np.minimum(np.abs(f-.5)/.05, 1)[:,None]
            filtered = np.where((f < .5)[:,None], low, high)
            x = x*(1-wet) + filtered*wet
        else:
            self._advance_history(d['_lp_filter'], x)
            self._advance_history(d['_hp_filter'], x)
        return x.astype('float32')

    def _effective_rate(self, d, frames):
        """Set rate with the side-jog nudge bend applied for one
        render block. The bend decays exponentially (tau =
        NUDGE_TAU_FRAMES); the block uses the exact average bend
        over the block, so position travel matches the integral
        performance.py replays. The extra travel is accumulated
        into sync_phase_offset (when SYNC is on) so the phase
        lock afterwards holds the nudged phase."""
        bend = d.get('nudge_bend', 0.0)
        if not bend or frames <= 0:
            return d['rate']
        decay = math.exp(-frames / NUDGE_TAU_FRAMES)
        avg_bend = bend * (NUDGE_TAU_FRAMES / frames) * (1.0 - decay)
        d['nudge_bend'] = bend * decay
        if abs(d['nudge_bend']) < 1e-6:
            d['nudge_bend'] = 0.0
        if d['sync'] and not d.get('cue_preview'):
            d['sync_phase_offset'] = d.get('sync_phase_offset', 0.0) \
                + d['rate'] * frames * avg_bend
        return d['rate'] * (1.0 + avg_bend)

    def _read_deck_stretched(self, d, frames, rate=None):
        """Pass 33: the key-locked read. The WSOLA stage renders
        `frames` output frames while the deck position advances by
        exactly frames * rate — the same accounting as the
        resample path, including its loop wrap and end-of-track
        stop — so position reporting, sync and the journal are
        untouched by the stretch. Any position discontinuity
        since the last read (seek / cue / hotcue / sync_align /
        jog landing between blocks) resets the stage at the live
        position instead of smearing audio across the jump."""
        audio = d['track'].audio
        rate = d['rate'] if rate is None else rate
        loop = None
        if d['loop_active'] and d['loop_start'] is not None \
                and d['loop_end'] is not None \
                and d['loop_end'] > d['loop_start']:
            loop = (d['loop_start'], d['loop_end'])
        st = d['_stretch']
        if st is None:
            st = d['_stretch'] = _TimeStretcher()
            st.reset(d['position'])
        elif st.expected is not None \
                and abs(float(d['position']) - st.expected) > 1e-6:
            st.reset(d['position'])
        block = st.read(audio, rate, frames, loop)
        end = d['position'] + frames * rate
        if loop is not None and end >= loop[1]:
            lo, hi = loop
            end = lo + (end - lo) % (hi - lo)
        d['position'] = min(end, len(audio))
        if loop is None and end >= len(audio):
            d['playing'] = False
        st.expected = float(d['position'])
        return block

    @staticmethod
    def _clear_splice(d):
        d['_read_end'] = d['_splice'] = None
        d['_sync_move'] = False

    @staticmethod
    def _blend_splice(d, samples):
        # samples is owned float64 storage, never a view of the track.
        tail, offset = d['_splice']
        n = min(len(samples), SMOOTH_FRAMES - offset)
        weights = _SPLICE[offset:offset + n]
        samples[:n] *= weights
        samples[:n] += tail[offset:offset + n] * (1.0 - weights)
        offset += n
        d['_splice'] = None if offset == SMOOTH_FRAMES else (tail, offset)

    def _begin_splice(self, d):
        st = d['_stretch']
        if st is not None:
            tail = st.continuation()
        else:
            # Read ahead on a disposable cursor. Do not consume extra
            # frames on the actual deck or write into a unity PCM slice.
            shadow = d.copy()
            shadow['position'] = d['_read_end']
            old = self._read_deck_plain(shadow, SMOOTH_FRAMES, d['_read_rate'])
            tail = np.zeros((SMOOTH_FRAMES, 2), np.float64)
            tail[:len(old)] = old
        if d['_splice'] is not None:
            # Rapid switches continue the signal we were actually hearing.
            self._blend_splice(d, tail)
        d['_splice'] = (tail, 0)

    def _read_deck(self, d, frames, rate=None):
        # P0: unity-rate playback must not visit WSOLA. Its correlation
        # search can choose a different offset even without a tempo change
        # (measured music null-test SNR ~22 dB). This also preserves the
        # first samples instead of fading them through the Hann window.
        rate = d['rate'] if rate is None else rate
        # KEY LOCK vs nudge (2026-12-13): WSOLA follows the SET
        # rate. A bend-only deviation from unity stays on the
        # resampler — switching into WSOLA at bend onset measured
        # a 0.30 boundary step (path-switch click), far worse
        # than the bend's own small pitch movement, which is
        # what a vinyl-style nudge does anyway. With the set
        # rate off unity the deck is already in WSOLA and the
        # bend rides through it pitch-preserved.
        stretched = d['key_lock'] and abs(d['rate'] - 1.0) > 1e-12
        if not frames:
            return np.empty((0, 2), np.float32)
        if d['_read_end'] is not None:
            moved = abs(d['position'] - d['_read_end']) > 1e-6
            if moved and not d['_sync_move']:
                self._clear_splice(d)
            elif moved or stretched != (d['_stretch'] is not None):
                self._begin_splice(d)
        d['_sync_move'] = False
        if stretched:
            block = self._read_deck_stretched(d, frames, rate)
        else:
            d['_stretch'] = None
            block = self._read_deck_plain(d, frames, rate)
        d['_read_end'] = d['position']
        d['_read_rate'] = rate
        return block

    @staticmethod
    def _read_deck_plain(d, frames, rate):
        audio = d['track'].audio
        # A slice at integer unity position is already the exact PCM needed;
        # avoid indices, two gathers and float64 interpolation in every
        # hardware callback. Wrapped/fractional reads keep the general path.
        if rate == 1.0 and not d['loop_active'] and float(d['position']).is_integer():
            start = int(d['position'])
            end = min(start + frames, len(audio))
            d['position'] = end
            if end >= len(audio):
                d['playing'] = False
            return audio[start:end]
        indices = d['position'] + rate*np.arange(frames)
        loop = d['loop_active'] and d['loop_end'] is not None
        if loop:
            lo, hi = d['loop_start'], d['loop_end']
            indices = np.where(indices >= hi, lo+(indices-lo) % (hi-lo), indices)
        else:
            indices = indices[indices < len(audio)]
        n = len(indices)
        if not n: return np.empty((0,2), dtype='float32')
        left = np.floor(indices).astype(np.int64)
        right = left+1
        if loop: right = np.where(right >= hi, lo, right)
        right = np.minimum(right, len(audio)-1)
        fraction = (indices-left)[:,None]
        block = (audio[left]*(1-fraction)+audio[right]*fraction).astype('float32')
        end = d['position']+n*rate
        if loop and end >= hi: end = lo+(end-lo) % (hi-lo)
        d['position'] = min(end, len(audio))
        if not loop and end >= len(audio): d['playing'] = False
        return block

    def _resume_from_release(self, d, di):
        # PLAY can arrive in the same batch as STOP, or while its release
        # is still audible. Restart at the actual last level on each bus.
        offset = d['_release']
        level = _STOP_WEIGHTS[max(0, offset-1), 0]
        np.multiply(self._last_mix[di], level, out=self._resume_mix[di])
        d['_resume_cue'] = d['_monitored']
        if d['_resume_cue']:
            np.multiply(self._last_cue[di], level, out=self._resume_cue[di])
        d['_release'] = None
        d['_start_fade'] = 0  # The restart envelope replaces the normal start.
        d['_resume'] = 0

    def _blend_resume(self, mix, previous, offset):
        # Both bus contributions are owned arrays, never views of a track.
        take = min(len(mix), len(_STOP_WEIGHTS)-offset)
        span = slice(offset, offset+take)
        tail = self._release_buffer[:take]
        np.multiply(_STOP_WEIGHTS[span], previous, out=tail)
        mix[:take] *= _RESUME_WEIGHTS[span]
        mix[:take] += tail

    def render(self, frames, cue=None):
        """Render one block of the master mix. Pass 37: when
        `cue` is a (frames, 2) buffer, it is filled with the
        headphone cue mix — every deck in self.cue_decks, post
        EQ/filter and channel GAIN, PRE channel fader, crossfader and
        master gain (what a DJ hears in the headphones while
        the room hears the master). The cue mix is soft-limited
        like the master; decks that are not playing contribute
        silence, as they do to the master."""
        self._apply()
        self._phase_lock()
        out = np.zeros((frames, 2), dtype='float32')
        if cue is not None:
            cue[:] = 0
        if self.preview:
            x = np.clip((self.preview[0]+np.arange(frames))/max(1,self.preview[1]-1), 0, 1)
            # Pass 15: the sweep runs toward the audition's target
            # deck (preview[4]): cross 0->1 into deck 1, 1->0 into
            # deck 0; the deck gains follow the same sweep.
            sweep = x if self.preview[4] == 1 else 1.0 - x
            self.cross = float(sweep[-1]); self._cur['cross'] = self.cross
            gains = [np.cos(sweep*np.pi/2)[:,None], np.sin(sweep*np.pi/2)[:,None]]
            active_frames = min(frames, self.preview[1]-self.preview[0])
        else:
            cross_arr = _smooth(self._cur, 'cross', self.cross, frames)
            cross_const = self._cur.get('cross_const')
            if cross_const is not None:
                # Settled crossfader: scalar gains, no per-block
                # cos/sin arrays. Same float64 values the array
                # path produced elementwise.
                gains = [math.cos(cross_const*np.pi/2),
                         math.sin(cross_const*np.pi/2)]
            else:
                gains = [np.cos(cross_arr*np.pi/2)[:,None],
                         np.sin(cross_arr*np.pi/2)[:,None]]
            active_frames = frames
        master_arr = _smooth(self._cur, 'master', self.master, frames)
        master_const = self._cur.get('master_const')
        for di, (d, gain) in enumerate(zip(self.decks, gains)):
            if d['track'] is None or not d['playing']:
                self._clear_splice(d)
                d['_resume'] = None
                offset = d['_release']
                if offset is not None:
                    n = min(frames, len(_STOP_WEIGHTS) - offset)
                    weights = _STOP_WEIGHTS[offset:offset+n]
                    tail = self._release_buffer[:n]
                    # Keep the outgoing deck's actual cross/volume/gain.
                    # Master level and both limiters remain downstream.
                    np.multiply(weights, self._last_mix[di], out=tail)
                    out[:n] += tail
                    if cue is not None and di in self.cue_decks and d['_monitored']:
                        np.multiply(weights, self._last_cue[di], out=tail)
                        cue[:n] += tail
                    else:
                        d['_monitored'] = False
                    d['_release'] = offset+n if offset+n < len(_STOP_WEIGHTS) else None
                d['_audible'] = False
                continue
            if d['_release'] is not None:
                self._resume_from_release(d, di)
            cur = self._deck_cur[di]
            for key in ('volume', 'gain', 'eq_low', 'eq_mid', 'eq_high', 'filter'):
                cur[key + '_arr'] = _smooth(cur, key, d[key], frames)
            block = self._read_deck(d, active_frames,
                                    self._effective_rate(d, active_frames))
            n = len(block)
            if n and d.get('_start_fade'):
                # Raised-cosine start fade (see _apply 'play').
                # The plain unity read returns a view of the
                # track audio, so copy before scaling.
                fade = d['_start_fade']
                take = min(n, fade)
                block = block.copy()
                start = SMOOTH_FRAMES - fade
                block[:take] *= _SPLICE[start:start + take]
                d['_start_fade'] = fade - take
            if n:
                block = self._process_deck(d, cur, block, n)
                volume_const = cur.get('volume_const')
                gain_const = cur.get('gain_const')
                if volume_const is not None and gain_const is not None:
                    deck_mix = block * (volume_const * gain_const)
                else:
                    level = (cur['volume_arr'][:n]*cur['gain_arr'][:n])[:,None]
                    deck_mix = block*level
                resume = d['_resume']
                d['_monitored'] = cue is not None and di in self.cue_decks
                if d['_monitored']:
                    cue_mix = block * (gain_const if gain_const is not None
                                       else cur['gain_arr'][:n, None])
                    if resume is not None and d['_resume_cue']:
                        self._blend_resume(cue_mix, self._resume_cue[di], resume)
                    cue[:n] += cue_mix
                    self._last_cue[di] = cue_mix[-1]
                else:
                    d['_resume_cue'] = False
                contribution = deck_mix * (gain[:n] if isinstance(gain, np.ndarray)
                                           else gain)
                if resume is not None:
                    self._blend_resume(contribution, self._resume_mix[di], resume)
                    d['_resume'] = resume+n if resume+n < len(_STOP_WEIGHTS) else None
                out[:n] += contribution
                self._last_mix[di] = contribution[-1]
                d['_audible'] = True
            if not d['playing']:
                d['_resume'] = None
                d['_audible'] = False
                self._clear_splice(d)
        if cue is not None:
            cue[:] = _soft_limit(cue.astype('float32', copy=False))
        if master_const is not None:
            if master_const != 1.0:
                out = (out * master_const).astype('float32')
        else:
            out = (out * master_arr[:, None]).astype('float32')
        peak = float(np.max(np.abs(out), initial=0))
        if peak > 0.98: self.overloads += 1
        out = _soft_limit(out)
        # Soft limiting is monotonic in magnitude, so the limited
        # peak is the limit of the peak; no second scan needed.
        self.peak = (0.90 + 0.08 * math.tanh((peak - 0.90) / 0.08)
                     if peak > 0.90 else peak)
        self.frame += frames
        if self.preview:
            self.preview[0] += frames
            if self.preview[0] >= self.preview[1]: self._restore_preview()
        return out

class Journal:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open('a', encoding='utf-8')
        self.history = []

    def drain(self, engine):
        wrote = False
        while not engine.events.empty():
            event = engine.events.get()
            self.history.append(event)
            self.file.write(json.dumps(event, ensure_ascii=False, default=str)+'\n')
            wrote = True
        # Flush only after writing. Durability is unchanged: events
        # reach the OS in the same drain that wrote them, exactly as
        # before; the old unconditional flush (25x/s from the GUI
        # tick) only pushed an empty buffer. A crash still loses at
        # most the events not yet drained, as before.
        if wrote:
            self.file.flush()

    def export(self, path):
        Path(path).write_text(json.dumps(dict(schema=1, sample_rate=RATE, events=self.history), ensure_ascii=False, indent=2, default=str), encoding='utf-8')
