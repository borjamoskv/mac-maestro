import asyncio
import json
import os
import sys
from base64 import b64decode
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ImageContent

from mac_maestro.replay import TraceDiffEngine
from mac_maestro.trace_diff import read_trace

pytest.importorskip("ApplicationServices")


def test_mcp_stdio_discovery_validation_and_action_results():
    async def scenario():
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[str(Path(__file__).parent / "fixtures" / "mcp_test_server.py")],
        )
        async with (
            stdio_client(parameters) as (read, write),
            ClientSession(read, write) as session,
        ):
            initialized = await session.initialize()
            from mac_maestro.diagnostics import PACKAGE_VERSION

            assert initialized.serverInfo.version == PACKAGE_VERSION
            listed = await session.list_tools()
            tools = {tool.name: tool for tool in listed.tools}
            assert set(tools) == {
                "get_ui_snapshot",
                "get_visual_snapshot",
                "click_element",
                "click_visual_target",
                "type_in_app",
                "press_key",
                "double_click_element",
                "right_click_element",
                "hover_element",
                "scroll_in_app",
                "get_runtime_status",
                "run_background_self_test",
                "get_background_self_test_result",
                "cancel_background_self_test",
            }
            for name, read_only in (
                ("run_background_self_test", False),
                ("cancel_background_self_test", False),
                ("get_background_self_test_result", True),
            ):
                hints = tools[name].annotations
                assert hints.readOnlyHint is read_only
                assert hints.openWorldHint is False
                if not read_only:
                    assert hints.destructiveHint is False
            snapshot = await session.call_tool("get_ui_snapshot", {"bundle_id": "test.fixture"})
            assert not snapshot.isError
            assert snapshot.structuredContent["children"][0]["actions"] == ["AXPress"]
            assert snapshot.structuredContent["children"][1]["value_settable"]
            for args in ({}, {"bundle_id": 7}, {"bundle_id": "test.fixture", "extra": True}):
                result = await session.call_tool("get_ui_snapshot", args)
                assert result.isError
                assert result.structuredContent["error_code"] == "invalid_arguments"
            result = await session.call_tool(
                "type_in_app", {"bundle_id": "test.fixture", "text": "x"}
            )
            assert result.isError
            for title, expected_error in [
                ("Missing", "element_not_found"),
                ("", "selector_required"),
            ]:
                result = await session.call_tool(
                    "click_element", {"bundle_id": "test.fixture", "title": title}
                )
                assert result.isError
                assert result.structuredContent["error_code"] == expected_error
            for name, extra in [
                ("press_key", {"key_code": 1}),
                ("hover_element", {}),
                ("double_click_element", {}),
                ("right_click_element", {}),
                ("scroll_in_app", {}),
            ]:
                result = await session.call_tool(name, {"bundle_id": "test.fixture", **extra})
                assert result.isError
                assert result.structuredContent["error_code"] == "unsupported_in_background"
            result = await session.call_tool(
                "click_element", {"bundle_id": "test.fixture", "title": "Increment"}
            )
            assert not result.isError and result.structuredContent["ok"]
            assert result.structuredContent["verification_status"] == "unverified"
            result = await session.call_tool(
                "type_in_app",
                {
                    "bundle_id": "test.fixture",
                    "role": "AXTextField",
                    "title": "Value",
                    "text": "new value",
                },
            )
            assert not result.isError
            assert result.structuredContent["verification_status"] == "verified"
            assert json.loads(result.content[0].text) == result.structuredContent
            result = await session.call_tool(
                "click_element", {"bundle_id": "test.timeout", "title": "Increment"}
            )
            assert result.isError and result.structuredContent["may_have_modified"]
            assert result.structuredContent["error_code"] == "ax_timeout"
            result = await session.call_tool(
                "type_in_app", {"bundle_id": "test.mismatch", "title": "Value", "text": "different"}
            )
            assert result.isError and result.structuredContent["may_have_modified"]
            assert result.structuredContent["verification_status"] == "failed"
            result = await session.call_tool("unknown", {})
            assert result.isError
            assert result.structuredContent["error_code"] == "unknown_tool"

    asyncio.run(scenario())


@pytest.mark.parametrize("foreground_enabled", [False, True])
def test_visual_tools_send_an_image_and_require_a_snapshot_for_clicks(foreground_enabled):
    async def scenario():
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[str(Path(__file__).parent / "fixtures" / "mcp_test_server.py")],
            env={**os.environ, "MAC_MAESTRO_ALLOW_FOREGROUND_CLICK": str(int(foreground_enabled))},
        )
        async with stdio_client(parameters) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            status = await session.call_tool("get_runtime_status", {})
            visual = status.structuredContent["visual"]
            assert visual["foreground_click_enabled"] is foreground_enabled

            capture = await session.call_tool("get_visual_snapshot", {"bundle_id": "test.fixture"})
            assert not capture.isError and len(capture.content) == 1
            assert capture.structuredContent["status"] == "choose_window"
            chosen = capture.structuredContent["windows"][0]["window_id"]
            snapshot = await session.call_tool(
                "get_visual_snapshot", {"bundle_id": "test.fixture", "window_id": chosen}
            )
            assert not snapshot.isError and len(snapshot.content) == 2
            assert json.loads(snapshot.content[0].text) == snapshot.structuredContent
            image = snapshot.content[1]
            assert isinstance(image, ImageContent) and image.mimeType == "image/png"
            assert b64decode(image.data).startswith(b"\x89PNG\r\n\x1a\n")
            assert snapshot.structuredContent["status"] == "captured"
            assert snapshot.structuredContent["window"]["window_id"] == chosen
            assert snapshot.structuredContent["text"][0]["text"] == "Play"

            args = {"snapshot_id": snapshot.structuredContent["snapshot_id"], "x": 0.25, "y": 0.5}
            for invalid in ({"x": 1}, {"y": -0.01}, {"x": True}, {"method": "auto"}, {"extra": 1}):
                result = await session.call_tool("click_visual_target", {**args, **invalid})
                assert result.isError
                assert result.structuredContent["error_code"] == "invalid_arguments"
            expired = await session.call_tool(
                "click_visual_target", {**args, "snapshot_id": "stale"}
            )
            assert expired.isError
            assert expired.structuredContent["error_code"] == "visual_snapshot_stale"
            assert not expired.structuredContent["may_have_modified"]

            click = await session.call_tool("click_visual_target", args)
            assert not click.isError and click.structuredContent == {
                "ok": True,
                "method": "accessibility",
                "point": [0.25, 0.5],
                "verification_status": "unverified",
                "may_have_modified": True,
            }
            repeated = await session.call_tool("click_visual_target", args)
            assert repeated.structuredContent["error_code"] == "visual_snapshot_stale"
            snapshot = await session.call_tool(
                "get_visual_snapshot", {"bundle_id": "test.fixture", "window_id": chosen}
            )
            args["snapshot_id"] = snapshot.structuredContent["snapshot_id"]
            foreground = await session.call_tool(
                "click_visual_target", {**args, "method": "foreground"}
            )
            assert foreground.isError is not foreground_enabled
            if foreground_enabled:
                assert foreground.structuredContent["method"] == "foreground"
            else:
                assert foreground.structuredContent["error_code"] == "unsupported_in_background"

    asyncio.run(scenario())


@pytest.mark.parametrize("case", ["passed", "blocked", "cancel", "failed"])
def test_diagnostic_tools_over_real_stdio(case):
    async def scenario():
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[str(Path(__file__).parent / "fixtures" / "mcp_test_server.py")],
            env={**os.environ, "MAC_MAESTRO_TEST_CASE": case},
        )
        async with stdio_client(parameters) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("get_runtime_status", {"bundle_id": "test.fixture"})
            assert not result.isError
            assert result.structuredContent["source"]["matches_startup"]
            assert result.structuredContent["accessibility"]["available"] == (case != "blocked")
            result = await session.call_tool("run_background_self_test", {"bundle_id": "foreign"})
            assert result.isError and result.structuredContent["error_code"] == "invalid_arguments"
            result = await session.call_tool(
                "get_background_self_test_result", {"run_id": "unknown"}
            )
            assert result.isError and result.structuredContent["error_code"] == "unknown_run"
            started = await session.call_tool("run_background_self_test", {})
            assert not started.isError
            run_id = started.structuredContent["run_id"]
            if case != "blocked":
                duplicate = await session.call_tool("run_background_self_test", {})
                assert duplicate.structuredContent["run_id"] == run_id
                for tool, arguments in [
                    ("click_element", {"title": "Increment"}),
                    ("type_in_app", {"title": "Value", "text": "x"}),
                ]:
                    denied = await session.call_tool(
                        tool, {"bundle_id": "test.fixture", **arguments}
                    )
                    assert denied.isError
                    assert denied.structuredContent["error_code"] == "self_test_in_progress"
                denied = await session.call_tool(
                    "click_visual_target", {"snapshot_id": "test", "x": 0.5, "y": 0.5}
                )
                assert denied.isError
                assert denied.structuredContent["error_code"] == "self_test_in_progress"
                snapshot = await session.call_tool("get_ui_snapshot", {"bundle_id": "test.fixture"})
                assert not snapshot.isError
            if case != "cancel":
                async with asyncio.timeout(5):
                    while True:
                        result = await session.call_tool(
                            "get_background_self_test_result", {"run_id": run_id}
                        )
                        assert not result.isError
                        if result.structuredContent["status"] != "running":
                            break
                        await asyncio.sleep(0.02)
                assert result.structuredContent["status"] == case
                if case == "failed":
                    report = result.structuredContent
                    assert report["may_have_modified"]
                    assert report["errors"][0]["may_have_modified"]
                    assert report["actions"][0]["verification_status"] == "verified"
                    assert report["actions"][1]["may_have_modified"] is False
                    assert report["cleanup"]["status"] == "passed"
                assert (
                    json.loads(Path(result.structuredContent["report_path"]).read_text())
                    == result.structuredContent
                )
        if case == "cancel":
            report = json.loads(Path(started.structuredContent["report_path"]).read_text())
            assert report["status"] == "interrupted"
            assert report["cleanup"]["status"] == "passed"

    asyncio.run(scenario())


def test_cancel_tool_stops_own_job_and_keeps_stdio_server_usable():
    async def scenario():
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[str(Path(__file__).parent / "fixtures" / "mcp_test_server.py")],
            env={**os.environ, "MAC_MAESTRO_TEST_CASE": "cancel"},
        )
        async with stdio_client(parameters) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            for invalid in ({}, {"run_id": 1}, {"run_id": "x", "bundle_id": "foreign"}):
                response = await session.call_tool("cancel_background_self_test", invalid)
                assert response.isError
                assert response.structuredContent["error_code"] == "invalid_arguments"
            unknown = await session.call_tool("cancel_background_self_test", {"run_id": "missing"})
            assert unknown.isError and unknown.structuredContent["error_code"] == "unknown_run"
            initial = await session.call_tool("get_runtime_status", {})
            for _ in range(2):
                started = await session.call_tool("run_background_self_test", {})
                run_id = started.structuredContent["run_id"]
                for _ in range(2):
                    cancelled = await session.call_tool(
                        "cancel_background_self_test", {"run_id": run_id}
                    )
                    assert not cancelled.isError
                    assert cancelled.structuredContent["cancellation_requested"]
                async with asyncio.timeout(3):
                    while True:
                        result = await session.call_tool(
                            "get_background_self_test_result", {"run_id": run_id}
                        )
                        if result.structuredContent["status"] != "running":
                            break
                        await asyncio.sleep(0.01)
                report = result.structuredContent
                assert not result.isError and report["status"] == "interrupted"
                assert report["cancellation_reason"] == "self_test_cancelled"
                assert not report["may_have_modified"] and not report["actions"]
                assert report["cleanup"]["status"] == "passed"
                assert json.loads(Path(report["report_path"]).read_text()) == report
                unchanged = await session.call_tool(
                    "cancel_background_self_test", {"run_id": run_id}
                )
                assert unchanged.structuredContent == report
                current = await session.call_tool("get_runtime_status", {})
                assert current.structuredContent["active_run_id"] is None
                assert (
                    current.structuredContent["server_instance_id"]
                    == initial.structuredContent["server_instance_id"]
                )
            snapshot = await session.call_tool("get_ui_snapshot", {"bundle_id": "test.fixture"})
            assert not snapshot.isError

    asyncio.run(scenario())


def test_click_verification_validates_preconditions_and_serializes_mutations_over_stdio():
    async def scenario():
        server = StdioServerParameters(
            command=sys.executable,
            args=[str(Path(__file__).parent / "fixtures" / "mcp_test_server.py")],
        )
        async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = {t.name: t for t in (await session.list_tools()).tools}
            for tool in ("click_element", "click_visual_target"):
                assert "verify" in tools[tool].inputSchema["properties"]
            base = {"bundle_id": "test.fixture", "title": "Increment"}
            spec = {
                "target": {"role": "AXStaticText", "description": "Fixture count"},
                "from_value": "0",
                "to_value": "1",
            }

            async def click(**changes):
                result = await session.call_tool(
                    "click_element", {**base, "verify": {**spec, **changes}}
                )
                assert json.loads(result.content[0].text) == result.structuredContent
                assert result.isError is not result.structuredContent["ok"]
                return result.structuredContent

            for bad in (
                {"target": {}},
                {"target": {"title": " "}},
                {"timeout_ms": True},
                {"timeout_ms": 0},
                {"timeout_ms": 10001},
                {"to_value": "0"},
                {"from_value": 0},
                {"target": {"value": "unexpected"}},
                {"extra": 1},
            ):
                rejected = await click(**bad)
                assert rejected["error_code"] == "invalid_arguments"
                assert not rejected["may_have_modified"]
            rejected = await click(from_value="private-expected-value")
            assert rejected["error_code"] == "precondition_failed"
            assert "private-expected-value" not in json.dumps(rejected)
            assert not rejected["may_have_modified"]
            assert rejected["verification"]["reads"] == 1
            success = await click()
            assert success["ok"] and success["verification_status"] == "verified"
            assert success["verification"]["reads"] == 2
            assert success["verification"]["duration_ms"] > 0
            assert success["may_have_modified"]
            semantic = read_trace(json.dumps(success))
            assert semantic.verification_status == "verified"
            assert semantic.events[-1].payload["verification_status"] == "unverified"

            snapshot = await session.call_tool(
                "get_visual_snapshot", {"bundle_id": "test.fixture", "window_id": 21}
            )
            result = await session.call_tool(
                "click_visual_target",
                {
                    "snapshot_id": snapshot.structuredContent["snapshot_id"],
                    "x": 0.1,
                    "y": 0.2,
                    "verify": {**spec, "from_value": "1", "to_value": "2"},
                },
            )
            assert (
                not result.isError and result.structuredContent["verification_status"] == "verified"
            )
            visual = read_trace(result.model_dump_json(by_alias=True))
            assert visual.method == "accessibility" and visual.verification.reads == 2
            assert visual.verification_status == "verified"

            pending = asyncio.create_task(click(from_value="2", to_value="10", timeout_ms=900))
            async with asyncio.timeout(4):
                while True:
                    state = await session.call_tool(
                        "get_ui_snapshot", {"bundle_id": "test.fixture"}
                    )
                    if state.structuredContent["children"][-1]["value"] == "3":
                        break
                    await asyncio.sleep(0.01)
            for name, args in (
                ("click_element", base),
                ("type_in_app", {**base, "text": "blocked"}),
                ("run_background_self_test", {}),
                ("click_visual_target", {"snapshot_id": "id", "x": 0, "y": 0}),
            ):
                refused = await session.call_tool(name, args)
                assert (
                    refused.isError
                    and refused.structuredContent["error_code"] == "action_in_progress"
                )
                assert not refused.structuredContent["may_have_modified"]
            timeout = await pending
            assert timeout["error_code"] == "verification_timeout"
            assert timeout["verification_status"] == "unverified"
            assert timeout["may_have_modified"]
            assert timeout["verification"]["reads"] > 2
            diff = TraceDiffEngine().compare(semantic, read_trace(json.dumps(timeout)))
            assert not diff.ok
            assert {finding.code for finding in diff.findings} == {
                "ok_mismatch",
                "verification_status_mismatch",
                "error_code_mismatch",
                "error_mismatch",
            }
            assert (await click(from_value="3", to_value="4"))["ok"]

    asyncio.run(scenario())
