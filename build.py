"""Build with a controlled PATH so unrelated application DLLs cannot leak in."""
import os
import importlib
from pathlib import Path
import subprocess
import sys

root=Path(__file__).resolve().parent
# PyInstaller reports missing hidden imports but can still exit successfully.
# Such an exe plays audio yet silently loses the user's hardware controls.
for module in ('mido.backends.rtmidi', 'rtmidi'):
    try:
        importlib.import_module(module)
    except ImportError as exc:
        raise SystemExit(f'MIDI build dependency missing: {module}. '
                         'Install requirements.txt before building.') from exc
env=os.environ.copy()
if sys.platform=='win32':
    windows=Path(os.environ.get('SystemRoot',r'C:\Windows'))
    env['PATH']=os.pathsep.join([str(Path(sys.executable).parent),str(windows/'System32'),str(windows)])
subprocess.run([sys.executable,'-m','PyInstaller','--noconfirm','--clean','--windowed','--onedir',
    '--exclude-module','pytest','--name','MixAble',
    # Pass 12: bundle the DotGothic16 dot font (app.py finds it via
    # sys._MEIPASS/assets/fonts; assets/fonts/OFL.txt rides along).
    '--add-data',f'assets/fonts{os.pathsep}assets/fonts',
    # Pass 23: mido loads its rtmidi backend by module name at
    # runtime, which PyInstaller's static analysis cannot see —
    # name both modules so the packaged exe keeps DDJ-RB input.
    '--hidden-import','mido.backends.rtmidi',
    '--hidden-import','rtmidi',
    'app.py',*sys.argv[1:]],cwd=root,env=env,check=True)
