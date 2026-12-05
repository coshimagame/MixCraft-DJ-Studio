# Test checklist

## 2026-12-04 — 実機試験停止

Windowsカーネル障害0x139を確認。以下は過去の試験履歴であり、起動の安全性を保証しない。
sounddevice importやWindow(audio=False)もバックエンド初期化/列挙を含むため、
ユーザーのPCでpytest/smoke/アプリを再実行しない。
[障害記録](KERNEL_INCIDENT_2026-12-04.md) を先に読む。

- [x] ユーザー許可による既存小型ダンプ1個のローカルコピー、サイズ/SHA-256記録
- [x] 保存済みダンプと一致する公開シンボルで、USBXHCI→WDF要求管理の停止箇所を確認
- [x] ドライバーのロードと原因の確定を区別し、DPC文脈・小型ダンプの不足を記録
- [ ] 原因となったUSB要求/機器、破損を起こした処理の特定
- [ ] 音声/MIDIに触れない起動経路の実装・隔離環境での検証
- [ ] カーネル障害の根本修正・再開可否の判断（このPCでの再現試験はしない）

## 2026-12-03 — P0音響回帰
- [x] 全体555 passed / 1 skipped / 既存Qt警告3件
- [x] 原音一致、各音源形式、FFT折り返し、正弦波残差、DC、左右分離、変則ブロック
- [x] 実DDJ-RB ASIO / PC WASAPIの出力直前PCM取得と原音参照比較
- [x] 原音試聴の独立性、MIDI停止、Cue FIFO端数保持、画素分解能の維持
- [ ] 通常ASIOの時間超過を解消（短時間でも残る）
- [ ] 可変テンポ2デッキの負荷/品質、実聴、物理ループバック、2時間連続演奏

詳細・失敗条件も含む記録: [P0_AUDIO_2026-12-03.md](P0_AUDIO_2026-12-03.md)。

## 2026-12-02 — 音声 / Live修復
- [x] 最終全体525 passed / 1 skipped（Python 3.12.16、73.14秒、Qt非推奨警告3件）
- [x] 追加回帰: 古いテンプレートの再生位置・Loop/Punchを引き継がない
- [x] Live 10.1.43自身のEQオートメーション保存形式と比較
- [x] 実曲2曲 / イベント1623件からArrangement・Sessionを復旧
- [x] LiveでEQ点の表示・ドラッグ・Undo・別名保存・再読込・メーター追従
- [x] DDJ-RB ASIO 44.1kHz / 4ch / 275 callbacks / status警告0
- [x] 220HzをMaster 1/2、440HzをCue 3/4へ。Master=0でもCue信号保持
- [x] API報告遅延5.805ms（物理遅延の測定ではない）
- [x] Python 3.12版exeでDDJ-RB ASIO / MIDIバックエンド / 非ゼロ音声を確認
- [x] build.pyがMIDI依存を検査。CIにもmidi_available必須チェックを追加
- [ ] ヘッドホン実聴、物理ループバック、長時間演奏、他PCのドライバー
- [ ] Liveとの音声一致比較、全デバイス編集、Live 11/12

検証の制限と追試手順は MUSE_HANDOVER_2026-12-01.md を参照。
skip 1件は旧テストの個人ファイル参照先が存在しないため。本人データは上記Live実機確認で別途検証。

## Windows引き継ぎ — 2026-11-25
- [x] 受領ZIPそのままの30件がWindowsでも成功
- [x] 回帰テスト12件を追加し42件成功（Loop無音、rate連続性、EQ平滑化、HP追従等）
- [x] EQ/FILTER有効のQtスモークと画面PNG目視確認
- [x] WASAPI共有出力のソース版動作: API報告22ms、status警告0、短時間のみ
- [ ] 物理end-to-end latency、長時間負荷、実曲、MIDI機器、ALS
詳細と残る制限は PHASE2_WINDOWS.md。以下は以前の検証記録。

## Phase 2 — 2026-11-24 / Linux (このVM) / Python 3.12、合成信号のみ

- [x] 既存14件 + Phase 2新規16件 = 自動テスト30件通過 (pytest)
- [x] パラメータ平滑化: 急なミュートでもサンプル間ジャンプ < 0.05 (クリック防止)
- [x] ソフトリミッター: 大入力でも出力 ≤0.98、小信号は無変更、overload検出維持
- [x] EQ: 低域キルでDC信号が消える / 中立EQはビット透過 / フィルターLPで8kHz減衰
- [x] GAIN 2倍、Cue/HotCue、Loopラップ、Quantize吸着、SYNCレート算出
- [x] BeatGrid計算、キー推定とCamelot相性、解析キャッシュ往復
- [x] 自動ミックス計画のフレーズ整列と候補生成、MIDI Learn/LED/保存、ライブラリ/rekordbox XML
- [ ] スクリーンショット: このVMは libEGL が無く Qt オフスクリーン起動不可 (apt取得も停滞し中止)。Windows CI で要確認
- [ ] Windows exe ビルド / WASAPI実測 / 実機MIDI / 実曲精度 — すべて未確認 (PHASE2_NOTES 参照)

## Phase 1 — 2026-11-24 / Windows 11 build 26100 / Python 3.14.2 x64

- [x] DSP・デコード・破損末尾復旧の自動テスト14件通過
- [x] クロスフェーダーA/B端点と中央の出力値
- [x] pause/seek/EOF/再スタート
- [x] 出力clamp
- [x] preview終了/中断/繰返しで状態復元
- [x] 合成WAV/MP3/FLAC/AIFFのデコードと44.1→48kHz変換
- [x] 元ファイルSHA256不変
- [x] 120 BPMクリック推定、無音でBPM不明
- [x] 操作イベントのブロック時刻とJSON保存
- [x] 不正音声ファイルで例外
- [x] Qt画面起動、ファイル選択ダイアログ表示、ネイティブ画面PNG保存
- [x] ソース版の実音声デバイス出力: 両デッキ192000 frames進行、非ゼロ出力
- [x] ソース版MME報告レイテンシ192ms、status/clampカウンター3（低遅延合格ではない）
- [x] 最終exe起動・実出力ストリーム: 終了コード0、両デッキ192000 frames、peak 0.09065
- [x] 最終exeの波形・120/125 BPM・再生位置表示をPNGで目視確認
- [x] 最終exeもMME報告遅延192ms、status/clampカウンター3。聴感/物理ループバック未検証
- [ ] 実曲のBPM精度と主観的なミックス品質
- [ ] 90分連続再生、負荷時のdropout、end-to-end latency
- [ ] Windows 10 / 別PC / クリーン環境
- [ ] ASIO / 独立ヘッドホン / MIDI実機
- [ ] 停電・ディスク容量不足・音声デバイス抜去
- [ ] Ableton Live 10/11/12

テスト初回はsandboxのOS一時フォルダー権限で6件setup error。
作業フォルダーにbasetempを指定した再実行で12件すべて通過。
これはアプリのテスト失敗ではなくテスト環境の書込制約だった。
初回exeはPATH上の別ソフトのICU DLL混入でQtCore起動失敗。build.pyのPATH限定と
PySide6-Essentialsへの構成統一で修正し、最終exeの実出力テストに合格。
OS経由のドラッグ&ドロップ、ファイル選択確定、全ボタンの手操作は未確認。
