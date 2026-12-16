# MUSE引き継ぎ — MixAble 音声 / Live修復

## 12/16　C1は無音中の時間超過で中止・通常終了

[実機の集計と次回案](HARDWARE_VALIDATION_PLAN_2026-12-12.md)。76d181bで無音81.29秒分、
14,004回のうち65.764秒・80.764秒に時間超過。underflow 0。MASTER/CUEとも未再生。
アプリの正常終了を確認し再試行していない。0x139の原因は引き続き未特定。
Codexは接続中の履歴全展開・毎秒の全文再描画を手動にし、時刻を比較できるようにする。
かまはげたはカウンターの追従・詳細表示と保存の完全性・追加計測の負荷・次回B2の停止条件をレビュー。
マージ、実機再実行、通常利用、配布は保留。B2の提案に音出しは含めない。

## 12/16　A・B実施結果とC1の分担

- [Aの記録](https://github.com/coshimagame/MixCraft-DJ-Studio/pull/23#issuecomment-7727374716) と手元の終了JSONで、60秒未接続・画面応答・正常終了を確認。再実行不要。
- [Bの再測定](https://github.com/coshimagame/MixCraft-DJ-Studio/pull/24#issuecomment-7750317970) は 6728057、無音、DDJ-RB ASIO 44.1kHz/4ch、実測256、MIDIなし。保存時点で19,785回、114.85秒分、直近2,048回のp99 1.425 ms、累積最大4.713 ms、超過・underflow・例外・status 0。停止と解放の完了を別途照合。以前と診断画面の負荷が違うので主因の断定は保留。
- 前回の開始間隔は予定5.805 msに対して最大約19.94 ms。超過分14.14 msの時刻・回数は当時のJSONにはない。処理時間超過や実音の欠落とは別の観測。音質と0x139の原因は未特定。
- [C1の順序と中止条件](HARDWARE_VALIDATION_PLAN_2026-12-12.md) を確認。Codexは原音準備中の出力変更と終了時の記録、模擬4ch、CIを担当。かまはげたには準備中と再生中の停止・Esc、同レート別ストリーム、計測負荷、物理端子の確認方法のレビューを依頼。PCでの並行起動なし。本人の明示承認前に進めない。C2/PFLは別。使用・配布・マージ保留。

## 12/15 かまはげた・Codex 共同検証の引き継ぎ

**使用・配布保留。0x139の原因未特定。この節の作成時点では画面・音声・MIDI実行記録なし。A・Bの後続記録は上記。**
Codex は実装・Windows CIと証跡の突合、かまはげたは別条件での反証・レビュー、実機移行と統合の判断は本人。
[段階Aの順序と中止条件](HARDWARE_VALIDATION_PLAN_2026-12-12.md) を優先。以下は異なる版の測定で、1つの実機試験ではない。

- #17・#19：機器の自動接続・再試行を防ぎ、途中の失敗でもMASTER/CUEを逆順解放。機器情報と補助診断の同時障害を分けて表示。[#19 Windows CI](https://github.com/coshimagame/MixCraft-DJ-Studio/actions/runs/49482736643) は60秒・1281応答・最大78 ms、バックエンド読込試行なし。かまはげたの再検算41/41。#19統合後の頭は d9d4243。
- #18：等速以外のKEY LOCK開始直後の7サンプル欠落とTEMPO/SYNC切替の段差を修正。[検査基準](DSP_TRANSITIONS_2026-12-15.md)。ループ折返しや手動ジャンプの段差は別件。
- #20・[#21](https://github.com/coshimagame/MixCraft-DJ-Studio/pull/21)：逆相440 Hzで最大35.2 Hzの音程ずれ、音量比0.171〜0.547。左右差で探索する限定修正の[別CI](https://github.com/coshimagame/MixCraft-DJ-Studio/actions/runs/49483496389)では近い逆相含む12条件で誤差最大0.0111 Hz、音量比0.99997〜1.00002。実曲の連続雑音と同じ原因とは限らない。
- [#22 比較CI](https://github.com/coshimagame/MixCraft-DJ-Studio/actions/runs/49484085046)：左右別に正規化し探索幅を±1200にした候補は24条件中14条件しか目標に届かず、合成打音64個でピーク検出が1個不足・4個余分（現行は両方0）。一律採用を見送る。実環境のCPU負荷は未検証。
- #23：旧画面は無効な設定ダイアログが本体の閉じる操作も遮るおそれがあった。検査専用の中止ボタン・Esc・×を追加。旧版の了承を別の版に流用しない。次の段階は未接続の画面だけ。ASIO・物理MASTER/CUE・DDJ-RB操作・Live 10での実際の演奏と編集の照合は別途。

12/12の最新依頼: [MUSEへの調査・改善プロンプト](MUSE_INVESTIGATION_REQUEST_2026-12-12.md)。
[実機確認計画・音質とDDJ応答性の判定案](HARDWARE_VALIDATION_PLAN_2026-12-12.md) を追加。
保存済みダンプ/配布物のハッシュ一致を再確認。0x139の根本原因は未特定。
MIDIの40ms GUI処理、PLAY連打の条件、CUE release、ジョグ方式を静的確認した。
製品コード・既存テストは今回変更していない。実機実行は計画への明示承認後、配布停止とDraftを維持。

12/08の最新変更: [出力SRCのCPU・一時メモリ削減](OUTPUT_SRC_2026-12-08.md)。
`d3fe31f`: 648 passed / 1 skipped、起動分離19件、検証用exeのCI起動・終了成功。
256frames/4chの変換平均時間61%減。録音用PCM・操作イベントは保持。実機再開・配布は保留。

12/07の最新変更: [2デッキのCPU負荷・切断後の処理](DSP_PERFORMANCE_2026-12-07.md)。
同一CIでテンポ変更＋ノブ操作のCPU平均時間31%減。PCMと操作イベントは変更前と比較。
最終コード `002c1e6`: 597 passed / 1 skipped、起動分離19件、検証用exeのCI起動・終了成功。
使用・配布停止は継続。実機再開済みとは案内しないこと。

**12/04の最優先は [起動時カーネル障害・使用停止](KERNEL_INCIDENT_2026-12-04.md)。実機テストを再開しないこと。**
12/05の最新変更: [起動・機器接続の分離と次の検証条件](STARTUP_ISOLATION_2026-12-05.md)。
12/06: 同資料へ検証用パッケージの起動前ガードとビルド前確認の変更を追記。
現在の引き継ぎ先は `codex/p0-audio-noise-20261202` / [Draft PR #13](https://github.com/coshimagame/MixCraft-DJ-Studio/pull/13)。
確認コミット `7de2b43`: 隔離検証19件、Windows 562 passed / 1 skipped、CI内の検証用exeも成功。
起動から終了まで機器import試行0・ロード済み0を記録。音声接続・実聴は行っていない。
実測値、成果物、ビルド警告は [TEST_CHECKLIST.md](TEST_CHECKLIST.md) の12/06欄。
使用・配布停止を継続。新しいexeは提供していない。
12/04追記: 保存済みダンプをローカル解析し、USBXHCI→WDF要求管理での停止を確認。
対象機器と根本原因は未特定。上記資料の「次の修正・検証条件」を引き継ぐ。

**音質P0の経緯は [P0_AUDIO_2026-12-03.md](P0_AUDIO_2026-12-03.md)。**
ユーザーから全出力共通の大量雑音報告があり、P0調査・修正を開始しました。
以下のASIO API正常記録は音質保証ではありません。

以下は2026-12-02時点の修復履歴。PR: https://github.com/coshimagame/MixCraft-DJ-Studio/pull/12

ユーザーの願いは「MixAbleで本番のDJプレイを行い、フェーダーや5つのノブの
動きごと保存して、Liveで失敗した場所を後から直す」こと。見た目の刷新より
無音・ヘッドホン・操作データの欠落を優先した。USER_INTENT.mdの製品名、
DDJ-RB中心の操作、液晶色、ノブ構成は維持している。

## 12/02時点のブランチ（履歴）

- `codex/audio-live-repair-20261130`
- 土台: `muse/rekordbox-style-2` の `4782b6d`
- mainへは未マージ。差分をレビューしてから統合する。
- Nov26の別ブランチ `codex/live-validation-20261126` は古いRemote Scriptも含む。
  現行MUSE v1.7へそのまま上書きしない。本修正はアプリ側。

## 修正と根拠

1. **ALSの操作が見えない**: FloatEventは書かれていたが入れ物が違った。
   トラック直下のAutomationEnvelopesに変更。パラメータのAutomationTarget Idを
   PointeeIdで参照。時間署名等の無関係なマスターエンベロープは保持。
2. **EQの編集でLiveが落ちる**: 同じコールバック時刻の多数の点を最終値へ整理し、
   Live形式の初期点を追加。実機で編集・保存が通った。2要因の単独切り分けは未実施。
3. **曲が短く切れる**: CurrentEndに曲内終端を書いていた。配置先の絶対終端に修正。
   ソース位置はLoop領域に保持する。
4. **テンポ変更でずれる**: 一定BPM換算を廃止し、記録SET BPMを積分する。
   まとめた速度変更の各境界をWarpマーカーに残す。set_bpm_anchorも読む。
5. **触る前からノブが動く**: 疎な操作点を直線で結ぶと、長い無操作区間まで
   フェードしてしまう。変更の1サンプル前まで旧値を保持する。
6. **masterが抜ける**: ジャーナル再構成にはあったが出力プランに無かった。
   MasterTrack/Mixer/Volumeへ独立して出力する。
7. **二重クロスフェード**: チャンネル音量に合成した上で、テンプレートの
   Liveクロスフェーダーが再度減衰させていた。A/B割当を解除し警告する。
   SessionでLiveのクロスフェーダーを使う際は再割当が必要。
8. **ヘッドホンが無音**: Cueがチャンネルフェーダー後だった。
   EQ/FILTER/GAIN後、チャンネル音量・クロス・master前のPFLへ変更。
   フェーダーを閉じた次曲をCueで確認できる。

## ASIOの確認

土台ブランチには既にDDJ-RBのネイティブ44.1kHz・4ch・チャンネル指定と
48kHzエンジンからの変換がある。これを含むWindows版を再ビルドした。
古いexeを起動し続けると修正は反映されない。

配布検証でローカルvenvのmido/python-rtmidi欠落も発見した。PyInstallerは
hidden importエラーを出しながら終了コード0にできてしまう。build.pyに
MIDI依存のimport検査を追加し、requirements.txtの指定版を導入して再ビルドした。
配布のsmoke.jsonでASIOとmidi_availableの両方を見る。MIDI依存のライセンスも同梱する。
Python 3.12.16の分離環境を作成。CIも3.12へ統一し、ASIOとMIDIの組み込みを検査する。
3.14でpython-rtmidi 1.5.8を使うとWindows wheelが無くC++コンパイラを要求されたため。

実DDJ-RBで44.1kHz/4chを開き、アプリのcallback_cue4へ異なる低レベル信号を通した。
Master 1/2は220Hz、Cue 3/4は440Hz。Bのチャンネルフェーダー0、クロスA端でも
Cueを保持。Master=0で1/2がゼロ、3/4が非ゼロ。275 callbacks、status警告0。
API報告遅延5.805ms。耳・物理端子・アンプまでの確認ではない。

Sandbox内ではドライバーアクセスが拒否され、ASIO -1000 / hardware unavailable
になった。同じコードを通常のWindows権限で実行すると成功した。機器故障と混同しない。
Live等の別アプリがASIOを使用中なら閉じてから追試する。

## テストと追試

- 全体: Python 3.12.16で `python -m pytest -q`。最終件数はTEST_CHECKLIST.mdを参照。
- skipは旧テストが要求する個人ファイルの別パスが存在しないため。実曲確認は以下で別途実施。
- 本人のLive 10.1.43保存テンプレートに、本人の1623イベントを再注入。
  Arrangement 2クリップ、Session A/B各1。実LiveでEQ曲線の表示・編集・Undo、
  保存・再読込、再生パラメータと音声メーターを確認。
- 12月2日、最終版を再読込して再生・メーター・EQ曲線を再確認。
  テンプレートの古いTransport/CurrentTimeも発見し、出力時に0へ戻し、Loop/Punchを解除。
- `tests/test_live10_repair.py`: テンポ120→60の秒数と拍数、遅い開始位置、
  5ノブ・master・volume/cross、Warp、同時刻MIDI、PFLの回帰。
- 実曲・実テンプレート・操作ログはリポジトリへ含めない。
- ローカル成果物は作業フォルダーの `outputs/repair-2026-12-01/`。
  `MixAble-recovered.als` と `-events.json` が復旧データ。
  Liveで別名保存した確認用コピーも同じ出力フォルダー内にある。
  `asio-routing-probe.json`、Live画面PNG、ビルド済みアプリも同じ場所に置く。

## 必ず伝える制限

- 今回の元ログにvolume/cross操作は無い。過去に記録されなかった動きは復元できない。
  保存されていたEQ/Filter/tempo/masterは復旧した。新しいvolume/cross記録の変換はテスト済み。
- EQ Three / Auto Filter / Warpはエンジンと別DSP。音声一致の保証はしていない。
- 5ms平滑化の波形一致、スクラッチ・逆行ジョグ、長時間セットは未確認。
- ALSを開けただけで「全Live互換」としない。11/12も未確認。
- ヘッドホンの聴感チェック、物理レイテンシ、長時間負荷はユーザーの機器で残る。
- REAは導入・doctor・rekordbox6の配布物インベントリまで。rekordboxを復号・
  完全解析して連携したとは言わない。今回のLive修復は実ALSとソースの検証で行った。

## 次の開発項目

1. 実機でCue A/B切替、ヘッドホン音量、マスターを聞き比べる。
   DDJ-RBの物理フェーダー/5ノブを動かして保存し、Liveの同時刻のカーブも照合する。
2. 短い同一演奏をMixAble WAVとLiveレンダーで時間・音量・EQ比較する。
3. Liveで編集した全パラメータをMixAbleへ戻す範囲を明確化し、往復テストを追加。
4. Live10以外、テンプレート差、90分以上の回復・負荷試験。
