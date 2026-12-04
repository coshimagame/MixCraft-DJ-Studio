# 使用・配布保留 — 起動時のWindowsカーネル障害

**このブランチの試験版を起動しないこと。実機再現テストと配布を保留する。**
2026-12-04、ユーザーからMixAble起動時のカーネルエラーと再起動の報告。
前日の試験版案内を撤回し、音質P0より先にシステム停止を調査する。
自動テスト555件・CI・短時間ASIO検証の成功では、この問題を防げなかった。

## 読み取りで確認した事実

- Systemイベント1001（12/04 09:31:53）: BugCheck **0x139**、第一引数 **3**。
- Applicationイベント1001（09:33:58）: BlueScreenの障害バケット
  `0x139_3_CORRUPT_LIST_ENTRY_USBXHCI!Isoch_Stage_CompleteTD`。
- Systemイベント41/6008: 正常終了しない再起動。volmgr 162: ダンプ生成成功。
- イベントが指定する小型ダンプ: `120426-22453-01.dmp`。
  ダンプとWERのReportArchive本体はWindows ACLにより読み取れず、解析はまだしていない。
- 以前の大きいMEMORY.DMPは2024年のもので、今回の原因分析には使わない。
- ユーザーの音声診断JSONは12/02のまま。今回の起動完了記録と取り違えない。

0x139 / 引数3はLIST_ENTRYの不整合を示す。
[Microsoftの停止コード説明](https://learn.microsoft.com/en-us/windows-hardware/drivers/debugger/bug-check-0x139--kernel-security-check-failure)。
USBXHCIはWindowsのUSBホストコントローラードライバー。
[MicrosoftのUSB構成説明](https://learn.microsoft.com/en-us/windows-hardware/drivers/usbcon/usb-3-0-driver-stack-architecture)。
今回のバケットはUSB等時転送の完了処理が調査対象である手掛かりだが、
検出場所と不整合を作った場所は同じとは限らない。
**DDJ-RB、ASIO、USB機器、USBXHCI、Windowsのいずれかを根本原因と断定しない。**

## 封じ込め

- 前にユーザーへ案内したローカルのexeとZIPを、削除せず `.disabled` に改名。
- PR #13のタイトル・本文を使用中止表示へ変更。Draftを維持、mainへ統合しない。
- 既存Actions成果物は残っている。**起動・再配布しないこと。**
- 障害発生後はMixAble、ASIO/MIDI、デバイス列挙、再生、pytest、exe smokeを実行していない。
- ドライバー更新/削除、USB再接続による試験、Driver Verifier、UAC、OS設定変更はしていない。
- 生のイベント記録はローカル作業フォルダー `outputs/kernel-incident-20261204` に保存。
  ダンプ・個人音源・メモリアドレス等を公開リポジトリへアップロードしない。

## ソースの静的確認

`app.py` はモジュール読み込み時にASIO DLLを有効化して `sounddevice` をimportする。
導入済み `sounddevice.py` はimport末尾で `_initialize()` → `Pa_Initialize()` を実行する。
Window構築時に出力デバイスを列挙し、通常起動は `start_audio()` を自動実行。
MIDIもtimerから自動探索・接続し、音声接続の自動再試行がある。
したがって `Window(audio=False)` だけでは「ドライバーに一切触れない起動」にならない。
`--smoke-test` や既存pytestも安全な静的検査とは呼べない。

次の実装では、GUI起動と音声/MIDIバックエンドのimport・初期化・列挙・接続を分離し、
障害後の自動再接続/多段試行を止める設計を検討する。
ただしこれはまだ実装・実機検証していない。起動安全性が確認できるまで新しいexeを案内しない。

## 次に必要な証拠

小型ダンプのローカル解析で、例外スタック、モジュール/ドライバーバージョン、USB要求の文脈を確認する。
現時点ではWindows側のアクセス権が必要で、一般のsandbox追加権限では読めない。
ACL変更/所有権取得で迂回しない。必要なら、ユーザーに具体的な対象を説明して
管理者による対象ダンプ1個のコピーだけを依頼する。再起動を再現させる依頼はしない。

この停止コードのみからウイルス感染・PC故障・データ無傷のいずれも断定しない。
まずユーザーのWindowsが通常操作に戻っているかを確認する。
