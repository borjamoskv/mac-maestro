from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import Quartz
from AppKit import NSRunningApplication, NSWorkspace
from ApplicationServices import (
    AXIsProcessTrustedWithOptions,
    AXUIElementCopyActionNames,
    AXUIElementCopyAttributeValue,
    AXUIElementCopyElementAtPosition,
    AXUIElementCreateApplication,
    AXUIElementGetPid,
    AXUIElementIsAttributeSettable,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    AXUIElementSetMessagingTimeout,
    AXValueGetValue,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)
from CoreFoundation import CFEqual, CFRunLoopRunInMode, kCFRunLoopDefaultMode
from objc import error as ObjCError

from ..errors import ActionExecutionError, ElementAmbiguousError, ElementNotFoundError
from ..matcher import exact_text
from ..models import (
    ActionOutcome,
    AXNodeSnapshot,
    ClickAction,
    ElementMatch,
    PressAction,
    ScrollAction,
    TypeAction,
    UIAction,
)
from ..safety import SafetyPolicy
from ..verification import ClickVerification

kAXTrustedCheckOptionPrompt = "AXTrustedCheckOptionPrompt"
# Unsupported attributes/actions, unimplemented capabilities, or absent values.
_OPTIONAL_ERRORS = {-25205, -25206, -25208, -25212}


@dataclass(slots=True, frozen=True)
class AXBackendConfig:
    # Retained for source compatibility; True is rejected rather than opening a prompt.
    prompt_for_access: bool = False
    snapshot_max_depth: int = 8
    snapshot_max_children: int = 200
    action_delay_seconds: float = 0.035
    traversal_delay_seconds: float = 0.0
    messaging_timeout_seconds: float = 2.0

    def __post_init__(self) -> None:
        if self.prompt_for_access:
            raise ValueError("Strict background mode cannot prompt for accessibility access.")
        if not all(
            math.isfinite(value)
            for value in (
                self.messaging_timeout_seconds,
                self.action_delay_seconds,
                self.traversal_delay_seconds,
            )
        ):
            raise ValueError("Timeouts and delays must be finite.")
        if self.messaging_timeout_seconds <= 0:
            raise ValueError("messaging_timeout_seconds must be positive.")
        if self.snapshot_max_depth < 0 or self.snapshot_max_children < 1:
            raise ValueError("Invalid snapshot bounds.")
        if self.action_delay_seconds < 0 or self.traversal_delay_seconds < 0:
            raise ValueError("Delays cannot be negative.")


class AXBackend:
    """Validated AX actions and explicitly requested input in the focused window."""

    requires_exact_selectors = True
    checks_vision = True

    def __init__(
        self,
        config: AXBackendConfig | None = None,
        *,
        verification: ClickVerification | None = None,
    ) -> None:
        self._verification = verification
        self.config = config or AXBackendConfig()
        self._element_cache: dict[str, Any] = {}
        self._bundle_id: str | None = None
        self._pid: int | None = None
        self._generation = 0
        self._sequence_focus: tuple[int, Any] | None = None

    def begin_run(self) -> None:
        self._sequence_focus = None

    def validate_action(self, action: UIAction) -> None:
        if not isinstance(action, (ClickAction, TypeAction)):
            self._unsupported(action.kind)

    def snapshot(self, bundle_id: str) -> AXNodeSnapshot:
        try:
            return self._snapshot(bundle_id)
        except (ObjCError, TimeoutError) as exc:
            self._element_cache.clear()
            self._pid = None
            self._bundle_id = None
            raise ActionExecutionError(
                "The accessibility query failed.", code="ax_query_failed"
            ) from exc

    def _snapshot(self, bundle_id: str) -> AXNodeSnapshot:
        self._element_cache.clear()
        self._pid = None
        self._bundle_id = None
        self.ensure_accessibility_permissions()
        pid = self._pid_for_bundle_id(bundle_id)
        app_ref = AXUIElementCreateApplication(pid)
        self._set_timeout(app_ref)
        self._pid = pid
        self._bundle_id = bundle_id
        self._generation += 1
        try:
            return self._snapshot_element(
                element=self._best_root_element(app_ref),
                path="root",
                depth=0,
                bundle_id=bundle_id,
            )
        except (ActionExecutionError, ObjCError, TimeoutError):
            self._element_cache.clear()
            raise

    def click(self, match: ElementMatch) -> ActionOutcome:
        element = self._validated_element(match)
        if "AXPress" not in self._actions(element):
            self._unsupported("AXPress is not advertised by this element")
        if self._verification is None:
            return self._mutate(lambda: AXUIElementPerformAction(element, "AXPress"))

        def prepare(focus: tuple[int, Any]) -> Callable[[], int]:
            assert self._bundle_id is not None and self._pid is not None
            window = self._read_attr(element, "AXWindow", optional=True)
            self._bind_verification(self._bundle_id, self._pid, window, focus)
            self._validated_element(match)
            self._require_press_target(element, window)
            assert self._verification is not None
            if self._verification.before_press is not None:
                root = self._best_root_element(AXUIElementCreateApplication(self._pid))
                if window is None or not self._query(CFEqual, window, root):
                    raise ActionExecutionError(
                        "The verified window changed.", code="visual_window_mismatch"
                    )
                self._verification.before_press()
            return lambda: AXUIElementPerformAction(element, "AXPress")

        return self._mutate(prepare=prepare)

    def _require_press_target(self, element: Any, window: Any) -> None:
        owner = self._read_attr(element, "AXWindow", optional=True)
        if owner is None or not self._query(CFEqual, window, owner):
            raise ActionExecutionError("The click target changed windows.", code="element_stale")
        if "AXPress" not in self._actions(element):
            raise ActionExecutionError("AXPress is no longer available.", code="element_stale")

    def _observation_attr(self, node: Any, name: str, check: ClickVerification) -> Any:
        self._set_timeout(node, limit=check.remaining())
        return self._read_attr(node, name, optional=True)

    def _matches_observation(self, node: Any, check: ClickVerification) -> bool:
        for attribute, expected in (
            ("AXRole", check.target.role),
            ("AXTitle", check.target.title),
            ("AXDescription", check.target.description),
        ):
            if expected is not None:
                actual = self._text(self._observation_attr(node, attribute, check))
                if not exact_text(expected, actual):
                    return False
        visible = self._observation_attr(node, "AXVisible", check)
        return visible is None or bool(visible)

    def _observation_target(self, window: Any, check: ClickVerification) -> Any:
        # A cached match cannot establish uniqueness after the UI changes. Search
        # the entire bounded subtree without reading unrelated values or actions.
        pending = [(window, 0)]
        candidate = None
        while pending:
            node, depth = pending.pop()
            if depth and self.config.traversal_delay_seconds:
                time.sleep(min(self.config.traversal_delay_seconds, check.remaining()))
            if self._matches_observation(node, check):
                if candidate is not None:
                    raise ElementAmbiguousError("More than one element satisfies the selector.")
                candidate = node
            children = self._observation_attr(node, "AXChildren", check) or []
            if self._children_truncated(depth, len(children)):
                raise ActionExecutionError(
                    "Snapshot is truncated; uniqueness cannot be established.",
                    code="snapshot_incomplete",
                )
            pending.extend((child, depth + 1) for child in reversed(children))
        if candidate is None:
            raise ElementNotFoundError("No element satisfies every selector field.")
        return candidate

    def _bind_verification(
        self, bundle_id: str, pid: int, window: Any, focus: tuple[int, Any]
    ) -> None:
        check = self._verification
        if check is None:
            return
        if window is None:
            raise ActionExecutionError("Missing target window.", code="verification_unavailable")

        original: Any = None
        owner_required = False

        def require_window() -> None:
            check.remaining()
            if self._pid_for_bundle_id(bundle_id) != pid:
                raise ActionExecutionError("Target process changed.", code="target_process_changed")
            if self._value(self._query(AXUIElementGetPid, window, None)) != pid:
                raise ActionExecutionError("Window changed.", code="visual_window_mismatch")

        def require_target(node: Any) -> None:
            nonlocal owner_required
            owner = self._observation_attr(node, "AXWindow", check)
            if (
                self._value(self._query(AXUIElementGetPid, node, None)) != pid
                or (owner is None and owner_required)
                or (owner is not None and not self._query(CFEqual, window, owner))
                or (original is not None and not self._query(CFEqual, node, original))
                or not self._matches_observation(node, check)
            ):
                raise ActionExecutionError(
                    "Observation target changed.", code="verification_unavailable"
                )
            owner_required = owner is not None

        def read() -> str:
            nonlocal original
            if not self._same_focus(focus, self._focus_state()):
                raise ActionExecutionError("Focus changed.", code="focus_changed")
            try:
                require_window()
                node = self._observation_target(window, check)
                require_target(node)
                value = self._text(self._observation_attr(node, "AXValue", check))
                require_target(node)
                require_window()
                original = node
                if value is None:
                    raise ActionExecutionError(
                        "AXValue unavailable.", code="verification_unavailable"
                    )
                return value
            finally:
                if not self._same_focus(focus, self._focus_state()):
                    raise ActionExecutionError("Focus changed.", code="focus_changed")

        check.bind(read)

    def press_visual_point(
        self,
        bundle_id: str,
        pid: int,
        point: tuple[float, float],
        bounds: tuple[float, float, float, float],
        *,
        before_dispatch: Callable[[], None],
    ) -> ActionOutcome:
        self.ensure_accessibility_permissions()

        def resolve(app: Any) -> tuple[Any, Any, ClickAction]:
            element = self._value(
                self._query(AXUIElementCopyElementAtPosition, app, *point, None), optional=True
            )
            if element is None:
                raise ActionExecutionError(
                    "Accessibility exposes no control at this point.", code="visual_no_ax_action"
                )
            self._set_timeout(element)
            if self._value(self._query(AXUIElementGetPid, element, None)) != pid:
                raise ActionExecutionError(
                    "Element belongs to another process.", code="wrong_process"
                )
            if "AXPress" not in self._actions(element):
                raise ActionExecutionError(
                    "The control at this point does not advertise AXPress.",
                    code="visual_no_ax_action",
                )
            window = self._read_attr(element, "AXWindow", optional=True)
            self._require_visual_window_bounds(window, pid, bounds)
            self._require_usable_element(element)
            role = self._text(self._read_attr(element, "AXRole", optional=True))
            title = self._text(self._read_attr(element, "AXTitle", optional=True))
            description = self._text(self._read_attr(element, "AXDescription", optional=True))
            action = ClickAction(role=role, title=title, description=description)
            policy = SafetyPolicy()
            policy.validate(action)
            if description and description.strip():
                policy.validate(ClickAction(contains_text=description))
            return element, window, action

        def prepare(focus: tuple[int, Any]) -> Callable[[], int]:
            self._validate_visual_target(bundle_id, pid, point, bounds)
            app = AXUIElementCreateApplication(pid)
            self._set_timeout(app)
            element, window, action = resolve(app)
            if self._verification is not None:
                self._bind_verification(bundle_id, pid, window, focus)
                current, owner, current_action = resolve(app)
                if (
                    not self._query(CFEqual, element, current)
                    or not self._query(CFEqual, window, owner)
                    or current_action != action
                ):
                    raise ActionExecutionError(
                        "The control at the selected point changed.", code="element_stale"
                    )
            before_dispatch()
            return lambda: AXUIElementPerformAction(element, "AXPress")

        return self._mutate(prepare=prepare)

    def click_foreground_visual_point(
        self,
        bundle_id: str,
        pid: int,
        point: tuple[float, float],
        bounds: tuple[float, float, float, float],
        *,
        window_id: int,
        before_dispatch: Callable[[], None],
    ) -> ActionOutcome:
        self.ensure_accessibility_permissions()

        def prepare(focus: tuple[int, Any]) -> Callable[[], None]:
            self._validate_visual_target(bundle_id, pid, point, bounds)
            if focus[0] != pid:
                raise ActionExecutionError(
                    "Bring the captured window to the foreground before clicking.",
                    code="visual_target_not_foreground",
                )
            self._require_visual_window_bounds(focus[1], pid, bounds)
            if not Quartz.CGPreflightPostEventAccess():
                raise ActionExecutionError(
                    "macOS did not grant event posting access.", code="visual_event_post_denied"
                )
            source = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStatePrivate)
            if source is None:
                raise ActionExecutionError(
                    "Cannot create a mouse event source.", code="visual_event_unavailable"
                )
            events = []
            for kind in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
                event = Quartz.CGEventCreateMouseEvent(
                    source, kind, point, Quartz.kCGMouseButtonLeft
                )
                if event is None:
                    raise ActionExecutionError(
                        "Cannot create a mouse event.", code="visual_event_unavailable"
                    )
                Quartz.CGEventSetFlags(event, 0)
                Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, 1)
                for field in (
                    Quartz.kCGMouseEventWindowUnderMousePointer,
                    Quartz.kCGMouseEventWindowUnderMousePointerThatCanHandleThisEvent,
                ):
                    Quartz.CGEventSetIntegerValueField(event, field, window_id)
                events.append(event)
            self._bind_verification(bundle_id, pid, focus[1], focus)
            before_dispatch()

            def dispatch() -> None:
                for event in events:
                    Quartz.CGEventPostToPid(pid, event)

            return dispatch

        return self._mutate(prepare=prepare, uncertain_code="visual_click_uncertain")

    def type_text(self, action: TypeAction, match: ElementMatch | None) -> ActionOutcome:
        SafetyPolicy(allow_destructive=True).validate(action)
        if match is None:
            raise ActionExecutionError(
                "Typing requires a resolved target.", code="selector_required"
            )
        element = self._validated_element(match)
        if not self._value_settable(element):
            raise ActionExecutionError("AXValue is not writable.", code="value_not_settable")
        current = self._read_attr(element, "AXValue")
        if not isinstance(current, str):
            raise ActionExecutionError(
                "The target is not a readable text field.", code="invalid_target"
            )
        value = action.text if action.clear_first else current + action.text
        return self._mutate(
            lambda: AXUIElementSetAttributeValue(element, "AXValue", value),
            verify=lambda: self._read_attr(element, "AXValue") == value,
        )

    def double_click(self, match: ElementMatch) -> None:
        self._unsupported("double_click")

    def right_click(self, match: ElementMatch) -> None:
        self._unsupported("right_click")

    def hover(self, match: ElementMatch) -> None:
        self._unsupported("hover")

    def press(self, action: PressAction) -> None:
        self._unsupported("press")

    def scroll(self, action: ScrollAction, match: ElementMatch | None) -> None:
        self._unsupported("scroll")

    @staticmethod
    def _unsupported(operation: str) -> None:
        raise ActionExecutionError(
            f"Unsupported in strict background mode: {operation}.",
            code="unsupported_in_background",
        )

    def ensure_accessibility_permissions(self, *, prompt: bool = False) -> None:
        if prompt:
            self._unsupported("accessibility permission prompt")
        if not AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: False}):
            raise ActionExecutionError(
                "Accessibility permission not granted. No permission prompt was opened.",
                code="accessibility_denied",
            )

    @staticmethod
    def _pid_for_bundle_id(bundle_id: str) -> int:
        # asyncio does not advance Cocoa's application-state cache. Service its
        # pending notifications before resolving a target, without activating apps.
        AXBackend._query(CFRunLoopRunInMode, kCFRunLoopDefaultMode, 0.01, False)
        apps = AXBackend._query(
            NSRunningApplication.runningApplicationsWithBundleIdentifier_, bundle_id
        )
        pids = {int(app.processIdentifier()) for app in apps if not app.isTerminated()}
        if len(pids) != 1 or next(iter(pids), 0) <= 0:
            raise ActionExecutionError(
                f"Expected one running process for {bundle_id!r}; found {len(pids)}.",
                code="target_process_unavailable",
            )
        return pids.pop()

    def _set_timeout(self, element: Any, *, limit: float = math.inf) -> None:
        seconds = min(self.config.messaging_timeout_seconds, limit)
        self._check_error(
            self._query(AXUIElementSetMessagingTimeout, element, seconds)
        )

    def _best_root_element(self, app_ref: Any) -> Any:
        for attribute in ("AXFocusedWindow", "AXMainWindow"):
            value = self._read_attr(app_ref, attribute, optional=True)
            if value is not None:
                return value
        windows = self._read_attr(app_ref, "AXWindows", optional=True)
        return windows[0] if windows else app_ref

    def _children_truncated(self, depth: int, count: int) -> bool:
        return count > self.config.snapshot_max_children or (
            count > 0 and depth >= self.config.snapshot_max_depth
        )

    def _snapshot_element(
        self,
        *,
        element: Any,
        path: str,
        depth: int,
        bundle_id: str,
    ) -> AXNodeSnapshot:
        self._set_timeout(element)
        element_id = f"{bundle_id}:{self._generation}:{path}"
        self._element_cache[element_id] = element
        attrs = {
            key: self._read_attr(element, name, optional=True)
            for key, name in (
                ("role", "AXRole"),
                ("subrole", "AXSubrole"),
                ("title", "AXTitle"),
                ("description", "AXDescription"),
                ("value", "AXValue"),
                ("enabled", "AXEnabled"),
                ("visible", "AXVisible"),
                ("focused", "AXFocused"),
            )
        }
        raw_children = self._read_attr(element, "AXChildren", optional=True) or []
        children: list[AXNodeSnapshot] = []
        truncated = self._children_truncated(depth, len(raw_children))
        if depth < self.config.snapshot_max_depth:
            for idx, child in enumerate(raw_children[: self.config.snapshot_max_children]):
                children.append(
                    self._snapshot_element(
                        element=child,
                        path=f"{path}/{idx}",
                        depth=depth + 1,
                        bundle_id=bundle_id,
                    )
                )
                if self.config.traversal_delay_seconds:
                    time.sleep(self.config.traversal_delay_seconds)
        return AXNodeSnapshot(
            element_id=element_id,
            role=str(attrs["role"] or "AXUnknown"),
            subrole=self._text(attrs["subrole"]),
            title=self._text(attrs["title"]),
            description=self._text(attrs["description"]),
            value=self._text(attrs["value"]),
            enabled=attrs["enabled"] is not None and bool(attrs["enabled"]),
            visible=attrs["visible"] is None or bool(attrs["visible"]),
            focused=bool(attrs["focused"]),
            actions=self._actions(element),
            value_settable=self._value_settable(element),
            truncated=truncated,
            children=children,
        )

    @staticmethod
    def _text(value: Any) -> str | None:
        return None if value is None else str(value)

    def _validate_visual_target(
        self,
        bundle_id: str,
        pid: int,
        point: tuple[float, float],
        bounds: tuple[float, float, float, float],
    ) -> None:
        left, top, width, height = bounds
        x, y = point
        if not all(map(math.isfinite, (*point, *bounds))) or not (
            left <= x < left + width and top <= y < top + height
        ):
            raise ActionExecutionError("Point is outside the window.", code="invalid_target")
        if self._pid_for_bundle_id(bundle_id) != pid:
            raise ActionExecutionError("Target process changed.", code="target_process_changed")

    def _require_visual_window_bounds(
        self, window: Any, pid: int, bounds: tuple[float, float, float, float]
    ) -> None:
        if window is None or self._value(self._query(AXUIElementGetPid, window, None)) != pid:
            raise ActionExecutionError(
                "Cannot bind the point to the captured window.", code="visual_window_mismatch"
            )
        self._set_timeout(window)
        position = self._read_attr(window, "AXPosition", optional=True)
        size = self._read_attr(window, "AXSize", optional=True)
        if position is not None and size is not None:
            ok_origin, origin = self._query(AXValueGetValue, position, kAXValueCGPointType, None)
            ok_size, dimensions = self._query(AXValueGetValue, size, kAXValueCGSizeType, None)
            if (
                ok_origin
                and ok_size
                and all(
                    abs(actual - expected) <= 1
                    for actual, expected in zip((*origin, *dimensions), bounds, strict=True)
                )
            ):
                return
        raise ActionExecutionError(
            "Accessibility window bounds differ from the captured window.",
            code="visual_window_mismatch",
        )

    def _validated_element(self, match: ElementMatch) -> Any:
        element = self._element_cache.get(match.element_id)
        if element is None or self._bundle_id is None or self._pid is None:
            raise ActionExecutionError(
                "Element is not in the current snapshot.", code="element_stale"
            )
        if self._pid_for_bundle_id(self._bundle_id) != self._pid:
            raise ActionExecutionError("Target process changed.", code="target_process_changed")
        self._set_timeout(element)
        pid = self._value(self._query(AXUIElementGetPid, element, None))
        if pid != self._pid:
            raise ActionExecutionError("Element belongs to another process.", code="wrong_process")
        for attribute, expected in (
            ("AXRole", match.node.role),
            ("AXSubrole", match.node.subrole),
            ("AXTitle", match.node.title),
            ("AXDescription", match.node.description),
            ("AXValue", match.node.value),
        ):
            if self._text(self._read_attr(element, attribute, optional=True)) != expected:
                raise ActionExecutionError("Element changed since selection.", code="element_stale")
        self._require_usable_element(element)
        return element

    def _require_usable_element(self, element: Any) -> None:
        if not self._read_attr(element, "AXEnabled", optional=True):
            raise ActionExecutionError(
                "Element is disabled or its state is unknown.", code="invalid_target"
            )
        if self._read_attr(element, "AXVisible", optional=True) is False:
            raise ActionExecutionError("Element is not visible.", code="invalid_target")

    def _focus_state(self) -> tuple[int, Any]:
        try:
            return self._capture_focus_state()
        except (ObjCError, TimeoutError) as exc:
            raise ActionExecutionError(
                "Cannot observe foreground state.", code="focus_unavailable"
            ) from exc

    def _capture_focus_state(self) -> tuple[int, Any]:
        front = NSWorkspace.sharedWorkspace().frontmostApplication()
        if front is None:
            raise ActionExecutionError("Cannot determine the active app.", code="focus_unavailable")
        pid = int(front.processIdentifier())
        if pid <= 0:
            raise ActionExecutionError("Invalid foreground PID.", code="focus_unavailable")
        app_ref = AXUIElementCreateApplication(pid)
        self._set_timeout(app_ref)
        try:
            window = self._read_attr(app_ref, "AXFocusedWindow")
        except ActionExecutionError as exc:
            raise ActionExecutionError(
                "Cannot determine the active window.", code="focus_unavailable"
            ) from exc
        if window is None:
            raise ActionExecutionError("No active window to monitor.", code="focus_unavailable")
        owner = self._value(self._query(AXUIElementGetPid, window, None))
        if owner != pid:
            raise ActionExecutionError(
                "The active window does not belong to the active app.", code="focus_unavailable"
            )
        # A focus transition during observation must not become a valid baseline.
        latest = NSWorkspace.sharedWorkspace().frontmostApplication()
        if latest is None or int(latest.processIdentifier()) != pid:
            raise ActionExecutionError(
                "Active app changed during observation.", code="focus_changed"
            )
        latest_window = self._read_attr(app_ref, "AXFocusedWindow")
        if latest_window is None or not self._same_focus((pid, window), (pid, latest_window)):
            raise ActionExecutionError(
                "Active window changed during observation.", code="focus_changed"
            )
        return pid, window

    @staticmethod
    def _same_focus(before: tuple[int, Any], after: tuple[int, Any]) -> bool:
        try:
            return before[0] == after[0] and bool(CFEqual(before[1], after[1]))
        except (ObjCError, TimeoutError) as exc:
            raise ActionExecutionError(
                "Cannot compare foreground windows.", code="focus_unavailable"
            ) from exc

    def _check_focus_after(self, before: tuple[int, Any]) -> None:
        try:
            unchanged = self._same_focus(before, self._focus_state())
        except (ActionExecutionError, ObjCError, TimeoutError) as exc:
            raise ActionExecutionError(
                "Cannot verify focus after the action; it may have modified the app. Do not retry.",
                code="focus_unavailable",
                verification_status="unverified",
                may_have_modified=True,
            ) from exc
        if not unchanged:
            raise ActionExecutionError(
                "Focus changed after the action. Sequence stopped; focus was not restored.",
                code="focus_changed",
                verification_status="unverified",
                may_have_modified=True,
            )

    def _mutate(
        self,
        operation: Callable[[], Any] | None = None,
        *,
        verify: Callable[[], bool] | None = None,
        prepare: Callable[[tuple[int, Any]], Callable[[], Any]] | None = None,
        uncertain_code: str = "ax_result_uncertain",
    ) -> ActionOutcome:
        before = self._focus_state()
        if self._sequence_focus is not None and not self._same_focus(self._sequence_focus, before):
            raise ActionExecutionError("Focus changed between actions.", code="focus_changed")
        if prepare is not None:
            operation = prepare(before)
            if not self._same_focus(before, self._focus_state()):
                raise ActionExecutionError("Focus changed before dispatch.", code="focus_changed")
        assert operation is not None
        self._sequence_focus = before
        pending: ActionExecutionError | None = None
        try:
            result = operation()
            if result is not None:
                self._check_error(result)
        except (ActionExecutionError, ObjCError, TimeoutError) as exc:
            code = exc.code if isinstance(exc, ActionExecutionError) else uncertain_code
            pending = ActionExecutionError(
                f"Action result is uncertain ({code}); it may have modified the app. Do not retry.",
                code=code,
                verification_status="unverified",
                may_have_modified=True,
            )
        if self.config.action_delay_seconds:
            time.sleep(self.config.action_delay_seconds)
        self._check_focus_after(before)
        if pending is not None:
            raise pending
        if verify is not None:
            verification_error = None
            try:
                verified = verify()
            except (ActionExecutionError, ObjCError, TimeoutError) as exc:
                verification_error = ActionExecutionError(
                    "Cannot read back the modified value. Do not retry.",
                    code="verification_unavailable",
                    verification_status="unverified",
                    may_have_modified=True,
                )
                verification_error.__cause__ = exc
            self._check_focus_after(before)
            if verification_error is not None:
                raise verification_error
            if not verified:
                raise ActionExecutionError(
                    "Read-back differs from the requested value. Do not retry.",
                    code="verification_failed",
                    verification_status="failed",
                    may_have_modified=True,
                )
            return ActionOutcome(verification_status="verified")
        return ActionOutcome(verification_status="unverified")

    def _read_attr(self, element: Any, attribute: str, *, optional: bool = False) -> Any:
        return self._value(
            self._query(AXUIElementCopyAttributeValue, element, attribute, None), optional=optional
        )

    def _actions(self, element: Any) -> list[str]:
        return list(
            self._value(self._query(AXUIElementCopyActionNames, element, None), optional=True) or []
        )

    def _value_settable(self, element: Any) -> bool:
        return bool(
            self._value(
                self._query(AXUIElementIsAttributeSettable, element, "AXValue", None), optional=True
            )
        )

    @staticmethod
    def _query(function: Callable[..., Any], *args: Any) -> Any:
        try:
            return function(*args)
        except (ObjCError, TimeoutError) as exc:
            raise ActionExecutionError(
                "The accessibility query failed.", code="ax_query_failed"
            ) from exc

    def _value(self, raw: tuple[int, Any], *, optional: bool = False) -> Any:
        error, value = raw
        if optional and error in _OPTIONAL_ERRORS:
            return None
        self._check_error(error)
        return value

    @staticmethod
    def _check_error(error: int) -> None:
        if error:
            code = "ax_timeout" if error == -25204 else "ax_error"
            if error == -25202:
                code = "element_stale"
            raise ActionExecutionError(f"Accessibility API returned {error}.", code=code)
