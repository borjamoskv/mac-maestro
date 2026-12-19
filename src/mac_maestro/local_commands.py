"""Choose a saved recipe locally. The model never receives or controls the AX session."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable, Sequence
from contextlib import closing, nullcontext
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from . import local_offline, local_panel, local_vision, local_voice
from .backends.mock import MockBackend
from .backends.protocol import BackendProtocol
from .errors import MacMaestroError
from .local_choice import ChoiceError, choose_local, validate_model
from .local_memory import CortexError, CortexMemory
from .local_policy import LocalPolicy, PolicyError, propose_policy, read_policy, recipe_id
from .local_workflow import (
    Catalog,
    Receipt,
    Recipe,
    canonical,
    example_catalog,
    read_catalog,
    run_recipe,
    switch_catalog,
)
from .models import AXNodeSnapshot, ElementMatch
from .native_fixture import NativeFixture
from .verification import ClickVerification


class _Counter(MockBackend):
    requires_exact_selectors = True

    def __init__(self) -> None:
        super().__init__(AXNodeSnapshot(element_id="button", role="AXButton", title="Increment"))
        self.count = 0

    def bind(self, check: ClickVerification) -> BackendProtocol:
        self.check = check
        return self

    def click(self, match: ElementMatch) -> None:
        self.check.bind(lambda: str(self.count))
        super().click(match)
        self.count += 1


def select_recipe(catalog: Catalog, intent: str, *, model: Path | None) -> Recipe | None:
    for recipe in catalog.workflows:
        if canonical(recipe.label) == canonical(intent):
            return recipe
    if model is None:
        return None
    index = choose_local(intent, catalog.labels, model=model)
    return None if index is None else catalog.workflows[index]


def _approve(summary: str) -> bool:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return False
    print(summary)
    return input("Escribe PULSAR para aprobar este paso, o Intro para cancelar  ") == "PULSAR"


async def _native(
    recipe: Recipe,
    fixture: bool,
    approve: Callable[[str], bool],
    *,
    record: Callable[[int, str], None] | None = None,
) -> Receipt:
    from .backends.ax import AXBackend

    def backend(check: ClickVerification) -> BackendProtocol:
        return AXBackend(verification=check)

    if not fixture:
        return await run_recipe(recipe, make_backend=backend, approve=approve, record=record)
    with TemporaryDirectory(prefix="maestro-counter-") as directory:
        panel = NativeFixture(Path(directory), uuid4().hex)
        try:
            await panel.prepare()
            await panel.launch(prefer_clear_space=any(step.vision_text for step in recipe.steps))
            target = recipe.model_copy(update={"bundle_id": panel.bundle_id})
            return await run_recipe(target, make_backend=backend, approve=approve, record=record)
        finally:
            await panel.cleanup()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mac-maestro-local",
        description="Control local con verificación por paso.",
        allow_abbrev=False,
    )
    kind = parser.add_mutually_exclusive_group(required=True)
    kind.add_argument("--demo", action="store_true", help="Contador simulado en memoria")
    kind.add_argument("--fixture", action="store_true", help="Panel nativo privado de prueba")
    kind.add_argument("--catalog", type=Path, help="Archivo JSON local de flujos")
    kind.add_argument("--switches", metavar="BUNDLE_ID", help="Casillas AX locales, sin modelo")
    kind.add_argument("--vision", metavar="BUNDLE_ID", help="Leer OCR solo en el panel local")
    kind.add_argument("--example", action="store_true", help="Imprimir catálogo de ejemplo")
    kind.add_argument("--verify-memory", type=Path, help="Verificar una base CORTEX existente")
    kind.add_argument("--doctor", action="store_true", help="Comprobar aislamiento e instalación")
    parser.add_argument("--with-vision", action="store_true", help="Exigir OCR en cada paso")
    parser.add_argument("--memory", type=Path, help="Base privada de recibos CORTEX-PERSIST")
    parser.add_argument("--policy", type=Path, help="Autorización local de un flujo exacto")
    parser.add_argument("--propose-policy", action="store_true", help="Mostrar propuesta JSON")
    parser.add_argument("--model", type=Path, help="Directorio local absoluto Qwen3 para MLX")
    parser.add_argument("--whisper", type=Path, help="Fichero local de pesos GGML de Whisper")
    parser.add_argument("--language", default="es", help="Idioma de Whisper, por defecto es")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--listen", type=int, help="Una toma de micrófono de 1 a 30 segundos")
    source.add_argument("--audio", type=Path, help="Orden en WAV PCM16 mono a 16 kHz")
    source.add_argument("--choose", help="Alias exacto, sin consultar al modelo")
    parser.add_argument("--panel", action="store_true", help="Diálogo nativo de macOS")
    parser.add_argument("--execute", action="store_true", help="Pedir aprobación en cada paso")
    return parser


def _validate(args: argparse.Namespace) -> LocalPolicy | None:
    voice = args.audio is not None or args.listen is not None
    if voice != (args.whisper is not None) or (
        args.listen is not None and not 1 <= args.listen <= 30
    ):
        raise local_voice.VoiceError("Invalid voice configuration.")
    if args.choose is not None and (args.panel or args.model is not None):
        raise ValueError
    if args.switches is not None and (not args.switches or args.model is not None):
        raise ValueError
    if args.demo and (args.with_vision or args.execute):
        raise ValueError
    if (args.example or args.doctor or args.verify_memory or args.vision is not None) and any(
        (
            voice,
            args.execute,
            args.with_vision,
            args.model,
            args.choose is not None,
            args.memory,
            args.policy,
            args.propose_policy,
        )
    ):
        raise ValueError
    live = args.catalog is not None or args.switches is not None
    if args.propose_policy and (
        not live
        or args.execute
        or args.policy
        or voice
        or args.model
        or args.memory
        or args.choose is None
    ):
        raise PolicyError("A proposal requires an explicit alias and no execution.")
    if live and args.execute and not args.policy:
        raise PolicyError("A reviewed local policy is required.")
    policy = read_policy(args.policy) if args.policy else None
    if policy is not None and (
        (voice and not policy.allow_voice)
        or (args.model is not None and not policy.allow_model)
        or (args.switches is not None and policy.bundle_id != args.switches)
    ):
        raise PolicyError("Input denied.")
    if args.execute and not args.panel and not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ValueError
    return policy


def _intent(args: argparse.Namespace, catalog: Catalog) -> str | None:
    if args.whisper:
        if args.listen:
            notice = f"Una toma local de {args.listen} s. Habla cuando se active el micrófono."
            if args.panel:
                if not local_panel.approve_recording(notice):
                    return None
            else:
                print(notice, file=sys.stderr, flush=True)
        phrase = local_voice.transcribe(
            model=args.whisper,
            audio=args.audio,
            seconds=args.listen or 0,
            language=args.language,
        )
        if phrase.endswith(".") and canonical(phrase) not in set(map(canonical, catalog.labels)):
            return phrase[:-1].strip()
        return phrase
    if args.choose is not None:
        return str(args.choose)
    if args.panel:
        return local_panel.ask_intent(catalog.labels, use_model=args.model is not None)
    if args.demo and args.model is None:
        return catalog.labels[1]
    print("Flujos disponibles")
    for label in catalog.labels:
        print(f"  · {label}")
    return input("Petición local  " if args.model else "Alias exacto  ")


def _require_vision(recipe: Recipe) -> Recipe:
    steps = tuple(
        step if step.vision_text else step.model_copy(update={"vision_text": step.button})
        for step in recipe.steps
    )
    return recipe.model_copy(update={"steps": steps})


def _run(
    args: argparse.Namespace,
    selected: Recipe,
    memory: CortexMemory | None,
) -> int:
    display = local_panel.show_result if args.panel else print
    run_id = uuid4().hex
    digest = recipe_id(selected)
    if args.demo or args.fixture:
        domain = b"mac-maestro.demo.v1" if args.demo else b"mac-maestro.fixture.v1"
        digest = sha256(domain + b"\0" + digest.encode("ascii")).hexdigest()

    def record(number: int, state: str) -> None:
        if memory is not None:
            memory.append(run_id=run_id, recipe_id=digest, step=number, event=state)

    if args.demo:
        receipt = asyncio.run(
            run_recipe(
                selected, make_backend=_Counter().bind, approve=lambda _: True, record=record
            )
        )
        display(f"Simulación en memoria · {selected.label}\n{receipt.summary()}")
    elif not args.execute:
        plan = "\n\n".join(selected.describe(i) for i in range(len(selected.steps)))
        if memory is not None:
            states = memory.recent(digest)
            plan += "\n\nCORTEX · recientes   " + (" · ".join(states) or "sin registros")
        display(f"Vista previa · sin acciones\n\n{plan}")
        return 0
    else:

        def approve(summary: str) -> bool:
            accepted = local_panel.approve_step(summary) if args.panel else _approve(summary)
            if accepted and args.policy:
                read_policy(args.policy).authorize(
                    selected, voice=args.whisper is not None, model=args.model is not None
                )
            return accepted

        receipt = asyncio.run(_native(selected, args.fixture, approve, record=record))
        display(receipt.summary())
    return 0 if receipt.status == "verified" else 1


def _session(args: argparse.Namespace, boundary: str) -> int:
    policy = _validate(args)
    if args.doctor:
        print("Red bloqueada · " + boundary)
        for label, module in (
            ("Apple Vision / AX", "ApplicationServices"),
            ("Whisper", "_pywhispercpp"),
            ("Micrófono", "sounddevice"),
            ("MLX", "mlx_lm"),
            ("CORTEX", "babylon60"),
        ):
            print(f"{label} · " + ("detectado" if find_spec(module) else "no detectado"))
        return 0
    if args.example:
        print(example_catalog().model_dump_json(indent=2, exclude_none=True))
        return 0
    if args.verify_memory:
        with closing(CortexMemory(args.verify_memory, create=False)) as existing:
            print(f"Eventos comprobados · {existing.verify()}")
        return 0
    if args.vision is not None:
        local_panel.show_result("\n".join(asyncio.run(local_vision.read_window(args.vision))))
        return 0
    if args.switches is not None:
        from .backends.ax import AXBackend

        catalog = switch_catalog(args.switches, AXBackend().snapshot(args.switches))
    else:
        catalog = read_catalog(args.catalog) if args.catalog else example_catalog()
    if args.model:
        validate_model(args.model)
    if args.whisper:
        local_voice.validate_voice(
            model=args.whisper, audio=args.audio, seconds=args.listen or 0, language=args.language
        )
    with closing(CortexMemory(args.memory)) if args.memory else nullcontext(None) as ledger:
        intent = _intent(args, catalog)
        if not intent:
            return 1
        selected = select_recipe(catalog, intent, model=args.model)
        if selected is None:
            if not args.propose_policy:
                display = local_panel.show_result if args.panel else print
                display("Ningún flujo elegido. No se ha pulsado nada.")
            return 1
        if args.with_vision:
            selected = _require_vision(selected)
        if args.propose_policy:
            print(propose_policy(selected))
            return 0
        if policy:
            policy.authorize(selected, voice=args.whisper is not None, model=args.model is not None)
        return _run(args, selected, ledger)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _session(args, local_offline.install())
    except local_offline.OfflineError:
        message = "Aislamiento de red no disponible o acceso bloqueado. Ejecución detenida."
    except local_voice.VoiceError:
        message = "Revisa Whisper, el audio local y el permiso del micrófono."
    except CortexError:
        message = "CORTEX no disponible o sin verificar. Revisa el estado antes de repetir."
    except PolicyError as exc:
        message = f"Política local rechazada ({exc.code}). Revisa el flujo y sus permisos."
    except ChoiceError:
        message = "Selección local rechazada o no disponible. Sin proveedor alternativo."
    except (KeyboardInterrupt, EOFError):
        message = "Interrumpido. Comprueba el estado antes de repetir."
    except MacMaestroError as exc:
        message = (
            "No hay casillas AX con título único y estado binario verificable."
            if exc.code == "no_switches"
            else f"Mac Maestro detenido ({exc.code}). Revisa la aplicación antes de repetir."
        )
    except (OSError, ImportError, ValueError, RecursionError):
        message = "Comprueba las opciones, el catálogo y los permisos. Revisa el estado."
    print(message, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
