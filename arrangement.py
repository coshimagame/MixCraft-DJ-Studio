"""Non-destructive MixAble timeline. No Qt, device APIs or implicit playback."""
from copy import deepcopy
from pathlib import Path
import json
import math

import numpy as np
import soundfile as sf

from analysis import keys_compatible
from engine import load_track, RATE
from arrangement_to_live import (build_plan, _rows, _source, from_performance,
                                 import_arrangement)


def analyze(paths, cache=None, xml_tracks=()):
    """Worker only. Release each track before decoding the next one."""
    info = {Path(r['path']): r for r in xml_tracks if Path(r['path']).is_absolute()}
    result, waves = [], {}
    for path in paths:
        clip = load_track(str(path), cache)
        record = info.get(Path(clip.path), {})
        duration = len(clip.audio) / RATE
        bpm = record.get('bpm') or clip.bpm
        if not bpm or not 40 <= bpm <= 250:
            raise ValueError(f'No usable BPM / BPM不明  {Path(path).name}')
        anchor = next((m['start'] for m in record.get('cues', []) if m['num'] == 0), None)
        cue = anchor if anchor is not None else clip.beat_offset / RATE
        if anchor is None and clip.bar_offset_known:
            cue += clip.bar_offset * 60 / bpm
        if not 0 <= cue < duration:
            raise ValueError('Invalid start cue / 開始位置が範囲外です')
        rms = float(np.sqrt(np.mean(clip.peaks.astype(float)**2)))
        result.append(dict(path=clip.path, title=record.get('title') or Path(path).stem,
                           bpm=float(bpm), cue=float(cue), duration=duration, bytes=Path(path).stat().st_size,
                           key=record.get('key') or clip.key, camelot=clip.camelot,
                           confidence=float(clip.beat_confidence), energy=rms,
                           downbeat_known=anchor is not None or bool(clip.bar_offset_known)))
        waves[clip.path] = clip.peaks
        del clip
    return result, waves


def peaks_for(project):
    """Read one 256-frame peak per bin, bounded PCM working set."""
    from engine import compute_peaks
    result = {}
    for track in project['tracks']:
        path = track['path']
        if path not in result:
            with sf.SoundFile(path) as f:
                if f.frames == 0 or f.frames / f.samplerate > 1800:
                    raise ValueError('Empty source or longer than 30 min')
                chunks = [compute_peaks(x) for x in f.blocks(blocksize=65536, dtype='float32')]
            result[path] = np.concatenate(chunks)
    return result


def order_tracks(source):
    """Keep the opening track, then prefer compatible keys and nearby BPM/energy."""
    todo = list(source)
    ordered = [todo.pop(0)]
    while todo:
        a = ordered[-1]
        def cost(b):
            ok = keys_compatible(None, a.get('camelot'), None, b.get('camelot'))
            return (abs(a['bpm']-b['bpm']) + (0 if ok else 3 if ok is None else 7)
                    + 5*abs(a.get('energy', .5) - b.get('energy', .5)))
        ordered.append(todo.pop(min(range(len(todo)), key=lambda i: cost(todo[i]))))
    return ordered


def arrange(source, bars=32, swap=50, tempo=None, reorder=False):
    if not source or bars not in (8, 16, 32, 64):
        raise ValueError('Select tracks and 8 / 16 / 32 / 64 bars.')
    tracks = deepcopy(order_tracks(source) if reorder else source)
    warnings = []
    end = 0.
    for i, t in enumerate(tracks):
        length = 4 * math.floor((t['duration'] - t.get('cue', 0))*t['bpm']/240)
        if length < 4:
            raise ValueError('Clip is shorter than one complete bar.')
        fade = 0
        if i:
            prev = tracks[i-1]
            fade = min(bars, int(prev['length_beats']//8), int(length//8)) * 4
            prev['fade_out_beats'] = fade
            if fade < 4*bars:
                warnings.append(f'{i} → {i+1}   {fade//4} bars / 短い曲のため短縮')
            if keys_compatible(None, prev.get('camelot'), None, t.get('camelot')) is False:
                warnings.append(f'{i} → {i+1}   Check key / キー要確認')
        if not t.get('downbeat_known') or t.get('confidence', 0.) < .5:
            warnings.append(f'{i+1}   Check downbeat / 小節頭を確認')
        t.update(deck='AB'[i%2], start_beats=end-fade, length_beats=length,
                 fade_in_beats=fade, fade_out_beats=0, swap=swap, gain=t.get('gain', 0.))
        end = t['start_beats'] + length
    project = dict(format='mixable-arrangement', version=1, lock=True, tempo=tempo or tracks[0]['bpm'],
                   tracks=tracks, warnings=warnings)
    build_plan(project)
    return project


class FolderRequired(ValueError):
    pass


def open_project(path, cache=None, folder=None):
    p = Path(path)
    if p.suffix.lower() == '.als':
        project = import_arrangement(p)
    else:
        text = p.read_text('utf-8-sig')
        project = ([json.loads(line) for line in text.splitlines() if line.strip()]
                   if p.suffix.lower() == '.jsonl' else json.loads(text))
        if isinstance(project, list) or (isinstance(project, dict) and 'events' in project
                                        and 'tracks' not in project):
            events = project if isinstance(project, list) else project['events']
            paths = list(dict.fromkeys(v['value'] for v in events if v['action'] == 'load'))
            if not paths:
                raise ValueError('No track loads in journal.')
            info, waves = analyze(paths, cache)
            meta = {t['path']: dict(bpm=t['bpm'], name=t['title'], duration_seconds=t['duration'])
                    for t in info}
            bpm = next((v['value'] for v in events if v['action']=='set_bpm_anchor'), info[0]['bpm'])
            project = from_performance(events, bpm, meta)
            build_plan(project)
            return project, waves
        if not isinstance(project, dict) or not project.get('tracks'):
            raise ValueError('Expected arrangement or a performance journal.')
        if 'path' not in project['tracks'][0]:
            if not folder:
                raise FolderRequired('Select the original source folder for v1.')
            for t in project['tracks']:
                t['path'] = str(_source(t, Path(folder).resolve(strict=True)))
        if any('start_beats' not in t for t in project['tracks']):
            if any('start_beats' in t for t in project['tracks']):
                raise ValueError('Mixed automatic and manual placements.')
            for t, r in zip(project['tracks'], _rows(project, None)):
                t.update(start_beats=r['start'], length_beats=r['length'], deck=r['deck'],
                         fade_in_beats=r['incoming'], fade_out_beats=r['outgoing'])
    for i, t in enumerate(project['tracks']):
        t.setdefault('deck', 'AB'[i % 2])
    build_plan(project)
    return project, peaks_for(project)


class Timeline:
    """Edits on a copy, validation before publication, shared immutable raw journal."""
    def __init__(self, project):
        build_plan(project)
        self.data = deepcopy(project)
        self.past, self.future = [], []

    def change(self, operation):
        before = self.data
        data = dict(before, tracks=deepcopy(before['tracks']),
                    envelopes=deepcopy(before.get('envelopes', {})),
                    filter_sides=dict(before.get('filter_sides', {})))
        operation(data)
        build_plan(data)
        if data != before:
            self.past.append(before)
            self.past = self.past[-64:]
            self.future.clear()
            self.data = data

    def undo(self):
        if self.past:
            self.future.append(self.data)
            self.data = self.past.pop()

    def redo(self):
        if self.future:
            self.past.append(self.data)
            self.data = self.future.pop()

    def regenerate(self, extra=(), **settings):
        if self.data.get('events') or self.data.get('envelopes') or any(
                t.get('warp_points') for t in self.data['tracks']):
            raise ValueError('Keep automation and Warp edits / 演奏記録・編集点のある曲は再配置できません')
        def edit(p):
            new = arrange(p['tracks'] + list(extra), tempo=p['tempo'], **settings)
            p.update(tracks=new['tracks'], warnings=new['warnings'])
        self.change(edit)

    def update(self, i, **fields):
        def edit(p):
            t = p['tracks'][i]
            if t.get('warp_points') and any(k in fields and fields[k] != t.get(k)
                                            for k in ('cue', 'length_beats', 'bpm')):
                raise ValueError('Trim of custom Warp markers is unavailable.')
            t.update(fields)
        self.change(edit)

    def split(self, i, at):
        def edit(p):
            a = p['tracks'][i]
            left = at - a['start_beats']
            right = a['length_beats'] - left
            if min(left, right) <= 0 or left < a.get('fade_in_beats', 0) or right < a.get('fade_out_beats', 0):
                raise ValueError('Split inside the clip, outside fades / フェード外の位置で分割')
            b = deepcopy(a)
            cue = a.get('cue', 0)+left*60/a['bpm']
            if a.get('warp_points'):
                warp = a['warp_points']
                cut = warp[0][1] + left
                seconds, beats = zip(*warp)
                cue = float(np.interp(cut, beats, seconds))
                a['warp_points'] = [pt for pt in warp if pt[1] < cut] + [(cue, cut)]
                # The right clip's local beat origin derives from its new cue.
                delta = cue * a['bpm']/60 - cut
                b['warp_points'] = [(cue, cut+delta)] + [
                    (sec, beat+delta) for sec, beat in warp if beat > cut]
            b.update(start_beats=at, length_beats=right, fade_in_beats=0, cue=cue)
            a.update(length_beats=left, fade_out_beats=0)
            p['tracks'].insert(i+1, b)
        self.change(edit)

    def duplicate(self, i):
        def edit(p):
            b = deepcopy(p['tracks'][i])
            b['start_beats'] = max(t['start_beats']+t['length_beats'] for t in p['tracks'])
            p['tracks'].append(b)
        self.change(edit)

    def point(self, lane, at, value):
        def edit(p):
            env = p['envelopes']
            points = dict(env.get(lane, []))
            if value is None:
                points.pop(at, None)
            else:
                if not points and at > 0:
                    points[0.] = p['tempo'] if lane == 'tempo' else 20000. if lane.startswith('filter_') else 1.
                points[at] = value
            if points:
                env[lane] = sorted(points.items())
            else:
                env.pop(lane, None)
            if lane.startswith('filter_') and not lane.startswith('filter_type_'):
                p['filter_sides'].setdefault(lane[-1], 'lp')
        self.change(edit)

    def save(self, filename):
        raw = json.dumps(self.data, ensure_ascii=False, allow_nan=False, indent=2)
        with Path(filename).open('x', encoding='utf-8') as f:
            f.write(raw)
