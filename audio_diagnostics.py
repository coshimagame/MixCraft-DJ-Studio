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


class _BlockHistory:
    """One bounded ring per fault type. Expand only on manual snapshots."""
    def __init__(self):
        self.rows = np.zeros((128, 16), dtype=np.float64)
        self.count = 0

    def add(self, meter, started, frames, elapsed, extra, status, peak, over,
            source, original, decks, dac_extra=None, dac_at=None,
            status_flags=0):
        row = self.rows[self.count % len(self.rows)]
        row[0] = started - meter.first_start
        row[1] = meter.frames
        row[2] = frames
        row[3] = elapsed
        row[4] = max(0., extra)
        row[5] = bool(status)
        row[6] = peak
        row[7] = over
        row[8] = getattr(source, 'render_seconds', -1)
        row[9] = getattr(source, 'src_seconds', -1)
        row[10] = original
        for i in (0, 1):
            flags = -1
            if not original and isinstance(decks, list) and len(decks) > i:
                deck = decks[i]
                if isinstance(deck, dict):
                    flags = (int(bool(deck.get('playing')))
                             | int(bool(deck.get('key_lock'))) << 1
                             | int(bool(deck.get('sync'))) << 2)
            row[11+i] = flags
        # DAC-clock evidence, kept separate from the wall-clock start
        # gap: a late callback start alone does not prove the DAC
        # repeated or dropped a block. -1e9 marks "not reported".
        row[13] = dac_extra if dac_extra is not None else -1e9
        row[14] = dac_at if dac_at is not None else -1e9
        row[15] = status_flags
        self.count += 1

    def snapshot(self):
        def state(flags):
            if flags < 0:
                return None
            bits = int(flags)
            return dict(playing=bool(bits & 1), key_lock=bool(bits & 2), sync=bool(bits & 4))

        count = self.count
        dropped = max(0, count - len(self.rows))
        events = []
        for index in range(dropped, count):
            r = self.rows[index % len(self.rows)]
            events.append(dict(at_seconds=float(r[0]), first_frame=int(r[1]),
                               frames=int(r[2]), elapsed_ms=float(r[3]*1000),
                               extra_start_gap_ms=float(r[4]*1000), status=bool(r[5]),
                               peak=float(r[6]), over_full_scale_samples=int(r[7]),
                               render_ms=float(r[8]*1000) if r[8] >= 0 else None,
                               src_ms=float(r[9]*1000) if r[9] >= 0 else None,
                               original=bool(r[10]), deck_a=state(r[11]), deck_b=state(r[12]),
                               dac_extra_gap_ms=(float(r[13]*1000)
                                                 if r[13] > -1e8 else None),
                               dac_at_seconds=(float(r[14])
                                               if r[14] > -1e8 else None),
                               status_detail=dict(
                                   input_underflow=bool(int(r[15]) & 1),
                                   input_overflow=bool(int(r[15]) & 2),
                                   output_underflow=bool(int(r[15]) & 4),
                                   output_overflow=bool(int(r[15]) & 8),
                                   priming_output=bool(int(r[15]) & 16))))
        return dict(total=count, dropped=dropped, events=events)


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
        self.deadlines = _BlockHistory()
        self.start_gaps = _BlockHistory()
        self.overloads = _BlockHistory()
        self.channel_over = [0] * 4
        self.post_src_samples = self.hard_clips = 0
        self.late_fades = 0
        self.late_callbacks = 0
        self.output_peak = 0.0
        self.first_start = None
        self.last_error = ''
        self.previous_start = None
        self.previous_frames = 0
        self.first_dac_time = None
        self.previous_dac_time = None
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
        report['deadline_history'] = self.deadlines.snapshot()
        report['start_gap_history'] = self.start_gaps.snapshot()
        report['overload_history'] = self.overloads.snapshot()
        report['over_full_scale_by_channel'] = self.channel_over.copy()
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
                    post_src_knee_samples=self.post_src_samples,
                    hard_clipped_samples=self.hard_clips, output_peak=self.output_peak,
                    late_callback_fades=self.late_fades,
                    late_callbacks=self.late_callbacks,
                    callback_exceptions=self.exceptions,last_error=self.last_error,
                    quiesced_callbacks=self.quiesced)


class DeviceCallback:
    """Wrap the FINAL native-rate output, after any DJ-rate conversion."""
    _STATUS_NAMES = ('input_underflow', 'input_overflow',
                     'output_underflow', 'output_overflow',
                     'priming_output')
    def __init__(self, callback, owner, rate, cue_endpoint=False):
        self.callback, self.owner, self.rate = callback, owner, rate
        self.cue_endpoint = cue_endpoint
        self.post_src = getattr(callback, 'post_src_guard', False) is True
        # Prebuild contiguous 2ch and 4ch views. One stream, one scan
        # at a time. Both layouts reuse the same fixed workspace.
        self._scan_frames = 512
        mask = np.empty(self._scan_frames * 4, dtype=np.bool_)
        magnitude = np.empty(mask.size, dtype=np.float32)
        wide = np.empty(mask.size, dtype=np.float64)
        self._scan = {
            ch: (mask[:self._scan_frames*ch].reshape(-1, ch),
                 magnitude[:self._scan_frames*ch].reshape(-1, ch),
                 wide[:self._scan_frames*ch].reshape(-1, ch))
            for ch in (2, 4)
        }
        # 5 ms raised-cosine crossfade, applied ONLY when a callback
        # starts at least one whole period late AND the driver reports
        # output_underflow: a late start alone does not prove the DAC
        # repeated or dropped a block, and fading to zero on time
        # evidence alone would itself create a step (review of PR
        # #31: constant 0.5 became 0.5 -> 0 at the block head, plus a
        # second step when a 64/128-frame block truncated the ramp).
        # The crossfade therefore starts from the previous block's
        # last frame, continues across short blocks until the ramp
        # completes, and the reported output peak is recomputed from
        # the faded samples.
        fade = max(1, int(round(rate * 0.005))) if rate else 1
        self._late_ramp = (0.5 - 0.5 * np.cos(
            np.pi * np.arange(fade, dtype=np.float64) / fade)).astype(np.float32)
        self._fade_pos = fade  # >= len(ramp): inactive
        self._fade_from = np.zeros(4, dtype=np.float32)
        self._fade_tmp = np.empty((fade, 4), dtype=np.float32)
        self._fade_inv = np.empty(fade, dtype=np.float32)
        self._prev_last = np.zeros(4, dtype=np.float32)
        self._prev_channels = 0
        self.generation = getattr(owner, '_audio_generation', 0)
        self.telemetry = owner.audio_cue_telemetry if cue_endpoint else owner.audio_telemetry

    @staticmethod
    def _round_peaks(out, magnitude, mask):
        # Same smooth knee for every sample, independent of block size
        # and of the other bus. Slope 1 at .98, tends to .999. Bound the
        # argument before division even for corrupt but finite float32.
        np.greater(magnitude, .98, out=mask)
        count = int(np.count_nonzero(mask))
        np.minimum(magnitude, 2., out=magnitude, where=mask)
        np.subtract(magnitude, .98, out=magnitude, where=mask)
        np.divide(magnitude, .019, out=magnitude, where=mask)
        np.tanh(magnitude, out=magnitude, where=mask)
        np.multiply(magnitude, .019, out=magnitude, where=mask)
        np.add(magnitude, .98, out=magnitude, where=mask)
        np.copysign(magnitude, out, out=out, where=mask)
        return count

    def _reset_fade(self):
        self._fade_pos = len(self._late_ramp)
        self._prev_channels = 0

    def _recover_underflow(self, out, channels, late, status_flags, final_peak, meter):
        # Called inside the render exception boundary on clean DJ blocks only.
        if self._prev_channels != channels:
            self._reset_fade()
        if late and status_flags & 4 and self._prev_channels:
            # Evidence of DAC starvation, not time alone. Restarting
            # from the previous audible frame keeps the head continuous
            # even if a fade was already in progress.
            self._fade_from[:] = self._prev_last
            self._fade_pos = 0
            meter.late_fades += 1
        if self._fade_pos < len(self._late_ramp):
            n = min(len(out), len(self._late_ramp) - self._fade_pos)
            ramp = self._late_ramp[self._fade_pos:self._fade_pos + n]
            inv = self._fade_inv[:n]
            np.subtract(1., ramp, out=inv)
            tmp = self._fade_tmp[:n, :channels]
            np.multiply(inv[:, None], self._fade_from[:channels], out=tmp)
            block = out[:n]
            np.multiply(block, ramp[:, None], out=block)
            np.add(block, tmp, out=block)
            self._fade_pos += n
            # Actual post-fade peak, rescanned with the fixed buffers
            # (rare path: only while a fade is running).
            final_peak = 0.
            flags, single, wide = self._scan[channels]
            values = single if out.dtype == np.float32 else wide
            for start in range(0, len(out), self._scan_frames):
                part = out[start:start + self._scan_frames]
                magnitude = values[:len(part)]
                np.abs(part, out=magnitude)
                final_peak = max(final_peak, float(np.max(magnitude, initial=0)))
        return final_peak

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
            self._reset_fade()
            meter.quiesced += 1
            return
        original = source = None
        audition = False
        late = False
        # time_info is None only for synthetic/offline calls, which
        # have no DAC clock and no repeated block to soften.
        if (time_info is not None and meter.previous_start is not None
                and meter.previous_frames):
            period = meter.previous_frames / self.rate
            late = started - meter.previous_start - period >= period
        if late:
            meter.late_callbacks += 1
        status_flags = 0
        try:
            for bit, name in enumerate(self._STATUS_NAMES):
                if getattr(status, name, False):
                    status_flags |= 1 << bit
        except Exception:
            status_flags = 0  # Incomplete evidence must not start recovery.
        try:
            dac_time = getattr(time_info, 'outputBufferDacTime', None)
            if dac_time is not None:
                dac_time = float(dac_time)
                if not np.isfinite(dac_time):
                    dac_time = None
        except Exception:
            dac_time = None
        dac_extra = dac_at = None
        if dac_time is not None:
            if meter.first_dac_time is None:
                meter.first_dac_time = dac_time
            dac_at = dac_time - meter.first_dac_time
            if meter.previous_dac_time is not None and meter.previous_frames:
                dac_extra = (dac_time - meter.previous_dac_time
                             - meter.previous_frames / self.rate)
        peak = final_peak = 0.
        over = 0
        clean = True
        try:
            original = getattr(self.owner, 'diagnostic_original', None) if not self.cue_endpoint else None
            if original is not None:
                # The performance clock is paused during this independent
                # audition. MIDI is gated by the diagnostics dialog too.
                audition = True
                self.owner.engine.apply_pending()
                if original.failed or original.output_complete:
                    out.fill(0)
                    original = None
                else:
                    original.render(out)
            else:
                self.callback(out, frames, time_info, status)
                if self.post_src and frames:
                    source = self.callback
            # Only the final scan is chunked. Render, phase advancement,
            # timestamps, deadlines and event counts remain per host block.
            channels = out.shape[1]
            flags, single, wide = self._scan[channels]
            values = single if out.dtype == np.float32 else wide
            for start in range(0, len(out), self._scan_frames):
                block = out if len(out) <= self._scan_frames else out[start:start+self._scan_frames]
                n = len(block)
                mask = flags if n == self._scan_frames else flags[:n]
                magnitude = values if n == self._scan_frames else values[:n]
                np.isfinite(block, out=mask)
                if not mask.all():
                    clean = False
                    meter.nonfinite += int(block.size - np.count_nonzero(mask))
                    np.logical_not(mask, out=mask)
                    np.copyto(block, 0., where=mask)
                np.abs(block, out=magnitude)
                high = float(np.max(magnitude, initial=0))
                peak = max(peak, high)
                if high > 1:
                    np.greater(magnitude, 1, out=mask)
                    over += int(np.count_nonzero(mask))
                    for ch in range(channels):
                        meter.channel_over[ch] += int(np.count_nonzero(mask[:, ch]))
                if source is not None and high > .98:
                    meter.post_src_samples += self._round_peaks(block, magnitude, mask)
                    high = float(np.max(magnitude, initial=0))
                if high > 1:
                    np.greater(magnitude, 1, out=mask)
                    meter.hard_clips += int(np.count_nonzero(mask))
                    np.clip(block, -1, 1, out=block)
                    high = 1.
                    if original is not None:
                        np.minimum(magnitude, 1, out=magnitude)
                final_peak = max(final_peak, high)
                if original is not None:
                    original.observe_output(magnitude)
            meter.peak = max(meter.peak, peak)
            meter.over_one += over
            clean = clean and not audition and len(out) > 0
            if clean:
                final_peak = self._recover_underflow(out, channels, late, status_flags,
                                                     final_peak, meter)
        except Exception as exc:
            clean = False
            # PortAudio otherwise stops invoking a callback after an
            # unhandled Python error. Never leave uninitialised output.
            out.fill(0)
            if original is not None:
                original.failed = True
            final_peak = 0.
            meter.exceptions += 1
            meter.last_error = str(exc)
        # The UI may retire this callback while numpy releases the GIL. A
        # block already in flight must not become audible after retirement.
        if self._retired():
            clean = False
            out.fill(0)
            final_peak = 0.
            meter.quiesced += 1
        elif original is not None:
            if original is not self.owner.diagnostic_original:
                out.fill(0)  # Stop/Esc while numpy released the GIL.
                final_peak = 0.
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
        meter.output_peak = max(meter.output_peak, final_peak)
        gap = False
        extra = 0.
        if meter.previous_start is not None:
            period = meter.previous_frames / self.rate
            extra = started - meter.previous_start - period
            if extra > meter.max_start_gap_seconds:
                meter.max_start_gap_seconds = extra
                meter.max_gap_at_seconds = started - meter.first_start
            if extra >= period:
                gap = True
                meter.extra_block_gaps += 1
        missed = elapsed > frames / self.rate
        if missed or gap or over:
            # Optional metadata must never break a native callback or
            # inspect a mutable engine from a separate CUE thread.
            decks = None
            if source is not None:
                decks = getattr(getattr(self.owner, 'engine', None), 'decks', None)
            if missed:
                meter.deadlines.add(meter, started, frames, elapsed, extra, status,
                                    peak, over, source, audition, decks,
                                    dac_extra, dac_at, status_flags)
            if gap:
                meter.start_gaps.add(meter, started, frames, elapsed, extra, status,
                                     peak, over, source, audition, decks,
                                     dac_extra, dac_at, status_flags)
            if over:
                meter.overloads.add(meter, started, frames, elapsed, extra, status,
                                    peak, over, source, audition, decks,
                                    dac_extra, dac_at, status_flags)
        # DAC deltas require consecutive timestamps. Never carry a sample
        # across a failed block, diagnostic audition or output layout change.
        meter.previous_dac_time = dac_time
        if clean:
            self._prev_last[:channels] = out[-1]
            self._prev_channels = channels
        else:
            self._reset_fade()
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
        meter.deadline_misses += int(missed)
        meter.status_count += int(bool(status))
        meter.underflows += int(bool(status_flags & 4))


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
