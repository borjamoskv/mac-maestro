from __future__ import annotations

import math
import time
from collections.abc import Callable

from .errors import MacMaestroError
from .matcher import find_best_match, find_exact_match
from .models import AXNodeSnapshot, ElementSelector, RunTrace, UIAction
from .runtime import MacMaestro


def _validate_seconds(*values: float) -> None:
    if any(isinstance(v, bool) or not math.isfinite(v) or v < 0 for v in values):
        raise ValueError("Timeouts and intervals must be finite and nonnegative.")


def _pause(deadline: float, interval: float) -> None:
    remaining = deadline - time.monotonic()
    if remaining > 0:
        time.sleep(min(interval, remaining))


class MaestroWorkflow:
    """
    High-level orchestration for complex UI flows, including retries,
    waiting for elements, and condition-based execution.
    """

    def __init__(self, maestro: MacMaestro) -> None:
        self.maestro = maestro

    def wait_for(
        self,
        selector: ElementSelector,
        timeout: float = 10.0,
        interval: float = 0.5,
    ) -> AXNodeSnapshot:
        """
        Wait for an element to appear in the UI before proceeding.
        """
        _validate_seconds(timeout, interval)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                root = self.maestro.backend.snapshot(self.maestro.bundle_id)
                if getattr(self.maestro.backend, "requires_exact_selectors", False):
                    return find_exact_match(root, selector, observation=True).node
                return find_best_match(root, selector).node
            except MacMaestroError as exc:
                if exc.code not in {"element_not_found", "element_stale"}:
                    raise
            _pause(deadline, interval)

        raise MacMaestroError(f"Timeout waiting for element: {selector}")

    def run_with_retry(
        self,
        actions: list[UIAction],
        max_retries: int = 3,
        delay: float = 1.0,
    ) -> RunTrace:
        """
        Execute a sequence of actions with a retry mechanism.
        """
        _validate_seconds(delay)
        last_trace = None
        for attempt in range(max_retries):
            trace = self.maestro.run(actions)
            if (
                trace.ok
                or trace.may_have_modified
                or trace.error_code
                not in {
                    "element_not_found",
                    "element_stale",
                    "confidence_below_threshold",
                }
            ):
                return trace
            last_trace = trace
            if attempt < max_retries - 1:
                time.sleep(delay)

        return last_trace or RunTrace(ok=False, events=[])

    def do_until(
        self,
        action_fn: Callable[[], RunTrace],
        condition_fn: Callable[[], bool],
        max_attempts: int = 5,
        interval: float = 1.0,
    ) -> bool:
        """
        After a possible change, spend remaining attempts observing its effect.
        """
        _validate_seconds(interval)
        dispatched = False
        for attempt in range(max_attempts):
            if not dispatched:
                trace = action_fn()
                if not trace.ok:
                    return False
                dispatched = trace.may_have_modified
            if condition_fn():
                return True
            if attempt + 1 < max_attempts:
                time.sleep(interval)
        return False

    def wait_for_condition(
        self,
        condition_fn: Callable[[], bool],
        timeout: float = 10.0,
        interval: float = 0.5,
    ) -> bool:
        """
        Wait until a custom condition evaluates to True.
        """
        _validate_seconds(timeout, interval)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition_fn():
                return True
            _pause(deadline, interval)
        raise MacMaestroError("Timeout waiting for custom condition")

    def wait_for_active_window(
        self,
        title: str,
        timeout: float = 10.0,
        interval: float = 0.5,
    ) -> AXNodeSnapshot:
        """
        Wait for an active window with a specific title to appear.
        """
        _validate_seconds(timeout, interval)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                root = self.maestro.backend.snapshot(self.maestro.bundle_id)
                # In macOS AX tree, the root is typically the active window itself
                # or contains window nodes.
                if root.role == "AXWindow" and root.title and title.lower() in root.title.lower():
                    return root
                for child in root.children:
                    if (
                        child.role == "AXWindow"
                        and child.title
                        and title.lower() in child.title.lower()
                    ):
                        return child
            except MacMaestroError as exc:
                if exc.code not in {"element_not_found", "element_stale"}:
                    raise
            _pause(deadline, interval)
        raise MacMaestroError(f"Timeout waiting for window with title: {title}")
