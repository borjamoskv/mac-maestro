"""Model-independent, human-authorized recipes for verified AX presses."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Self
from unicodedata import normalize

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator

from .backends.protocol import BackendProtocol
from .errors import MacMaestroError
from .invariants import InvariantEngine
from .models import AXNodeSnapshot, ClickAction, decode_trace_record, walk_nodes
from .runtime import MacMaestro
from .safety import SafetyPolicy
from .verification import ClickVerification


def _visible(text: str) -> str:
    if text != text.strip() or not text.isprintable():
        raise ValueError("Labels and state values must be printable and trimmed.")
    return text


Label = Annotated[str, Field(min_length=1, max_length=128), AfterValidator(_visible)]
State = Annotated[str, Field(max_length=128), AfterValidator(_visible)]
BackendFactory = Callable[[ClickVerification], BackendProtocol]
_CAUTION = re.compile(
    r"\b(delete|erase|pay|buy|send|publish|transfer|install|authorize|allow|grant|"
    r"eliminar|borrar|pagar|comprar|enviar|publicar|transferir|instalar|autorizar|permitir)\b",
    re.IGNORECASE,
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


_INVERT = {"0": "1", "1": "0", "True": "False", "False": "True"}


class Step(_Strict):
    role: Literal["AXButton", "AXCheckBox"] = "AXButton"
    button: Label
    observe: Label
    before: State
    after: State
    vision_text: Label | None = None
    timeout_ms: int = Field(default=2000, ge=1, le=10_000)

    @model_validator(mode="after")
    def check_step(self) -> Self:
        if self.before == self.after or _CAUTION.search(normalize("NFKC", self.button)):
            raise ValueError("Expected a distinct state change on a routine control.")
        if self.role == "AXCheckBox" and (
            self.observe != self.button or _INVERT.get(self.before) != self.after
        ):
            raise ValueError("A checkbox must verify its own transition.")
        try:
            SafetyPolicy().validate(self.action())
        except MacMaestroError:
            raise ValueError("Unsafe target.") from None
        if not InvariantEngine.default().evaluate(actions=[self.action()]).ok:
            raise ValueError("Action rejected by Mac Maestro.")
        return self

    def action(self) -> ClickAction:
        return ClickAction(role=self.role, title=self.button)

    def verification(self) -> ClickVerification:
        target = (
            {"role": "AXCheckBox", "title": self.observe}
            if self.role == "AXCheckBox"
            else {"role": "AXStaticText", "description": self.observe}
        )
        return ClickVerification(
            {
                "target": target,
                "from_value": self.before,
                "to_value": self.after,
                "timeout_ms": self.timeout_ms,
            }
        )


class Recipe(_Strict):
    label: Label
    bundle_id: str = Field(max_length=160, pattern=r"^[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+$")
    steps: tuple[Step, ...] = Field(min_length=1, max_length=8, strict=False)

    def describe(self, index: int) -> str:
        step = self.steps[index]
        return (
            f"{self.label} · {index + 1}/{len(self.steps)}\n"
            f"Aplicación  {self.bundle_id}\n"
            f"Pulsar una vez  «{step.button}» ({step.role})\n"
            f"Verificar  «{step.observe}»  {step.before!r} → {step.after!r}"
            + (f"\nVision  «{step.vision_text}»" if step.vision_text else "")
        )


class Catalog(_Strict):
    workflows: tuple[Recipe, ...] = Field(min_length=1, max_length=32, strict=False)

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(recipe.label for recipe in self.workflows)

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len(set(map(canonical, self.labels))) != len(self.workflows):
            raise ValueError("Duplicate workflow names.")
        return self


def canonical(label: str) -> str:
    return normalize("NFKC", label).strip().casefold()


def read_catalog(path: Path) -> Catalog:
    if not path.is_file():
        raise ValueError("Expected a local catalog file.")
    with path.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Catalog exceeds 64 KiB.")
    return Catalog.model_validate(decode_trace_record(raw.decode("utf-8")))


def switch_catalog(bundle_id: str, root: AXNodeSnapshot) -> Catalog:
    nodes = walk_nodes(root)
    if any(n.truncated for n in nodes):
        raise ValueError("Incomplete AX tree.")
    boxes = [n for n in nodes if n.visible and n.role == "AXCheckBox" and n.title]
    counts = Counter(canonical(n.title or "") for n in boxes)
    recipes: list[Recipe] = []
    for node in boxes:
        label = node.title
        if not label or counts[canonical(label)] != 1 or not node.enabled:
            continue
        if "AXPress" not in node.actions or node.value not in _INVERT or node.value is None:
            continue
        try:
            step = Step(
                role="AXCheckBox",
                button=label,
                observe=label,
                before=node.value,
                after=_INVERT[node.value],
            )
            recipes.append(Recipe(label=label, bundle_id=bundle_id, steps=(step,)))
        except ValidationError:
            continue
    if not recipes:
        raise MacMaestroError("No verifiable switches.", code="no_switches")
    return Catalog(workflows=tuple(recipes))


def example_catalog(bundle_id: str = "test.macmaestro.counter") -> Catalog:
    steps = tuple(
        Step(button="Increment", observe="Fixture count", before=str(i), after=str(i + 1))
        for i in range(2)
    )
    return Catalog(
        workflows=(
            Recipe(label="Sumar uno", bundle_id=bundle_id, steps=steps[:1]),
            Recipe(label="Sumar dos", bundle_id=bundle_id, steps=steps),
        )
    )


@dataclass(frozen=True)
class Receipt:
    status: Literal["verified", "stopped", "cancelled"]
    completed: int
    may_have_modified: bool
    code: str | None = None

    def summary(self) -> str:
        if self.status == "verified":
            return f"Pasos verificados  {self.completed}"
        reason = "Cancelado" if self.status == "cancelled" else f"Detenido ({self.code})"
        warning = " Revisa el estado antes de repetir." if self.may_have_modified else ""
        return f"{reason}. Pasos verificados  {self.completed}.{warning}"


async def run_recipe(
    recipe: Recipe,
    *,
    make_backend: BackendFactory,
    approve: Callable[[str], bool],
    record: Callable[[int, str], None] | None = None,
) -> Receipt:
    """Stop at the first uncertain result. An approval is valid for one press only."""

    def emit(number: int, state: str) -> None:
        if record is not None:
            record(number, state)

    for index, step in enumerate(recipe.steps):
        if approve(recipe.describe(index)) is not True:
            emit(index + 1, "cancelled")
            return Receipt("cancelled", index, index > 0)
        emit(index + 1, "approved")
        check = step.verification()
        if step.vision_text is not None:
            from .local_vision import bind_visible

            try:
                check.before_press = await bind_visible(recipe.bundle_id, step.vision_text)
            except MacMaestroError as exc:
                emit(index + 1, "stopped")
                return Receipt("stopped", index, index > 0, exc.code)
        maestro = MacMaestro(recipe.bundle_id, make_backend(check), min_confidence=0.85)
        if getattr(maestro.backend, "requires_exact_selectors", False) is not True:
            raise ValueError("An exact AX backend is required.")
        if step.vision_text and getattr(maestro.backend, "checks_vision", False) is not True:
            emit(index + 1, "stopped")
            return Receipt("stopped", index, index > 0, "vision_unavailable")
        trace = maestro.run([step.action()])
        payload = {
            "ok": trace.ok,
            "verification_status": trace.verification_status,
            "may_have_modified": trace.may_have_modified,
            "error_code": trace.error_code,
        }
        await check.finish(payload)
        if not payload["ok"] or payload["verification_status"] != "verified":
            emit(index + 1, "stopped")
            return Receipt(
                "stopped",
                index,
                index > 0 or bool(payload["may_have_modified"]),
                str(payload["error_code"] or "unverified"),
            )
        emit(index + 1, "verified")
    return Receipt("verified", len(recipe.steps), True)
