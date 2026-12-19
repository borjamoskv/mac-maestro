import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from mac_maestro import local_commands as cmd
from mac_maestro.backends.mock import MockBackend
from mac_maestro.errors import MacMaestroError
from mac_maestro.local_workflow import (
    Catalog,
    Recipe,
    Step,
    example_catalog,
    read_catalog,
    run_recipe,
    switch_catalog,
)
from mac_maestro.models import AXNodeSnapshot

BUNDLE = "test.macmaestro.counter"


@pytest.fixture(autouse=True)
def isolated_cli(monkeypatch):
    # The real, irreversible process boundary is exercised in a dedicated subprocess.
    monkeypatch.setattr(cmd.local_offline, "install", lambda: "test boundary")


def box(title="Mute", **fields):
    config = dict(element_id="box", role="AXCheckBox", title=title, value="0", actions=["AXPress"])
    return AXNodeSnapshot(**{**config, **fields})


def test_toggle_uses_its_own_ax_value_and_skips_unusable_controls():
    root = AXNodeSnapshot(
        element_id="win",
        role="AXWindow",
        children=[
            box(),
            box("duplicate"),
            box("DUPLICATE"),
            box("Enviar"),
            box("Unknown", value="2"),
            box("Covered", visible=False),
            box("Off", enabled=False),
            box("Not a button", actions=[]),
            box("Solo", value="True"),
        ],
    )
    choices = switch_catalog(BUNDLE, root)
    assert choices.labels == ("Mute", "Solo")
    step = choices.workflows[1].steps[0]
    assert step.action().role == "AXCheckBox"
    assert step.verification().target.title == "Solo"
    assert (step.before, step.after) == ("True", "False")
    root.truncated = True
    with pytest.raises(ValueError):
        switch_catalog(BUNDLE, root)
    with pytest.raises(MacMaestroError, match="No verifiable"):
        switch_catalog(BUNDLE, box("Not set", value=None))


@pytest.mark.parametrize(
    "changes",
    [
        {"button": "Delete"},
        {"button": "Eliminar pista"},
        {"button": "Comprar"},
        {"observe": "status\nsecret"},
        {"button": "a\u202eb"},
        {"after": "0"},
        {"timeout_ms": True},
        {"timeout_ms": 10001},
        {"command": "ignored"},
        {"role": "AXCheckBox"},
        {"role": "AXTextField"},
    ],
)
def test_untrusted_or_unverifiable_recipe_cannot_reach_approval(changes):
    step = example_catalog().workflows[0].steps[0].model_dump()
    with pytest.raises(ValueError):
        Step.model_validate({**step, **changes})


def test_catalog_is_bounded_and_parsed_once(tmp_path):
    path = tmp_path / "catalog.json"
    initial = example_catalog()
    path.write_text(initial.model_dump_json())
    frozen = read_catalog(path)
    path.write_text('{"workflows":[],"workflows":[]}')
    assert frozen == initial
    with pytest.raises(ValueError, match="Duplicate"):
        read_catalog(path)
    path.write_bytes(b" " * 65537)
    with pytest.raises(ValueError, match="64 KiB"):
        read_catalog(path)
    with pytest.raises(ValueError):
        read_catalog(tmp_path)
    a, b = initial.workflows
    with pytest.raises(ValueError):
        Catalog(workflows=(a, b.model_copy(update={"label": a.label.upper()})))
    with pytest.raises(ValueError):
        Recipe(label="Batch", bundle_id=BUNDLE, steps=a.steps * 9)


def test_exact_alias_works_without_model_and_model_can_only_nominate():
    catalog = example_catalog()
    with patch.object(cmd, "choose_local") as pick:
        assert (
            cmd.select_recipe(catalog, " SUMAR UNO ", model=Path("/qwen3"))
            is (catalog.workflows[0])
        )
        assert cmd.select_recipe(catalog, "unknown", model=None) is None
        pick.assert_not_called()
        pick.return_value = None
        assert cmd.select_recipe(catalog, "otra cosa", model=Path("/qwen3")) is None
        pick.assert_called_once_with("otra cosa", catalog.labels, model=Path("/qwen3"))


def test_each_verified_step_needs_a_separate_approval():
    approve = Mock(side_effect=[True, False])
    counter = cmd._Counter()
    flow = example_catalog().workflows[1]
    result = asyncio.run(run_recipe(flow, make_backend=counter.bind, approve=approve))
    assert result.status == "cancelled" and result.completed == 1
    assert result.may_have_modified and "Revisa" in result.summary()
    assert counter.count == len(counter.executed) == 1
    assert [c.args[0] for c in approve.call_args_list] == [flow.describe(0), flow.describe(1)]
    assert BUNDLE in flow.describe(0) and "'0' → '1'" in flow.describe(0)


def test_initial_state_mismatch_cannot_click():
    counter = cmd._Counter()
    counter.count = 4
    result = asyncio.run(
        run_recipe(
            example_catalog().workflows[1], make_backend=counter.bind, approve=lambda _: True
        )
    )
    assert (result.status, result.code) == ("stopped", "precondition_failed")
    assert not result.may_have_modified and not counter.executed


def test_indeterminate_result_is_never_retried_or_advanced():
    counter = cmd._Counter()
    flow = example_catalog().workflows[1]
    bad = Step(button="Increment", observe="Fixture count", before="0", after="2", timeout_ms=2)
    uncertain = flow.model_copy(update={"steps": (bad, flow.steps[-1])})
    approve = Mock(return_value=True)
    result = asyncio.run(run_recipe(uncertain, make_backend=counter.bind, approve=approve))
    assert result.status == "stopped" and result.code == "verification_timeout"
    assert counter.count == approve.call_count == 1
    assert result.completed == 0 and result.may_have_modified


def test_unapproved_or_inexact_dispatch_cannot_act():
    flow = example_catalog().workflows[0]
    factory = Mock(return_value=MockBackend(box()))
    result = asyncio.run(run_recipe(flow, make_backend=factory, approve=lambda _: False))
    assert not result.may_have_modified
    factory.assert_not_called()
    with pytest.raises(ValueError):
        asyncio.run(run_recipe(flow, make_backend=factory, approve=lambda _: True))
    assert not factory.return_value.executed


def test_cli_exercises_simulation_and_default_preview_without_network_or_access(capsys, tmp_path):
    with patch.object(cmd, "_native") as native, patch.object(cmd, "choose_local") as pick:
        assert cmd.main(["--demo"]) == 0
        assert "verificados  2" in capsys.readouterr().out
        assert cmd.main(["--example"]) == 0
        path = tmp_path / "catalog.json"
        path.write_text(capsys.readouterr().out)
        assert cmd.main(["--catalog", str(path), "--choose", "Sumar uno"]) == 0
        out = capsys.readouterr().out
        assert "Vista previa" in out and "Increment" in out
        assert cmd.main(["--fixture", "--choose", "Nada"]) == 1
        assert cmd.main(["--switches", BUNDLE, "--model", "llm"]) == 2
        native.assert_not_called()
        pick.assert_not_called()


def test_cli_fails_closed_on_bad_catalog_or_model(capsys, tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"secret-key": "private-synthetic"}))
    assert cmd.main(["--catalog", str(path)]) == 2
    with (
        patch("builtins.input", return_value="haz la prueba"),
        patch.object(cmd, "validate_model"),
        patch.object(cmd.sys.stdin, "isatty", return_value=True),
        patch.object(cmd.sys.stdout, "isatty", return_value=True),
        patch.object(cmd, "choose_local", side_effect=cmd.ChoiceError("private-synthetic")),
        patch.object(cmd, "_native") as native,
    ):
        assert cmd.main(["--fixture", "--model", "qwen3", "--execute"]) == 2
        native.assert_not_called()
    assert "private-synthetic" not in repr(capsys.readouterr())


def test_cli_uses_explicit_panel_confirmation_for_live_actions():
    with (
        patch.object(cmd.local_panel, "ask_intent", return_value="Sumar uno"),
        patch.object(cmd.local_panel, "show_result") as result,
        patch.object(cmd, "_native", return_value=cmd.Receipt("verified", 1, True)) as native,
    ):
        assert cmd.main(["--fixture", "--panel", "--execute"]) == 0
        with patch.object(cmd.local_panel, "approve_step", return_value=True) as approve:
            assert native.call_args.args[2]("review")
            approve.assert_called_once_with("review")
        result.assert_called_once()


def test_terminal_requires_human_and_exact_word():
    with (
        patch.object(cmd.sys.stdin, "isatty", return_value=True),
        patch.object(cmd.sys.stdout, "isatty", return_value=True),
        patch("builtins.input", side_effect=["", "PULSAR"]),
    ):
        assert not cmd._approve("check")
        assert cmd._approve("check")
    with patch.object(cmd.sys.stdin, "isatty", return_value=False):
        assert not cmd._approve("check")
        assert cmd.main(["--fixture", "--execute", "--choose", "Sumar uno"]) == 2


@pytest.mark.parametrize("fixture", [True, False])
def test_native_session_scopes_each_press_to_approved_target_and_cleans_up(fixture):
    flow = example_catalog().workflows[1]
    counter = cmd._Counter()
    approval = Mock(side_effect=[True, False])
    ax = SimpleNamespace(AXBackend=lambda *, verification: counter.bind(verification))
    with (
        patch.dict("sys.modules", {"mac_maestro.backends.ax": ax}),
        patch.object(cmd, "NativeFixture", autospec=True) as create,
    ):
        panel = create.return_value
        panel.bundle_id = "test.macmaestro.fixture.123abc"
        receipt = asyncio.run(cmd._native(flow, fixture, approval))
        assert receipt.status == "cancelled" and receipt.completed == 1
        assert counter.count == 1
        expected = panel.bundle_id if fixture else BUNDLE
        assert all(expected in call.args[0] for call in approval.call_args_list)
        if fixture:
            panel.prepare.assert_awaited_once()
            panel.launch.assert_awaited_once()
            panel.cleanup.assert_awaited_once()
            assert not create.call_args.args[0].exists()
        else:
            create.assert_not_called()


def test_failed_launch_still_cleans_fixture_and_never_asks_to_click():
    approve = Mock()
    backend = Mock()
    with (
        patch.dict("sys.modules", {"mac_maestro.backends.ax": SimpleNamespace(AXBackend=backend)}),
        patch.object(cmd, "NativeFixture", autospec=True) as create,
    ):
        panel = create.return_value
        panel.launch = AsyncMock(side_effect=TimeoutError)
        with pytest.raises(TimeoutError):
            asyncio.run(cmd._native(example_catalog().workflows[1], True, approve))
        panel.cleanup.assert_awaited_once()
        approve.assert_not_called()
        backend.assert_not_called()
