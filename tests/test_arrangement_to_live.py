import json

import pytest
import als_writer
from arrangement_to_live import build_plan, convert
from test_perf_als import _make_wav, _base_xml, _arrangement, DONOR_CLIP


def example(folder):
    audio = _make_wav(folder / '曲 01.wav', seconds=66, rate=8000)
    row = dict(filename=audio.name, bytes=audio.stat().st_size, duration=66,
               bpm=120, cue=2, bars=32, fade=8, swap=50, gain=0)
    return dict(format='mixable-arrangement', version=1, tempo=122, lock=True,
                tracks=[row, dict(row, bars=16, fade=32), dict(row, gain=-6)])


def test_editor_plan(tmp_path):
    plan = build_plan(example(tmp_path), tmp_path)
    a, c = plan['clips']['A']
    b, = plan['clips']['B']
    assert (a['offset_beats'], a['end_beats']) == (4, 132)
    assert b['time_beats'] == 96
    assert c['time_beats'] == 128
    assert plan['total_beats'] == 256
    env = plan['envelopes']
    assert dict(env['volume_A'])[112] == pytest.approx(.55 / 2**.5)
    assert dict(env['eq_low_B'])[110] < .001
    assert dict(env['eq_low_B'])[114] == 1
    for points in env.values():
        assert all(x[0] < y[0] for x, y in zip(points, points[1:]))


def test_editor_export_and_no_overwrite(tmp_path):
    data = example(tmp_path)
    project = tmp_path / 'edit.json'
    project.write_text(json.dumps(data))
    base = tmp_path / 'base.als'
    target = tmp_path / 'out.als'
    donor_b = DONOR_CLIP.replace('Id="42"', 'Id="782"')
    source = _base_xml().replace('<ClipSlot><Value></Value>',
                                 f'<ClipSlot><Value>{donor_b}</Value>')
    base.write_bytes(source.encode())
    report = convert(project, tmp_path, base, target)
    assert report['decks'] == {'A': 2, 'B': 1}
    assert report['session_clips'] == report['decks']
    root = als_writer.load_als(target).getroot()
    a, b = als_writer._audio_tracks(root)
    assert len(_arrangement(a).findall('Events/AudioClip')) == 2
    assert len(_arrangement(b).findall('Events/AudioClip')) == 1
    assert 'eq_low_B' in report['envelopes_written']
    for out in [base, target]:
        with pytest.raises(FileExistsError):
            convert(project, tmp_path, base, out)
    assert base.read_bytes() == source.encode()


@pytest.mark.parametrize('patch', [dict(filename='../外.wav'), dict(filename='C:\\x.wav'),
    dict(bytes=1), dict(bars=33), dict(cue=-1), dict(gain=float('nan')), dict(demo=0)])
def test_editor_rejects_unsafe_inputs(tmp_path, patch):
    data = example(tmp_path)
    data['tracks'][0].update(patch)
    with pytest.raises(ValueError):
        build_plan(data, tmp_path)
