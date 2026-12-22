"""Input-only exercise for the existing MixAble mixer, never a playback engine."""
from collections import deque
from dataclasses import replace
import importlib.abc
import json
import re
import sys
import time


class NoAudio(importlib.abc.MetaPathFinder):
    modules = {'sounddevice', '_sounddevice', '_sounddevice_data', 'pyaudio'}

    def install(self):
        if self.modules.intersection(sys.modules):
            raise RuntimeError('Start in a fresh interpreter without an audio backend')
        sys.meta_path.insert(0, self)

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in self.modules:
            raise ImportError('Audio backend forbidden during DDJ practice: ' + fullname)


def unique_input(names):
    # Reject a missing, duplicate or merely similar model rather than guessing.
    matched = [n for n in names if re.search(r'(?<!\w)DDJ-RB(?!\w)', n, re.I)]
    if len(matched) != 1:
        raise RuntimeError('Expected exactly one DDJ-RB MIDI input / 入力が1つに絞れません')
    return matched[0]


def training_tracks():
    """Three short generated grids in memory. No external files or music library."""
    from engine import RATE, Track, compute_peaks
    import numpy as np
    result = {}
    for i, (name, bpm, key) in enumerate((
            ('01   Pulse', 120, '8A'), ('02   Drift', 125, '9A'), ('03   Return', 128, '9B'))):
        n = round(RATE * 60 / bpm)
        t = np.arange(n) / n
        bar = np.concatenate([
            (.18 + .07 * ((j+i) % 3)) * np.exp(-t*(6+i)) *
            np.sin(2*np.pi*(32+i*8)*t) + .06*np.sin(2*np.pi*83*t) * (1-t)
            for j in range(4)])
        mono = np.tile(bar.astype('float32'), 32)
        audio = np.broadcast_to(mono[:, None], (len(mono), 2))
        path = name + '.wav'
        result[path] = Track(path, audio, compute_peaks(audio), bpm, 1.,
                            beat_confidence=1., camelot=key, bar_offset_known=True)
    return result


class SilentClock:
    """Drive positions and the existing journal from monotonic time, without DSP."""
    def __init__(self, engine, origin_ns):
        self.engine = engine
        self.origin = origin_ns

    def advance(self, now):
        from engine import RATE
        e = self.engine
        target = max(e.frame, (now-self.origin)*RATE // 1_000_000_000)
        frames = target-e.frame
        if not frames:
            return
        for deck in e.decks:
            if not deck['playing'] or deck['track'] is None:
                continue
            end = len(deck['track'].audio)
            position = deck['position'] + frames*e._effective_rate(deck, frames)
            if deck['loop_active'] and position >= deck['loop_end']:
                start = deck['loop_start']
                position = start+(position-start) % (deck['loop_end']-start)
            if position >= end:
                deck.update(playing=False, cue_preview=False, cue_held=False, nudge_bend=0.)
            deck['position'] = min(end, position)
        e.frame = target


def make_controller(window, trace, *, backend=None, now=time.monotonic_ns):
    """Use the production translator, command handlers and journal. One attempt."""
    from midi_input import MidiController, translate

    class InputTraining(MidiController):
        input_only = True

        def __init__(self):
            super().__init__(window, backend=backend, journal=window.device_journal)
            self.clock = SilentClock(window.engine, now())
            self.attempted = False
            self.pending = deque(maxlen=2048)
            self.count = self.mapped = 0
            self.error = ''
            self.last = '—'
            self.max_wait_ms = 0.

        def connect(self):
            if self.attempted or self.error or self._closed:
                return
            self.attempted = True
            super().connect()

        def route(self, message, generation=None):
            # The MIDI thread only enqueues scalars. No widget, engine or file I/O.
            if self.error or not self.connected or generation != self._generation:
                return
            if len(self.pending) >= self.pending.maxlen:
                self.error = 'MIDI queue full / 入力過多'
                return
            self.pending.append((now(), generation, message))

        def pump(self):
            engine = window.engine
            try:
                engine.apply_pending()
                for _ in range(min(len(self.pending), 256)):
                    if self.error:
                        break
                    received, generation, msg = self.pending.popleft()
                    if generation != self._generation or not self.connected:
                        continue
                    self.clock.advance(received)
                    wait = max(0, now()-received) / 1e6
                    self.max_wait_ms = max(self.max_wait_ms, wait)
                    intent = translate(*msg)
                    if intent is not None:
                        if intent[0] in ('monitor', 'browse', 'load_row'):
                            self._dispatch_gui(intent)
                        else:
                            self._dispatch_performance(intent)
                        engine.apply_pending()
                        self.mapped += 1
                        self.last = ' '.join(map(str, intent)).upper()
                    self.count += 1
                    trace.write(json.dumps(dict(seq=self.count, offset_ns=received-self.clock.origin,
                                               wait_ms=wait, frame=engine.frame,
                                               message=msg, intent=intent))+'\n')
                if not self.pending:
                    self.clock.advance(now())
                trace.flush()
            except Exception as exc:
                self.error = type(exc).__name__ + ' / 入力記録エラー'
            if self.error and self.connected:
                self.disconnect()

        def disconnect(self):
            discarded = len(self.pending)
            super().disconnect()
            if discarded:
                self.error = self.error or 'Unprocessed input at disconnect / 切断時に未処理の入力あり'
            self.pending.clear()
            for i, deck in enumerate(window.engine.decks):
                if deck['playing']:
                    window.engine.command('play', i, False)
            window.engine.apply_pending()

    return InputTraining()


def load_demo(window):
    from setlist import normalize_setlist, setlist_to_clip_tracks
    from engine import RATE
    window.demo = training_tracks()
    rows = [dict(path=k, title=k[:-4], artist='MixAble', bpm=t.bpm, key=t.camelot,
                 duration_seconds=len(t.audio)/RATE) for k, t in window.demo.items()]
    window.setlist_data = normalize_setlist(dict(format='mixcraft-setlist', version=1,
                                                tracks=rows, set_bpm=120))
    window.clip_tracks = setlist_to_clip_tracks(window.setlist_data)
    window._reset_setlist_live()
    window._cursor_to_first()
    window.refresh_set_bpm_dial()
    for i, r in enumerate(rows[:2]):
        window.loaded(i, replace(window.demo[r['path']]), '')
    window.engine.apply_pending()


def practice_window(*, backend=None, now=time.monotonic_ns):
    """Reuse the regular Window, mixer, set list, waveform, cue logic and pads."""
    from app import Window, QLabel, QPushButton

    class PracticeWindow(Window):
        def __init__(self):
            self._practice_ready = False
            super().__init__()
            self.setWindowTitle('MixAble   /   DDJ-RB   •   SILENT PRACTICE')
            self.timer.stop()
            self.led_timer.stop()
            # The default controller has never connected. Replace it before use.
            self.midi.close()
            self.trace = (self.data_dir/'ddj-input.jsonl').open('x', encoding='utf8')
            self.midi = make_controller(self, self.trace, backend=backend, now=now)
            self.utility_bar.hide()
            if hasattr(self, 'editor_button'):
                self.editor_button.hide()
            self.setlist_open.hide()
            self.audio_settings_button.hide()
            header = self.audio_settings_button.parentWidget().layout()
            self.badge = QLabel()
            self.badge.setStyleSheet('color:#c7d8ac;font-weight:700;')
            self.connect_input = QPushButton()
            self.disconnect_input = QPushButton()
            for n, widget in enumerate((self.badge, self.connect_input, self.disconnect_input)):
                header.insertWidget(1+n, widget)
            self.connect_input.clicked.connect(self.connect_once)
            self.disconnect_input.clicked.connect(self.stop_input)
            self._status_fn = lambda lang: ('DDJ-RB 入力待ち  /  音声・LED出力なし'
                                            if lang == 'jp' else 'DDJ-RB ready  /  Audio and LEDs off')
            self._apply_status()
            if self.cache is not None:
                self.cache.db.close()
                self.cache = None
            load_demo(self)
            for deck in self.decks:
                deck.setAcceptDrops(False)
                deck.load.hide()
            self._practice_ready = True
            self.update_badge()
            self.timer.start(40)

        def _arm_setlist_drops(self):
            self.setlist_panel.setAcceptDrops(False)
            self.setlist_panel.drop_handler = None

        def load(self, index, path):
            if path in self.demo:
                self.loaded(index, replace(self.demo[path]), '')

        def _load_entry_on(self, entry, deck):
            if entry['path'] not in self.demo or self.engine.decks[deck]['playing']:
                return False
            self.load(deck, entry['path'])
            return True

        def _audio_action_blocked(self):
            return True

        def _ensure_audio_backend(self):
            raise RuntimeError('No audio in input practice')

        def show_audio_diagnostics(self):
            return

        def connect_once(self):
            self.connect_input.setEnabled(False)
            self.midi.connect()
            self.update_badge()

        def stop_input(self):
            self.midi.disconnect()
            self.update_badge()

        def update_badge(self):
            m = self.midi
            jp = self.lang == 'jp'
            self.connect_input.setText('MIDI入力を接続' if jp else 'Connect input')
            self.disconnect_input.setText('切断' if jp else 'Disconnect')
            self.connect_input.setEnabled(not m.attempted and not m.error and not m._faulted
                                          and self.device_journal.failure is None)
            self.disconnect_input.setEnabled(m.connected)
            state = 'IN' if m.connected else 'OFF'
            mode = '無音練習' if jp else 'SILENT'
            self.badge.setText(f'{mode}   /   MIDI {state}    {m.mapped} / {m.count}    {m.last}')
            if m.error or m._faulted or self.device_journal.failure:
                self.status.setText('STOP   /   ' + (m.error or 'MIDI close or log error'))

        def tick(self):
            if self._practice_ready:
                self.midi.pump()
            super().tick()
            if self._practice_ready:
                if self.status.text().startswith('Autosave error:'):
                    self.midi.error = 'Journal error'
                    if self.midi.connected:
                        self.stop_input()
                self.update_badge()

        def closeEvent(self, event):
            super().closeEvent(event)
            if event.isAccepted() and self._practice_ready:
                self.trace.close()
                self._practice_ready = False

    return PracticeWindow()
