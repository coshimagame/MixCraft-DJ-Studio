"""Stdlib-only checks. Never import app, Qt, engine, audio or MIDI backends.

Selected Python methods are compiled from their actual source AST with inert
dependencies. Full GUI integration runs only on CI under the import guard.
"""
import ast
import importlib.abc
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from contextlib import contextmanager
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class HardwareImport(BaseException):
    pass


class Deny(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'app', 'engine', 'PySide6', 'sounddevice',
                '_sounddevice_data', '_sounddevice', 'mido', 'rtmidi'}:
            raise HardwareImport(fullname)


sys.meta_path.insert(0, Deny())
from device_journal import DeviceCleanupError, DeviceJournal, DeviceJournalError
import i18n
import build as build_config
import startup_guard

APP = ast.parse((ROOT / 'app.py').read_text(encoding='utf-8-sig'))
WINDOW = next(node for node in APP.body if isinstance(node, ast.ClassDef) and node.name == 'Window')


@contextmanager
def scratch():
    parent = ROOT / '.pytest_cache' / 'device-isolation'
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent) as directory:
        # Validate the automatically removed directory before yielding it.
        assert Path(directory).resolve().is_relative_to(parent.resolve())
        yield directory


def calls(node):
    return {getattr(call.func, 'attr', getattr(call.func, 'id', ''))
            for call in ast.walk(node) if isinstance(call, ast.Call)}


def window_methods(names):
    namespace = {'i18n': i18n, 'sd': None}
    selected = [node for node in WINDOW.body if isinstance(node, ast.FunctionDef) and node.name in names]
    compile_tree = ast.Module(body=[ast.ClassDef(name='WindowMethods', bases=[], keywords=[],
        body=selected, decorator_list=[])], type_ignores=[])
    exec(compile(ast.fix_missing_locations(compile_tree), str(ROOT / 'app.py'), 'exec'), namespace)
    return namespace['WindowMethods']


def midi_namespace():
    tree = ast.parse((ROOT / 'midi_input.py').read_text(encoding='utf-8-sig'))
    tree.body = [node for node in tree.body
                 if not (isinstance(node, ast.ImportFrom) and node.module == 'engine')]
    namespace = {'RATE': 48000}
    exec(compile(tree, str(ROOT / 'midi_input.py'), 'exec'), namespace)
    return namespace


class SourceIsolation(unittest.TestCase):
    def test_all_sources_parse_without_execution(self):
        for path in ROOT.glob('*.py'):
            ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))

    def test_constructor_has_no_driver_calls(self):
        constructor = next(n for n in WINDOW.body if isinstance(n, ast.FunctionDef) and n.name == '__init__')
        forbidden = {'start_audio', '_ensure_audio_backend', '_enable_bundled_asio',
                     'query_devices', 'query_hostapis', 'refresh_audio_devices'}
        self.assertFalse(calls(constructor) & forbidden)
        for node in APP.body:
            if not isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                self.assertFalse(calls(node) & {'_enable_bundled_asio', '_import_audio_backend'})
                for item in ast.walk(node):
                    if isinstance(item, ast.Import):
                        self.assertNotIn('sounddevice', [a.name for a in item.names])

    def test_tools_do_not_open_or_enumerate_devices(self):
        backends = {'sounddevice', '_sounddevice', '_sounddevice_data', 'mido', 'rtmidi'}
        forbidden = {'_ensure_audio_backend', '_enable_bundled_asio', '_import_audio_backend',
                     'refresh_audio_devices', 'start_audio', 'query_devices', 'query_hostapis',
                     'OutputStream', 'RawOutputStream', 'open_input', 'open_output',
                     'open_port', 'get_output_names', 'get_input_names'}
        for path in sorted((ROOT / 'tools').rglob('*.py')):
            with self.subTest(path=path.relative_to(ROOT)):
                tree = ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))
                if path.resolve() == Path(__file__).resolve():
                    # Only this guard's tests deliberately exercise mock devices.
                    tree.body = [n for n in tree.body if not (isinstance(n, ast.ClassDef)
                                 and any(ast.unparse(b) == 'unittest.TestCase' for b in n.bases))]
                self.assertFalse(calls(tree) & forbidden, calls(tree) & forbidden)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        self.assertFalse(backends & {a.name.split('.')[0] for a in node.names})
                    elif isinstance(node, ast.ImportFrom):
                        self.assertNotIn((node.module or '').split('.')[0], backends)
                    elif isinstance(node, ast.Call):
                        name = getattr(node.func, 'attr', getattr(node.func, 'id', ''))
                        if name in {'__import__', 'import_module'} and node.args:
                            module = getattr(node.args[0], 'value', None)
                            if isinstance(module, str):
                                self.assertNotIn(module.split('.')[0], backends)
                        if name == 'connect' and isinstance(node.func, ast.Attribute):
                            receiver = node.func.value
                            self.assertNotEqual(getattr(receiver, 'attr', getattr(receiver, 'id', '')), 'midi')

    def test_export_and_timer_cannot_connect(self):
        for name in ('export_diagnostics', '_maybe_retry_audio', 'tick'):
            method = next(n for n in WINDOW.body if isinstance(n, ast.FunctionDef) and n.name == name)
            self.assertFalse(calls(method) & {'start_audio', 'refresh_audio_devices', '_ensure_audio_backend'})


class JournalChecks(unittest.TestCase):
    def test_begin_is_durable_before_call_and_exception_is_recorded(self):
        with scratch() as directory:
            journal = DeviceJournal(directory)
            path = Path(directory) / 'device-lifecycle.jsonl'
            self.assertFalse(path.exists())
            def fail():
                self.assertEqual(json.loads(path.read_text())['phase'], 'begin')
                raise ValueError('fake driver failure')
            with self.assertRaises(ValueError):
                journal.run('test.open', fail)
            records = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual([r['phase'] for r in records], ['begin', 'error'])
            self.assertEqual(records[0]['token'], records[1]['token'])

    def test_dual_failure_exposes_driver_and_journal_error(self):
        journal = DeviceJournal('unused')
        def write(operation, phase, token, **kwargs):
            if phase == 'error':
                raise OSError('disk full')
        def acquire():
            raise OSError('backend unavailable')
        journal.write = write
        with self.assertRaises(DeviceJournalError) as caught:
            journal.run('audio.open', acquire)
        self.assertIn('backend unavailable', str(caught.exception))
        self.assertIn('disk full', str(caught.exception))
        self.assertIn('audio.open/error', journal.failure)
        with self.assertRaises(DeviceJournalError):
            journal.run('midi.open', lambda: self.fail('retried on another backend'))

    def test_failed_release_and_rollback_preserve_first_operation_error(self):
        for rollback in (False, True):
            journal = DeviceJournal('unused')
            def write(operation, phase, token, **kwargs):
                if phase in ('complete', 'error'):
                    raise OSError('disk full')
            journal.write = write
            def fail_close(*args):
                raise OSError('first close failed')
            if rollback:
                with self.assertRaises(DeviceCleanupError):
                    journal.run('audio.open', lambda: object(), cleanup=fail_close)
                operation = 'audio.open.rollback_close'
            else:
                with self.assertRaises(OSError):
                    journal.release('audio.close', fail_close)
                operation = 'audio.close'
            self.assertIn('disk full', journal.failure)
            with self.assertRaises(ValueError):
                journal.release('midi.close', lambda: int('other failure'))
            self.assertEqual(journal.operation_error, operation + ': first close failed')

    def test_failed_intent_write_prevents_driver_call(self):
        journal = DeviceJournal('unused')
        def fail(*args, **kwargs):
            raise OSError('disk unavailable')
        journal.write = fail
        attempts = []
        with self.assertRaises(OSError):
            journal.run('test.open', lambda: attempts.append(1))
        self.assertEqual(attempts, [])

    def test_failed_completion_write_releases_acquired_resource(self):
        journal = DeviceJournal('unused')
        def write(operation, phase, token, **kwargs):
            if phase == 'complete':
                raise OSError('disk full')
        journal.write = write
        closed = []
        with self.assertRaises(OSError):
            journal.run('test.open', lambda: 'port', cleanup=closed.append)
        self.assertEqual(closed, ['port'])

    def test_failed_cleanup_preserves_handle_for_fault_latch(self):
        journal = DeviceJournal('unused')
        def write(operation, phase, token, **kwargs):
            if phase == 'complete':
                raise OSError('disk full')
        def cleanup(resource):
            raise OSError('close failed')
        journal.write = write
        with self.assertRaises(DeviceCleanupError) as caught:
            journal.run('test.open', lambda: 'port', cleanup=cleanup)
        self.assertEqual(caught.exception.resource, 'port')


    def test_journal_loss_blocks_both_backends_but_never_skips_teardown(self):
        for failed_phase in ('begin', 'complete', 'error'):
            journal = DeviceJournal('unused')
            events = []
            def write(operation, phase, token, **details):
                if phase == failed_phase or operation.endswith('close'):
                    raise OSError('disk full')
            def acquire():
                events.append('open')
                if failed_phase == 'error':
                    raise ValueError('driver error')
                return 'resource'
            journal.write = write
            with self.assertRaises(DeviceJournalError):
                journal.run('audio.open', acquire, cleanup=events.append)
            self.assertIn('audio.open/' + failed_phase, journal.failure)
            journal.release('midi.close', lambda: events.append('close'))
            journal.write = lambda *args, **details: None
            with self.assertRaises(DeviceJournalError):
                journal.run('midi.open_input', acquire)
            self.assertEqual(events, {'begin': ['close'], 'complete': ['open', 'resource', 'close'],
                                      'error': ['open', 'close']}[failed_phase])

    def test_rollback_links_to_original_token_and_preserves_port(self):
        journal = DeviceJournal('unused')
        records = []
        def write(operation, phase, token, **details):
            if (operation, phase) == ('midi.open_output', 'complete'):
                raise OSError('no space')
            records.append((operation, phase, token, details))
        journal.write = write
        with self.assertRaises(DeviceJournalError):
            journal.run('midi.open_output', object, cleanup=lambda port: None, port='DDJ-RB')
        self.assertEqual([row[:2] for row in records], [('midi.open_output', 'begin'),
            ('midi.open_output.rollback_close', 'begin'), ('midi.open_output.rollback_close', 'complete')])
        self.assertEqual(records[1][2], records[2][2])
        self.assertEqual(records[2][3], {'parent_token': records[0][2], 'port': 'DDJ-RB'})


class AudioControlChecks(unittest.TestCase):
    def rig(self):
        cls = window_methods({'start_audio', '_audio_action_blocked', 'refresh_audio_devices',
                              '_release_stream', '_maybe_retry_audio'})
        win = cls()
        win._closing = win._audio_busy = win._audio_close_failed = False
        win._recording = win._diagnostic_busy = False
        win._failed_audio_streams = []
        win.stream = win.cue_stream = None
        win.device_journal = DeviceJournal('unused')
        win.midi = SimpleNamespace(_connecting=False, _faulted=False)
        win._apply_status = lambda: None
        win.calls = []
        win._ensure_audio_backend = lambda: win.calls.append('import')
        win._start_audio_once = lambda: win.calls.append('open')
        return win

    def test_closed_busy_and_faulted_windows_never_open(self):
        for flag in ('_closing', '_audio_busy', '_audio_close_failed', '_recording', '_diagnostic_busy'):
            win = self.rig()
            setattr(win, flag, True)
            win.start_audio()
            self.assertEqual(win.calls, [], flag)

    def test_failed_connect_never_retries_on_timer(self):
        win = self.rig()
        def fail():
            win.calls.append('open')
            raise OSError('busy')
        win._start_audio_once = fail
        win.start_audio()
        for at in range(100):
            win._maybe_retry_audio(at)
        self.assertEqual(win.calls, ['import', 'open'])
        self.assertFalse(win._audio_busy)

    def test_stop_failure_still_closes_and_latches_fault(self):
        win = self.rig()
        with scratch() as directory:
            win.device_journal = DeviceJournal(directory)
            def stop():
                raise OSError('stop failed')
            stream = SimpleNamespace(stop=stop, close=lambda: win.calls.append('close'))
            win._release_stream(stream, 'master')
            self.assertTrue(win._audio_close_failed)
            win.start_audio()
            self.assertEqual(win.calls, ['close'])


    def test_scan_and_reconnect_never_steal_an_active_output(self):
        for field in ('stream', 'cue_stream', '_diagnostic_busy', '_recording'):
            win = self.rig()
            setattr(win, field, object())
            win.refresh_audio_devices()
            win.start_audio()
            self.assertEqual(win.calls, [], field)

    def test_log_failure_does_not_abandon_owned_stream(self):
        win = self.rig()
        def no_disk(*args, **kwargs):
            raise OSError('disk offline')
        win.device_journal.write = no_disk
        stream = SimpleNamespace(stop=lambda: win.calls.append('stop'),
                                 close=lambda: win.calls.append('close'))
        win._release_stream(stream, 'master')
        win.start_audio()
        win.refresh_audio_devices()
        self.assertFalse(win._audio_close_failed)
        self.assertEqual(win.calls, ['stop', 'close'])


class FakeMidi:
    available = True
    def __init__(self):
        self.scans = self.opens = 0
        self.fail = False
        self.port = SimpleNamespace(close=lambda: None)
    def input_names(self):
        self.scans += 1
        return ['DDJ-RB']
    def output_names(self):
        return []
    def open_input(self, name, callback):
        self.opens += 1
        self.callback = callback
        if self.fail:
            raise OSError('port busy')
        return self.port


class MidiChecks(unittest.TestCase):
    def rig(self, backend=None):
        namespace = midi_namespace()
        window = SimpleNamespace(_closing=False, _apply_status=lambda: None)
        return namespace, namespace['MidiController'](window, backend=backend)

    def test_construction_poll_and_close_do_not_import_backend(self):
        _, controller = self.rig()
        for at in range(100):
            controller.poll(at)
        controller.close()
        controller.connect()
        self.assertIsNone(controller.backend)

    def test_manual_connection_once_and_no_retry_after_failure(self):
        backend = FakeMidi()
        backend.fail = True
        _, controller = self.rig(backend)
        controller.poll(0)
        self.assertEqual(backend.scans, 0)
        controller.connect()
        for at in range(100):
            controller.poll(at)
        self.assertEqual((backend.scans, backend.opens), (1, 1))
        backend.fail = False
        controller.connect()
        self.assertTrue(controller.connected)
        controller.close()

    def test_stale_callbacks_cannot_survive_disconnect(self):
        backend = FakeMidi()
        _, controller = self.rig(backend)
        controller.connect()
        callback = backend.callback
        controller.disconnect()
        controller.connect()
        callback(('cc', 0, 7, 100))
        self.assertFalse(controller._queue)
        controller.close()

    def test_failed_close_blocks_new_ports(self):
        backend = FakeMidi()
        _, controller = self.rig(backend)
        controller.connect()
        def fail():
            raise OSError('close failed')
        backend.port.close = fail
        controller.disconnect()
        controller.connect()
        self.assertEqual(backend.opens, 1)


    def test_optional_led_log_failure_rolls_back_both_ports_once(self):
        backend = FakeMidi()
        _, controller = self.rig(backend)
        controller.journal = DeviceJournal('unused')
        closed = []
        backend.port.close = lambda: closed.append('input')
        backend.output_names = lambda: ['DDJ-RB']
        backend.open_output = lambda name: SimpleNamespace(close=lambda: closed.append('output'))
        def write(operation, phase, token, **details):
            if (operation, phase) == ('midi.open_output', 'complete'):
                raise OSError('disk full')
        controller.journal.write = write
        controller.connect()
        self.assertFalse(controller.connected)
        self.assertIn('disk full', controller.window._status_fn('en'))
        controller.connect()
        controller.close()
        self.assertEqual(backend.scans, 1)
        self.assertEqual(closed, ['output', 'input'])

    def test_optional_led_driver_error_reports_input_only(self):
        backend = FakeMidi()
        _, controller = self.rig(backend)
        backend.output_names = lambda: ['DDJ-RB']
        def fail(name):
            raise OSError('busy')
        backend.open_output = fail
        controller.connect()
        self.assertTrue(controller.connected)
        self.assertIn('input only', controller.window._status_fn('en'))
        controller.close()

    def test_midi_never_scans_during_diagnosis_or_recording(self):
        backend = FakeMidi()
        _, controller = self.rig(backend)
        for field in ('_diagnostic_busy', '_recording', '_audio_busy', '_audio_close_failed'):
            setattr(controller.window, field, True)
            controller.connect()
            setattr(controller.window, field, False)
        self.assertEqual(backend.scans, 0)


class PackagingChecks(unittest.TestCase):
    def test_smoke_has_no_device_path_and_cli_rejects_before_qt(self):
        smoke = ast.parse((ROOT / 'smoke.py').read_text(encoding='utf-8-sig'))
        self.assertFalse(calls(smoke) & {'query_devices', 'query_hostapis', 'start_audio', 'connect'})
        before_qt = []
        for node in APP.body:
            if isinstance(node, ast.ImportFrom) and node.module.startswith('PySide6'):
                break
            if isinstance(node, ast.If) and '--audio-smoke-test' in ast.unparse(node.test):
                before_qt.append(node)
        with patch.object(sys, 'argv', ['app.py', '--audio-smoke-test', 'unused']):
            with self.assertRaisesRegex(SystemExit, 'suspended'):
                exec(compile(ast.Module(body=before_qt, type_ignores=[]), '<guard>', 'exec'),
                     {'sys': sys, '__name__': '__main__'})

    def test_build_module_does_not_import_midi(self):
        self.assertNotIn('mido', sys.modules)
        self.assertNotIn('rtmidi', sys.modules)
        command = build_config.build_command()
        self.assertIn('--runtime-hook', command)
        self.assertIn(str(ROOT / 'startup_guard.py'), command)
        self.assertIn('MixAble-IsolationCheck', command)

    def test_distribution_build_is_disabled(self):
        with patch.object(build_config.subprocess, 'run') as spawn:
            with self.assertRaises(SystemExit):
                build_config.main([])
            spawn.assert_not_called()

    def test_dependency_check_reads_files_only(self):
        with scratch() as directory:
            root = Path(directory)
            paths = {'mido': 'mido/backends/rtmidi.py',
                     'python-rtmidi': 'rtmidi/_rtmidi' + build_config.EXTENSION_SUFFIXES[0]}
            for name in paths.values():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'not executable: metadata test')
            def distribution(package):
                return SimpleNamespace(files=[paths[package]], locate_file=lambda entry: root / entry)
            build_config.verify_midi_files(distribution)
            (root / paths['python-rtmidi']).unlink()
            with self.assertRaises(RuntimeError):
                build_config.verify_midi_files(distribution)

    def test_runtime_guard_blocks_before_any_backend_can_load(self):
        guard = startup_guard.install()
        try:
            self.assertIs(startup_guard.install(), guard)
            with self.assertRaises(startup_guard.DeviceAccessForbidden):
                __import__('sounddevice')
            report = startup_guard.snapshot()
            self.assertTrue(report['active'])
            self.assertEqual(report['blocked_attempts'], ['sounddevice'])
            self.assertEqual(report['loaded_modules'], [])
        finally:
            sys.meta_path.remove(guard)
            del sys._mixable_device_guard

    def test_runtime_guard_rejects_an_already_loaded_backend(self):
        with patch.dict(sys.modules, {'rtmidi': SimpleNamespace()}):
            with self.assertRaises(startup_guard.DeviceAccessForbidden):
                startup_guard.install()


if __name__ == '__main__':
    unittest.main(verbosity=2)
