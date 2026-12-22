"""Bridge the desktop timeline and legacy Set Editor v1 to MixAble's Live writer.

All arrangement coordinates and automation times are quarter-note beats.
Source cue and duration are seconds. A clip gain is in dB, while lane
values are the same linear amplitudes / Hz / BPM as performance.py.
No web runtime, external program, MIDI or audio device is used here.
"""
from bisect import bisect_right
from collections import defaultdict
import gzip
import json
import math
from pathlib import Path, PureWindowsPath
import xml.etree.ElementTree as ET

import als_import
import als_writer
import perf_als
import performance


_FORMAT = "mixable-arrangement"
_AUDIO = {".wav", ".mp3", ".aif", ".aiff", ".flac", ".ogg", ".m4a"}
_EPS = 1e-5


def _number(value, name, low, high):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"Invalid {name}: expected {low} … {high}")
    return value


def _source(t, folder):
    if not isinstance(t, dict) or t.get("demo") is not None:
        raise ValueError("Replace demo tracks with original files.")
    if folder is not None:
        # A browser export may only refer to direct children of the
        # folder chosen at import. Never trust a path embedded in it.
        name = t.get("filename")
        if (not isinstance(name, str) or not name or PureWindowsPath(name).name != name
                or any(ch in name for ch in ":/\\") or "path" in t):
            raise ValueError("Invalid source filename")
        path = (folder / name).resolve()
        if path.parent != folder or "bytes" not in t:
            raise ValueError("Invalid source reference")
    else:
        name = t.get("path")
        if not isinstance(name, str) or not Path(name).is_absolute():
            raise ValueError("Expected an absolute audio path")
        path = Path(name).resolve()
    if path.suffix.lower() not in _AUDIO or not path.is_file():
        raise ValueError(f"Missing or unsupported audio file: {path.name}")
    if "bytes" in t and (type(t["bytes"]) is not int or t["bytes"] != path.stat().st_size):
        raise ValueError(f"Source size changed: {path.name}")
    return path


def _rows(project, folder):
    if not isinstance(project, dict) or project.get("format") != _FORMAT or project.get("version") != 1:
        raise ValueError("Expected a MixAble arrangement v1")
    if project.get("lock") is not True:
        raise ValueError("KEY LOCK is required for this Live export.")
    source = project.get("tracks")
    if not isinstance(source, list) or not 1 <= len(source) <= 4096:
        raise ValueError("Expected 1 to 4096 arrangement clips")
    level = _number(project.get("level", .55), "level", 0., 1.)
    if folder is not None:
        folder = Path(folder).resolve(strict=True)
    rows = []
    for i, t in enumerate(source):
        path = _source(t, folder)
        bpm = _number(t.get("bpm"), "bpm", 40, 250)
        seconds = _number(t.get("duration"), "duration", .001, 1800)
        cue = _number(t.get("cue", 0), "cue", 0, seconds)
        gain = _number(t.get("gain", 0), "gain", -24, 6)
        swap = t.get("swap", 50)
        if swap is not None:
            swap = _number(swap, "swap", 10, 90) / 100
        deck = t.get("deck", "AB"[i % 2])
        if deck not in ("A", "B"):
            raise ValueError("Invalid deck")
        offset = cue * bpm / 60
        if "start_beats" in t:
            start = _number(t["start_beats"], "start_beats", 0, 1e7)
            length = _number(t.get("length_beats"), "length_beats", 1e-6, 1e6)
            incoming = _number(t.get("fade_in_beats", 0), "fade_in_beats", 0, length)
            outgoing = _number(t.get("fade_out_beats", 0), "fade_out_beats", 0, length)
            if incoming + outgoing > length + _EPS:
                raise ValueError("Fades overlap within one clip")
        else:
            bars = _number(t.get("bars"), "bars", 1, 2000)
            if type(bars) is not int or t.get("fade") not in (8, 16, 32, 64):
                raise ValueError("Invalid bar or transition length")
            length = 4 * bars
            prev = rows[-1] if rows else None
            incoming = 4 * min(t["fade"], bars // 2, int(prev["length"] // 8)) if prev else 0
            start = prev["end"] - incoming if prev else 0
            if prev:
                prev["outgoing"] = incoming
            outgoing = 0
        warp = t.get("warp_points") or []
        if warp:
            warp = _points(warp, "warp_points", 0., 1e7, max_time=seconds + _EPS)
            if (len(warp) < 2 or any(b <= a for (_, a), (_, b) in zip(warp, warp[1:]))
                    or abs(warp[0][0] - cue) > _EPS or abs(warp[0][1] - offset) > _EPS
                    or abs(warp[-1][1] - offset - length) > _EPS):
                raise ValueError("Warp markers must match the trimmed region and increase")
        elif cue + length * 60 / bpm > seconds + _EPS:
            raise ValueError(f"Clip exceeds source duration: {path.name}")
        rows.append(dict(path=path, name=t.get("title") or path.stem, bpm=bpm, deck=deck,
                         seconds=seconds, offset=offset, length=length, start=start, end=start + length,
                         incoming=incoming, outgoing=outgoing, swap=swap, next_swap=None,
                         amp=level * 10 ** (gain / 20), warp=warp))
    rows.sort(key=lambda r: r["start"])
    last = {}
    for r in rows:
        deck = r["deck"]
        if deck in last and last[deck]["end"] > r["start"] + _EPS:
            raise ValueError(f"Overlapping clips on deck {deck}")
        other = last.get("B" if deck == "A" else "A")
        if other and other["outgoing"] and r["incoming"] and r["start"] < other["end"]:
            other["next_swap"] = r["swap"]
        last[deck] = r
    return rows


def _points(raw, name, low, high, max_time=1e7):
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ValueError(f"Missing points in {name}")
    points = []
    for pair in raw:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise ValueError(f"Invalid point in {name}")
        t = _number(pair[0], name, 0., max_time)
        value = _number(pair[1], name, low, high)
        if points and t <= points[-1][0]:
            raise ValueError(f"Unordered points in {name}")
        points.append((t, value))
    return points


def _sample(points, time):
    """Linear interpolation between edit nodes with constant end holds."""
    i = bisect_right(points, (time, math.inf))
    if not i or i == len(points):
        return points[0 if not i else -1][1]
    x, y = points[i-1]
    u, v = points[i]
    return y + (v-y) * (time-x) / (u-x)


def _multiply(shape, controls):
    if not controls:
        return shape
    times = sorted({x for x, _ in shape} | {x for x, _ in controls})
    return [(t, _sample(shape, t) * _sample(controls, t)) for t in times]


def _extend(lane, values):
    # Two abutting clips must not create duplicate timestamps or interpolate
    # a new level backwards through the preceding song.
    if lane and abs(lane[-1][0] - values[0][0]) <= _EPS:
        x, y = lane.pop()
        before = values[0][0] - 1 / 24000
        if y != values[0][1] and lane and lane[-1][0] < before:
            lane.append((before, y))
    lane.extend(values)


def _curves(r):
    start, end = r["start"], r["end"]
    amp, a, b = r["amp"], r["incoming"], r["outgoing"]
    vol = {}
    for j in range(65):
        if a or j == 0:
            vol[start + a*j/64] = amp * (math.sin(j*math.pi/128) if a else 1.)
        if b or j == 64:
            vol[end - b*(1-j/64)] = amp * (math.sin((64-j)*math.pi/128) if b else 1.)
    low = {start: 1., end: 1.}
    cut = .000316
    for span, swap, base, before, after in (
            (a, r["swap"], start, cut, 1.),
            (b, r["next_swap"], end-b, 1., cut)):
        if span and swap is not None:
            center = base + span*swap
            half = min(4., span*.2) / 2
            low[base] = before
            # Preserve the swap centre even when another automation
            # curve is active during the bass transition.
            for j in range(17):
                low[center + half*(j-8)/8] = before + (after-before)*j/16
            low[base+span] = after
    return sorted(vol.items()), sorted(low.items())


def build_plan(project, folder=None):
    """Plan desktop beat clips or unplaced v1 rows, without writing a file."""
    rows = _rows(project, folder)
    tempo = _number(project.get("tempo"), "tempo", 20, 999)
    env = {"master": [(0., 1.)], "tempo": [(0., tempo)]}
    additional = project.get("envelopes", {})
    if not isinstance(additional, dict):
        raise ValueError("Invalid automation")
    for key, values in additional.items():
        if not isinstance(key, str):
            raise ValueError("Invalid automation key")
        name, _, deck = key.rpartition("_")
        if key not in ("master", "tempo") and (name not in perf_als.DECK_TARGETS or deck not in ("A", "B")):
            raise ValueError(f"Unknown automation lane: {key}")
        limits = {"tempo": (20., 999.), "filter": (20., 20000.), "filter_type": (0., 1.)}
        points = _points(values, key, *limits.get(name or key, (0., 2.)))
        if name == "filter_type" and any(y not in (0., 1.) for _, y in points):
            raise ValueError("FilterType must be LP (0) or HP (1)")
        env[key] = points
    lanes = defaultdict(list)
    clips = {"A": [], "B": []}
    for r in rows:
        deck = r["deck"]
        clips[deck].append(dict(file=str(r["path"]), name=r["name"], time_beats=r["start"],
                                length_beats=r["length"], offset_beats=r["offset"],
                                end_beats=r["offset"] + r["length"],
                                duration_seconds=r["seconds"], bpm=r["bpm"], warp_points=r["warp"]))
        vol, low = _curves(r)
        _extend(lanes["volume_" + deck], vol)
        _extend(lanes["eq_low_" + deck], low)
    for key, shape in lanes.items():
        if key.startswith("eq_low_") and all(value == 1. for _, value in shape):
            continue
        if key in env and all(value == 1. for _, value in shape):
            continue
        env[key] = _multiply(shape, env.get(key))
    sides = project.get("filter_sides", {})
    if not isinstance(sides, dict) or any(
            k not in ("A", "B") or side not in ("none", "lp", "hp", "both")
            for k, side in sides.items()):
        raise ValueError("Invalid filter type")
    return dict(set_bpm=tempo, clips=clips, envelopes=env,
                total_beats=max(r["end"] for r in rows),
                filter_sides=sides,
                warnings=list(project.get("warnings", [])))


def _json(data):
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")


def _publish(files):
    """Exclusive writes. On failure undo only files created by this export."""
    created = []
    try:
        for path, payload in files:
            with path.open("xb") as target:
                created.append(path)
                target.write(payload)
    except BaseException:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise


def export_arrangement(project, template_path, output_path, *, folder=None):
    """Export editable Arrangement + Session and non-overwriting sidecars."""
    out = Path(output_path)
    if out.suffix.lower() != ".als":
        raise ValueError("Choose a new .als file.")
    if out.exists():
        raise FileExistsError(out)
    plan = build_plan(project, folder)
    root = als_writer.load_als(template_path).getroot()
    report = perf_als.inject_perf(root, plan)
    missing = sorted(set(plan["envelopes"]) - set(report["envelopes_written"]))
    if missing or not report["tempo_set"]:
        raise ValueError("Missing Live automation targets: " + ", ".join(missing or ["Tempo"]))
    if report["session_clips"] != report["decks"]:
        raise ValueError("Place a Session donor clip on each used deck in the Live template.")
    raw = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    ET.fromstring(raw)  # Do not publish invalid control characters in names.
    copy = out.with_name(out.stem + "-arrangement.json")
    saved = project
    if folder is not None:
        saved = dict(project, tracks=[dict(t, path=str(_source(t, Path(folder).resolve())))
                                      for t in project["tracks"]])
    files = [(copy, _json(saved))]
    report.update(project_copy=str(copy), events_copy=None)
    if project.get("events"):
        if not isinstance(project["events"], list):
            raise ValueError("Expected an event list")
        events_copy = Path(perf_als._events_copy_path(out))
        files.append((events_copy, _json(dict(schema=1, sample_rate=performance.RATE,
                                              events=project["events"]))))
        report["events_copy"] = str(events_copy)
    files.append((out, gzip.compress(raw)))
    _publish(files)
    return report


def convert(project, folder, template, output):
    """Compatibility entry point for an original browser v1 JSON and folder."""
    data = json.loads(Path(project).read_text(encoding="utf-8-sig"))
    return export_arrangement(data, template, output, folder=folder)


def from_performance(events, set_bpm, track_meta):
    """Re-use the native reconstruction and preserve the original journal."""
    events = performance.load_events(events)
    recon = performance.reconstruct(
        events, durations={p: t.get("duration_seconds") for p, t in track_meta.items()},
        bpms={p: t.get("bpm") for p, t in track_meta.items()}, set_bpm=set_bpm)
    plan = performance.build_perf_plan(recon, set_bpm, track_meta)
    rows = []
    for deck, clips in plan["clips"].items():
        for c in clips:
            if not c["duration_seconds"]:
                raise ValueError("Duration required for every audio source.")
            rows.append(dict(deck=deck, path=c["file"], title=c["name"],
                             bpm=c["bpm"], duration=c["duration_seconds"],
                             cue=c["offset_beats"] * 60 / c["bpm"],
                             start_beats=c["time_beats"], length_beats=c["length_beats"],
                             warp_points=c.get("warp_points"), gain=0, swap=None))
    if not rows:
        raise ValueError("No performed clips in this journal.")
    return dict(format=_FORMAT, version=1, tempo=plan["set_bpm"], lock=True, level=1.,
                tracks=sorted(rows, key=lambda r: r["start_beats"]),
                envelopes=plan["envelopes"], filter_sides=plan["filter_sides"],
                events=events, warnings=plan["warnings"])


def _read_controls(track, parameters, warnings):
    # Bind by AutomationTarget id, not envelope position in the XML.
    targets = {str(perf_als._target_id(param)): key for key, param in parameters.items()
               if perf_als._target_id(param) is not None}
    result = {}
    for envelope in track.findall("AutomationEnvelopes/Envelopes/AutomationEnvelope"):
        target = envelope.find("EnvelopeTarget/PointeeId")
        key = targets.get(target.get("Value")) if target is not None else None
        if not key:
            continue
        points = {}
        for event in envelope.findall("Automation/Events/*"):
            if event.tag not in ("FloatEvent", "EnumEvent"):
                raise ValueError(f"Unsupported automation event: {event.tag}")
            if any(attr.startswith("CurveControl") for attr in event.attrib):
                warnings.append(f"{key}: curved automation imported as linear segments")
            time = float(event.get("Time", "nan"))
            value = float(event.get("Value", "nan"))
            if not math.isfinite(time) or not math.isfinite(value):
                raise ValueError(f"Invalid automation in {key}")
            # Live's initial sentinel holds the starting value. A real
            # beat-zero point supersedes it.
            points[max(0., time)] = value
        if points:
            result[key] = sorted(points.items())
    return result


def _session_grids(track, folder):
    # Performance clips can start at zero and have a variable Warp slope.
    # MixAble's matching Session copies retain the original constant BPM.
    result = {}
    for clip in track.findall("DeviceChain/MainSequencer/ClipSlotList/ClipSlot/ClipSlot/Value/AudioClip"):
        source = als_import._resolve_path(clip, folder)
        markers = als_import._warp_markers(clip)
        if source and len(markers) == 2 and markers[0] == (0., 0.):
            beat, sec = markers[1]
            if sec > 0 and beat > 0:
                result.setdefault(source, 60 * beat / sec)
    return result


def _read_clip(clip, folder, deck, grids):
    get = als_writer._get_value
    if get(clip, "IsWarped") != "true" or get(clip.find("Loop"), "LoopOn") != "false":
        raise ValueError("Only warped, non-looping Arrangement clips are supported.")
    source = als_import._resolve_path(clip, folder)
    if not source or not Path(source).is_absolute():
        raise ValueError("Relink missing samples in Live before importing.")
    sample = clip.find("SampleRef")
    frames = float(get(sample, "DefaultDuration", 0))
    rate = float(get(sample, "DefaultSampleRate", 0))
    bpm = grids.get(source) or als_import._song_bpm(clip)
    if not bpm or frames <= 0 or rate <= 0:
        raise ValueError("Missing source duration or Warp grid.")
    duration = frames / rate
    start = float(get(clip, "CurrentStart", clip.get("Time", 0)))
    length = float(get(clip, "CurrentEnd", 0)) - start
    loop = clip.find("Loop")
    offset = float(get(loop, "LoopStart", 0)) + float(get(loop, "StartRelative", 0))
    markers = als_import._warp_markers(clip)
    if (len(markers) < 2 or length <= 0 or offset < markers[0][0] - _EPS
            or offset + length > markers[-1][0] + _EPS
            or any(b <= a or u <= t for (a, t), (b, u) in zip(markers, markers[1:]))):
        raise ValueError("Trim or warp outside the supported region.")
    cue = _sample(markers, offset)
    local_origin = cue * bpm / 60
    # Live rounds CurrentStart, CurrentEnd and WarpMarker separately. A
    # sub-sample discrepancy can put the actual last anchor just *inside*
    # the clip, then constant extrapolation repeats its source second.
    # Only the two bounding markers can duplicate the clamped endpoints.
    beats = [offset] + [b for b, _ in markers[1:-1] if offset < b < offset + length] + [offset + length]
    warp = [(_sample(markers, b), local_origin + b - offset) for b in beats]
    return dict(deck=deck, path=source, title=get(clip, "Name") or Path(source).stem,
                duration=duration, bpm=bpm, start_beats=start, length_beats=length,
                cue=cue, warp_points=warp, gain=0, swap=None)


def import_arrangement(als_path):
    """Read the first two Live audio tracks in Arrangement order.

    This path is deliberately separate from als_import.read_als_set, which
    is a Session-first setlist reader. Only MixAble's automation targets,
    linear points and trim/warp model are reconstructed.
    """
    path = Path(als_path)
    root = als_writer.load_als(path).getroot()
    tracks = als_writer._audio_tracks(root)
    master = perf_als._master_track(root)
    tempo = als_import._master_bpm(root)
    if len(tracks) < 2 or master is None or not tempo:
        raise ValueError("Two deck tracks and a master tempo are required.")
    warnings = ["Only the first two audio tracks, beat clips and supported track automation are imported. "
                "Other Live devices, static mix edits and clip envelopes are not reconstructed."]
    env = _read_controls(master, dict(tempo=perf_als._tempo_param(root),
                                      master=perf_als._param(master, ("mixer", "Volume"))), warnings)
    rows = []
    sides = {}
    for deck, track in zip("AB", tracks):
        sample = perf_als._timeable_sample(track)
        if sample is None:
            continue
        grids = _session_grids(track, path.parent)
        for clip in sample.findall("ArrangerAutomation/Events/AudioClip"):
            rows.append(_read_clip(clip, path.parent, deck, grids))
        params = {name + "_" + deck: perf_als._param(track, spec)
                  for name, spec in perf_als.DECK_TARGETS.items()}
        env.update(_read_controls(track, params, warnings))
        if "filter_" + deck in env and "filter_type_" + deck not in env:
            hp = als_writer._get_value(params["filter_type_" + deck], "Manual") == "1"
            sides[deck] = "hp" if hp else "lp"
    project = dict(format=_FORMAT, version=1, tempo=tempo, lock=True, level=1.,
                   tracks=sorted(rows, key=lambda r: r["start_beats"]),
                   envelopes=env, filter_sides=sides, warnings=list(dict.fromkeys(warnings)))
    build_plan(project)  # Revalidate before the user edits an unsupported or empty set.
    return project
