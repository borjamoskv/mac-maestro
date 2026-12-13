import json

import pytest

from mac_maestro import AXNodeSnapshot, ClickAction, ElementMatch, MacMaestro, RunTrace, TraceEvent
from mac_maestro.backends.mock import MockBackend
from mac_maestro.replay import ReplayEngine, TraceDiffEngine


def match(element_id="save", title="Save", confidence=0.8):
    node = AXNodeSnapshot(element_id=element_id, role="AXButton", title=title)
    return ElementMatch(element_id=element_id, node=node, confidence=confidence)


def event(phase, **payload):
    return TraceEvent(
        phase=phase, action_index=0, action_kind="click", message="private", payload=payload
    )


def codes(before, after):
    diff = TraceDiffEngine().compare(before, after)
    assert not diff.ok
    return {f.code for f in diff.findings}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("ok", False),
        ("dry_run", True),
        ("error_code", "verification_timeout"),
        ("verification_status", "unverified"),
        ("may_have_modified", False),
    ],
)
def test_a_changed_outcome_is_visible_even_without_events(field, value):
    before = RunTrace(ok=True, verification_status="verified", may_have_modified=True)
    after = before.model_copy(update={field: value})
    assert f"{field}_mismatch" in codes(before, after)


def test_preview_does_not_confirm_a_previous_write_or_repeat_it():
    backend = MockBackend(root=match().node)
    maestro = MacMaestro("test.app", backend)
    click = ClickAction(role="AXButton", title="Save")
    live = maestro.run([click])
    envelope = {"payload": {"actions": [click.model_dump()], "trace": live.model_dump()}}
    result = ReplayEngine(maestro).replay(envelope)
    assert result.trace.dry_run and result.replay_ok
    assert len(backend.executed) == 1
    assert not result.diff.ok
    assert "dry_run_mismatch" in {finding.code for finding in result.diff.findings}


@pytest.mark.parametrize(
    ("phase", "field", "before", "after"),
    [
        ("snapshot", "bundle_id", "test.app", "other.app"),
        ("result", "verification_status", "verified", "unverified"),
        ("error", "may_have_modified", False, True),
        ("error", "error_code", "precondition_failed", "verification_timeout"),
        ("execute", "element_id", "save", None),
        ("execute", "key_code", 12, 13),
        ("execute", "chars", 1, 5),
        ("match", "confidence", 0.8, None),
        ("match", "confidence", 1.0, True),
    ],
)
def test_event_changes_are_detected_when_aggregate_outcomes_match(phase, field, before, after):
    left = RunTrace(ok=True, events=[event(phase, **{field: before})])
    right = RunTrace(ok=True, events=[event(phase, **{field: after})])
    assert codes(left, right)


def test_event_for_another_action_is_detected():
    before = RunTrace(ok=True, events=[event("result")])
    after = before.model_copy(deep=True)
    after.events[0].action_index = 1
    assert "action_index_mismatch" in codes(before, after)


def test_ax_generation_is_transient_but_bundle_path_and_control_identity_matter():
    def trace(ident, title="Save"):
        selected = match(ident, title)
        return RunTrace(
            ok=True,
            events=[
                event("snapshot", bundle_id="test.app"),
                event("match", **selected.model_dump(mode="json")),
                event("execute", element_id=ident),
            ],
            candidates=[selected],
        )

    before = trace("test.app:3:root/0/1")
    changed = trace("test.app:27:root/0/1")
    changed.events[1].payload["node"]["value"] = "private field contents"
    assert not TraceDiffEngine().compare(before, changed).findings
    for other in (
        trace("test.app:4:root/0/2"),
        trace("other.app:4:root/0/1"),
        trace("test.app:3:root/0/1", "Delete"),
    ):
        assert "matched_element_drift" in codes(before, other)
    assert "matched_element_drift" in codes(trace("opaque:1:save"), trace("opaque:2:save"))


@pytest.mark.parametrize(
    ("previous", "current", "expected"),
    [(1.0, 0.8, "high"), (0.7, 0.65, "low"), (0.7, 0.651, "none")],
)
def test_decimal_confidence_boundaries_are_inclusive(previous, current, expected):
    def trace(value):
        return RunTrace(ok=True, events=[event("match", confidence=value)])

    diff = TraceDiffEngine().compare(trace(previous), trace(current))
    assert diff.severity == expected
    assert diff.ok == (expected != "high")


@pytest.mark.parametrize(
    "after",
    [
        [match("cancel"), match()],
        [match(), match("delete")],
        [match(), match()],
        [match(), match("cancel", "Delete")],
        [match(), match("cancel", confidence=0.2)],
        [match()],
    ],
)
def test_candidate_changes_are_detected_in_results_and_threshold_events(after):
    before = [match(), match("cancel")]
    assert codes(RunTrace(ok=True, candidates=before), RunTrace(ok=True, candidates=after))

    def threshold(items):
        candidates = [m.model_dump(mode="json") for m in items]
        return RunTrace(ok=False, events=[event("match", candidates=candidates, policy="abort")])

    assert codes(threshold(before), threshold(after))


def test_ndjson_round_trip_keeps_candidates_and_nested_events_and_reads_legacy_records():
    original = RunTrace(
        ok=False,
        error="No match\nTry again",
        error_code="element_not_found",
        events=[event("match", **match().model_dump(mode="json")), event("error")],
        candidates=[match(), match("cancel")],
    )
    encoded = original.to_ndjson()
    header, *events, footer = [json.loads(line) for line in encoded.splitlines()]
    assert header["event_count"] == 2 and header["candidates"][1]["element_id"] == "cancel"
    assert RunTrace.from_ndjson(encoded + "\n") == original
    del header["event_count"], header["candidates"]
    legacy = "\n".join(map(json.dumps, [header, *events, footer]))
    assert RunTrace.from_ndjson(legacy) == original.model_copy(update={"candidates": []})


def test_incomplete_or_mixed_ndjson_cannot_pass_as_a_trace():
    start, body, end = RunTrace(ok=True, events=[event("execute")]).to_ndjson().splitlines()
    for lines in (
        [],
        [start],
        [body, end],
        [start, body],
        [start, end],
        [start, body, body, end],
        [start, body, end, end],
        [start, "{}", end],
        [start, body, "[]"],
        [start, body, '{"type":"trace_end","ok":false}'],
        [start, body, '{"type":"trace_end","ok":1}'],
    ):
        with pytest.raises(ValueError):
            RunTrace.from_ndjson("\n".join(lines))


def test_legacy_recovery_uses_only_rankings_the_runtime_would_have_emitted():
    backend = MockBackend(root=match().node)
    maestro = MacMaestro(
        "test.app", backend, min_confidence=0.99, on_below_threshold="emit_candidates"
    )
    trace = maestro.run([ClickAction(title="Save")] * 2, dry_run=True)
    assert len(trace.candidates) == 2
    header, *records = trace.to_ndjson().splitlines()
    legacy = json.loads(header)
    del legacy["event_count"], legacy["candidates"]
    old = "\n".join([json.dumps(legacy), *records])
    assert RunTrace.from_ndjson(old) == trace
    assert not RunTrace.from_ndjson(old.replace("emit_candidates", "abort")).candidates
