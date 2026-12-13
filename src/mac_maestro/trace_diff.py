"""Compare saved traces without creating a backend or dispatching an action."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pydantic import BaseModel, Field

from .models import AXNodeSnapshot, ElementMatch, VerificationStatus, decode_trace_record
from .moskvbot import _stable_hash
from .replay import RecordedTrace, TraceDiffEngine

# A backend may put arbitrary text in error_code. Only report known action failures.
_REPORTED_ERRORS = {
    "action_in_progress",
    "ax_timeout",
    "confidence_below_threshold",
    "element_ambiguous",
    "element_not_found",
    "element_stale",
    "focus_changed",
    "focus_unavailable",
    "precondition_failed",
    "target_process_changed",
    "target_process_unavailable",
    "unsupported_in_background",
    "verification_failed",
    "verification_timeout",
    "verification_unavailable",
    "visual_click_uncertain",
    "visual_snapshot_stale",
    "visual_window_mismatch",
}


class _EventFields(BaseModel):
    """Validate known evidence while leaving custom event data untouched."""

    verification_status: VerificationStatus = "not_applicable"
    may_have_modified: bool = False
    dry_run: bool = False
    error_code: str | None = None
    bundle_id: str = ""
    element_id: str | None = None
    node: AXNodeSnapshot | None = None
    confidence: float = Field(default=0, ge=0, le=1)
    score: float = Field(default=0, ge=0, le=1)
    candidates: list[ElementMatch] = Field(default_factory=list)


def _check_candidates(candidates: list[ElementMatch]) -> None:
    if any(match.element_id != match.node.element_id for match in candidates):
        raise ValueError("Candidate and snapshot identity disagree")


def read_trace(text: str) -> RecordedTrace:
    """Accept an exported run, an MCP click result or one sealed MoskvBot trace."""
    try:
        record = decode_trace_record(text)
    except json.JSONDecodeError:
        run = RecordedTrace.from_ndjson(text)
    else:
        run = _read_result(record)
    if run.ok and (run.error or run.error_code):
        raise ValueError("A successful run cannot report an error")
    if run.verification is not None:
        if run.verification.observation_ms > run.verification.duration_ms:
            raise ValueError("Observation exceeds the recorded duration")
        if run.verification_status == "verified" and run.verification.reads < 2:
            raise ValueError("Verified clicks require an initial and a final reading")
    _check_candidates(run.candidates)
    for event in run.events:
        fields = _EventFields.model_validate(event.payload, strict=True)
        if fields.node is not None and fields.element_id != fields.node.element_id:
            raise ValueError("Match and snapshot identity disagree")
        _check_candidates(fields.candidates)
    return run


def _read_result(record: dict[str, object]) -> RecordedTrace:
    if "structuredContent" in record:
        result = record["structuredContent"]
        if not isinstance(result, dict):
            raise ValueError("Missing MCP result")
        if "isError" in record and (
            not isinstance(record["isError"], bool) or record["isError"] == result.get("ok")
        ):
            raise ValueError("Inconsistent MCP result")
        record = result
    elif record.get("schema") == "mac-maestro.moskvbot.trace.v1":
        payload = record.get("payload")
        if not isinstance(payload, dict) or record.get("payload_hash") != _stable_hash(payload):
            raise ValueError("Invalid trace envelope")
        trace = payload.get("trace")
        if (
            not isinstance(trace, dict)
            or record.get("ok") is not trace.get("ok")
            or record.get("dry_run") is not trace.get("dry_run")
        ):
            raise ValueError("Envelope and trace disagree")
        record = trace

    if "events" not in record and not (
        record.get("method") is not None
        and "verification_status" in record
        and "may_have_modified" in record
    ):
        raise ValueError("Expected a run trace or a visual click result")
    return RecordedTrace.model_validate(record, strict=True)


def _summary(trace: RecordedTrace) -> dict[str, object]:
    error = trace.error_code
    return {
        "ok": trace.ok,
        "dry_run": trace.dry_run,
        "error_code": error if error is None or error in _REPORTED_ERRORS else "other",
        "verification_status": trace.verification_status,
        "may_have_modified": trace.may_have_modified,
        "has_verification_metrics": trace.verification is not None,
        "has_match_identity": any(
            e.phase == "match" and e.payload.get("element_id") for e in trace.events
        ),
        "method": trace.method,
        "event_count": len(trace.events),
        "candidate_count": len(trace.candidates),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mac-maestro-diff",
        description="Compare two saved traces or MCP click results without replaying actions.",
        epilog="Returns 0 on a match, 1 on a failed comparison and 2 on invalid input.",
    )
    parser.add_argument(
        "--require-verified",
        action="store_true",
        help="Require a successful, verified execution on both sides. Dry runs fail this check.",
    )
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args(argv)
    traces: list[RecordedTrace] = []
    for label, path in (("before", args.before), ("after", args.after)):
        try:
            traces.append(read_trace(path.read_text(encoding="utf-8")))
        except OSError:
            print(f"Cannot read the {label} file.", file=sys.stderr)
            return 2
        except (ValueError, RecursionError, OverflowError):
            # Validation errors can include the user's raw AX values and file contents.
            print(f"Invalid or incomplete {label} trace.", file=sys.stderr)
            return 2

    before, after = traces
    diff = TraceDiffEngine().compare(before, after, require_verified=args.require_verified)
    report = {
        "ok": diff.ok,
        "severity": diff.severity,
        "require_verified": args.require_verified,
        "before": _summary(before),
        "after": _summary(after),
        "findings": [
            {"code": f.code, "severity": f.severity, "message": f.message} for f in diff.findings
        ],
    }
    print(json.dumps(report, indent=2))
    return 0 if diff.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
