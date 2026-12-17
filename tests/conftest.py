"""No test may load a real audio/MIDI backend, including during collection.

Run GUI tests on the isolated CI runner, not on the incident PC. Test doubles
must be injected explicitly. BaseException prevents application fallback code
from swallowing a forbidden import and reporting a misleading pass/skip.
"""
import importlib.abc
import os
import sys

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


class HardwareAccessForbidden(BaseException):
    pass


class DenyHardware(importlib.abc.MetaPathFinder):
    modules = {'sounddevice', '_sounddevice', '_sounddevice_data',
               'mido', 'rtmidi', 'pyaudio'}

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in self.modules:
            raise HardwareAccessForbidden('Real hardware import blocked in tests: ' + fullname)


if any(name.split('.')[0] in DenyHardware.modules for name in sys.modules):
    raise HardwareAccessForbidden('A hardware backend was loaded before the test guard')
sys.meta_path.insert(0, DenyHardware())
