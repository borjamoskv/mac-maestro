"""MCP stdio checks that run without PyObjC, so protocol regressions surface on any runner."""

import asyncio
import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mac_maestro.diagnostics import PACKAGE_VERSION

EXPECTED_TOOLS = {
    "get_ui_snapshot",
    "click_element",
    "type_in_app",
    "press_key",
    "double_click_element",
    "right_click_element",
    "hover_element",
    "scroll_in_app",
    "get_visual_snapshot",
    "click_visual_target",
    "get_runtime_status",
    "run_background_self_test",
    "cancel_background_self_test",
    "get_background_self_test_result",
}


def _run(scenario):
    async def wrapper():
        parameters = StdioServerParameters(
            command=sys.executable, args=["-m", "mac_maestro.mcp_server"]
        )
        async with (
            stdio_client(parameters) as (read, write),
            ClientSession(read, write) as session,
        ):
            initialized = await session.initialize()
            return await scenario(session, initialized)

    return asyncio.run(asyncio.wait_for(wrapper(), timeout=60))


def test_server_advertises_version_and_full_tool_catalog_over_stdio():
    async def scenario(session, initialized):
        listed = await session.list_tools()
        return initialized.serverInfo, {tool.name for tool in listed.tools}

    info, names = _run(scenario)

    assert info.name == "mac-maestro"
    assert info.version == PACKAGE_VERSION
    assert names == EXPECTED_TOOLS


def test_schema_violation_is_rejected_before_any_ui_access():
    async def scenario(session, _):
        return await session.call_tool("click_element", {"bundle_id": "test.invalid"})

    result = _run(scenario)
    payload = json.loads(result.content[0].text)

    assert result.isError is True
    assert payload["error_code"] == "invalid_arguments"
    assert payload["may_have_modified"] is False
    assert payload["events"] == []


def test_runtime_status_reports_package_version_without_requesting_permissions():
    async def scenario(session, _):
        return await session.call_tool("get_runtime_status", {})

    result = _run(scenario)
    payload = json.loads(result.content[0].text)

    assert result.isError is False
    assert payload["package_version"] == PACKAGE_VERSION
    assert payload["mode"] == "strict_background"
