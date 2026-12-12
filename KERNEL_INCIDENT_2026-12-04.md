# 使用・配布保留 — 起動時のWindowsカーネル障害

12/12追記: 保存済み証拠の再確認と未特定事項は本書末尾。
[実機確認計画（未承認・未実行）](HARDWARE_VALIDATION_PLAN_2026-12-12.md) と
[MUSEへの調査依頼](MUSE_INVESTIGATION_REQUEST_2026-12-12.md) を作成した。使用停止は解除していない。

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

## 2026-12-12 — 証拠の対応と次に絞る経路

保存済みの解析ログ・イベントJSONと、障害前の配布記録を読み直した。
今回はDbgEngの再実行、新しいダンプ取得、実機/バックエンド初期化を行っていない。
既存小型ダンプの不足メモリとUSB要求型未解決は変わらず、原因は**未特定**。

### 配布物と障害プロセスの同一性

読み取りでSHA-256を再計算し、保存時の記録と一致を確認した。

|保存物|bytes|SHA-256|
|---|---:|---|
|120426-22453-01.dmp|5325604|`2b44319b07974d1cd9f10970ded031dbc1e3a8b95824f96fcc0e56e39f3c00f0`|
|MixAble.exe.disabled|11001166|`509b788ed37fbc669f37b68c9548920c622aeb17dfec84ea79a571517f44888d`|
|12/03のZIP.disabled|90592059|`28019b1214412913166a1c233f1e76479df0e3fc2bef5002f29b0fd2a8793749`|

12/03の配布時引き継ぎはソース `82c83003b82a5e30fff0c22c4cb62bd2abbecf8c` と上記exe/ZIPの
ハッシュを記載している。これは保存物が当時案内したものに一致する証拠であり、
**停止したプロセスの完全パス/イメージハッシュとの照合ではない**。
今回読み直したWERイベントとダンプ解析ログには、その照合を確定する情報がない。
配布記録、実際に起動したショートカット/パス、実行イメージを混同しない。
旧ZIP内の起動案内は失効済みであり、復元・実行しない。

### 仮説と証拠の限界

|調査候補|支持する観測|未確定／次に必要な証拠|
|---|---|---|
|起動時の音声初期化/列挙/open/startを契機としたUSB要求|障害前ソースはsounddevice importでPortAudio初期化、通常起動で自動接続。停止はUSB転送完了経路|障害時のどのAPIまで到達したか不明。新しいdevice-lifecycle記録は当時存在しない。実行イメージの対応、残存する起動ログが必要|
|失敗/終了時のキャンセルや解放の競合|停止スタックはWDF要求のキャンセル管理リストを操作する箇所|アプリがstop/close中だった証拠はない。検出箇所だけで二重closeを断定しない。該当要求/機器/所有者と時系列が必要|
|DDJドライバーまたは別USB機器の要求経路|DDJドライバーはロード済み。USBXHCIのDPCスタックが存在|DDJのフレームは当該スタックに直接ない。対象エンドポイント未特定。ロード済みだけでは候補を一つに絞れない|
|雑音/処理時間超過と同じ原因|先行試験で音声期限超過あり|CPU期限超過とカーネルのリスト破損をつなぐ証拠なし。別の問題として追跡する|

保存済みログでは`dq`対象の一部が読めず、`USBXHCI!_ISOCH_STAGE`も未解決。
同じ小型ダンプにないメモリは、解析コマンドを繰り返しても復元できない。
追加の保存済みWER資料が残っているかの確認や、別環境/ベンダーでの調査を次候補とする。
アクセス権変更・生ダンプ送信・新しい障害の誘発は今回の作業に含めない。

### 現コードの接続・終了監査（障害後の対策と区別）

- `_open_stream`はopen→startを記録し、start失敗時は`_release_stream`へ進む。
  paired出力の部分失敗時は取得済みstreamも解放する。自動再試行はない。
- `_release_stream`は世代を更新してstop/closeを各1回試す。例外時はハンドルを保持し再接続を禁止。
  これはPython側の保護で、ドライバー内部の要求解放が正しいことを証明しない。
- `DeviceJournal.run`の完了記録が書けない場合、取得済みresourceのcleanupは直接呼ぶ。
  この救済closeには独立したbegin/complete記録がない。記録不能時の救済方針と観測可能性の
  残件として扱う。この処理は障害後の追加であり、12/04の原因候補に逆算して含めない。
- `closeEvent`はMIDI終了、解析poolの`shutdown(wait=True)`、音声終了の順。
  pool待ちやネイティブstop/closeにはこの層のタイムアウトがない。終了遅延の確認項目とし、
  タイムアウトで別のcloseを並行実行する対処はしない。
- 退役callbackの無音化は、既に実行中のネイティブUSB要求を取り消す機構ではない。
  現在のCIで機器importを禁止していることも、実機安全性の証明ではない。

現時点の結論: 特定のドライバー/コードを原因とした修正には至っていない。
次の実機実行は具体的な環境・版・段階を確定した計画へのユーザー承認後。
[段階・中止条件・必要な測定](HARDWARE_VALIDATION_PLAN_2026-12-12.md) を参照する。
