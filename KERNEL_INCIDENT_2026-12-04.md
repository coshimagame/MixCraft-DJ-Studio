# 使用・配布保留 — 起動時のWindowsカーネル障害

**このブランチの試験版を起動しないこと。実機再現テストと配布を保留する。**
2026-12-04、ユーザーからMixAble起動時のカーネルエラーと再起動の報告。
前日の試験版案内を撤回し、音質P0より先にシステム停止を調査する。
自動テスト555件・CI・短時間ASIO検証の成功では、この問題を防げなかった。

12/05追記: [起動と機器接続の分離](STARTUP_ISOLATION_2026-12-05.md) をソースへ実装。
機器に触れない検証を進めているが、使用・配布停止の解除ではない。

## 読み取りで確認した事実

- Systemイベント1001（12/04 09:31:53）: BugCheck **0x139**、第一引数 **3**。
- Applicationイベント1001（09:33:58）: BlueScreenの障害バケット
  `0x139_3_CORRUPT_LIST_ENTRY_USBXHCI!Isoch_Stage_CompleteTD`。
- Systemイベント41/6008: 正常終了しない再起動。volmgr 162: ダンプ生成成功。
- イベントが指定する小型ダンプ: `120426-22453-01.dmp`。
  最初はWindows ACLで読めなかったが、ユーザーの明示許可後、管理者操作でこの1個だけを
  ローカル作業フォルダーへコピーした。2026-12-04 12:44:53 JSTに保存完了。
  WERのReportArchive本体は取得していない。
- 以前の大きいMEMORY.DMPは2024年のもので、今回の原因分析には使わない。
- ユーザーの音声診断JSONは12/02のまま。今回の起動完了記録と取り違えない。

0x139 / 引数3はLIST_ENTRYの不整合を示す。
[Microsoftの停止コード説明](https://learn.microsoft.com/en-us/windows-hardware/drivers/debugger/bug-check-0x139--kernel-security-check-failure)。
USBXHCIはWindowsのUSBホストコントローラードライバー。
[MicrosoftのUSB構成説明](https://learn.microsoft.com/en-us/windows-hardware/drivers/usbcon/usb-3-0-driver-stack-architecture)。
今回のバケットはUSB等時転送の完了処理が調査対象である手掛かりだが、
検出場所と不整合を作った場所は同じとは限らない。
**DDJ-RB、ASIO、USB機器、USBXHCI、Windowsのいずれかを根本原因と断定しない。**

## 小型ダンプのローカル解析結果（12/04追加）

- コピーサイズ: 5,325,604 bytes。SHA-256:
  `2B44319B07974D1CD9F10970DED031DBC1E3A8B95824F96FCC0E56E39F3C00F0`。
- ダンプ内の停止時刻は **2026-12-04 09:29:57.638 JST**。
  上記09:31以降は再起動後のイベント記録時刻であり、停止時刻そのものではない。
- Windows同梱DbgEng 10.0.26100.1で保存済みダンプだけを開いた。
  Microsoft公開サーバーから、ローカルPEの識別子に対応するnt/USBXHCI/Wdf01000の
  PDBを作業フォルダーへ取得。DbgEngで3モジュールのシンボル読込を確認した。
  ダンプ・メモリ内容を外部へ送信していない。デバッガーのライブ接続もしていない。
- `.bugcheck` は **0x139 / 引数3**、例外レコードは **0xc0000409 /
  FAST_FAIL_CORRUPT_LIST_ENTRY**。一般的な「stack buffer overrun」という表示だけから
  音声配列のオーバーランと読み替えない。
- シンボル付きスタックは次の経路を示す（呼び出し側から検出側の順、アドレス省略）。

```text
USBXHCI!Interrupter_WdfEvtInterruptDpc
  → USBXHCI!Isoch_ProcessTransferEventWithED1
  → USBXHCI!Isoch_Stage_CompleteTD
  → Wdf01000!imp_WdfRequestUnmarkCancelable
  → FxIrpQueue / RemoveEntryList
  → FatalListEntryError / RtlFailFast
  → nt!KeBugCheckEx
```

USB等時転送の完了時に、KMDFの要求キャンセル管理リストから要素を取り除く処理で
不整合が検出された。これは **検出箇所の確認** であり、破損を起こした主体の確定ではない。
[WdfRequestUnmarkCancelableの仕様](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/wdfrequest/nf-wdfrequest-wdfrequestunmarkcancelable)。

| モジュール | 確認できたファイルバージョン | 観測 |
| --- | --- | --- |
| nt / USBXHCI | 10.0.26100.9711 | 停止スタック上 |
| Wdf01000 | 1.35.26100.9549 | 不整合の検出箇所 |
| DDJ-RBAudio64 | 1.300.0.0 | ロード済み。上記DPCスタックに直接のフレームなし |

バージョンはダンプのモジュール情報に対応するローカルイメージのリソースから確認した。
Microsoftの再現可能ビルドのTimestamp欄は日付ではなくハッシュなので、古い日付に見えても
ドライバーが古いという判断材料にはしない。

停止時のEPROCESS名は `MixAble.exe`。ユーザー報告と整合する観測だが、今回のスタックは
DPCである。DPCは任意の実行文脈で動くため、プロセス名だけで当該USB要求の発行元や
根本原因を確定しない。[MicrosoftのDPC説明](https://learn.microsoft.com/en-us/windows-hardware/drivers/kernel/introduction-to-dpcs)。

### 解析の限界

- 小型ダンプにはすべてのカーネルメモリが含まれない。リスト調査で参照したメモリの一部は
  読み取れず、USB側の要求型も公開PDBからは解決できなかった。
- どのUSB機器/エンドポイントの要求か、リストを壊したコード、二重完了や競合の有無は未確定。
- DbgEngはdump extension dataの読み取り警告を出した。基本ヘッダー、例外、スタック、
  モジュールは読めたが、デバッガー拡張DLL未導入のため `!analyze -v` は実行していない。
- 起動のどの段階で音声/MIDIのどのAPIを呼んでいたかは、この資料だけでは特定できない。
  以前のPCM雑音と今回のカーネル停止が同じ根本原因かも未確認。

## 封じ込め

- 前にユーザーへ案内したローカルのexeとZIPを、削除せず `.disabled` に改名。
- PR #13のタイトル・本文を使用中止表示へ変更。Draftを維持、mainへ統合しない。
- 既存Actions成果物は残っている。**起動・再配布しないこと。**
- 障害発生後、このPCではMixAble、ASIO/MIDI、デバイス列挙、再生、pytest、exe smokeを実行していない。
  12/05のローカル検証はアプリをimportしない標準ライブラリの検証だけ。
  GUIを含むテストは実バックエンドを禁止したGitHub Windowsランナーで実施する。
- ドライバー更新/削除、USB再接続による試験、Driver Verifier、OS設定変更はしていない。
- UACはユーザーが許可したダンプ1個のコピーだけに使用。ACL/所有権/実行ポリシーは変更していない。
- 生のイベント記録はローカル作業フォルダー `outputs/kernel-incident-20261204` に保存。
  ダンプ・個人音源・メモリアドレス等を公開リポジトリへアップロードしない。

## 障害発生時のソースの静的確認（修正前）

`app.py` はモジュール読み込み時にASIO DLLを有効化して `sounddevice` をimportする。
導入済み `sounddevice.py` はimport末尾で `_initialize()` → `Pa_Initialize()` を実行する。
Window構築時に出力デバイスを列挙し、通常起動は `start_audio()` を自動実行。
MIDIもtimerから自動探索・接続し、音声接続の自動再試行がある。
したがって `Window(audio=False)` だけでは「ドライバーに一切触れない起動」にならない。
`--smoke-test` や既存pytestも安全な静的検査とは呼べない。

12/05にGUI起動と音声/MIDIバックエンドのimport・初期化・列挙・接続を分離し、
自動再接続/多段試行を止める変更を実装した。詳細は上記引き継ぎを参照。
実機検証はしていない。起動安全性が確認できるまで新しいexeを案内しない。

## 次の修正・検証条件（MUSEへ）

1. GUI起動時のsounddevice/PortAudioおよびMIDIバックエンドのimport・初期化・列挙・接続を
   明示的な接続操作まで遅延させる。単に `audio=False` にする修正では足りない。
2. 失敗時に他API/デバイスを連続で開く処理、タイマーの自動再接続、破棄中の再接続を監査し、
   起動直後に繰り返さない状態遷移とする。開閉の開始・完了を先に永続記録する。
3. 未接続時の起動・設定・終了でバックエンドに触れないことを、ハードウェア呼び出しを拒否する
   スタブと隔離環境で検証する。既存音声機能の削除で解決扱いにしない。
4. これらは起動時の接触経路を減らすための修正条件であり、カーネル障害の根本修正の証明ではない。
   音声接続の実機検証は別の試験環境・具体的な手順を用意するまで保留する。
5. 再開時には、原音経路の音質P0とMASTER/CUE、既存DJ操作の保存・Live出力を再検証する。
   現段階では新しいexe/ダウンロードを試すようユーザーに案内しない。

この停止コードのみからウイルス感染・PC故障・データ無傷のいずれも断定しない。
ユーザーはWindowsへ戻ったと報告済み。再起動を再現させる依頼はしない。

公開資料には上記の要約だけを保存する。生ダンプ、解析ログ、PE/PDBはローカルに保持する。
[Microsoft公開シンボル](https://learn.microsoft.com/en-us/windows-hardware/drivers/debugger/microsoft-public-symbols)。
