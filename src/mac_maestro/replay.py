from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .models import (
    ClickAction,
    DoubleClickAction,
    ElementMatch,
    HoverAction,
    PressAction,
    RightClickAction,
    RunTrace,
    ScrollAction,
    TraceEvent,
    TypeAction,
    UIAction,
)
from .runtime import MacMaestro

DriftSeverity = Literal["none", "low", "medium", "high", "critical"]


class ReplayError(Exception):
    """Raised when a trace envelope cannot be replayed safely."""


class VerificationMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    reads: int = Field(ge=0)
    duration_ms: float = Field(ge=0)
    observation_ms: float = Field(ge=0)


class RecordedTrace(RunTrace):
    """Capture optional MCP result fields without changing the runtime's wire format."""

    verification: VerificationMetrics | None = None
    method: Literal["accessibility", "foreground"] | None = None
    point: list[Annotated[float, Field(ge=0, lt=1)]] | None = Field(
        default=None, min_length=2, max_length=2
    )


@dataclass(frozen=True)
class DriftFinding:
    severity: DriftSeverity
    code: str
    message: str
    original: Any = None
    replayed: Any = None


@dataclass(frozen=True)
class TraceDiff:
    ok: bool
    severity: DriftSeverity
    findings: list[DriftFinding] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "severity": self.severity,
            "findings": [
                {
                    "severity": finding.severity,
                    "code": finding.code,
                    "message": finding.message,
                    "original": finding.original,
                    "replayed": finding.replayed,
                }
                for finding in self.findings
            ],
        }


@dataclass(frozen=True)
class ReplayResult:
    original_ok: bool
    replay_ok: bool
    diff: TraceDiff
    trace: RunTrace

    def to_dict(self) -> dict[str, Any]:
        return {
            "original_ok": self.original_ok,
            "replay_ok": self.replay_ok,
            "diff": self.diff.to_dict(),
            "trace": self.trace.model_dump(mode="json"),
        }


class ReplayEngine:
    """Replay MoskvBot trace envelopes against the current UI backend."""

    def __init__(self, maestro: MacMaestro) -> None:
        self.maestro = maestro

    def replay(self, envelope: dict[str, Any], *, dry_run: bool = True) -> ReplayResult:
        original_trace = _extract_trace(envelope)
        actions = _deserialize_actions(envelope)
        replay_trace = self.maestro.run(actions, dry_run=dry_run)
        diff = TraceDiffEngine().compare(original_trace, replay_trace)
        return ReplayResult(
            original_ok=original_trace.ok,
            replay_ok=replay_trace.ok,
            diff=diff,
            trace=replay_trace,
        )


class TraceDiffEngine:
    """Compare recorded decisions and outcomes without replaying the actions."""

    def compare(
        self, original: RunTrace, replayed: RunTrace, *, require_verified: bool = False
    ) -> TraceDiff:
        findings = self._compare_status(original, replayed)
        if require_verified:
            for label, trace in (("before", original), ("after", replayed)):
                if not trace.ok or trace.dry_run or trace.verification_status != "verified":
                    findings.append(
                        DriftFinding(
                            "high",
                            f"{label}_verification_required",
                            f"The {label} run lacks a successful, verified execution.",
                        )
                    )
        bundles = _snapshot_bundles(original) & _snapshot_bundles(replayed)
        if len(original.events) != len(replayed.events):
            findings.append(
                DriftFinding(
                    "medium",
                    "event_count_delta",
                    "Event counts differ.",
                    len(original.events),
                    len(replayed.events),
                )
            )
        for idx, (before, after) in enumerate(zip(original.events, replayed.events, strict=False)):
            findings.extend(self._compare_event(idx, before, after, bundles))
        findings.extend(_compare_candidates(original.candidates, replayed.candidates, bundles))
        severity = _max_severity(findings)
        return TraceDiff(ok=severity in {"none", "low"}, severity=severity, findings=findings)

    @staticmethod
    def _compare_status(original: RunTrace, replayed: RunTrace) -> list[DriftFinding]:
        fields: dict[str, tuple[DriftSeverity, str]] = {
            "ok": ("critical", "One run succeeded and the other failed."),
            "dry_run": ("high", "One run was a preview. It cannot confirm execution."),
            "error_code": ("high", "The runs returned different error codes."),
            "error": ("high", "The recorded error messages differ."),
            "verification_status": ("high", "The runs report different verification outcomes."),
            "may_have_modified": (
                "critical",
                "Only one run reports a possible change. Check the app before retrying.",
            ),
        }
        findings: list[DriftFinding] = []
        for name, (severity, message) in fields.items():
            before, after = getattr(original, name), getattr(replayed, name)
            if before != after:
                findings.append(DriftFinding(severity, f"{name}_mismatch", message, before, after))
        for field_name in ("method", "point"):
            before = getattr(original, field_name, None)
            after = getattr(replayed, field_name, None)
            if before != after:
                findings.append(
                    DriftFinding(
                        "critical",
                        f"visual_{field_name}_mismatch",
                        f"Recorded visual click {field_name} differs.",
                    )
                )
        if (getattr(original, "verification", None) is None) != (
            getattr(replayed, "verification", None) is None
        ):
            findings.append(
                DriftFinding(
                    "medium",
                    "verification_check_mismatch",
                    "Only one run recorded a click verification check.",
                )
            )
        return findings

    @staticmethod
    def _compare_event(
        idx: int, original: TraceEvent, replayed: TraceEvent, bundles: set[str]
    ) -> list[DriftFinding]:
        findings: list[DriftFinding] = []
        for name in ("phase", "action_index", "action_kind"):
            before, after = getattr(original, name), getattr(replayed, name)
            if before != after:
                findings.append(
                    DriftFinding(
                        "high",
                        f"{name}_mismatch",
                        f"Event {idx} has a different {name.replace('_', ' ')}.",
                        before,
                        after,
                    )
                )

        left, right = original.payload, replayed.payload
        for key, severity in _EVENT_FIELDS.items():
            if (
                left.get(key) != right.get(key)
                or (key in left) != (key in right)
                or isinstance(left.get(key), bool) != isinstance(right.get(key), bool)
            ):
                findings.append(
                    DriftFinding(
                        severity,
                        f"event_{key}_mismatch",
                        f"Event {idx} differs in {key.replace('_', ' ')}.",
                    )
                )
        if _identity(left, bundles) != _identity(right, bundles):
            findings.append(
                DriftFinding(
                    "critical",
                    "matched_element_drift",
                    f"Event {idx} matched a different control.",
                    left.get("element_id"),
                    right.get("element_id"),
                )
            )
        for score in ("confidence", "score"):
            if score in left or score in right:
                findings.extend(
                    _compare_confidence(left.get(score), right.get(score), f"Event {idx}")
                )
        if "candidates" in left or "candidates" in right:
            findings.extend(
                _compare_candidates(
                    left.get("candidates"), right.get("candidates"), bundles, f"Event {idx} "
                )
            )
        return findings


def _extract_trace(envelope: dict[str, Any]) -> RunTrace:
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        raise ReplayError("Invalid envelope: missing payload object")
    raw_trace = payload.get("trace")
    if not isinstance(raw_trace, dict):
        raise ReplayError("Invalid envelope: missing payload.trace object")
    return RunTrace(**raw_trace)


def _deserialize_actions(envelope: dict[str, Any]) -> list[UIAction]:
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        raise ReplayError("Invalid envelope: missing payload object")
    raw_actions = payload.get("actions")
    if not isinstance(raw_actions, list):
        raise ReplayError("Invalid envelope: missing payload.actions list")

    actions: list[UIAction] = []
    for raw in raw_actions:
        if not isinstance(raw, dict):
            raise ReplayError("Invalid action: expected object")
        kind = raw.get("kind")
        if kind == "click":
            actions.append(ClickAction(**raw))
        elif kind == "double_click":
            actions.append(DoubleClickAction(**raw))
        elif kind == "right_click":
            actions.append(RightClickAction(**raw))
        elif kind == "hover":
            actions.append(HoverAction(**raw))
        elif kind == "scroll":
            actions.append(ScrollAction(**raw))
        elif kind == "type":
            actions.append(TypeAction(**raw))
        elif kind == "press":
            actions.append(PressAction(**raw))
        else:
            raise ReplayError(f"Unknown action kind: {kind!r}")
    return actions


_EVENT_FIELDS: dict[str, DriftSeverity] = {
    "bundle_id": "critical",
    "verification_status": "high",
    "error_code": "high",
    "may_have_modified": "critical",
    "dry_run": "high",
    "key_code": "high",
    "modifiers": "high",
    "chars": "high",
    "direction": "high",
    "amount": "high",
    "policy": "high",
    "threshold": "medium",
}


def _snapshot_bundles(trace: RunTrace) -> set[str]:
    return {
        bundle
        for event in trace.events
        if event.phase == "snapshot" and isinstance(bundle := event.payload.get("bundle_id"), str)
    }


def _element_key(value: object, bundles: set[str]) -> object:
    # Only the native AX backend gives a fresh generation to each snapshot.
    if isinstance(value, str):
        parts = value.split(":", 2)
        if (
            len(parts) == 3
            and parts[0] in bundles
            and re.fullmatch(r"[0-9]+", parts[1])
            and re.fullmatch(r"root(?:/[0-9]+)*", parts[2])
        ):
            return parts[0], parts[2]
    return value


def _identity(match: ElementMatch | dict[str, object], bundles: set[str]) -> tuple[object, ...]:
    if isinstance(match, ElementMatch):
        node = match.node
        return (
            _element_key(match.element_id, bundles),
            _element_key(node.element_id, bundles),
            node.role,
            node.subrole,
            node.title,
            node.description,
        )
    ident = _element_key(match.get("element_id"), bundles)
    raw = match.get("node")
    if not isinstance(raw, dict):
        return (ident,)
    return (
        ident,
        _element_key(raw.get("element_id"), bundles),
        raw.get("role"),
        raw.get("subrole"),
        raw.get("title"),
        raw.get("description"),
    )


def _compare_confidence(before: object, after: object, context: str) -> list[DriftFinding]:
    if not (
        isinstance(before, int | float)
        and not isinstance(before, bool)
        and 0 <= before <= 1
        and isinstance(after, int | float)
        and not isinstance(after, bool)
        and 0 <= after <= 1
    ):
        return [
            DriftFinding("high", "confidence_unavailable", f"{context} lacks valid confidence.")
        ]
    # Compare decimal scores as written, including the 1.0 -> 0.8 boundary.
    delta = abs(Decimal(str(before)) - Decimal(str(after)))
    if delta < Decimal("0.05"):
        return []
    severity: DriftSeverity = "high" if delta >= Decimal("0.2") else "low"
    return [
        DriftFinding(
            severity,
            f"confidence_drift_{severity}",
            f"{context} confidence changed.",
            before,
            after,
        )
    ]


def _compare_candidates(
    original: object, replayed: object, bundles: set[str], context: str = "Run "
) -> list[DriftFinding]:
    if not isinstance(original, list) or not isinstance(replayed, list):
        return [DriftFinding("high", "candidates_unavailable", f"{context}lost its candidates.")]
    if len(original) != len(replayed):
        return [
            DriftFinding(
                "medium",
                "candidate_count_delta",
                f"{context}candidate counts differ.",
                len(original),
                len(replayed),
            )
        ]
    findings: list[DriftFinding] = []
    for rank, (before, after) in enumerate(zip(original, replayed, strict=True), start=1):
        if (
            not isinstance(before, ElementMatch | dict)
            or not isinstance(after, ElementMatch | dict)
            or _identity(before, bundles) != _identity(after, bundles)
        ):
            findings.append(
                DriftFinding("medium", "candidate_drift", f"{context}candidate {rank} changed.")
            )
            break
        findings.extend(
            _compare_confidence(
                before.confidence if isinstance(before, ElementMatch) else before.get("confidence"),
                after.confidence if isinstance(after, ElementMatch) else after.get("confidence"),
                f"{context}candidate {rank}",
            )
        )
    return findings


def _max_severity(findings: list[DriftFinding]) -> DriftSeverity:
    if not findings:
        return "none"
    order: dict[DriftSeverity, int] = {
        "none": 0,
        "low": 1,
        "medium": 2,
        "high": 3,
        "critical": 4,
    }
    return max((finding.severity for finding in findings), key=lambda item: order[item])
