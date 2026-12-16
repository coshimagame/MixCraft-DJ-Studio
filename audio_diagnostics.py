"""Device-boundary diagnostics, independent of the DJ processing chain."""
from collections import deque
from dataclasses import dataclass, field
import time

import numpy as np
import soundfile as sf
from audio_resampling import convert_audio


@dataclass
class OriginalAudio:
    audio: np.ndarray
    source_rate: int
    output_rate: int
    subtype: str
    invalid_samples: int
    source_peak: float
    position: int = 0
    level: float = .25  # explicitly adjustable diagnostic output level
    bus: int = 0
    finished: bool = False
    failed: bool = False
    output_complete: bool = False
    channel_peaks: np.ndarray = field(default_factory=lambda: np.zeros(4, np.float32))
    _block_peaks: np.ndarray = field(default_factory=lambda: np.zeros(4, np.float32))
    output_channels: int = 0

    def receipt(self):
        """Called on the UI thread only after the final block is published."""
        return dict(output_pair='MASTER 1/2' if self.bus == 0 else 'CUE 3/4',
                    source_rate=self.source_rate, output_rate=self.output_rate,
                    frames=self.position, source_peak=self.source_peak,
                    final_level=self.level, invalid_samples=self.invalid_samples,
                    channel_peaks=self.channel_peaks[:self.output_channels].tolist(),
                    physical_output_verified=False)

    def observe_output(self, magnitude):
        channels = magnitude.shape[1]
        if channels not in (2, 4) or self.bus not in (0, 2) or self.bus + 2 > channels:
            raise ValueError('Invalid original audition output layout')
        self.output_channels = channels
        np.max(magnitude, axis=0, out=self._block_peaks[:channels], initial=0)
        np.maximum(self.channel_peaks, self._block_peaks, out=self.channel_peaks)

    def render(self, out):
        """Copy native-rate PCM; no EQ, limiter, sync, stretch or mixer."""
        out.fill(0)
        n = min(len(out), len(self.audio) - self.position)
        if n > 0 and self.bus + 2 <= out.shape[1]:
            np.multiply(self.audio[self.position:self.position+n], self.level,
                        out=out[:n, self.bus:self.bus+2])
        self.position += n
        self.finished = self.position >= len(self.audio)


def prepare_original(path, output_rate):
    """Worker-thread decode, with at most ONE offline sample-rate conversion."""
    info = sf.info(path)
    if info.duration > 1800:
        raise ValueError('Maximum diagnostic track length is 30 minutes')
    audio, source_rate = sf.read(path, dtype='float32', always_2d=True)
    if not len(audio):
        raise ValueError('Empty audio file')
    audio = np.repeat(audio, 2, axis=1) if audio.shape[1] == 1 else audio[:, :2]
    invalid = int(np.count_nonzero(~np.isfinite(audio)))
    np.nan_to_num(audio, copy=False, nan=0, posinf=0, neginf=0)
    source_peak = float(np.max(np.abs(audio), initial=0))
    output_rate = int(round(output_rate))
    if output_rate != source_rate:
        audio = convert_audio(audio, source_rate, output_rate)
    return OriginalAudio(np.ascontiguousarray(audio, dtype=np.float32),
                         source_rate, output_rate, info.subtype, invalid, source_peak)


class AudioTelemetry:
    """Fixed-size timing history; includes the complete output resampler cost.

    Counters are observations, not a physical latency or audio-quality verdict.
    Detailed distributions are computed by snapshot() outside the callback.
    """
    def __init__(self):
        self.count = self.frames = self.status_count = self.underflows = 0
        self.nonfinite = self.over_one = self.exceptions = self.deadline_misses = 0
        self.quiesced = 0
        self.seconds = self.max_seconds = self.peak = 0.0
        self.last_frames = self.min_frames = self.max_frames = 0
        self.rate = 0
        self.timings = np.zeros(2048, dtype=np.float64)
        # Slow-callback event ring (preallocated; the callback only
        # writes four floats when elapsed exceeds the threshold, so
        # ordinary blocks cost one comparison). Columns: seconds
        # since the first callback, elapsed seconds, frames,
        # status-present flag. This lets a re-measurement tell whether
        # spikes line up with a GUI timer period.
        self.slow_events = np.zeros((512, 4), dtype=np.float64)
        self.slow_count = 0
        self.first_start = None
        self.last_error = ''
        self.previous_start = None
        self.previous_frames = 0
        self.max_start_gap_seconds = 0.0
        self.max_gap_at_seconds = None
        self.extra_block_gaps = 0
        # Written and exported only on the UI thread. Keep over two minutes
        # of 250 ms ticks, independent of the callback event ring.
        self.display_refreshes = deque(maxlen=512)

    def note_display_refresh(self, started, ended, manual=False):
        if self.first_start is not None and started >= self.first_start:
            self.display_refreshes.append((started - self.first_start, ended - started, manual))

    def snapshot(self):
        report = self.summary()
        kept = min(self.slow_count, len(self.slow_events))
        if self.slow_count <= len(self.slow_events):
            rows = self.slow_events[:kept]
        else:
            start = self.slow_count % len(self.slow_events)
            rows = np.concatenate((self.slow_events[start:],
                                   self.slow_events[:start]))
        slow = [dict(at_seconds=float(row[0]),
                     elapsed_ms=float(row[1] * 1000),
                     frames=int(row[2]), status=bool(row[3]))
                for row in rows]
        report['slow_callback_events'] = slow
        report['diagnostic_refresh_events'] = [
            dict(at_seconds=start, elapsed_ms=duration * 1000, manual=manual)
            for start, duration, manual in self.display_refreshes]
        return report

    def summary(self):
        """Bounded display counters. Never expand the event history here."""
        n = min(self.count, len(self.timings))
        return dict(callbacks=self.count, output_frames=self.frames,
                    slow_callback_count=self.slow_count,
                    output_rate=self.rate, last_buffer_frames=self.last_frames,
                    min_buffer_frames=self.min_frames, max_buffer_frames=self.max_frames,
                    callback_mean_ms=1000*self.seconds/max(1,self.count),
                    callback_max_ms=1000*self.max_seconds,
                    callback_p99_ms=float(np.percentile(self.timings[:n],99)*1000) if n else 0,
                    callback_p99_window=n,
                    max_extra_callback_start_gap_ms=1000*self.max_start_gap_seconds,
                    max_extra_gap_at_seconds=self.max_gap_at_seconds,
                    extra_block_gap_count=self.extra_block_gaps,
                    deadline_misses=self.deadline_misses, status_count=self.status_count,
                    output_underflows=self.underflows, nonfinite_samples=self.nonfinite,
                    over_full_scale_samples=self.over_one, peak=self.peak,
                    callback_exceptions=self.exceptions,last_error=self.last_error,
                    quiesced_callbacks=self.quiesced)


class DeviceCallback:
    """Wrap the FINAL native-rate output, after any DJ-rate conversion."""
    def __init__(self, callback, owner, rate, cue_endpoint=False):
        self.callback, self.owner, self.rate = callback, owner, rate
        self.cue_endpoint = cue_endpoint
        self.generation = getattr(owner, '_audio_generation', 0)
        self.telemetry = owner.audio_cue_telemetry if cue_endpoint else owner.audio_telemetry

    def _retired(self):
        return (getattr(self.owner, '_closing', False)
                or getattr(self.owner, '_audio_starting', False)
                or getattr(self.owner, '_audio_close_failed', False)
                or self.generation != getattr(self.owner, '_audio_generation', 0))

    def __call__(self, out, frames, time_info, status):
        started = time.perf_counter()
        meter = self.telemetry
        # A stop/close failure can leave a native stream calling us. It must
        # not continue consuming commands, recording, or touching DJ state.
        if self._retired():
            out.fill(0)
            meter.quiesced += 1
            return
        original = None
        try:
            original = getattr(self.owner, 'diagnostic_original', None) if not self.cue_endpoint else None
            if original is not None:
                # The performance clock is paused during this independent
                # audition. MIDI is gated by the diagnostics dialog too.
                self.owner.engine.apply_pending()
                if original.failed or original.output_complete:
                    out.fill(0)
                    original = None
                else:
                    original.render(out)
            else:
                self.callback(out, frames, time_info, status)
            finite = np.isfinite(out)
            if not finite.all():
                meter.nonfinite += int(out.size - np.count_nonzero(finite))
                np.nan_to_num(out, copy=False, nan=0, posinf=0, neginf=0)
            magnitude = np.abs(out)
            peak = float(np.max(magnitude, initial=0))
            meter.peak = max(meter.peak, peak)
            if peak > 1:
                meter.over_one += int(np.count_nonzero(magnitude > 1))
                np.clip(out, -1, 1, out=out)
                if original is not None:
                    np.minimum(magnitude, 1, out=magnitude)
            if original is not None:
                original.observe_output(magnitude)
        except Exception as exc:
            # PortAudio otherwise stops invoking a callback after an
            # unhandled Python error. Never leave uninitialised output.
            out.fill(0)
            if original is not None:
                original.failed = True
            meter.exceptions += 1
            meter.last_error = str(exc)
        # The UI may retire this callback while numpy releases the GIL. A
        # block already in flight must not become audible after retirement.
        if self._retired():
            out.fill(0)
            meter.quiesced += 1
        elif original is not None:
            if original is not self.owner.diagnostic_original:
                out.fill(0)  # Stop/Esc while numpy released the GIL.
            elif original.finished and not original.failed:
                original.output_complete = True
        elapsed = time.perf_counter() - started
        if meter.first_start is None:
            meter.first_start = started
        if elapsed > 0.002:
            row = meter.slow_events[meter.slow_count % len(meter.slow_events)]
            row[0] = started - meter.first_start
            row[1] = elapsed
            row[2] = frames
            row[3] = 1.0 if status else 0.0
            meter.slow_count += 1
        if meter.previous_start is not None:
            period = meter.previous_frames / self.rate
            extra = started - meter.previous_start - period
            if extra > meter.max_start_gap_seconds:
                meter.max_start_gap_seconds = extra
                meter.max_gap_at_seconds = started - meter.first_start
            if extra >= period:
                meter.extra_block_gaps += 1
        meter.previous_start, meter.previous_frames = started, frames
        meter.timings[meter.count % len(meter.timings)] = elapsed
        meter.count += 1
        meter.frames += frames
        meter.last_frames = frames
        meter.min_frames = min(meter.min_frames or frames, frames)
        meter.max_frames = max(meter.max_frames, frames)
        meter.rate = self.rate
        meter.seconds += elapsed
        meter.max_seconds = max(meter.max_seconds, elapsed)
        meter.deadline_misses += int(elapsed > frames / self.rate)
        meter.status_count += int(bool(status))
        meter.underflows += int(bool(getattr(status, 'output_underflow', False)))


class StereoFIFO:
    """Bounded, preallocated frame FIFO. Caller owns the short copy lock.

    The old deque discarded the remainder when consumer block sizes differed.
    This preserves every frame and makes overflow/underrun visible.
    """
    def __init__(self, capacity=8192):
        self.buffer = np.zeros((capacity,2),np.float32)
        self.capacity = capacity
        self.clear()

    def clear(self):
        self.read_index = self.size = 0
        self.dropped_frames = self.missing_frames = 0
        self.overruns = self.underruns = 0

    def write(self, block):
        if len(block) > self.capacity:
            self.dropped_frames += len(block)-self.capacity
            self.overruns += 1
            block = block[-self.capacity:]
        lost = max(0,self.size+len(block)-self.capacity)
        if lost:
            self.read_index = (self.read_index+lost)%self.capacity
            self.size -= lost
            self.dropped_frames += lost
            self.overruns += 1
        start = (self.read_index+self.size)%self.capacity
        first = min(len(block),self.capacity-start)
        self.buffer[start:start+first] = block[:first]
        self.buffer[:len(block)-first] = block[first:]
        self.size += len(block)

    def read_into(self, out):
        out.fill(0)
        n = min(len(out),self.size)
        first = min(n,self.capacity-self.read_index)
        out[:first] = self.buffer[self.read_index:self.read_index+first]
        out[first:n] = self.buffer[:n-first]
        self.read_index = (self.read_index+n)%self.capacity
        self.size -= n
        if n < len(out):
            self.missing_frames += len(out)-n
            self.underruns += 1
        return n
