import asyncio
import json
from pathlib import Path

import pytest

pytest.importorskip("ApplicationServices")
from _ax_harness import Harness
from _self_test_harness import FakeFixture

from mac_maestro import mcp_server
from mac_maestro.diagnostics import PACKAGE_VERSION, RuntimeServices, source_fingerprint
from mac_maestro.errors import MacMaestroError


@pytest.fixture
def setup(monkeypatch, tmp_path):
    harness = Harness(monkeypatch.setattr)
    monkeypatch.setattr(mcp_server, "get_maestro", lambda bundle: harness.maestro())
    monkeypatch.setattr(FakeFixture, "instances", [])
    monkeypatch.setattr(FakeFixture, "delay", 0)
    monkeypatch.setattr(FakeFixture, "hook", staticmethod(lambda phase: None))
    # Keep test reports isolated, including reports intentionally left after cancellation.
    import mac_maestro.diagnostics as diagnostics

    monkeypatch.setattr(diagnostics.tempfile, "tempdir", str(tmp_path))
    runtime = RuntimeServices(
        mcp_server._execute_ui, monitor_factory=lambda: harness.backend, fixture_factory=FakeFixture
    )
    return runtime, harness


def test_status_reads_permissions_identity_and_sources_without_reading_documents(
    setup, monkeypatch
):
    runtime, harness = setup

    def reject(*args):
        pytest.fail("A diagnostic read a target document.")

    monkeypatch.setattr(harness.backend, "snapshot", reject)
    status = runtime.status("test.fixture")
    assert status["package_version"] == PACKAGE_VERSION
    assert status["mode"] == "strict_background"
    assert status["source"]["matches_startup"]
    assert status["focus"] == {"observable": True}
    assert status["target"]["pid"] == 7
    assert not harness.calls
    assert "user-window" not in json.dumps(status)
    assert all(not list(options.values())[0] for options in harness.prompts)


def test_fingerprint_covers_packaged_fixture_and_server_sources():
    fingerprint = source_fingerprint()
    assert "fixtures/BackgroundFixture.swift" in fingerprint["files"]
    assert "mcp_server.py" in fingerprint["files"]
    assert len(fingerprint["sha256"]) == 64


@pytest.mark.parametrize(
    "case, expected",
    [
        ("success", None),
        ("permission", "screen_recording_required"),
        ("ocr_unavailable", "fixture_ocr_unavailable"),
        ("ambiguous", "fixture_ocr_target_unresolved"),
        ("occluded", "visual_point_obscured"),
        ("focus_changed", "focus_changed"),
    ],
)
def test_visual_self_test_verifies_only_its_fixture(setup, monkeypatch, case, expected):
    import Quartz

    runtime, harness = setup
    monkeypatch.setattr(Quartz, "CGPreflightScreenCaptureAccess", lambda: case != "permission")
    events = []

    class FakeVisual:
        _capture = None

        def __init__(self):
            self._capture = self

        async def _prepare(self):
            events.append("prepare")

        async def snapshot(self, bundle_id):
            assert bundle_id.startswith("test.macmaestro.fixture.")
            events.append("snapshot")
            label = {
                "text": "INCREMENT",
                "confidence": 0.98,
                "x": 0.25,
                "y": 0.5,
                "width": 0.25,
                "height": 0.125,
            }
            return {
                "status": "captured",
                "snapshot_id": "opaque-id",
                "width": 640,
                "height": 320,
                "ocr_available": case != "ocr_unavailable",
                "text": [
                    {"text": "unrelated text must not be persisted"},
                    *([label, label] if case == "ambiguous" else [label]),
                ],
            }, b"\x89PNG\r\n\x1a\nprivate bytes"

        async def click(self, snapshot_id, x, y, *, guard_mutation):
            events.append("click")
            assert (snapshot_id, x, y) == ("opaque-id", 0.375, 0.5625)
            guard_mutation()
            if case == "occluded":
                raise MacMaestroError("Blocked due to occlusion.", code="visual_point_obscured")
            if case == "focus_changed":
                harness.nodes["app9"]["AXFocusedWindow"] = "new-window"
            guard_mutation()
            harness.press("button", "AXPress")
            return {"ok": True, "verification_status": "unverified", "may_have_modified": True}

    async def scenario():
        visual = FakeVisual()
        started = runtime.start(visual=visual)
        assert runtime.start(visual=visual)["run_id"] == started["run_id"]
        with pytest.raises(MacMaestroError) as exc:
            runtime.start()
        assert exc.value.code == "self_test_in_progress"
        await runtime.task
        report = runtime.result(started["run_id"])
        assert report["visual_requested"]
        assert report["cleanup"]["status"] == "passed"
        assert "unrelated text" not in json.dumps(report)
        assert "private bytes" not in json.dumps(report)
        if expected is None:
            assert report["status"] == "passed"
            assert report["visual"]["ocr_target"]["text"] == "INCREMENT"
            assert {item["check"] for item in report["checks"]} >= {"visual_counter_0_to_1"}
            assert events == ["prepare", "snapshot", "click"]
            assert harness.calls == [("press", "button", "AXPress")]
        else:
            assert report["status"] == ("failed" if case == "focus_changed" else "blocked")
            assert report["errors"][0]["error_code"] == expected
            assert not report["may_have_modified"] and not harness.calls
            if case == "permission":
                assert not events and not FakeFixture.instances

    asyncio.run(scenario())


def test_success_uses_real_action_logic_and_persists_evidence(setup):
    runtime, harness = setup

    async def scenario():
        started = runtime.start()
        assert runtime.start()["run_id"] == started["run_id"]
        with pytest.raises(MacMaestroError, match="active") as exc:
            runtime.guard_mutation()
        assert exc.value.code == "self_test_in_progress"
        assert runtime.status()["active_run_id"] == started["run_id"]
        await runtime.task
        result = runtime.result(started["run_id"])
        assert result["status"] == "passed"
        assert result["cleanup"]["status"] == "passed"
        assert json.loads(Path(result["report_path"]).read_text()) == result
        assert [call[0] for call in harness.calls] == ["write", "press"]
        assert harness.nodes["counter"]["AXValue"] == "1"
        assert FakeFixture.instances[0].cleaned
        assert runtime.active_run_id is None
        runtime.guard_mutation()
        assert "user-window" not in json.dumps(result)

    asyncio.run(scenario())


def test_window_title_is_ignored_when_waiting_for_the_named_controls(setup):
    runtime, harness = setup
    harness.nodes["window"]["AXChildren"].append("window-title")
    harness.nodes["window-title"] = {
        "AXRole": "AXStaticText",
        "AXValue": "Mac Maestro Test Fixture",
    }
    execute = runtime.execute
    reads = 0

    def observe_launch(name, arguments):
        nonlocal reads
        if name == "get_ui_snapshot":
            reads += 1
            if reads == 1:
                return {"role": "AXApplication", "children": [], "truncated": False}
        return execute(name, arguments)

    runtime.execute = observe_launch

    async def scenario():
        run = runtime.start()
        await runtime.task
        report = runtime.result(run["run_id"])
        assert report["status"] == "passed"
        assert [action[0] for action in harness.calls] == ["write", "press"]
        assert harness.nodes["counter"]["AXValue"] == "1"

    asyncio.run(scenario())


@pytest.mark.parametrize("target", ["field", "counter"])
def test_duplicate_named_fixture_controls_are_rejected_before_acting(setup, target):
    runtime, harness = setup
    harness.nodes["duplicate"] = dict(harness.nodes[target])
    harness.nodes["window"]["AXChildren"].append("duplicate")

    async def scenario():
        run = runtime.start()
        await runtime.task
        report = runtime.result(run["run_id"])
        assert report["errors"][0]["error_code"] == "fixture_state_failed"
        assert not harness.calls and not report["actions"]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "condition,code",
    [
        ("permission", "accessibility_denied"),
        ("focus", "focus_unavailable"),
        ("source", "source_changed"),
        ("backend", "backend_unavailable"),
    ],
)
def test_unavailable_preconditions_block_without_launching(setup, condition, code):
    runtime, harness = setup
    if condition == "permission":
        harness.trusted = False
    elif condition == "focus":
        harness.focus_pid = 0
    elif condition == "source":
        runtime.fingerprint = lambda: {"sha256": "changed"}
    else:

        def unavailable():
            raise ImportError("no native backend")

        runtime.monitor_factory = unavailable

    async def scenario():
        run = runtime.start()
        await runtime.task
        report = runtime.result(run["run_id"])
        assert report["status"] == "blocked"
        assert report["errors"][0]["error_code"] == code
        assert not harness.calls and not FakeFixture.instances

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "phase,code,status,mutations",
    [
        ("compile", "fixture_command_failed", "failed", 0),
        ("compile", "compiler_unavailable", "blocked", 0),
        ("launch", "focus_changed", "failed", 0),
        ("cleanup", "cleanup_failed", "failed", 2),
    ],
)
def test_fixture_failures_never_pass(setup, monkeypatch, phase, code, status, mutations):
    runtime, harness = setup

    def hook(at):
        if at == phase:
            raise MacMaestroError("injected failure", code=code)

    monkeypatch.setattr(FakeFixture, "hook", staticmethod(hook))

    async def scenario():
        run = runtime.start()
        await runtime.task
        report = runtime.result(run["run_id"])
        assert report["status"] == status
        assert report["errors"][0]["error_code"] == code
        assert len(harness.calls) == mutations
        if phase == "cleanup":
            assert report["cleanup"]["status"] == "failed"

    asyncio.run(scenario())


@pytest.mark.parametrize("phase", ["compile", "launch", "write", "cleanup"])
def test_focus_changes_stop_before_the_next_mutation(setup, monkeypatch, phase):
    runtime, harness = setup

    def hook(at):
        if at == phase:
            harness.focus_pid = 10

    monkeypatch.setattr(FakeFixture, "hook", staticmethod(hook))
    if phase == "write":
        harness.after_action = lambda: setattr(harness, "focus_pid", 10)

    async def scenario():
        run = runtime.start()
        await runtime.task
        report = runtime.result(run["run_id"])
        assert report["status"] == ("blocked" if phase == "compile" else "failed")
        assert any(error["error_code"] == "focus_changed" for error in report["errors"])
        assert len(harness.calls) == {"compile": 0, "launch": 0, "write": 1, "cleanup": 2}[phase]
        assert FakeFixture.instances[0].cleaned

    asyncio.run(scenario())


def test_total_timeout_cleans_up_and_releases_mutation_guard(setup, monkeypatch):
    runtime, harness = setup
    runtime.timeout = 0.01
    monkeypatch.setattr(FakeFixture, "delay", 1)

    async def scenario():
        run = runtime.start()
        await runtime.task
        result = runtime.result(run["run_id"])
        assert result["status"] == "failed"
        assert result["errors"][0]["error_code"] == "self_test_timeout"
        assert FakeFixture.instances[0].cleaned
        assert runtime.active_run_id is None and not harness.calls

    asyncio.run(scenario())


@pytest.mark.parametrize("before_start", [True, False])
def test_shutdown_records_interruption_even_before_worker_starts(setup, monkeypatch, before_start):
    runtime, harness = setup
    monkeypatch.setattr(FakeFixture, "delay", 1)

    async def scenario():
        run = runtime.start()
        if not before_start:
            await asyncio.sleep(0)
        await runtime.close()
        report = runtime.result(run["run_id"])
        assert report["status"] == "interrupted"
        assert runtime.task.done()
        assert not harness.calls and runtime.active_run_id is None
        assert json.loads(Path(report["report_path"]).read_text())["status"] == "interrupted"

    asyncio.run(scenario())


def test_unknown_run_has_explicit_error(setup):
    with pytest.raises(MacMaestroError) as exc:
        setup[0].result("unknown")
    assert exc.value.code == "unknown_run"


def test_missing_focus_after_write_does_not_click(setup):
    runtime, harness = setup
    harness.after_action = lambda: setattr(harness, "focus_pid", 0)

    async def scenario():
        run = runtime.start()
        await runtime.task
        report = runtime.result(run["run_id"])
        assert report["status"] == "failed"
        assert report["errors"][0]["error_code"] == "focus_unavailable"
        assert report["errors"][0]["may_have_modified"]
        assert len(harness.calls) == 1 and FakeFixture.instances[0].cleaned

    asyncio.run(scenario())


def test_source_changes_before_launch_block_fixture(setup, monkeypatch):
    runtime, harness = setup

    def hook(phase):
        if phase == "compile":
            runtime.fingerprint = lambda: {"sha256": "changed"}

    monkeypatch.setattr(FakeFixture, "hook", staticmethod(hook))

    async def scenario():
        run = runtime.start()
        await runtime.task
        report = runtime.result(run["run_id"])
        assert report["status"] == "blocked"
        assert report["errors"][0]["error_code"] == "source_changed"
        assert not FakeFixture.instances[0].launch_attempted and not harness.calls

    asyncio.run(scenario())


def test_source_changes_after_launch_cannot_pass(setup, monkeypatch):
    runtime, harness = setup

    def hook(phase):
        if phase == "cleanup":
            runtime.fingerprint = lambda: {"sha256": "changed"}

    monkeypatch.setattr(FakeFixture, "hook", staticmethod(hook))

    async def scenario():
        run = runtime.start()
        await runtime.task
        report = runtime.result(run["run_id"])
        assert report["status"] == "failed"
        assert report["errors"][0]["error_code"] == "source_changed"

    asyncio.run(scenario())


def test_report_write_failure_still_closes_fixture(setup, monkeypatch):
    from mac_maestro.diagnostics import TestRun

    runtime, harness = setup

    def failed_save(self):
        raise OSError("disk full")

    def hook(phase):
        if phase == "launch":
            monkeypatch.setattr(TestRun, "save", failed_save)

    monkeypatch.setattr(FakeFixture, "hook", staticmethod(hook))

    async def scenario():
        started = runtime.start()
        await runtime.task
        report = runtime.result(started["run_id"])
        assert report["status"] == "failed"
        assert FakeFixture.instances[0].cleaned and runtime.active_run_id is None
        assert not harness.calls

    asyncio.run(scenario())


def test_counter_must_change_to_one_to_pass(setup):
    runtime, harness = setup

    def wrong_counter():
        harness.nodes["counter"]["AXValue"] = "0"

    harness.after_action = wrong_counter

    async def scenario():
        run = runtime.start()
        await runtime.task
        report = runtime.result(run["run_id"])
        assert report["status"] == "failed"
        assert report["errors"][0]["error_code"] == "fixture_state_failed"

    asyncio.run(scenario())


def test_partial_write_evidence_survives_a_later_click_failure(setup):
    runtime, harness = setup
    execute = runtime.execute

    def fail_click(name, arguments):
        if name == "click_element":
            raise MacMaestroError("Selector unavailable", code="element_not_found")
        return execute(name, arguments)

    runtime.execute = fail_click

    async def scenario():
        run = runtime.start()
        await runtime.task
        report = runtime.result(run["run_id"])
        assert report["errors"][0]["may_have_modified"]
        assert report["may_have_modified"]
        assert {"check": "write_readback", "passed": True} in report["checks"]
        assert report["actions"][0]["verification_status"] == "verified"
        assert report["actions"][1]["may_have_modified"] is False
        assert len(harness.calls) == 1
        assert json.loads(Path(report["report_path"]).read_text()) == report

    asyncio.run(scenario())


def test_indeterminate_action_is_reported_even_when_execute_raises(setup):
    runtime, harness = setup
    execute = runtime.execute

    def fail_after_write(name, arguments):
        payload = execute(name, arguments)
        if name == "type_in_app":
            raise RuntimeError("unexpected callback failure")
        return payload

    runtime.execute = fail_after_write

    async def scenario():
        run = runtime.start()
        with pytest.raises(RuntimeError, match="callback"):
            await runtime.task
        report = runtime.result(run["run_id"])
        assert report["status"] == "failed"
        assert report["errors"][0]["may_have_modified"]
        assert report["actions"][0]["ok"] is None
        assert report["actions"][0]["may_have_modified"]
        assert len(harness.calls) == 1 and FakeFixture.instances[0].cleaned

    asyncio.run(scenario())


def test_cleanup_exception_always_leaves_a_terminal_cleanup_record(setup, monkeypatch):
    runtime, harness = setup

    def hook(phase):
        if phase == "cleanup":
            raise RuntimeError("native cleanup failure")

    monkeypatch.setattr(FakeFixture, "hook", staticmethod(hook))

    async def scenario():
        run = runtime.start()
        with pytest.raises(RuntimeError, match="cleanup"):
            await runtime.task
        report = runtime.result(run["run_id"])
        assert report["status"] == "failed"
        assert report["cleanup"]["status"] == "failed"
        assert report["cleanup"]["error_code"] == "cleanup_incomplete"
        assert runtime.active_run_id is None
        assert json.loads(Path(report["report_path"]).read_text()) == report

    asyncio.run(scenario())


def test_successful_cleanup_is_not_misreported_when_final_focus_is_lost(setup, monkeypatch):
    runtime, harness = setup

    def hook(phase):
        if phase == "cleanup":
            harness.focus_pid = 10

    monkeypatch.setattr(FakeFixture, "hook", staticmethod(hook))

    async def scenario():
        run = runtime.start()
        await runtime.task
        report = runtime.result(run["run_id"])
        assert report["status"] == "failed"
        assert report["cleanup"]["status"] == "passed"
        assert report["errors"][0]["error_code"] == "focus_changed"

    asyncio.run(scenario())


@pytest.mark.parametrize("recovered", [False, True])
def test_unreadable_startup_sources_leave_diagnostics_available_but_block_test(setup, recovered):
    runtime, harness = setup

    def unreadable():
        raise PermissionError("source is unreadable")

    runtime = RuntimeServices(
        runtime.execute,
        monitor_factory=lambda: harness.backend,
        fixture_factory=FakeFixture,
        fingerprint=unreadable,
    )
    if recovered:
        runtime.fingerprint = source_fingerprint
    status = runtime.status()
    assert status["source"]["matches_startup"] is False
    assert status["source"]["error_code"] == "source_unavailable"

    async def scenario():
        run = runtime.start()
        await runtime.task
        report = runtime.result(run["run_id"])
        assert report["status"] == "blocked"
        assert report["errors"][0]["error_code"] == "source_unavailable"
        assert not harness.calls and not FakeFixture.instances

    asyncio.run(scenario())


def test_preflight_action_rejection_does_not_claim_a_mutation(setup):
    runtime, harness = setup
    execute = runtime.execute

    def reject_write(name, arguments):
        if name == "type_in_app":
            raise MacMaestroError("No writable target", code="invalid_target")
        return execute(name, arguments)

    runtime.execute = reject_write

    async def scenario():
        run = runtime.start()
        await runtime.task
        report = runtime.result(run["run_id"])
        assert not report["may_have_modified"]
        assert not report["errors"][0]["may_have_modified"]
        assert not report["actions"][0]["may_have_modified"]
        assert not harness.calls

    asyncio.run(scenario())


def test_cancellation_during_cleanup_never_leaves_running_cleanup(setup, monkeypatch):
    runtime, harness = setup

    async def cancel_cleanup(self):
        raise asyncio.CancelledError()

    monkeypatch.setattr(FakeFixture, "cleanup", cancel_cleanup)

    async def scenario():
        run = runtime.start()
        await runtime.task
        report = runtime.result(run["run_id"])
        assert report["status"] == "interrupted"
        assert report["cleanup"]["status"] == "failed"
        assert report["cleanup"]["error_code"] == "cleanup_incomplete"
        assert report["may_have_modified"]
        assert runtime.active_run_id is None

    asyncio.run(scenario())


def test_unexpected_final_check_failure_cannot_report_success(setup, monkeypatch):
    runtime, harness = setup

    def broken_focus():
        raise RuntimeError("focus probe failed")

    def hook(phase):
        if phase == "cleanup":
            monkeypatch.setattr(harness.backend, "_focus_state", broken_focus)

    monkeypatch.setattr(FakeFixture, "hook", staticmethod(hook))

    async def scenario():
        run = runtime.start()
        with pytest.raises(RuntimeError, match="focus probe"):
            await runtime.task
        report = runtime.result(run["run_id"])
        assert report["status"] == "failed"
        assert report["cleanup"]["status"] == "passed"
        assert report["errors"][0]["error_code"] == "final_checks_incomplete"
        assert json.loads(Path(report["report_path"]).read_text()) == report

    asyncio.run(scenario())


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan"), True])
def test_invalid_test_deadlines_are_rejected_before_fingerprinting(timeout):
    def fingerprint():
        pytest.fail("Invalid timeout reached fingerprinting")

    with pytest.raises(ValueError, match="finite and positive"):
        RuntimeServices(lambda name, args: {}, timeout=timeout, fingerprint=fingerprint)


def test_cancel_immediately_is_idempotent_and_allows_another_run(setup):
    runtime, harness = setup

    async def scenario():
        started = runtime.start()
        run_id = started["run_id"]
        runtime.cancel(run_id)
        runtime.cancel(run_id)
        # Await completion through the same public shutdown-independent query path.
        async with asyncio.timeout(2):
            while runtime.result(run_id)["status"] == "running":
                await asyncio.sleep(0)
        report = runtime.result(run_id)
        assert report["status"] == "interrupted"
        assert report["cancellation_reason"] == "self_test_cancelled"
        assert report["cleanup"]["status"] == "not_started"
        assert runtime.cancel(run_id) == report
        assert not harness.calls
        following = runtime.start()
        assert following["run_id"] != run_id
        await runtime.task
        assert runtime.result(following["run_id"])["status"] == "passed"

    asyncio.run(scenario())


def test_cancel_between_write_and_click_prevents_the_click(setup):
    runtime, harness = setup
    execute = runtime.execute

    async def scenario():
        written = asyncio.Event()

        def observed_execute(name, arguments):
            payload = execute(name, arguments)
            if name == "type_in_app":
                written.set()
            return payload

        runtime.execute = observed_execute
        started = runtime.start()

        async def cancel_after_write():
            await written.wait()
            runtime.cancel(started["run_id"])

        cancellation = asyncio.create_task(cancel_after_write())
        await runtime.task
        await cancellation
        report = runtime.result(started["run_id"])
        assert report["status"] == "interrupted"
        assert report["may_have_modified"]
        assert report["cleanup"]["status"] == "passed"
        assert [call[0] for call in harness.calls] == ["write"]

    asyncio.run(scenario())


def test_cancel_during_cleanup_waits_for_cleanup_and_keeps_guard(setup, monkeypatch):
    runtime, harness = setup

    async def scenario():
        closing = asyncio.Event()
        release = asyncio.Event()

        async def cleanup(self):
            closing.set()
            await release.wait()
            self.cleaned = True

        monkeypatch.setattr(FakeFixture, "cleanup", cleanup)
        started = runtime.start()
        await closing.wait()
        for _ in range(3):
            result = runtime.cancel(started["run_id"])
            assert result["status"] == "running"
        with pytest.raises(MacMaestroError, match="active"):
            runtime.guard_mutation()
        assert not runtime.task.done()
        release.set()
        await runtime.task
        report = runtime.result(started["run_id"])
        assert report["status"] == "interrupted"
        assert report["cleanup"]["status"] == "passed"
        assert FakeFixture.instances[0].cleaned
        runtime.guard_mutation()

    asyncio.run(scenario())


def test_focus_is_rechecked_after_yield_before_write(setup):
    runtime, harness = setup
    execute = runtime.execute

    async def scenario():
        inspected = asyncio.Event()

        def observed_execute(name, arguments):
            result = execute(name, arguments)
            if name == "get_ui_snapshot":
                inspected.set()
            return result

        runtime.execute = observed_execute
        started = runtime.start()

        async def switch_focus():
            await inspected.wait()
            harness.focus_pid = 10

        switch = asyncio.create_task(switch_focus())
        await runtime.task
        await switch
        report = runtime.result(started["run_id"])
        assert report["status"] == "failed"
        assert not harness.calls
        assert report["errors"][0]["error_code"] == "focus_changed"

    asyncio.run(scenario())


def test_closed_runtime_refuses_new_jobs(setup):
    runtime, _ = setup
    asyncio.run(runtime.close())
    with pytest.raises(MacMaestroError) as exc:
        runtime.start()
    assert exc.value.code == "runtime_closed"


def test_counter_can_update_one_read_later_without_a_second_click(setup):
    runtime, harness = setup
    execute = runtime.execute
    readings = []

    def lagging_counter(name, arguments):
        result = execute(name, arguments)
        if name == "get_ui_snapshot" and len(harness.calls) == 2:
            counter = result["children"][-1]
            if not readings:
                counter["value"] = "0"
            readings.append(counter["value"])
        return result

    runtime.execute = lagging_counter

    async def scenario():
        started = runtime.start()
        await runtime.task
        result = runtime.result(started["run_id"])
        assert result["status"] == "passed", result["errors"]
        assert readings == ["0", "1"]
        assert [call[0] for call in harness.calls] == ["write", "press"]

    asyncio.run(scenario())


def test_status_gives_recovery_steps_without_requesting_permissions(setup, monkeypatch):
    runtime, harness = setup
    harness.trusted = False
    runtime.fingerprint = lambda: {"sha256": "new"}
    monkeypatch.setattr(runtime, "screen_recording_available", lambda: False)
    monkeypatch.setattr("mac_maestro.diagnostics.shutil.which", lambda name: None)
    status = runtime.capabilities(None, foreground=False)
    assert {hint["code"] for hint in status["guidance"]} == {
        "accessibility_denied",
        "screen_recording_required",
        "compiler_unavailable",
        "source_changed",
    }
    assert harness.prompts == [{"AXTrustedCheckOptionPrompt": False}]
    assert not harness.calls and not status["visual"]["foreground_click_enabled"]
