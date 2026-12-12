"""DDJ-RB MIDI input for the app (pass 23, v1).

User direction, 2026-11-27: the app is the performance app now, so
the DDJ-RB must drive IT (「まったくRBはんのうしない」 — tonight's
exe had no MIDI layer at all). This module is that layer:

- Transport: a backend (mido + python-rtmidi in production, a fake
  in tests) delivers normalized (kind, channel, number, value)
  messages; `translate` maps them to intents using the DDJ-RB
  numbers from AlphaTheta's official MIDI message list — the same
  numbers encoded in midi_map.DDJ_RB and verified on hardware
  through the Live Remote Script (PLAY/CUE notes, pad channels,
  headphone CUE note 84, BROWSE CC 64 / note 65).
- Execution: the controller performs every gesture on the SAME
  widgets the mouse drives (button .click(), knob/slider
  .setValue()), so a hardware gesture takes the identical command
  path into the engine and lands in the performance journal
  exactly like an on-screen one. Nothing bypasses the journal —
  that capture is the product's core promise.
- Connection: explicitly connect to ports whose name contains
  'DDJ-RB'; Window.tick never initializes or retries the backend.
  the matching OUT port carries the PLAY / monitor LEDs. Any MIDI
  failure (no library, no device, busy port) leaves the app fully
  usable with the mouse — MIDI is an input, never a dependency.

Deliberately UNASSIGNED in v1 (no honest on-screen equivalent):
BROWSE turn/push (the app's set list is display-only), the LOAD
buttons, the RB's own SYNC buttons (SYNC lives on pad 6), the
loop in/out buttons (the surface has no loop controls since
pass 5), and pads 7-8.

Pass 32 (user direction 2026-11-28 — rekordbox's browser
semantics: 「BROWSEでミックスリストの曲選んで左右のロードで
デッキに乗せる、それはrekordboxと同じ仕様にしてほしい」):
BROWSE turn and the LOAD buttons are assigned now. The knob
(CC 64 on the browser channel) walks a selection cursor in
the set list — difference-count encoding, decoded exactly
like the Remote Script's browse (v1.6): CW 0x01-0x1E is
+1..+30 detents, CCW 0x7F-0x62 is -1..-30. LOAD 1 / LOAD 2
(notes 70 / 71) load the cursor row onto deck A / deck B
through the same door as a double-click. BROWSE PUSH
(note 65) stays unassigned — the app has no honest use for
it yet, and inventing one would violate the same rule v1
followed.
"""
import time
from collections import deque

from engine import RATE
from device_journal import DeviceCleanupError

SCAN_INTERVAL = 3.0          # seconds between connection retries
# Pass 28 (user report 2026-11-28: 「タンテの解像度をもっとあげて」):
# one jog delta unit now moves 1 ms of track (was 5 ms). The
# DDJ-RB encodes spin speed in the delta's magnitude, so a slow
# turn steps in single milliseconds while a fast spin — larger
# deltas, at a higher message rate — still travels. The dispatch
# forwards the step as an engine 'jog' DELTA (see engine._apply):
# deltas accumulate in the command queue, where the pass 23-27
# absolute seeks each recomputed their target from the position
# of that instant and a burst of messages inside one poll drain
# collapsed to the last message's step alone.
JOG_STEP_FRAMES = RATE // 1000      # 1 ms of track per jog delta unit
JOG_FRAMES_PER_TICK = JOG_STEP_FRAMES   # pre-pass-28 name (same unit)
# Pass 26 (user direction 2026-11-28: 「setbpmはスライダーで変えたら
# 追随してほしい」): the TEMPO faders no longer offset their own
# deck's rate — they move the master SET BPM, the way the Live
# Remote Script's v1.7 mapping did: ±6 BPM around the SET BPM
# captured when the fader leaves its detent, in 0.1 BPM steps,
# last-moved fader wins, and the detent restores the captured
# SET BPM exactly.
TEMPO_BPM_RANGE = 6.0
DETENT = range(60, 69)       # centre band of the 0..127 fader travel

# The six app pad functions, in the on-screen row's order.
PAD_ACTIONS = ('cue_set', 'cue', 'hot1', 'hot1_set', 'quantize', 'sync')
_KNOB_CC = {7: 'eq_high', 11: 'eq_mid', 15: 'eq_low'}


def translate(kind, channel, number, value):
    """One normalized MIDI message -> one intent tuple, or None.

    kind is 'note' (value = velocity; a note-off arrives as
    value 0) or 'cc' (value = 0..127). Channels are 0-based,
    matching the official list's conversion in midi_map.DDJ_RB.
    """
    if kind == 'note':
        if value == 0:
            return None
        if number == 11 and channel in (0, 1):
            return ('play', channel)
        if number == 12 and channel in (0, 1):
            return ('cue', channel)
        if number == 84 and channel in (0, 1):
            return ('monitor', channel)
        if channel in (7, 8) and 0 <= number < len(PAD_ACTIONS):
            return ('pad', channel - 7, number + 1)
        # Pass 32: LOAD 1 / LOAD 2 (browser channel, notes
        # 70 / 71 — midi_map.DDJ_RB's ('load', deck)).
        if channel == 6 and number in (70, 71):
            return ('load_row', number - 70)
        return None
    if kind == 'cc':
        # Pass 32: BROWSE turn (browser channel, CC 64) —
        # difference-count, decoded like the Remote Script's
        # browse: below 64 the value IS the CW detent count,
        # above it the value minus 128 is the CCW count.
        if channel == 6 and number == 64:
            delta = value if value < 64 else value - 128
            return ('browse', delta) if delta else None
        if channel in (0, 1):
            if number == 19:
                return ('volume', channel, value)
            if number == 4:
                return ('knob', channel, 'gain', value)
            if number in _KNOB_CC:
                return ('knob', channel, _KNOB_CC[number], value)
            if number in (33, 34):
                delta = value if value < 64 else value - 128
                return ('jog', channel, delta) if delta else None
            if (channel, number) in ((0, 0), (1, 5)):
                return ('tempo', channel, value)
            return None
        if channel == 6:
            if number == 23:
                return ('knob', 0, 'filter', value)
            if number == 24:
                return ('knob', 1, 'filter', value)
            if number == 31:
                return ('cross', value)
            if number == 8:
                return ('master', value)
        return None
    return None


def led_states(playing, monitored):
    """(channel, note, on) for every LED the app drives: PLAY
    (note 11, deck channel) follows the deck's playing state; the
    headphone CUE button (note 84, deck channel) follows the
    app's monitor state for ITS deck. Pass 28: monitor is
    per-deck (both may be on), so `monitored` is the set of
    monitored deck indexes — a lone deck index or None (the
    pre-pass-28 shape) is still accepted."""
    if monitored is None:
        monitored = ()
    elif isinstance(monitored, int):
        monitored = (monitored,)
    out = []
    for deck in (0, 1):
        out.append((deck, 11, bool(playing[deck])))
        out.append((deck, 84, deck in monitored))
    return out


def _normalize(msg):
    """A mido message -> the (kind, channel, number, value) tuple
    `translate` eats, or None for message types we do not use."""
    if msg.type == 'note_on':
        return ('note', msg.channel, msg.note, msg.velocity)
    if msg.type == 'note_off':
        return ('note', msg.channel, msg.note, 0)
    if msg.type == 'control_change':
        return ('cc', msg.channel, msg.control, msg.value)
    return None


class MidoBackend:
    """Production backend: mido over python-rtmidi. Import or
    device failures surface as 'not available' / empty name lists,
    never as exceptions into the app."""

    def __init__(self):
        import mido
        mido.set_backend('mido.backends.rtmidi')
        self._mido = mido

    @property
    def available(self):
        return self._mido is not None

    def input_names(self):
        if self._mido is None:
            return []
        return list(self._mido.get_input_names())

    def output_names(self):
        if self._mido is None:
            return []
        return list(self._mido.get_output_names())

    def open_input(self, name, callback):
        def _cb(msg):
            normalized = _normalize(msg)
            if normalized is not None:
                callback(normalized)
        return self._mido.open_input(name, callback=_cb)

    def open_output(self, name):
        return self._mido.open_output(name)

    def send_note(self, port, channel, note, velocity):
        port.send(self._mido.Message('note_on', channel=channel,
                                     note=note, velocity=velocity))


def _find_ddj(names):
    for name in names:
        if 'ddj-rb' in name.lower():
            return name
    return None


class MidiController:
    """Owns the DDJ-RB connection and turns its messages into the
    window's own widget actions. Driven by Window.tick via poll();
    every entry point is failure-swallowing — a MIDI problem must
    never take the performance down."""

    def __init__(self, window, backend=None, journal=None):
        self.window = window
        self.backend = backend
        self.journal = journal
        self.available = None if backend is None else bool(getattr(backend, 'available', True))
        self._connecting = False
        self._closed = False
        self._faulted = False
        self._generation = 0
        self._failed_ports = []
        self.connected = False
        self._in_port = None
        self._out_port = None
        self._queue = deque()
        self._last_scan = None
        self._announced = False
        self._led_cache = {}
        # Pass 26: per-fader SET BPM state — the baseline captured
        # on leaving the detent, and the last value this fader
        # commanded (an outside move — dial, the other fader —
        # invalidates the baseline; see _tempo_fader).
        self._fader_base = [None, None]
        self._fader_last = [None, None]

    # -- connection -------------------------------------------------
    def poll(self, now=None):
        """Service an existing connection only. No import, scan or retry."""
        if self._closed or not self.connected:
            return
        try:
            while self._queue:
                self.dispatch(self._queue.popleft())
            if self.connected:
                self._sync_leds()
        except Exception:
            pass  # MIDI must never break the tick / the show

    def _call(self, operation, callback, **kwargs):
        if self.journal is not None:
            try:
                return self.journal.run(operation, callback, **kwargs)
            except DeviceCleanupError as error:
                self._faulted = True
                self._failed_ports.append(error.resource)
                raise
        return callback()  # injected backends in mapping tests

    def connect(self):
        """One explicit connection attempt; a timer never calls this method."""
        if (self._closed or self._faulted or self._connecting or self.connected
                or getattr(self.window, '_closing', False)):
            return
        self._connecting = True
        self._generation += 1
        try:
            if self.backend is None:
                self.backend = self._call('midi.import', MidoBackend)
            self.available = bool(getattr(self.backend, 'available', True))
            if not self.available:
                raise RuntimeError('MIDI backend unavailable')
            self._scan()
        except Exception as error:
            self.disconnect()
            self.window._status_fn = lambda lang, e=str(error): 'MIDI: ' + e
            self.window._apply_status()
        finally:
            self._connecting = False

    def _scan(self):
        if not self._connecting:
            raise RuntimeError('MIDI scan requires an explicit connect operation')
        name = _find_ddj(self._call('midi.enumerate_inputs', self.backend.input_names))
        if name is None:
            self._announced = True
            self._announce(False)
            return
        generation = self._generation
        def receive(message):
            if not self._closed and generation == self._generation:
                self._queue.append(message)
        self._in_port = self._call('midi.open_input',
            lambda: self.backend.open_input(name, receive),
            cleanup=lambda port: port.close(), port=name)
        out_name = _find_ddj(self._call('midi.enumerate_outputs', self.backend.output_names))
        self._out_port = None
        if out_name is not None:
            try:
                self._out_port = self._call('midi.open_output',
                    lambda: self.backend.open_output(out_name),
                    cleanup=lambda port: port.close(), port=out_name)
            except DeviceCleanupError:
                raise
            except Exception:
                self._out_port = None
        self.connected = True
        self._led_cache = {}
        self._announced = True
        self._announce(True)

    def _announce(self, connected):
        import i18n
        key = 'midi_connected' if connected else 'midi_disconnected'
        self.window._status_fn = lambda lang, k=key: i18n.tr(k, lang)
        self.window._apply_status()

    def disconnect(self):
        was_connected = self.connected
        self.connected = False
        self._generation += 1
        for role, port in (('input', self._in_port), ('output', self._out_port)):
            try:
                if port is not None:
                    self._call('midi.close_' + role, port.close)
            except Exception:
                self._faulted = True  # uncertain close: no further open in this session
                self._failed_ports.append(port)
        self._in_port = self._out_port = None
        self._queue.clear()
        self._led_cache.clear()
        if was_connected and not self._closed:
            self._announce(False)

    def close(self):
        self._closed = True
        self.disconnect()

    # -- LEDs ---------------------------------------------------------
    def _sync_leds(self):
        if self._out_port is None:
            return
        decks = self.window.engine.decks
        # Pass 28: the per-deck monitor set when the window has
        # one; the legacy single value otherwise (test doubles).
        monitored = getattr(self.window, 'monitor_decks', None)
        if monitored is None:
            monitored = getattr(self.window, 'monitor_deck', None)
        states = led_states([d['playing'] for d in decks], monitored)
        for channel, note, on in states:
            key = (channel, note)
            if self._led_cache.get(key) != on:
                self._led_cache[key] = on
                try:
                    self.backend.send_note(self._out_port, channel,
                                           note, 127 if on else 0)
                except Exception:
                    pass

    # -- dispatch -----------------------------------------------------
    def dispatch(self, message):
        """Execute one normalized message against the window.
        Public so tests (and future input sources) can drive it
        directly."""
        if getattr(self.window, '_diagnostic_busy', False):
            return
        intent = translate(*message)
        if intent is None:
            return
        kind = intent[0]
        window = self.window
        engine = window.engine
        if kind == 'play':
            window.decks[intent[1]].play.click()
        elif kind == 'cue':
            window.decks[intent[1]].pad_cue.click()
        elif kind == 'pad':
            deck = window.decks[intent[1]]
            buttons = (deck.pad_cue_set, deck.pad_cue, deck.pad_hot1,
                       deck.pad_hot1s, deck.quant, deck.sync)
            buttons[intent[2] - 1].click()
        elif kind == 'knob':
            _, deck, action, value = intent
            window.decks[deck].controls[action].setValue(
                round(value * 100 / 127))
        elif kind == 'volume':
            window.decks[intent[1]].volume.setValue(
                round(intent[2] * 100 / 127))
        elif kind == 'cross':
            window.cross.setValue(round(intent[1] * 1000 / 127))
        elif kind == 'master':
            window.master.setValue(round(intent[1] * 100 / 127))
        elif kind == 'jog':
            _, deck, delta = intent
            if engine.decks[deck]['track'] is not None:
                # Pass 24 (user hardware report, 2026-11-27: 「スク
                # ラッチ（なっじの方向逆）」): the v1 sign felt
                # backwards at the platter, so the jog runs AGAINST
                # the raw delta. translate() still decodes the wire
                # value faithfully; the inversion lives here, in
                # what the app does with it.
                # Pass 28: forwarded as an engine 'jog' DELTA (see
                # JOG_STEP_FRAMES) — the engine applies it to the
                # live position, so a burst of messages accumulates
                # instead of collapsing onto one stale position,
                # and no quantize snap quantises the move to beats.
                engine.command('jog', deck, -delta * JOG_STEP_FRAMES)
        elif kind == 'tempo':
            self._tempo_fader(intent[1], intent[2])
        elif kind == 'monitor':
            window.toggle_monitor(intent[1])
        elif kind == 'browse':
            # Pass 32: the knob walks the set-list cursor;
            # the window clamps and repaints.
            window.move_setlist_cursor(intent[1])
        elif kind == 'load_row':
            # Pass 32: LOAD 1/2 load the cursor row onto the
            # named deck (rekordbox's left/right LOAD).
            window.load_cursor_row(intent[1])

    def _tempo_fader(self, deck, value):
        """TEMPO fader -> master SET BPM, via the window's own
        set_set_bpm (the same door the SET BPM dial's drag uses,
        so hardware and mouse moves journal identically).

        The fader is a pickup control around a captured baseline:
        the first move out of the detent band captures the current
        SET BPM, travel maps to ±TEMPO_BPM_RANGE around it in
        0.1 BPM steps, and returning to the detent restores the
        baseline exactly. Either fader may drive — the last one
        moved wins. If the SET BPM changed behind this fader's
        back (the dial, the other fader), its baseline is stale
        and is re-captured on the next move instead of stomping
        the newer value on detent return. With no SET BPM source
        yet (no set list, no Deck A track) the fader is inert."""
        window = self.window
        current = window.set_bpm_now
        if current is None:
            return
        last = self._fader_last[deck]
        if last is not None and abs(current - last) > 0.051:
            self._fader_base[deck] = None
            self._fader_last[deck] = None
            last = None
        if value in DETENT:
            base = self._fader_base[deck]
            if base is not None and abs(current - base) > 0.051:
                window.set_set_bpm(base)
                self._fader_last[deck] = base
            return
        if self._fader_base[deck] is None:
            self._fader_base[deck] = current
        base = self._fader_base[deck]
        offset = (value - 64) / 63.0 if value > 64 else (value - 64) / 64.0
        bpm = round((base + TEMPO_BPM_RANGE * offset) * 10) / 10
        if last is None or abs(bpm - last) > 0.051:
            window.set_set_bpm(bpm)
            self._fader_last[deck] = bpm
