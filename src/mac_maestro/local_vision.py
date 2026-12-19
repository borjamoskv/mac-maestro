"""One local OCR observation, with no snapshot IDs, coordinate input or model calls."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from time import monotonic
from unicodedata import normalize

from . import visual
from .errors import MacMaestroError
from .visual import Bounds, Window

_MIN_CONFIDENCE = 0.90
_MAX_REGIONS = 256
_MAX_AGE = 3.0


class VisionError(MacMaestroError):
    """The visual precondition cannot be established."""

    code = "vision_unavailable"


@dataclass(frozen=True, slots=True)
class _View:
    window: Window
    root: object
    focus: tuple[int, object]
    covers: tuple[Bounds, ...]


@dataclass(frozen=True, slots=True)
class _Line:
    text: str
    confidence: float
    bounds: Bounds


def _observe(bundle_id: str, previous: _View | None = None) -> _View:
    if len(bundle_id) > 160 or not re.fullmatch(r"[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", bundle_id):
        raise VisionError("Identificador de aplicación inválido.", code="invalid_arguments")
    try:
        from ApplicationServices import AXUIElementCreateApplication
        from objc import error as ObjCError

        from .backends.ax import AXBackend
    except ImportError:
        raise VisionError("La lectura visual necesita macOS y PyObjC.") from None

    try:
        ax = AXBackend()
        ax.ensure_accessibility_permissions()
        pid = visual._owner_pid(bundle_id)
        front = ax._focus_state()
        windows = visual._onscreen_windows()
        matches = [w for w in windows if w.pid == pid and w.layer == 0 and w.on_screen]
        if len(matches) != 1:
            raise VisionError("Se necesita una sola ventana visible.", code="vision_window")
        window = matches[0]
        app = AXUIElementCreateApplication(pid)
        ax._set_timeout(app)
        root = ax._best_root_element(app)
        ax._require_visual_window_bounds(root, pid, window.bounds)
        if front[0] == pid and not ax._same_focus(front, (pid, root)):
            raise VisionError("La ventana activa no coincide.", code="vision_window")
        if previous is not None and (
            window != previous.window
            or window.title != previous.window.title
            or not ax._same_focus(front, previous.focus)
            or not ax._same_focus((pid, root), (pid, previous.root))
        ):
            raise VisionError("La ventana o el foco ha cambiado.", code="vision_stale")
        # ScreenCaptureKit can see behind other windows. Quartz lists them front to back.
        covers = tuple(w.bounds for w in windows[: windows.index(window)])
        return _View(window, root, front, covers)
    except VisionError:
        raise
    except (MacMaestroError, ObjCError, OSError, TypeError, ValueError, KeyError):
        raise VisionError("No se pudo validar la ventana y el foco.") from None


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        raise VisionError("Datos visuales inválidos.")
    return float(value)


def _line(item: dict[str, object], window: Window) -> _Line:
    if not isinstance(item, dict):
        raise VisionError("Región de texto inválida.")
    text = item.get("text")
    if not isinstance(text, str) or not 1 <= len(text) <= 512 or not text.isprintable():
        raise VisionError("Texto OCR inválido.")
    confidence = _number(item.get("confidence"))
    x, y, w, h = (_number(item.get(k)) for k in ("x", "y", "width", "height"))
    if w <= 0 or h <= 0 or x + w > 1 or y + h > 1:
        raise VisionError("El texto queda fuera de la ventana.")
    left, top, width, height = window.bounds
    rect = (left + x * width, top + y * height, w * width, h * height)
    return _Line(normalize("NFC", text), confidence, rect)


def _exposed(rect: Bounds, covers: tuple[Bounds, ...]) -> bool:
    x, y, w, h = rect
    if not all(map(math.isfinite, rect)) or w <= 0 or h <= 0:
        return False
    if any(x < a + c and a < x + w and y < b + d and b < y + h for a, b, c, d in covers):
        return False
    return all(
        visual._point_is_onscreen(point)
        for point in ((x, y), (x + w, y), (x, y + h), (x + w, y + h), (x + w / 2, y + h / 2))
    )


async def _capture(window: Window, *, ocr: bool) -> tuple[bytes, tuple[_Line, ...]]:
    try:
        frame = await visual._SwiftCapture().capture(window, recognize_text=ocr)
    except MacMaestroError as exc:
        code = exc.code
    else:
        try:
            if (
                not isinstance(frame.png, bytes)
                or not frame.png
                or not all(type(n) is int and 1 <= n <= 1600 for n in (frame.width, frame.height))
            ):
                raise VisionError("Captura inválida.")
            digest = sha256(frame.png).digest()
            if not ocr:
                return digest, ()
            if frame.ocr_available is not True:
                raise VisionError("Apple Vision no pudo leer la ventana.")
            if not isinstance(frame.text, list) or not 0 < len(frame.text) <= _MAX_REGIONS:
                raise VisionError("No hay texto o se excedió el límite.", code="vision_regions")
            return digest, tuple(_line(item, window) for item in frame.text)
        finally:
            del frame
    # Leave the helper's exception context before reporting a failure to the CLI.
    raise VisionError("Captura de ventana no disponible.", code=code)


async def read_window(bundle_id: str) -> tuple[str, ...]:
    before = _observe(bundle_id)
    _, lines = await _capture(before.window, ocr=True)
    after = _observe(bundle_id, before)
    visible: list[str] = []
    for line in lines:
        if (
            line.confidence >= _MIN_CONFIDENCE
            and len(line.text) <= 128
            and line.text.strip()
            and _exposed(line.bounds, before.covers + after.covers)
        ):
            visible.append(line.text)
            if len(visible) == 12:
                break
    if not visible:
        raise VisionError("No hay líneas visibles de confianza suficiente.", code="vision_text")
    return tuple(visible)


async def bind_visible(bundle_id: str, expected: str) -> Callable[[], None]:
    """Bind one AX dispatch to a fresh, unique and exposed OCR line."""
    if not 1 <= len(expected) <= 128 or not expected.isprintable() or expected != expected.strip():
        raise VisionError("Texto esperado inválido.", code="invalid_arguments")
    before = _observe(bundle_id)
    digest, lines = await _capture(before.window, ocr=True)
    target = normalize("NFC", expected)
    # Even a low-confidence second instance prevents a claim of uniqueness.
    matches = [line for line in lines if line.text == target]
    if len(matches) != 1 or matches[0].confidence < _MIN_CONFIDENCE:
        raise VisionError("El texto esperado no es inequívoco.", code="vision_text")
    rect = matches[0].bounds
    del lines, matches
    view = _observe(bundle_id, before)
    if not _exposed(rect, before.covers + view.covers):
        raise VisionError("Texto oculto o fuera de pantalla.", code="vision_obscured")
    # OCR may take seconds. Require an identical second frame without re-running Vision.
    expires = monotonic() + _MAX_AGE
    fresh, _ = await _capture(view.window, ocr=False)
    if fresh != digest:
        raise VisionError("La imagen ha cambiado.", code="vision_stale")
    used = False

    def before_press() -> None:
        nonlocal used
        if used or monotonic() >= expires:
            raise VisionError("Comprobación usada o caducada.", code="vision_stale")
        used = True
        latest = _observe(bundle_id, view)
        if not _exposed(rect, latest.covers) or monotonic() >= expires:
            raise VisionError("La línea ha dejado de estar disponible.", code="vision_stale")

    return before_press


async def verify_visible(bundle_id: str, expected: str) -> None:
    check = await bind_visible(bundle_id, expected)
    check()
