import json

import pytest

from mac_maestro import (
    ClickAction,
    DoubleClickAction,
    HoverAction,
    MacMaestro,
    RightClickAction,
    RunTrace,
    ScrollAction,
)
from mac_maestro.backends.mock import MockBackend
from mac_maestro.models import AXNodeSnapshot
from mac_maestro.replay import TraceDiffEngine


@pytest.mark.parametrize(
    ("title", "description", "truncated", "expected_error"),
    [
        ("Cancel", None, False, "confidence_below_threshold"),
        ("Save", "Save changes", False, "confidence_below_threshold"),
        ("Save", None, True, "snapshot_incomplete"),
        (" save ", None, False, None),
    ],
)
def test_fallback_exact_requires_all_fields_and_complete_coverage(
    title, description, truncated, expected_error
):
    root = AXNodeSnapshot(element_id="save", role="AXButton", title="Save", truncated=truncated)
    backend = MockBackend(root=root)
    maestro = MacMaestro(
        "test.fixture", backend=backend, min_confidence=0.95, on_below_threshold="fallback_exact"
    )
    trace = maestro.run([ClickAction(role="AXButton", title=title, description=description)])
    assert trace.error_code == expected_error
    if expected_error:
        assert not trace.ok and not trace.may_have_modified and not backend.executed
    else:
        assert trace.ok and backend.executed == [{"kind": "click", "element_id": "save"}]


@pytest.mark.parametrize("policy", ["abort", "emit_candidates", "fallback_exact"])
def test_threshold_policies_score_each_node_once_and_retain_ordered_candidates(policy, monkeypatch):
    from mac_maestro import matcher

    root = AXNodeSnapshot(
        element_id="window",
        role="AXWindow",
        children=[
            AXNodeSnapshot(element_id="cancel", role="AXButton", title="Cancel"),
            AXNodeSnapshot(element_id="save", role="AXButton", title="Save"),
        ],
    )
    backend = MockBackend(root=root)
    maestro = MacMaestro("test.fixture", backend, min_confidence=0.95, on_below_threshold=policy)
    scored = []
    original = matcher.score_node

    def score(node, selector, weights=None):
        scored.append(node.element_id)
        return original(node, selector, weights)

    monkeypatch.setattr(matcher, "score_node", score)
    result = maestro.run([ClickAction(role="AXButton", title="Save")], dry_run=True)
    assert sorted(scored) == ["cancel", "save", "window"]
    assert result.ok == (policy != "abort")
    assert not backend.executed and not result.may_have_modified
    if policy == "emit_candidates":
        assert [match.element_id for match in result.candidates] == ["save", "cancel"]
    if policy == "abort":
        assert result.error_code == "confidence_below_threshold"


def test_serialized_trace_preserves_nested_match_data_and_exposes_confidence_drift():
    root = AXNodeSnapshot(element_id="save", role="AXButton", title="Save")
    maestro = MacMaestro("test.fixture", MockBackend(root=root))
    result = maestro.run([ClickAction(role="AXButton", title="Save")])
    restored = RunTrace.model_validate_json(result.to_json())
    assert restored == result
    header, *events, footer = [json.loads(line) for line in result.to_ndjson().splitlines()]
    assert header["verification_status"] == "unverified" and header["may_have_modified"]
    assert footer["ok"] and events == [e.model_dump(mode="json") for e in result.events]
    match = next(e for e in restored.events if e.phase == "match")
    assert match.payload["node"]["title"] == "Save"
    match.payload["confidence"] = 0.1
    diff = TraceDiffEngine().compare(result, restored)
    assert not diff.ok and [finding.code for finding in diff.findings] == ["confidence_drift_high"]


def test_runtime_click_flow() -> None:
    root = AXNodeSnapshot(
        element_id="root",
        role="AXWindow",
        title="Main",
        children=[
            AXNodeSnapshot(
                element_id="btn_new",
                role="AXButton",
                title="New Document",
            )
        ],
    )
    backend = MockBackend(root=root)
    maestro = MacMaestro(bundle_id="com.apple.TextEdit", backend=backend)

    trace = maestro.run([ClickAction(role="AXButton", title="New Document")])

    assert trace.ok is True
    assert backend.executed[0]["kind"] == "click"
    assert backend.executed[0]["element_id"] == "btn_new"


def test_runtime_new_actions() -> None:
    root = AXNodeSnapshot(
        element_id="root",
        role="AXWindow",
        title="Main",
        children=[
            AXNodeSnapshot(
                element_id="btn_new",
                role="AXButton",
                title="New Document",
            )
        ],
    )
    backend = MockBackend(root=root)
    maestro = MacMaestro(bundle_id="com.apple.TextEdit", backend=backend)

    # Double click
    trace = maestro.run([DoubleClickAction(role="AXButton", title="New Document")])
    assert trace.ok is True
    assert backend.executed[-1]["kind"] == "double_click"
    assert backend.executed[-1]["element_id"] == "btn_new"

    # Right click
    trace = maestro.run([RightClickAction(role="AXButton", title="New Document")])
    assert trace.ok is True
    assert backend.executed[-1]["kind"] == "right_click"
    assert backend.executed[-1]["element_id"] == "btn_new"

    # Hover
    trace = maestro.run([HoverAction(role="AXButton", title="New Document")])
    assert trace.ok is True
    assert backend.executed[-1]["kind"] == "hover"
    assert backend.executed[-1]["element_id"] == "btn_new"

    # Scroll with target
    scroll_action = ScrollAction(
        direction="down",
        amount=5,
        target=ClickAction(role="AXButton", title="New Document"),
    )
    trace = maestro.run([scroll_action])
    assert trace.ok is True
    assert backend.executed[-1]["kind"] == "scroll"
    assert backend.executed[-1]["direction"] == "down"
    assert backend.executed[-1]["amount"] == 5
    assert backend.executed[-1]["element_id"] == "btn_new"

    # Scroll without target
    trace = maestro.run([ScrollAction(direction="up", amount=2)])
    assert trace.ok is True
    assert backend.executed[-1]["kind"] == "scroll"
    assert backend.executed[-1]["direction"] == "up"
    assert backend.executed[-1]["amount"] == 2
    assert backend.executed[-1]["element_id"] is None

