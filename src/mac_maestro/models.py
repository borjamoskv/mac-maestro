from __future__ import annotations

import json
import math
from collections.abc import Sequence
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field

VerificationStatus = Literal["verified", "unverified", "failed", "not_applicable"]
TracePhase = Literal["snapshot", "match", "safety", "execute", "result", "error"]


class ActionOutcome(BaseModel):
    verification_status: VerificationStatus = "unverified"
    may_have_modified: bool = True


class KeyModifier(StrEnum):
    COMMAND = "command"
    SHIFT = "shift"
    OPTION = "option"
    CONTROL = "control"


class AXNodeSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    element_id: str
    role: str
    subrole: str | None = None
    title: str | None = None
    description: str | None = None
    value: str | None = None
    enabled: bool = True
    visible: bool = True
    focused: bool = False
    actions: list[str] = Field(default_factory=list)
    value_settable: bool = False
    truncated: bool = False
    children: list[AXNodeSnapshot] = Field(default_factory=list)


class ElementSelector(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: str | None = None
    subrole: str | None = None
    title: str | None = None
    description: str | None = None
    value: str | None = None
    contains_text: str | None = None
    enabled: bool | None = True
    visible: bool | None = True


class ElementMatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    element_id: str
    confidence: float = Field(ge=0.0, le=1.0)
    reasons: list[str] = Field(default_factory=list)
    node: AXNodeSnapshot


class ClickAction(ElementSelector):
    kind: Literal["click"] = "click"


class DoubleClickAction(ElementSelector):
    kind: Literal["double_click"] = "double_click"


class RightClickAction(ElementSelector):
    kind: Literal["right_click"] = "right_click"


class HoverAction(ElementSelector):
    kind: Literal["hover"] = "hover"


class ScrollAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["scroll"] = "scroll"
    direction: Literal["up", "down", "left", "right"] = "down"
    amount: int = 3
    target: ElementSelector | None = None


class TypeAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["type"] = "type"
    text: str
    clear_first: bool = False
    target: ElementSelector | None = None


class PressAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["press"] = "press"
    key_code: int
    modifiers: list[KeyModifier] = Field(default_factory=list)


UIAction = (
    ClickAction
    | DoubleClickAction
    | RightClickAction
    | HoverAction
    | ScrollAction
    | TypeAction
    | PressAction
)


class TraceEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    phase: TracePhase
    action_index: int
    action_kind: str
    message: str
    payload: dict[str, object] = Field(default_factory=dict)


class RunTrace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    dry_run: bool = False
    error: str | None = None
    error_code: str | None = None
    verification_status: VerificationStatus = "not_applicable"
    may_have_modified: bool = False
    events: list[TraceEvent] = Field(default_factory=list)
    candidates: list[ElementMatch] = Field(default_factory=list)

    def to_json(self) -> str:
        return self.model_dump_json(indent=2)

    def to_ndjson(self) -> str:
        """Store run metadata and candidates once, followed by one line per event."""
        header = self.model_dump(mode="json", exclude={"events"})
        header.update(type="trace_start", event_count=len(self.events))
        lines = [json.dumps(header, allow_nan=False)]
        for event in self.events:
            lines.append(json.dumps(event.model_dump(mode="json"), allow_nan=False))
        lines.append(json.dumps({"type": "trace_end", "ok": self.ok}))
        return "\n".join(lines)

    @classmethod
    def from_ndjson(cls, text: str) -> Self:
        """Read one complete run. Older writers omitted the count and candidates."""
        lines = text.strip().split("\n")
        if len(lines) < 2:
            raise ValueError("Incomplete trace")
        header = decode_trace_record(lines[0])
        footer = decode_trace_record(lines[-1])
        if header.pop("type", None) != "trace_start" or "events" in header:
            raise ValueError("Invalid trace header")
        if (
            set(footer) != {"type", "ok"}
            or footer["type"] != "trace_end"
            or footer["ok"] is not header.get("ok")
        ):
            raise ValueError("Trace footer does not match header")
        count = header.pop("event_count", len(lines) - 2)
        if type(count) is not int or count != len(lines) - 2:
            raise ValueError("Trace event count does not match header")
        events = [decode_trace_record(line) for line in lines[1:-1]]
        if "candidates" not in header:
            # Legacy emit_candidates runs also stored each ranked set in a match event.
            recovered: list[object] = []
            for event in events:
                payload = event.get("payload")
                if (
                    event.get("phase") == "match"
                    and isinstance(payload, dict)
                    and payload.get("policy") == "emit_candidates"
                ):
                    if not isinstance(payload.get("candidates"), list):
                        raise ValueError("Missing ranked candidates")
                    recovered.extend(payload["candidates"])
            header["candidates"] = recovered
        header["events"] = events
        return cls.model_validate(header, strict=True)


def decode_trace_record(text: str) -> dict[str, object]:
    """Prevent ambiguous JSON from masking a recorded outcome."""

    def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Duplicate trace field")
        return fields

    def finite_number(token: str) -> float:
        value = float(token)
        if not math.isfinite(value):
            raise ValueError("Non-finite trace number")
        return value

    record = json.loads(
        text,
        object_pairs_hook=unique_fields,
        parse_float=finite_number,
        parse_constant=finite_number,
    )
    if not isinstance(record, dict):
        raise ValueError("Expected a trace object")
    return record


def walk_nodes(root: AXNodeSnapshot) -> Sequence[AXNodeSnapshot]:
    result: list[AXNodeSnapshot] = []

    def _walk(node: AXNodeSnapshot) -> None:
        result.append(node)
        for child in node.children:
            _walk(child)

    _walk(root)
    return result


AXNodeSnapshot.model_rebuild()
