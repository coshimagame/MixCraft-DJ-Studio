"""Durable, low-frequency device lifecycle records; no hardware imports."""
import json
import os
import time
import uuid
from pathlib import Path


class DeviceCleanupError(RuntimeError):
    def __init__(self, resource, error):
        super().__init__('Device cleanup failed after journal write failure: ' + str(error))
        self.resource = resource


class DeviceJournal:
    def __init__(self, directory):
        self.directory = directory  # callable permits test/profile redirection

    def write(self, operation, phase, token, **details):
        directory = self.directory() if callable(self.directory) else self.directory
        path = Path(directory) / 'device-lifecycle.jsonl'
        path.parent.mkdir(parents=True, exist_ok=True)
        record = dict(at=time.time(), monotonic=time.monotonic(),
                      pid=os.getpid(), operation=operation, phase=phase,
                      token=token, **details)
        with path.open('a', encoding='utf-8') as file:
            file.write(json.dumps(record, ensure_ascii=False) + '\n')
            file.flush()
            os.fsync(file.fileno())

    def run(self, operation, callback, *, cleanup=None, **details):
        """Persist intent before touching a driver. Never retry the callback.

        Factory calls provide cleanup so a failed completion write cannot lose
        the newly acquired resource. Stop/close are separate calls at the owner.
        """
        token = uuid.uuid4().hex
        self.write(operation, 'begin', token, **details)
        try:
            result = callback()
        except Exception as error:
            try:
                self.write(operation, 'error', token, error=str(error), **details)
            except OSError:
                pass
            raise
        try:
            self.write(operation, 'complete', token, **details)
        except OSError:
            if cleanup is not None:
                try:
                    cleanup(result)
                except Exception as error:
                    raise DeviceCleanupError(result, error) from error
            raise
        return result
