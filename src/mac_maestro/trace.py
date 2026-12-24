from __future__ import annotations

import hashlib
import json
from typing import Any

from .models import (
    ActionOutcome,
    AXNodeSnapshot,
    ElementMatch,
    RunTrace,
    TraceEvent,
    TracePhase,
    VerificationStatus,
)


class TraceCollector:
    def __init__(self, dry_run: bool = False) -> None:
        self._events: list[TraceEvent] = []
        self._dry_run = dry_run
        self._candidates: list[ElementMatch] = []
        self.last_snapshot: AXNodeSnapshot | None = None
        self._verification_status: VerificationStatus = "not_applicable"
        self._may_have_modified = False

    def add(
        self,
        *,
        phase: TracePhase,
        action_index: int,
        action_kind: str,
        message: str,
        payload: dict[str, object] | None = None,
    ) -> None:
        event = TraceEvent(
            phase=phase,
            action_index=action_index,
            action_kind=action_kind,
            message=message,
            payload=payload or {},
        )
        self._events.append(event)

    def set_snapshot(self, snapshot: AXNodeSnapshot) -> None:
        """Store the most recent AX snapshot for matcher access."""
        self.last_snapshot = snapshot

    def record_candidates(self, candidates: list[ElementMatch]) -> None:
        """Store candidate set for emit_candidates policy."""
        self._candidates.extend(candidates)

    def success(self) -> RunTrace:
        return RunTrace(
            ok=True,
            dry_run=self._dry_run,
            events=self._events,
            candidates=self._candidates,
            verification_status=self._verification_status,
            may_have_modified=self._may_have_modified,
        )

    def record_outcome(self, outcome: ActionOutcome) -> None:
        self._may_have_modified |= outcome.may_have_modified
        if self._verification_status != "unverified":
            self._verification_status = outcome.verification_status

    def failure(
        self,
        error: str | None = None,
        *,
        error_code: str | None = None,
        verification_status: VerificationStatus = "not_applicable",
        may_have_modified: bool = False,
    ) -> RunTrace:
        modified = self._may_have_modified or may_have_modified
        if modified and verification_status == "not_applicable":
            verification_status = "unverified"
        return RunTrace(
            ok=False,
            dry_run=self._dry_run,
            error=error,
            events=self._events,
            candidates=self._candidates,
            error_code=error_code,
            verification_status=verification_status,
            may_have_modified=modified,
        )


def stable_hash(payload: dict[str, Any]) -> str:
    """SHA-256 of canonical JSON, shared by trace writers and the offline diff tool."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
