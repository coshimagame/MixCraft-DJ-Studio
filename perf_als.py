#!/usr/bin/env python3
"""演奏データ → .als 書き出し (MixCraft DJ Studio / MixAble).

ユーザー方向 (2026-11-27): 「アプリで完結 Liveで修整が理想」。
アプリで演奏した操作ログ (performance.py が再構成する) を、
ユーザーの Live テンプレート .als に注入して「Live で開いて
直せるセット」を作る。als_writer.py と同じ方針:

  - クリップ XML は捏造しない。ベース .als の既存 AudioClip を
    複製し、Arrangement (オーディオトラックは MainSequencer /
    Sample / ArrangerAutomation / Events、マスターは
    FreezeSequencer / AudioSequencer / Sample 配下) に演奏した
    位置・区間で置く。入れ物の場所は pass 27 の実機検証で確定
    した: 以前使っていた ClipTimeable は MIDI トラック用で、
    オーディオトラックに書いても Live 10.1.43 は丸ごと無視
    した (ユーザーの実ファイルでは本物の Sample /
    ArrangerAutomation が空のまま残り、書き出し分だけが
    ClipTimeable に入っていた)。
  - オートメーションはトラック直下の AutomationEnvelopes / Envelopes に
    AutomationEnvelope (EnvelopeTarget / PointeeId → パラメータの
    AutomationTarget Id) として書く。対象パラメータがテン
    プレート内に見つからないエンベロープは書かず、警告する
    (存在しないパラメータを発明しない)。
  - ベース .als は上書きしない。

対象パラメータの探し方 (テンプレート = Remote Script 用に
Utility + EQ Three + Auto Filter を積んだデッキ構成が前提):
  - チャンネル音量: DeviceChain / Mixer / Volume
    (クロスフェーダーは performance.build_perf_plan が焼き込む)
  - GAIN: StereoGain (Utility) の Gain (素の値域は振幅)
  - EQ: FilterEQ3 (EQ Three) の GainLo / GainMid / GainHi (振幅)
  - FILTER: AutoFilter の Cutoff (Hz)。中央を跨ぐ演奏では
    FilterType (0=LP / 1=HP) のエンベロープも書く。片側だけの
    演奏では、出力側デバイスの FilterType 初期値を演奏した
    側へ合わせる (テンプレ側が逆タイプだと、カットオフだけ
    写してもフィルターの向きが逆になるため)。一度も触らな
    かったデッキには FILTER 系を一切書かない。
  - テンポ: MasterTrack (Live 12 は MainTrack) の Tempo

pass 28: エンベロープの値域は Live の素の値域に統一した
(performance.py の docstring に実テンプレ Manual 値の証拠)。
以前は GAIN / EQ を dB、FILTER をノブ位置で書いており、Live
では無音・無効値・最小値張り付きになっていた。

pass 30: 同じ演奏を Session ビューにも並べる (ユーザーの
ビジョン 2026-11-28: Arrangement で直せるだけでなく、同じ
セットを Live の Session でそのままもう一度 DJ できるよう
に)。デッキのトラックごとに、演奏した曲を演奏順に ClipSlot
へ 1 曲 1 スロット (再演は 2 スロット)。クリップはその
トラック自身のセッションクリップの複製で、開始位置は演奏
の開始位置、終わりは曲末。トラックにセッションクリップが
無ければ警告して Arrangement のみにする。

pass 34: 書き出し時に、デッキトラックのデバイス静的値
(Manual) をニュートラルへ戻す。土台テンプレートは実セット
から保存された物で、静的値には作成時の状態が残る (ユーザーの
実テンプレでは、Remote Script のテストで倒し切った EQ Three
が低域 0.000316 = -inf のまま保存されていた)。エンベロープは
演奏区間しか覆わないので、エンベロープの無い Session クリップ
や範囲外の Arrangement はその静的値で鳴り、「演奏は入って
いるのにデッキの音が出ない」ことになる。エンベロープと
クリップには一切触らない。

検証範囲: tests/test_perf_als.py で合成 fixture に対して注入 →
再パース検証まで。生成した .als を本物の Live 10 が開けるか、
エンベロープが意図通り効くかは実機確認が別途必要。
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import als_writer

AlsError = als_writer.AlsError
_set_value = als_writer._set_value
_get_value = als_writer._get_value
_fmt = als_writer._fmt


# ---------------------------------------------------------------------------
# パラメータ探索
# ---------------------------------------------------------------------------

def _target_id(param_el):
    """パラメータ要素の AutomationTarget Id (無ければ None)。"""
    if param_el is None:
        return None
    target = param_el.find("AutomationTarget")
    if target is None:
        return None
    raw = target.get("Id")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _device(track, tag):
    """トラックのデバイス要素を探す。

    本物の Live 10 ではデバイスは DeviceChain / DeviceChain /
    Devices の中に入っている (ユーザーの実テンプレで確認)。
    以前は外側 DeviceChain の直接の子しか見ておらず、実テンプ
    レートでは Mixer (直接の子) 以外の全デバイス — Utility /
    EQ Three / Auto Filter — を見落として、GAIN・EQ・FILTER
    のエンベロープが全部書けていなかった。Devices の中を
    優先し、直接の子 (合成フィクスチャの形) にも当てる。"""
    chain = track.find("./DeviceChain")
    if chain is None:
        return None
    for devices in chain.iter("Devices"):
        for el in devices:
            if el.tag == tag:
                return el
    for el in chain:
        if el.tag == tag:
            return el
    return None


def _param(track, spec):
    """spec ('mixer', 名前) / ('device', デバイスタグ, 候補名...) →
    パラメータ要素 (無ければ None)。"""
    if spec[0] == "mixer":
        mixer = track.find("./DeviceChain/Mixer")
        return mixer.find(spec[1]) if mixer is not None else None
    device = _device(track, spec[1])
    if device is None:
        return None
    for name in spec[2]:
        el = device.find(name)
        if el is not None:
            return el
    return None


DECK_TARGETS = {
    "volume": ("mixer", "Volume"),
    "gain": ("device", "StereoGain", ("Gain",)),
    "eq_low": ("device", "FilterEQ3", ("GainLo", "GainLow")),
    "eq_mid": ("device", "FilterEQ3", ("GainMid", "GainMiddle")),
    "eq_high": ("device", "FilterEQ3", ("GainHi", "GainHigh")),
    # 実 Live 10.1.43 の AutoFilter のカットオフは <Cutoff>
    # (直接の子に Frequency は無い — 奥にある同名要素は LFO
    # 側で別物)。フィクスチャ等の旧形に Frequency も残す。
    "filter": ("device", "AutoFilter", ("Cutoff", "Frequency")),
    # Pass 28: フィルターの向き (0=LP / 1=HP)。中央を跨ぐ
    # 演奏でエンベロープとして書き、片側だけの演奏では出力
    # 側の Manual を合わせる (inject_perf の filter_sides)。
    "filter_type": ("device", "AutoFilter", ("FilterType",)),
}


# Pass 34: 書き出し時にデッキトラックの静的値 (Manual) を戻す
# ニュートラル値。値域は pass 28 の素の値域: 音量 / GAIN / EQ は
# 振幅 (1.0 = 0 dB)、フィルターカットオフは Hz (中央 = 全開は
# performance._filter_hz(0.5) と同じ 20000 Hz)、
# FilterType は 0 = LP。
STATIC_NEUTRALS = (
    ("volume", 1.0),
    ("gain", 1.0),
    ("eq_low", 1.0),
    ("eq_mid", 1.0),
    ("eq_high", 1.0),
    ("filter", 20000.0),
    ("filter_type", 0),
)


def _neutralise_statics(track, keep_filter_type=False):
    """デッキトラックの静的 (Manual) 値をニュートラルに戻す
    (pass 34)。戻したパラメータ数を返す。

    対象は Mixer の Volume、Utility (StereoGain) の Gain、
    EQ Three (FilterEQ3) の 3 バンド、Auto Filter の Cutoff と
    FilterType。デバイスの OnOff には触らない。パラメータが
    土台に無いものは黙って飛ばす (存在しないパラメータを発明
    しない、従来の方針)。エンベロープとクリップは別要素なの
    で、ここでは一切触らない。

    keep_filter_type のデッキは FilterType を戻さない: 片側だけ
    のフィルター演奏では pass 28 の調整が演奏した向きへ Manual
    を合わせており、そちらが正しい初期値になるため。"""
    count = 0
    for key, neutral in STATIC_NEUTRALS:
        if key == "filter_type" and keep_filter_type:
            continue
        param = _param(track, DECK_TARGETS[key])
        if param is None:
            continue
        _set_value(param, "Manual", neutral)
        count += 1
    return count


def _master_track(root):
    live_set = root.find("LiveSet")
    if live_set is None:
        return None
    master = live_set.find("MasterTrack")
    return master if master is not None else live_set.find("MainTrack")


def _tempo_param(root):
    master = _master_track(root)
    if master is None:
        return None
    for tempo in master.iter("Tempo"):
        return tempo
    return None


# ---------------------------------------------------------------------------
# Arrangement の入れ物
# ---------------------------------------------------------------------------

def _timeable_sample(track):
    """Arrangement の入れ物 (<Sample>) を返す (pass 27 実機確定)。

    オーディオトラック: DeviceChain / MainSequencer / Sample。
    マスター: DeviceChain / FreezeSequencer / AudioSequencer /
    Sample (マスターに MainSequencer は無い)。FreezeSequencer
    直下の Sample はフリーズ用の別物なので踏まない。無ければ
    None — ClipTimeable のような「Live が読まない入れ物」を
    作って成功したことにはしない。"""
    chain = track.find("./DeviceChain") if track is not None else None
    if chain is None:
        return None
    sequencer = chain.find("MainSequencer")
    if sequencer is not None:
        sample = sequencer.find("Sample")
        if sample is not None:
            return sample
    for audio_sequencer in chain.iter("AudioSequencer"):
        sample = audio_sequencer.find("Sample")
        if sample is not None:
            return sample
    return None


def _arranger(track):
    """Return clip events and the separate track automation container.

    Live 10.1.43 saves parameter automation at the track root, not
    inside MainSequencer/Sample/ArrangerAutomation (which holds clips).
    """
    sample = _timeable_sample(track)
    if sample is None:
        raise AlsError(
            "トラックに Arrangement の入れ物 (Sample) がありません")
    arranger = sample.find("ArrangerAutomation")
    if arranger is None:
        arranger = ET.SubElement(sample, "ArrangerAutomation")
    events = arranger.find("Events")
    if events is None:
        events = ET.SubElement(arranger, "Events")
    return events, _automation_envelopes(track)


def _automation_envelopes(track):
    container = track.find("AutomationEnvelopes")
    if container is None:
        container = ET.SubElement(track, "AutomationEnvelopes")
    envelopes = container.find("Envelopes")
    if envelopes is None:
        envelopes = ET.SubElement(container, "Envelopes")
    return envelopes


# ---------------------------------------------------------------------------
# クリップ / エンベロープの生成
# ---------------------------------------------------------------------------

def _scrub_donor_ref(file_ref, audio_file, stat):
    """FileRef を演奏したファイルの参照として一貫させる (pass 27)。

    実ファイルの解剖で確認した問題: 複製元の FileRef には、差し替え
    先とは別ファイル (ドナー) の <Name> が残り、実 Live 10 形式では
    相対パス要素 (RelativePathElement) と <Data> (絶対パスの blob)
    もドナーのファイルのまま残っていた。Path だけ差し替えた参照は
    「名前と中身が食い違う」ので、Live のファイル解決がドナー側に
    引っ張られかねない。ここで:

      - <Name> を演奏ファイル名に合わせる
      - 相対参照 (RelativePath の子要素) を空にし、HasRelativePath
        を false にする — ファイルの同一性は絶対 <Path> だけにする
      - <Data> はドナーの blob を消すのでなく、演奏ファイルの
        絶対パスで書き直す — 実 Live 10 形式は「絶対パスの
        UTF-16LE (+ 終端 NUL) の hex」(実テンプレのドナーで確認)
      - <SearchHint> の子要素 (ドナーのパスの残り) を消す
    """
    abs_path = (str(audio_file.resolve()) if stat is not None
                else str(audio_file))
    _set_value(file_ref, "Path", abs_path)
    _set_value(file_ref, "Name", audio_file.name)
    _set_value(file_ref, "RelativePath", "")
    rel = file_ref.find("RelativePath")
    if rel is not None:
        for child in list(rel):
            rel.remove(child)
    _set_value(file_ref, "HasRelativePath", False)
    data = file_ref.find("Data")
    if data is not None:
        data.text = (abs_path + "\0").encode("utf-16-le").hex().upper()
    hint = file_ref.find("SearchHint")
    if hint is not None:
        for child in list(hint):
            hint.remove(child)
        hint.text = None


def _apply_sample_ref(clip, entry, report):
    """クリップの FileRef / SampleRef を演奏ファイルの参照に
    一貫させる (Arrangement / Session 共通)。曲の長さ (秒) を
    返す — entry の値が無ければ実ファイルから測った値、どちら
    も無ければ None。"""
    file_path = entry.get("file") or ""
    sample_ref = clip.find("SampleRef")
    file_ref = clip.find(".//FileRef")
    audio_file = Path(file_path)
    stat = audio_file.stat() if audio_file.is_file() else None
    if stat is None:
        report["warnings"].append(
            f"{entry.get('name')}: ファイルがこの PC に無いため "
            "サイズ/日付は元のままです")
    if file_ref is not None:
        _scrub_donor_ref(file_ref, audio_file, stat)
        if stat is not None:
            _set_value(file_ref, "OriginalFileSize", stat.st_size)
        _set_value(file_ref, "OriginalCrc", 0)
    duration = entry.get("duration_seconds")
    if sample_ref is not None:
        if stat is not None:
            _set_value(sample_ref, "LastModDate", int(stat.st_mtime))
        info = als_writer.wav_info(audio_file) if stat is not None else None
        if info is not None:
            _set_value(sample_ref, "DefaultDuration", info[0])
            _set_value(sample_ref, "DefaultSampleRate", info[1])
            if duration is None:
                duration = info[0] / info[1]
        elif duration:
            rate = _get_value(sample_ref, "DefaultSampleRate", "44100")
            try:
                rate = int(float(rate))
            except (TypeError, ValueError):
                rate = 44100
            _set_value(sample_ref, "DefaultDuration",
                       int(round(duration * rate)))
    return duration


def _set_clip_region(clip, start_beats, end_beats, duration, bpm,
                     report, entry):
    """クリップの再生区間 (CurrentStart / CurrentEnd、Loop、
    Warp マーカー) を設定する (Arrangement / Session 共通)。"""
    _set_value(clip, "CurrentStart", start_beats)
    _set_value(clip, "CurrentEnd", end_beats)
    _set_value(clip, "IsWarped", True)
    loop_el = clip.find("Loop")
    if loop_el is None:
        loop_el = ET.SubElement(clip, "Loop")
    _set_value(loop_el, "LoopStart", start_beats)
    _set_value(loop_el, "LoopEnd", end_beats)
    _set_value(loop_el, "StartRelative", 0)
    _set_value(loop_el, "LoopOn", False)
    _set_value(loop_el, "OutMarker", end_beats)
    _set_value(loop_el, "HiddenLoopStart", start_beats)
    _set_value(loop_el, "HiddenLoopEnd", end_beats)
    if duration and bpm:
        markers = clip.find("WarpMarkers")
        if markers is None:
            markers = ET.SubElement(clip, "WarpMarkers")
        for child in list(markers):
            markers.remove(child)
        for sec, beat in ((0.0, 0.0), (float(duration),
                                       duration * bpm / 60.0)):
            marker = ET.SubElement(markers, "WarpMarker")
            marker.set("Id", "0")  # 後段の Id 振り直しで一意化する
            marker.set("SecTime", _fmt(sec))
            marker.set("BeatTime", _fmt(beat))
    else:
        report["warnings"].append(
            f"{entry.get('name')}: 曲の長さまたは BPM が無いため "
            "Warp マーカーは元のままです")


def _realloc_ids(clip, allocator):
    for el in clip.iter():
        if el.get("Id") is not None:
            el.set("Id", str(allocator.alloc()))


def _prepare_perf_clip(template, entry, allocator, report):
    """複製したクリップに演奏セグメント 1 つ分を反映する。"""
    clip = copy.deepcopy(template)
    clip.set("Time", _fmt(entry["time_beats"]))
    _set_value(clip, "Name", entry.get("name") or "")
    duration = _apply_sample_ref(clip, entry, report)
    _set_clip_region(clip, entry["offset_beats"], entry["end_beats"],
                     duration, entry.get("bpm"), report, entry)
    # Live 10's Arrangement CurrentStart/End are ABSOLUTE timeline
    # bounds, unlike the source-relative Loop region (confirmed by a
    # Live-authored save). Using source end here truncated late clips.
    start = entry["time_beats"]
    length = entry.get("length_beats", entry["end_beats"] - entry["offset_beats"])
    _set_value(clip, "CurrentStart", start)
    _set_value(clip, "CurrentEnd", start + length)
    warp = entry.get("warp_points") or []
    if len(warp) >= 2 and all(s1 > s0 and b1 > b0
            for (s0, b0), (s1, b1) in zip(warp, warp[1:])):
        # Keep tempo changes within a coalesced song editable without
        # changing its performed duration. Session keeps its original grid.
        markers = clip.find("WarpMarkers")
        if markers is None:
            markers = ET.SubElement(clip, "WarpMarkers")
        markers.clear()
        for sec, beat in warp:
            ET.SubElement(markers, "WarpMarker", Id="0",
                          SecTime=_fmt(sec), BeatTime=_fmt(beat))
        for key in ("LoopEnd", "OutMarker", "HiddenLoopEnd"):
            _set_value(clip.find("Loop"), key, warp[-1][1])
    elif warp:
        report["warnings"].append(
            f"{entry.get('name')}: 逆方向のジョグは Warp で再現できないため、"
            "元の拍グリッドを使用しました")
    _realloc_ids(clip, allocator)
    return clip


# ---------------------------------------------------------------------------
# Session ビュー (pass 30)
# ---------------------------------------------------------------------------

def _session_donor(track):
    """そのトラック自身のセッションスロットにある最初の
    AudioClip (そのトラックの Session クリップの複製元)。
    無ければ None — 他トラックのクリップやスケルトンで代用
    しない (形を発明しない)。"""
    try:
        slots = als_writer._slots(track)
    except AlsError:
        return None
    for slot in slots:
        value = als_writer._slot_value(slot)
        if value is not None:
            clip = value.find("AudioClip")
            if clip is not None:
                return clip
    return None


def _prepare_session_clip(template, entry, allocator, report):
    """Session 用クリップ: 演奏した曲を、演奏の開始位置
    (ホットキュー / 再生開始位置 = entry の offset) から曲の
    終わりまで入れた形にする。Live の Session でそのまま
    もう一度 DJ するための置き方で、Arrangement のセグメント
    (演奏区間だけ) とは終わりが違う。曲の長さが分からなけれ
    ば演奏区間の終わりで代用する。"""
    clip = copy.deepcopy(template)
    clip.set("Time", "0")
    _set_value(clip, "Name", entry.get("name") or "")
    duration = _apply_sample_ref(clip, entry, report)
    bpm = entry.get("bpm")
    end_beats = entry["end_beats"]
    if duration and bpm:
        end_beats = float(duration) * float(bpm) / 60.0
    _set_clip_region(clip, entry["offset_beats"], end_beats,
                     duration, bpm, report, entry)
    _realloc_ids(clip, allocator)
    return clip


def _make_envelope(pointee_id, points, allocator, discrete=False):
    envelope = ET.Element("AutomationEnvelope", Id=str(allocator.alloc()))
    target = ET.SubElement(envelope, "EnvelopeTarget")
    pointee = ET.SubElement(target, "PointeeId")
    pointee.set("Value", str(pointee_id))
    automation = ET.SubElement(envelope, "Automation")
    events = ET.SubElement(automation, "Events")
    # Many MIDI messages can be drained in one audio callback. Only the
    # final value at that audio-frame timestamp is audible. Keeping dozens
    # of coincident breakpoints also makes Live 10's envelope editor unsafe.
    ordered = sorted(dict(points).items())
    if ordered and ordered[0][0] > -63072000:
        ordered.insert(0, (-63072000, ordered[0][1]))
    for beats, value in ordered:
        event = ET.SubElement(events, "EnumEvent" if discrete else "FloatEvent")
        event.set("Id", str(allocator.alloc()))
        event.set("Time", _fmt(beats))
        event.set("Value", _fmt(int(value) if discrete else value))
    view = ET.SubElement(automation, "AutomationTransformViewState")
    _set_value(view, "IsTransformPending", False)
    ET.SubElement(view, "TimeAndValueTransforms")
    return envelope


def _write_envelope(track, pointee_id, points, allocator, discrete=False):
    """Replace this parameter only; preserve unrelated template automation."""
    envelopes = _automation_envelopes(track)
    for existing in list(envelopes):
        target = existing.find("EnvelopeTarget/PointeeId")
        if target is not None and target.get("Value") == str(pointee_id):
            envelopes.remove(existing)
    envelopes.append(_make_envelope(pointee_id, points, allocator, discrete))


# ---------------------------------------------------------------------------
# 本体
# ---------------------------------------------------------------------------

def _clear_arrangement(track):
    """トラックの ArrangerAutomation の中身 (クリップとエンベロープ)
    を空にする。取り除いたクリップ数を返す。入れ物が無ければ何も
    しない (作りもしない)。

    掃除先は本物の入れ物 (Sample 配下)。加えて、pass 27 以前の
    書き出しを土台にした場合に残る旧入れ物 (MainSequencer /
    ClipTimeable 配下) も空にする — Live には見えないが、出力の
    Arrangement は「この演奏だけ」という約束をファイル上でも
    守るため。"""
    if track is None:
        return 0
    arrangers = []
    sample = _timeable_sample(track)
    if sample is not None:
        arranger = sample.find("ArrangerAutomation")
        if arranger is not None:
            arrangers.append(arranger)
    chain = track.find("./DeviceChain")
    sequencer = chain.find("MainSequencer") if chain is not None else None
    timeable = sequencer.find("ClipTimeable") \
        if sequencer is not None else None
    if timeable is not None:
        legacy = timeable.find("ArrangerAutomation")
        if legacy is not None:
            arrangers.append(legacy)
    removed = 0
    for arranger in arrangers:
        events = arranger.find("Events")
        if events is not None:
            removed += len([el for el in events
                            if el.tag in ("AudioClip", "MidiClip")])
            for child in list(events):
                events.remove(child)
        envelopes = arranger.find("Envelopes")
        if envelopes is not None:
            for child in list(envelopes):
                envelopes.remove(child)
    return removed


def inject_perf(root, plan) -> dict:
    """パース済み .als の root に演奏プランを注入する。報告 dict。"""
    tracks = als_writer._audio_tracks(root)
    if len(tracks) < 2:
        raise AlsError(
            f"AudioTrack が {len(tracks)} 本しかありません (Deck A / B の 2 本が必要)")
    deck_tracks = {"A": tracks[0], "B": tracks[1]}
    # A template saved far beyond this performance opens on silence. This
    # is a new performance, so do not inherit its cursor or loop/punch state.
    transport = root.find("LiveSet/Transport")
    if transport is not None:
        _set_value(transport, "CurrentTime", 0)
        for name in ("LoopOn", "PunchIn", "PunchOut"):
            _set_value(transport, name, False)
    report = {"clips_written": 0, "decks": {"A": 0, "B": 0},
              "session_clips": {"A": 0, "B": 0},
              "slots_extended": {}, "scenes_extended": 0,
              "envelopes_written": {}, "donor": None, "tempo_set": False,
              "arrangement_cleared": 0, "statics_neutralised": {},
              "warnings": list(plan.get("warnings") or [])}

    donor = als_writer._find_donor_clip(deck_tracks.values(), root)
    if donor is not None:
        report["donor"] = "clone"
        # Pass 27: 複製元は先に確保してから土台を掃除する (掃除で
        # ツリーから外れても複製元として使えるように)。
        template = copy.deepcopy(donor)
    else:
        report["donor"] = "skeleton"
        report["warnings"].append(
            "ベース .als に既存クリップが無いため、最小スケルトンでクリップを"
            "作りました。この経路は実機未検証です (テンプレートに試しクリップを"
            "1 つ入れて保存し直すと、複製経路になります)")
        template = als_writer._skeleton_clip()

    # Pass 27: 土台 .als 自身の Arrangement に残っているクリップ /
    # エンベロープは演奏ではないので、書き込む前に取り除く (実機の
    # 土台は実セットから保存された物で、前の内容が残り得る)。出力の
    # Arrangement は「この演奏だけ」になる。セッション側のスロット
    # (複製元の置き場) には触らない。
    cleared = 0
    for track in deck_tracks.values():
        cleared += _clear_arrangement(track)
        # A saved Session launch overrides Arrangement automation, even
        # when transport is stopped. Start the exported performance in
        # Arrangement; its Session clips remain available to launch later.
        _set_value(track, "SavedPlayingSlot", -1)
        _set_value(track, "SavedPlayingOffset", 0)
    cleared += _clear_arrangement(_master_track(root))
    report["arrangement_cleared"] = cleared
    if cleared:
        report["warnings"].append(
            f"土台 .als の Arrangement に残っていたクリップ {cleared} 個を"
            "取り除いてから書き出しました")

    allocator = als_writer._IdAllocator(root)
    # Channel-volume automation already includes the performed crossfade.
    # A template's A/B assignment would apply Live's crossfader AGAIN.
    # Live 10 CrossFadeState: 0=A, 1=unassigned, 2=B (template return tracks
    # and master use 1). Leave the master fader itself untouched.
    for letter, track in deck_tracks.items():
        assignment = _param(track, ("mixer", "CrossFadeState"))
        if assignment is not None:
            _set_value(assignment, "Manual", 1)
            target = _target_id(assignment)
            if target is not None:
                _write_envelope(track, target, [(0, 1)], allocator, discrete=True)
            report["warnings"].append(
                f"Deck {letter}: クロスフェードは音量カーブへ反映済みのため、"
                "Live の A/B 割当を解除しました。Session で再演する時は再割当してください")
    arrangers = {}
    for deck in ("A", "B"):
        entries = (plan.get("clips") or {}).get(deck) or []
        if not entries:
            continue
        events_el, _ = _arranger(deck_tracks[deck])
        arrangers[deck] = events_el
        for entry in entries:
            events_el.append(
                _prepare_perf_clip(template, entry, allocator, report))
            report["clips_written"] += 1
            report["decks"][deck] += 1

    # Pass 30 (user vision 2026-11-28): the SAME performance
    # also goes to the Session view, so the set can be DJ'd
    # again inside Live. Per deck track, one session clip per
    # performed song, in performance order, filling successive
    # ClipSlots (a reprise gets two slots — pass 28.1's rule).
    # Each clip is a clone of THAT track's own session donor,
    # with the file reference fully rewritten and the region
    # running from the played start offset to the end of the
    # song. Only the slots filled are replaced; the rest of
    # the template (devices, routing, remaining slots) is
    # untouched. A track with no session donor gets a plain
    # warning, never an invented clip shape.
    session_needed = 0
    for deck in ("A", "B"):
        entries = (plan.get("clips") or {}).get(deck) or []
        if not entries:
            continue
        track = deck_tracks[deck]
        session_donor = _session_donor(track)
        if session_donor is None:
            report["warnings"].append(
                f"Deck {deck} のトラックにセッション用クリップが無い"
                "ため、Session ビューへの配置はできませんでした "
                "(Arrangement には書き出されています。テンプレートの "
                "そのトラックにクリップを 1 つ入れて保存し直すと、"
                "Session にも並ぶようになります)")
            continue
        session_template = copy.deepcopy(session_donor)
        try:
            slots = als_writer._ensure_slots(
                track, len(entries), report, deck,
                allocator=allocator)
        except AlsError:
            report["warnings"].append(
                f"Deck {deck} のトラックにクリップスロットが無いため、"
                "Session ビューへの配置はできませんでした")
            continue
        session_needed = max(session_needed, len(entries))
        for slot_el, entry in zip(slots, entries):
            value = als_writer._slot_value(slot_el)
            if value is None:
                report["warnings"].append(
                    f"{entry.get('name')}: スロットの入れ物 (Value) が"
                    "無く、Session に配置できませんでした")
                continue
            for child in list(value):
                value.remove(child)
            value.append(_prepare_session_clip(
                session_template, entry, allocator, report))
            report["session_clips"][deck] += 1
    if session_needed:
        als_writer._ensure_scenes(root, session_needed, report,
                                  allocator)

    for key, points in (plan.get("envelopes") or {}).items():
        if not points:
            continue
        if key in ("tempo", "master"):
            master = _master_track(root)
            param = (_tempo_param(root) if key == "tempo" else
                     _param(master, ("mixer", "Volume"))
                     if master is not None else None)
            if param is None or master is None:
                report["warnings"].append(
                    f"MasterTrack の {key} が無く、エンベロープは書けませんでした")
                continue
            pointee = _target_id(param)
            if pointee is None:
                report["warnings"].append(
                    f"MasterTrack の {key} に AutomationTarget が無く、"
                    "エンベロープは書けませんでした")
                continue
            _write_envelope(master, pointee, points, allocator)
            if key == "master":
                _set_value(param, "Manual", points[0][1])
            report["envelopes_written"][key] = len(points)
            continue
        name, _, letter = key.rpartition("_")
        track = deck_tracks.get(letter)
        spec = DECK_TARGETS.get(name)
        if track is None or spec is None:
            report["warnings"].append(f"未知のエンベロープです: {key}")
            continue
        pointee = _target_id(_param(track, spec))
        if pointee is None:
            report["warnings"].append(
                f"Deck {letter} の {name} の書き込み先がテンプレートに"
                "無いため、そのエンベロープは書けませんでした")
            continue
        _write_envelope(track, pointee, points, allocator,
                        discrete=name == "filter_type")
        report["envelopes_written"][key] = len(points)

    # Pass 28: a single-sided filter performance needs the
    # OUTPUT device's FilterType to start on the performed side
    # (the Cutoff envelope alone would sweep the template's own
    # type — the real template sits on HP). A performance that
    # crossed the centre carries a FilterType envelope instead,
    # and an untouched filter ('none' / absent) leaves the
    # device exactly as the template has it. Only the exported
    # copy changes; the base file is never written.
    for letter, side in (plan.get("filter_sides") or {}).items():
        if side not in ("lp", "hp"):
            continue
        track = deck_tracks.get(letter)
        param = _param(track, DECK_TARGETS["filter_type"]) \
            if track is not None else None
        if param is None:
            report["warnings"].append(
                f"Deck {letter} の FilterType がテンプレートに無いため、"
                "フィルターの向き (LP / HP) を合わせられませんでした")
            continue
        want = "0" if side == "lp" else "1"
        if _get_value(param, "Manual") != want:
            _set_value(param, "Manual", int(want))
            report["warnings"].append(
                f"Deck {letter} のフィルタータイプを "
                f"{'LP' if side == 'lp' else 'HP'} に合わせました "
                "(演奏のフィルター方向)")

    # Pass 34: neutralise the deck tracks' static (Manual)
    # device values inherited from the base template, so
    # regions with no envelope coverage — above all the
    # Session clips — do not play through whatever state the
    # template happened to be saved in. This runs AFTER the
    # pass-28 FilterType adjustment above: for a deck with a
    # single-sided filter performance, that adjustment has
    # already set FilterType to the performed side, which is
    # the correct starting value and is kept.
    filter_decided = {letter for letter, side
                      in (plan.get("filter_sides") or {}).items()
                      if side in ("lp", "hp")}
    for letter in ("A", "B"):
        report["statics_neutralised"][letter] = \
            _neutralise_statics(
                deck_tracks[letter],
                keep_filter_type=letter in filter_decided)

    als_writer._set_tempo(root, plan.get("set_bpm"), report)
    allocator.finish()
    return report


def _track_meta(paths, setlist_data=None, durations=None, bpms=None,
                grids=None):
    """{パス: {'bpm','name','duration_seconds',...}} を組み立てる。

    長さは soundfile で実測 (失敗したら None)、BPM と名前は
    セットリストの該当エントリ (パス完全一致 → ファイル名一致)
    から。呼び出し側が渡した durations / bpms が最優先。
    grids ({パス: {'beat_offset','bar_offset'}}、pass 28) は
    小節合わせ用のグリッド情報で、呼び出し側 (アプリ) が解析
    キャッシュとデッキ上の曲から渡す。
    """
    grids = grids or {}
    durations = dict(durations or {})
    bpms = dict(bpms or {})
    entries = (setlist_data or {}).get("tracks") or []
    meta = {}
    for path in paths:
        entry = None
        for candidate in entries:
            cpath = candidate.get("path")
            if cpath and (cpath == path
                          or Path(cpath).name == Path(path).name):
                entry = candidate
                break
        seconds = durations.get(path)
        if seconds is None:
            try:
                import soundfile as sf
                seconds = sf.info(path).duration
            except Exception:
                seconds = None
        bpm = bpms.get(path) or (entry or {}).get("bpm")
        name = None
        if entry:
            title = entry.get("title")
            artist = entry.get("artist")
            if title and artist:
                name = f"{title} — {artist}"
            elif title:
                name = title
            if seconds is None:
                seconds = entry.get("duration_seconds")
        grid = grids.get(path) or {}
        meta[path] = {"bpm": bpm, "name": name,
                      "duration_seconds": seconds,
                      "beat_offset": grid.get("beat_offset"),
                      "bar_offset": grid.get("bar_offset")}
    return meta


def generate(base_path, events_source, out_path, set_bpm=None,
             setlist_data=None, durations=None, bpms=None,
             grids=None) -> dict:
    """ベース .als + 操作ログ → 演奏 .als。報告 dict を返す。

    grids は {パス: {'beat_offset','bar_offset'}} (pass 28 の
    小節合わせ用)。CLI からは渡らないので、その場合は小節
    合わせなし (従来通り) で書き出す。"""
    import performance  # Keep offline plan injection free of DSP dependencies.
    events = performance.load_events(events_source)
    paths = []
    for event in events:
        if event.get("action") == "load" and event.get("value") \
                and event["value"] not in paths:
            paths.append(event["value"])
    meta = _track_meta(paths, setlist_data, durations, bpms, grids)
    if set_bpm is None and setlist_data is not None:
        from setlist import display_summary
        set_bpm = display_summary(setlist_data)["set_bpm"]
    if set_bpm is None:
        raise AlsError(
            "SET BPM が決まりません (セットリストか --set-bpm が必要です)")
    recon = performance.reconstruct(
        events,
        durations={p: m["duration_seconds"] for p, m in meta.items()
                   if m["duration_seconds"]},
        bpms={p: m["bpm"] for p, m in meta.items() if m["bpm"]},
        set_bpm=set_bpm)
    # Pass 27: 再生区間が 1 つも無い記録 (読み込んだだけ / 再起動後
    # のつまみだけ / 試聴だけ / 音声が止まっていて時刻が進まなかっ
    # た) からは、空のセットを黙って書き出さず、理由を言って断る。
    # 実機で「書き出せたのに何も入っていない」が起きた経路。
    if not any(recon["segments"][i] for i in (0, 1)):
        raise AlsError(
            "記録の中に再生した区間が無いため、書き出せる演奏があり"
            "ません。曲を再生してから「Live用に書き出し」を押して"
            "ください (読み込みだけ・試聴だけでは演奏になりません)")
    plan = performance.build_perf_plan(recon, set_bpm, meta)
    tree = als_writer.load_als(base_path)
    report = inject_perf(tree.getroot(), plan)
    als_writer.write_als(tree, out_path)
    report["segments"] = {letter: len(recon["segments"][i])
                          for i, letter in enumerate("AB")}
    # Pass 28 (user workflow 2026-11-28): he deletes the app's
    # mix record when he moves over to Live, so an export would
    # outlive the only record of the performance it came from.
    # Save a copy of the journal next to the .als — same folder,
    # output name + '-events.json' — so the pair always survives
    # together. 操作保存's behaviour is unchanged; this is an
    # additional copy made by the export itself.
    report["events_copy"] = _save_events_copy(events, out_path)
    return report


def _events_copy_path(out_path):
    p = Path(out_path)
    if p.suffix.lower() == ".als":
        return str(p.with_name(p.name[:-4] + "-events.json"))
    return str(p) + "-events.json"


def _save_events_copy(events, out_path):
    """書き出しと対になるジャーナルのコピーを保存し、その
    パスを返す。失敗しても書き出し自体は成功扱い (None)。"""
    try:
        import performance
        target = _events_copy_path(out_path)
        Path(target).write_text(json.dumps(
            {"schema": 1, "sample_rate": performance.RATE,
             "events": events},
            ensure_ascii=False, indent=2, default=str),
            encoding="utf-8")
        return target
    except Exception:
        return None


def validate_base(path):
    """ベース .als が書き出しに使えるかを先に確かめる (pass 24)。

    (reason, has_donor) を返す。reason が None なら使える。
    reason は 'missing' (ファイルが無い) / 'not_als' (Live の
    セットとして読めない) / 'few_tracks' (AudioTrack が 2 本
    未満 — inject_perf が要求する) のいずれか。has_donor は
    複製元のクリップがあるかどうか (無い場合は generate が
    スケルトン経路に落ちて警告する — 失敗ではない)。
    UI は reason を平易な言葉に訳してその場で伝える。
    """
    p = Path(path)
    if not p.is_file():
        return 'missing', False
    try:
        tree = als_writer.load_als(p)
        tracks = als_writer._audio_tracks(tree.getroot())
    except Exception:
        return 'not_als', False
    if len(tracks) < 2:
        return 'few_tracks', False
    try:
        donor = als_writer._find_donor_clip(tracks, tree.getroot())
    except Exception:
        donor = None
    return None, donor is not None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="演奏の操作ログをベース .als に注入して、Live で"
                    "開ける演奏セットを作ります")
    parser.add_argument("base", help="ベースにするテンプレート .als")
    parser.add_argument("events", help="操作保存したイベント JSON")
    parser.add_argument("out", help="出力先 .als (ベースとは別の名前)")
    parser.add_argument("--set-bpm", type=float, default=None,
                        help="セット BPM (省略時はセットリストから)")
    parser.add_argument("--setlist", default=None,
                        help="セットリスト JSON (曲名 / BPM / SET BPM の元)")
    args = parser.parse_args(argv)

    base = Path(args.base)
    if not base.is_file():
        print(f"NG: ベース .als が見つかりません: {base}", file=sys.stderr)
        return 2
    if Path(args.out).resolve() == base.resolve():
        print("NG: 出力先がベースと同じです。ベースを上書きしないため、"
              "別の名前を指定してください。", file=sys.stderr)
        return 2
    setlist_data = None
    if args.setlist:
        try:
            from setlist import load_setlist
            setlist_data = load_setlist(args.setlist)
        except Exception as exc:
            print(f"NG: セットリストが読めません: {exc}", file=sys.stderr)
            return 1
    try:
        report = generate(base, args.events, args.out,
                          set_bpm=args.set_bpm, setlist_data=setlist_data)
    except (AlsError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"NG: {exc}", file=sys.stderr)
        return 1
    envs = report["envelopes_written"]
    session = report.get("session_clips") or {}
    print(f"OK: クリップ {report['clips_written']} 個 / "
          f"エンベロープ {len(envs)} 本を書き出しました: {args.out}")
    print(f"  Session: Deck A {session.get('A', 0)} 個 / "
          f"Deck B {session.get('B', 0)} 個")
    print(f"  Deck A: {report['decks']['A']} / Deck B: {report['decks']['B']}"
          f" / クリップ元: {report['donor']} / テンポ設定: "
          f"{'済' if report['tempo_set'] else '未'}")
    for warning in report["warnings"]:
        print(f"  注意: {warning}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
