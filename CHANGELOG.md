# Changelog

## 2026-12-06 — 検証パッケージの起動前ガード
- ビルド前のMIDI importをファイル確認へ変更し、build.pyのimport時の副作用を除去。
- 隔離検証用のruntime hookで本体起動前から機器importを禁止し、終了後も確認する。
- 検証用exeはGitHub Windows内でのみ扱い、公開成果物はJSON/PNGに限定。
- 配布停止・実機再現停止は継続。標準ライブラリ検証19件。
- Windows CIで562 passed / 1 skipped。検証用exeの起動・終了も成功し、
  機器import試行0・ロード済み0・音声未接続をJSONで確認。実機安全性の証明は含まない。

## 2026-12-05 — 起動分離（使用・配布停止を継続）
- 起動時の音声/MIDI初期化・探索を除去し、明示的な接続操作へ移動。
- 自動再接続、失敗時の別デバイス/別形式への連続試行、診断保存時の再接続を停止。
- 機器開閉を永続記録し、終了失敗・記録失敗時の処理と部分接続の解放を追加。
- 実バックエンドを禁止したCIへ変更。exeビルド・配布は保留。
- カーネル障害の根本原因と音質P0は未解決。詳細は STARTUP_ISOLATION_2026-12-05.md。

## 2026-12-03 — P0音声修正候補（P0未完了）
- KEY LOCK unity再生の原音破壊、SRC位相窓、EQ/FILTER状態、別端子Cue FIFO欠落を修正。
- 原音独立試聴、出力直前の品質/時間監視、日本語・英語診断画面を追加。
- 波形の画素分解能を保ち、背景再利用と一括描画でGUI競合を軽減。
- 音響回帰30件追加。全体555 passed / 1 skipped。
- 通常ASIO、可変テンポ2デッキの時間超過は残存。詳細は P0_AUDIO_2026-12-03.md。

## 2026-12-02 — ASIO / Live演奏修復（レビュー用、未マージ）
- Live 10の正しい階層へノブ・音量・テンポのオートメーションを出力。
- 同一時刻の重複点、操作前に始まる不要なランプ、マスター音量の欠落を修正。
- Arrangement絶対終端と曲内位置を分離。テンポ積分とWarpで演奏時刻を保持。
- Sessionの保存再生状態とクロスフェード二重適用を解除。
- テンプレートの古い再生位置・Loop/Punch状態を引き継がない。
- ヘッドホンをEQ/GAIN後、チャンネル・クロス・マスター前のPFLへ修正。
- DDJ-RB ASIO 44.1kHz/4ch実ストリームと独立信号を確認。聴感は未確認。
- Live 10.1.43で実曲の読込、EQカーブ編集、保存・再読込を確認。
- Python 3.12へビルドを統一。MIDI依存の欠落をビルド時・配布smoke時の両方で検出。
- mido/python-rtmidiのライセンス収集を追加。最終検証件数はTEST_CHECKLIST.md。

## 0.2.0-trial — 2026-11-25
- Muse Phase 2ソースZIPを取り込み、Windowsで受領時30件を再検証。
- Loop/rate/EQ/FILTER/Quantize/previewの回帰修正。合計42件成功。
- WASAPI自動選択、ホスト別出力一覧、音声statusと処理時間計測、Phase 2 UI。
- 詳細はPHASE2_WINDOWS.md。mainは未変更。

## 0.2.0-dev — 2026-11-24 (Phase 2, 未リリース)
- パラメータ平滑化 (5ms) とソフトニーリミッターでクリック/音割れ対策。
- 3バンドEQ、GAIN、FILTER、CUE、HOT CUE、LOOP、Quantize、SYNC/tempo を追加 (UI配線含む)。
- ビートグリッド、キー推定 (Camelot)、SQLite解析キャッシュを追加。
- 自動ミックス計画 (フレーズ吸着、8/16/32/64小節候補、キー/BPM/ボーカル警告) の土台を追加。
- ライブラリ/SQLite、rekordbox XML取り込み、Ableton代替出力 (arrangement.json/markers.csv) を追加。
- MIDIマッピング/Learn/LED のロジック基盤を追加 (APC40/MKII/DDJ-RB、実機未検証)。
- WASAPI優先と報告レイテンシ表示。自動テスト 14件 → 30件。
- 未実装のまま: 音程維持タイムストレッチ、ASIO、ヘッドホン別出力、ALS互換、EDITタイムライン、同時WAV録音。

## 0.1.0 — 2026-11-24
- 初回Phase 1試遊版。2デッキ・波形・簡易BPM・音量・クロスフェーダー。
- A末尾/B先頭のミックス試聴と元状態の復元。
- 音声ブロック基準の操作イベント、自動JSONL、JSON書き出し。
- Windows実行可能ビルドとGitHub Actions定義。
- 高度DJ/自動セット/タイムライン/ALS/MIDIは含まれない。
