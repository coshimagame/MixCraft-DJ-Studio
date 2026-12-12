"""PyInstaller runtime hook: prevent hardware imports in isolated checks.

This hook runs before app.py and installed runtime hooks. It is an assertion
for testing the disconnected path, not a kernel security sandbox.
"""
import importlib.abc
import os
import sys

DEVICE_MODULES = frozenset({'sounddevice', '_sounddevice', '_sounddevice_data',
                            'mido', 'rtmidi', 'pyaudio'})


class DeviceAccessForbidden(BaseException):
    """Cannot be swallowed by normal backend fallback handlers."""


class DeviceImportGuard(importlib.abc.MetaPathFinder):
    def __init__(self):
        self.blocked = []

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in DEVICE_MODULES:
            self.blocked.append(fullname)
            raise DeviceAccessForbidden('Device import forbidden in isolation check: ' + fullname)


def install():
    existing = getattr(sys, '_mixable_device_guard', None)
    if existing is not None:
        return existing
    loaded = [name for name in sys.modules if name.split('.')[0] in DEVICE_MODULES]
    if loaded:
        raise DeviceAccessForbidden('Device backend loaded before isolation guard: ' + ', '.join(loaded))
    guard = DeviceImportGuard()
    sys.meta_path.insert(0, guard)
    sys._mixable_device_guard = guard
    return guard


def snapshot():
    guard = getattr(sys, '_mixable_device_guard', None)
    return dict(active=guard is not None,
                blocked_attempts=list(guard.blocked) if guard else [],
                loaded_modules=sorted(name for name in sys.modules
                                      if name.split('.')[0] in DEVICE_MODULES))


if '--smoke-test' in sys.argv or os.environ.get('MIXABLE_DENY_DEVICE_ACCESS') == '1':
    install()
