"""CI-only comparison of the frozen and current streaming output converter.

No GUI, hardware import, device inventory, stream, or playback. Allocation
figures are Python/NumPy tracemalloc peaks, not total native memory or RSS.
"""
import json
import os
from pathlib import Path
import platform
import sys
import time
import tracemalloc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        raise SystemExit('Run only on the isolated CI host.')
    from startup_guard import install, snapshot
    install()
    import numpy as np
    from engine import Engine, Track, RATE
    from tools.profile_audio_offline import load_converter
    sys.path.insert(0, str(ROOT / 'tests'))
    from reference_output_src import ReferenceRateCallback
    current = load_converter()
    audio = np.random.default_rng(1208).uniform(-.25, .25, (12*RATE, 4)).astype('float32')
    track = Track('generated SRC CPU probe', audio[:, :2].copy(), np.zeros(1), 120, 1)

    def run(cls, frames, channels, full_chain, blocks=400):
        eng = Engine()
        eng.auto_sync = False
        eng.cue_decks = {0, 1}
        for deck in (0, 1):
            eng.command('load', deck, track)
            eng.command('tempo', deck, .95 if deck == 0 else 1.05)
            eng.command('play', deck, True)
        position = 0
        def source(out, n, *_):
            nonlocal position
            if full_chain:
                cue = np.empty((n, 2), np.float32)
                out[:, :2] = eng.render(n, cue)
                out[:, 2:] = cue
            else:
                out[:] = audio[position:position+n, :channels]
            position += n
        cb = cls(source, RATE, 44100, channels)
        out = np.empty((frames, channels), np.float32)
        for _ in range(20):
            cb(out, frames, None, None)
        elapsed = []
        for i in range(blocks):
            if full_chain and i % 4 == 0:
                for deck in (0, 1):
                    eng.command('filter', deck, .35 if (i//4) % 2 else .65)
                    eng.command('eq_low', deck, .3 if (i//4) % 2 else .6)
                eng.command('cross', None, .2 if (i//4) % 2 else .8)
            start = time.perf_counter_ns()
            cb(out, frames, None, None)
            elapsed.append((time.perf_counter_ns()-start)/1e6)
        assert np.isfinite(out).all() and np.max(np.abs(out)) > 0
        tracemalloc.start()
        try:
            for _ in range(5):
                cb(out, frames, None, None)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        budget = frames / 44100 * 1000
        return dict(frames=frames, channels=channels, full_chain=full_chain,
                    blocks=blocks, mean_ms=float(np.mean(elapsed)),
                    p99_ms=float(np.percentile(elapsed,99)), max_ms=max(elapsed),
                    cpu_budget_exceeded=sum(x > budget for x in elapsed),
                    traced_peak_bytes=peak, source_frames=position)

    versions = {'reference_69578f4': ReferenceRateCallback, 'optimized': current}
    cases = [(64,4,False), (256,2,False), (256,4,False), (512,4,False),
             (1024,4,False), (256,4,True), (512,4,True)]
    results = []
    for repeat in range(3):
        order = list(versions) if repeat % 2 == 0 else list(reversed(versions))
        for args in cases:
            for name in order:
                results.append(dict(implementation=name, repeat=repeat, **run(versions[name], *args)))
    access = snapshot()
    assert access == dict(active=True, blocked_attempts=[], loaded_modules=[])
    report = dict(scope='offline synthetic CPU; no device/GUI/recording; not hardware deadline certification',
                  memory_scope='tracemalloc peak during 5 calls; excludes untraced native allocations',
                  python=platform.python_version(), platform=platform.platform(),
                  checkout_sha=os.environ.get('GITHUB_SHA'),
                  source_sha=os.environ.get('MIXABLE_SOURCE_SHA'), cases=results, device_access=access)
    dest = ROOT / 'artifacts/cpu/output-src.json'
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(report, indent=2),encoding='utf-8')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
