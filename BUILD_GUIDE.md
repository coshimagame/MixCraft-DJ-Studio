# Build guide

**2026-12-05: 使用・配布停止を継続。以下のビルド・起動手順は保留。**
現行CIは実機ライブラリのimportを禁止したテストだけを行い、exeを生成・配布しない。
障害が起きたPCではpytest/app.py/build.py/実機smokeを実行しない。
[起動分離の実装と検証範囲](STARTUP_ISOLATION_2026-12-05.md) を先に読む。

2026-12-03: P0修正候補は `python -m pytest -q tests/test_audio_quality.py` で
音響回帰を検証できます。通常の全体テストにも含まれます。
実機負荷・聴感はCIで代替できません。P0_AUDIO_2026-12-03.md の未完了事項を維持してください。

Windows x64 / **Python 3.12**。PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt pytest==9.2.0 pyinstaller==6.22.3
.venv\Scripts\python -m pytest -q
.venv\Scripts\python make_demo.py demo
.venv\Scripts\python app.py
.venv\Scripts\python build.py
.venv\Scripts\python collect_licenses.py dist/MixAble/third-party-licenses
Copy-Item demo,README.md,LICENSES.md,BUILD_GUIDE.md,ABLETON_COMPATIBILITY.md,assets -Destination dist/MixAble -Recurse
```

dist/MixAbleフォルダー全体を配布する。exe単体では動かない。
build.pyはPATHをPythonとWindows標準ディレクトリに限定し、別アプリの同名DLL混入を防ぐ。
ビルド前にmido/RtMidiを実際にimportし、欠けていれば失敗させる。
PyInstaller単体ではhidden importが無くても成功扱いになることがあるため、
`build.py`経由で作成する。スモーク結果の`midi_available`も確認する。
`MixAble.exe --smoke-test smoke` でデバイス不要の起動・ミックス検証。
`MixAble.exe --audio-smoke-test smoke-audio` で実出力を約4秒検証する。
後者は合成音が鳴る。結果JSON・画面PNG・イベントJSONを指定フォルダーに保存する。
署名・インストーラーは未実装。CIはPRとmain pushでテスト後にビルドしArtifactを保存。
Windows 10/Ubuntuの実機検証は未実施。Ubuntuでのビルドは別パッケージが必要。
CIで依存バージョンが取得できない場合は自動で最新版へ変更せず、互換性を再検証すること。
python-rtmidi 1.5.8のWindows wheelはPython 3.12まで。
3.14ではC++ビルドが必要になるため、配布・CIは3.12へ統一した。
依存バージョンは変更していない。根拠: https://pypi.org/project/python-rtmidi/1.5.8/#files
PyInstallerの動的DLL依存・ライセンス収集結果を配布前に確認すること。
