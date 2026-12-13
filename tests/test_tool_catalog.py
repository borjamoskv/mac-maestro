import asyncio

from jsonschema.validators import validator_for

from mac_maestro import mcp_server


def test_discovery_copies_are_independent_across_tools_and_requests(monkeypatch):
    async def scenario():
        tools = {tool.name: tool for tool in await mcp_server.handle_list_tools()}
        schema = tools["click_element"].inputSchema
        limits = schema["properties"]["verify"]["properties"]["timeout_ms"]
        monkeypatch.setitem(limits, "maximum", 0)
        tools["click_element"].description = "Edited by caller"
        visual = tools["click_visual_target"].inputSchema
        assert visual["properties"]["verify"]["properties"]["timeout_ms"]["maximum"] == 10_000
        fresh = {tool.name: tool for tool in await mcp_server.handle_list_tools()}
        assert len(fresh) == len(tools) == 14
        semantic = fresh["click_element"]
        assert semantic.description != "Edited by caller"
        assert (
            semantic.inputSchema["properties"]["verify"]["properties"]["timeout_ms"]["maximum"]
            == 10_000
        )

    asyncio.run(scenario())


def test_repeated_calls_validate_inputs_without_rediscovery_or_schema_revalidation(monkeypatch):
    async def scenario():
        tools = await mcp_server.handle_list_tools()

        def unexpected(*args, **kwargs):
            raise AssertionError("Rebuilt the tool catalog or checked a static schema again.")

        monkeypatch.setattr(mcp_server, "handle_list_tools", unexpected)
        for cls in {validator_for(tool.inputSchema) for tool in tools}:
            monkeypatch.setattr(cls, "check_schema", unexpected)
        for _ in range(3):
            invalid = await mcp_server.handle_call_tool(
                "click_element",
                {
                    "bundle_id": "test.fixture",
                    "title": "Increment",
                    "verify": {
                        "target": {"role": "AXStaticText"},
                        "from_value": "private input",
                        "to_value": "1",
                        "timeout_ms": 10_001,
                    },
                },
            )
            assert invalid.isError
            assert invalid.structuredContent["error_code"] == "invalid_arguments"
            assert "private input" not in invalid.model_dump_json()
            valid = await mcp_server.handle_call_tool(
                "press_key", {"bundle_id": "test.fixture", "key_code": 1}
            )
            assert valid.structuredContent["error_code"] == "unsupported_in_background"
        unknown = await mcp_server.handle_call_tool("unknown", {})
        assert unknown.structuredContent["error_code"] == "unknown_tool"

    asyncio.run(scenario())
