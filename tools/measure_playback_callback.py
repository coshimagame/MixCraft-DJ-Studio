"""Offline playback callback load measurement (2026-12-16).

Reproduces the real-machine condition that produced deadline
overruns (DDJ-RB ASIO 44.1 kHz/256 frames, two decks loaded,
KEY LOCK on, AUTO SYNC on, faders up: p99 3.81 ms, 119 deadline
misses, while 90 s of silence had none) as an offline chain:
DeviceCallback scans + 48k->44.1k SRC + Engine.render, plus
render-only breakdowns by condition.

Timing numbers belong to whatever host runs this script. They
are NOT the user's PC: no GUI/GIL contention, no driver, no OS
audio scheduling. They rank code paths; they cannot certify a
real-time deadline. No audio/MIDI device is opened.
"""
import os, sys, time, cProfile, pstats, io
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
import engine as E

rng = np.random.default_rng(7)
RATE = E.RATE
def make_audio(seconds=60, seed=1):
    r = np.random.default_rng(seed)
    t = np.arange(seconds * RATE) / RATE
    sig = np.zeros((len(t), 2))
    for ch in range(2):
        s = (0.30*np.sin(2*np.pi*55*t + ch) + 0.22*np.sin(2*np.pi*110*t)
             + 0.15*np.sin(2*np.pi*220*t + 0.5*ch)
             + 0.10*np.sin(2*np.pi*440*t*(1+0.001*np.sin(2*np.pi*0.5*t)))
             + 0.06*np.sin(2*np.pi*1320*t + ch))
        beat = (np.mod(t, 60/128) < 0.01) * 0.4 * np.exp(-np.mod(t, 60/128)*80)
        noise = r.standard_normal(len(t)) * 0.03
        sig[:, ch] = s + beat + noise
    return np.clip(sig, -0.95, 0.95).astype(np.float32)

AUDIO = [make_audio(seed=1), make_audio(seed=2)]

def make_engine(decks_playing=2, rate_a=130.4/128, rate_b=130.4/126,
                key_lock=True, sync=True, eq=False, filt=False, cue=True):
    eng = E.Engine()
    for i in range(2):
        tr = E.Track(path=f"t{i}", audio=AUDIO[i], peaks=np.zeros(10),
                     bpm=128.0 if i == 0 else 126.0, confidence=0.9,
                     beat_offset=0, beat_confidence=0.9)
        d = eng.decks[i]
        d['track'] = tr
        d['position'] = 48000 * 5
        d['playing'] = i < decks_playing
        d['rate'] = rate_a if i == 0 else rate_b
        d['key_lock'] = key_lock
        d['sync'] = sync and i == 1
        if eq:
            d['eq_low'], d['eq_mid'], d['eq_high'] = 1.4, 0.7, 1.2
        if filt:
            d['filter'] = 0.35
    eng.cue_decks = {0, 1} if cue else set()
    return eng

def stats(times):
    a = np.array(times) * 1000
    return (f"median {np.median(a):.3f} mean {a.mean():.3f} p90 {np.percentile(a,90):.3f} "
            f"p99 {np.percentile(a,99):.3f} max {a.max():.3f} >5.8ms {(a>5.805).sum()}/{len(a)}")

def bench_render(label, eng, frames=279, n=3000):
    cue = np.zeros((frames, 2), np.float32)
    for _ in range(200):
        eng.render(frames, cue)
    times = []
    for _ in range(n):
        t0 = time.perf_counter()
        eng.render(frames, cue)
        times.append(time.perf_counter() - t0)
    print(f"{label:46s} {stats(times)}")
    return times

print("== engine.render only, 279 frames @48k (one 256-frame 44.1k callback) ==")
bench_render("silence (stopped)", make_engine(decks_playing=0))
bench_render("1 deck unity keylock ON", make_engine(1, rate_a=1.0))
bench_render("1 deck rate1.019 keylock ON (WSOLA)", make_engine(1))
bench_render("1 deck rate1.019 keylock OFF", make_engine(1, key_lock=False))
bench_render("2 decks WSOLA sync cue", make_engine(2))
bench_render("2 decks WSOLA sync no-cue", make_engine(2, cue=False))
bench_render("2 decks keylock OFF sync cue", make_engine(2, key_lock=False))
bench_render("2 decks WSOLA + EQ + FILTER", make_engine(2, eq=True, filt=True))
bench_render("2 decks unity keylock ON", make_engine(2, rate_a=1.0, rate_b=1.0))

print("\n== full chain: DeviceCallback scans + SRC 48k->44.1k + render, 256x4 ==")
from app import _NativeRateCallback
from audio_diagnostics import DeviceCallback, AudioTelemetry

class Owner:
    diagnostic_original = None
    def __init__(self, eng):
        self.engine = eng
        self.audio_telemetry = AudioTelemetry()
        self.audio_cue_telemetry = AudioTelemetry()

def bench_full(label, eng, n=3000):
    def cb(outdata, frames, ti, st):
        cue = np.zeros((frames, 2), np.float32)
        master = eng.render(frames, cue)
        outdata[:, 0:2] = master
        outdata[:, 2:4] = cue
    src = _NativeRateCallback(cb, 48000, 44100, 4)
    meter = AudioTelemetry()
    dev = DeviceCallback(src, Owner(eng), 44100)
    out = np.zeros((256, 4), np.float32)
    for _ in range(200):
        dev(out, 256, None, None)
    times = []
    for _ in range(n):
        t0 = time.perf_counter()
        dev(out, 256, None, None)
        times.append(time.perf_counter() - t0)
    print(f"{label:46s} {stats(times)}")

bench_full("full silence", make_engine(decks_playing=0))
bench_full("full 2 decks WSOLA sync cue", make_engine(2))
bench_full("full 2 decks keylock OFF", make_engine(2, key_lock=False))
bench_full("full 2 decks unity", make_engine(2, rate_a=1.0, rate_b=1.0))

print("\n== SRC alone (silence callback) ==")
def bench_src():
    def cb(outdata, frames, ti, st):
        outdata[:] = 0.1
    src = _NativeRateCallback(cb, 48000, 44100, 4)
    out = np.zeros((256, 4), np.float32)
    for _ in range(200): src(out, 256, None, None)
    times = []
    for _ in range(3000):
        t0 = time.perf_counter(); src(out, 256, None, None)
        times.append(time.perf_counter() - t0)
    print(f"{'SRC only 256x4':46s} {stats(times)}")
bench_src()

print("\n== cProfile full 2-deck WSOLA, 2000 callbacks ==")
eng = make_engine(2)
def cb(outdata, frames, ti, st):
    cue = np.zeros((frames, 2), np.float32)
    master = eng.render(frames, cue)
    outdata[:, 0:2] = master; outdata[:, 2:4] = cue
src = _NativeRateCallback(cb, 48000, 44100, 4)
out = np.zeros((256, 4), np.float32)
for _ in range(200): src(out, 256, None, None)
pr = cProfile.Profile(); pr.enable()
for _ in range(2000): src(out, 256, None, None)
pr.disable()
s = io.StringIO(); ps = pstats.Stats(pr, stream=s).sort_stats("cumulative")
ps.print_stats(28); print(s.getvalue())
