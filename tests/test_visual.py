import asyncio
import base64
import json
import os
import sys
from importlib.resources import files
from pathlib import Path

import pytest

from mac_maestro import visual
from mac_maestro.errors import MacMaestroError
from mac_maestro.models import ActionOutcome

OWNER = "test.visual"
WINDOW = visual.Window(10, 42, (-800, 50, 600, 400), 0, "Editor")
OFFSPACE = visual.Window(20, WINDOW.pid, (0, 33, 1512, 949), 0, "Mixer", on_screen=False)
HELPER = visual.Window(21, WINDOW.pid, (0, 482, 500, 500), 0, "", on_screen=False)
FRAME = visual.Frame(1200, 800, b"frame-bytes", [])


@pytest.fixture
def offscreen(monkeypatch):
    windows: list[visual.Window] = []
    monkeypatch.setattr(visual, "_offscreen_windows", lambda: tuple(windows))
    return windows


@pytest.fixture
def visual_backend(monkeypatch, offscreen):
    pytest.importorskip("ApplicationServices")
    from mac_maestro.backends.ax import AXBackend

    monkeypatch.delenv("MAC_MAESTRO_ALLOW_FOREGROUND_CLICK", raising=False)
    service = visual.VisualService()
    windows = [WINDOW]
    frames = [FRAME]
    dispatched = []
    monkeypatch.setattr(visual, "_owner_pid", lambda bundle_id: WINDOW.pid)
    monkeypatch.setattr(visual, "_onscreen_windows", lambda: tuple(windows))
    monkeypatch.setattr(visual, "_point_is_onscreen", lambda point: True)

    async def capture(window, *, recognize_text=True):
        assert window == WINDOW or window in offscreen
        return frames[-1]

    def press(self, bundle_id, pid, point, bounds, *, before_dispatch):
        before_dispatch()
        dispatched.append((bundle_id, pid, point, bounds))
        return ActionOutcome(verification_status="unverified")

    monkeypatch.setattr(service._capture, "capture", capture)
    monkeypatch.setattr(AXBackend, "press_visual_point", press, raising=False)
    return service, windows, frames, dispatched


def test_selects_exact_window_and_maps_retina_image_to_global_points(visual_backend):
    service, windows, _, dispatched = visual_backend
    windows.append(visual.Window(11, WINDOW.pid, (0, 0, 100, 100), 0))

    async def scenario():
        options, image = await service.snapshot(OWNER)
        assert image is None
        assert options["status"] == "choose_window"
        assert [window["window_id"] for window in options["windows"]] == [10, 11]
        payload, image = await service.snapshot(OWNER, 10)
        assert image == FRAME.png
        assert (payload["width"], payload["height"], payload["ocr_available"]) == (1200, 800, True)
        token = payload["snapshot_id"]
        results = await asyncio.gather(
            service.click(token, 0.25, 0.5, guard_mutation=lambda: None),
            service.click(token, 0.25, 0.5, guard_mutation=lambda: None),
            return_exceptions=True,
        )
        assert results[0]["verification_status"] == "unverified"
        assert results[1].code == "visual_snapshot_stale"
        assert dispatched == [(OWNER, WINDOW.pid, (-650, 250), WINDOW.bounds)]

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["moved", "covered", "offscreen", "changed_frame", "expired"])
def test_stale_or_covered_visual_target_is_rejected_before_dispatch(
    visual_backend, monkeypatch, change
):
    service, windows, frames, dispatched = visual_backend

    async def scenario():
        if change == "expired":
            monkeypatch.setattr(visual, "_SNAPSHOT_LIFETIME", -1)
        payload, _ = await service.snapshot(OWNER)
        if change == "moved":
            windows[0] = visual.Window(WINDOW.window_id, WINDOW.pid, (-700, 50, 600, 400), 0)
        elif change == "covered":
            windows.insert(0, visual.Window(999, WINDOW.pid, WINDOW.bounds, 5))
        elif change == "offscreen":
            monkeypatch.setattr(visual, "_point_is_onscreen", lambda point: False)
        elif change == "changed_frame":
            frames.append(visual.Frame(FRAME.width, FRAME.height, b"updated-frame", []))
        with pytest.raises(MacMaestroError) as exc:
            await service.click(payload["snapshot_id"], 0.5, 0.5, guard_mutation=lambda: None)
        expected = (
            "visual_point_obscured"
            if change in {"covered", "offscreen"}
            else "visual_snapshot_stale"
        )
        assert exc.value.code == expected
        assert not exc.value.may_have_modified
        assert dispatched == []

    asyncio.run(scenario())


def test_covered_window_uses_process_scoped_ax_but_never_physical_input(visual_backend):
    service, windows, _, dispatched = visual_backend
    windows.insert(0, visual.Window(999, 123, WINDOW.bounds, 0))
    service.foreground_enabled = True

    async def scenario():
        payload, _ = await service.snapshot(OWNER)
        with pytest.raises(MacMaestroError) as exc:
            await service.click(
                payload["snapshot_id"], 0.5, 0.5, "foreground", guard_mutation=lambda: None
            )
        assert exc.value.code == "visual_point_obscured"
        assert not exc.value.may_have_modified
        assert dispatched == []
        result = await service.click(
            payload["snapshot_id"], 0.5, 0.5, "accessibility", guard_mutation=lambda: None
        )
        assert result["method"] == "accessibility"
        assert dispatched == [(OWNER, WINDOW.pid, (-500, 250), WINDOW.bounds)]

    asyncio.run(scenario())


def test_foreground_is_an_explicit_opt_in_and_guard_runs_after_capture(visual_backend):
    service, _, _, dispatched = visual_backend

    async def scenario():
        payload, _ = await service.snapshot(OWNER)
        token = payload["snapshot_id"]
        with pytest.raises(MacMaestroError) as exc:
            await service.click(token, 0.5, 0.5, "foreground", guard_mutation=lambda: None)
        assert exc.value.code == "unsupported_in_background"

        calls = 0

        def guard():
            nonlocal calls
            calls += 1
            if calls == 2:
                raise MacMaestroError("Self-test started.", code="self_test_in_progress")

        with pytest.raises(MacMaestroError) as exc:
            await service.click(token, 0.5, 0.5, guard_mutation=guard)
        assert exc.value.code == "self_test_in_progress"
        assert dispatched == []
        assert (await service.click(token, 0.5, 0.5, guard_mutation=lambda: None))["ok"]

    asyncio.run(scenario())


def test_titled_window_on_another_space_is_read_and_untitled_helpers_need_an_id(
    visual_backend, offscreen
):
    service, windows, _, _ = visual_backend
    windows.clear()
    offscreen.extend([HELPER, OFFSPACE])

    async def scenario():
        payload, image = await service.snapshot(OWNER)
        assert payload["status"] == "captured"
        assert payload["window"]["window_id"] == OFFSPACE.window_id
        assert payload["window"]["on_screen"] is False
        assert image == FRAME.png
        payload, _ = await service.snapshot(OWNER, HELPER.window_id)
        assert payload["window"]["window_id"] == HELPER.window_id

    asyncio.run(scenario())


def test_on_screen_windows_keep_precedence_and_another_space_is_reached_by_id(
    visual_backend, offscreen
):
    service, _, _, _ = visual_backend
    offscreen.append(OFFSPACE)

    async def scenario():
        payload, _ = await service.snapshot(OWNER)
        assert (payload["window"]["window_id"], payload["window"]["on_screen"]) == (10, True)
        payload, _ = await service.snapshot(OWNER, OFFSPACE.window_id)
        assert (payload["window"]["window_id"], payload["window"]["on_screen"]) == (20, False)

    asyncio.run(scenario())


def test_visual_click_on_a_window_from_another_space_is_refused_before_dispatch(
    visual_backend, offscreen
):
    service, windows, _, dispatched = visual_backend
    windows.clear()
    offscreen.append(OFFSPACE)

    async def scenario():
        payload, _ = await service.snapshot(OWNER)
        with pytest.raises(MacMaestroError) as exc:
            await service.click(payload["snapshot_id"], 0.5, 0.5, guard_mutation=lambda: None)
        assert exc.value.code == "visual_point_obscured"
        assert not exc.value.may_have_modified
        assert dispatched == []

    asyncio.run(scenario())


def test_native_helper_opens_the_window_server_connection_before_capturing():
    source = files("mac_maestro").joinpath("fixtures/VisualCapture.swift").read_text()
    connection = source.index("_ = CGMainDisplayID()")
    assert connection < source.index("SCShareableContent.excludingDesktopWindows")
    assert connection < source.index("SCScreenshotManager.captureImage")
    assert "onScreenWindowsOnly: false" in source


@pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("MAC_MAESTRO_NATIVE_TESTS") != "1",
    reason="Set MAC_MAESTRO_NATIVE_TESTS=1 on macOS to capture the isolated native fixture.",
)
def test_native_snapshot_ocr_and_visual_press_preserve_focus():
    from mac_maestro.mcp_server import create_runtime, create_visual_service

    async def scenario():
        runtime = create_runtime()
        service = create_visual_service()
        try:
            job = runtime.start(visual=service)
            await runtime.task
            report = runtime.result(job["run_id"])
            if report["status"] == "blocked":
                pytest.skip(f"Missing native prerequisites: {report['errors']}")
            assert report["status"] == "passed", report["errors"]
            assert report["cleanup"]["status"] == "passed"
            assert {check["check"] for check in report["checks"] if check["passed"]} >= {
                "fixture_window_png",
                "fixture_increment_ocr",
                "visual_counter_0_to_1",
                "focus_launch",
                "focus_visual_click",
                "focus_cleanup",
                "focus_final_checks",
            }
            assert report["visual"]["timings_ms"]["ocr"] > 0
        finally:
            service.close()
            await runtime.close()

    asyncio.run(scenario())


def test_native_helper_preserves_the_png_when_ocr_is_unavailable(monkeypatch):
    capture = visual._SwiftCapture()

    async def prepare():
        return Path("/fake/VisualCapture")

    async def run(*arguments, timeout):
        assert arguments == ("/fake/VisualCapture", "capture", "10", "42")
        payload = {
            "width": FRAME.width,
            "height": FRAME.height,
            "window_bounds": WINDOW.bounds,
            "png_base64": base64.b64encode(FRAME.png).decode(),
            "text": [],
            "ocr_available": False,
        }
        return 0, json.dumps(payload).encode()

    monkeypatch.setattr(capture, "_prepare", prepare)
    monkeypatch.setattr(capture, "_run", run)
    frame = asyncio.run(capture.capture(WINDOW))
    assert frame.png == FRAME.png
    assert frame.text == []
    assert frame.ocr_available is False


def test_native_helper_is_compiled_once_across_server_instances(tmp_path, monkeypatch):
    monkeypatch.setattr(visual.sys, "platform", "darwin")
    monkeypatch.setattr(visual.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(visual.shutil, "which", lambda command: "/usr/bin/xcrun")
    builds = []

    async def compile_helper(*arguments, timeout):
        source = Path(arguments[-3])
        executable = Path(arguments[-1])
        builds.append(source.read_text())
        executable.write_bytes(b"native helper")
        executable.chmod(0o700)
        return 0, b""

    monkeypatch.setattr(visual._SwiftCapture, "_run", staticmethod(compile_helper))
    first = asyncio.run(visual._SwiftCapture()._prepare())
    second = asyncio.run(visual._SwiftCapture()._prepare())
    assert first == second
    assert first.read_bytes() == b"native helper"
    assert len(builds) == 1
    assert "SCScreenshotManager" in builds[0]
    assert list(first.parent.iterdir()) == [first]


@pytest.mark.parametrize(("recognize", "limit"), [(True, 30), (False, 12)])
def test_visual_timeout_is_distinct_from_an_invalid_frame(monkeypatch, recognize, limit):
    capture = visual._SwiftCapture()

    async def prepare():
        return Path("/fake/VisualCapture")

    async def timeout_capture(*args, timeout):
        assert timeout == limit
        raise TimeoutError

    monkeypatch.setattr(capture, "_prepare", prepare)
    monkeypatch.setattr(capture, "_run", timeout_capture)
    with pytest.raises(MacMaestroError) as failure:
        asyncio.run(capture.capture(WINDOW, recognize_text=recognize))
    assert failure.value.code == "visual_capture_timeout"
    assert not failure.value.may_have_modified
