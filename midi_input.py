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
- Execution: two lanes (2026-12-12 operability work). Until
  then every gesture waited for the window's 40 ms GUI tick,
  which dispatched it onto the same widgets the mouse drives —
  up to a full tick of dead time between the DDJ-RB and the
  sound, on top of the audio block. Now PERFORMANCE gestures
  (PLAY / CUE / pads / jog / knobs / faders / cross / master /
  TEMPO) are translated on the MIDI receive thread straight
  into engine commands — the identical actions and journal
  events the widget path minted, applied at the next audio
  block — while GUI gestures (monitor toggle, BROWSE cursor,
  LOAD, CUE release bookkeeping) still queue for the tick,
  because they touch Qt widgets and window state. The widgets
  reflect hardware moves from engine state on the tick
  (Window.tick sync), so the screen still follows the hands.
  Nothing bypasses the journal — that capture is the product's
  core promise, and the journal event shapes are unchanged.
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
from device_journal import DeviceCleanupError, DeviceJournalError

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

# Intent kinds that must run on the GUI thread (Qt widgets /
# window state). Everything else is a performance gesture and
# goes straight to the engine command queue on receipt.
GUI_KINDS = frozenset(('monitor', 'browse', 'load_row'))


def centre_value(value):
    """7-bit MIDI -> 0..1 for centre-detent knobs (GAIN / EQ /
    FILTER), piecewise linear so the detent (64) is EXACTLY 0.5
    and both ends are exact. The old widget path quantised to
    101 steps (round(v*100/127)); this keeps all 128 steps at
    ~0.0078 spacing while preserving the neutral point the
    widget path happened to land on."""
    if value < 64:
        return 0.5 * value / 64.0
    return 0.5 + 0.5 * (value - 64) / 63.0


def linear_value(value):
    """7-bit MIDI -> 0..1 for faders (channel / cross / master)."""
    return value / 127.0


def translate(kind, channel, number, value):
    """One normalized MIDI message -> one intent tuple, or None.

    kind is 'note' (value = velocity; a note-off arrives as
    value 0) or 'cc' (value = 0..127). Channels are 0-based,
    matching the official list's conversion in midi_map.DDJ_RB.
    """
    if kind == 'note':
        if value == 0:
            # CUE release (user-approved 2026-12-13): ends a
            # hold-preview started by the press. It is a
            # performance gesture and dispatches on receipt,
            # like the press — never via the 40 ms GUI tick.
            if number == 12 and channel in (0, 1):
                return ('cue_release', channel)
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
                # 2026-12-13 jog split (official DDJ-RB numbers):
                # CC34 = platter TOP (scratch / position),
                # CC33 = jog SIDE (true nudge rate bend while
                # playing; fine position move while stopped).
                delta = value if value < 64 else value - 128
                kind = 'jog_top' if number == 34 else 'jog_side'
                return (kind, channel, delta) if delta else None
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


def led_states(playing, monitored, cue_states=None):
    """(channel, note, on) for every LED the app drives: PLAY
    (note 11) follows playing; CUE (note 12) is lit while the
    deck is cue-previewing or parked stopped exactly on its cue
    point; the headphone CUE button (note 84) follows the app's
    per-deck monitor state. `monitored` is the set of monitored
    deck indexes (a lone index or None is still accepted)."""
    if monitored is None:
        monitored = ()
    elif isinstance(monitored, int):
        monitored = (monitored,)
    if cue_states is None:
        cue_states = (False, False)
    out = []
    for deck in (0, 1):
        out.append((deck, 11, bool(playing[deck])))
        out.append((deck, 12, bool(cue_states[deck])))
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

    def input_only_names(self):
        # mido 1.3.3 get_input_names() calls get_devices(), which instantiates
        # both MidiIn and MidiOut. Keep the exercise strictly on the input side.
        import rtmidi
        probe = rtmidi.MidiIn()
        try:
            return list(probe.get_ports())
        finally:
            probe.delete()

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
        self._port_names = {}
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
        # CUE-release counters (diagnostic bookkeeping; the
        # release itself dispatches to the engine on receipt).
        self.cue_releases = [0, 0]
        self._last_cue_release = [None, None]

    # -- connection -------------------------------------------------
    def poll(self, now=None):
        """Drain the GUI lane and sync LEDs. Performance gestures
        no longer wait for this — they dispatch on receipt (see
        route). No import, scan or retry happens here."""
        if self._closed or not self.connected:
            return
        try:
            while self._queue:
                generation, intent = self._queue.popleft()
                if generation == self._generation:
                    self._dispatch_gui(intent)
            if self.connected:
                self.sync_leds()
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
                or getattr(self.window, '_closing', False)
                or getattr(self.window, '_audio_busy', False)
                or getattr(self.window, '_audio_close_failed', False)
                or getattr(self.window, '_recording', False)
                or getattr(self.window, '_diagnostic_busy', False)
                or (self.journal is not None and self.journal.failure is not None)):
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
        if getattr(self, 'input_only', False):
            from ddj_practice import unique_input
            name = unique_input(self._call('midi.enumerate_inputs', self.backend.input_only_names))
        else:
            name = _find_ddj(self._call('midi.enumerate_inputs', self.backend.input_names))
        if name is None:
            self._announced = True
            self._announce(False)
            return
        generation = self._generation
        def receive(message):
            # Runs on the backend's MIDI thread. Performance
            # gestures dispatch from here straight into the
            # engine command queue (thread-safe); GUI gestures
            # queue for Window.tick. A stale generation (after
            # disconnect/reconnect) drops everything.
            if self.connected and not self._closed and generation == self._generation:
                self.route(message, generation)
        self._port_names['input'] = name
        self._in_port = self._call('midi.open_input',
            lambda: self.backend.open_input(name, receive),
            cleanup=lambda port: port.close(), port=name)
        out_name = None
        if not getattr(self, 'input_only', False):
            out_name = _find_ddj(self._call('midi.enumerate_outputs', self.backend.output_names))
        self._out_port = None
        if out_name is not None:
            self._port_names['output'] = out_name
            try:
                self._out_port = self._call('midi.open_output',
                    lambda: self.backend.open_output(out_name),
                    cleanup=lambda port: port.close(), port=out_name)
            except (DeviceCleanupError, DeviceJournalError):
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
        if connected and self._out_port is None:
            key = 'midi_no_feedback'
        if self._faulted:
            key = 'audio_close_failed'
        self.window._status_fn = lambda lang, k=key: i18n.tr(k, lang)
        self.window._apply_status()

    def disconnect(self):
        was_connected = self.connected
        self.connected = False
        self._generation += 1
        for role, port in (('input', self._in_port), ('output', self._out_port)):
            try:
                if port is not None:
                    if self.journal is None:
                        port.close()
                    else:
                        self.journal.release('midi.close_' + role, port.close,
                                             port=self._port_names.get(role))
            except Exception:
                self._faulted = True  # uncertain close: no further open in this session
                self._failed_ports.append(port)
        self._in_port = self._out_port = None
        self._port_names.clear()
        self._queue.clear()
        self._led_cache.clear()
        if was_connected and not self._closed:
            self._announce(False)

    def close(self):
        self._closed = True
        self.disconnect()

    # -- LEDs ---------------------------------------------------------
    def sync_leds(self):
        if self._out_port is None:
            return
        decks = self.window.engine.decks
        # Pass 28: the per-deck monitor set when the window has
        # one; the legacy single value otherwise (test doubles).
        monitored = getattr(self.window, 'monitor_decks', None)
        if monitored is None:
            monitored = getattr(self.window, 'monitor_deck', None)
        cue_states = [
            bool(d.get('cue_preview')) or (
                not d['playing'] and d.get('track') is not None
                and d.get('position') == d.get('cue'))
            for d in decks]
        states = led_states([d['playing'] for d in decks], monitored,
                            cue_states)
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
    # -- dispatch -----------------------------------------------------
    def dispatch(self, message):
        """Route one normalized message. Public so tests (and
        future input sources) can drive it directly; the backend
        receive callback calls the same door."""
        self.route(message)

    def route(self, message, generation=None):
        """Split one message into its lane. Performance gestures
        execute NOW, on the caller's thread (the MIDI receive
        thread in production): they only enqueue engine commands
        (SimpleQueue, thread-safe) and read plain window scalars,
        never Qt widgets. GUI gestures queue for poll() on the
        window's tick. Order within each lane is receive order;
        the journal records engine application order, which is
        command-queue order — performance gestures now land at
        the next audio block instead of up to 40 ms later."""
        if getattr(self.window, '_diagnostic_busy', False):
            return
        # Re-check the connection generation at dispatch time:
        # a message that passed receive()'s check just before a
        # disconnect must not dispatch into the next connection
        # (audit finding F6, 2026-12-12). GUI intents carry
        # their generation into the queue for the same reason.
        if generation is not None and generation != self._generation:
            return
        intent = translate(*message)
        if intent is None:
            return
        if intent[0] in GUI_KINDS:
            self._queue.append((self._generation, intent))
        else:
            self._dispatch_performance(intent)

    # Pad number -> engine command (the six app pads, in order).
    _PAD_COMMANDS = ('cue_set', 'cue_jump', 'hotcue_jump',
                     'hotcue_set', 'quantize_toggle', 'sync_pad')

    def _dispatch_performance(self, intent):
        """One performance gesture -> engine command(s), with the
        same actions/values the widget path produced (knob/fader
        values are now full 7-bit resolution instead of the
        widget's 101 steps — see centre_value). Toggle-shaped
        gestures (PLAY, quantize pad, SYNC pad) send toggle
        commands the engine resolves at application time, so
        rapid presses each count once."""
        kind = intent[0]
        engine = self.window.engine
        if kind == 'play':
            engine.command('play_toggle', intent[1])
        elif kind == 'cue':
            engine.command('cue_press', intent[1])
        elif kind == 'pad':
            _, deck, number = intent
            action = self._PAD_COMMANDS[number - 1]
            if action in ('hotcue_jump', 'hotcue_set'):
                engine.command(action, deck, 1)
            else:
                engine.command(action, deck)
        elif kind == 'knob':
            _, deck, action, value = intent
            if action == 'gain':
                engine.command('gain', deck, centre_value(value) * 2.0)
            else:
                engine.command(action, deck, centre_value(value))
        elif kind == 'volume':
            engine.command('volume', intent[1], linear_value(intent[2]))
        elif kind == 'cross':
            engine.command('cross', None, linear_value(intent[1]))
        elif kind == 'master':
            engine.command('master', None, linear_value(intent[1]))
        elif kind in ('jog_top', 'jog_side'):
            _, deck, delta = intent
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
            # The engine itself ignores jogs on an empty deck, so
            # no deck-state read is needed on this thread. TOP
            # keeps the established position-delta form; SIDE
            # sends signed ticks to the engine's nudge bend
            # (same inverted sign convention).
            if kind == 'jog_top':
                engine.command('jog', deck, -delta * JOG_STEP_FRAMES)
            else:
                engine.command('nudge', deck, -delta)
        elif kind == 'cue_release':
            self.cue_releases[intent[1]] += 1
            self._last_cue_release[intent[1]] = time.monotonic()
            engine.command('cue_release', intent[1])
        elif kind == 'tempo':
            self._tempo_fader(intent[1], intent[2])

    def _dispatch_gui(self, intent):
        """One GUI-lane gesture, on the window's tick thread."""
        kind = intent[0]
        window = self.window
        if kind == 'monitor':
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
