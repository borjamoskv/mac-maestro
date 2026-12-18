"""Opt-in integration uses the same runner and packaged fixture as MCP."""

import asyncio
import os
import sys

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("MAC_MAESTRO_NATIVE_TESTS") != "1",
    reason="Set MAC_MAESTRO_NATIVE_TESTS=1 on macOS to run the isolated native fixture.",
)


def test_native_field_button_and_foreground_are_preserved():
    from mac_maestro.mcp_server import create_runtime

    async def scenario():
        runtime = create_runtime()
        try:
            started = runtime.start()
            await runtime.task
            report = runtime.result(started["run_id"])
            if report["status"] == "blocked":
                pytest.skip(
                    f"Native precondition unavailable: {report['errors']}; "
                    f"report: {report['report_path']}"
                )
            assert report["status"] == "passed", report
            assert report["cleanup"]["status"] == "passed"
            assert {c["check"] for c in report["checks"] if c["passed"]} >= {
                "write_readback",
                "counter_0_to_1",
                "focus_launch",
                "focus_write",
                "focus_click",
                "focus_cleanup",
                "focus_final_checks",
            }
        finally:
            await runtime.close()

    asyncio.run(scenario())
