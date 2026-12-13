"""Opt-in latency measurements against only a private, nonactivating panel."""

import asyncio
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mac_maestro.diagnostics import PACKAGE_VERSION, new_monitor, source_fingerprint
from mac_maestro.native_fixture import NativeFixture


def summarize(rows: list[dict[str, float]]) -> dict[str, Any]:
    """Report the first run separately and use nearest-rank percentiles for warm runs."""
    if len(rows) < 2:
        raise ValueError("A first observation and at least one warm observation are required.")
    warm = {}
    for key in rows[0]:
        samples = sorted(row[key] for row in rows[1:])
        warm[key] = {
            f"p{p}": round(samples[math.ceil(len(samples) * p / 100) - 1], 3) for p in (50, 95)
        }
    return {"first_ms": rows[0], "warm_ms": warm, "warm_samples": len(rows) - 1}


async def measure(directory: Path, samples: int = 20) -> dict[str, Any]:
    if sys.platform != "darwin" or os.environ.get("MAC_MAESTRO_NATIVE_TESTS") != "1":
        raise RuntimeError("Requires explicit MAC_MAESTRO_NATIVE_TESTS=1 on macOS.")
    monitor = new_monitor()
    monitor.ensure_accessibility_permissions()
    initial = monitor._focus_state()

    def check_focus() -> None:
        if not monitor._same_focus(initial, monitor._focus_state()):
            raise RuntimeError("focus_changed")

    params = StdioServerParameters(
        command=str(Path(sys.executable).with_name("mac-maestro-mcp")),
        args=[],
        env={"MAC_MAESTRO_ALLOW_FOREGROUND_CLICK": "0", "TMPDIR": str(directory)},
    )
    fixture = NativeFixture(directory, uuid4().hex)
    rows: list[dict[str, float]] = []
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        server = await session.initialize()
        if server.serverInfo.version != PACKAGE_VERSION:
            raise RuntimeError("Unexpected server version.")

        async def call(tool: str, **args: Any) -> dict[str, Any]:
            check_focus()
            try:
                reply = await session.call_tool(tool, args)
            finally:
                check_focus()
            data = reply.structuredContent
            if data is None or reply.isError:
                raise RuntimeError(f"{tool}: {(data or {}).get('error_code')}")
            return data

        info = await call("get_runtime_status")
        if not (
            info["source"]["matches_startup"]
            and info["source"]["current"] == source_fingerprint()
            and info["focus"]["observable"]
            and info["accessibility"]["available"]
            and info["visual"]["screen_recording_available"]
            and not info["visual"]["foreground_click_enabled"]
        ):
            raise RuntimeError("Native preconditions unavailable.")
        try:
            await fixture.prepare()
            check_focus()
            await fixture.launch(prefer_clear_space=True)
            check_focus()
            async with asyncio.timeout(115):
                for i in range(samples + 1):
                    if monitor._pid_for_bundle_id(fixture.bundle_id) != fixture.pid:
                        raise RuntimeError("Fixture process changed.")
                    app = {"bundle_id": fixture.bundle_id}
                    start = time.perf_counter()
                    await call("get_ui_snapshot", **app)
                    ax = time.perf_counter()
                    frame = await call("get_visual_snapshot", **app)
                    captured = time.perf_counter()
                    labels = [r for r in frame["text"] if r["text"].casefold() == "increment"]
                    if len(labels) != 1:
                        raise RuntimeError("No unique OCR target.")
                    label = labels[0]
                    target = {"role": "AXStaticText", "description": "Fixture count"}
                    result = await call(
                        "click_visual_target",
                        snapshot_id=frame["snapshot_id"],
                        x=label["x"] + label["width"] / 2,
                        y=label["y"] + label["height"] / 2,
                        verify={
                            "target": target,
                            "from_value": str(i * 2),
                            "to_value": str(i * 2 + 1),
                        },
                    )
                    clicked = time.perf_counter()
                    if result["verification_status"] != "verified":
                        raise RuntimeError("Unverified visual result.")
                    button = await call(
                        "click_element",
                        **app,
                        role="AXButton",
                        title="Increment",
                        verify={
                            "target": target,
                            "from_value": str(i * 2 + 1),
                            "to_value": str(i * 2 + 2),
                        },
                    )
                    finished = time.perf_counter()
                    if button["verification_status"] != "verified":
                        raise RuntimeError("Unverified semantic result.")
                    values = {
                        "ax_snapshot": (ax - start) * 1000,
                        "capture": frame["timings_ms"]["capture"],
                        "ocr": frame["timings_ms"]["ocr"],
                        "visual_snapshot_total": (captured - ax) * 1000,
                        "visual_click_total": (clicked - captured) * 1000,
                        "visual_observation": result["verification"]["observation_ms"],
                        "semantic_click_total": (finished - clicked) * 1000,
                        "semantic_observation": button["verification"]["observation_ms"],
                    }
                    rows.append({k: round(v, 3) for k, v in values.items()})
        finally:
            try:
                check_focus()
            finally:
                await fixture.cleanup()
                check_focus()
    check_focus()
    return {
        "version": PACKAGE_VERSION,
        "source_sha256": info["source"]["current"]["sha256"],
        "verified_clicks": len(rows) * 2,
        "cleanup": "passed",
        "focus": "unchanged_at_checks",
        **summarize(rows),
        "samples_ms": rows,
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="mac-maestro-bench-") as root:
        print(json.dumps(asyncio.run(measure(Path(root))), indent=2))
