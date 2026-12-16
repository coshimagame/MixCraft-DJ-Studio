# KEY LOCK quality / button beep investigation (2026-12-16)

Real-machine isolation (512 frames, 1 deadline overrun, p99 5.46 ms,
inside the 11.6 ms deadline): key lock OFF + auto sync OFF on one
deck has almost no wobble; key lock ON wobbles, including on BPM
change, "like a filter momentarily engaging". A short beep occurs
on button presses and crackle at playback start. The wobble is
therefore the WSOLA processing itself, not deadline misses.

## Current stage

Window 2048 frames (42.7 ms at 48 kHz), hop 512 (10.7 ms),
similarity search ±512 over the full 1536-frame overlap, mono
mid (or side when the mid is near-silent) correlation normalised
by candidate energy, Hann overlap-add with envelope division.
The nominal analysis cursor advances hop*rate per window, so
position accounting cannot drift.

## Offline measurement (VM; ranks paths, not real-machine proof)

Synthetic material: stationary inharmonic chord (110–2210 Hz),
music-like signal (chord + bass beat + noise), 440 Hz sine,
transient train. Rates 0.92 / 0.95 / 1.05 / 1.08.

Metrics and pre-fixed improvement criteria:

1. AM sideband ratio: envelope-spectrum energy 5–60 Hz over
   <200 Hz on the music-like signal (the audible "wobble" rate
   region). Criterion: mean over the four rates improves by at
   least 15% relative to the current stage.
2. Transient concentration: fraction of transient energy within
   ±5 ms of the expected position, and peak-offset spread.
   Criterion: concentration improves and offset spread does not
   grow.
3. Stationary-chord SNR against the identical signal and sine
   sideband level are reported for honesty; a large regression
   in either blocks adoption.
4. CPU per 512-frame block per deck (VM) must stay within
   +0.3 ms of current, so the 512-frame real-machine deadline
   headroom (p99 5.46 ms of 11.6 ms) is not materially eaten.
5. Existing F1–F4 / antiphase / transition criteria keep passing
   unweakened.

Candidates measured: window/hop/tolerance variants
(2048/512/512 current, 1024/256/256, 1024/512/256, 512/128/128,
1536/384/384, 2048/256/512, 4096/512/512), continuity penalty on
the chosen lag, envelope-weighted correlation, shortened search
region, stereo-summed correlation, and rate-change smoothing.
Continuity penalty, weighting, stereo search and rate smoothing
gave no consistent gain (rate step 1.02→1.08 shows no boundary
discontinuity to smooth; the "filter" impression is the steady
comb/AM character, not a change transient).

## Results

Adopted geometry: window 1024, hop 256, search ±256.

| metric | before 2048/512/512 | after 1024/256/256 |
|---|---|---|
| AM sideband ratio, mean of 4 rates | 0.145 | 0.123 (−15%) |
| AM per rate 0.92/0.95/1.05/1.08 | .151/.155/.138/.135 | .121/.139/.117/.115 |
| Transient energy within ±5 ms | 0.48 | 0.55 |
| Transient peak-offset spread (sd) | 11 frames | 3 frames |
| Stationary-chord SNR, mean | 10.4 dB | 9.9 dB |
| 440 Hz sidebands at rate 1.08 | −65.0 dB | −59.4 dB |
| VM CPU per deck-block | ~0.46 ms | ~0.58 ms |

The chord-SNR and sine-sideband regressions are the known
trade: a shorter window follows transients and envelope with
less smearing/modulation (what the user heard as wobble and
momentary filtering) while stationary partials are held
slightly less rigidly. Both remain far below the AM change in
audibility terms, but final listening judgement is the
user's, on the real machine.

## Button beep / start crackle

No beep generator exists in the code (no QApplication.beep /
winsound). Playback start began at whatever waveform amplitude
the position held — a step discontinuity, heard as crackle /
short beep on the press. A 5 ms raised-cosine start fade now (mid-track starts only; frame-0 starts keep the raw unity path bit-exact)
applies on PLAY, cue-preview start, and hot-cue fire from
stopped (not on preview→PLAY conversion, which is already
sounding). Measured on a 0.8 DC signal: first sample 0,
maximum step in the fade 0.0053 (was a 0.8 step). Button
presses while playing (e.g. KEY LOCK toggle) go through the
existing 5 ms path-switch splice; any remaining beep there is
more likely GUI-repaint GIL contention (the 512-frame run
still had 1 overrun / 6 late blocks) and needs real-machine
confirmation after this change.
