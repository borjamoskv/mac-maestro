import asyncio

import pytest

pytest.importorskip("ApplicationServices")
from _ax_harness import Harness

from mac_maestro import ClickAction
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
