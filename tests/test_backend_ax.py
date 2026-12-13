import ast
from pathlib import Path

import pytest

pytest.importorskip("ApplicationServices")
from _ax_harness import Harness

from mac_maestro import ClickAction, ElementSelector, PressAction, TypeAction
from mac_maestro.backends.ax import AXBackendConfig
from mac_maestro.errors import ActionExecutionError, MacMaestroError
from mac_maestro.models import ScrollAction
from mac_maestro.workflow import MaestroWorkflow


@pytest.fixture
def harness(monkeypatch):
    return Harness(monkeypatch.setattr)


def test_snapshot_reports_capabilities_without_prompt(harness):
    root = harness.backend.snapshot("test.fixture")
    assert root.children[0].actions == ["AXPress"]
    assert root.children[1].value_settable
    assert harness.prompts == [{"AXTrustedCheckOptionPrompt": False}]
    assert not harness.calls


def test_permission_denial_does_not_prompt(harness):
    harness.trusted = False
    with pytest.raises(ActionExecutionError, match="permission not granted"):
        harness.backend.snapshot("test.fixture")
    assert harness.prompts == [{"AXTrustedCheckOptionPrompt": False}]


def test_prompt_option_is_rejected():
    with pytest.raises(ValueError, match="cannot prompt"):
        AXBackendConfig(prompt_for_access=True)


def test_exact_role_and_title_meet_server_threshold(harness):
    trace = harness.maestro().run([ClickAction(role="AXButton", title="Increment")])
    assert trace.ok
    assert trace.verification_status == "unverified"
    assert trace.may_have_modified
    assert harness.calls == [("press", "button", "AXPress")]


def test_unsupported_ax_press_never_emits_mouse_input(harness):
    match = harness.match("AXButton", "Increment")
    harness.actions["button"] = []
    with pytest.raises(ActionExecutionError) as error:
        harness.backend.click(match)
    assert error.value.code == "unsupported_in_background"
    assert not harness.calls


def test_failed_press_is_uncertain_and_not_retried(harness):
    harness.press_error = -25204
    trace = MaestroWorkflow(harness.maestro()).run_with_retry(
        [ClickAction(role="AXButton", title="Increment")], max_retries=3, delay=0
    )
    assert not trace.ok
    assert trace.error_code == "ax_timeout"
    assert trace.may_have_modified
    assert len(harness.calls) == 1


@pytest.mark.parametrize(
    "action", [TypeAction(text="x"), TypeAction(text="x", target=ElementSelector())]
)
def test_targetless_typing_is_rejected_without_input(harness, action):
    with pytest.raises(MacMaestroError):
        harness.backend.type_text(action, None)
    assert not harness.calls


@pytest.mark.parametrize(("clear", "expected"), [(True, "after"), (False, "beforeafter")])
def test_write_is_single_ax_value_assignment_without_focus(harness, clear, expected):
    action = TypeAction(
        text="after", clear_first=clear, target=ElementSelector(role="AXTextField", title="Value")
    )
    trace = harness.maestro().run([action])
    assert trace.ok and trace.verification_status == "verified"
    assert harness.calls == [("write", "field", "AXValue", expected)]
    assert harness.focus_pid == 9


def test_readonly_value_is_rejected_before_write(harness):
    match = harness.match("AXTextField", "Value")
    harness.settable.clear()
    with pytest.raises(ActionExecutionError) as error:
        harness.backend.type_text(
            TypeAction(text="x", target=ElementSelector(title="Value")), match
        )
    assert error.value.code == "value_not_settable"
    assert not harness.calls


@pytest.mark.parametrize(
    ("mode", "code", "status"),
    [
        ("mismatch", "verification_failed", "failed"),
        ("write_error", "ax_timeout", "unverified"),
        ("read_error", "verification_unavailable", "unverified"),
    ],
)
def test_failed_write_preserves_uncertainty_and_stops(harness, mode, code, status):
    if mode == "mismatch":
        harness.mismatch = True
    elif mode == "write_error":
        harness.write_error = -25204
    else:
        harness.after_action = lambda: harness.nodes["field"].pop("AXValue")
    trace = MaestroWorkflow(harness.maestro()).run_with_retry(
        [
            TypeAction(text="x", target=ElementSelector(title="Value")),
            ClickAction(title="Increment"),
        ],
        delay=0,
    )
    assert trace.error_code == code
    assert trace.verification_status == status
    assert trace.may_have_modified
    assert len(harness.calls) == 1


@pytest.mark.parametrize("mode", ["app", "window"])
def test_focus_change_stops_sequence_without_restoring(harness, mode):
    if mode == "app":
        harness.after_action = lambda: setattr(harness, "focus_pid", 10)
    else:
        harness.after_action = lambda: harness.nodes["app9"].update(AXFocusedWindow="new-window")
    trace = harness.maestro().run([ClickAction(title="Increment"), ClickAction(title="Increment")])
    assert trace.error_code == "focus_changed"
    assert trace.may_have_modified
    assert len(harness.calls) == 1
    assert harness.focus_pid == (10 if mode == "app" else 9)


def test_missing_focus_prevents_mutation(harness):
    harness.nodes["app9"].clear()
    trace = harness.maestro().run([ClickAction(title="Increment")])
    assert trace.error_code == "focus_unavailable"
    assert not trace.may_have_modified
    assert not harness.calls


def test_missing_focus_after_action_is_uncertain(harness):
    harness.after_action = lambda: harness.nodes["app9"].clear()
    trace = harness.maestro().run([ClickAction(title="Increment")])
    assert trace.error_code == "focus_unavailable"
    assert trace.may_have_modified
    assert len(harness.calls) == 1


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("pid", "wrong_process"),
        ("restart", "target_process_changed"),
        ("title", "element_stale"),
        ("disabled", "invalid_target"),
        ("removed", "element_stale"),
        ("new_snapshot", "element_stale"),
    ],
)
def test_target_is_revalidated_before_mutation(harness, change, code):
    match = harness.match("AXButton", "Increment")
    if change == "pid":
        harness.pids["button"] = 88
    elif change == "restart":
        harness.target_pid = 88
    elif change == "title":
        harness.nodes["button"]["AXTitle"] = "Different"
    elif change == "disabled":
        harness.nodes["button"]["AXEnabled"] = False
    elif change == "removed":
        harness.nodes.pop("button")
    else:
        harness.backend.snapshot("test.fixture")
    with pytest.raises(ActionExecutionError) as error:
        harness.backend.click(match)
    assert error.value.code == code
    assert not harness.calls


def test_duplicate_target_is_rejected(harness):
    harness.nodes["window"]["AXChildren"].append("button")
    trace = harness.maestro().run([ClickAction(title="Increment")])
    assert trace.error_code == "element_ambiguous"
    assert not harness.calls


def test_conflicting_selector_never_matches_by_role_alone(harness):
    trace = harness.maestro().run([ClickAction(role="AXButton", title="Missing")])
    assert trace.error_code == "element_not_found"
    assert not harness.calls


@pytest.mark.parametrize("state", [{"enabled": False}, {"visible": False}])
def test_an_explicit_state_mismatch_cannot_press_an_enabled_visible_button(harness, state):
    trace = harness.maestro().run([ClickAction(title="Increment", **state)])
    assert trace.error_code == "element_not_found"
    assert not trace.may_have_modified and not harness.calls


def test_truncated_snapshot_cannot_prove_unique_target(harness):
    harness.backend.config = AXBackendConfig(snapshot_max_children=1)
    trace = harness.maestro().run([ClickAction(title="Increment")])
    assert trace.error_code == "snapshot_incomplete"
    assert not harness.calls


@pytest.mark.parametrize("method", ["double_click", "right_click", "hover", "press", "scroll"])
def test_legacy_global_actions_are_rejected(harness, method):
    args = (ScrollAction(), None) if method == "scroll" else (PressAction(key_code=1),)
    with pytest.raises(ActionExecutionError) as error:
        getattr(harness.backend, method)(*args)
    assert error.value.code == "unsupported_in_background"
    assert not harness.calls


def test_dry_run_does_not_mutate_and_rejects_unsupported_action(harness):
    trace = harness.maestro().run([ClickAction(title="Increment")], dry_run=True)
    assert trace.ok and trace.verification_status == "not_applicable"
    assert not trace.may_have_modified
    trace = harness.maestro().run([PressAction(key_code=1)], dry_run=True)
    assert trace.error_code == "unsupported_in_background"
    assert not harness.calls


def test_prior_success_prevents_replay_of_partially_completed_sequence(harness):
    trace = MaestroWorkflow(harness.maestro()).run_with_retry(
        [
            ClickAction(title="Increment"),
            ClickAction(title="Missing"),
        ],
        delay=0,
    )
    assert not trace.ok and trace.may_have_modified
    assert len(harness.calls) == 1


def test_process_mouse_input_is_scoped_to_the_explicit_foreground_method():
    import mac_maestro.backends.ax as ax

    source = Path(ax.__file__).read_text()
    tree = ast.parse(source)
    forbidden = {
        "CGEventPost",
        "CGEventCreateKeyboardEvent",
        "activateWithOptions_",
        "makeKeyAndOrderFront_",
        "setFrontmost_",
    }
    assert not {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} & forbidden
    assert not {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} & forbidden
    foreground = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "click_foreground_visual_point"
    )
    foreground_nodes = set(ast.walk(foreground))
    mouse_input = {"CGEventPostToPid", "CGEventCreateMouseEvent"}
    for node in ast.walk(tree):
        symbol = node.id if isinstance(node, ast.Name) else getattr(node, "attr", None)
        if symbol in mouse_input:
            assert node in foreground_nodes


def test_focus_change_between_actions_blocks_the_next_dispatch(harness, monkeypatch):
    original = harness.backend.snapshot
    snapshots = 0

    def snapshot(bundle_id):
        nonlocal snapshots
        snapshots += 1
        if snapshots == 2:
            harness.focus_pid = 10
        return original(bundle_id)

    monkeypatch.setattr(harness.backend, "snapshot", snapshot)
    trace = harness.maestro().run([ClickAction(title="Increment"), ClickAction(title="Increment")])
    assert trace.error_code == "focus_changed"
    assert trace.may_have_modified
    assert len(harness.calls) == 1


def test_query_timeout_returns_failure_without_mutation(harness, monkeypatch):
    import mac_maestro.backends.ax as ax

    def timeout(*args):
        raise TimeoutError("query timeout")

    monkeypatch.setattr(ax, "AXUIElementCopyAttributeValue", timeout)
    trace = harness.maestro().run([ClickAction(title="Increment")])
    assert trace.error_code == "ax_query_failed"
    assert not trace.may_have_modified
    assert not harness.calls


def test_dispatch_exception_is_not_retried(harness, monkeypatch):
    import mac_maestro.backends.ax as ax

    def timeout(element, action):
        harness.calls.append(("press", element, action))
        raise TimeoutError("unknown result")

    monkeypatch.setattr(ax, "AXUIElementPerformAction", timeout)
    trace = MaestroWorkflow(harness.maestro()).run_with_retry(
        [ClickAction(title="Increment")], delay=0
    )
    assert trace.error_code == "ax_result_uncertain"
    assert trace.may_have_modified
    assert len(harness.calls) == 1


def test_readback_failure_and_rejection_never_repeat_assignment(harness):
    harness.write_error = -25205
    trace = MaestroWorkflow(harness.maestro()).run_with_retry(
        [
            TypeAction(text="after", target=ElementSelector(title="Value")),
        ],
        delay=0,
    )
    assert trace.error_code == "ax_error"
    assert trace.verification_status == "unverified"
    assert trace.may_have_modified
    assert len(harness.calls) == 1


def test_do_until_stops_after_a_failed_action(harness):
    harness.press_error = -25204
    success = MaestroWorkflow(harness.maestro()).do_until(
        lambda: harness.maestro().run([ClickAction(title="Increment")]),
        lambda: False,
        interval=0,
    )
    assert not success
    assert len(harness.calls) == 1


def test_focus_change_during_readback_prevents_verified_success(harness, monkeypatch):
    import mac_maestro.backends.ax as ax

    original = harness.read

    def read(element, attribute, out):
        result = original(element, attribute, out)
        if element == "field" and attribute == "AXValue" and harness.calls:
            harness.focus_pid = 10
        return result

    monkeypatch.setattr(ax, "AXUIElementCopyAttributeValue", read)
    trace = harness.maestro().run(
        [
            TypeAction(text="after", target=ElementSelector(title="Value")),
        ]
    )
    assert not trace.ok
    assert trace.error_code == "focus_changed"
    assert trace.may_have_modified
    assert trace.verification_status == "unverified"
    assert len(harness.calls) == 1


def test_foreground_window_must_belong_to_foreground_process(harness):
    harness.pids["user-window"] = 42
    trace = harness.maestro().run([ClickAction(title="Increment")])
    assert not trace.ok
    assert trace.error_code == "focus_unavailable"
    assert not trace.may_have_modified
    assert not harness.calls


def test_window_switch_during_focus_observation_prevents_dispatch(harness, monkeypatch):
    from types import SimpleNamespace

    import mac_maestro.backends.ax as ax

    reads = 0

    def frontmost():
        nonlocal reads
        reads += 1
        if reads == 2:
            harness.nodes["app9"]["AXFocusedWindow"] = "another-user-window"
        return harness.app(9)

    monkeypatch.setattr(
        ax,
        "NSWorkspace",
        SimpleNamespace(
            sharedWorkspace=lambda: SimpleNamespace(frontmostApplication=frontmost),
        ),
    )
    trace = harness.maestro().run([ClickAction(title="Increment")])
    assert trace.error_code == "focus_changed"
    assert not trace.may_have_modified
    assert not harness.calls


def test_focus_comparison_error_after_dispatch_returns_uncertainty(harness, monkeypatch):
    import mac_maestro.backends.ax as ax

    def compare(left, right):
        if harness.calls:
            raise ax.ObjCError("comparison unavailable")
        return left == right

    monkeypatch.setattr(ax, "CFEqual", compare)
    trace = harness.maestro().run([ClickAction(title="Increment")])
    assert not trace.ok
    assert trace.error_code == "focus_unavailable"
    assert trace.may_have_modified
    assert trace.verification_status == "unverified"
    assert len(harness.calls) == 1


@pytest.mark.parametrize(
    "name",
    [
        "messaging_timeout_seconds",
        "action_delay_seconds",
        "traversal_delay_seconds",
    ],
)
@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_timing_is_rejected_before_any_native_call(name, value):
    with pytest.raises(ValueError):
        AXBackendConfig(**{name: value})


def test_failed_readback_still_checks_focus_before_returning(harness, monkeypatch):
    import mac_maestro.backends.ax as ax

    original = harness.read

    def read(element, attribute, out):
        if element == "field" and attribute == "AXValue" and harness.calls:
            harness.focus_pid = 10
            return -25204, None
        return original(element, attribute, out)

    monkeypatch.setattr(ax, "AXUIElementCopyAttributeValue", read)
    trace = MaestroWorkflow(harness.maestro()).run_with_retry(
        [
            TypeAction(text="after", target=ElementSelector(title="Value")),
        ],
        delay=0,
    )
    assert trace.error_code == "focus_changed"
    assert trace.may_have_modified
    assert trace.verification_status == "unverified"
    assert len(harness.calls) == 1


def test_lost_focus_observability_during_readback_is_not_verified(harness, monkeypatch):
    import mac_maestro.backends.ax as ax

    original = harness.read

    def read(element, attribute, out):
        result = original(element, attribute, out)
        if element == "field" and attribute == "AXValue" and harness.calls:
            harness.nodes["app9"].clear()
        return result

    monkeypatch.setattr(ax, "AXUIElementCopyAttributeValue", read)
    trace = harness.maestro().run(
        [
            TypeAction(text="after", target=ElementSelector(title="Value")),
        ]
    )
    assert trace.error_code == "focus_unavailable"
    assert trace.may_have_modified
    assert trace.verification_status == "unverified"


def test_focus_comparison_failure_before_dispatch_does_not_modify(harness, monkeypatch):
    import mac_maestro.backends.ax as ax

    def compare(left, right):
        raise ax.ObjCError("cannot compare windows")

    monkeypatch.setattr(ax, "CFEqual", compare)
    trace = harness.maestro().run([ClickAction(title="Increment")])
    assert trace.error_code == "focus_unavailable"
    assert not trace.may_have_modified
    assert not harness.calls


def test_wait_requires_exact_title_even_if_role_matches(harness):
    with pytest.raises(MacMaestroError, match="Timeout waiting for element"):
        MaestroWorkflow(harness.maestro()).wait_for(
            ElementSelector(role="AXButton", title="Save"), timeout=0.01, interval=0.002
        )
    assert not harness.calls


def test_read_only_wait_can_observe_a_static_label_without_allowing_a_click(harness):
    selector = ElementSelector(role="AXStaticText", description=" Fixture COUNT ", enabled=None)
    maestro = harness.maestro()
    label = MaestroWorkflow(maestro).wait_for(selector, timeout=0.1, interval=0.01)
    assert label.value == "0" and not label.enabled
    result = maestro.run([ClickAction(**selector.model_dump())])
    assert result.error_code == "element_not_found" and not harness.calls


def test_wait_for_disabled_state_ignores_the_currently_enabled_control(harness):
    disabled = harness.nodes["button"].copy()
    disabled.update(AXEnabled=False, AXValue="disabled")
    harness.nodes["disabled"] = disabled
    harness.nodes["window"]["AXChildren"].append("disabled")
    workflow = MaestroWorkflow(harness.maestro())
    selector = ElementSelector(title="Increment", enabled=False)
    assert workflow.wait_for(selector, timeout=0.1).value == "disabled"
    assert workflow.wait_for(ElementSelector(title="Increment"), timeout=0.1).enabled
    assert not harness.calls


@pytest.mark.parametrize(
    "reason", ["accessibility_denied", "snapshot_incomplete", "element_ambiguous"]
)
def test_wait_preserves_nontransient_errors(harness, reason):
    if reason == "accessibility_denied":
        harness.trusted = False
    elif reason == "snapshot_incomplete":
        harness.backend.config = AXBackendConfig(snapshot_max_children=1)
    else:
        harness.nodes["window"]["AXChildren"].append("button")
    with pytest.raises(MacMaestroError) as error:
        MaestroWorkflow(harness.maestro()).wait_for(
            ElementSelector(title="Increment"), timeout=0.02, interval=0.005
        )
    assert error.value.code == reason
    assert len(harness.prompts) == 1
    assert not harness.calls


@pytest.mark.parametrize("observed", [True, False])
def test_waiting_for_a_delayed_effect_never_repeats_a_press(harness, observed):
    readings = []

    def condition():
        readings.append(harness.nodes["counter"]["AXValue"])
        return len(readings) == 3 and observed

    completed = MaestroWorkflow(harness.maestro()).do_until(
        lambda: harness.maestro().run([ClickAction(title="Increment")]),
        condition,
        max_attempts=3,
        interval=0,
    )
    assert completed == observed
    assert readings == ["1", "1", "1"]
    assert harness.calls == [("press", "button", "AXPress")]


@pytest.mark.parametrize("invalid", [float("inf"), float("nan"), -1, True])
def test_invalid_intervals_do_not_dispatch(harness, invalid):
    flow = MaestroWorkflow(harness.maestro())
    with pytest.raises(ValueError):
        flow.run_with_retry([ClickAction(title="Increment")], delay=invalid)
    with pytest.raises(ValueError):
        flow.do_until(lambda: harness.maestro().run([]), lambda: False, interval=invalid)
    with pytest.raises(ValueError):
        flow.wait_for(ElementSelector(title="Increment"), interval=invalid)
    assert not harness.calls and not harness.prompts
