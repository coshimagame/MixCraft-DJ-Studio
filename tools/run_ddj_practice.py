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
    from ddj_practice import NoAudio, practice_window
    NoAudio().install()
    folder = root / 'artifacts' / 'ddj-practice'
    folder.mkdir(exist_ok=True, parents=True)
    run = Path(tempfile.mkdtemp(prefix='run-', dir=folder))
    os.environ['LOCALAPPDATA'] = str(run)
    print('Practice logs:', run, flush=True)
    from app import QApplication, STYLE, DOT_FONT_FAMILY, load_dot_font
    app = QApplication([])
    if load_dot_font():
        font = app.font()
        font.setFamily(DOT_FONT_FAMILY)
        app.setFont(font)
    app.setStyleSheet(STYLE)
    window = practice_window()
    window.show()
    result = app.exec()
    if (not window._close_complete or window.midi._faulted or window.midi.error
            or window.device_journal.failure or window.stream is not None
            or window.cue_stream is not None or NoAudio.modules.intersection(sys.modules)):
        return 1
    return result


if __name__ == '__main__':
    raise SystemExit(main())
