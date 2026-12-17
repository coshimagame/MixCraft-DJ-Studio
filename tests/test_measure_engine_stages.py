"""P0-2 fast invariant subset of tools/measure_engine_stages.py.

The full harness is a measurement tool (minutes, host timing); this
file pins the invariants it established, headless and engine-only,
in well under a minute:

- raw unity path (key lock on or off, rate 1.0) is bit-exact vs the
  source for every signal at or below the 0.90 soft-limiter knee,
  and only the limiter changes near-full-scale material;
- no NaN/Inf and no |x|>1 at EQ/filter extremes or stretched rates;
- block-size invariance: 256-frame, 512-frame and one-long-block
  renders agree (bit-exact except the resample path's float rounding);
- KEY LOCK holds pitch, resample scales it, at 0.92 and 1.08;
- L/R crosstalk is exactly zero in the silent channel;
- MASTER/CUE separation matrix matches the analytic pre-fader
  expectation for all 48 combinations;
- SYNC engage lands phase error at ~0 and the untrusted-grid
  fallback never shifts position;
- position accounting is exact (no sample drop/dup) at rate stages.

Timing assertions are deliberately absent: host/VM numbers are not
the user's PC and must not gate CI.
"""
import importlib.util
from pathlib import Path

import numpy as np
import pytest

from engine import RATE

TOOL = Path(__file__).resolve().parents[1] / 'tools' / \
    'measure_engine_stages.py'
spec = importlib.util.spec_from_file_location('measure_engine_stages',
                                              TOOL)
mes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mes)

SIGNALS = mes.make_signals(seconds=6.0)
STAGE = {s['name']: s for s in mes.STAGES}
START = RATE
FRAMES = RATE * 2


def render(signal, stage_name, block=512, frames=FRAMES):
    e = mes.single_deck_engine(SIGNALS[signal], STAGE[stage_name], START)
    y, _ = mes.render_blocks(e, frames, block)
    return y, e


@pytest.mark.parametrize('signal', ['silence', 'sine440', 'sine1000',
                                    'sweep', 'impulse', 'lr_independent',
                                    'tiny', 'left_only', 'right_only'])
@pytest.mark.parametrize('stage', ['raw_keylock_on', 'raw_keylock_off'])
def test_raw_unity_bit_exact_below_limiter_knee(signal, stage):
    y, _ = render(signal, stage)
    np.testing.assert_array_equal(
        y, SIGNALS[signal][START:START + FRAMES])


def test_raw_near_full_scale_only_soft_limiter_changes_it():
    y, _ = render('near_full_scale', 'raw_keylock_on')
    src = SIGNALS['near_full_scale'][START:START + FRAMES]
    # Untouched at/below the 0.90 knee, compressed above it, and the
    # limiter asymptote keeps |out| <= 0.98.
    below = np.abs(src) <= 0.90
    np.testing.assert_array_equal(y[below], src[below])
    assert np.max(np.abs(y)) <= 0.98
    assert np.max(np.abs(y - src)) > 0.01  # knee really engaged


@pytest.mark.parametrize('stage', ['eq_all_kill', 'eq_all_max',
                                   'filter_0.00', 'filter_1.00',
                                   'keylock_0.92', 'keylock_1.08',
                                   'resample_0.92', 'resample_1.08'])
@pytest.mark.parametrize('signal', ['sine440', 'noise', 'impulse',
                                    'near_full_scale'])
def test_no_nan_or_hard_clip(stage, signal):
    y, _ = render(signal, stage)
    assert np.isfinite(y).all()
    assert np.max(np.abs(y)) <= 0.98 + 1e-6


@pytest.mark.parametrize('stage', ['raw_keylock_on', 'eq_mid_max',
                                   'filter_0.25', 'filter_0.75',
                                   'keylock_0.92', 'keylock_1.08',
                                   'resample_0.92', 'resample_1.08'])
def test_block_size_invariance(stage):
    y512, _ = render('lr_independent', stage, block=512)
    y256, _ = render('lr_independent', stage, block=256)
    ylong, _ = render('lr_independent', stage, block=FRAMES)
    # Resample index arithmetic rounds differently per block size;
    # everything else measured bit-exact. 1e-6 covers both with
    # orders of magnitude to spare (observed resample diff ~3e-8).
    assert np.max(np.abs(y256 - y512)) < 1e-6
    assert np.max(np.abs(ylong - y512)) < 1e-6


@pytest.mark.parametrize('rate', [0.92, 1.08])
def test_keylock_holds_pitch_resample_scales_it(rate):
    y, _ = render('sine440', f'keylock_{rate}')
    assert abs(mes.peak_freq(y[RATE // 2:, 0]) - 440.0) / 440.0 < 0.005
    y, _ = render('sine440', f'resample_{rate}')
    expected = 440.0 * rate
    assert abs(mes.peak_freq(y[RATE // 2:, 0]) - expected) / expected \
        < 0.005


@pytest.mark.parametrize('stage', ['raw_keylock_on', 'eq_mid_max',
                                   'filter_0.75', 'keylock_1.08',
                                   'resample_0.92'])
def test_no_lr_crosstalk(stage):
    y, _ = render('left_only', stage)
    assert not y[:, 1].any()
    y, _ = render('right_only', stage)
    assert not y[:, 0].any()


@pytest.mark.parametrize('stage', ['keylock_0.92', 'keylock_1.08',
                                   'resample_0.92', 'resample_1.08'])
def test_position_accounting_exact(stage):
    _, e = render('impulse', stage)
    rate = STAGE[stage]['rate']
    assert e.decks[0]['position'] - START == pytest.approx(
        FRAMES * rate, abs=1e-6)


def test_cue_matrix_matches_prefader_expectation():
    cue = mes.measure_cue_matrix()
    assert len(cue['rows']) == 48
    assert cue['max_abs_error'] < 1e-6
    # Cue follows gain, ignores the crossfader-side master, and a
    # paused monitored deck contributes silence (measured behaviour).
    assert cue['extras']['gain_0.5']['cue_rms_steady'] == \
        pytest.approx(0.5 * 0.5 / np.sqrt(2), rel=0.01)
    assert cue['extras']['gain_0.5']['master_peak'] < 1e-12
    assert cue['extras']['paused_monitored_deck']['cue_peak'] == 0.0


def test_sync_engage_and_fallback():
    sync = mes.measure_sync(SIGNALS)
    eng = sync['engage']
    assert eng['sync_mode'] == 'phase'
    assert eng['slave_rate'] == pytest.approx(120.0 / 124.0)
    assert abs(eng['phase_error_after_frames']) < 1.0
    assert sync['untrusted_grid']['sync_mode'] == 'tempo'
    assert sync['untrusted_grid']['position_unchanged']
    assert sync['auto_sync_start']['sync_mode'] == 'phase'
    assert abs(sync['auto_sync_start']['phase_error_frames']) < 1.0


def test_two_deck_crossfader_gains_and_limiter():
    rows = mes.measure_two_decks(SIGNALS, frames=RATE * 2)
    sine = {(r['signal'], r['cross']): r for r in rows}
    centre = sine[('sine440', 0.5)]
    assert centre['amp_440'] == pytest.approx(0.5 / np.sqrt(2), rel=1e-3)
    assert centre['amp_660'] == pytest.approx(0.25 / np.sqrt(2), rel=1e-3)
    assert sine[('sine440', 0.0)]['amp_660'] < 1e-9
    assert sine[('sine440', 1.0)]['amp_440'] < 1e-9
    both = [r for r in rows
            if r['signal'] == 'near_full_scale_both_decks_identical'][0]
    assert both['peak'] <= 0.98 + 1e-6
    assert both['clip_count'] == 0
    assert both['soft_limit_count'] > 0


def test_silence_stays_silent_every_stage():
    for stage in STAGE:
        y, _ = render('silence', stage, frames=RATE // 2)
        assert not y.any(), stage
