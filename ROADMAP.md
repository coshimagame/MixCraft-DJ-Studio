# Roadmap / 機能状態

## 最優先 P0（2026-12-03）

音質正常になるまで装飾・自動ミックス等の新規開発を優先しません。
unity KEY LOCK、SRC、Cue FIFO、原音診断は実装・回帰テスト済み。
GUI競合の軽減は実装済み。通常ASIO・2デッキ可変テンポの時間超過は**不具合あり**。
P0の聴感確認・長時間運用は未確認。次は音声処理の分離/ネイティブ化と負荷検証。
[測定・引き継ぎ](P0_AUDIO_2026-12-03.md)。

## 2026-12-02 修復ブランチの現在地

|機能|状態|検証範囲|
|---|---|---|
|DDJ-RB ASIO / 独立Cue|実機API確認済み|44.1kHz/4ch、フェーダー0でもCue。物理端子の実聴は未確認|
|操作→Live 10 ALS|実機確認済み（限定）|10.1.43と本人テンプレート。曲・EQ編集・保存・再読込。11/12未確認|
|MIDI入りWindows配布|テスト済み|mido/RtMidi importとexe起動。物理ノブを動かす追試は残る|
|キー・ロック / 自動同期 / WAV録音|実装済み|MUSE土台に含む。長時間の品質・負荷検証が残る|
|Live編集内容の完全な読み戻し|開発中|現行は曲配置・セットリスト中心|
|編集タイムライン / 高精度自動ミックス|未完成|当初仕様全体の完了宣言はしない|

今回の修正・残件は [MUSE_HANDOVER_2026-12-01.md](MUSE_HANDOVER_2026-12-01.md)。
main統合はユーザー承認後。以下は以前の状態記録。

## 2026-11-25 以前の記録

2026-11-25: 受領コード30件をWindowsで再検証、回帰修正後42件通過。
WASAPI自動選択とAPI報告遅延22msを短時間確認。詳細 PHASE2_WINDOWS.md。
AUTO MIX接続、cache/nudge UI、MIDI配線は次回。main統合はユーザー承認後。

状態: 未着手 → 開発中 → 実装済み → テスト済み → 実機確認済み。不具合ありは併記。

|Phase|機能|状態|検証範囲|
|---|---|---|---|
|1|WAV/MP3/FLAC/AIFF decode、2 deck mixer|テスト済み|合成ファイル・DSP単体|
|1|波形、D&D、再生UI|実装済み|UI確認はTEST_CHECKLIST参照|
|1|簡易BPM|テスト済み|120 BPMクリック音。一般楽曲精度未検証|
|1|ミックス試聴|テスト済み|位置復元・中断・再実行|
|1|イベントJSON/JSONL・復旧変換|テスト済み|非破壊記録の基礎。完全再現は未着手|
|1|Windows build|テスト済み|exe起動と実出力ストリームをWindows11で検証|
|1|GitHub Actions CI|実装済み|各runの成功状態・artifactはActionsで確認|
|2|ビートグリッド・小節頭・同期・タイムストレッチ|開発中|グリッド/オフセット推定/Quantize/SYNC(レート再生)はテスト済み。音程維持タイムストレッチと小節頭の実曲精度は未着手|
|2|EQ/GAIN/FILTER/Hot Cue/Cue/Loop/Quantize|テスト済み|合成信号・DSP単体。UI配線済み、実機聴感は未確認|
|2|ライブラリ/タグ/SQLite/reKordbox XML|開発中|SQLiteライブラリ/プレイリスト/rekordbox XML読込はテスト済み。UI未配線|
|2|APC40初代/MKII/DDJ-RB/MIDI Learn/LED|開発中|マッピング/Learn/LEDのロジックはテスト済み。MIDI入出力配線と実機は未確認|
|2|ヘッドホン別出力|未着手|独立バスが必要|
|3|構造・エネルギー・キー・ボーカル解析|未着手|確信度と手動修正必須|
|3|8種ミックス/フレーズ配置/連続試聴|未着手|対象ジャンルで主観評価|
|4|同時WAV録音・操作再現・タイムライン|未着手|90分録音とクラッシュ復旧試験|
|4|Undo/Redo・automation・warp・project save|未着手|元音源参照方式|
|5|Live10 ALS/track stems/MIDI export|未着手|実際のALSテンプレートが必要|
|5|Live11/12 compatibility|未着手|対応宣言不可|

最優先: 実曲・長時間再生の計測 → 平滑化/音声基盤改善 → ビートグリッド/同期 → EQ/MIDI。

Phase 2 (2026-11-24, muse/phase2-development): 平滑化+ソフトリミッター、EQ/GAIN/FILTER、
Cue/HotCue/Loop/Quantize/SYNC、ビートグリッド+キー推定+解析キャッシュ、自動ミックス計画、
MIDIマッピング基盤を実装し自動テスト30件通過。詳細は PHASE2_NOTES.md。
