"""Model and edits use disposable synthetic sources only."""
from copy import deepcopy
import json

import numpy as np
import pytest
import soundfile as sf
from arrangement import Timeline, analyze, arrange, open_project, FolderRequired
from arrangement_to_live import build_plan
from library import cues_to_clip_plan
from test_arrangement_to_live import legacy, timeline


def tracks(tmp_path):
    path = tmp_path/'grid.wav'
    t = np.arange(8000*180)/8000
    sf.write(path, .4*np.sin(2*np.pi*130*t)*np.exp(-8*(t%.5)), 8000)
    return [dict(path=str(path), duration=180, bpm=120, cue=0., camelot=k,
                 downbeat_known=True, confidence=.95, title=k) for k in ('8A','4A','9A')]


def test_auto_routes_and_history(tmp_path):
    source = tracks(tmp_path)
    original = deepcopy(source)
    data = arrange(source, reorder=True)
    assert source == original
    assert [t['title'] for t in data['tracks']] == ['8A','9A','4A']
    assert [t['start_beats'] for t in data['tracks']] == [0,232,464]
    model = Timeline(data)
    model.regenerate(bars=16,swap=25)
    assert model.data['tracks'][1]['fade_in_beats']==64
    model.undo()
    assert model.data == data
    model.redo()
    assert model.data['tracks'][1]['swap']==25
    model.split(0,40)
    assert model.data['tracks'][1]['cue']==20
    model.duplicate(1)
    model.undo()
    model.update(0,gain=-3.)
    assert not model.future
    before = deepcopy(model.data)
    with pytest.raises(ValueError):
        model.update(0,start_beats=32)
    assert model.data == before


def test_warp_split_and_absolute_automation(tmp_path):
    data = arrange(tracks(tmp_path)[:1])
    data['tracks'][0]['warp_points'] = [[0,0],[70,120],[180,360]]
    m = Timeline(data)
    m.point('eq_low_A', 120, .2)
    m.split(0,120)
    a,b = m.data['tracks']
    assert a['warp_points'][-1] == (70,120)
    assert b['cue'] == 70 and b['warp_points'] == [(70,140),(180,380)]
    assert dict(m.data['envelopes']['eq_low_A'])[120] == .2
    with pytest.raises(ValueError):
        m.regenerate()
    m.point('eq_low_A',120,None)
    m.undo()
    m.point('filter_B',40,560)
    file = tmp_path/'mix.json'
    m.save(file)
    with pytest.raises(FileExistsError):
        m.save(file)
    loaded, waves = open_project(file)
    assert build_plan(loaded) == build_plan(m.data)
    assert len(waves)==1


def test_journal_and_xml(tmp_path):
    row = tracks(tmp_path)[0]
    path = row['path']
    records = [dict(path=path, bpm=120., title='Imported', cues=[dict(num=0,start=.5)])]
    data,waves = analyze([path],xml_tracks=records)
    assert data[0]['cue']==.5 and len(waves[path])
    assert json.dumps(arrange(data))
    actions = [dict(frame=0,action='load',deck=0,value=path),
               dict(frame=0,action='play',deck=0,value=True),
               dict(frame=24000,action='eq_high',deck=0,value=.15),
               dict(frame=48000,action='play',deck=0,value=False)]
    f = tmp_path/'session.jsonl'
    f.write_text('\n'.join(map(json.dumps,actions)),encoding='utf8')
    p, _ = open_project(f)
    assert p['events']==actions and p['envelopes']['eq_high_A']
    assert p['tracks'][0]['start_beats']==0
    with pytest.raises(ValueError):
        Timeline(p).regenerate()
    cues = [dict(num=n, start=0., name='', type='0') for n in (0,8,15,16,-1)]
    report = cues_to_clip_plan(dict(cues=cues))
    assert [r['name'] for r in report['clips']]==['Hot Cue A','Hot Cue I','Hot Cue P','Hot Cue 17']
    assert report['locators'][0]['name']=='Memory Cue'


def test_legacy_folder_required(tmp_path):
    f = tmp_path/'original.json'
    f.write_text(json.dumps(legacy(timeline(tmp_path))),encoding='utf8')
    with pytest.raises(FolderRequired):
        open_project(f)
    loaded,_ = open_project(f,folder=tmp_path)
    assert loaded['tracks'][1]['start_beats']==96
    assert loaded['tracks'][1]['fade_out_beats']==32
