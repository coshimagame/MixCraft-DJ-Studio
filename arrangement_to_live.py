"""Convert a MixAble Set Editor JSON and the user's own Live template into a new ALS."""
import argparse
import gzip
import json
import math
from pathlib import Path, PureWindowsPath
import xml.etree.ElementTree as ET

import als_writer
import perf_als


def number(row, key, lo, hi):
    value = row.get(key)
    if type(value) not in (float, int) or not lo <= value <= hi:
        raise ValueError(f"Invalid {key}")
    return value


def build_plan(data, folder):
    if not isinstance(data, dict) or data.get("format") != "mixable-arrangement" or data.get("version") != 1:
        raise ValueError("MixAble Set Editor の JSON が必要です")
    tempo = number(data, "tempo", 70, 180)
    tracks = data.get("tracks")
    if not isinstance(tracks, list) or not 1 <= len(tracks) <= 100:
        raise ValueError("1〜100 曲のセットを選んでください")
    if data.get("lock") is not True:
        raise ValueError("Live 用には KEY LOCK をオンにして保存してください")
    folder = Path(folder).resolve(strict=True)
    rows = []
    for t in tracks:
        if not isinstance(t, dict) or t.get("demo") is not None:
            raise ValueError("デモは WAV 専用です。手持ちの音源に差し替えてください")
        name = t.get("filename")
        if (not isinstance(name, str) or not name or PureWindowsPath(name).name != name
                or ":" in name or "/" in name or "\\" in name
                or Path(name).suffix.lower() not in {".wav", ".mp3", ".aif", ".aiff", ".flac", ".ogg", ".m4a"}):
            raise ValueError("音源ファイル名を確認してください")
        path = (folder / name).resolve(strict=True)
        if path.parent != folder or not path.is_file() or path.stat().st_size != t.get("bytes"):
            raise ValueError(f"元音源と一致しません　{name}")
        bpm = number(t, "bpm", 40, 250)
        duration = number(t, "duration", .1, 1800)
        cue = number(t, "cue", 0, duration)
        bars = number(t, "bars", 1, 2000)
        gain = number(t, "gain", -24, 6)
        swap = number(t, "swap", 10, 90) / 100
        if (type(bars) is not int or bars * 240 / bpm + cue > duration + 1e-5
                or t.get("fade") not in (8, 16, 32, 64)):
            raise ValueError(f"曲の範囲を確認してください　{name}")
        prev = rows[-1] if rows else None
        overlap = min(t["fade"], bars // 2, prev["bars"] // 2) if prev else 0
        start = prev["end"] - overlap if prev else 0
        if prev:
            prev.update(outgoing=overlap, next_swap=swap)
        rows.append(dict(path=path, bpm=bpm, duration=duration, cue=cue, bars=bars,
                         amp=.55 * 10 ** (gain / 20), swap=swap, incoming=overlap,
                         start=start, end=start + bars, outgoing=0, next_swap=.5))

    clips = {"A": [], "B": []}
    env = {"master": [(0, 1.)], "tempo": [(0, tempo)]}
    for i, r in enumerate(rows):
        deck = "AB"[i % 2]
        offset = r["cue"] * r["bpm"] / 60
        length = r["bars"] * 4
        clips[deck].append(dict(file=str(r["path"]), name=r["path"].stem,
            time_beats=r["start"] * 4, length_beats=length, offset_beats=offset,
            end_beats=offset + length, duration_seconds=r["duration"], bpm=r["bpm"]))
        vol = env.setdefault("volume_" + deck, [])
        low = env.setdefault("eq_low_" + deck, [])
        # Sample the equal-power law at 64 intervals. Keep exact bass-ramp corners.
        a, b = r["incoming"], r["outgoing"]
        for j in range(65):
            if a or j == 0:
                vol.append(((r["start"] + a*j/64)*4, r["amp"] * (math.sin(j*math.pi/128) if a else 1)))
        for j in range(65):
            if b or j == 64:
                vol.append(((r["end"] - b + b*j/64)*4, r["amp"] * (math.cos(j*math.pi/128) if b else 1)))
        low.append((r["start"]*4, .000316 if a else 1.))
        for span, center, values in ((a, r["start"] + a*r["swap"], (.000316, 1.)),
                                     (b, r["end"] - b*(1-r["next_swap"]), (1., .000316))):
            if span:
                half = min(1., span*.2)/2
                low.extend([((center-half)*4, values[0]), ((center+half)*4, values[1])])
        low.append((r["end"]*4, .000316 if b else 1.))
    return dict(set_bpm=tempo, clips=clips, envelopes={k: list(dict(v).items()) for k, v in env.items()},
                total_beats=rows[-1]["end"]*4, warnings=[])


def convert(project, folder, template, output):
    output = Path(output)
    if output.suffix.lower() != ".als":
        raise ValueError("保存先は新しい .als を指定してください")
    data = json.loads(Path(project).read_text(encoding="utf-8-sig"))
    plan = build_plan(data, folder)
    tree = als_writer.load_als(template)
    report = perf_als.inject_perf(tree.getroot(), plan)
    if any(clips and "volume_"+deck not in report["envelopes_written"]
           for deck, clips in plan["clips"].items()):
        raise ValueError("Deck A/B の音量を自動化できるテンプレートが必要です")
    payload = gzip.compress(ET.tostring(tree.getroot(), encoding="utf-8", xml_declaration=True))
    with output.open("xb") as f:
        f.write(payload)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("project", "folder", "template", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    try:
        report = convert(**vars(args))
    except (OSError, ValueError, als_writer.AlsError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
