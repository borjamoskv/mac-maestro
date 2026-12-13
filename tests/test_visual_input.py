import pytest

pytest.importorskip("ApplicationServices")
import ApplicationServices as services
import Quartz
from _ax_harness import Harness

import mac_maestro.backends.ax as ax
from mac_maestro.errors import ActionExecutionError, MacMaestroError

BUNDLE = "test.fixture"
PID = 7
WINDOW_ID = 201
BOUNDS = (-50.0, 100.0, 200.0, 150.0)
POINT = (-30.5, 150.5)


@pytest.fixture
def harness(monkeypatch):
    instance = Harness(monkeypatch.setattr)
    instance.nodes["window"].update(
        AXPosition=services.AXValueCreate(services.kAXValueCGPointType, BOUNDS[:2]),
        AXSize=services.AXValueCreate(services.kAXValueCGSizeType, BOUNDS[2:]),
    )
    instance.nodes["button"]["AXWindow"] = "window"
    monkeypatch.setattr(ax, "AXUIElementCopyElementAtPosition", lambda *args: (0, "button"))
    return instance


def visual_press(harness, before_dispatch=lambda: None):
    return harness.backend.press_visual_point(
        BUNDLE, PID, POINT, BOUNDS, before_dispatch=before_dispatch
    )


def visual_click(harness, before_dispatch=lambda: None):
    return harness.backend.click_foreground_visual_point(
        BUNDLE, PID, POINT, BOUNDS, window_id=WINDOW_ID, before_dispatch=before_dispatch
    )


def test_visual_press_uses_an_app_scoped_hit_omitted_from_the_tree(harness, monkeypatch):
    hits = []
    harness.nodes["window"]["AXChildren"].remove("button")
    harness.nodes["button"].pop("AXTitle")

    def hit(app, x, y, out):
        hits.append((app, x, y, out))
        return 0, "button"

    def guard():
        assert not harness.calls

    monkeypatch.setattr(ax, "AXUIElementCopyElementAtPosition", hit)
    outcome = visual_press(harness, guard)
    assert outcome.verification_status == "unverified"
    assert outcome.may_have_modified
    assert hits == [("app7", *POINT, None)]
    assert harness.calls == [("press", "button", "AXPress")]
    assert harness.focus_pid == 9


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("no_hit", "visual_no_ax_action"),
        ("no_ax_press", "visual_no_ax_action"),
        ("different_pid", "wrong_process"),
        ("window_missing", "visual_window_mismatch"),
        ("different_bounds", "visual_window_mismatch"),
        ("disabled", "invalid_target"),
        ("hidden", "invalid_target"),
        ("blocked_title", "safety_rejected"),
        ("blocked_description", "safety_rejected"),
    ],
)
def test_visual_press_refuses_a_mismatch_without_dispatch(harness, monkeypatch, change, code):
    if change == "no_hit":
        monkeypatch.setattr(ax, "AXUIElementCopyElementAtPosition", lambda *args: (-25212, None))
    elif change == "no_ax_press":
        harness.actions = {"window": ["AXPress"]}
    elif change == "different_pid":
        harness.pids["button"] = 42
    elif change == "window_missing":
        harness.nodes["button"].pop("AXWindow")
    elif change == "different_bounds":
        harness.nodes["window"]["AXSize"] = services.AXValueCreate(
            services.kAXValueCGSizeType, (20.0, 30.0)
        )
    elif change == "disabled":
        harness.nodes["button"]["AXEnabled"] = False
    elif change == "hidden":
        harness.nodes["button"]["AXVisible"] = False
    elif change == "blocked_title":
        harness.nodes["button"]["AXTitle"] = "Remove"
    elif change == "blocked_description":
        harness.nodes["button"]["AXDescription"] = "Delete"

    with pytest.raises(MacMaestroError) as failure:
        visual_press(harness)
    assert failure.value.code == code
    assert not failure.value.may_have_modified
    assert not harness.calls


def test_visual_press_reports_uncertainty_after_ax_dispatch(harness):
    harness.press_error = -25204
    with pytest.raises(ActionExecutionError) as failure:
        visual_press(harness)
    assert failure.value.code == "ax_timeout"
    assert failure.value.verification_status == "unverified"
    assert failure.value.may_have_modified
    assert harness.calls == [("press", "button", "AXPress")]


@pytest.fixture
def pointer(harness, monkeypatch):
    harness.focus_pid = PID
    created, flags, fields, posted = [], [], [], []

    def create(source, kind, position, button):
        created.append((source, kind, position, button))
        return kind

    monkeypatch.setattr(Quartz, "CGPreflightPostEventAccess", lambda: True)
    monkeypatch.setattr(Quartz, "CGEventSourceCreate", lambda state: state)
    monkeypatch.setattr(Quartz, "CGEventCreateMouseEvent", create)
    monkeypatch.setattr(Quartz, "CGEventSetFlags", lambda *args: flags.append(args))
    monkeypatch.setattr(Quartz, "CGEventSetIntegerValueField", lambda *args: fields.append(args))
    monkeypatch.setattr(Quartz, "CGEventPostToPid", lambda *args: posted.append(args))
    return created, flags, fields, posted


def test_visual_mouse_click_posts_one_pair_only_to_the_focused_pid(harness, pointer):
    created, flags, fields, posted = pointer

    def guard():
        assert not posted

    outcome = visual_click(harness, guard)
    assert outcome.verification_status == "unverified"
    assert outcome.may_have_modified
    kinds = (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp)
    assert created == [
        (Quartz.kCGEventSourceStatePrivate, kind, POINT, Quartz.kCGMouseButtonLeft)
        for kind in kinds
    ]
    assert flags == [(kind, 0) for kind in kinds]
    assert fields == [
        (kind, field, value)
        for kind in kinds
        for field, value in (
            (Quartz.kCGMouseEventClickState, 1),
            (Quartz.kCGMouseEventWindowUnderMousePointer, WINDOW_ID),
            (Quartz.kCGMouseEventWindowUnderMousePointerThatCanHandleThisEvent, WINDOW_ID),
        )
    ]
    assert posted == [(PID, kind) for kind in kinds]
    assert not harness.calls


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("foreground_pid", "visual_target_not_foreground"),
        ("focused_bounds", "visual_window_mismatch"),
        ("permission", "visual_event_post_denied"),
        ("guard", "visual_point_occluded"),
        ("focus_during_guard", "focus_changed"),
    ],
)
def test_visual_mouse_click_refuses_to_post_if_a_dispatch_gate_fails(
    harness, pointer, monkeypatch, change, code
):
    if change == "foreground_pid":
        harness.focus_pid = 9
    elif change == "focused_bounds":
        harness.nodes["window"].pop("AXSize")
    elif change == "permission":
        monkeypatch.setattr(Quartz, "CGPreflightPostEventAccess", lambda: False)

    def guard():
        if change == "guard":
            raise ActionExecutionError("Window was occluded.", code="visual_point_occluded")
        if change == "focus_during_guard":
            harness.focus_pid = 9

    with pytest.raises(ActionExecutionError) as failure:
        visual_click(harness, guard)
    assert failure.value.code == code
    assert not failure.value.may_have_modified
    assert not pointer[3]


def test_visual_mouse_click_reports_uncertain_dispatch_without_retry(harness, pointer, monkeypatch):
    posted = pointer[3]

    def post(pid, kind):
        posted.append((pid, kind))
        if kind == Quartz.kCGEventLeftMouseUp:
            raise TimeoutError("Outcome unknown")

    monkeypatch.setattr(Quartz, "CGEventPostToPid", post)
    with pytest.raises(ActionExecutionError) as failure:
        visual_click(harness)
    assert failure.value.code == "visual_click_uncertain"
    assert failure.value.verification_status == "unverified"
    assert failure.value.may_have_modified
    assert posted == [(PID, Quartz.kCGEventLeftMouseDown), (PID, Quartz.kCGEventLeftMouseUp)]
