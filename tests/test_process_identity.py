from types import SimpleNamespace

import pytest

pytest.importorskip("ApplicationServices")
from _ax_harness import Harness
from CoreFoundation import kCFRunLoopDefaultMode

import mac_maestro.backends.ax as ax
from mac_maestro.errors import ActionExecutionError


def application(pid: int, terminated: bool = False) -> SimpleNamespace:
    return SimpleNamespace(processIdentifier=lambda: pid, isTerminated=lambda: terminated)


def test_process_lookup_refreshes_cocoa_before_each_query(monkeypatch):
    cached = []
    pending = [application(7)]
    turns = []

    def run_loop(mode, seconds, return_after_source):
        turns.append((mode, seconds, return_after_source))
        cached[:] = pending

    monkeypatch.setattr(ax, "CFRunLoopRunInMode", run_loop, raising=False)
    monkeypatch.setattr(
        ax,
        "NSRunningApplication",
        SimpleNamespace(runningApplicationsWithBundleIdentifier_=lambda bundle: cached),
    )
    assert ax.AXBackend._pid_for_bundle_id("test.fixture") == 7
    pending[:] = [application(8)]
    assert ax.AXBackend._pid_for_bundle_id("test.fixture") == 8
    assert turns == [(kCFRunLoopDefaultMode, 0.01, False)] * 2


@pytest.mark.parametrize(
    "fresh_apps",
    [[], [application(7, terminated=True)], [application(7), application(8)], [application(0)]],
    ids=["absent", "terminated", "ambiguous", "invalid_pid"],
)
def test_refreshed_process_lookup_still_rejects_an_invalid_target(monkeypatch, fresh_apps):
    cached = [application(7)]

    def run_loop(*args):
        cached[:] = fresh_apps

    monkeypatch.setattr(ax, "CFRunLoopRunInMode", run_loop, raising=False)
    monkeypatch.setattr(
        ax,
        "NSRunningApplication",
        SimpleNamespace(runningApplicationsWithBundleIdentifier_=lambda bundle: cached),
    )
    with pytest.raises(ActionExecutionError) as failure:
        ax.AXBackend._pid_for_bundle_id("test.fixture")
    assert failure.value.code == "target_process_unavailable"
    assert not failure.value.may_have_modified


def test_visual_press_rejects_a_process_replaced_during_refresh(monkeypatch):
    harness = Harness(monkeypatch.setattr)

    def run_loop(*args):
        harness.target_pid = 8

    monkeypatch.setattr(ax, "CFRunLoopRunInMode", run_loop)
    with pytest.raises(ActionExecutionError) as failure:
        harness.backend.press_visual_point(
            "test.fixture",
            7,
            (10, 10),
            (0, 0, 20, 20),
            before_dispatch=lambda: pytest.fail("A replacement process reached dispatch."),
        )
    assert failure.value.code == "target_process_changed"
    assert not failure.value.may_have_modified
    assert not harness.calls


def test_process_lookup_stops_if_cocoa_refresh_fails(monkeypatch):
    def run_loop(*args):
        raise TimeoutError("refresh failed")

    monkeypatch.setattr(ax, "CFRunLoopRunInMode", run_loop, raising=False)
    with pytest.raises(ActionExecutionError) as failure:
        ax.AXBackend._pid_for_bundle_id("test.fixture")
    assert failure.value.code == "ax_query_failed"
    assert not failure.value.may_have_modified
