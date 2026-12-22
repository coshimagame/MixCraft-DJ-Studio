"""Beep mitigation: evidence-gated late-callback crossfade + paint stagger.

2026-12-17 real-machine report: a loud short beep after PR #29/#30.
Offline checks found no tone generation in the DSP chain (see
BEEP_2026-12-17.md). PR #31 review (GPT ASTRA) showed the first
version's unconditional fade-to-zero created its own step (constant
0.5 -> 0 at the block head; a second step when a 64/128-frame block
truncated the 5 ms ramp), and that a late start alone does not prove
the DAC repeated/dropped a block. The crossfade now requires
output_underflow evidence, starts from the previous block's last
frame, continues across short blocks, and the DAC clock / status
detail are recorded separately from the wall-clock start gap.
"""
import os
from types import SimpleNamespace

import numpy as np
import pytest

from audio_diagnostics import AudioTelemetry, DeviceCallback

UNDERFLOW = SimpleNamespace(output_underflow=True)


def _owner():
    return SimpleNamespace(audio_telemetry=AudioTelemetry())


def _late(owner, frames, rate=44100):
    owner.audio_telemetry.previous_start -= 3 * frames / rate


def test_on_time_block_is_bit_exact_and_unfaded():
    owner = _owner()
    cb = DeviceCallback(lambda out, *a: out.fill(0.5), owner, 44100)
    out = np.zeros((512, 4), dtype=np.float32)
    cb(out, 512, None, None)
    assert np.all(out == np.float32(0.5))
    assert owner.audio_telemetry.late_fades == 0
    assert owner.audio_telemetry.late_callbacks == 0


def test_late_without_underflow_is_recorded_not_faded():
    # Time evidence alone must not mute: the old fade turned a
    # constant 0.5 into a 0.5 step at the block head.
    owner = _owner()
    cb = DeviceCallback(lambda out, *a: out.fill(0.5), owner, 44100)
    out = np.zeros((512, 4), dtype=np.float32)
    cb(out, 512, object(), None)
    _late(owner, 512)
    cb(out, 512, object(), None)
    meter = owner.audio_telemetry
    assert meter.late_callbacks == 1
    assert meter.late_fades == 0
    assert np.all(out == np.float32(0.5))
    assert meter.snapshot()['late_callbacks'] == 1


@pytest.mark.parametrize('frames', [512, 128, 64])
def test_late_underflow_crossfades_from_previous_frame_across_blocks(frames):
    owner = _owner()
    state = {'value': 0.5}
    cb = DeviceCallback(lambda out, *a: out.fill(state['value']), owner, 44100)
    blocks = []
    out = np.zeros((frames, 4), dtype=np.float32)
    cb(out, frames, object(), None)
    blocks.append(out.copy())
    state['value'] = -0.5
    _late(owner, frames)
    out = np.zeros((frames, 4), dtype=np.float32)
    cb(out, frames, object(), UNDERFLOW)
    blocks.append(out.copy())
    for _ in range(8):  # ramp continues over following short blocks
        out = np.zeros((frames, 4), dtype=np.float32)
        cb(out, frames, object(), None)
        blocks.append(out.copy())
    joined = np.concatenate(blocks)[:, 0]
    assert owner.audio_telemetry.late_fades == 1
    assert blocks[1][0, 0] == np.float32(0.5)  # head continuous
    # No step anywhere: ramp slope bounds the per-sample change.
    assert np.max(np.abs(np.diff(joined))) < 0.01
    assert joined[-1] == np.float32(-0.5)


def test_post_fade_output_peak_is_the_actual_faded_peak():
    owner = _owner()
    values = [0.5, 0.9]
    cb = DeviceCallback(
        lambda out, *a: out.fill(values.pop(0) if values else 0.9),
        owner, 44100)
    out = np.zeros((64, 2), dtype=np.float32)
    cb(out, 64, object(), None)
    _late(owner, 64)
    out = np.zeros((64, 2), dtype=np.float32)
    cb(out, 64, object(), UNDERFLOW)
    # Only the first 64 ramp samples ran, so the audible peak is the
    # faded block's own maximum, not the pre-fade 0.9.
    assert owner.audio_telemetry.output_peak == pytest.approx(
        float(out.max()), abs=1e-7)
    assert owner.audio_telemetry.output_peak < 0.9


def test_slightly_late_block_is_not_faded():
    owner = _owner()
    cb = DeviceCallback(lambda out, *a: out.fill(0.5), owner, 44100)
    out = np.zeros((512, 4), dtype=np.float32)
    cb(out, 512, None, None)
    owner.audio_telemetry.previous_start -= 0.5 * 512 / 44100
    cb(out, 512, object(), UNDERFLOW)
    assert owner.audio_telemetry.late_callbacks == 0
    assert owner.audio_telemetry.late_fades == 0
    assert np.all(out == np.float32(0.5))


def test_dac_clock_and_status_detail_recorded_separately():
    owner = _owner()
    cb = DeviceCallback(lambda out, *a: out.fill(0.1), owner, 44100)
    out = np.zeros((512, 2), dtype=np.float32)
    cb(out, 512, SimpleNamespace(outputBufferDacTime=100.0), None)
    _late(owner, 512)
    dac = 100.0 + 512 / 44100 + 0.034
    cb(out, 512, SimpleNamespace(outputBufferDacTime=dac), UNDERFLOW)
    event = owner.audio_telemetry.snapshot()['start_gap_history']['events'][-1]
    assert event['dac_extra_gap_ms'] == pytest.approx(34.0, abs=0.01)
    assert event['dac_at_seconds'] == pytest.approx(dac - 100.0, abs=1e-6)
    assert event['status_detail']['output_underflow'] is True
    assert event['status_detail']['output_overflow'] is False


def test_stopped_deck_seek_paints_and_playing_deck_paints_next_tick(tmp_path):
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    pytest.importorskip('PySide6')
    import soundfile as sf
    from PySide6.QtWidgets import QApplication
    import app as appmod
    from engine import RATE, load_track

    qapp = QApplication.instance() or QApplication([])
    try:
        win = appmod.Window(audio=False)
    except Exception as exc:
        pytest.skip(f'Window cannot be built here: {exc}')
    try:
        t = np.arange(int(6 * RATE)) / RATE
        audio = np.column_stack([np.sin(2 * np.pi * 440 * t)] * 2)
        path = tmp_path / 'tone.wav'
        sf.write(path, (audio * 0.2).astype('float32'), RATE)
        win.loaded(0, load_track(str(path)), '')
        win.tick()
        wave = win.decks[0].wave
        paints = []
        wave.update = lambda *a: paints.append(wave.position)

        # Stopped deck, one-off seek on a non-stagger tick: the final
        # position must paint immediately, not be consumed silently.
        win.engine.decks[0]['playing'] = False
        win.engine.decks[0]['position'] = 123456
        win._wave_tick = 0  # deck 0 would be skipped by stagger parity
        win.tick()
        assert paints and paints[-1] == 123456

        # Playing deck on a skipped tick: position stays unconsumed
        # and the next tick paints it.
        paints.clear()
        win.engine.decks[0]['playing'] = True
        win.engine.decks[0]['position'] = 234567
        win._wave_tick = 0
        win.tick()  # _wave_tick -> 1, deck 0 parity skips the wave paint
        # (the playing-state toggle itself repaints once, still at the
        # old position; the new position must not be consumed)
        assert paints == [123456]
        assert wave.position == 123456
        win.tick()  # parity paints
        assert paints == [123456, 234567]
    finally:
        win.close()
        qapp.processEvents()
