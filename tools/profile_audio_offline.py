"""CI-only CPU measurements; no GUI, device discovery, stream, or playback.

Run before/after on the same runner. These timings exclude OS scheduling and
physical I/O, so they cannot certify a real-time deadline or kernel safety.
"""
import ast
import cProfile
import json
import math
import os
from pathlib import Path
import platform
import pstats
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def load_converter():
    """Load only the converter class; callers install their import guard first."""
    import numpy as np
    from numpy.lib.stride_tricks import sliding_window_view
    tree = ast.parse((ROOT / 'app.py').read_text(encoding='utf-8-sig'))
    node = next(n for n in tree.body if isinstance(n, ast.ClassDef)
                and n.name == '_NativeRateCallback')
    ns = {'np': np, 'math': math, 'time': time, 'sliding_window_view': sliding_window_view}
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'app.py', 'exec'), ns)
    return ns['_NativeRateCallback']


def main():
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        raise SystemExit('This benchmark runs only on the isolated CI host.')
    from startup_guard import install, snapshot
    install()  # Before numpy/engine or any application dependency.
    import numpy as np
    import engine
    sys.path.insert(0, str(ROOT / 'tests'))
    from reference_wsola import ReferenceOnePole, ReferenceTimeStretcher
    # Compile only the pure converter, without importing app or Qt.
    converter = load_converter()
    t = np.arange(12 * engine.RATE) / engine.RATE
    rng = np.random.default_rng(1207)
    audio = np.column_stack((.2*np.sin(2*np.pi*440*t) + .04*rng.standard_normal(len(t)),
                             .2*np.sin(2*np.pi*997*t) + .04*rng.standard_normal(len(t)))).astype('float32')
    track = engine.Track('generated CPU probe', audio, np.zeros(1), 120, 1)

    def run_case(rate, frames, stretch, moving=False, blocks=600, profile=None):
        eng = engine.Engine()
        eng.auto_sync = False
        eng.cue_decks = {0, 1}
        for deck in (0, 1):
            eng.command('load', deck, track)
            eng.command('tempo', deck, (.95 if deck == 0 else 1.05) if stretch else 1)
            eng.command('play', deck, True)
        def render(out, n, info, status):
            cue = np.empty((n, 2), np.float32)
            out[:, :2] = eng.render(n, cue)
            out[:, 2:] = cue
        callback = converter(render, engine.RATE, rate, 4) if rate != engine.RATE else render
        out = np.empty((frames, 4), np.float32)
        for _ in range(40):
            callback(out, frames, None, None)
        elapsed = []
        if profile is not None:
            profile.enable()
        for i in range(blocks):
            if moving and i % 4 == 0:
                for deck in (0, 1):
                    eng.command('filter', deck, .35 if (i // 4) % 2 else .65)
                    eng.command('eq_low', deck, .3 if (i // 4) % 2 else .6)
                eng.command('cross', None, .2 if (i // 4) % 2 else .8)
            start = time.perf_counter_ns()
            callback(out, frames, None, None)
            elapsed.append((time.perf_counter_ns() - start) / 1e6)
        if profile is not None:
            profile.disable()
        assert np.isfinite(out).all()
        assert all(d['position'] > 0 for d in eng.decks)
        budget = frames / rate * 1000
        return dict(output_rate=rate, frames=frames, decks=2, key_lock=True, tempo_changed=stretch,
                    moving_controls=moving, blocks=blocks, budget_ms=budget,
                    mean_ms=float(np.mean(elapsed)), p50_ms=float(np.percentile(elapsed, 50)),
                    p99_ms=float(np.percentile(elapsed, 99)), max_ms=max(elapsed),
                    cpu_budget_exceeded=sum(value > budget for value in elapsed))

    cases = [(48000, 256, False, False), (48000, 256, True, False),
             (48000, 512, True, False), (44100, 256, True, False),
             (44100, 512, True, False), (44100, 256, True, True)]
    current = engine._TimeStretcher, engine._OnePole
    versions = {'reference_9bb59ff': (ReferenceTimeStretcher, ReferenceOnePole),
                'optimized': current}
    results = []
    try:
        # Alternate order to reduce warm-up/host-load bias. The source, input,
        # controls and converter are identical; only these two DSP classes vary.
        for repeat in range(3):
            order = list(versions) if repeat % 2 == 0 else list(reversed(versions))
            for case in cases:
                for name in order:
                    engine._TimeStretcher, engine._OnePole = versions[name]
                    results.append(dict(implementation=name, repeat=repeat, **run_case(*case)))
    finally:
        engine._TimeStretcher, engine._OnePole = current
    profile = cProfile.Profile()
    run_case(44100, 256, True, True, blocks=300, profile=profile)
    hot = []
    for (file, line, name), (primitive, calls, own, cumulative, callers) in sorted(
            pstats.Stats(profile).stats.items(), key=lambda entry: entry[1][2], reverse=True)[:20]:
        hot.append(dict(file=Path(file).name, line=line, name=name, calls=calls,
                        own_ms=own*1000, cumulative_ms=cumulative*1000))
    access = snapshot()
    assert access == dict(active=True, blocked_attempts=[], loaded_modules=[])
    report = dict(scope='offline synthetic CPU only; no GUI, hardware, playback, or deadline certification',
                  python=platform.python_version(), platform=platform.platform(),
                  checkout_sha=os.environ.get('GITHUB_SHA'),
                  source_sha=os.environ.get('MIXABLE_SOURCE_SHA'), cases=results, hot_functions=hot,
                  device_access=access)
    dest = ROOT / 'artifacts/cpu/audio-cpu.json'
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
