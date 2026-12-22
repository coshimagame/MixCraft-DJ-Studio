# MixAble　DJ操作、演奏編集、音声処理の設計判断

調査開始 2026年12月17日、整理 12月21日。比較対象は既存Windows版の `d47a429`。
この資料は公開資料とリポジトリの照合結果。実機を動作させた結果は既存記録から区別して引用する。新規実装・新規採用・利用許諾の取得を報告する資料ではない。

**推奨する開発順**　音声の問題を「信号自体の変化」「処理時間超過」「処理を開始できない時間」に分けて計測する。PythonとPySide6の操作画面、既存の演奏記録、Live 10の変換処理を維持する。別のエンジンを導入する判断は、同じ入力・操作列・音量で比較した後に行う。

## 1　既存の機能をどうつなぐか

|利用場面|参考にした公開仕様|MixAbleで維持・追加する設計と検証例|
|---|---|---|
|曲の準備|[rekordbox 7.2.14 操作説明書・PERFORMANCE](https://cdn.rekordbox.com/files/20260409170202/rekordbox7.2.14_manual_JA.pdf#page=144)では楽曲解析、選曲、キュー・ループ設定を分け、拡大波形で拍の位置を修正できる。|既存のライブラリと解析キャッシュを使う。BPM・拍・小節頭・調性の確信度と手修正を区別。再解析後も手修正を保持する。波形は細かいピーク列を維持し、表示範囲と縮尺に応じた描画データをUI側で再利用する。|
|頭出し・反復|[同書 pp.154–162](https://cdn.rekordbox.com/files/20260409170202/rekordbox7.2.14_manual_JA.pdf#page=154)ではデッキごとの量子化、メモリーキュー、ホットキュー、ループ、ビート同期を個別に操作する。|停止中のCUEホールド、PLAYに引き継いだ後のCUEリリース、再生中のCUE戻りを分ける。ループを保持したホットキューと頭出し位置だけのキューを区別し、叩き直した2回を別々の演奏として記録する。|
|テンポと拍|[同書 pp.150–154、162](https://cdn.rekordbox.com/files/20260409170202/rekordbox7.2.14_manual_JA.pdf#page=150)のマスターテンポは音程保持、ビートシンクはBPMと拍位置の整合を扱う。|MixAbleのKEY LOCK、AUTO SYNC、曲順全体のSET BPMを別の状態として保存する。前二者の既定ONとDDJ-RBによるSET BPMの0.1刻みを維持。小節頭が不確実な曲は自動の小節移動を避け、確認箇所を示す。|
|実機での操作|[DDJ-RB機能対応表](https://downloads.support.alphatheta.com/software_info/dj-controllers/DDJ-RB/DDJ-RB_Hardware_Diagram_J.pdf)と[MIDIメッセージ一覧](https://www.pioneerdj.com/-/media/pioneerdj/software-info/controller/ddj-rb/ddj-rb_midi_message_list_e.pdf)はBROWSE、LOAD、ジョグ上面と側面、SHIFT併用を区別する。|BROWSEで行選択、LOAD 1/2でA/Bに読込。上面CC34（VINYL ON）は位置、側面CC33は再生中の速度ベンド、停止中は位置の微調整。既定の方向と感度は本人の決定を優先。VINYL OFFのCC35とSHIFT併用は別の入力として記録し、割当拡張前に競合を点検する。|
|先行試聴|[AlphaThetaのWindows向け資料・ケース2](https://downloads.support.alphatheta.com/other/Troubleshooting/Troubleshooting_001_J_v014.pdf#page=2)はDDJ-RB ASIOのMASTERとPHONESを区別する。[Mixxx 2.5のPFL](https://manual.mixxx.org/2.5/en/chapters/user_interface.html#pfl-headphone-button)はクロス・チャンネルフェーダーから独立する。|単一4chでMASTER 1/2、CUE 3/4とする既存設計を維持。CUEはEQ・FILTER・GAINの後、各フェーダーとMASTERの前。12/16にMASTER 0でのヘッドホンA/B切替を共同担当者が確認済み。物理MASTER・左右の識別と新しい版の確認は別。|
|演奏を後から直す|[Live 10 日本語マニュアル §6.11](https://cdn-resources.ableton.com/resources/2a/33/2a33cc2c-adad-4158-97c8-4699f234dcf6/l10manual_ja.pdf#page=124)のクリップ分割は、選択区間だけを切り離せる。[第7章](https://cdn-resources.ableton.com/resources/2a/33/2a33cc2c-adad-4158-97c8-4699f234dcf6/l10manual_ja.pdf#page=135)はセッション操作の記録とアレンジメント再生への復帰を説明する。|演奏ジャーナルから編集用の配置を作り、区間編集を別に保存。Sessionの演奏候補とArrangementの実時間軸を区別し、同じトラックの二重発音を防ぐ。原曲は読み取り専用で共有する。|
|音合わせ・オートメーション|[Live 10 第9章](https://cdn-resources.ableton.com/resources/2a/33/2a33cc2c-adad-4158-97c8-4699f234dcf6/l10manual_ja.pdf#page=170)と[Abletonのオートメーション解説](https://help.ableton.com/hc/en-us/articles/209070629-Working-with-Automation-and-Modulation)では、波形位置と拍の対応、パラメーターの時間変化をそれぞれ扱う。|音源上の秒、演奏フレーム、Live上の拍を別々に保存。クリップ端のWarp対応点と5ノブ、チャンネル音量、クロス、マスターテンポのブレークポイントを照合する。|
|長い曲間ミックス|[Mixxx 2.5 §12.7–12.8](https://manual.mixxx.org/2.5/en/chapters/djing_with_mixxx.html)ではイントロとアウトロを開始・終了のある区間として扱い、重ねる時間や位置を決める。|4/4の初期値を32小節にする。手動の端点を優先し、候補は8・16・32・64小節。短いイントロや拍に不確実性があれば警告する。低域の切替点、キー、声の重なりは独自の評価項目として比較し、自動で確定させず試聴可能にする。|

### XMLと演奏記録の境界

- [rekordbox開発者向け資料](https://rekordbox.com/ja/support/developer/)と[XMLフォーマット表](https://cdn.rekordbox.com/files/20200410160904/xml_format_list.pdf)を入出力の参考にする。ライブラリ本体の非公開DBや認証処理には触れない。`COLLECTION` の `Location` はURI、プレイリストの `KeyType` はID参照または場所参照。表示名が同じ別ファイル、URIのエスケープ、同一曲の再登場、欠落曲を別々に検証する。
- `TEMPO` は複数あり得る。`Inizio`（秒）、`Bpm`、`Metro`、`Battito` を組で保存し、平均BPM一本に丸めない。`POSITION_MARK` の開始・終了は秒。`Num=-1` のメモリーキューと数値スロットのホットキューを区別する。古いXML表の例を全スロットの上限として扱わない。
- `d47a429` の `library.py` は `AverageBpm` とキューを扱うが、複数の `TEMPO` とプレイリストの参照方式を復元しない。`cues_to_clip_plan` は未命名のスロット名に8文字の表を使う。rekordbox 7.2.14は[最大16個を表示](https://cdn.rekordbox.com/files/20260409170202/rekordbox7.2.14_manual_JA.pdf#page=159)するため、番号8〜15が渡された場合の範囲外参照をテスト対象にする。パッドが8個でも未割当の情報を失わない設計が望ましい。
- `USER_INTENT.md` に従い `mixcraft-setlist` の既存キーとセッション保存先を維持する。Liveのテンプレートと元ジャーナルを新しい書き出しで上書きせず、演奏ジャーナルのコピーをALSの隣に保存する。外部ツールの有無はアプリ起動・再生の条件にしない。

### 35分地点を修正する受入例

1. 60分の演奏を開き、34分45秒から35分15秒の区間を分割する。48 kHzでは開始フレーム100,080,000、終了フレーム101,520,000。半開区間で扱い、境界の操作を二重適用しない。
2. その中の低音交代位置を4拍移動し、区間端に元の制御値を保つ。時刻から拍への変換はテンポ履歴を区間ごとに積分する。一定120 BPMで32小節は64秒、128 BPMでは60秒。演奏中のテンポが変わる場合は拍数を固定して秒数を求め直す。
3. Undo・Redo・保存後の再読込で、選択外の配置・テンポ・操作点、元音源と元ジャーナルの内容が一致するか比較する。試聴は前後を含め、ストレッチやフィルターの先行処理に必要な区間も読み込む。境界の音は状態を持つ処理の影響を受けるため別に比較する。
4. 同一開始のデッキ別WAVと、本人のテンプレートから生成したALSを照合する。MASTERの非線形処理前のデッキを足した結果と処理後のMASTERは別々に判定する。Live 10で別名保存した後、位置・長さ・Warp・エンベロープを再抽出して差分を出す。表現できない編集は警告付きで残す。

[Live 10の公開マニュアル](https://help.ableton.com/hc/en-us/articles/206769450-Live-Manual)は操作の参考資料。非公式なALS生成の適合試験には実ファイルを使う。`ABLETON_COMPATIBILITY.md` にあるLive 10.1.43 Suiteでの確認範囲を維持し、新しい編集や他バージョンの互換性は未検証として扱う。

## 2　音声処理の選定と商用配布の確認

C++とRustは実装言語、JUCEは開発フレームワーク、PortAudioは音声入出力の抽象化、WASAPIとASIOはデバイス接続の方式、Rubber BandとSoundTouchは音程・時間変換の候補。それぞれを独立して選定する。以下は公開条件の確認で、採用や法務承認の完了を意味しない。

|候補|MixAbleで試す範囲と判断|許諾と配布の確認先|
|---|---|---|
|C++|まず連続するfloat32のPCMを受け取る小さな関数を試作。WSOLAの窓探索または出力変換を既存の同等性テストで比較する。メモリ寿命と例外、スレッド境界を実装側で管理する。|言語だけでは配布条件は決まらない。[Microsoft STL](https://github.com/microsoft/STL)はApache 2.0＋LLVM例外。[Visual C++ランタイム](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files)は採用するVisual Studioの使用権と再頒布可能ファイル一覧を確認。|
|Rust|C ABIで同じPCM・状態・エラー契約を使う比較候補。所有権でバッファの使用期間を表現し、FFI境界とパニック時の処理を検証する。コールバック中の再確保やブロックは個別に除く。|[公式プロジェクト](https://rust-lang.org/policies/licenses/)は原則MITまたはApache 2.0。実際のクレート、ネイティブ依存、ツールチェーンの再頒布物ごとに条件を確認。|
|JUCE 8|C++で音声機器やDSPをまとめる場合の候補。現状のPySide6画面、接続の明示化、機器の隔離を残せる範囲で評価する。フレームワーク導入だけで遅延短縮を見込まない。|[JUCEのモジュール](https://github.com/juce-framework/JUCE/blob/master/LICENSE.md)はAGPLv3とJUCEライセンスの選択制。非公開配布では[JUCE 8 EULA](https://juce.com/legal/juce-8-licence/)の収益・資金上限、席数と[配布中の契約条件](https://juce.com/get-juce/)を確認。|
|PortAudio / sounddevice|既存の出力基準を維持。[コールバック指針](https://portaudio.com/docs/v19-doxydocs/writing_a_callback.html)に沿い、ファイル入出力、待機を伴う同期、メモリ確保を減らす。最終走査の作業領域の再利用と、エンジン全体の割当量は別に測る。|[PortAudio](https://portaudio.com/license.html)、[sounddevice](https://github.com/spatialaudio/python-sounddevice/blob/master/LICENSE)はMIT。著作権と許諾表示を同梱。[0.5.6のWindows版](https://python-sounddevice.readthedocs.io/en/0.5.6/installation.html)はASIO対応・非対応DLLを区別する。実際に梱包・ロードするDLLの出所、版、SDK利用条件を別途確認する。|
|WASAPI|[Windows標準の音声API](https://learn.microsoft.com/en-us/windows/win32/coreaudio/wasapi)。PC内蔵出力の比較候補。[IAudioClient3](https://learn.microsoft.com/en-us/windows-hardware/drivers/audio/low-latency-audio)の共有モード対応周期と実際に選択したAPI、排他モード、機器の組合せを記録。DDJ-RBで別方式への自動再接続は行わない。|WindowsのOS機能として利用。[Windows SDK](https://learn.microsoft.com/en-us/windows/apps/windows-sdk/)に含まれるファイルやランタイムを配布する場合はその再頒布条件を確認する。|
|ASIO|DDJ-RBの優先経路。レート、実測バッファ、4chの並び、機器の同一性を確認する。接続失敗時に別の出力を開かない。|Steinbergは[GPLv3または専用契約](https://ocl-steinberg-live.steinberg.net/_storage/asset/808575/storage/master/Press%20Release%20-%202025-10-15%20-%20OBS%20Partnership-%20EN.pdf)を提供。[公式FAQ §§1–4](https://forums.steinberg.net/t/asio-sdk-proprietary-licensing-faq/1044024)によると専用契約はロイヤリティ不要。非公開のASIO対応ホストを外部配布する場合はPortAudio等を経由しても、無償体験版を含めて双方署名、商標・ロゴ指針、適用版を事前確認。個別ドライバーの再配布権は別途確認。|
|Rubber Band|オフライン書き出しで音質比較を先行。[組み込み手順](https://breakfastquay.com/rubberband/integration.html)に従い、リアルタイム版では先頭パディング、開始遅延の補償、入出力長の変動と末尾処理を計測する。標準窓でR2約1,024、R3約2,048サンプルというメーカー例は機器の実測値と区別する。|[ヘッダーのGPLv2以降](https://github.com/breakfastquay/rubberband/blob/default/rubberband/RubberBandStretcher.h)または[別途購入する商用許諾](https://breakfastquay.com/rubberband/license.html)。非公開の製品へ組み込んで配布する場合は商用許諾と同梱依存を確認。|
|SoundTouch|処理量とテンポ追随の比較候補。[作者の説明](https://www.surina.net/soundtouch/)にはストリーム遅延最大約100 msの記載がある。候補設定でのPLAY・CUE・ナッジ応答を実測し、CPU平均だけで判断しない。|[LGPL 2.1または別途商用許諾](https://www.surina.net/soundtouch/license.html)。LGPLの場合はライセンス表示と対応ソース提供、修正版の差し替え・再リンク、改変のデバッグに関する権利を配布形態に応じて整える。|

既存の[Qt for Python](https://doc.qt.io/qtforpython-6/licenses.html)の同梱モジュールも再点検する。[QtのLGPL案内](https://www.qt.io/development/open-source-lgpl-obligations)に従い、配布時には対応ソース提供、ライブラリ差し替えと実行、表示義務を確認する。GPL限定モジュールを区別する。製品固有のライセンスと販売形態は本人の決定事項。SDK同意、契約締結、配布再開は今回の作業範囲に含まない。

## 3　音の問題を切り分ける比較試験

**現状の判断**　12/16の保存記録（`HARDWARE_VALIDATION_PLAN_2026-12-12.md`）では、44.1 kHz・512フレーム・4chの期限は約11.61 ms。24,860回中、期限超過8回、開始間隔の余分な遅れが1ブロック以上14回、上限を超えたサンプル値15個。underflowは0。これは後続修正の合格結果には使えない。0x139と結び付ける根拠もない。

|切り分け|測定と次の判断|
|---|---|
|信号の歪み、左右混線、クリック|原音と等速の無加工区間を比較する。48→44.1 kHz変換時は遅延・ゲインを合わせた参照変換と比較する。同じPCMを異なるブロック分割で流し、末尾、CUEだけの信号、無音、片ch、インパルス、正弦波、スイープを検査。保護前後のピークと強制クリップを併記する。|
|揺れ、ビープ音|同じ素材・同じテンポでKEY LOCK、SYNC、ナッジ、EQ、FILTER、CUEを一つずつ変更する。操作の前後は包絡・隣接サンプル差・FFTを確認し、元のキックやトランジェントの段差を誤検出しない。ホップ周期の変調、音程誤差、過渡応答を分ける。|
|処理時間超過|1・2デッキ、テンポ等速と変更、操作の有無を比較。変換元の時間、SRC時間、最終処理込みのp50・p99・最大・期限超過件数を同じ時計で記録する。申告バッファの長さを操作から耳までの遅延値として扱わない。|
|開始の遅れ|直前ブロックの長さから期待する開始時刻と実測開始時刻の差を計測。GUI再描画、解析、GC、ドライバーの寄与は時刻を合わせて比較する。12/16に残った超過2件は診断更新の記録に空白がある間に起きた。GUIの影響は未特定。|
|実機の判定|[Mixxxのバッファ解説](https://manual.mixxx.org/2.5/en/chapters/preferences/sound_hardware.html)も短時間試験の見落としに注意を促す。既存の段階別承認・停止基準を維持。エラー、上限超え、時間超過、異音などを見逃さず、実測期間・バッファ・版・反復数・未測定区間を併記する。|

**移行判断**　`PERF_PLAYBACK_2026-12-16.md` のVM計測では、窓探索の相関と出力変換に改善余地があり、直接相関・多相フィルターを導入済み。`KEYLOCK_QUALITY_2026-12-16.md` の合成比較では窓を2,048から1,024に短縮して変調指標が0.145から0.123へ改善した一方、速度1.08での440 Hz側帯波は−65.0から−59.4 dBへ悪化した。次の候補はトランジェントと持続音の両方で評価する。

- 変換元処理が支配的なら、まずステレオの窓探索と重ね合わせを小さな独立部品として試す。SRCが支配的なら位相・履歴・入力消費フレームを保持する変換器を先に比較する。
- 処理開始の遅れが支配的なら描画・解析の競合を先に測る。計算部分だけを移植してもPython側でコールバック開始を待つ構造が残る。必要に応じて出力側からPython呼び出しを外す構成を別途比較する。
- 各候補の入力・音量・操作フレーム・初期状態を揃え、WAV記録の位置、演奏ジャーナルの順序、Live書き出し、MASTER/CUEの分離を既存テストで固定する。差分が生じる場合は聴感と測定値の両面で判断し、既存許容値を黙って変更しない。
