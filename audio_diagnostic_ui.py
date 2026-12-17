"""On-demand audio settings/diagnostics; decoding stays on the worker pool."""
import json
import time
import i18n
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QComboBox, QPushButton, QSlider, QPlainTextEdit, QFileDialog, QCheckBox)
from audio_diagnostics import prepare_original


class AudioDiagnosticDialog(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.future = None
        self._request = None
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(730, 600)
        self.setWindowTitle(self.trtext('Audio settings / diagnostics', '音声設定・診断'))
        layout = QVBoxLayout(self)
        connection = QHBoxLayout()
        self.connection_buttons = {}
        for english, japanese, callback in (
            ('Scan outputs', '出力を検索', owner.refresh_audio_devices),
            ('Connect audio', '音声を接続', owner.start_audio),
            ('Disconnect audio', '音声を切断', owner.disconnect_audio),
            ('Connect MIDI', 'MIDIを接続', owner.midi.connect),
            ('Disconnect MIDI', 'MIDIを切断', owner.midi.disconnect),
        ):
            button = QPushButton(self.trtext(english, japanese))
            self.connection_buttons[english] = button
            button.clicked.connect(callback)
            button.clicked.connect(self.refresh_connections)
            connection.addWidget(button)
        layout.addLayout(connection)
        connection_note = QLabel(self.trtext(
            'Outputs appear in the main device selector after Scan outputs. '
            'Disconnect audio before rescanning or changing outputs.',
            '検索した出力はメイン画面のデバイス選択欄に表示されます。'
            '出力の変更・再検索は音声を切断してから行ってください。'))
        connection_note.setWordWrap(True)
        layout.addWidget(connection_note)
        self.exclusive = QCheckBox(self.trtext('WASAPI exclusive (next connection)', 'WASAPI排他（次回の接続から）'))
        self.exclusive.setChecked(owner.audio_exclusive)
        self.exclusive.toggled.connect(lambda value: setattr(owner, 'audio_exclusive', value))
        layout.addWidget(self.exclusive)
        info = QLabel(self.trtext(
            'Original audition decodes the selected deck file again and converts once to the device rate. '
            'DJ playback pauses. EQ, filter, gain, crossfader, sync, tempo, key lock and auto mix are bypassed. '
            'This audition is separate from performance recording. Output level below is manual.',
            '原音試聴は選択したデッキの曲を読み直し、必要な場合だけ出力レートへ1回変換します。'
            'DJ再生を一時停止し、EQ・FILTER・GAIN・クロスフェーダー・同期・BPM変更・'
            'キー・ロック・自動ミックスを通しません。演奏記録とは独立した試聴です。下の音量は手動調整です。'))
        info.setWordWrap(True)
        layout.addWidget(info)
        row = QHBoxLayout()
        self.deck = QComboBox()
        self.deck.addItems(['DECK A', 'DECK B'])
        self.bus = QComboBox()
        self.bus.addItems(['MASTER 1/2', 'CUE 3/4'])
        self.play = QPushButton(self.trtext('Play original', '原音を試聴'))
        self.stop = QPushButton(self.trtext('Stop original', '原音試聴を停止'))
        self.play.clicked.connect(self.start_original)
        self.stop.clicked.connect(self.stop_original)
        for widget in (self.deck, self.bus, self.play, self.stop):
            row.addWidget(widget)
        layout.addLayout(row)
        levelrow = QHBoxLayout()
        self.level_label = QLabel()
        self.level = QSlider(Qt.Orientation.Horizontal)
        self.level.setRange(0, 100)
        self.level.setValue(25)
        self.level.valueChanged.connect(self.change_level)
        levelrow.addWidget(self.level_label)
        levelrow.addWidget(self.level)
        layout.addLayout(levelrow)
        self.change_level(25)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.live = QLabel()
        self.live.setWordWrap(True)
        self.live.setTextFormat(Qt.TextFormat.PlainText)
        self.live.hide()
        layout.addWidget(self.live)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.details, 1)
        self.inspect = QPushButton(self.trtext('Show current JSON snapshot', '現在の診断JSONを表示'))
        self.inspect.setAutoDefault(False)
        self.inspect.clicked.connect(self.show_snapshot)
        self.inspect.hide()
        layout.addWidget(self.inspect)
        save = QPushButton(self.trtext('Save diagnostic JSON', '診断JSONを保存'))
        save.clicked.connect(self.save_report)
        layout.addWidget(save)
        # While connected, only an explicit request may expand the history.
        # Keep the identity of the current meter, never a native stream handle.
        self._live_meter = None
        self._details_text = None
        self._details_updated_at = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(250)
        self.refresh()

    def trtext(self, english, japanese):
        return japanese if self.owner.lang == 'jp' else english

    def change_level(self, value):
        self.level_label.setText(self.trtext('Diagnostic level', '診断音量') + f': {value}%')
        if self.owner.diagnostic_original is not None:
            self.owner.diagnostic_original.level = value / 100

    def start_original(self):
        reason = self.owner.capture_block_reason()
        if reason is not None:
            self.message.setText(i18n.tr(reason, self.owner.lang))
            return
        deck_index, bus = self.deck.currentIndex(), self.bus.currentIndex() * 2
        if deck_index not in (0, 1) or bus not in (0, 2):
            return
        track = self.owner.decks[deck_index].wave.track
        if track is None:
            self.message.setText(self.trtext('Load a track on the selected deck first.', '選択したデッキに曲を読み込んでください。'))
            return
        stream = self.owner.stream
        if stream is None or not stream.active:
            self.message.setText(self.trtext('Connect audio explicitly before auditioning.', '先に「音声を接続」を操作してください。'))
            return
        if bus == 2 and stream.channels < 4:
            self.message.setText(self.trtext('CUE diagnosis requires a single 4-channel stream.', 'CUE原音試聴にはDDJ-RB ASIOなどの4ch出力が必要です。'))
            return
        self.stop_original()
        self.owner.last_original = None
        self._request = (stream, getattr(self.owner, '_audio_generation', 0),
                         deck_index, track, bus)
        self.owner._diagnostic_busy = True
        self.refresh_connections()
        with self.owner._cue_lock:
            self.owner._cue_fifo.clear()
        self.owner.engine.command('stop_preview')
        for deck in (0, 1):
            self.owner.engine.command('play', deck, False)
        try:
            self.future = self.owner.pool.submit(prepare_original, track.path, stream.samplerate)
        except Exception as error:
            self.stop_original()
            self.message.setText(str(error))
            return
        self.message.setText(self.trtext('Preparing native-rate PCM…', '出力レートのPCMを準備中…'))

    def stop_original(self):
        self._request = None
        if self.future is not None:
            self.future.cancel()
            self.future = None
        self.owner.diagnostic_original = None
        self.owner._diagnostic_busy = False
        self.refresh_connections()

    def refresh_connections(self):
        owner = self.owner
        connected = owner.stream is not None or owner.cue_stream is not None
        ready = owner.capture_block_reason() is None
        self.deck.setEnabled(not owner._diagnostic_busy)
        self.bus.setEnabled(not owner._diagnostic_busy)
        self.play.setEnabled(ready and owner.stream is not None)
        buttons = self.connection_buttons
        buttons['Scan outputs'].setEnabled(ready and not connected)
        buttons['Connect audio'].setEnabled(ready and not connected)
        buttons['Disconnect audio'].setEnabled(connected)
        buttons['Connect MIDI'].setEnabled(ready and not owner.midi.connected)
        buttons['Disconnect MIDI'].setEnabled(owner.midi.connected)
        if (owner.device_journal.failure is not None or owner._audio_close_failed or owner.midi._faulted
                or (not connected and (owner.devices.currentIndex() < 0
                                       or (owner.audio_diag or {}).get('startup_error')))):
            self.message.setText(owner.status.text())

    def refresh(self):
        started = time.perf_counter()
        self._refresh_display()
        meter = self._live_meter
        if meter is not None and meter.first_start is not None:
            meter.note_display_refresh(started, time.perf_counter())

    def _refresh_display(self):
        self.refresh_connections()
        if self.future is not None and self.future.done():
            future, self.future = self.future, None
            try:
                original = future.result()
                # Never retarget a pending decode, even to a same-rate replacement.
                stream, generation, deck, track, bus = self._request
                if (self.owner.stream is not stream
                        or getattr(self.owner, '_audio_generation', 0) != generation
                        or self.owner.capture_block_reason() != 'original_busy'
                        or not stream.active or stream.channels < bus + 2
                        or int(round(stream.samplerate)) != original.output_rate
                        or self.deck.currentIndex() != deck or self.bus.currentIndex() * 2 != bus
                        or self.owner.decks[deck].wave.track is not track):
                    raise RuntimeError(self.trtext('Source or output changed. Audition cancelled.',
                                                   '音源または出力が変わったため試聴を中止しました。'))
                original.level = self.level.value() / 100
                original.bus = bus
                self.owner.diagnostic_original = original
                self.message.setText(self.trtext('Original PCM audition — DJ processing bypassed.', '原音PCMを試聴中 — DJ音声加工はバイパス中'))
            except Exception as exc:
                self.stop_original()
                self.message.setText(str(exc))
        original = self.owner.diagnostic_original
        if original is not None and original.failed:
            self.stop_original()
            self.message.setText(self.trtext('Output error. Audition stopped.', '出力エラーのため試聴を停止しました。'))
        elif original is not None and original.output_complete:
            self.owner.last_original = original.receipt()
            self.stop_original()
            self.message.setText(self.trtext('Original audition finished. DJ playback remains paused.', '原音試聴が終了しました。DJ再生は一時停止のままです。'))
        owner = self.owner
        stream = owner.stream
        connected = stream is not None or owner.cue_stream is not None
        active_meter = owner.audio_telemetry if connected else None
        if active_meter is not self._live_meter:
            self._live_meter = active_meter
            self._details_updated_at = None
            self.inspect.setVisible(connected)
            self.live.setVisible(connected)
            self.details.setVisible(not connected)
        if connected:
            meter = owner.audio_telemetry.summary()
            report = dict(device=owner.audio_device_name, hostapi=owner.hostapi_name,
                          output_rate=getattr(stream, 'samplerate', None))
            self._update_live(meter, stream)
        else:
            report = owner.audio_diagnostic_snapshot()
            meter = report['telemetry']
        summary = self.trtext(
            '{device} / {host}\nOutput: {rate} Hz | Actual block: {frames} frames\n'
            'Callback p99/max: {p99:.2f}/{maximum:.2f} ms | Deadline misses: {late} | Underruns: {under}\n'
            'Driver-reported latency is not measured physical latency. Zero underruns alone does not prove clean audio.',
            '{device} / {host}\n出力: {rate} Hz｜実際のブロック: {frames} フレーム\n'
            '処理時間 p99/最大: {p99:.2f}/{maximum:.2f} ms｜時間超過: {late} 回｜アンダーラン: {under} 回\n'
            'ドライバー申告の遅延と実測した物理遅延は異なります。アンダーラン0だけでは音質正常とは判定できません。'
        ).format(device=report['device'],host=report['hostapi'],rate=report['output_rate'],
                 frames=meter['last_buffer_frames'],p99=meter['callback_p99_ms'],
                 maximum=meter['callback_max_ms'],late=meter['deadline_misses'],
                 under=meter['output_underflows'])
        if summary != self.summary.text():
            self.summary.setText(summary)
        if not connected:
            self._maybe_update_details(report)

    def _update_live(self, meter, stream):
        owner = self.owner
        receipt = owner.last_original
        text = self.trtext(
            '{channels} ch | MIDI {midi} | Peak {peak:.6f} → {output_peak:.6f} | Hard clips {hard_clipped_samples} | Status {status_count} | Errors {callback_exceptions}\n'
            'Invalid samples {nonfinite_samples} | Over range {over_full_scale_samples} | '
            'Gaps ≥1 block {extra_block_gap_count} | Longest extra gap {max_extra_callback_start_gap_ms:.2f} ms',
            '{channels} ch｜MIDI {midi}｜ピーク {peak:.6f} → {output_peak:.6f}｜強制クリップ {hard_clipped_samples}｜状態通知 {status_count}｜例外 {callback_exceptions}\n'
            '非有限値 {nonfinite_samples}｜過大入力 {over_full_scale_samples}｜'
            '1ブロック以上の遅れ {extra_block_gap_count}｜最大の遅れ {max_extra_callback_start_gap_ms:.2f} ms'
        ).format(channels=getattr(stream, 'channels', '?'),
                 midi='ON' if owner.midi.connected else 'OFF', **meter)
        if receipt:
            peaks = ' / '.join(f'{v:.6f}' for v in receipt['channel_peaks'])
            text += self.trtext('\nLast completed audition  ', '\n直前の試聴完了　')
            text += f"{receipt['output_pair']}  {receipt['frames']} frames  [{peaks}]"
        if self.details.isVisible():
            text += self.trtext('\nJSON below is a snapshot. Save captures current values.',
                                '\n下のJSONは表示時点の記録です。保存時には最新値を取得します。')
        if text != self.live.text():
            self.live.setText(text)

    def show_snapshot(self):
        if self._live_meter is None:
            return
        started = time.perf_counter()
        self._details_updated_at = None
        self._maybe_update_details(self.owner.audio_diagnostic_snapshot())
        self.details.show()
        self._refresh_display()
        meter = self._live_meter
        if meter is not None and meter.first_start is not None:
            meter.note_display_refresh(started, time.perf_counter(), manual=True)

    def _maybe_update_details(self, report, now=None):
        """Re-render the JSON details at most once per second and
        only when changed. Returns True when the text was reset.
        The save button always writes a fresh snapshot, so a stale
        on-screen copy never reaches the saved file."""
        now = time.monotonic() if now is None else now
        if (self._details_updated_at is not None
                and now - self._details_updated_at < 1.0):
            return False
        # The saved file retains the two event rings in full. Avoid growing
        # the text widget by hundreds of timing rows after a long session.
        if 'telemetry' in report:
            report = dict(report)
            for name in ('telemetry', 'cue_telemetry'):
                meter = report[name] = dict(report[name])
                events = meter.pop('diagnostic_refresh_events', [])
                meter['diagnostic_refresh_event_count'] = len(events)
        text = json.dumps(report, ensure_ascii=False, indent=2)
        self._details_updated_at = now
        if text == self._details_text:
            return False
        self._details_text = text
        # Preserve scroll position while refreshing measurements.
        scroll = self.details.verticalScrollBar().value()
        self.details.setPlainText(text)
        self.details.verticalScrollBar().setValue(scroll)
        return True

    def save_report(self):
        path, _ = QFileDialog.getSaveFileName(self, self.trtext('Save diagnostics', '診断を保存'),
                                            'MixAble-audio-quality.json', 'JSON (*.json)')
        if path:
            try:
                Path(path).write_text(json.dumps(self.owner.audio_diagnostic_snapshot(), ensure_ascii=False, indent=2), encoding='utf-8')
                self.message.setText(path)
            except OSError as exc:
                self.message.setText(str(exc))

    def done(self, result):
        # Esc invokes reject()/done() without necessarily sending closeEvent.
        self.timer.stop()
        self.stop_original()
        super().done(result)

    def closeEvent(self, event):
        self.timer.stop()
        self.stop_original()
        event.accept()
