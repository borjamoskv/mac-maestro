"""Isolated test transport; this fake backend is never selected by production code."""

import os
import sys
from base64 import b64decode
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from _ax_harness import Harness
from _self_test_harness import FakeFixture

from mac_maestro import mcp_server
from mac_maestro.diagnostics import RuntimeServices
from mac_maestro.errors import MacMaestroError
from mac_maestro.verification import ClickVerification

source = Path(__file__).resolve().parents[2] / "src"
assert Path(mcp_server.__file__).resolve().is_relative_to(source)

harness = Harness(setattr)


class FakeVisualService:
    def __init__(self) -> None:
        self.foreground_enabled = os.environ.get("MAC_MAESTRO_ALLOW_FOREGROUND_CLICK") == "1"
        self.snapshot_id: str | None = None

    async def snapshot(
        self, bundle_id: str, window_id: int | None = None
    ) -> tuple[dict[str, Any], bytes | None]:
        if window_id is None:
            windows = [{"window_id": 21}, {"window_id": 22}]
            return {"status": "choose_window", "windows": windows}, None
        self.snapshot_id = f"{bundle_id}:{window_id}"
        png = b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCA"
            "O+jD1sAAAAASUVORK5CYII="
        )
        return {
            "status": "captured",
            "snapshot_id": self.snapshot_id,
            "window": {"window_id": window_id},
            "width": 1,
            "height": 1,
            "text": [{"text": "Play", "confidence": 0.96}],
        }, png

    async def click(
        self,
        snapshot_id: str,
        x: float,
        y: float,
        method: Literal["accessibility", "foreground"] = "accessibility",
        *,
        guard_mutation: Callable[[], None],
        verification: ClickVerification | None = None,
    ) -> dict[str, Any]:
        guard_mutation()
        if snapshot_id != self.snapshot_id:
            raise MacMaestroError("Unknown snapshot.", code="visual_snapshot_stale")
        if method == "foreground" and not self.foreground_enabled:
            raise MacMaestroError(
                "Foreground clicks are disabled.", code="unsupported_in_background"
            )
        if verification is not None:
            verification.bind(lambda: harness.nodes["counter"]["AXValue"])
            harness.press("button", "AXPress")
        self.snapshot_id = None
        return {
            "ok": True,
            "method": method,
            "point": [x, y],
            "verification_status": "unverified",
            "may_have_modified": True,
        }

    def close(self) -> None:
        self.snapshot_id = None


def get_maestro(bundle_id, *, verification=None):
    harness.backend._verification = verification
    harness.nodes["button"]["AXWindow"] = "window"
    harness.write_error = 0
    harness.press_error = 0
    harness.mismatch = False
    if bundle_id == "test.timeout":
        harness.press_error = -25204
    elif bundle_id == "test.mismatch":
        harness.mismatch = True
    return harness.maestro()


def create_runtime():
    case = os.environ.get("MAC_MAESTRO_TEST_CASE", "passed")
    FakeFixture.delay = 0.3 if case != "cancel" else 10

    def hook(phase):
        if phase == "compile":
            harness.nodes["field"]["AXValue"] = "before"
            harness.nodes["counter"]["AXValue"] = "0"

    FakeFixture.hook = staticmethod(hook)
    if case == "blocked":
        harness.trusted = False

    def execute(name, arguments):
        if case == "failed" and name == "click_element":
            raise MacMaestroError("No matching button", code="element_not_found")
        return mcp_server._execute_ui(name, arguments)

    return RuntimeServices(
        execute, monitor_factory=lambda: harness.backend, fixture_factory=FakeFixture
    )


mcp_server.create_runtime = create_runtime
mcp_server.create_visual_service = FakeVisualService
mcp_server.get_maestro = get_maestro
mcp_server.main()
