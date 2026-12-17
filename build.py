"""Controlled, import-free preflight for isolated packaging verification.

Distribution builds are suspended after the 2026-12-04 kernel incident.
This module is safe to inspect/import; only main() invokes PyInstaller.
"""
from importlib import metadata
from importlib.machinery import EXTENSION_SUFFIXES
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent


def verify_midi_files(distribution=metadata.distribution):
    """Check installation records and files without loading mido/RtMidi."""
    required = {
        'mido': lambda name: name == 'mido/backends/rtmidi.py',
        'python-rtmidi': lambda name: name.startswith('rtmidi/_rtmidi')
            and any(name.endswith(suffix) for suffix in EXTENSION_SUFFIXES),
    }
    for package, matches in required.items():
        try:
            dist = distribution(package)
        except metadata.PackageNotFoundError as error:
            raise RuntimeError('Build dependency missing: ' + package) from error
        files = [entry for entry in (dist.files or ())
                 if matches(str(entry).replace('\\', '/'))]
        if not files or not all(Path(dist.locate_file(entry)).is_file() for entry in files):
            raise RuntimeError('Build dependency files missing: ' + package)


def build_command():
    return [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
            '--console', '--onedir', '--exclude-module', 'pytest',
            '--name', 'MixAble-IsolationCheck',
            '--distpath', 'dist/isolation-check',
            '--workpath', 'build/isolation-check',
            '--specpath', 'build/isolation-spec',
            '--runtime-hook', str(ROOT / 'startup_guard.py'),
            '--add-data', str(ROOT / 'assets/fonts') + os.pathsep + 'assets/fonts',
            '--hidden-import', 'mido.backends.rtmidi', '--hidden-import', 'rtmidi',
            str(ROOT / 'app.py')]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv != ['--verify-isolation']:
        raise SystemExit('Distribution builds suspended after the kernel incident. '
                         'Only --verify-isolation on an isolated test host is supported.')
    verify_midi_files()
    env = os.environ.copy()
    if sys.platform == 'win32':
        windows = Path(os.environ.get('SystemRoot', r'C:\Windows'))
        env['PATH'] = os.pathsep.join([str(Path(sys.executable).parent),
                                      str(windows/'System32'), str(windows)])
    subprocess.run(build_command(), cwd=ROOT, env=env, check=True)


if __name__ == '__main__':
    main()
