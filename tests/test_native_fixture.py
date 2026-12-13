import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from mac_maestro.errors import MacMaestroError
from mac_maestro.native_fixture import NativeFixture, _free_frame_origin


@pytest.mark.parametrize(
    "occupied,expected",
    [
        ([], (-1000, -300)),
        ([(-1000, -300, 1000, 610)], None),
        ([(-1000, -300, 1000, 420), (-1000, 120, 650, 200)], (-350, 120)),
    ],
)
def test_choose_only_a_fully_clear_fixture_frame(occupied, expected):
    assert _free_frame_origin((-1000, -300, 1000, 620), (320, 192), occupied) == expected


@pytest.mark.parametrize("extra_labels", [False, True])
def test_visual_launch_places_only_its_background_fixture(
    running_fixture, monkeypatch, extra_labels
):
    fixture, _ = running_fixture
    commands = []
    monkeypatch.setattr("mac_maestro.native_fixture._visual_position_args", lambda: ("80", "810"))

    async def command(*args, **kwargs):
        commands.append(args)
        fixture.ready.write_text("7")

    monkeypatch.setattr(fixture, "_command", command)
    asyncio.run(fixture.launch(prefer_clear_space=True, extra_labels=extra_labels))
    expected = ("/usr/bin/open", "-g", "-n", str(fixture.app), "--args", str(fixture.ready))
    options = ("--extra-labels",) if extra_labels else ()
    assert commands == [(*expected, "80", "810", *options)]


def test_prepare_loads_packaged_source_and_builds_only_private_app(tmp_path, monkeypatch):
    fixture = NativeFixture(tmp_path, "test")
    calls = []
    monkeypatch.setattr("mac_maestro.native_fixture.shutil.which", lambda name: "/usr/bin/xcrun")

    async def command(*args, **kwargs):
        calls.append((args, kwargs))
        fixture.executable.write_bytes(b"fixture")

    monkeypatch.setattr(fixture, "_command", command)
    asyncio.run(fixture.prepare())
    source = tmp_path / "BackgroundFixture.swift"
    assert "nonactivatingPanel" in source.read_text()
    assert "withTimeInterval: 150" in source.read_text()
    assert calls[0][0] == (
        "/usr/bin/xcrun",
        "swiftc",
        str(source),
        "-o",
        str(fixture.executable),
        "-module-cache-path",
        str(tmp_path / "module-cache"),
    )
    assert calls[0][1]["timeout"] == 90
    asyncio.run(fixture.cleanup())
    assert not fixture.app.exists() and not source.exists()


@pytest.mark.parametrize("cancel", [False, True])
def test_helper_timeout_or_cancellation_reaps_own_process(tmp_path, cancel):
    fixture = NativeFixture(tmp_path, "test")

    async def scenario():
        task = asyncio.create_task(
            fixture._command(
                sys.executable,
                "-c",
                "import os,time; print(os.getpid(),flush=True); time.sleep(60)",
                timeout=10 if cancel else 0.4,
                log_name="pid.log",
            )
        )
        if cancel:
            async with asyncio.timeout(3):
                while not (tmp_path / "pid.log").exists() or not (tmp_path / "pid.log").read_text():
                    await asyncio.sleep(0.01)
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
            await task

    asyncio.run(scenario())
    pid = int((tmp_path / "pid.log").read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_command_exit_failure_is_explicit(tmp_path):
    fixture = NativeFixture(tmp_path, "test")
    with pytest.raises(MacMaestroError) as exc:
        asyncio.run(
            fixture._command(
                sys.executable, "-c", "raise SystemExit(2)", timeout=3, log_name="compiler.log"
            )
        )
    assert exc.value.code == "fixture_command_failed"


@pytest.fixture
def running_fixture(tmp_path, monkeypatch):
    appkit = pytest.importorskip("AppKit")
    fixture = NativeFixture(tmp_path, "test")
    fixture.pid = 7
    fixture.launch_attempted = True
    fixture.executable.parent.mkdir(parents=True)
    fixture.executable.write_bytes(b"fixture")
    state = {"pid": 7, "path": fixture.executable, "terminated": False, "terminate_calls": 0}

    def terminate():
        state["terminate_calls"] += 1
        state["terminated"] = True
        return True

    app = SimpleNamespace(
        executableURL=lambda: SimpleNamespace(path=lambda: str(state["path"])),
        processIdentifier=lambda: state["pid"],
        isTerminated=lambda: state["terminated"],
        terminate=terminate,
    )
    monkeypatch.setattr(
        appkit,
        "NSRunningApplication",
        SimpleNamespace(
            runningApplicationsWithBundleIdentifier_=lambda bundle: (
                [] if state["terminated"] else [app]
            )
        ),
    )
    return fixture, state


def test_launch_uses_background_flags_and_checks_ready_pid(running_fixture, monkeypatch):
    fixture, state = running_fixture
    commands = []

    async def command(*args, **kwargs):
        commands.append(args)
        fixture.ready.write_text("7")

    monkeypatch.setattr(fixture, "_command", command)
    asyncio.run(fixture.launch())
    assert commands == [
        ("/usr/bin/open", "-g", "-n", str(fixture.app), "--args", str(fixture.ready))
    ]
    assert fixture.pid == 7


def test_cleanup_terminates_only_matching_fixture(running_fixture):
    fixture, state = running_fixture
    asyncio.run(fixture.cleanup())
    assert state["terminate_calls"] == 1
    assert not fixture.app.exists()


@pytest.mark.parametrize("mismatch", ["pid", "path"])
def test_cleanup_refuses_changed_process_identity(running_fixture, mismatch):
    fixture, state = running_fixture
    state[mismatch] = 8 if mismatch == "pid" else Path("/Applications/Other.app/executable")
    with pytest.raises(MacMaestroError) as exc:
        asyncio.run(fixture.cleanup())
    assert exc.value.code == "fixture_identity_failed"
    assert state["terminate_calls"] == 0
    assert fixture.app.exists()


def test_benchmark_keeps_first_measurement_out_of_warm_percentiles():
    from benchmark_native import summarize

    rows = [{"ocr": 1000}] + [{"ocr": value} for value in range(1, 21)]
    result = summarize(rows)
    assert result["first_ms"] == {"ocr": 1000}
    assert result["warm_ms"] == {"ocr": {"p50": 10, "p95": 19}}
    assert result["warm_samples"] == 20


@pytest.mark.parametrize("changed_at", [None, "before", "after"])
def test_benchmark_stops_on_focus_change_without_retrying_the_tool(changed_at):
    from benchmark_native import checked_call

    calls = []

    def check_focus():
        if changed_at == ("after" if calls else "before"):
            raise RuntimeError("focus_changed")

    async def call_tool(name, arguments):
        calls.append(name)
        return SimpleNamespace(isError=False, structuredContent={"ok": True})

    session = SimpleNamespace(call_tool=call_tool)
    if changed_at is None:
        assert asyncio.run(checked_call(session, check_focus, "get_ui_snapshot")) == {"ok": True}
    else:
        with pytest.raises(RuntimeError, match="focus_changed"):
            asyncio.run(checked_call(session, check_focus, "get_ui_snapshot"))
    assert calls == ([] if changed_at == "before" else ["get_ui_snapshot"])


@pytest.mark.parametrize("change", ["none", "counter", "missing", "truncated"])
def test_paired_benchmark_requires_a_complete_grid_and_the_expected_counter(change):
    from benchmark_native import panel_size

    labels = [
        {"element_id": str(i), "role": "AXStaticText", "description": f"Benchmark cell {i}"}
        for i in range(96)
    ]
    counter = {
        "element_id": "counter",
        "role": "AXStaticText",
        "description": "Fixture count",
        "value": "42" if change != "counter" else "41",
    }
    if change == "missing":
        labels.pop()
    panel = {
        "element_id": "window",
        "role": "AXWindow",
        "truncated": change == "truncated",
        "children": [*labels, counter],
    }
    if change == "none":
        assert panel_size(panel, 42) == 98
    else:
        with pytest.raises(RuntimeError, match="benchmark"):
            panel_size(panel, 42)
