# MIDI mapping

## 現在の実装（2026-12-03）

DDJ-RBの入出力・割当・LED処理は `midi_input.py` に実装済みです。
Python 3.12の配布版にmido/RtMidiを同梱し、実DDJ-RBのMIDIポートを開閉できることを確認。
全物理ノブ・フェーダーの手操作確認は別途必要です。APC40各機種は実機未確認です。
P0の原音試聴準備中・試聴中はMIDI入力を停止し、DJ演奏の状態変更を防ぎます。
通常再生のMIDI動作と操作イベント記録は維持します。

## 初期計画（履歴）

MIDI入出力は未実装。midi_map.pyに暫定マッピング/Learn/LEDロジックのみ存在。
APC40初代、APC40 MKII、DDJ-RBすべて実機未確認。
推測したnote/CC番号は出荷プロファイルにしない。
次段階でUSB識別、ポート選択、Learn、channel/note/CC、絶対/相対値、LED feedbackを実装。
実機がない場合は合成MIDIのnote-on/off、CC境界、連続フェーダー、切断・再接続をテストする。
プロファイルにはmodel、firmware、検証日、実機/シミュレーションの別を記録する。
