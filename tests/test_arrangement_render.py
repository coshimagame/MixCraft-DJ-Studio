"""WAV rendering exercises only synthetic data and regular files."""
from pathlib import Path
import numpy as np
import pytest
import soundfile as sf

import arrangement_render as render
from audio_resampling import convert_audio
from engine import RATE, _TimeStretcher, _soft_limit


def signal(tmp_path, freq=440, seconds=8, sr=48000, mono=False):
    t = np.arange(seconds * sr) / sr
    audio = (.22*np.sin(2*np.pi*freq*t)).astype(np.float32)
    if not mono:
        audio = np.column_stack((audio, -.5*audio))
    path = tmp_path / f"sample{freq}.wav"
    sf.write(path, audio, sr, subtype="FLOAT")
    return audio, dict(path=str(path), title="tone", duration=seconds, bpm=120,
                       start_beats=0, length_beats=seconds*2, cue=0., gain=0, deck="A")


def project(*rows, **opts):
    return dict(format="mixable-arrangement", version=1, lock=True,
                tempo=120, level=1., tracks=list(rows), **opts)


def read(result):
    paths = result["files"]
    tracks = {}
    for key in ("A", "B", "master"):
        assert sf.info(paths[key]).subtype == "FLOAT"
        data, rate = sf.read(paths[key], dtype="float32", always_2d=True)
        assert data.shape == (result["frames"], 2)
        assert rate == result["sample_rate"] == RATE
        assert np.isfinite(data).all()
        tracks[key] = data
    return tracks["A"], tracks["B"], tracks["master"]


def test_common_clock_silence_gaps_split_and_automation(tmp_path):
    tone, r = signal(tmp_path)
    other, s = signal(tmp_path, 550)
    original = Path(r["path"]).read_bytes()
    r.update(start_beats=1.25, length_beats=2.75, cue=.5)
    s.update(deck="B", start_beats=3., length_beats=2., gain=-6.)
    c = dict(r, start_beats=5., length_beats=1.75, cue=.75)
    p = project(r, s, c, envelopes=dict(gain_A=[[0, .5]], volume_A=[[0, .7]], master=[[0, .65]]))
    out = render.render_arrangement(p, tmp_path / "aligned")
    a, b, master = read(out)
    assert len(a) == 162000
    assert not a[:30000].any() and not a[96000:120000].any()
    assert not b[:72000].any() and not b[120000:].any()
    np.testing.assert_allclose(a[30000:96000], tone[24000:90000]*.35, atol=2e-8)
    np.testing.assert_allclose(a[120000:], tone[36000:78000]*.35, atol=2e-8)
    np.testing.assert_allclose(b[72000:120000], other[:48000]*10**(-6/20), atol=2e-8)
    np.testing.assert_allclose(master, (a+b)*.65, atol=2e-8)
    assert Path(r["path"]).read_bytes() == original


@pytest.mark.parametrize("sr", [44100, 48000, 96000])
def test_page_edges_match_whole_conversion_and_no_full_read(tmp_path, sr, monkeypatch):
    x, r = signal(tmp_path, 730, sr=sr, mono=True)
    target = convert_audio(np.repeat(x[:, None], 2, axis=1), sr, RATE)
    calls = []
    prior = sf.SoundFile.read
    def inspect(self, frames=-1, *args, **kwargs):
        calls.append(frames)
        assert 0 < frames <= 2*render._PAGE + 512
        return prior(self, frames, *args, **kwargs)
    with monkeypatch.context() as guard:
        guard.setattr(sf.SoundFile, "read", inspect)
        result = render.render_arrangement(project(r), tmp_path / "pages")
    assert len(calls) > 5
    a, b, master = read(result)
    np.testing.assert_array_equal(a, target)
    np.testing.assert_array_equal(master, a)
    assert not b.any()


def test_key_lock_window_matches_whole_stretcher_and_interval(tmp_path):
    x, r = signal(tmp_path, 440, seconds=4)
    p = project(r)
    p["tempo"] = 126
    result = render.render_arrangement(p, tmp_path / "full")
    a, b, master = read(result)
    expected = _TimeStretcher().read(x, 1.05, len(a), None)
    np.testing.assert_array_equal(a, expected)
    np.testing.assert_array_equal(master, a)
    assert not b.any()
    spec = np.abs(np.fft.rfft(a[RATE:2*RATE, 0]))
    assert abs(int(spec.argmax()) - 440) <= 2
    short = render.render_arrangement(p, tmp_path / "region", 2.25, 5.8)
    selected = read(short)
    lo, hi = [round(t * RATE * 60 / 126) for t in (2.25, 5.8)]
    assert short["frames"] == hi-lo
    for full, part in zip((a, b, master), selected):
        np.testing.assert_array_equal(part, full[lo:hi])


def test_low_handoff_and_equal_power_crossfade(tmp_path):
    x, a = signal(tmp_path, 40)
    b = dict(a, start_beats=8, deck="B", fade_in_beats=8, swap=50)
    a["fade_out_beats"] = 8
    p = project(a, b)
    bass_a, bass_b, master = read(render.render_arrangement(p, tmp_path / "swap"))
    np.testing.assert_array_equal(master, _soft_limit(bass_a + bass_b))
    b["swap"] = None
    raw_a, raw_b, _ = read(render.render_arrangement(p, tmp_path / "plain"))
    midpoint = 6 * RATE + 300
    assert raw_a[midpoint, 0] == pytest.approx(x[midpoint, 0] * np.cos(np.pi/4 + 300*np.pi/(8*RATE)), abs=2e-5)
    early = slice(int(4.75*RATE), 5*RATE)
    late = slice(7*RATE, int(7.25*RATE))
    assert np.linalg.norm(bass_b[early]) < .3 * np.linalg.norm(raw_b[early])
    assert np.linalg.norm(bass_a[late]) < .3 * np.linalg.norm(raw_a[late])
    short = read(render.render_arrangement(project(a, dict(b, swap=50)), tmp_path / "part", 10., 16.))
    for full, part in zip((bass_a, bass_b, master), short):
        np.testing.assert_array_equal(part, full[5*RATE:8*RATE])


def test_float_stems_retain_headroom_with_master_limited(tmp_path):
    x, r = signal(tmp_path, 550, seconds=1)
    p = project(r, dict(r, deck="B"), envelopes=dict(gain_A=[[0, 2]], volume_A=[[0, 2]]))
    r["gain"] = 6
    result = render.render_arrangement(p, tmp_path / "hot")
    a, b, master = read(result)
    assert result["peaks"]["A"] > 1 and result["warnings"]
    assert np.max(np.abs(master)) <= np.float32(.98)
    np.testing.assert_array_equal(master, _soft_limit(a+b))


def test_failed_writes_clean_only_new_files(tmp_path):
    x, r = signal(tmp_path, seconds=2)
    p = project(r)
    folder = tmp_path / "existing"
    folder.mkdir()
    sentinel = folder / "Deck-B.wav"
    sentinel.write_bytes(b"do not overwrite")
    with pytest.raises(FileExistsError):
        render.render_arrangement(p, folder)
    assert list(folder.iterdir()) == [sentinel] and sentinel.read_bytes() == b"do not overwrite"
    r.update(duration=8, length_beats=16)
    with pytest.raises(ValueError, match="actual"):
        render.render_arrangement(p, tmp_path / "bad_duration")
    assert not list((tmp_path / "bad_duration").iterdir())


@pytest.mark.parametrize("bad", ["tempo", "warp", "empty", "range"])
def test_explicitly_reject_unsupported_cases(tmp_path, bad):
    _, r = signal(tmp_path, seconds=4)
    p = project(r)
    if bad == "tempo":
        p["envelopes"] = {"tempo": [(0, 120), (1, 122)]}
    elif bad == "warp":
        r["warp_points"] = [(0., 0.), (1., 3.), (4., 8.)]
    with pytest.raises(ValueError):
        render.render_arrangement(p, tmp_path / "invalid", 1, {"empty": 1, "range": 11}.get(bad))
    assert not (tmp_path / "invalid").exists()
