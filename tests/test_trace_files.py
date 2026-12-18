import json

import pytest

from mac_maestro import AXNodeSnapshot, ClickAction, MacMaestro, RunTrace, TraceEvent
from mac_maestro.backends.mock import MockBackend
from mac_maestro.moskvbot import MoskvBot
from mac_maestro.replay import TraceDiffEngine
from mac_maestro.trace_diff import main, read_trace


def visual(**fields):
    result = {
        "ok": True,
        "method": "accessibility",
        "verification_status": "verified",
        "may_have_modified": True,
        "verification": {"reads": 2, "duration_ms": 54.0, "observation_ms": 10.1},
    }
    return {**result, **fields}


def test_read_click_results_compares_method_and_checks_but_ignores_timing():
    before = read_trace(json.dumps(visual()))
    assert before.verification.reads == 2
    metrics = {"reads": 7, "duration_ms": 90, "observation_ms": 12}
    changed = {"isError": False, "structuredContent": visual(verification=metrics)}
    after = read_trace(json.dumps(changed))
    assert not TraceDiffEngine().compare(before, after).findings
    assert read_trace(before.to_ndjson()) == before
    for new_result, code in (
        (visual(method="foreground"), "visual_method_mismatch"),
        (visual(point=[0.1, 0.2]), "visual_point_mismatch"),
        (visual(verification=None), "verification_check_mismatch"),
    ):
        diff = TraceDiffEngine().compare(before, read_trace(json.dumps(new_result)))
        assert not diff.ok and [f.code for f in diff.findings] == [code]


def test_envelope_compares_with_json_and_ndjson_without_dispatch(tmp_path, capsys, monkeypatch):
    backend = MockBackend(root=AXNodeSnapshot(element_id="save", role="AXButton", title="Save"))
    maestro = MacMaestro("test.app", backend)
    bot = MoskvBot(maestro, planner=lambda _: [ClickAction(role="AXButton", title="Save")])
    envelope = bot.step("private intent", dry_run=True)
    trace = RunTrace.model_validate(envelope["payload"]["trace"])
    assert trace.ok and trace.dry_run
    monkeypatch.setattr(MacMaestro, "run", lambda *a, **k: pytest.fail("unexpected dispatch"))
    before = tmp_path / "before.json"
    before.write_text(json.dumps(envelope))
    after = tmp_path / "after.trace"
    for text in (trace.to_json(), trace.to_ndjson()):
        after.write_text(text)
        assert main([str(before), str(after)]) == 0
        output = capsys.readouterr()
        report = json.loads(output.out)
        assert report["ok"] and not report["findings"]
        assert report["before"] == report["after"]
        assert report["before"]["dry_run"] and report["before"]["event_count"]
        assert "private" not in output.out and not output.err
    assert not backend.executed

    with pytest.raises(ValueError):
        read_trace(json.dumps({**envelope, "dry_run": False}))
    envelope["payload"]["actions"][0]["title"] = "Cancel"
    with pytest.raises(ValueError):
        read_trace(json.dumps(envelope))


def test_cli_separates_comparison_from_action_success_and_omits_ui_data(tmp_path, capsys):
    def write(label):
        path = tmp_path / f"private-{label}"
        event = TraceEvent(
            phase="match",
            action_index=0,
            action_kind=f"private-{label}",
            message="private UI message",
            payload={
                "element_id": f"private-control-{label}",
                "node": {
                    "element_id": f"private-control-{label}",
                    "role": "AXButton",
                    "title": f"private-{label}",
                    "value": "private text",
                },
            },
        )
        trace = RunTrace(
            ok=False,
            error=f"private-error-{label}",
            error_code=f"private-code-{label}",
            verification_status="unverified",
            may_have_modified=True,
            events=[event],
        )
        path.write_text(trace.to_json())
        return str(path)

    before, after = write("first"), write("second")
    assert main([before, before]) == 0
    same = json.loads(capsys.readouterr().out)
    assert same["ok"] and not same["before"]["ok"] and not same["after"]["ok"]
    assert main([before, after]) == 1
    output = capsys.readouterr()
    assert "private" not in output.out and not output.err
    diff = json.loads(output.out)
    assert not diff["ok"] and diff["severity"] == "critical"
    assert diff["after"]["may_have_modified"]
    assert diff["after"]["error_code"] == "other" and diff["after"]["has_match_identity"]
    assert "matched_element_drift" in {f["code"] for f in diff["findings"]}


@pytest.mark.parametrize(
    "invalid",
    [
        '{"ok": true}',
        '{"ok": "false", "events": []}',
        '{"ok": false, "ok": true, "events": []}',
        '{"ok": true, "events": [], "verification": {"reads": NaN}}',
        '{"ok": true, "events": [], "verification": {"duration_ms": 1e500}}',
        '{"type": "trace_start", "ok": true}\n{"phase": "match"}',
        '{"ok": true, "events": [], "unexpected": "private value"}',
        json.dumps({"structuredContent": visual(), "isError": True}),
        json.dumps(visual(verification={"reads": True, "duration_ms": 0, "observation_ms": 0})),
        json.dumps(visual(verification={"reads": 2, "duration_ms": -1, "observation_ms": 0})),
        json.dumps(visual(verification={"reads": 1, "duration_ms": 10, "observation_ms": 1})),
        json.dumps(visual(verification={"reads": 2, "duration_ms": 1, "observation_ms": 2})),
        json.dumps(visual(error_code="verification_timeout")),
        json.dumps(visual(point=[1, 0])),
        json.dumps(visual(method="unknown")),
    ],
)
def test_invalid_files_fail_without_echoing_content_or_paths(invalid, tmp_path, capsys):
    path = tmp_path / "private-file"
    path.write_text(invalid)
    assert main([str(path), str(path)]) == 2
    output = capsys.readouterr()
    assert not output.out
    assert output.err == "Invalid or incomplete before trace.\n"


def test_unreadable_or_non_utf8_second_file_is_distinct_from_drift(tmp_path, capsys):
    before, after = tmp_path / "before", tmp_path / "private-file"
    before.write_text(RunTrace(ok=True).to_json())
    assert main([str(before), str(after)]) == 2
    assert capsys.readouterr().err == "Cannot read the after file.\n"
    after.write_bytes(b"\xff")
    assert main([str(before), str(after)]) == 2
    assert capsys.readouterr().err == "Invalid or incomplete after trace.\n"


@pytest.mark.parametrize(
    "payload",
    [
        {"verification_status": "almost"},
        {"may_have_modified": "false"},
        {"confidence": True},
        {"confidence": -0.5},
        {"element_id": 10},
        {"candidates": [{"confidence": 0.9}]},
        {"element_id": "save", "node": {"element_id": "delete", "role": "AXButton"}},
    ],
)
def test_invalid_nested_outcomes_and_matches_fail_in_both_formats(payload):
    event = TraceEvent(
        phase="match", action_kind="click", action_index=0, message="test", payload=payload
    )
    trace = RunTrace(ok=True, events=[event])
    for data in (trace.to_json(), trace.to_ndjson()):
        with pytest.raises(ValueError):
            read_trace(data)


def test_visual_timeout_reports_uncertainty_without_claiming_a_known_control(tmp_path, capsys):
    before, after = tmp_path / "verified", tmp_path / "timeout"
    before.write_text(json.dumps(visual()))
    timeout = visual(
        ok=False,
        error_code="verification_timeout",
        error="private",
        verification_status="unverified",
    )
    after.write_text(json.dumps(timeout))
    assert main(["--require-verified", str(before), str(after)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["after"]["error_code"] == "verification_timeout"
    assert not result["after"]["has_match_identity"]
    assert result["after"]["may_have_modified"]
    assert "private" not in json.dumps(result)
    flags = {f["code"] for f in result["findings"]}
    assert "after_verification_required" in flags and "before_verification_required" not in flags


def test_a_candidate_must_reference_its_own_snapshot():
    bad = RunTrace(ok=False).model_dump(mode="json")
    bad["candidates"] = [
        {
            "element_id": "save",
            "confidence": 0.8,
            "node": {"element_id": "other", "role": "AXButton"},
        }
    ]
    with pytest.raises(ValueError, match="Candidate"):
        read_trace(json.dumps(bad))


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, 0),
        ({"verification_status": "unverified"}, 1),
        ({"verification_status": "not_applicable"}, 1),
        ({"verification_status": "failed"}, 1),
        ({"dry_run": True}, 1),
        ({"ok": False}, 1),
    ],
)
def test_strict_comparison_requires_two_successful_verified_executions(
    changes, expected, tmp_path, capsys
):
    trace = RunTrace(ok=True, verification_status="verified", may_have_modified=True)
    path = tmp_path / "trace.json"
    path.write_text(trace.model_copy(update=changes).to_json())
    assert main(["--require-verified", str(path), str(path)]) == expected
    report = json.loads(capsys.readouterr().out)
    assert report["require_verified"] and report["ok"] is (expected == 0)
    codes = {f["code"] for f in report["findings"]}
    assert codes == (
        {"before_verification_required", "after_verification_required"} if expected else set()
    )
