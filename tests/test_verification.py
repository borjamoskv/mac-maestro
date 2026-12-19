import asyncio
import math
import weakref
from types import SimpleNamespace

import pytest

pytest.importorskip("ApplicationServices")
from _ax_harness import Harness

from mac_maestro import ClickAction, verification
from mac_maestro.backends import ax
from mac_maestro.verification import ClickVerification


@pytest.fixture
def observed(monkeypatch):
    harness = Harness(monkeypatch.setattr)
    harness.nodes["button"]["AXWindow"] = "window"
    harness.nodes["counter"]["AXWindow"] = "window"
    check = ClickVerification(
        {
            "target": {"role": "AXStaticText", "description": "Fixture count"},
            "from_value": "0",
            "to_value": "1",
            "timeout_ms": 500,
        }
    )
    harness.backend._verification = check
    return harness, check


def dispatch(harness):
    return harness.maestro().run([ClickAction(title="Increment")]).model_dump(mode="json")


def test_delayed_value_verifies_without_resending_and_never_uses_an_interactive_selector(
    observed, monkeypatch
):
    harness, check = observed
    stale = True

    def read(element, attribute, out):
        nonlocal stale
        if element == "counter" and attribute == "AXValue" and harness.calls and stale:
            stale = False
            return 0, "0"
        return harness.read(element, attribute, out)

    monkeypatch.setattr(ax, "AXUIElementCopyAttributeValue", read)
    result = dispatch(harness)
    asyncio.run(check.finish(result))
    assert result["verification_status"] == "verified" and result["ok"]
    assert result["verification"]["reads"] == 3
    assert len(harness.calls) == 1


@pytest.mark.parametrize("change", ["duplicate", "no_window", "wrong_window", "missing", "hidden"])
def test_failed_initial_observation_cannot_dispatch(observed, change):
    harness, check = observed
    if change == "duplicate":
        harness.nodes["window"]["AXChildren"].append("counter")
    elif change == "no_window":
        harness.nodes["button"].pop("AXWindow")
    elif change == "wrong_window":
        harness.nodes["counter"]["AXWindow"] = "other-window"
    elif change == "hidden":
        harness.nodes["counter"]["AXVisible"] = False
    else:
        harness.nodes["counter"].pop("AXValue")
    payload = dispatch(harness)
    asyncio.run(check.finish(payload))
    assert not payload["ok"] and not payload["may_have_modified"]
    assert not harness.calls


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("focus", "focus_changed"),
        ("pid", "target_process_changed"),
        ("duplicate", "verification_unavailable"),
        ("removed", "verification_unavailable"),
        ("replaced", "verification_unavailable"),
        ("window", "verification_unavailable"),
    ],
)
def test_unreliable_postcondition_preserves_possible_modification(observed, change, code):
    harness, check = observed
    payload = dispatch(harness)
    assert payload["ok"]
    if change == "focus":
        harness.focus_pid = 10
    elif change == "pid":
        harness.target_pid = 8
    elif change == "duplicate":
        harness.nodes["window"]["AXChildren"].append("counter")
    elif change == "window":
        harness.nodes["counter"]["AXWindow"] = "other-window"
    elif change == "replaced":
        harness.nodes["window"]["AXChildren"][-1] = "other"
        harness.nodes["other"] = harness.nodes["counter"].copy()
        harness.pids["other"] = 7
    else:
        harness.nodes["window"]["AXChildren"].pop()
    asyncio.run(check.finish(payload))
    assert not payload["ok"] and payload["error_code"] == code
    assert payload["may_have_modified"] and payload["verification_status"] == "unverified"
    assert len(harness.calls) == 1


def test_indeterminate_dispatch_cannot_be_promoted_by_a_later_value(observed):
    harness, check = observed
    harness.press_error = -25204
    payload = dispatch(harness)
    harness.nodes["counter"]["AXValue"] = "1"
    asyncio.run(check.finish(payload))
    assert payload["error_code"] == "ax_timeout"
    assert payload["may_have_modified"] and payload["verification"]["reads"] == 1
    assert len(harness.calls) == 1


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("process", "target_process_changed"),
        ("window", "visual_window_mismatch"),
        ("owner", "verification_unavailable"),
        ("lost_owner", "verification_unavailable"),
        ("hidden", "verification_unavailable"),
        ("renamed", "verification_unavailable"),
        ("focus", "focus_changed"),
    ],
)
def test_changes_during_the_value_read_cannot_certify_a_click(observed, monkeypatch, change, code):
    harness, check = observed
    result = dispatch(harness)

    def read(element, attribute, out):
        response = harness.read(element, attribute, out)
        if (element, attribute) == ("counter", "AXValue"):
            if change == "process":
                harness.target_pid = 8
            elif change == "window":
                harness.pids["window"] = 8
            elif change == "owner":
                harness.nodes["counter"]["AXWindow"] = "other-window"
            elif change == "lost_owner":
                harness.nodes["counter"].pop("AXWindow")
            elif change == "hidden":
                harness.nodes["counter"]["AXVisible"] = False
            elif change == "renamed":
                harness.nodes["counter"]["AXDescription"] = "Other label"
            else:
                harness.focus_pid = 10
        return response

    monkeypatch.setattr(ax, "AXUIElementCopyAttributeValue", read)
    asyncio.run(check.finish(result))
    assert not result["ok"] and result["error_code"] == code
    assert result["may_have_modified"] and result["verification_status"] == "unverified"
    assert len(harness.calls) == 1


def test_precondition_uses_the_value_after_the_last_sibling_is_searched(observed, monkeypatch):
    harness, check = observed
    harness.nodes["window"]["AXChildren"] = ["button", "counter", "field"]
    binding = False

    def read(element, attribute, out):
        nonlocal binding
        if (element, attribute) == ("button", "AXWindow"):
            binding = True
        elif binding and (element, attribute) == ("field", "AXChildren"):
            harness.nodes["counter"]["AXValue"] = "1"
        return harness.read(element, attribute, out)

    monkeypatch.setattr(ax, "AXUIElementCopyAttributeValue", read)
    result = dispatch(harness)
    asyncio.run(check.finish(result))
    assert result["error_code"] == "precondition_failed"
    assert not result["may_have_modified"] and not harness.calls


def test_observation_normalizes_selector_fields_but_compares_values_verbatim(observed):
    harness, check = observed
    harness.nodes["counter"].update(AXRole=" axSTATICtext ", AXDescription=" FIXTURE COUNT ")
    harness.nodes["counter"]["AXValue"] = " 0 "
    result = dispatch(harness)
    asyncio.run(check.finish(result))
    assert result["error_code"] == "precondition_failed" and not harness.calls


@pytest.mark.parametrize("dispatched", [True, False])
def test_finished_check_releases_its_reader_even_if_dispatch_failed(observed, dispatched):
    _, check = observed

    class Reader:
        def __init__(self):
            self.values = iter(["0", "1"])

        def __call__(self):
            return next(self.values)

    reader = Reader()
    reference = weakref.ref(reader)
    check.bind(reader)
    del reader
    assert reference() is not None
    asyncio.run(check.finish({"ok": dispatched}))
    assert reference() is None


@pytest.mark.parametrize("change", ["window", "unpressable"])
def test_a_click_is_blocked_if_its_target_changes_during_the_precondition(
    observed, monkeypatch, change
):
    harness, check = observed
    binding = False

    def read(element, attribute, out):
        nonlocal binding
        if (element, attribute) == ("button", "AXWindow"):
            binding = True
        if binding and (element, attribute) == ("counter", "AXValue"):
            if change == "window":
                harness.nodes["button"]["AXWindow"] = "other-window"
            else:
                harness.actions["button"] = []
        return harness.read(element, attribute, out)

    monkeypatch.setattr(ax, "AXUIElementCopyAttributeValue", read)
    result = dispatch(harness)
    asyncio.run(check.finish(result))
    assert not result["ok"] and not result["may_have_modified"]
    assert binding and not harness.calls


def test_only_the_unique_target_value_is_read_after_traversing_the_window(observed, monkeypatch):
    harness, check = observed
    for i in range(96):
        element = f"field{i}"
        harness.nodes[element] = harness.nodes["field"].copy()
        harness.nodes["window"]["AXChildren"].append(element)
    result = dispatch(harness)
    reads = []

    def read(element, attribute, out):
        if element != "app9":
            reads.append((element, attribute))
        return harness.read(element, attribute, out)

    def unexpected(*args):
        pytest.fail("A read-only observation checked action or write capabilities.")

    monkeypatch.setattr(ax, "AXUIElementCopyAttributeValue", read)
    monkeypatch.setattr(ax, "AXUIElementCopyActionNames", unexpected)
    monkeypatch.setattr(ax, "AXUIElementIsAttributeSettable", unexpected)
    asyncio.run(check.finish(result))
    assert result["ok"] and result["verification_status"] == "verified"
    assert [node for node, attr in reads if attr == "AXValue"] == ["counter"]
    assert reads.index(("field95", "AXChildren")) < reads.index(("counter", "AXValue"))
    assert sum(attr == "AXChildren" for _, attr in reads) == 100
    assert len(reads) <= 220


@pytest.mark.parametrize("start", [128.0, math.nextafter(128.0, 0.0)])
def test_expired_observation_stops_inside_the_traversal_and_preserves_focus_checks(
    observed, monkeypatch, start
):
    harness, check = observed
    result = dispatch(harness)
    clock = [start]
    monkeypatch.setattr(verification, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    after_deadline = []
    timeouts = []

    def read(element, attribute, out):
        if (element, attribute) == ("button", "AXRole"):
            clock[0] += 1
        elif clock[0] > start + check.timeout:
            after_deadline.append((element, attribute))
        return harness.read(element, attribute, out)

    def timeout(element, seconds):
        if element == "button":
            timeouts.append(seconds)
        return 0

    monkeypatch.setattr(ax, "AXUIElementCopyAttributeValue", read)
    monkeypatch.setattr(ax, "AXUIElementSetMessagingTimeout", timeout)
    asyncio.run(check.finish(result))
    assert result["error_code"] == "verification_timeout" and result["may_have_modified"]
    # Subtracting the start from the rounded deadline can lose one clock tick.
    assert timeouts == [pytest.approx(check.timeout, rel=0, abs=math.ulp(start))]
    assert after_deadline == [("app9", "AXFocusedWindow")] * 2
    assert len(harness.calls) == 1


@pytest.mark.parametrize("limit", ["depth", "children"])
def test_a_partial_search_cannot_prove_uniqueness_even_after_finding_the_label(observed, limit):
    harness, check = observed
    harness.backend.config = ax.AXBackendConfig(
        snapshot_max_depth=1, snapshot_max_children=3, action_delay_seconds=0
    )
    result = dispatch(harness)
    if limit == "depth":
        harness.nodes["counter"]["AXChildren"] = ["field"]
    else:
        harness.nodes["window"]["AXChildren"].append("field")
    asyncio.run(check.finish(result))
    assert result["error_code"] == "verification_unavailable"
    assert result["may_have_modified"] and len(harness.calls) == 1


@pytest.mark.parametrize("valid", [True, False])
def test_visual_guard_is_rechecked_before_press_without_retrying(observed, valid):
    from mac_maestro.local_vision import VisionError

    harness, check = observed
    checks = []

    def authorize():
        assert not harness.calls
        checks.append(True)
        if not valid:
            raise VisionError("Stale frame.", code="vision_stale")

    check.before_press = authorize
    payload = dispatch(harness)
    asyncio.run(check.finish(payload))
    assert checks == [True]
    assert payload["ok"] is valid
    assert len(harness.calls) == int(valid)
    assert payload["may_have_modified"] is valid
    if not valid:
        assert payload["error_code"] == "vision_stale"
