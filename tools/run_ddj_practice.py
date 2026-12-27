"""Attended, approved MIDI input check only. No ASIO, audio playback or LEDs."""
from pathlib import Path
import os
import sys
import tempfile


def main():
    if len(sys.argv) != 1:
        raise SystemExit('No file arguments or automatic connections.')
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from ddj_practice import NoAudio, PracticeResult
    NoAudio().install()
    folder = root / 'artifacts' / 'ddj-practice'
    folder.mkdir(exist_ok=True, parents=True)
    run = Path(tempfile.mkdtemp(prefix='run-', dir=folder))
    os.environ['LOCALAPPDATA'] = str(run)
    print('Practice logs:', run, flush=True)
    evidence = PracticeResult(run)
    try:
        return run_window(evidence)
    except Exception as error:
        evidence.fail('Runner error: ' + type(error).__name__)
        raise


def run_window(evidence):
    from ddj_practice import practice_window
    from app import QApplication, STYLE, DOT_FONT_FAMILY, load_dot_font
    app = QApplication([])
    if load_dot_font():
        font = app.font()
        font.setFamily(DOT_FONT_FAMILY)
        app.setFont(font)
    app.setStyleSheet(STYLE)
    window = practice_window(evidence=evidence)
    window.show()
    result = app.exec()
    return evidence.finish(window, result)


if __name__ == '__main__':
    raise SystemExit(main())
