"""Observe the GUI for one minute with device imports blocked (stage A)."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time


def responsive(elapsed_seconds, ticks, worst_gap_seconds):
    """Gate actual observation time, not teardown time or just one tick."""
    return elapsed_seconds >= 59.0 and ticks >= 1000 and worst_gap_seconds <= 1.0


def main():
    if len(sys.argv) != 1:
        raise SystemExit("This check takes no arguments.")
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    import startup_guard

    startup_guard.install()
    directory = root / "artifacts" / "stage-a"
    directory.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="run-", dir=directory))
    os.environ["LOCALAPPDATA"] = str(run / "profile")
    report = {"ok": False, "stage": "import", "devices": startup_guard.snapshot()}
    if os.environ.get("GITHUB_ACTIONS") == "true":
        report["ci_checkout"] = os.environ.get("GITHUB_SHA")
    print("Stage A report:", run / "result.json", flush=True)

    def save(stage):
        report["stage"] = stage
        report["devices"] = startup_guard.snapshot()
        temp = run / "result.tmp"
        temp.write_text(json.dumps(report, indent=2), encoding="utf-8")
        temp.replace(run / "result.json")

    save("import")
    try:
        from PySide6.QtCore import Qt, QTimer
        from app import QApplication, Window, STYLE, DOT_FONT_FAMILY, load_dot_font

        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
        app = QApplication([])

        def on_slot_error(exc_type, exc, traceback):
            report["slot_error"] = exc_type.__name__
            sys.__excepthook__(exc_type, exc, traceback)
            app.exit(1)

        sys.excepthook = on_slot_error
        if load_dot_font():
            font = app.font()
            font.setFamily(DOT_FONT_FAMILY)
            app.setFont(font)
        app.setStyleSheet(STYLE)
        save("opening")
        window = Window()
        # Exercise the production timers and close path while the operator
        # observes. Keep the window manager's normal Close action available.
        window.centralWidget().setEnabled(False)
        window.setAcceptDrops(False)
        window.setWindowTitle("MixAble | 未接続の画面確認 (60 s)")
        window.show()
        window.show_audio_diagnostics()
        dialog = window.audio_diagnostic_dialog
        dialog.setEnabled(False)
        dialog.refresh()
        (run / "diagnostics.json").write_text(
            json.dumps(window.audio_diagnostic_snapshot(), indent=2), encoding="utf-8")
        save("observing")
        started = time.monotonic()
        ticks = 0
        last_tick = started
        worst_gap = 0.0

        def count_tick():
            nonlocal ticks, last_tick, worst_gap
            now = time.monotonic()
            worst_gap = max(worst_gap, now - last_tick)
            last_tick = now
            ticks += 1

        def record_observation():
            now = time.monotonic()
            report.update(elapsed_seconds=now - started, gui_ticks=ticks,
                          max_tick_gap_seconds=max(worst_gap, now - last_tick))

        window.timer.timeout.connect(count_tick)

        def finish():
            record_observation()
            report["windows_visible"] = window.isVisible() and dialog.isVisible()
            save("closing")
            app.exit(0 if window.close() else 1)

        timer = QTimer()
        timer.setSingleShot(True)
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        timer.timeout.connect(finish)
        timer.start(60_000)
        exit_code = app.exec()
        if "elapsed_seconds" not in report:
            record_observation()  # Early exit: retain timing but never pass.
        if not window._closing:
            window.close()
        report.update(
            close_complete=getattr(window, "_close_complete", False),
            close_failed=window._audio_close_failed or window.midi._faulted,
            audio_attempted=window._audio_attempted,
            audio_stream=window.stream is not None or window.cue_stream is not None,
            midi_backend=window.midi.backend is not None,
            callbacks=window.audio_telemetry.count + window.audio_cue_telemetry.count,
            device_journal=(window.data_dir / "device-lifecycle.jsonl").exists(),
        )
        access = startup_guard.snapshot()
        report["ok"] = bool(
            exit_code == 0 and "slot_error" not in report
            and report.get("windows_visible")
            and responsive(report["elapsed_seconds"], report["gui_ticks"],
                           report["max_tick_gap_seconds"])
            and report["close_complete"] and access["active"]
            and not access["blocked_attempts"] and not access["loaded_modules"]
            and not any(report[k] for k in ("close_failed", "audio_attempted", "audio_stream",
                                            "midi_backend", "callbacks", "device_journal")))
        save("finished")
        return 0 if report["ok"] else 1
    except BaseException as error:
        report["error_type"] = type(error).__name__
        save(report["stage"])
        raise


if __name__ == "__main__":
    sys.exit(main())
