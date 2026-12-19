from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from mac_maestro.local_memory import CortexError, CortexMemory

_RECIPE = "a" * 64
_OTHER = "b" * 64


def _api() -> Mock:
    api = Mock()
    ledger = api.CortexPersistLedger.return_value
    ledger.get_checkpoint.return_value = SimpleNamespace(entries=0)
    ledger.append_event.return_value = {"status": "C5_PERMANENT"}
    return api


def test_missing_backend_never_creates_a_fallback(tmp_path: Path) -> None:
    db = tmp_path / "memory.db"
    with (
        patch("mac_maestro.local_memory.import_module", side_effect=ImportError),
        pytest.raises(CortexError, match="Install"),
    ):
        CortexMemory(db)
    assert not db.exists()


def test_verification_does_not_initialize_missing_or_foreign_files(tmp_path: Path) -> None:
    db = tmp_path / "memory.db"
    api = _api()
    with patch("mac_maestro.local_memory.import_module", return_value=api):
        with pytest.raises(CortexError):
            CortexMemory(db, create=False)
        assert not db.exists()
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE unrelated(n INTEGER)")
        db.chmod(0o600)
        before = db.read_bytes()
        with pytest.raises(CortexError):
            CortexMemory(db)
        assert db.read_bytes() == before
    api.CortexPersistLedger.assert_not_called()


def test_symlinks_hardlinks_and_leftover_sidecars_prevent_opening(tmp_path: Path) -> None:
    db = tmp_path / "memory.db"
    target = tmp_path / "target"
    target.touch(mode=0o600)
    api = _api()
    with patch("mac_maestro.local_memory.import_module", return_value=api):
        db.symlink_to(target)
        with pytest.raises(CortexError):
            CortexMemory(db)
        db.unlink()
        db.hardlink_to(target)
        with pytest.raises(CortexError):
            CortexMemory(db)
        db.unlink()
        (tmp_path / "memory.db-wal").symlink_to(target)
        with pytest.raises(CortexError):
            CortexMemory(db)
    api.CortexPersistLedger.assert_not_called()
    assert not db.exists()
    assert target.read_bytes() == b""


def test_receipts_accept_only_bounded_identifiers_and_closed_statuses(tmp_path: Path) -> None:
    api = _api()
    run = uuid4().hex
    with patch("mac_maestro.local_memory.import_module", return_value=api):
        memory = CortexMemory(tmp_path / "data" / "receipt.db")
    for run_id, recipe_id, step, event in [
        ("raw intent", _RECIPE, 1, "approved"),
        ("0" * 32, _RECIPE, 1, "approved"),
        (run, "private window title", 1, "approved"),
        (run, _RECIPE, True, "verified"),
        (run, _RECIPE, 0, "verified"),
        (run, _RECIPE, 9, "verified"),
        (run, _RECIPE, 1, "verified\nfree text"),
    ]:
        with pytest.raises(CortexError):
            memory.append(run_id=run_id, recipe_id=recipe_id, step=step, event=event)
    api.CortexEvent.assert_not_called()
    memory.append(run_id=run, recipe_id=_RECIPE, step=8, event="cancelled")
    assert api.CortexEvent.call_args.kwargs["payload"] == {
        "run_id": run,
        "skill_id": _RECIPE,
        "step": 8,
        "status": "cancelled",
    }
    api.CortexPersistLedger.return_value.append_event.call_args.kwargs["precondition"]()
    memory.close()
    with pytest.raises(CortexError, match="closed"):
        memory.verify()


def test_read_back_never_returns_unreviewed_content(tmp_path: Path) -> None:
    api = _api()
    ledger = api.CortexPersistLedger.return_value
    with patch("mac_maestro.local_memory.import_module", return_value=api):
        memory = CortexMemory(tmp_path / "memory.db")
    ledger.query_events.return_value = [{"payload": {"status": "stopped"}}]
    assert memory.recent(_RECIPE) == ("stopped",)
    ledger.query_events.return_value = [{"payload": {"status": "new instruction"}}]
    with pytest.raises(CortexError, match="status"):
        memory.recent(_RECIPE)
    ledger.get_checkpoint.side_effect = ValueError("private content in backend error")
    with pytest.raises(CortexError, match="verification failed") as error:
        memory.recent(_RECIPE)
    assert "private content" not in str(error.value)
    assert ledger.query_events.call_count == 2


def test_actual_ledger_reopens_deduplicates_and_filters_offline(tmp_path: Path) -> None:
    db = tmp_path / "memory.db"
    with (
        patch("socket.socket.connect", side_effect=AssertionError("network disabled")),
        patch("socket.getaddrinfo", side_effect=AssertionError("DNS disabled")),
        patch.dict(os.environ, {"OPENAI_API_KEY": "sentinel-must-not-be-logged"}),
    ):
        pytest.importorskip("babylon60.bft.cortex_persist_ledger")
        memory = CortexMemory(db)
        assert memory.verify() == 0
        run = uuid4().hex
        for step in range(1, 6):
            for event in ("approved", "verified", "verified"):
                memory.append(run_id=run, recipe_id=_RECIPE, step=step, event=event)
        memory.append(run_id=run, recipe_id=_OTHER, step=1, event="stopped")
        memory.close()
        reopened = CortexMemory(db, create=False)
        assert reopened.verify() == 11
        assert reopened.recent(_RECIPE) == ("verified", "approved") * 4
        assert reopened.recent(_OTHER) == ("stopped",)
        reopened.close()
    assert db.stat().st_mode & 0o777 == 0o600
    assert b"sentinel-must-not-be-logged" not in db.read_bytes()
    with closing(sqlite3.connect(db)) as conn:
        raw = conn.execute("SELECT payload_json FROM cortex_ledger ORDER BY seq LIMIT 1").fetchone()
        assert json.loads(raw[0]) == {
            "run_id": run,
            "skill_id": _RECIPE,
            "step": 1,
            "status": "approved",
        }


def test_actual_damaged_ledger_blocks_new_actions(tmp_path: Path) -> None:
    pytest.importorskip("babylon60.bft.cortex_persist_ledger")
    db = tmp_path / "memory.db"
    memory = CortexMemory(db)
    run = uuid4().hex
    memory.append(run_id=run, recipe_id=_RECIPE, step=1, event="verified")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE sqlite_sequence SET seq=3 WHERE name='cortex_ledger'")
    with pytest.raises(CortexError):
        memory.append(run_id=run, recipe_id=_RECIPE, step=2, event="approved")
    memory.close()
    with pytest.raises(CortexError):
        CortexMemory(db, create=False)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM cortex_ledger").fetchone() == (1,)
