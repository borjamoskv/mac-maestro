"""A local authorization binds one reviewed recipe to one app and input modes."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from contextlib import suppress
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from .errors import MacMaestroError
from .local_workflow import Recipe
from .models import decode_trace_record

_MAX_BYTES = 4096


class PolicyError(MacMaestroError):
    code = "policy_denied"


def recipe_id(recipe: Recipe) -> str:
    """Bind all validated defaults, exact Unicode labels and the original step order."""
    canonical = json.dumps(
        recipe.model_dump(mode="json"),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _all_visual(recipe: Recipe) -> bool:
    return all(step.vision_text is not None for step in recipe.steps)


class LocalPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    version: int = Field(ge=1, le=1)
    bundle_id: str = Field(max_length=160, pattern=r"^[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+$")
    recipe_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    require_vision: bool
    allow_voice: bool
    allow_model: bool

    def authorize(self, recipe: Recipe, *, voice: bool, model: bool) -> None:
        if (
            type(voice) is not bool
            or type(model) is not bool
            or (voice and not self.allow_voice)
            or (model and not self.allow_model)
            or self.bundle_id != recipe.bundle_id
            or self.recipe_sha256 != recipe_id(recipe)
            or (self.require_vision and not _all_visual(recipe))
        ):
            raise PolicyError("Local policy denied this request.")


def propose_policy(recipe: Recipe) -> str:
    return LocalPolicy(
        version=1,
        bundle_id=recipe.bundle_id,
        recipe_sha256=recipe_id(recipe),
        require_vision=_all_visual(recipe),
        allow_voice=False,
        allow_model=False,
    ).model_dump_json(indent=2)


def _load(path: Path) -> LocalPolicy:
    # Validate the opened descriptor too, so replacing a path cannot turn it into a pipe.
    if os.name != "posix" or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
            or not 0 < info.st_size <= _MAX_BYTES
        ):
            raise ValueError
        raw = stream.read(_MAX_BYTES + 1)
        if len(raw) != info.st_size:
            raise ValueError
    return LocalPolicy.model_validate(decode_trace_record(raw.decode("utf-8")))


def read_policy(path: Path) -> LocalPolicy:
    # Neither a file path nor Pydantic's rejected values belong in the exception chain.
    with suppress(OSError, ValueError, RecursionError):
        return _load(path)
    raise PolicyError("Invalid local policy file.", code="policy_invalid")
