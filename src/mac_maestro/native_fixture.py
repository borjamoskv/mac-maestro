"""The only application the background self-test may launch or close."""

import asyncio
import contextlib
import os
import plistlib
import shutil
import signal
from importlib.resources import files
from pathlib import Path
from typing import Protocol

from .errors import MacMaestroError
from .visual import Bounds, _onscreen_windows


class FixtureApplication(Protocol):
    def isTerminated(self) -> bool: ...
    def terminate(self) -> bool: ...


def _free_frame_origin(
    screen: Bounds, size: tuple[float, float], occupied: list[Bounds]
) -> tuple[float, float] | None:
    left, top, width, height = screen
    panel_width, panel_height = size
    # A fitting rectangle can slide left and up until it meets a window or screen edge.
    xs = sorted({left, *(x + w for x, _, w, _ in occupied)})
    ys = sorted({top, *(y + h for _, y, _, h in occupied)})
    for y in ys:
        if not top <= y <= top + height - panel_height:
            continue
        for x in xs:
            if left <= x <= left + width - panel_width and not any(
                x < ox + ow and ox < x + panel_width and y < oy + oh and oy < y + panel_height
                for ox, oy, ow, oh in occupied
            ):
                return x, y
    return None


def _visual_position_args() -> tuple[str, ...]:
    import AppKit as ak
    import Quartz as cg

    occupied = [window.bounds for window in _onscreen_windows() if window.layer >= 0]
    primary_top = cg.CGDisplayBounds(cg.CGMainDisplayID()).size.height
    frame = ak.NSPanel.frameRectForContentRect_styleMask_(
        ak.NSMakeRect(0, 0, 320, 160),
        ak.NSWindowStyleMaskTitled | ak.NSWindowStyleMaskNonactivatingPanel,
    )
    for screen in ak.NSScreen.screens():
        visible = screen.visibleFrame()
        top = primary_top - visible.origin.y - visible.size.height
        bounds = (visible.origin.x, top, visible.size.width, visible.size.height)
        origin = _free_frame_origin(bounds, (frame.size.width, frame.size.height), occupied)
        if origin is not None:
            # setFrameTopLeftPoint uses AppKit's upward Y axis; CoreGraphics uses downward Y.
            return str(origin[0]), str(primary_top - origin[1])
    return ()


class NativeFixture:
    def __init__(self, directory: Path, run_id: str) -> None:
        self.directory = directory
        self.bundle_id = f"test.macmaestro.fixture.{run_id}"
        self.app = directory / "Fixture.app"
        self.executable = self.app / "Contents" / "MacOS" / "Fixture"
        self.ready = directory / "ready"
        self.pid: int | None = None
        self.launch_attempted = False

    async def _command(self, *args: str, timeout: float, log_name: str) -> None:
        with (self.directory / log_name).open("wb") as log:
            process = await asyncio.create_subprocess_exec(
                *args, stdout=log, stderr=log, start_new_session=True
            )
            try:
                await asyncio.wait_for(process.wait(), timeout)
            finally:
                if process.returncode is None:
                    # Kill only the new process group created for this helper command.
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    await process.wait()
            if process.returncode != 0:
                raise MacMaestroError(
                    f"Fixture helper failed; see {log_name}.", code="fixture_command_failed"
                )

    async def prepare(self) -> None:
        compiler = shutil.which("xcrun")
        if compiler is None:
            raise MacMaestroError("Swift compiler is unavailable.", code="compiler_unavailable")
        self.executable.parent.mkdir(parents=True)
        source = self.directory / "BackgroundFixture.swift"
        source.write_bytes(
            files("mac_maestro").joinpath("fixtures/BackgroundFixture.swift").read_bytes()
        )
        with (self.app / "Contents" / "Info.plist").open("wb") as stream:
            plistlib.dump(
                {
                    "CFBundleExecutable": "Fixture",
                    "CFBundleIdentifier": self.bundle_id,
                    "CFBundleName": "Mac Maestro Test Fixture",
                    "CFBundlePackageType": "APPL",
                    "LSUIElement": True,
                },
                stream,
            )
        await self._command(
            compiler,
            "swiftc",
            str(source),
            "-o",
            str(self.executable),
            "-module-cache-path",
            str(self.directory / "module-cache"),
            timeout=90,
            log_name="compiler.log",
        )

    def _owned_apps(self) -> list[FixtureApplication]:
        from AppKit import NSRunningApplication

        apps = [
            app
            for app in NSRunningApplication.runningApplicationsWithBundleIdentifier_(self.bundle_id)
            if not app.isTerminated()
        ]
        for app in apps:
            url = app.executableURL()
            path = Path(str(url.path())).resolve() if url is not None else None
            pid = int(app.processIdentifier())
            if path != self.executable.resolve() or (self.pid is not None and pid != self.pid):
                raise MacMaestroError(
                    "Fixture identity is uncertain.", code="fixture_identity_failed"
                )
        if len(apps) > 1:
            raise MacMaestroError("Fixture identity is ambiguous.", code="fixture_identity_failed")
        return apps

    async def launch(
        self, *, prefer_clear_space: bool = False, extra_labels: bool = False
    ) -> None:
        position = _visual_position_args() if prefer_clear_space else ()
        options = ("--extra-labels",) if extra_labels else ()
        self.launch_attempted = True
        await self._command(
            "/usr/bin/open",
            "-g",
            "-n",
            str(self.app),
            "--args",
            str(self.ready),
            *position,
            *options,
            timeout=10,
            log_name="launch.log",
        )
        async with asyncio.timeout(10):
            while not self.ready.exists():
                await asyncio.sleep(0.05)
        try:
            self.pid = int(self.ready.read_text())
        except ValueError as exc:
            raise MacMaestroError("Invalid fixture PID.", code="fixture_identity_failed") from exc
        apps = self._owned_apps()
        if len(apps) != 1 or self.pid <= 0:
            raise MacMaestroError("Fixture is not running.", code="fixture_identity_failed")

    async def cleanup(self) -> None:
        if self.launch_attempted:
            apps = self._owned_apps()
            if apps:
                app = apps[0]
                if not app.isTerminated() and not app.terminate():
                    raise MacMaestroError("Fixture refused termination.", code="cleanup_failed")
                # isTerminated() only refreshes while a main run loop runs, which this process
                # never does, so LaunchServices is asked again on every poll.
                async with asyncio.timeout(5):
                    while self._owned_apps():
                        await asyncio.sleep(0.05)
        if self.app.exists():
            shutil.rmtree(self.app)
        module_cache = self.directory / "module-cache"
        if module_cache.exists():
            shutil.rmtree(module_cache)
        for name in ("BackgroundFixture.swift", "ready"):
            (self.directory / name).unlink(missing_ok=True)
