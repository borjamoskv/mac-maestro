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
        finally:
            await runtime.close()

    asyncio.run(scenario())
