# Test checklist

## 2026-12-12 — 保存済み証拠・操作経路の確認

- [x] 保存済みダンプ/隔離exe/ZIPを読み取り、記録済みSHA-256と一致。実行なし
- [x] 実ソースからPLAY lambdaとMIDI translatorを抽出し、標準ライブラリのスタブで確認
- [x] エンジン適用前のPLAY2回がTrue/Trueとなる条件、CUE note-offの破棄、CC33/34の同一jog変換
- [x] QTimerの40ms指定、GUI末尾のMIDI処理、適用時イベント時刻、直近2048callbackのp99を静的確認
- [x] [実機計画・中止条件・音質/操作性の判定案](HARDWARE_VALIDATION_PLAN_2026-12-12.md) を作成
- [ ] 0x139の根本原因、障害プロセスと保存exeのハッシュによる同一性
- [ ] 計画のユーザー承認・実行環境確定・物理MASTER/CUE・実曲音質・実測入力遅延・長時間運転

今回の製品コード・既存テストの変更はなし。全体テスト/GUI/実機は再実行していない。
直近の全体検証は以下の12/08 CI。ローカル証跡は作業ルートの
`outputs/investigation-20261212/source-evidence.py` / `source-evidence.json`。
このスタブ確認は実機品質の証明ではなく、見つけた操作性の課題を修復済みにしない。

## 2026-12-08 — 出力SRCのCPU・一時メモリ改善

**使用・配布停止を継続。実機再生とカーネル障害の合格判定ではない。**

- [x] `d3fe31f2d38599af1030474cd8e70f2ed2f5ccb4`: Windows 648 passed / 1 skipped / 既存Qt警告3件
- [x] 起動分離の標準ライブラリ検証19件、検証用exeのCI起動・終了成功
- [x] 旧SRCとの比較51件: 4種類のレート変換、2/4ch、6種の信号、変則ブロック、147位相
- [x] PCM差3e-7以内、係数・遅延・位相・履歴・入力サンプル数・呼出時刻情報の一致
- [x] 2デッキのMASTER/CUE、録音用PCM、フェーダー/ノブのイベント内容・時刻を維持
- [x] 同一CIの比較で256frames/4chのSRC平均時間61%減、512frames/4chは72%減
- [x] 512frames/4chの一時割り当てピーク1,411,651→137,568 bytes（ネイティブメモリ全体ではない）
- [x] 機器import試行0・ロード済み0・音声ストリームなし。成果物はJSON/PNGのみ
- [ ] 実機ASIO、GUI/GIL競合、録音/解析同時負荷、長時間演奏、実曲聴感、物理MASTER/CUE
- [ ] カーネル障害の根本原因と再開条件

[Windows CI](https://github.com/coshimagame/MixCraft-DJ-Studio/actions/runs/47946340932)。
前回からのhidden import警告3件は残る（pycparser.lextab / pycparser.yacctab / scipy.special._cdflib）。
skipは既存の個人ファイル依存テスト。計測条件・数値・限界は [OUTPUT_SRC_2026-12-08.md](OUTPUT_SRC_2026-12-08.md)。
このPCではアプリ・DSP・音声/MIDIの実行をせず、静的なソース確認とCI結果JSONの読取だけを行った。

## 2026-12-07 — 音声CPU負荷・切断後の処理

**使用・配布停止を継続。カーネル障害と実機品質の合格判定ではない。**

- [x] 最終コード `002c1e63dc2964679dc25e0e47e8faa74d981059`: Windows 597 passed / 1 skipped / 既存Qt警告3件
- [x] 標準ライブラリだけの起動分離検証19件成功
- [x] 変更前の固定参照に対するDSP回帰29件（PCM、サンプル順、固定容量、左右分離、操作内容・時刻）
- [x] 大音量→微小音での累積和精度低下を検出・修正し、同じ許容差で合格
- [x] 切断後の世代違い・終了中・終了失敗の呼び出しは無音化し、エンジンへ入らない
- [x] 計算途中での世代変更、終了失敗後のGUI処理抑止、正常終了の操作保存順序・二重終了
- [x] 同一Windows CIで変更前後のCPUを比較。2デッキ・テンポ変更・ノブ操作時の平均時間31%減
- [x] 最終コードの検証用exeもCIで起動・終了。実機import試行0・ロード済み0・音声ストリームなし
- [ ] 実ASIO・物理MASTER/CUE・実曲の聴感・録音/GUI/解析同時負荷・長時間演奏
- [ ] カーネル障害の根本原因と再開条件の確定

[最終Windows CI](https://github.com/coshimagame/MixCraft-DJ-Studio/actions/runs/47814529897)。
成果物はCPUのJSON、画面PNG、パッケージ確認JSONのみ。exeの取得・配布・ローカル起動なし。
パッケージ検証の [JSON/PNG](https://github.com/coshimagame/MixCraft-DJ-Studio/actions/runs/47814529897/artifacts/16056833269)。
前回からのhidden import警告3件は残る（pycparser.lextab / pycparser.yacctab / scipy.special._cdflib）。
skipは既存の個人ファイル依存テスト。速度比較の条件・限界とMUSE向け残件は
[DSP_PERFORMANCE_2026-12-07.md](DSP_PERFORMANCE_2026-12-07.md)。

## 2026-12-06 — 検証用exeの起動から終了までをCIで確認

**使用・配布停止を継続。実機再生・ASIO・カーネル障害の解消確認ではない。**

- [x] 標準ライブラリだけの隔離検証19件成功（このPCとGitHub Windows）
- [x] GitHub Windows: 562 passed / 1 skipped / Qt非推奨警告3件
- [x] ビルド前のMIDI依存確認はimportせず、インストール記録とファイルを検査
- [x] CI内で検証用exeを生成し、起動前ガード付きで起動・描画・終了（終了コード0）
- [x] 終了後のJSON: ガード有効、機器モジュールのimport試行0、ロード済み0
- [x] `stream_active=false`、デバイス一覧を初期化せず、音声コールバック0
- [x] 合成2曲の内部描画102,912 frames、両デッキ位置が進行、peak 0.05556
- [x] 成果物はJSON1個・PNG1枚のみ。exeをアップロードせず、このPCへも取得していない
- [ ] ASIO SDK/DLL込みの実際の配布構成、手動接続、実聴、長時間演奏
- [ ] カーネル障害の根本原因、音質P0、物理MASTER/CUEの再確認

確認コミット: `7de2b436ca5699e5020cf1c97867e25a23df2008`。
[Windows CI結果](https://github.com/coshimagame/MixCraft-DJ-Studio/actions/runs/47581023468)。
[検証記録・画面画像](https://github.com/coshimagame/MixCraft-DJ-Studio/actions/runs/47581023468/artifacts/15958353012)
のZIP SHA-256: `4f3706f5759602e9e80c25ef688e39c76523c8eb806e2a054bbe502bb90a524e`。
JSONの確認値とPNGをローカルで読み取った。画像はCIの800×800表示範囲であり、全画面のレイアウト確認ではない。
音声コールバック0のため、underflow/statusの0を再生品質の証拠として扱わない。

ビルドには `pycparser.lextab` / `pycparser.yacctab` / `scipy.special._cdflib` の
hidden import警告が残る。検証用exeの今回の経路は通るが、配布依存全体の合格とはしない。
skip 1件は既存の個人ファイル依存テスト。実機用データや音声は成果物に含めていない。

## 2026-12-05 — 起動分離を機器なしで検証

**使用・配布停止を継続。以下はカーネル障害の解消や実機安全性の確認ではない。**

- [x] 標準ライブラリだけの隔離検証14件成功（このPCとGitHub Windows）
- [x] GitHub Windows: 562 passed / 1 skipped / 既存Qt非推奨警告3件
- [x] テスト収集時からsounddevice/PortAudio・mido/RtMidiの実importを禁止
- [x] Window(audio=True)、待機、設定表示、診断保存、終了で未接続を維持
- [x] 失敗時に別デバイス・別形式を連続で開かず、MIDI接続でも音声を再接続しない
- [x] 検索失敗時のフォールバック禁止、部分接続の解放、stop失敗でもclose実施
- [x] 接続記録の保存失敗・ハンドル解放失敗時の保護と、古いMIDIコールバックの破棄
- [x] 既存のDSP・フェーダー/ノブの記録・ALS回帰をスタブ環境で維持
- [ ] 配布パッケージの起動分離・手動接続の実機検証（現在保留）
- [ ] 根本原因の特定、音質P0・長時間運用・物理MASTER/CUE確認

成功した実装・確認画像コミット: `9908b2f`。
[Windows CI結果](https://github.com/coshimagame/MixCraft-DJ-Studio/actions/runs/47473971254)。
確認画像は同runの `MixAble-isolated-ui-evidence`（PNG2枚、exeなし）。
このPCではアプリ・Qt・実機バックエンドを起動していない。
実装の範囲とMUSE向け注意事項は [起動分離](STARTUP_ISOLATION_2026-12-05.md)。

## 2026-12-04 — 実機試験停止

Windowsカーネル障害0x139を確認。以下は過去の試験履歴であり、起動の安全性を保証しない。
障害発生時の版はsounddevice importやWindow(audio=False)もバックエンド初期化/列挙を含むため、
ユーザーのPCでpytest/smoke/アプリを再実行しない。
[障害記録](KERNEL_INCIDENT_2026-12-04.md) を先に読む。

- [x] ユーザー許可による既存小型ダンプ1個のローカルコピー、サイズ/SHA-256記録
- [x] 保存済みダンプと一致する公開シンボルで、USBXHCI→WDF要求管理の停止箇所を確認
- [x] ドライバーのロードと原因の確定を区別し、DPC文脈・小型ダンプの不足を記録
- [ ] 原因となったUSB要求/機器、破損を起こした処理の特定
- [x] 音声/MIDIに触れない起動経路の実装・隔離環境での検証（12/05、実機確認は含まない）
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
