"""P0-2 F1–F3: real render path, synthetic inputs, no audio backend."""
import json
import os
from pathlib import Path

import numpy as np
import pytest

from engine import Engine, RATE, STRETCH_HOP, _TimeStretcher
from tools import measure_engine_stages as mes


def tones(n, right=1000):
    t = np.arange(n) / RATE
    return (0.5 * np.sin(2 * np.pi * t[:, None] * [440, right])).astype('float32')


@pytest.mark.parametrize('start,loop', [(23, None), (998, None), (497, (100, 500))])
def test_unoverlapped_first_hop_is_pcm_including_tiny_callbacks(start, loop):
    audio = tones(1000)
    st = _TimeStretcher()
    st.read(audio, .87, 1000, None)
    st.reset(start)
    y = np.concatenate([st.read(audio, 1.08, n, loop) for n in (1, 3, 4, STRETCH_HOP - 8)])
    idx = np.arange(start, start + len(y))
    if loop:
        idx = loop[0] + (idx - loop[0]) % (loop[1] - loop[0])
    expected = np.zeros_like(y)
    expected[idx < len(audio)] = audio[idx[idx < len(audio)]]
    np.testing.assert_array_equal(y, expected)


def test_muse_click_measurements():
    signals = {'sine440': tones(12 * RATE, 440)}
    events = mes.measure_discontinuities(signals)
    paths = {k: v for k, v in events.items() if k.startswith(('tempo_', 'keylock_'))}
    sync = mes.measure_sync(signals)
    engage, lock = sync['engage'], sync['phase_lock_tempo_plus2pct']
    if os.environ.get('MIXABLE_CI_EVIDENCE'):
        target = Path('artifacts/cpu/transitions.json')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(dict(paths=paths, sync=sync), allow_nan=False, indent=2),
                          encoding='utf-8')
    assert len(paths) == 4
    for name, row in paths.items():
        assert row['first_block_jump_max'] <= .045, (name, row)
        assert row['nan_inf_count'] == 0 and .49 < row['peak'] < .51
    assert abs(engage['phase_error_after_frames']) < 1
    assert abs(engage['position_shift_frames']) > 1
    assert abs(engage['slave_peak_hz'] - 440) < 1
    assert lock['corrections'] > 0
    assert engage['nan_inf_count'] == lock['nan_inf_count'] == 0
    assert max(engage['engage_boundary_jump'], engage['interior_jump_max'],
               lock['boundary_jump_max'], lock['interior_jump_max']) <= .055


def playing(audio):
    e = Engine()
    e.cross = e._cur['cross'] = 0.0
    e.auto_sync = False
    e.cue_decks = {0}
    e.command('load', 0, mes.make_track(audio))
    e.command('tempo', 0, 1.08)
    e.command('play', 0, True)
    return e


def test_return_to_unity_no_delay_no_source_writes_and_same_cue():
    audio = tones(2 * RATE)
    audio.flags.writeable = False
    def run(sizes):
        e = playing(audio)
        e.render(20000)
        e.command('tempo', 0, 1.0)
        chunks = []
        for n in sizes:
            cue = np.empty((n, 2), np.float32)
            master = e.render(n, cue)
            np.testing.assert_array_equal(master, cue)
            chunks.append(master)
        assert e.frame == 20512 and e.decks[0]['position'] == pytest.approx(22112)
        events = []
        while not e.events.empty():
            events.append(e.events.get())
        assert (events[-1]['action'], events[-1]['frame']) == ('tempo', 20000)
        return np.concatenate(chunks)
    y = run([1, 7, 17, 64, 151, 272])
    np.testing.assert_array_equal(y, run([512]))
    np.testing.assert_array_equal(y[240:], audio[21840:22112])


def test_rapid_reversals_and_manual_jump_do_not_leak_previous_audio():
    audio = tones(2 * RATE, 440)
    audio[RATE:] = 0
    e = playing(audio)
    chunks = [e.render(16401)]
    for i in range(16):
        e.command('key_lock', 0, bool(i % 2))
        chunks.append(e.render(17))
    assert np.max(np.abs(np.diff(np.concatenate(chunks)[:, 0]))) <= .045
    e.command('seek', 0, RATE + 1000)
    np.testing.assert_array_equal(e.render(512), 0)
