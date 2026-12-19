import asyncio
import operator
import sys
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, call

import pytest

from mac_maestro import local_vision as vision
from mac_maestro import visual
from mac_maestro.errors import MacMaestroError
from mac_maestro.local_vision import VisionError, bind_visible, read_window, verify_visible

BUNDLE = "test.demo"
WINDOW = visual.Window(7, 42, (-600, 100, 600, 400), 0, "Editor")
ROW = {"text": "Editar", "confidence": 0.96, "x": 0.5, "y": 0.5, "width": 0.2, "height": 0.1}
FRAME = visual.Frame(1200, 800, b"private-pixels", [ROW])


@pytest.fixture
def scene(monkeypatch: pytest.MonkeyPatch) -> Mock:
    backend = Mock()
    backend._focus_state.return_value = (9, "front")
    backend._best_root_element.return_value = "window"
    backend._same_focus.side_effect = operator.eq
    monkeypatch.setitem(sys.modules, "mac_maestro.backends.ax", Mock(AXBackend=lambda: backend))
    monkeypatch.setitem(sys.modules, "ApplicationServices", Mock())
    monkeypatch.setitem(sys.modules, "objc", Mock(error=RuntimeError))
    state = Mock(
        backend=backend,
        capture=AsyncMock(return_value=FRAME),
        owner=Mock(return_value=WINDOW.pid),
        windows=Mock(return_value=(WINDOW,)),
        on_screen=Mock(return_value=True),
    )
    monkeypatch.setattr(visual._SwiftCapture, "capture", state.capture)
    monkeypatch.setattr(visual, "_owner_pid", state.owner)
    monkeypatch.setattr(visual, "_onscreen_windows", state.windows)
    monkeypatch.setattr(visual, "_point_is_onscreen", state.on_screen)
    return state


def test_single_use_binding_rechecks_ax_root_and_screen_coordinates(scene: Mock) -> None:
    check = asyncio.run(bind_visible(BUNDLE, "Editar"))
    assert scene.capture.await_args_list == [
        call(WINDOW, recognize_text=True),
        call(WINDOW, recognize_text=False),
    ]
    scene.backend._require_visual_window_bounds.assert_called_with("window", 42, WINDOW.bounds)
    check()
    assert scene.owner.call_args_list == [call(BUNDLE)] * 3
    assert call((-240, 320)) in scene.on_screen.call_args_list
    with pytest.raises(VisionError):
        check()
    scene.backend.click.assert_not_called()


def test_exact_line_accepts_canonically_equivalent_accents(scene: Mock) -> None:
    scene.capture.return_value = replace(FRAME, text=[dict(ROW, text="Sí")])
    asyncio.run(verify_visible(BUNDLE, "Si\u0301"))


@pytest.mark.parametrize("expected", ["", " ", "a\nb", "a" * 129, " Editar"])
def test_invalid_precondition_never_requests_images(scene: Mock, expected: str) -> None:
    with pytest.raises(VisionError):
        asyncio.run(bind_visible(BUNDLE, expected))
    scene.capture.assert_not_called()


@pytest.mark.parametrize(
    "frame",
    [
        replace(FRAME, text=[]),
        replace(FRAME, text=[ROW] * 257),
        replace(FRAME, text=[ROW, dict(ROW, confidence=0.1)]),
        replace(FRAME, text=[dict(ROW, text="Editar aquí")]),
        replace(FRAME, text=[dict(ROW, text="editar")]),
        replace(FRAME, text=[dict(ROW, confidence=0.899)]),
        replace(FRAME, text=[dict(ROW, confidence=True)]),
        replace(FRAME, text=[dict(ROW, x=float("nan"))]),
        replace(FRAME, text=[dict(ROW, width=0.6)]),
        replace(FRAME, text=[dict(ROW, height=0.0)]),
        replace(FRAME, text=[dict(ROW, text="x\u202ey")]),
        replace(FRAME, ocr_available=False),
        replace(FRAME, png=b""),
        replace(FRAME, width=1601),
        replace(FRAME, height=True),
    ],
)
def test_incomplete_ambiguous_or_partial_ocr_stops_before_refresh(
    scene: Mock, frame: visual.Frame
) -> None:
    scene.capture.return_value = frame
    with pytest.raises(VisionError) as error:
        asyncio.run(verify_visible(BUNDLE, "Editar"))
    assert "Editar" not in str(error.value)
    assert scene.capture.await_count == 1


@pytest.mark.parametrize(
    "windows",
    [(), (WINDOW, replace(WINDOW, window_id=8)), (replace(WINDOW, on_screen=False),)],
)
def test_missing_or_ambiguous_window_never_captures(
    scene: Mock, windows: tuple[visual.Window, ...]
) -> None:
    scene.windows.return_value = windows
    with pytest.raises(VisionError):
        asyncio.run(read_window(BUNDLE))
    scene.capture.assert_not_called()


def test_mismatched_focused_window_in_target_app_never_captures(scene: Mock) -> None:
    scene.backend._focus_state.return_value = (WINDOW.pid, "sheet")
    with pytest.raises(VisionError):
        asyncio.run(read_window(BUNDLE))
    scene.capture.assert_not_called()


@pytest.mark.parametrize("changed", ["pid", "focus", "root", "title", "id", "bounds", "cover"])
def test_final_guard_rejects_retargeting_and_partial_occlusion(scene: Mock, changed: str) -> None:
    check = asyncio.run(bind_visible(BUNDLE, "Editar"))
    if changed == "pid":
        scene.owner.return_value = 55
    elif changed == "focus":
        scene.backend._focus_state.return_value = (9, "other")
    elif changed == "root":
        scene.backend._best_root_element.return_value = "another"
    elif changed == "title":
        scene.windows.return_value = (replace(WINDOW, title="New document"),)
    elif changed == "id":
        scene.windows.return_value = (replace(WINDOW, window_id=19),)
    elif changed == "bounds":
        scene.windows.return_value = (replace(WINDOW, bounds=(-600, 101, 600, 400)),)
    else:
        scene.windows.return_value = (visual.Window(20, 52, (-301, 299, 4, 4), 4), WINDOW)
    with pytest.raises(VisionError):
        check()


def test_expired_guard_does_not_reacquire_a_target(
    scene: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vision, "monotonic", Mock(side_effect=[5.0, 8.0]))
    check = asyncio.run(bind_visible(BUNDLE, "Editar"))
    with pytest.raises(VisionError):
        check()
    assert scene.owner.call_count == 2


def test_pixels_changed_while_recognizing_text_block_the_click(scene: Mock) -> None:
    scene.capture.side_effect = [FRAME, replace(FRAME, png=b"other")]
    with pytest.raises(VisionError):
        asyncio.run(bind_visible(BUNDLE, "Editar"))


def test_helper_failures_keep_a_code_without_private_text(scene: Mock) -> None:
    scene.capture.side_effect = MacMaestroError("private-text", code="screen_recording_required")
    with pytest.raises(VisionError) as error:
        asyncio.run(read_window(BUNDLE))
    assert error.value.code == "screen_recording_required"
    assert "private-text" not in str(error.value)
    assert error.value.__context__ is None


def test_preview_only_returns_bounded_exposed_high_confidence_text(scene: Mock) -> None:
    scene.windows.return_value = (visual.Window(20, 52, (-301, 299, 4, 4), 4), WINDOW)
    rows = [ROW, dict(ROW, text="Ignored", confidence=0.1, y=0.1)]
    rows.extend(dict(ROW, text=str(i), y=0.1) for i in range(20))
    scene.capture.return_value = replace(FRAME, text=rows)
    assert asyncio.run(read_window(BUNDLE)) == tuple(str(i) for i in range(12))
    assert scene.capture.await_count == 1


def test_offscreen_text_cannot_be_previewed_or_used(scene: Mock) -> None:
    scene.on_screen.return_value = False
    with pytest.raises(VisionError):
        asyncio.run(read_window(BUNDLE))
    with pytest.raises(VisionError):
        asyncio.run(bind_visible(BUNDLE, "Editar"))
