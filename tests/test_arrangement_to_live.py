"""Local-only synthetic Live 10 XML round trips, no real devices or templates."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

import als_import
import als_writer
import arrangement_to_live as bridge
import performance
from test_perf_als import DONOR_CLIP, _arrangement, _base_xml, _envelope_for, _make_wav


def template(folder, *, both=True, eq=True):
    xml = _base_xml(eq_b=eq)
    if both:
        donor = DONOR_CLIP.replace('Id="42"', 'Id="782"')
        xml = xml.replace('<ClipSlot><Value></Value>', f'<ClipSlot><Value>{donor}</Value>')
    path = folder / "base.als"
    path.write_bytes(xml.encode("utf-8"))
    return path


def timeline(folder):
    audio = _make_wav(folder / "音源 01.wav", seconds=66, rate=8000)
    row = dict(path=str(audio), bytes=audio.stat().st_size, duration=66,
               bpm=120, cue=2, bars=32, fade=8, swap=50, gain=0)
    return dict(format="mixable-arrangement", version=1, tempo=122, lock=True,
                tracks=[row, dict(row, bars=16, fade=32), dict(row, gain=-6)])


def legacy(project):
    for row in project["tracks"]:
        row["filename"] = Path(row.pop("path")).name
    return project


def test_browser_v1_curve_and_reprise(tmp_path):
    data = legacy(timeline(tmp_path))
    plan = bridge.build_plan(data, tmp_path)
    a, c = plan["clips"]["A"]
    b, = plan["clips"]["B"]
    assert (a["offset_beats"], a["end_beats"]) == (4, 132)
    assert (b["time_beats"], c["time_beats"], plan["total_beats"]) == (96, 128, 256)
    env = plan["envelopes"]
    assert dict(env["volume_A"])[112] == pytest.approx(.55 / 2**.5)
    assert dict(env["eq_low_B"])[110] < .001
    assert dict(env["eq_low_B"])[114] == 1
    for points in env.values():
        assert all(x[0] < y[0] for x, y in zip(points, points[1:]))
    project = tmp_path / "edit.json"
    project.write_text(json.dumps(data), encoding="utf-8")
    target = tmp_path / "mix.als"
    report = bridge.convert(project, tmp_path, template(tmp_path), target)
    assert report["session_clips"] == report["decks"] == {"A": 2, "B": 1}
    assert "eq_low_B" in report["envelopes_written"]
    assert als_import.read_als_set(target)["count"] == 3
    copy = json.loads(Path(report["project_copy"]).read_text("utf-8"))
    assert bridge.build_plan(copy)["clips"] == plan["clips"]
    assert report["events_copy"] is None  # Assembly does not invent a performance.
    imported = bridge.import_arrangement(target)
    assert [r["start_beats"] for r in imported["tracks"]] == [0, 96, 128]
    assert [r["cue"] for r in imported["tracks"]] == pytest.approx([2, 2, 2])
    back = bridge.build_plan(imported)
    for lane in ("volume_A", "volume_B", "eq_low_A", "eq_low_B"):
        for time, value in env[lane]:
            assert dict(back["envelopes"][lane])[time] == pytest.approx(value)


def test_time_and_values_survive_edit_and_reexport(tmp_path):
    data = timeline(tmp_path)
    a, b, c = data["tracks"]
    a.update(deck="A", start_beats=8, length_beats=64, fade_out_beats=16)
    b.update(deck="B", start_beats=56, length_beats=24, fade_in_beats=16, swap=25)
    c.update(deck="A", start_beats=80, length_beats=8, cue=14)
    data["envelopes"] = {
        "volume_B": [[0, 1.], [64, .5]], "master": [[0, 1.], [42, .85]],
        "tempo": [[0, 122], [25, 118]], "gain_A": [[0, 1.], [20, 1.25]],
        "eq_high_A": [[0, 1.], [33, 1.4]], "eq_mid_B": [[0, 1.], [12, .4]],
        "eq_low_B": [[0, 1.], [61, .35]], "filter_A": [[0, 20000], [23, 400]],
        "filter_type_A": [[0, 0], [23, 1]],
    }
    original = deepcopy(data)
    base = template(tmp_path)
    source = Path(a["path"])
    prior = [p.read_bytes() for p in (base, source)]
    first, second = tmp_path / "one.als", tmp_path / "two.als"
    result = bridge.export_arrangement(data, base, first)
    assert data == original
    assert result["session_clips"] == result["decks"] == {"A": 2, "B": 1}
    tree = als_writer.load_als(first)
    a_track, b_track = als_writer._audio_tracks(tree.getroot())
    master = tree.find("LiveSet/MasterTrack")
    assert _envelope_for(master, 301)[-1] == (25, 118)
    assert _envelope_for(master, 302)[-1] == (42, .85)
    assert _envelope_for(a_track, 101)[-1] == (20, 1.25)
    assert _envelope_for(a_track, 104)[-1] == (33, 1.4)
    assert _envelope_for(a_track, 105)[-1] == (23, 400)
    assert _envelope_for(a_track, 106)[-1] == (23, 1)
    assert _envelope_for(b_track, 203)[-1] == (12, .4)
    assert dict(_envelope_for(b_track, 200))[64] == pytest.approx(.55 * .5 / 2**.5)
    assert dict(_envelope_for(b_track, 202))[60] == pytest.approx(.500158 * (1 - .65 * 60/61))
    assert dict(_envelope_for(a_track, 102))[60] == pytest.approx(.500158)
    assert all(p.read_bytes() == old for p, old in zip((base, source), prior))
    # Simulate moving a later clip and editing a knob in Arrangement.
    clip = _arrangement(a_track).findall("Events/AudioClip")[1]
    clip.set("Time", "98")
    clip.find("CurrentStart").set("Value", "98")
    clip.find("CurrentEnd").set("Value", "106")
    for env in a_track.findall("AutomationEnvelopes/Envelopes/AutomationEnvelope"):
        if env.find("EnvelopeTarget/PointeeId").get("Value") == "101":
            env.findall("Automation/Events/FloatEvent")[-1].set("Value", "1.6")
    als_writer.write_als(tree, first)
    imported = bridge.import_arrangement(first)
    assert imported["tracks"][-1]["start_beats"] == 98
    assert imported["tracks"][-1]["length_beats"] == 8
    assert imported["envelopes"]["gain_A"][-1] == (20, 1.6)
    bridge.export_arrangement(imported, base, second)
    again = bridge.import_arrangement(second)
    assert again["envelopes"] == imported["envelopes"]
    assert again["tracks"] == imported["tracks"]


def test_journal_variable_tempo_and_retake(tmp_path):
    wav = _make_wav(tmp_path / "source.wav", 30, rate=8000)
    base = template(tmp_path)
    def ev(sec, action, deck=None, value=None):
        return dict(frame=int(sec * performance.RATE), action=action, deck=deck, value=value)
    events = [
        ev(0, "load", 0, str(wav)), ev(0, "load", 1, str(wav)),
        ev(0, "set_bpm_anchor", value=120), ev(0, "play", 0, True),
        ev(2, "set_bpm", value=60), ev(2, "tempo", 0, .5),
        ev(3, "play", 1, True), ev(3, "master", value=.4),
        ev(3, "volume", 1, .5), ev(3, "gain", 0, 1.5),
        ev(3, "eq_low", 0, .2), ev(3, "eq_mid", 0, .3),
        ev(3, "eq_high", 0, .4), ev(3, "filter", 0, .25),
        ev(4, "cross", value=1), ev(6, "play", 0, False), ev(6, "play", 1, False),
        ev(7, "seek", 0, 0), ev(7, "play", 0, True), ev(9, "play", 0, False),
    ]
    data = bridge.from_performance(events, 120, {str(wav): dict(bpm=120, duration_seconds=30)})
    assert [r["deck"] for r in data["tracks"]] == ["A", "B", "A"]
    out = tmp_path / "performed.als"
    report = bridge.export_arrangement(data, base, out)
    assert Path(report["events_copy"]) == tmp_path / "performed-events.json"
    assert json.loads(Path(report["events_copy"]).read_text("utf8"))["events"] == events
    back = bridge.import_arrangement(out)
    assert [r["start_beats"] for r in back["tracks"]] == [0, 5, 9]
    assert [r["bpm"] for r in back["tracks"]] == pytest.approx([120, 120, 120])
    assert back["tracks"][0]["warp_points"] == [(0, 0), (2, 4), (4, 8)]
    assert (4, 60) in back["envelopes"]["tempo"]
    assert (5, 1.5) in back["envelopes"]["gain_A"]
    assert (5, .4) in back["envelopes"]["eq_low_A"]
    assert (5, .6) in back["envelopes"]["eq_mid_A"]
    assert (5, .8) in back["envelopes"]["eq_high_A"]
    assert (6, .5) in back["envelopes"]["volume_B"]
    assert (5, .4) in back["envelopes"]["master"]
    assert back["filter_sides"]["A"] == "lp"


@pytest.mark.parametrize("change", [
    dict(filename="../outside.wav"), dict(filename="C:\\outside.wav"), dict(bytes=1),
    dict(bars=33), dict(cue=-1), dict(gain=float("nan")), dict(demo=0),
    dict(path="C:\\other.wav"), dict(fade=4), dict(swap=150),
])
def test_invalid_legacy_references_and_ranges(tmp_path, change):
    data = legacy(timeline(tmp_path))
    data["tracks"][0].update(change)
    with pytest.raises(ValueError):
        bridge.build_plan(data, tmp_path)


@pytest.mark.parametrize("issue", ["bad_warp", "overlap", "bad_type", "unordered", "no_lock"])
def test_invalid_edits_fail_before_writing(tmp_path, issue):
    data = timeline(tmp_path)
    a, b, c = data["tracks"]
    a.update(start_beats=0, length_beats=32)
    b.update(start_beats=24, length_beats=32)
    c.update(start_beats=48, length_beats=32)
    if issue == "bad_warp":
        a["warp_points"] = [[2, 4], [1, 36]]
    if issue == "overlap":
        c["start_beats"] = 28
    if issue == "bad_type":
        data["envelopes"] = {"filter_type_A": [(0, .2)]}
    if issue == "unordered":
        data["envelopes"] = {"gain_A": [(7, .2), (2, 1)]}
    if issue == "no_lock":
        data["lock"] = False
    target = tmp_path / "invalid.als"
    with pytest.raises(ValueError):
        bridge.export_arrangement(data, template(tmp_path), target)
    assert not target.exists()
    assert not (tmp_path / "invalid-arrangement.json").exists()


def test_missing_targets_or_donor_do_not_silently_lose_automation(tmp_path):
    data = timeline(tmp_path)
    target = tmp_path / "out.als"
    with pytest.raises(ValueError, match="eq_low_B"):
        bridge.export_arrangement(data, template(tmp_path, eq=False), target)
    with pytest.raises(ValueError, match="Session"):
        bridge.export_arrangement(data, template(tmp_path, both=False), target)
    assert not target.exists()


@pytest.mark.parametrize("reserved", ["out.als", "out-events.json", "out-arrangement.json"])
def test_exclusive_export_rolls_back_only_owned_files(tmp_path, reserved):
    data = timeline(tmp_path)
    data["events"] = [dict(frame=0, action="play", deck=0, value=True)]
    base = template(tmp_path)
    path = tmp_path / reserved
    path.write_bytes(b"preserve")
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    for target in (tmp_path / "out.als", base):
        with pytest.raises(FileExistsError):
            bridge.export_arrangement(data, base, target)
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_independently_rounded_warp_end_keeps_interior_points(tmp_path):
    data = timeline(tmp_path)
    row = data["tracks"][0]
    data["tracks"] = [row]
    row.update(deck="A", start_beats=139.5974812, length_beats=14.99646319,
               cue=0., warp_points=[(0.,0.), (3.125,6.), (6.296625554,14.99646319)])
    path = tmp_path/"rounded.als"
    bridge.export_arrangement(data, template(tmp_path), path)
    restored = bridge.import_arrangement(path)["tracks"][0]
    pts = restored["warp_points"]
    assert len(pts) == 3 and pts[1] == (3.125,6.)
    assert pts[2][0] == pytest.approx(6.296625554)
    assert pts[2][1] == pytest.approx(restored["length_beats"], abs=1e-10)
    assert all(b > a and d > c for (a,c),(b,d) in zip(pts,pts[1:]))
