import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from mac_maestro.local_policy import (
    LocalPolicy,
    PolicyError,
    propose_policy,
    read_policy,
    recipe_id,
)
from mac_maestro.local_workflow import Recipe, example_catalog


def _write(path: Path, recipe: Recipe, **changes: object) -> LocalPolicy:
    record = json.loads(propose_policy(recipe))
    path.write_text(json.dumps({**record, **changes}), encoding="utf-8")
    path.chmod(0o600)
    return read_policy(path)


def test_proposal_omits_ui_text_and_binds_validated_defaults(tmp_path: Path) -> None:
    flow = example_catalog().workflows[0]
    draft = propose_policy(flow)
    assert flow.label not in draft and flow.steps[0].button not in draft
    path = tmp_path / "policy.json"
    frozen = _write(path, flow)
    assert not frozen.require_vision and not frozen.allow_voice and not frozen.allow_model
    assert frozen.recipe_sha256 == recipe_id(flow)
    minimal = Recipe.model_validate_json(flow.model_dump_json(exclude_defaults=True))
    frozen.authorize(minimal, voice=False, model=False)
    path.write_bytes(b"{}")
    with pytest.raises(PolicyError):
        read_policy(path)
    frozen.authorize(flow, voice=False, model=False)


def test_policy_binds_app_label_sequence_and_every_step_field(tmp_path: Path) -> None:
    flow = example_catalog().workflows[1]
    policy = _write(tmp_path / "policy.json", flow)
    first, last = flow.steps
    edits: list[dict[str, object]] = [
        {"button": "different"},
        {"observe": "different"},
        {"before": "19"},
        {"after": "24"},
        {"timeout_ms": 4200},
        {"vision_text": "Increment"},
        {"role": "AXCheckBox", "observe": first.button},
    ]
    altered = [
        flow.model_copy(update={"steps": (first.model_copy(update=edit), last)}) for edit in edits
    ]
    altered.extend(
        [
            flow.model_copy(update={"bundle_id": "other.app"}),
            flow.model_copy(update={"steps": (last, first)}),
            flow.model_copy(update={"steps": (first,)}),
            flow.model_copy(update={"label": flow.label.upper()}),
        ]
    )
    for candidate in altered:
        assert recipe_id(flow) != recipe_id(candidate)
        with pytest.raises(PolicyError) as err:
            policy.authorize(candidate, voice=False, model=False)
        assert err.value.code == "policy_denied" and not err.value.may_have_modified
        assert flow.label not in str(err.value)
    other_app = _write(tmp_path / "policy.json", flow, bundle_id="other.app")
    with pytest.raises(PolicyError):
        other_app.authorize(flow, voice=False, model=False)


def test_permissions_for_voice_and_model_are_independent(tmp_path: Path) -> None:
    flow = example_catalog().workflows[0]
    for voice, model in ((False, False), (True, False), (False, True), (True, True)):
        policy = _write(tmp_path / "policy.json", flow, allow_voice=voice, allow_model=model)
        policy.authorize(flow, voice=voice, model=model)
        policy.authorize(flow, voice=False, model=False)
        if not voice:
            with pytest.raises(PolicyError):
                policy.authorize(flow, voice=True, model=model)
        if not model:
            with pytest.raises(PolicyError):
                policy.authorize(flow, voice=voice, model=True)


def test_vision_requirement_covers_every_step(tmp_path: Path) -> None:
    base = example_catalog().workflows[1]
    steps = tuple(step.model_copy(update={"vision_text": "Increment"}) for step in base.steps)
    visual = base.model_copy(update={"steps": steps})
    mixed = base.model_copy(update={"steps": (steps[0], base.steps[1])})
    path = tmp_path / "policy.json"
    policy = _write(path, visual)
    assert policy.require_vision
    policy.authorize(visual, voice=False, model=False)
    for recipe in (base, mixed):
        strict = _write(path, recipe, require_vision=True)
        with pytest.raises(PolicyError):
            strict.authorize(recipe, voice=False, model=False)
    mixed_policy = _write(path, mixed)
    mixed_policy.authorize(mixed, voice=False, model=False)
    with pytest.raises(PolicyError):
        mixed_policy.authorize(base, voice=False, model=False)


def test_invalid_fields_and_ambiguous_documents_are_rejected_without_leaks(tmp_path: Path) -> None:
    flow = example_catalog().workflows[0]
    path = tmp_path / "private-synthetic"
    bad_fields: list[dict[str, object]] = [
        {"version": True},
        {"version": 2},
        {"bundle_id": "*"},
        {"recipe_sha256": "0" * 63},
        {"recipe_sha256": "G" * 64},
        {"allow_model": "false"},
        {"allow_voice": 1},
        {"require_vision": None},
        {"unknown": "private-synthetic"},
    ]
    for edit in bad_fields:
        with pytest.raises(PolicyError) as err:
            _write(path, flow, **edit)
        assert err.value.__context__ is None and err.value.code == "policy_invalid"
    draft = propose_policy(flow)
    raw = draft.encode()
    for doc in (
        b"",
        b"{}",
        b"[]",
        b"\xff",
        b"[" * 1500 + b"]" * 1500,
        raw.ljust(4097),
        b'{"allow_voice": true,' + raw[1:],
        raw + b"{}",
    ):
        path.write_bytes(doc)
        with pytest.raises(PolicyError):
            read_policy(path)
    path.write_bytes(raw.ljust(4096))
    read_policy(path).authorize(flow, voice=False, model=False)


def test_policy_must_be_an_owned_regular_file_with_restricted_writes(tmp_path: Path) -> None:
    path = tmp_path / "private-synthetic"
    with pytest.raises(PolicyError) as err:
        read_policy(path)
    assert "private-synthetic" not in str(err.value) and err.value.__context__ is None
    _write(path, example_catalog().workflows[0])
    with patch("os.geteuid", return_value=os.geteuid() + 1), pytest.raises(PolicyError):
        read_policy(path)
    symlink = tmp_path / "link"
    symlink.symlink_to(path)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    for invalid in (tmp_path, symlink, fifo):
        with pytest.raises(PolicyError):
            read_policy(invalid)
    for mode in (0o620, 0o602):
        path.chmod(mode)
        with pytest.raises(PolicyError):
            read_policy(path)
