# MixAble DJ Studio

> **2026-12-04 使用・配布保留:** 試験版起動時のWindowsカーネル障害（0x139）を確認。
> 以下の起動手順・過去のテスト成功を根拠に再実行しないでください。
> [障害記録とMUSE引き継ぎ](KERNEL_INCIDENT_2026-12-04.md)。原因未特定、再現テスト停止中。
> 12/05: [起動と機器接続を分離するソース修正](STARTUP_ISOLATION_2026-12-05.md) を追加。試遊版の再開ではありません。
> 12/06: CI内の検証用exeでも機器に接続せず起動・終了することを確認。[検証範囲と未解決事項](TEST_CHECKLIST.md)。配布exeは提供せず、使用停止を継続します。
> 12/07: [測定に基づく音声CPU負荷と切断処理の改善](DSP_PERFORMANCE_2026-12-07.md)。カーネル障害・実機再生品質の解決確認ではありません。
> 12/08: [出力変換のCPU・一時メモリを削減](OUTPUT_SRC_2026-12-08.md)。648件の回帰と検証用exeのCI確認成功。実機再開・配布は引き続き保留です。

> 2026-11-26 に **MixCraft** から **MixAble** へ改名しました。旧名 MixCraft で書かれた
> 文書・記録も、同じ製品を指します。

Mw-fActory — オフラインで動作するWindows向け2デッキDJ試遊版 v0.2.0-trial (Phase 2)。

## 2026-12-03 P0 音声雑音の修正候補

**P0は調査・修正中です。本番DJ用途の完成版ではありません。**
速度変更なしでもKEY LOCKが原音を崩す欠陥、SRCの余計な周波数成分、
Cue FIFOの欠落を修正し、原音試聴と音声診断を追加しました。
通常ASIOと2デッキのテンポ変更には処理時間超過が残ります。
測定結果・原音試聴手順・MUSE引き継ぎは [P0_AUDIO_2026-12-03.md](P0_AUDIO_2026-12-03.md)。
以前の「status=0」の記録は音質保証ではありません。

## 2026-12-02 修復試遊版

作業ブランチは `codex/audio-live-repair-20261130`、土台は
`muse/rekordbox-style-2`。mainには未統合です。
[PR #12](https://github.com/coshimagame/MixCraft-DJ-Studio/pull/12) と
[MUSE引き継ぎ](MUSE_HANDOVER_2026-12-01.md) に今回の変更をまとめています。

EQ HIGH/MID/LOW、GAIN、LP/HP FILTER、Cue Set/Cue、Hot1 Set/Hot1、Loop In/Out/Exit、
Quantize、SYNC、キー/Camelot推定を追加。EQ/FILTER中央が中立です。
セットBPM、オートシンク、キー・ロック、セットリスト、MIDI制御、WAV録音、
操作記録からのLive用ALS出力が実装されています。長時間運用と実機聴感は確認中です。
Quantizeは推定ビートへ位置を吸着します。小節頭の自動認識ではありません。
自動出力はASIOを優先します。DDJ-RB ASIO 44.1kHz/4chの実ストリームと、
Master 1/2・Cue 3/4の独立信号を確認しました。耳での確認と物理遅延は未測定です。
Live 10.1.43で波形、EQオートメーション編集、保存・再読込、メーターを確認。
互換性の範囲は [ABLETON_COMPATIBILITY.md](ABLETON_COMPATIBILITY.md) を参照してください。

## 起動

Windows ZIPをすべて展開し、`MixAble.exe` を実行してください。
`_internal` フォルダーはexeと同じ場所に必要です。Pythonや有料APIは不要です。
`demo` のオリジナル合成WAV、または自分の音声ファイルを各デッキにドロップします。
Playで再生し、チャンネル音量・MASTER・A/Bクロスフェーダーでミックスします。
波形をクリックすると再生位置を変更できます。Resetで停止して先頭へ戻ります。
ミックス試聴はAの末尾とBの先頭を8/16/32/64秒で等電力クロスフェードし、終了時に元の再生状態へ戻ります。
出力を変更する場合はAUDIO OUTPUTで選択してApplyを押してください。

DDJ-RB使用時は、Live/rekordboxなど同じASIOを使用するアプリを閉じ、
出力に `DDJ-RB ASIO` を選んで適用します。次曲側の「モニター」をONにすると、
チャンネルフェーダーを閉じてもCue 3/4へ出します。ヘッドホンはDDJ-RBに接続し、
本体のHEADPHONES LEVELも調整してください。PCスピーカーのステレオ出力では独立Cueを出せません。

Liveへの引き継ぎは、曲を実際に再生して操作した後で「Live用に書き出し」を使います。
Live 10で保存した2つ以上のAudioTrackを含むテンプレートが必要です。
GAINはUtility、EQはEQ Three、FILTERはAuto Filterを使います。
出力したALSと同名の `-events.json` を一緒に保管してください。
LiveではArrangement（Tabで切替）に演奏と操作カーブ、Sessionに再演奏用の曲が入ります。
チャンネル音量にクロスフェードを合成するため、Live側のA/B割当は解除されます。

## 実装済み

- WAV / MP3 / FLAC / AIFF読込、2デッキ再生、一時停止、シーク
- バックグラウンド読込・簡易BPM推定、全体振幅波形
- 各チャンネル音量、マスター、等電力クロスフェーダー、出力デバイス選択
- ミックス部分試聴、操作JSON書き出し、操作JSONLの自動保存
- EQ/GAIN/FILTER、キー・ロック、セットBPM、WAV録音、MIDI入出力
- DDJ-RB ASIOでMaster/Cueを4chへ分離、フェーダー前のヘッドホン試聴
- Live 10テンプレートへの曲配置・Warp・ノブ/音量/テンポのオートメーション出力
- 日本語・英語併記のダークUI

## 制限

開発中の試遊版です。Ableton相当の編集タイムライン、精密な構造解析に基づく全自動ミックス、
Liveで編集した全オートメーションの読み戻しは未完成です。
Live 11/12、他テンプレート、MixAbleとLiveのレンダー音声一致は未検証です。
過去ログに記録されなかった操作は復元できません。
BPMは60〜200の探索範囲から推定し、90未満はダンス音楽向けに倍テンポとして表示します。誤推定があります。
1曲30分までを全量RAMに展開します。90分セットの運用検証は未実施です。
48kHz / 512フレーム処理ですが、実際の出力遅延はOS・デバイスに依存します。
Pythonコールバックはハードリアルタイムを保証しません。
0.90からソフトニーで出力を制限します。これは先読みリミッターではなく、強い入力は歪みます。
音量/EQ/FILTERは5msで平滑化します。再生開始、Cue、seek、任意Loop境界のクリック除去は未対応です。

操作ログは `%LOCALAPPDATA%/MixCraftDJStudio/sessions/*.jsonl` に保存します。
40ms周期でflushします。異常終了直前や停電時の完全保存は保証しません。
保存ログには音声ファイルの絶対パスが含まれます。共有前に確認してください。
復旧変換は `python recover.py session.jsonl recovered.json`。
復旧JSONは `perf_als.py` からLive用の配置・操作へ変換できます。完全再現の範囲は互換性文書を参照。
元の音声ファイルは読み取りのみです。アプリ実行中のネットワーク通信はありません。

## 開発

Python 3.12 x64。詳細は [BUILD_GUIDE.md](BUILD_GUIDE.md)。
状態一覧は [ROADMAP.md](ROADMAP.md)、検証は [TEST_CHECKLIST.md](TEST_CHECKLIST.md)。
[GitHub Actions](https://github.com/coshimagame/MixCraft-DJ-Studio/actions) の成功した
Windows trial実行から `MixAble-Windows-x64` artifactを取得できます（GitHubログインが必要）。

商用リリース、署名、インストーラーは未完成です。ライセンスは [LICENSES.md](LICENSES.md)。
