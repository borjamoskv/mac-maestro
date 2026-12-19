"""Integration boundaries with synthetic UI, audio and model data."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from mac_maestro import local_commands as cmd
from mac_maestro import local_offline as offline
from mac_maestro.local_memory import CortexError
from mac_maestro.local_policy import propose_policy, recipe_id
from mac_maestro.local_vision import VisionError
from mac_maestro.local_workflow import example_catalog, run_recipe


def test_process_policy_denies_network_and_runs_an_offline_demo(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), GOOGLE_API_KEY="test-marker", HF_HUB_OFFLINE="0")
    src = Path(__file__).resolve().parents[1] / "src"
    env["PYTHONPATH"] = os.pathsep.join([str(src), env.get("PYTHONPATH", "")])
    code = """
import os, socket
from mac_maestro.local_commands import main
from mac_maestro.local_offline import OfflineError
assert main(["--demo"]) == 0
assert os.environ["HF_HUB_OFFLINE"] == "1"
assert "GOOGLE_API_KEY" not in os.environ
for fn in [lambda: socket.getaddrinfo("localhost", 443), lambda: open(".env")]:
    try:
        fn()
    except OfflineError:
        continue
    raise AssertionError
"""
    run = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        cwd=tmp_path,
        timeout=30,
        text=True,
        capture_output=True,
    )
    assert run.returncode == 0, (run.stdout, run.stderr)
    assert "verificados  2" in run.stdout
    assert "test-marker" not in repr(run)


def test_native_probe_rejects_an_ineffective_policy(monkeypatch):
    handle = Mock()
    monkeypatch.setattr(offline.socket, "socket", lambda *_: handle)
    handle.__enter__ = Mock(return_value=handle)
    handle.__exit__ = Mock(return_value=False)
    with pytest.raises(offline.OfflineError):
        offline._probe()
    handle.bind.assert_called_once_with(("127.0.0.1", 0))
    handle.listen.assert_called_once()


def test_missing_boundary_stops_before_touching_devices_or_persistence(monkeypatch):
    stop = Mock(side_effect=offline.OfflineError)
    monkeypatch.setattr(offline, "install", stop)
    session = Mock()
    monkeypatch.setattr(cmd, "_session", session)
    assert cmd.main(["--demo", "--whisper", "bad", "--listen", "2", "--memory", "db"]) == 2
    session.assert_not_called()


@pytest.fixture
def local(monkeypatch):
    monkeypatch.setattr(offline, "install", lambda: "isolated test")
    monkeypatch.setattr(cmd.local_panel, "show_result", Mock())
    monkeypatch.setattr(cmd.local_panel, "approve_step", Mock(return_value=True))
    monkeypatch.setattr(cmd.local_panel, "approve_recording", Mock(return_value=True))
    monkeypatch.setattr(cmd.local_voice, "validate_voice", Mock())
    monkeypatch.setattr(cmd.local_voice, "transcribe", Mock(return_value="Petición privada."))
    monkeypatch.setattr(cmd, "validate_model", Mock())
    monkeypatch.setattr(cmd, "choose_local", Mock(return_value=1))
    monkeypatch.setattr(cmd, "CortexMemory", Mock())
    return cmd.CortexMemory.return_value


def test_whisper_selects_exact_alias_locally_without_loading_mlx(local, capsys):
    cmd.local_voice.transcribe.return_value = "Sumar uno."
    assert cmd.main(["--demo", "--whisper", "weights", "--audio", "input.wav"]) == 0
    assert "verificados  1" in capsys.readouterr().out
    cmd.local_voice.transcribe.assert_called_once_with(
        model=Path("weights"), audio=Path("input.wav"), seconds=0, language="es"
    )
    cmd.choose_local.assert_not_called()


def test_recording_cancellation_never_opens_the_microphone(local):
    cmd.local_panel.approve_recording.return_value = False
    assert cmd.main(["--demo", "--panel", "--whisper", "weights", "--listen", "3"]) == 1
    cmd.local_voice.transcribe.assert_not_called()
    cmd.local_panel.approve_step.assert_not_called()


def test_model_and_voice_permissions_are_checked_before_input(local, tmp_path):
    policy = tmp_path / "policy.json"
    policy.write_text(propose_policy(example_catalog().workflows[0]))
    args = ["--catalog", "missing", "--execute", "--panel", "--policy", str(policy)]
    for extra in (["--whisper", "weights", "--listen", "4"], ["--model", "/model"]):
        assert cmd.main(args + extra) == 2
    cmd.local_voice.validate_voice.assert_not_called()
    cmd.local_voice.transcribe.assert_not_called()
    cmd.validate_model.assert_not_called()
    cmd.choose_local.assert_not_called()


def test_a_policy_can_be_reviewed_then_revoked_at_confirmation(
    local, tmp_path, monkeypatch, capsys
):
    catalog = tmp_path / "catalog.json"
    policy = tmp_path / "policy.json"
    catalog.write_text(example_catalog().model_dump_json())
    args = ["--catalog", str(catalog)]
    assert cmd.main(args + ["--choose", "Sumar uno", "--propose-policy"]) == 0
    policy.write_text(capsys.readouterr().out)
    policy.chmod(0o600)
    monkeypatch.setattr(cmd.local_panel, "ask_intent", lambda *a, **k: "Sumar uno")
    mock = Mock()
    monkeypatch.setitem(sys.modules, "mac_maestro.backends.ax", SimpleNamespace(AXBackend=mock))
    cmd.local_panel.approve_step.side_effect = lambda _: policy.unlink() is None
    assert cmd.main(args + ["--panel", "--execute"]) == 2
    cmd.local_panel.approve_step.assert_not_called()
    assert cmd.main(args + ["--panel", "--execute", "--policy", str(policy)]) == 2
    cmd.local_panel.approve_step.assert_called_once()
    mock.assert_not_called()


def test_voice_to_mlx_to_vision_to_ax_to_cortex_has_separate_data_paths(
    local, tmp_path, monkeypatch, capsys
):
    class Observed(cmd._Counter):
        checks_vision = True

        def click(self, match):
            self.check.before_press()
            super().click(match)

    flow = cmd._require_vision(example_catalog().workflows[1])
    catalog = tmp_path / "catalog.json"
    policy = tmp_path / "policy.json"
    catalog.write_text(example_catalog().model_dump_json())
    policy.write_text(
        json.dumps({**json.loads(propose_policy(flow)), "allow_model": True, "allow_voice": True})
    )
    policy.chmod(0o600)
    counter = Observed()
    ax = SimpleNamespace(AXBackend=lambda *, verification: counter.bind(verification))
    monkeypatch.setitem(sys.modules, "mac_maestro.backends.ax", ax)
    final_check = Mock()
    bind = AsyncMock(return_value=final_check)
    monkeypatch.setattr(cmd.local_vision, "bind_visible", bind)
    assert (
        cmd.main(
            [
                "--catalog",
                str(catalog),
                "--with-vision",
                "--policy",
                str(policy),
                "--panel",
                "--execute",
                "--model",
                "/model",
                "--memory",
                "db",
                "--whisper",
                "weights",
                "--listen",
                "4",
            ]
        )
        == 0
    )
    assert counter.count == final_check.call_count == bind.await_count == 2
    assert cmd.local_panel.approve_step.call_count == 2
    cmd.choose_local.assert_called_once_with(
        "Petición privada", ("Sumar uno", "Sumar dos"), model=Path("/model")
    )
    assert all(c.args == (flow.bundle_id, "Increment") for c in bind.await_args_list)
    events = [c.kwargs for c in local.append.call_args_list]
    assert [e["event"] for e in events] == ["approved", "verified"] * 2
    assert [e["step"] for e in events] == [1, 1, 2, 2]
    assert {e["recipe_id"] for e in events} == {recipe_id(flow)}
    assert len({e["run_id"] for e in events}) == 1
    assert all(set(e) == {"run_id", "recipe_id", "step", "event"} for e in events)
    local.close.assert_called_once()
    assert "privada" not in repr(capsys.readouterr())


def test_unavailable_vision_stops_before_the_backend_is_created(local, monkeypatch):
    flow = cmd._require_vision(example_catalog().workflows[0])
    failure = AsyncMock(side_effect=VisionError("refused"))
    monkeypatch.setattr(cmd.local_vision, "bind_visible", failure)
    backend = Mock()
    result = asyncio.run(
        run_recipe(flow, make_backend=backend, approve=lambda _: True, record=local.append)
    )
    assert result.code == "vision_unavailable" and not result.may_have_modified
    assert [c.args for c in local.append.call_args_list] == [(1, "approved"), (1, "stopped")]
    backend.assert_not_called()


def test_failed_receipt_stops_execution_without_repeating_the_press(local):
    counter = cmd._Counter()
    flow = example_catalog().workflows[1]
    for failure_at in (0, 1):
        local.append.side_effect = [None] * failure_at + [CortexError("write blocked")]
        with pytest.raises(CortexError):
            asyncio.run(
                run_recipe(
                    flow, make_backend=counter.bind, approve=lambda _: True, record=local.append
                )
            )
        assert counter.count == failure_at


def test_ocr_view_does_not_log_or_send_text_to_any_selector(local, monkeypatch, capsys):
    read = AsyncMock(return_value=("Private label",))
    monkeypatch.setattr(cmd.local_vision, "read_window", read)
    assert cmd.main(["--vision", "test.app"]) == 0
    cmd.local_panel.show_result.assert_called_once_with("Private label")
    assert "Private label" not in repr(capsys.readouterr())
    cmd.choose_local.assert_not_called()
    cmd.CortexMemory.assert_not_called()


def test_separate_test_receipts_and_read_only_verification(local, capsys):
    assert cmd.main(["--demo", "--memory", "db"]) == 0
    assert local.append.call_args.kwargs["recipe_id"] != recipe_id(example_catalog().workflows[1])
    local.verify.return_value = 4
    assert cmd.main(["--verify-memory", "db"]) == 0
    cmd.CortexMemory.assert_called_with(Path("db"), create=False)
    assert "Eventos comprobados · 4" in capsys.readouterr().out
