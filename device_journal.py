"""Durable, low-frequency device lifecycle records; no hardware imports."""
import json
import os
import time
import uuid
from pathlib import Path


class DeviceJournalError(OSError):
    """A lifecycle record could not be persisted. No more acquisitions."""


class DeviceCleanupError(RuntimeError):
    def __init__(self, resource, error):
        super().__init__('Device cleanup failed after journal write failure: ' + str(error))
        self.resource = resource


class DeviceJournal:
    def __init__(self, directory):
        self.failure = None
        self.operation_error = None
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

    def _record(self, operation, phase, token, details):
        try:
            self.write(operation, phase, token, **details)
        except Exception as error:
            if self.failure is None:
                self.failure = f'{operation}/{phase}: {error}'
            raise DeviceJournalError(self.failure) from error

    def _best_effort(self, operation, phase, token, details):
        try:
            self._record(operation, phase, token, details)
        except DeviceJournalError:
            # The fault stays latched even if the next write succeeds.
            pass

    def release(self, operation, callback, **details):
        """Only for stop/close of owned resources. A full disk cannot skip teardown."""
        token = uuid.uuid4().hex
        self._best_effort(operation, 'begin', token, details)
        try:
            callback()
        except Exception as error:
            self._best_effort(operation, 'error', token, dict(details, error=str(error)))
            if self.failure is not None and self.operation_error is None:
                self.operation_error = f'{operation}: {error}'
            raise
        self._best_effort(operation, 'complete', token, details)

    def run(self, operation, callback, *, cleanup=None, **details):
        """Record intent before acquisition. Never retry, including after log failure."""
        if self.failure is not None:
            raise DeviceJournalError(self.failure)
        token = uuid.uuid4().hex
        self._record(operation, 'begin', token, details)
        try:
            result = callback()
        except Exception as error:
            try:
                self._record(operation, 'error', token, dict(details, error=str(error)))
            except DeviceJournalError as journal_error:
                # Keep the acquisition fault visible in the UI as well as
                # the persistence failure. The latter must still block retries.
                self.operation_error = f'{operation}: {error}'
                raise DeviceJournalError(
                    f'{self.operation_error} (device log: {journal_error})') from journal_error
            raise
        try:
            self._record(operation, 'complete', token, details)
        except DeviceJournalError:
            if cleanup is not None:
                try:
                    self.release(operation + '.rollback_close', lambda: cleanup(result),
                                 parent_token=token, **details)
                except Exception as error:
                    raise DeviceCleanupError(result, error) from error
            raise
        return result
