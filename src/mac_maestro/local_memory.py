"""Optional, local-only receipts. Memory never supplies an action or an approval."""

from __future__ import annotations

import os
import re
import sqlite3
import stat
from collections.abc import Callable, Mapping
from contextlib import closing
from importlib import import_module
from pathlib import Path
from typing import Protocol

_APP_ID = 0x4D4D4358
_EVENT_TYPE = "mac_maestro.step.v1"
_EVENTS = ("approved", "cancelled", "verified", "stopped")
_RUN = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")
_RECIPE = re.compile(r"[0-9a-f]{64}")
_STORAGE_ERRORS = (sqlite3.Error, OSError, TypeError, ValueError, OverflowError)


class CortexError(RuntimeError):
    """Stop the workflow if the requested ledger cannot be trusted or written."""


class _Checkpoint(Protocol):
    entries: int


class _Ledger(Protocol):
    def get_checkpoint(self) -> _Checkpoint: ...

    def append_event(
        self, event: object, *, precondition: Callable[[], None]
    ) -> Mapping[str, object]: ...

    def query_events(
        self, *, event_type: str, skill_id: str, limit: int
    ) -> list[dict[str, object]]: ...


def _check_path(path: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        file = path.with_name(path.name + suffix)
        try:
            info = file.lstat()
        except FileNotFoundError:
            if suffix:
                continue
            raise CortexError("Missing local memory file.") from None
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise CortexError("Expected a private, unlinked local memory file.")


def _prepare(path: Path, create: bool) -> bool:
    if create:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = path.parent.stat()
    if directory.st_uid != os.getuid() or directory.st_mode & 0o022:
        raise CortexError("Use a personal directory without shared write access.")
    if create and not path.exists():
        # SQLite inherits the main file permissions when creating WAL sidecars.
        for suffix in ("-wal", "-shm", "-journal"):
            if os.path.lexists(path.with_name(path.name + suffix)):
                raise CortexError("Orphaned SQLite sidecars require review.")
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        return True
    _check_path(path)
    # Reject foreign databases before the upstream constructor can migrate them.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA application_id").fetchone() != (_APP_ID,):
            raise CortexError("Unrecognized local memory file.")
        db.execute("SELECT seq FROM cortex_ledger LIMIT 0")
    return False


def _check_recipe(recipe_id: str) -> None:
    if not isinstance(recipe_id, str) or not _RECIPE.fullmatch(recipe_id):
        raise CortexError("Invalid recipe digest.")


class CortexMemory:
    def __init__(self, path: Path, *, create: bool = True) -> None:
        self._path = path.absolute()
        try:
            api = import_module("babylon60.bft.cortex_persist_ledger")
            self._event: Callable[..., object] = api.CortexEvent
            backend = api.CortexPersistLedger
            if not all(
                callable(getattr(backend, name, None))
                for name in ("append_event", "get_checkpoint", "query_events")
            ):
                raise CortexError("Incompatible local CORTEX ledger.")
        except (ImportError, AttributeError):
            raise CortexError("Install the local CORTEX ledger before enabling memory.") from None
        try:
            fresh = _prepare(self._path, create)
            self._ledger: _Ledger | None = backend(self._path)
            if fresh:
                with closing(sqlite3.connect(self._path)) as db:
                    db.execute(f"PRAGMA application_id = {_APP_ID}")
            self.verify()
        except _STORAGE_ERRORS:
            raise CortexError("Cannot initialize local memory.") from None

    def _active(self) -> _Ledger:
        if self._ledger is None:
            raise CortexError("Local memory is closed.")
        _check_path(self._path)
        return self._ledger

    def verify(self) -> int:
        try:
            # get_checkpoint verifies the chain and obtains the count in one snapshot.
            count = self._active().get_checkpoint().entries
        except _STORAGE_ERRORS:
            raise CortexError("Local memory verification failed.") from None
        if type(count) is not int or count < 0:
            raise CortexError("Invalid local checkpoint.")
        return count

    def _before_write(self) -> None:
        # The upstream transaction invokes this under its SQLite writer lock.
        self.verify()

    def append(self, *, run_id: str, recipe_id: str, step: int, event: str) -> None:
        _check_recipe(recipe_id)
        if (
            not isinstance(run_id, str)
            or not _RUN.fullmatch(run_id)
            or type(step) is not int
            or not 1 <= step <= 8
            or not isinstance(event, str)
            or event not in _EVENTS
        ):
            raise CortexError("Invalid local receipt.")
        try:
            ledger = self._active()
            record = self._event(
                event_type=_EVENT_TYPE,
                payload={"run_id": run_id, "skill_id": recipe_id, "step": step, "status": event},
                cortex_taint="untrusted_data",
                agent_id="mac-maestro",
                domain="localhost",
            )
            result = ledger.append_event(record, precondition=self._before_write)
        except _STORAGE_ERRORS:
            raise CortexError("Cannot append local receipt.") from None
        if result.get("status") not in ("C5_PERMANENT", "DUPLICATE_IGNORED"):
            raise CortexError("Local receipt was not confirmed.")

    def recent(self, recipe_id: str) -> tuple[str, ...]:
        _check_recipe(recipe_id)
        self.verify()
        try:
            rows = self._active().query_events(event_type=_EVENT_TYPE, skill_id=recipe_id, limit=8)
        except _STORAGE_ERRORS:
            raise CortexError("Cannot read local receipts.") from None
        states: list[str] = []
        for row in rows:
            payload = row.get("payload")
            status = payload.get("status") if isinstance(payload, dict) else None
            if not isinstance(status, str) or status not in _EVENTS:
                raise CortexError("Unexpected local receipt status.")
            states.append(status)
        return tuple(states)

    def close(self) -> None:
        # The synchronous ledger owns a separate, scoped connection per operation.
        self._ledger = None
