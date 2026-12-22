"""Bounded-memory stereo WAV rendering for MixAble's editable timeline.

No device initialisation. Source PCM is decoded in aligned, overlapping
pages. The engine supplies pitch preservation, crossover EQ, FILTER and
the final master limiter. No clipping or limiting is applied to the stems.
"""
from contextlib import ExitStack
import math
from pathlib import Path

import numpy as np
import soundfile as sf

from arrangement_to_live import build_plan, _number
from audio_resampling import convert_audio
from engine import Engine, RATE, _TimeStretcher, _new_deck, _soft_limit


_BLOCK = 4096
_PAGE = 32768


class _Source:
    """A small random-access window for the engine's WSOLA reader.

    A seek snaps the input to the same rational phase as conversion from
    frame zero. Overlap by more than the existing 48-tap half-length on
    either side so no artificial page-edge padding reaches the mix.
    """
    def __init__(self, stream):
        if stream.channels not in (1, 2) or not 8000 <= stream.samplerate <= 192000:
            raise ValueError("Expected mono or stereo audio at 8–192 kHz")
        self.stream = stream
        divisor = math.gcd(stream.samplerate, RATE)
        self.up, self.down = RATE // divisor, stream.samplerate // divisor
        self.guard = math.ceil(64 * max(self.up, self.down) / self.up) + 2
        self.frames = (stream.frames * self.up + self.down - 1) // self.down
        self.base = 0
        self.data = np.empty((0, 2), np.float32)

    def __len__(self):
        return self.frames

    def _fetch(self, start, stop):
        if self.base <= start and stop <= self.base + len(self.data):
            return
        if stop - start > _PAGE:
            raise ValueError("Unexpectedly long source request")
        # Read a small amount before the request too, as consecutive
        # WSOLA correlation windows can backtrack by a few hundred samples.
        self.base = max(0, start - 2048)
        end = min(self.frames, max(stop, self.base + _PAGE))
        first = max(0, (self.base * self.down // self.up - self.guard) // self.down)
        last = min(self.stream.frames, math.ceil(end*self.down/self.up) + self.guard)
        self.stream.seek(first * self.down)
        x = self.stream.read(last - first*self.down, dtype="float32", always_2d=True)
        if len(x) != last - first*self.down or not np.isfinite(x).all():
            raise ValueError("Truncated or non-finite source PCM")
        if self.stream.channels == 1:
            x = np.repeat(x, 2, axis=1)
        page = convert_audio(x, self.stream.samplerate, RATE)
        offset = self.base - first*self.up
        self.data = page[offset:offset + end-self.base]
        if len(self.data) != end-self.base:
            raise ValueError("Unexpected converted frame count")

    def __getitem__(self, item):
        if isinstance(item, slice):
            start, stop, step = item.indices(self.frames)
            if step != 1:
                raise ValueError("Only contiguous source slices are supported")
            self._fetch(start, stop)
            return self.data[start-self.base:stop-self.base]
        # The engine requests a short vector of valid positions at EOF.
        self._fetch(int(item.min()), int(item.max()) + 1)
        return self.data[item - self.base]


def _controls(plan):
    return {key: np.asarray(points, dtype=np.float64).T
            for key, points in plan["envelopes"].items()}


def _values(controls, key, beats, default=1.):
    if key not in controls:
        return np.full(len(beats), default)
    x, y = controls[key]
    return np.interp(beats, x, y)


def _knob(controls, sides, deck, beats):
    """Invert the engine's Hz mapping. FilterType is discrete, not a ramp."""
    if "filter_" + deck not in controls:
        return np.full(len(beats), .5)
    cutoff = _values(controls, "filter_" + deck, beats)
    if "filter_type_" + deck in controls:
        x, y = controls["filter_type_" + deck]
        hp = y[np.maximum(0, np.searchsorted(x, beats, side="right") - 1)] == 1
    else:
        hp = sides.get(deck) == "hp"
    lp = np.log(cutoff / 100.) / (2 * math.log(200))
    high = .5 + np.log(cutoff / 20.) / (2 * math.log(200))
    return np.where(hp, np.clip(high, .5, 1.), np.clip(lp, 0., .5))


def _clip_blocks(entry, deck, controls, sides, frames_per_beat, start, stop, engine):
    """Render from clip origin to preserve WSOLA and EQ history for a selection."""
    bpm = entry["bpm"]
    source_start = entry["offset_beats"] * 60 / bpm
    rate = RATE * 60 / (bpm * frames_per_beat)
    with sf.SoundFile(entry["file"], mode="r") as stream:
        src = _Source(stream)
        first = round(source_start * RATE)
        required = round(entry["length_beats"] * 60 / bpm * RATE)
        if first + required > len(src) + 1:
            raise ValueError("Clip exceeds the actual decoded source duration")
        position = first
        stretch = None
        if not math.isclose(rate, 1., abs_tol=1e-10):
            stretch = _TimeStretcher()
            stretch.reset(first)
        d = _new_deck()
        for frame in range(start, stop, _BLOCK):
            count = min(_BLOCK, stop-frame)
            if stretch is not None:
                pcm = stretch.read(src, rate, count, None)
            else:
                pcm = src[position:position+count]
                if len(pcm) != count:
                    # Absolute endpoint rounding can consume one extra frame.
                    pcm = np.pad(pcm, ((0, count-len(pcm)), (0, 0)))
                position += count
            beats = (frame + np.arange(count)) / frames_per_beat
            cur = {key + "_arr": _values(controls, key + "_" + deck, beats)
                   for key in ("eq_low", "eq_mid", "eq_high")}
            cur["filter_arr"] = _knob(controls, sides, deck, beats)
            signal = engine._process_deck(d, cur, pcm, count)
            gain = _values(controls, "gain_" + deck, beats)
            volume = _values(controls, "volume_" + deck, beats)
            yield frame, (signal * (gain * volume)[:, None]).astype(np.float32)


def _deck_blocks(plan, deck, controls, fpb, first, last):
    """Produce fixed-size blocks on one common absolute sample clock."""
    engine = Engine()
    out = np.zeros((_BLOCK, 2), dtype=np.float32)
    cursor = first
    for clip in plan["clips"][deck]:
        start = round(clip["time_beats"] * fpb)
        stop = round((clip["time_beats"] + clip["length_beats"]) * fpb)
        if stop <= first or start >= last:
            continue
        if start >= stop:
            raise ValueError("Clip shorter than one output frame")
        for frame, block in _clip_blocks(clip, deck, controls, plan["filter_sides"],
                                         fpb, start, min(stop, last), engine):
            index = max(0, first - frame)
            while index < len(block):
                while frame + index >= cursor + _BLOCK:
                    yield out
                    out.fill(0.)
                    cursor += _BLOCK
                offset = frame + index - cursor
                size = min(_BLOCK-offset, len(block)-index)
                out[offset:offset+size] = block[index:index+size]
                index += size
    while cursor < last:
        yield out[:last-cursor]
        out.fill(0.)
        cursor += _BLOCK


def _check_supported(plan):
    tempo = plan["set_bpm"]
    if any(value != tempo for _, value in plan["envelopes"]["tempo"]):
        raise ValueError("Variable tempo is available in ALS only. WAV requires constant BPM.")
    for deck, clips in plan["clips"].items():
        for c in clips:
            bpm = c["bpm"]
            if not .5 <= tempo / bpm <= 2:
                raise ValueError("KEY LOCK supports a tempo ratio between 0.5 and 2.")
            if any(abs(sec*bpm/60 - beat) > 1e-5 for sec, beat in c["warp_points"]):
                raise ValueError("Custom Warp markers are available in ALS only.")
        frequency = plan["envelopes"].get("filter_" + deck)
        types = plan["envelopes"].get("filter_type_" + deck)
        if types and not frequency:
            raise ValueError("FilterType requires a cutoff envelope.")
        if frequency:
            if types or plan["filter_sides"].get(deck) == "hp":
                plan["warnings"].append(f"Deck {deck}: FILTER uses the MixAble knob range "
                                        "(LP 100–20000 Hz, HP 20–4000 Hz).")


def render_arrangement(project, output_directory, start_beat=0, end_beat=None):
    """Export a beat interval to aligned 48 kHz stereo IEEE float WAV files.

    The two stems include channel automation and crossfades. Master gain
    and the engine's soft limiter apply once to Master.wav. Offline only.
    """
    plan = build_plan(project)
    _check_supported(plan)
    total = plan["total_beats"]
    start = _number(start_beat, "start_beat", 0, total)
    end = total if end_beat is None else _number(end_beat, "end_beat", start, total)
    fpb = RATE * 60 / plan["set_bpm"]
    first, last = round(start * fpb), round(end * fpb)
    if last <= first or (last-first)*8 >= 2**32-4096:
        raise ValueError("Expected a non-empty WAV interval below 4 GiB per file.")
    directory = Path(output_directory)
    directory.mkdir(parents=True, exist_ok=True)
    files = {key: directory / name for key, name in (
        ("A", "Deck-A.wav"), ("B", "Deck-B.wav"), ("master", "Master.wav"))}
    controls = _controls(plan)
    peaks = {key: 0. for key in files}
    created = []
    try:
        with ExitStack() as stack:
            writers = {}
            for key, path in files.items():
                # Exclusive mode also protects an existing input in the output folder.
                handle = stack.enter_context(path.open("xb"))
                created.append(path)
                writers[key] = stack.enter_context(sf.SoundFile(
                    handle, "w", samplerate=RATE, channels=2, format="WAV", subtype="FLOAT"))
            streams = [_deck_blocks(plan, deck, controls, fpb, first, last) for deck in "AB"]
            for stream in streams:
                stack.callback(stream.close)
            pos = first
            for a, b in zip(*streams, strict=True):
                beats = (pos + np.arange(len(a))) / fpb
                mix = ((a + b) * _values(controls, "master", beats)[:, None]).astype(np.float32)
                if not np.isfinite(mix).all():
                    raise ValueError("Non-finite mix")
                for key, data in (("A", a), ("B", b), ("master", _soft_limit(mix))):
                    peaks[key] = max(peaks[key], float(np.abs(data).max()))
                    writers[key].write(data)
                pos += len(a)
            if pos != last:
                raise ValueError("Incomplete mix")
        if any(sf.info(path).frames != last-first for path in files.values()):
            raise OSError("Incomplete WAV output")
    except BaseException:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise
    if max(peaks.values()) > 1.:
        plan["warnings"].append("A floating-point deck stem exceeds 0 dBFS. Lower its gain before playback.")
    return dict(files={key: str(path) for key, path in files.items()}, peaks=peaks,
                sample_rate=RATE, frames=last-first, warnings=plan["warnings"])
