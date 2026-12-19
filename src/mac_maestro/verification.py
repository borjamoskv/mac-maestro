"""One precondition and a bounded, read-only observation after a single click."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable
from typing import Any

from .errors import MacMaestroError
from .models import ElementSelector

_SELECTOR_KEYS = ("role", "title", "description")
VERIFY_SCHEMA = {
    "type": "object",
    "description": "Observe one AXValue transition in the clicked window. Never repeats the click.",
    "properties": {
        "target": {
            "type": "object",
            "properties": {key: {"type": "string", "pattern": r"\S"} for key in _SELECTOR_KEYS},
            "minProperties": 1,
            "additionalProperties": False,
        },
        "from_value": {"type": "string"},
        "to_value": {"type": "string"},
        "timeout_ms": {"type": "integer", "minimum": 1, "maximum": 10000, "default": 2000},
    },
    "required": ["target", "from_value", "to_value"],
    "additionalProperties": False,
}


class ClickVerification:
    """The AX backend binds a reader to the actual dispatch window, never the active app."""

    def __init__(self, spec: dict[str, Any]) -> None:
        self.target = ElementSelector(**spec["target"], enabled=None)
        self.initial: str = spec["from_value"]
        self.expected: str = spec["to_value"]
        if self.initial == self.expected:
            raise MacMaestroError("Expected a change in AXValue.", code="invalid_arguments")
        self.timeout = int(spec.get("timeout_ms", 2000)) / 1000
        self.before_press: Callable[[], None] | None = None
        self._reader: Callable[[], str] | None = None
        self._start = time.monotonic()
        self._deadline = math.inf
        self._reads = 0

    def bind(self, reader: Callable[[], str]) -> None:
        self._reads += 1
        if reader() != self.initial:
            raise MacMaestroError("Initial AXValue did not match.", code="precondition_failed")
        self._reader = reader

    def metrics(self) -> dict[str, int | float]:
        return {
            "reads": self._reads,
            "duration_ms": round((time.monotonic() - self._start) * 1000, 2),
        }

    def remaining(self) -> float:
        """Bound each native read once the post-click observation has started."""
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise MacMaestroError(
                "Expected AXValue was not observed in time. Do not retry.",
                code="verification_timeout",
            )
        return remaining

    async def finish(self, payload: dict[str, Any]) -> None:
        # A bound reader retains the AX backend, including its window and snapshot.
        reader, self._reader = self._reader, None
        observation_ms = 0.0
        if payload["ok"]:
            started = time.monotonic()
            try:
                await self._observe(reader)
            except MacMaestroError as exc:
                payload.update(
                    ok=False,
                    error=str(exc),
                    error_code=exc.code,
                    verification_status="unverified",
                    may_have_modified=True,
                )
            else:
                payload.update(verification_status="verified", may_have_modified=True)
            observation_ms = (time.monotonic() - started) * 1000
        payload["verification"] = {**self.metrics(), "observation_ms": round(observation_ms, 2)}

    async def _observe(self, reader: Callable[[], str] | None) -> None:
        if reader is None:
            raise MacMaestroError("No window was bound.", code="verification_unavailable")
        self._deadline = time.monotonic() + self.timeout
        while True:
            self.remaining()
            self._reads += 1
            try:
                value = reader()
            except MacMaestroError as exc:
                if exc.code in {
                    "focus_changed",
                    "focus_unavailable",
                    "target_process_changed",
                    "target_process_unavailable",
                    "visual_window_mismatch",
                    "verification_timeout",
                }:
                    raise
                self.remaining()
                raise MacMaestroError(
                    "Cannot read the original control. Do not retry.",
                    code="verification_unavailable",
                ) from exc
            remaining = self.remaining()
            if value == self.expected:
                return
            await asyncio.sleep(min(remaining, 0.05))
