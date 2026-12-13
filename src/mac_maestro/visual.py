from __future__ import annotations

import asyncio
import base64
import json
import math
import os
import shutil
import signal
import stat
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from hashlib import sha256
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from .errors import MacMaestroError
from .verification import ClickVerification

ClickMethod = Literal["accessibility", "foreground"]
Bounds = tuple[float, float, float, float]
_SNAPSHOT_LIFETIME = 60
_MAX_SNAPSHOTS = 16


@dataclass(frozen=True, slots=True)
class Window:
    window_id: int
    pid: int
    bounds: Bounds
    layer: int
    title: str | None = field(default=None, compare=False)
    on_screen: bool = True

    def describe(self) -> dict[str, Any]:
        return {
            "window_id": self.window_id,
            "title": self.title,
            "on_screen": self.on_screen,
            "bounds": dict(zip(("x", "y", "width", "height"), self.bounds, strict=True)),
        }

    def contains(self, point: tuple[float, float]) -> bool:
        x, y, width, height = self.bounds
        return x <= point[0] < x + width and y <= point[1] < y + height


@dataclass(frozen=True, slots=True)
class Frame:
    width: int
    height: int
    png: bytes
    text: list[dict[str, Any]]
    ocr_available: bool = True
    timings_ms: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Snapshot:
    bundle_id: str
    window: Window
    digest: bytes
    expires_at: float


def _window_rows(option: int) -> list[Any]:
    import Quartz as cg

    rows = cg.CGWindowListCopyWindowInfo(
        option | cg.kCGWindowListExcludeDesktopElements,
        cg.kCGNullWindowID,
    )
    if rows is None:
        raise MacMaestroError(
            "Cannot inspect windows in this macOS session.", code="visual_unavailable"
        )
    return list(rows)


def _onscreen_windows() -> tuple[Window, ...]:
    import Quartz as cg

    return _windows_from(_window_rows(cg.kCGWindowListOptionOnScreenOnly), on_screen=True)


def _offscreen_windows() -> tuple[Window, ...]:
    """Windows on other Spaces, minimized windows and windows of hidden apps."""
    import Quartz as cg

    rows = [
        row
        for row in _window_rows(cg.kCGWindowListOptionAll)
        if not row.get(cg.kCGWindowIsOnscreen, False)
    ]
    return _windows_from(rows, on_screen=False)


def _windows_from(rows: list[Any], *, on_screen: bool) -> tuple[Window, ...]:
    import Quartz as cg

    windows = []
    for row in rows:
        if row[cg.kCGWindowAlpha] <= 0:
            continue
        rectangle = row[cg.kCGWindowBounds]
        x = float(rectangle["X"])
        y = float(rectangle["Y"])
        width = float(rectangle["Width"])
        height = float(rectangle["Height"])
        if width <= 0 or height <= 0:
            continue
        title = row.get(cg.kCGWindowName)
        windows.append(
            Window(
                int(row[cg.kCGWindowNumber]),
                int(row[cg.kCGWindowOwnerPID]),
                (x, y, width, height),
                int(row[cg.kCGWindowLayer]),
                str(title) if title is not None else None,
                on_screen,
            )
        )
    return tuple(windows)


def _owner_pid(bundle_id: str) -> int:
    from .backends.ax import AXBackend

    return AXBackend._pid_for_bundle_id(bundle_id)


def _point_is_onscreen(point: tuple[float, float]) -> bool:
    import Quartz as cg

    status, _, count = cg.CGGetDisplaysWithPoint(point, 1, None, None)
    return bool(status == cg.kCGErrorSuccess and count > 0)


def _same_bounds(reference: Bounds, candidate: Bounds) -> bool:
    return all(
        math.isclose(left, right, rel_tol=0, abs_tol=1)
        for left, right in zip(reference, candidate, strict=True)
    )


class _SwiftCapture:
    @staticmethod
    async def _run(*arguments: str, timeout: float) -> tuple[int, bytes]:
        process = await asyncio.create_subprocess_exec(
            *arguments,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout)
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
        assert process.returncode is not None
        return process.returncode, stdout

    async def _prepare(self) -> Path:
        if sys.platform != "darwin":
            raise MacMaestroError(
                "Visual capture requires macOS 14 or later.", code="visual_unavailable"
            )
        uid = os.getuid()
        cache = Path(tempfile.gettempdir()) / f"mac-maestro-visual-{uid}"
        cache.mkdir(mode=0o700, exist_ok=True)
        metadata = cache.lstat()
        if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != uid or metadata.st_mode & 0o077:
            raise MacMaestroError(
                "The native visual helper cache is not private.", code="visual_unavailable"
            )
        source = files("mac_maestro").joinpath("fixtures/VisualCapture.swift").read_bytes()
        executable = cache / f"VisualCapture-{os.uname().machine}-{sha256(source).hexdigest()}"
        if executable.is_file() and os.access(executable, os.X_OK):
            return executable
        compiler = shutil.which("xcrun")
        if compiler is None:
            raise MacMaestroError(
                "Install Swift command-line tools to build the visual helper.",
                code="visual_unavailable",
            )
        with tempfile.TemporaryDirectory(prefix="build-", dir=cache) as directory:
            root = Path(directory)
            source_path = root / "VisualCapture.swift"
            source_path.write_bytes(source)
            candidate = root / "VisualCapture"
            status, _ = await self._run(
                compiler,
                "swiftc",
                "-parse-as-library",
                "-module-cache-path",
                str(root / "module-cache"),
                str(source_path),
                "-o",
                str(candidate),
                timeout=180,
            )
            if status:
                raise MacMaestroError(
                    "Could not compile the native visual helper.", code="visual_unavailable"
                )
            candidate.replace(executable)
        return executable

    async def capture(self, window: Window, *, recognize_text: bool = True) -> Frame:
        try:
            executable = await self._prepare()
            status, raw = await self._run(
                str(executable),
                "capture" if recognize_text else "refresh",
                str(window.window_id),
                str(window.pid),
                # Vision initialization can dominate the first capture under load.
                timeout=30 if recognize_text else 12,
            )
            payload = json.loads(raw)
            if status:
                raise MacMaestroError(payload["message"], code=payload["error_code"])
            png = base64.b64decode(payload["png_base64"], validate=True)
            if not _same_bounds(window.bounds, tuple(payload["window_bounds"])):
                raise MacMaestroError(
                    "The capture does not align with the target window.",
                    code="visual_snapshot_stale",
                )
            return Frame(
                payload["width"],
                payload["height"],
                png,
                payload["text"],
                payload["ocr_available"],
                payload.get("timings_ms", {}),
            )
        except TimeoutError as exc:
            raise MacMaestroError(
                "The visual helper exceeded its deadline.", code="visual_capture_timeout"
            ) from exc
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise MacMaestroError(
                "The native visual helper did not return a complete frame.",
                code="visual_capture_failed",
            ) from exc


class VisualService:
    def __init__(self) -> None:
        self.foreground_enabled = os.environ.get("MAC_MAESTRO_ALLOW_FOREGROUND_CLICK") == "1"
        self._capture = _SwiftCapture()
        self._snapshots: dict[str, _Snapshot] = {}
        self._lock = asyncio.Lock()

    def close(self) -> None:
        self._snapshots.clear()

    @staticmethod
    def _target_windows(bundle_id: str, window_id: int | None = None) -> tuple[Window, ...]:
        pid = _owner_pid(bundle_id)
        onscreen = tuple(
            window for window in _onscreen_windows() if window.pid == pid and window.layer == 0
        )
        if onscreen and (
            window_id is None or any(window.window_id == window_id for window in onscreen)
        ):
            return onscreen
        # Reading a window on another Space must not require switching the user's Space.
        offscreen = tuple(
            window for window in _offscreen_windows() if window.pid == pid and window.layer == 0
        )
        if window_id is not None:
            return offscreen
        # CoreGraphics and ScreenCaptureKit describe a window on another Space exactly like a
        # helper window AppKit never showed; only the title tells them apart.
        return tuple(window for window in offscreen if window.title)

    @staticmethod
    def _check_window(
        bundle_id: str,
        expected: Window,
        point: tuple[float, float] | None = None,
        *,
        require_exposed: bool = True,
    ) -> None:
        pid = _owner_pid(bundle_id)
        windows = _onscreen_windows() if expected.on_screen else _offscreen_windows()
        if pid != expected.pid or expected not in windows:
            raise MacMaestroError(
                "The window moved, resized or closed. Capture it again.",
                code="visual_snapshot_stale",
            )
        if point is None:
            return
        matching_bounds = sum(
            window.pid == pid and window.layer == 0 and _same_bounds(window.bounds, expected.bounds)
            for window in windows
        )
        # Application-scoped AX hit testing ignores other applications, but not another
        # window of the same process. Physical input still requires global visibility.
        topmost = next(
            (
                window
                for window in windows
                if (require_exposed or window.pid == pid) and window.contains(point)
            ),
            None,
        )
        if matching_bounds != 1 or topmost != expected or not _point_is_onscreen(point):
            raise MacMaestroError(
                "The point is covered, off-screen, or the target window cannot be distinguished.",
                code="visual_point_obscured",
            )

    async def snapshot(
        self, bundle_id: str, window_id: int | None = None
    ) -> tuple[dict[str, Any], bytes | None]:
        async with self._lock:
            windows = self._target_windows(bundle_id, window_id)
            if window_id is None and len(windows) > 1:
                return {
                    "status": "choose_window",
                    "windows": [window.describe() for window in windows],
                }, None
            window = next(
                (item for item in windows if window_id is None or item.window_id == window_id),
                None,
            )
            if window is None:
                raise MacMaestroError(
                    "No matching window for this application.",
                    code="visual_window_unavailable",
                )
            frame = await self._capture.capture(window)
            self._check_window(bundle_id, window)
            snapshot_id = uuid4().hex
            now = time.monotonic()
            self._snapshots = {
                key: value for key, value in self._snapshots.items() if value.expires_at >= now
            }
            if len(self._snapshots) >= _MAX_SNAPSHOTS:
                del self._snapshots[next(iter(self._snapshots))]
            self._snapshots[snapshot_id] = _Snapshot(
                bundle_id, window, sha256(frame.png).digest(), now + _SNAPSHOT_LIFETIME
            )
            return {
                "status": "captured",
                "snapshot_id": snapshot_id,
                "window": window.describe(),
                "width": frame.width,
                "height": frame.height,
                "text": frame.text,
                "ocr_available": frame.ocr_available,
                "timings_ms": frame.timings_ms,
            }, frame.png

    async def click(
        self,
        snapshot_id: str,
        x: float,
        y: float,
        method: ClickMethod = "accessibility",
        *,
        guard_mutation: Callable[[], None],
        verification: ClickVerification | None = None,
    ) -> dict[str, Any]:
        from .backends.ax import AXBackend

        if method not in {"accessibility", "foreground"} or not (0 <= x < 1 and 0 <= y < 1):
            raise MacMaestroError("Invalid window-relative point.", code="invalid_arguments")
        if method == "foreground" and not self.foreground_enabled:
            raise MacMaestroError(
                "Foreground visual clicks require MAC_MAESTRO_ALLOW_FOREGROUND_CLICK=1.",
                code="unsupported_in_background",
            )
        async with self._lock:
            guard_mutation()
            snapshot = self._snapshots.get(snapshot_id)
            if snapshot is None or time.monotonic() >= snapshot.expires_at:
                self._snapshots.pop(snapshot_id, None)
                raise MacMaestroError(
                    "This visual snapshot expired or was used. Capture the window again.",
                    code="visual_snapshot_stale",
                )
            window = snapshot.window
            if not window.on_screen:
                # Hit-testing a point of a window that is not on screen would reach whatever the
                # user sees at those coordinates instead.
                raise MacMaestroError(
                    "This window is on another Space, minimized or hidden. Bring it to the "
                    "current Space and capture it again before a visual click.",
                    code="visual_point_obscured",
                )
            origin_x, origin_y, width, height = window.bounds
            point = (origin_x + x * width, origin_y + y * height)
            self._check_window(
                snapshot.bundle_id, window, point, require_exposed=method == "foreground"
            )
            frame = await self._capture.capture(window, recognize_text=False)
            if sha256(frame.png).digest() != snapshot.digest:
                raise MacMaestroError(
                    "The image changed since selection. Capture the window again.",
                    code="visual_snapshot_stale",
                )

            def before_dispatch() -> None:
                guard_mutation()
                self._check_window(
                    snapshot.bundle_id, window, point, require_exposed=method == "foreground"
                )
                if time.monotonic() >= snapshot.expires_at:
                    raise MacMaestroError(
                        "This visual snapshot expired. Capture the window again.",
                        code="visual_snapshot_stale",
                    )
                del self._snapshots[snapshot_id]

            backend = AXBackend(verification=verification)
            if method == "accessibility":
                outcome = backend.press_visual_point(
                    snapshot.bundle_id,
                    window.pid,
                    point,
                    window.bounds,
                    before_dispatch=before_dispatch,
                )
            else:
                outcome = backend.click_foreground_visual_point(
                    snapshot.bundle_id,
                    window.pid,
                    point,
                    window.bounds,
                    window_id=window.window_id,
                    before_dispatch=before_dispatch,
                )
            return {
                "ok": True,
                "method": method,
                "verification_status": outcome.verification_status,
                "may_have_modified": True,
            }
