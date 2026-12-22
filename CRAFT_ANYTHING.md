# MixAble の画面検証に Craft Anything を使う

2026-12-17 に [公式リリース v0.7.0](https://github.com/storytold/craft-anything/releases/tag/v0.7.0) の Windows x64 ポータブル版から CLI とライセンス類を導入し、12-21 に再検証した。MixAble の開発者用の任意ツール。アプリ本体、音声コールバック、パッケージのビルド、エンドユーザーの起動に依存関係を追加しない。

## 何を確認できるか

同じ解像度・表示倍率・フォントと同じ再生状態で取得した、利用権のあるローカル PNG 2枚を比較する。例えばデッキ右のノブだけを動かしたとき、左デッキや曲名表示まで変わっていないかを確認できる。時計・ピークメーター・波形の移動も差分に含まれるため、静止した同一入力と同じ時刻をそろえる。変化範囲は矩形の外接枠で、範囲内の全画素が変わったことを意味しない。実際の画面を撮影する機能はこのラッパーに含めない。

CLI の `web-pixels-compare` は PNG の比較をローカルで計算できる。Web サイトやブラウザの起動、API キー、AI 課金は不要。自社の比較記録だけを扱う。音声の歪み・遅延・実機品質は音響試験で別に判定する。

## Codex からの実行

Windows x64 と Python 3.11 以上が必要。追加の Python パッケージは不要。下の例は MixAble リポジトリのルートが作業フォルダー内の `work/repo` にあり、`tools/craft_anything.py` を置いた場合。通常の開発環境では使用中の Python と `--cli` に指定する絶対パスを使う。指定しなければ、この作業環境の `work/craft-anything-20261217/cli-0.7.0/craft-anything-cli.exe` を参照する。

```powershell
& ../venv312/Scripts/python.exe -I -B tools/craft_anything.py check
& ../venv312/Scripts/python.exe -I -B tools/craft_anything.py compare before.png after.png
& ../venv312/Scripts/python.exe -I -B tools/craft_anything.py --cli 'C:\Dev\craft\craft-anything-cli.exe' compare before.png after.png --tolerance 2
```

- `check` は版とコマンド数、既知の差がある 2×2 PNG、制限付き MCP サーバーの初期化・ツール一覧・空の証拠一覧取得を検査する。サーバーは終了し、常駐しない。
- `compare` は 32 MiB 以下、16,777,216 画素以下のローカル PNG を指定する。入力に許可済みの画像だけを使う。パスをシェルコマンドとして実行しない。許容差はチャンネルあたり 0〜255、既定は厳密な 0。出力は JSON。変化があれば `differing_pixels`、`difference_fraction`、`max_channel_delta`、`changed_bounding_box` を調べる。
- 比較が完了した場合の終了コードは 0。差があっても 0 なので、完全一致を要求する自動テストでは `identical` を確認する。入力不備・ツールの不一致・画像サイズが異なるなど比較不可の場合は 2。
- ラッパーは実行ごとに CLI と `portable.txt` のハッシュを検証する。子プロセスには最小限の環境変数を渡し、ホームと一時ディレクトリは CLI フォルダーに限定する。任意のツール名や実行可能スイッチを転送しない。`--clean-room` はツールの動作方針であり、OS による完全隔離は保証しない。外部通信の全面監査や第三者コードの安全性証明は行っていない。

## 版の固定と導入記録

[公式 README](https://github.com/storytold/craft-anything/blob/v0.7.0/README.md#windows) には Windows x64 と Arm64 の MSI、ポータブル ZIP があり、プロジェクトはアルファ段階。本手順で試したのは Windows x64 ビルド 26100、Python 3.12.16。Windows 10、Arm64、MSI、Ubuntu は未検証。配布物の確認は次の順で行った。

1. [公式 v0.7.0 配布一覧](https://github.com/storytold/craft-anything/releases/tag/v0.7.0) から `craft-anything-0.7.0-windows-x64-portable.zip`、`SHA256SUMS.txt`、`SHA256SUMS.txt.asc`、`release-signing-key.asc` を取得。4件とも GitHub リリース API の SHA-256 とサイズに一致した。
2. Git for Windows 付属の GPG と gpgv を使用し、専用の一時鍵束でチェックサム表の分離署名が有効であることを確認。主鍵のフィンガープリントは `2B76741B414AAD6CD33E631213A005C0B9D7C3ED`、署名副鍵は `568DC1F68F8FAECC797F3C7B006DAF6BB0EF334E`。公開鍵は同一の配布元から取得したため、署名の一致だけでは発行者の独立した身元確認にはならない。
3. ZIP の SHA-256 と署名済みチェックサム表が一致した。CLI、ポータブルモードの指定ファイル、README、NOTICE、ライセンス類のみを専用ディレクトリへ展開。Windows の `Get-AuthenticodeSignature` でも CLI の署名を照合し、状態 `Valid`、署名者 `Learning Machines Inc` を確認した。GUI 本体を展開せず、MSI、PATH 追加、常駐サービス、ユーザー共通設定変更も行っていない。
4. 別 PC で再現する際も同じ公式リリースの署名・チェックサム・Authenticode を確認してから CLI を使用する。更新時は版、署名者、変更内容、ライセンス、下記ハッシュを再確認する。バイナリを Git や MixAble 配布物に含めない。

|対象|SHA-256|
|---|---|
|x64 ポータブル ZIP（73,708,641 バイト）|`f42ee5bd9b52049579d666de43592305c8a1978a7155a8ea653c0d745f038bf8`|
|craft-anything-cli.exe|`50db0f3671f305c9b2fef771f9b95d7ea4ae8079330775caaf9a3756b43bb753`|
|portable.txt|`e0218caac57a20e909ffba9a8dacc8ff81c112d341572f268531548ac55f2959`|

## MCP と連携範囲

[公式の機能一覧](https://github.com/storytold/craft-anything/blob/v0.7.0/docs/tools.md) には調査記録、比較、レポートなどがある。CLI の `commands` が列挙した 334 件は全件の動作保証を意味しない。今回の通常経路は Codex から上記ラッパーを実行する方式。Craft Anything が別途 Codex をビルダーとして起動する逆方向の連携は、[開発元の説明](https://github.com/storytold/craft-anything/blob/v0.7.0/README.md#ai) でも実環境で未検証とされている。

`setup --client codex --dry-run --no-skill` では接続設定の提案まで確認した。全体設定への登録や Codex 内の常時接続は未実施。MCP を使う場合の [Codex 公式設定](https://developers.openai.com/codex/mcp/) に沿った最小例を示す。既存設定には自動適用しない。絶対パスを環境に合わせ、確認済みの版に固定する。制限モードでは画面比較をツール一覧で確認できなかったため、比較は CLI を使う。

```toml
[mcp_servers.mixable_craft]
command = 'C:\Dev\craft\craft-anything-cli.exe'
args = ["--clean-room", "mcp", "--restricted"]
enabled_tools = ["core_evidence_show"]
startup_timeout_sec = 30
```

## 検査結果と利用上の境界

2026-12-21 にこの PC の CLI で以下の 7 条件を確認した。実際の DJ アプリや機器の起動は含まない。

|条件|観測|
|---|---|
|check|0.7.0、334 件。stdio で初期化し、MCP 2025-03-26 と制限モード 29 件を取得。読み取り専用の一件が成功|
|2×2 の合成 PNG 同士の比較|4 画素中 1 画素、最大差 255、差分率 0.25|
|同じ PNG|差分 0、完全一致|
|同じ 1 画素差を許容差 255 で比較|閾値を超える画素 0|
|PNG 以外の入力|拒否|
|CLI と異なるファイルの指定|ハッシュ不一致で拒否|
|負の許容差|拒否|

[NOTICE](https://github.com/storytold/craft-anything/blob/v0.7.0/NOTICE) によるとツール本体は [MIT](https://github.com/storytold/craft-anything/blob/v0.7.0/LICENSE-MIT) または [Apache-2.0](https://github.com/storytold/craft-anything/blob/v0.7.0/LICENSE-APACHE) を選択できる。商標、第三者素材、フォントには別の条件がある。将来の再配布を判断する際は [帰属一覧](https://github.com/storytold/craft-anything/blob/v0.7.0/ATTRIBUTION.md) も確認する。MixAble では開発マシンの任意ツールに限定し、他社製品の保護素材の転用、認証回避、実行中プロセスの調査、楽曲や操作ログの外部送信は行わない。
