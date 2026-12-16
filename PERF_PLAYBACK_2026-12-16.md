# Playback callback load — measurement and optimisation (2026-12-16)

## Real-machine symptom

DDJ-RB ASIO, 44.1 kHz / 256 frames (deadline ≈ 5.8 ms), head
`9a33d567`:

- Silence, 90 s, diagnostics open: **0 deadline misses**, max
  2.64 ms (stage B2 pass).
- Two decks loaded, KEY LOCK on, AUTO SYNC on, channel faders and
  master raised, playing: audible wavering and crackle;
  diagnostics p99/max **3.81/20.57 ms**, **119 deadline misses**,
  underruns 0, peak 1.079059, over-full-scale 160, 11 blocks
  ≥1 block late, max start gap 25.13 ms.

So the load is in the playing path, not connection or silence.

## Offline measurement method

`tools/measure_playback_callback.py` reproduces the condition
offline: synthetic stereo material, deck rates 130.4/128 and
130.4/126 (both off unity, so both decks run WSOLA), sync on,
cue bus active, 256 device frames → 279 engine frames, full
chain = DeviceCallback scans + 48k→44.1k SRC + `Engine.render`.

**VM numbers are not real-machine proof.** The VM has shared,
throttled CPUs; occasional host-scheduling spikes (>5.8 ms even
in the silence row) contaminate max and miss counts. Median,
mean and p99 rank the code paths. The user's PC measured
p99 3.81 ms where the VM measured 5.86 ms for the same chain
before optimisation, so the VM is roughly 1.5x slower per
callback here; ratios, not absolutes, transfer.

## Before (head 9a33d567, VM, ms per callback)

| condition | median | mean | p99 |
|---|---|---|---|
| render, silence | 0.121 | 0.131 | 0.263 |
| render, 1 deck unity | 0.493 | 0.513 | 0.922 |
| render, 1 deck WSOLA | 1.515 | 1.184 | 2.513 |
| render, 2 decks WSOLA sync cue | 2.942 | 2.336 | 5.254 |
| render, 2 decks key-lock OFF | 1.090 | 1.179 | 2.450 |
| render, 2 decks WSOLA + EQ + FILTER | 3.442 | 2.730 | 4.918 |
| full chain, silence | 0.849 | 0.905 | 1.472 |
| full chain, 2 decks WSOLA sync cue | 3.709 | 3.050 | 5.858 |
| SRC alone | 0.589 | 0.667 | 1.122 |

cProfile breakdown of the full 2-deck WSOLA chain (2000
callbacks, profile-inflated): WSOLA `_place_window` ≈1.55 ms
per callback of which the FFT correlation ≈1.07 ms; SRC
`upfirdn` ≈0.71 ms; `_process_deck` ≈0.88 ms of which eight
`_OnePole.run` lfilter calls ≈0.66 ms (four per deck, run even
when EQ/FILTER are neutral, only to keep histories warm);
`_smooth` ≈0.32 ms (14 calls allocating constant arrays);
render body ≈0.28 ms. DeviceCallback scans are ~0.01 ms and
were left alone.

Note the median exceeds the mean in WSOLA rows: a window is
placed every 512 output frames, so callbacks alternate between
placing zero, one or two windows. The expensive callbacks are
the ones that miss deadlines.

## Optimisations (sound-identical by construction)

1. **WSOLA search**: FFT correlation → float32 direct
   correlation (micro: 0.460 → 0.176 ms). Float32 rounding can
   only flip the winner among near-tied candidates, so the
   existing exact float64 fallback now triggers inside a
   widened 1e-4 relative band; the chosen lag is unchanged
   (frozen-reference equivalence tests pass unmodified). Mono
   candidate and window source avoid float64 stereo copies on
   the contiguous path.
2. **SRC**: scipy `upfirdn` over the 147-phase interleaved FIR
   → direct polyphase matmul over a strided window view with
   cached per-(phase, frames) kernel-row layouts (micro:
   0.552 → 0.238 ms, allocation peak ~13 KB vs ~390 KB for a
   gather). Same kernel, phase, history and source clock.
   Accumulation order changes, so outputs differ at float32
   rounding level (measured max 4.2e-7 ≈ −128 dBFS); the
   equivalence test tolerance moved 3e-7 → 1e-6 for that reason
   only, with exact kernel/phase/history assertions unchanged.
3. **Neutral EQ/FILTER**: crossover/filter histories advance
   by the closed-form end state (decayed state + fixed-weight
   dot, ~0.003 ms) instead of a full lfilter per filter
   (~0.023–0.031 ms). State matches `run()` to ~1e-16
   relative; engaging a control afterwards has no activation
   transient. Fully neutral decks return the dry block.
4. **Settled controls**: `_smooth` returns a cached constant
   array and records the constant; render uses scalar
   crossfader/level/cue/master gains and scalar EQ/FILTER
   coefficients instead of per-block arrays, cos/sin, and
   pow/exp arrays. Same float64 values elementwise.

No existing test was weakened except the SRC tolerance above.
New guards: `tests/test_perf_optimizations.py`.

## After (VM, ms per callback)

| condition | median | mean | p99 |
|---|---|---|---|
| render, silence | 0.048 | 0.073 | 0.214 |
| render, 1 deck WSOLA | 0.680 | 0.569 | 1.348 |
| render, 2 decks WSOLA sync cue | 1.324 | 1.063 | 2.763 |
| render, 2 decks WSOLA + EQ + FILTER | 1.702 | 1.470 | 3.266 |
| full chain, silence | 0.449 | 0.489 | 0.952 |
| full chain, 2 decks WSOLA sync cue | 1.861 | 1.533 | 2.688 |
| SRC alone | 0.274 | 0.292 | 0.537 |

The full playing chain is ≈2.0x cheaper by median and mean,
p99 5.86 → 2.69 ms in the VM. If the same ratio holds on the
user's PC, p99 3.81 ms becomes ≈1.9 ms against a 5.8 ms
deadline. That is a projection, not a measurement: GUI/GIL
contention, driver behaviour and OS scheduling are not in the
offline chain, and the 20.57 ms real-machine max suggests
spikes beyond steady DSP cost also exist.

## Rust/C judgement

Not yet. The user approved Rust for slow parts if needed, in
the order: identify and lighten in Python first. After this
pass the remaining load is WSOLA search (float32 correlate),
SRC matmul and numpy call overhead spread across render —
all already in compiled code; Python itself is no longer the
dominant term. Decision rule: re-measure on the real machine
(same condition: two decks, key lock, auto sync, faders up,
90 s). If deadline misses are zero and p99 stays under ~3 ms,
no Rust component is warranted. If misses recur, the
candidates to extract, in order, are (a) the WSOLA window
placement (search + overlap-add) and (b) the SRC polyphase
matmul, behind the existing Python interfaces, with the
frozen-reference tests as the equivalence bar. A full rewrite
remains out of scope.

## Unverified

Real-machine improvement, audibility of the SRC rounding
difference (expected inaudible at −128 dBFS, not listened to),
long sessions, and the 0x139 root cause. Usage/distribution
suspension continues; no distribution exe was built.
