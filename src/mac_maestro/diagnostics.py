"""Process diagnostics and a lifespan-owned test of the private native fixture."""

import asyncio
import copy
import hashlib
import json
import math
import os
import shutil
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any, Literal, Protocol

from .errors import MacMaestroError
from .native_fixture import NativeFixture
from .visual import VisualService

PACKAGE_VERSION = version("mac-maestro")
Status = Literal["running", "passed", "failed", "blocked", "interrupted"]
_VISUAL_BLOCKERS = {
    "screen_recording_required",
    "visual_unavailable",
    "visual_window_unavailable",
    "visual_point_obscured",
    "fixture_ocr_unavailable",
    "fixture_ocr_target_unresolved",
}


class Monitor(Protocol):
    def ensure_accessibility_permissions(self, *, prompt: bool = False) -> None: ...
    def _focus_state(self) -> tuple[int, Any]: ...
    def _same_focus(self, before: tuple[int, Any], after: tuple[int, Any]) -> bool: ...
    def _pid_for_bundle_id(self, bundle_id: str) -> int: ...


def source_fingerprint() -> dict[str, Any]:
    root = Path(__file__).parent
    manifest = {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted([*root.rglob("*.py"), *root.rglob("*.swift")])
    }
    digest = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    return {"sha256": digest, "files": manifest}


def new_monitor() -> Monitor:
    from .backends.ax import AXBackend

    return AXBackend()


@dataclass
class TestRun:
    directory: Path
    report: dict[str, Any]
    deadline: float = float("inf")
    cancellation_reason: str | None = None

    def save(self) -> None:
        temporary = self.directory / "report.pending"
        temporary.write_text(json.dumps(self.report, indent=2) + "\n")
        temporary.replace(self.directory / "report.json")


class RuntimeServices:
    def __init__(
        self,
        execute: Callable[[str, dict[str, Any]], dict[str, Any]],
        *,
        monitor_factory: Callable[[], Monitor] = new_monitor,
        fixture_factory: Callable[[Path, str], NativeFixture] = NativeFixture,
        fingerprint: Callable[[], dict[str, Any]] = source_fingerprint,
        timeout: float = 120,
    ) -> None:
        if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Self-test timeout must be finite and positive.")
        self.execute = execute
        self.monitor_factory = monitor_factory
        self.fixture_factory = fixture_factory
        self.fingerprint = fingerprint
        self.timeout = timeout
        self.identity = {
            "package_version": PACKAGE_VERSION,
            "server_instance_id": uuid.uuid4().hex,
            "pid": os.getpid(),
            "started_at": datetime.now(UTC).isoformat(),
            "mode": "strict_background",
        }
        self.startup_fingerprint = self._read_fingerprint()
        self.runs: dict[str, TestRun] = {}
        self.active_run_id: str | None = None
        self.task: asyncio.Task[None] | None = None
        self.closed = False

    def _read_fingerprint(self) -> dict[str, Any] | None:
        try:
            return self.fingerprint()
        except OSError:
            return None

    def source_status(self) -> dict[str, Any]:
        current = self._read_fingerprint()
        available = current is not None and self.startup_fingerprint is not None
        matches = available and current == self.startup_fingerprint
        return {
            "kind": "source_fingerprint_not_code_attestation",
            "startup": self.startup_fingerprint,
            "current": current,
            "matches_startup": matches,
            "error_code": None
            if matches
            else "source_changed"
            if available
            else "source_unavailable",
        }

    def status(self, bundle_id: str | None = None) -> dict[str, Any]:
        result: dict[str, Any] = {
            **self.identity,
            "source": self.source_status(),
            "active_run_id": self.active_run_id,
            "accessibility": {"available": False},
            "focus": {"observable": False},
        }
        try:
            monitor = self.monitor_factory()
        except ImportError:
            result["accessibility"]["error_code"] = "backend_unavailable"
            return result
        try:
            monitor.ensure_accessibility_permissions(prompt=False)
            result["accessibility"]["available"] = True
        except MacMaestroError as exc:
            result["accessibility"]["error_code"] = exc.code
        if result["accessibility"]["available"]:
            try:
                monitor._focus_state()
                result["focus"]["observable"] = True
            except MacMaestroError as exc:
                result["focus"]["error_code"] = exc.code
        if bundle_id is not None:
            try:
                result["target"] = {
                    "unique_running_process": True,
                    "pid": monitor._pid_for_bundle_id(bundle_id),
                }
            except MacMaestroError as exc:
                result["target"] = {
                    "unique_running_process": False,
                    "error_code": exc.code,
                }
        return result

    def capabilities(self, bundle_id: str | None, *, foreground: bool) -> dict[str, Any]:
        state = self.status(bundle_id)
        recording = self.screen_recording_available()
        state["visual"] = {
            "foreground_click_enabled": foreground,
            "screen_recording_available": recording,
            "xcrun_available": shutil.which("xcrun") is not None,
        }
        advice = {
            "source_changed": "Reconnect the MCP server to load the updated source.",
            "source_unavailable": "Check the installation and reconnect the MCP server.",
            "backend_unavailable": "Install the macos extra in the server's Python environment.",
            "accessibility_denied": "Check Accessibility for the host running this server.",
            "focus_unavailable": "An observable foreground application and window are required.",
            "focus_changed": "Wait for focus to stabilize and inspect the running server again.",
            "target_process_unavailable": "Check that exactly one target instance is running.",
            "screen_recording_required": "Check Screen Recording for the host before using OCR.",
            "compiler_unavailable": "Swift command line tools are required for native helpers.",
        }
        codes = [
            state.get(section, {}).get("error_code")
            for section in ("source", "accessibility", "focus", "target")
        ]
        if not recording:
            codes.append("screen_recording_required")
        if not state["visual"]["xcrun_available"]:
            codes.append("compiler_unavailable")
        state["guidance"] = [
            {"code": code, "action": advice[code]} for code in codes if code in advice
        ]
        return state

    def start(self, *, visual: VisualService | None = None) -> dict[str, Any]:
        if self.closed:
            raise MacMaestroError("Runtime is closed.", code="runtime_closed")
        if self.active_run_id is not None:
            active = self.result(self.active_run_id)
            if active.get("visual_requested", False) != (visual is not None):
                raise MacMaestroError(
                    "A different background self-test is active.",
                    code="self_test_in_progress",
                )
            return active
        run_id = uuid.uuid4().hex
        directory = Path(tempfile.mkdtemp(prefix="mac-maestro-self-test-"))
        run = TestRun(
            directory,
            {
                **self.identity,
                "run_id": run_id,
                "status": "running",
                "cancellation_requested": False,
                "cancellation_reason": None,
                "phase": "queued",
                "source": self.source_status(),
                "checks": [],
                "actions": [],
                "may_have_modified": False,
                "errors": [],
                "cleanup": {"status": "pending"},
                "report_path": str(directory / "report.json"),
            },
        )
        if visual is not None:
            run.report["visual_requested"] = True
        run.save()
        self.runs[run_id] = run
        self.active_run_id = run_id
        self.task = asyncio.create_task(self._run(run, visual=visual), name=f"self-test-{run_id}")
        self.task.add_done_callback(lambda task: self._task_finished(run, task))
        return self.result(run_id)

    def result(self, run_id: str) -> dict[str, Any]:
        if run_id not in self.runs:
            raise MacMaestroError("Unknown self-test run.", code="unknown_run")
        return copy.deepcopy(self.runs[run_id].report)

    def guard_mutation(self) -> None:
        if self.active_run_id is not None:
            raise MacMaestroError("Background self-test is active.", code="self_test_in_progress")

    def cancel(self, run_id: str) -> dict[str, Any]:
        if run_id not in self.runs:
            raise MacMaestroError("Unknown self-test run.", code="unknown_run")
        self._request_cancellation(self.runs[run_id], "self_test_cancelled")
        return self.result(run_id)

    def _request_cancellation(self, run: TestRun, reason: str) -> None:
        if run.report["status"] != "running" or run.cancellation_reason is not None:
            return
        run.cancellation_reason = reason
        run.report.update(cancellation_requested=True, cancellation_reason=reason)
        # Cancellation must not interrupt closure of an already launched fixture.
        if run.report["phase"] not in {"cleanup", "final_checks"}:
            assert self.task is not None
            self.task.cancel()

    def _task_finished(self, run: TestRun, task: asyncio.Task[None]) -> None:
        if not task.cancelled():
            task.exception()
            return
        if run.report["status"] != "running":
            return
        # A task cancelled before its first turn never reaches the worker's finally.
        self._error(run, run.cancellation_reason or "server_shutdown")
        cleanup = (
            {"status": "not_started"}
            if run.report["phase"] == "queued"
            else {
                "status": "failed",
                "error_code": "cleanup_incomplete",
            }
        )
        run.report.update(
            status="interrupted",
            phase="complete",
            cleanup=cleanup,
            finished_at=datetime.now(UTC).isoformat(),
        )
        if self.active_run_id == run.report["run_id"]:
            self.active_run_id = None
        try:
            run.save()
        except OSError:
            self._error(run, "report_io_failed")

    async def close(self) -> None:
        self.closed = True
        if self.task is not None and not self.task.done():
            assert self.active_run_id is not None
            run = self.runs[self.active_run_id]
            self._request_cancellation(run, "server_shutdown")
            try:
                await self.task
            except asyncio.CancelledError:
                self._task_finished(run, self.task)

    @staticmethod
    def _error(run: TestRun, code: str, *, modified: bool = False) -> None:
        run.report["errors"].append(
            {
                "phase": run.report["phase"],
                "error_code": code,
                "may_have_modified": modified or run.report["may_have_modified"],
            }
        )

    @staticmethod
    async def _phase(run: TestRun, phase: str) -> None:
        # Service pending MCP requests before beginning the next synchronous AX step.
        await asyncio.sleep(0)
        if asyncio.get_running_loop().time() >= run.deadline:
            raise TimeoutError("Self-test deadline expired.")
        run.report["phase"] = phase
        run.save()

    @staticmethod
    def _check_focus(run: TestRun, monitor: Monitor, initial: tuple[int, Any]) -> None:
        if not monitor._same_focus(initial, monitor._focus_state()):
            raise MacMaestroError("Focus changed during self-test.", code="focus_changed")
        run.report["checks"].append({"check": f"focus_{run.report['phase']}", "passed": True})

    def _check_source(self, run: TestRun) -> None:
        run.report["source"] = self.source_status()
        if not run.report["source"]["matches_startup"]:
            raise MacMaestroError(
                "Source identity cannot be verified.", code=run.report["source"]["error_code"]
            )

    def _action(self, run: TestRun, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "get_ui_snapshot":
            return self.execute(name, arguments)
        prior_modified = run.report["may_have_modified"]
        evidence = {
            "tool": name,
            "ok": None,
            "verification_status": "unverified",
            "may_have_modified": True,
            "error_code": "action_outcome_unknown",
        }
        run.report["actions"].append(evidence)
        run.report["may_have_modified"] = True
        try:
            payload = self.execute(name, arguments)
        except MacMaestroError as exc:
            evidence.update(
                ok=False,
                error_code=exc.code,
                verification_status=exc.verification_status,
                may_have_modified=exc.may_have_modified,
            )
            raise
        else:
            evidence.update({key: payload[key] for key in evidence if key != "tool"})
            if payload["ok"] is False:
                raise MacMaestroError(
                    "Fixture action failed.",
                    code=payload["error_code"],
                    may_have_modified=payload["may_have_modified"],
                )
            return payload
        finally:
            # Unexpected dispatch failures keep the conservative pending evidence.
            run.report["may_have_modified"] = prior_modified or evidence["may_have_modified"]

    @staticmethod
    def _nodes(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            snapshot,
            *(node for child in snapshot["children"] for node in RuntimeServices._nodes(child)),
        ]

    async def _verify_values(
        self,
        run: TestRun,
        bundle_id: str,
        value: str,
        count: str,
        monitor: Monitor,
        initial: tuple[int, Any],
        *,
        wait_for_controls: bool = False,
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        deadline = min(loop.time() + 2, run.deadline)
        while True:
            self._check_focus(run, monitor, initial)
            nodes = self._nodes(self._action(run, "get_ui_snapshot", {"bundle_id": bundle_id}))
            self._check_focus(run, monitor, initial)
            fields = [
                node
                for node in nodes
                if node["role"] == "AXTextField" and node.get("description") == "Fixture value"
            ]
            counters = [
                node
                for node in nodes
                if node["role"] == "AXStaticText" and node.get("description") == "Fixture count"
            ]
            if (
                any(node.get("truncated") for node in nodes)
                or len(fields) > 1
                or len(counters) > 1
                or any(field["value"] != value for field in fields)
                or any(counter["value"] not in ("0", count) for counter in counters)
            ):
                break
            if fields and counters and counters[0]["value"] == count:
                return fields[0]
            awaiting_increment = bool(fields and counters and count == "1")
            remaining = deadline - loop.time()
            if remaining <= 0 or not (wait_for_controls or awaiting_increment):
                break
            # AX can lag behind launch or a press. Poll only the read, never the action.
            await asyncio.sleep(min(remaining, 0.05))
        raise MacMaestroError("Fixture state was not verified.", code="fixture_state_failed")

    @staticmethod
    def screen_recording_available() -> bool:
        try:
            from Quartz import CGPreflightScreenCaptureAccess
        except ImportError:
            return False
        return bool(CGPreflightScreenCaptureAccess())

    async def _prepare_visual(self, visual: VisualService) -> None:
        if not self.screen_recording_available():
            raise MacMaestroError(
                "Screen Recording permission is unavailable.",
                code="screen_recording_required",
            )
        await visual._capture._prepare()

    async def _test_semantic(
        self,
        run: TestRun,
        bundle_id: str,
        field: dict[str, Any],
        monitor: Monitor,
        initial: tuple[int, Any],
    ) -> None:
        args = {"bundle_id": bundle_id}
        await self._phase(run, "write")
        self._check_focus(run, monitor, initial)
        value = "mac-maestro-" + run.report["run_id"]
        selector = {key: field[key] for key in ("role", "title", "description") if field.get(key)}
        written = self._action(run, "type_in_app", {**args, **selector, "text": value})
        if written["verification_status"] != "verified":
            raise MacMaestroError("Write is unverified.", code="fixture_state_failed")
        self._check_focus(run, monitor, initial)
        await self._phase(run, "verify_write")
        await self._verify_values(run, bundle_id, value, "0", monitor, initial)
        run.report["checks"].append({"check": "write_readback", "passed": True})
        await self._phase(run, "click")
        self._check_focus(run, monitor, initial)
        self._action(run, "click_element", {**args, "role": "AXButton", "title": "Increment"})
        self._check_focus(run, monitor, initial)
        await self._phase(run, "verify_counter")
        await self._verify_values(run, bundle_id, value, "1", monitor, initial)
        run.report["checks"].append({"check": "counter_0_to_1", "passed": True})

    async def _test_visual(
        self,
        run: TestRun,
        visual: VisualService,
        bundle_id: str,
        monitor: Monitor,
        initial: tuple[int, Any],
    ) -> None:
        await self._phase(run, "visual_capture")
        self._check_focus(run, monitor, initial)
        try:
            frame, png = await visual.snapshot(bundle_id)
        finally:
            self._check_focus(run, monitor, initial)
        if frame["status"] != "captured" or not png or not png.startswith(b"\x89PNG\r\n\x1a\n"):
            raise MacMaestroError(
                "The fixture did not return a PNG.",
                code="fixture_visual_capture_failed",
            )
        evidence: dict[str, Any] = {
            "width": frame["width"],
            "height": frame["height"],
            "ocr_target": None,
            "timings_ms": frame.get("timings_ms", {}),
        }
        run.report["visual"] = evidence
        run.report["checks"].append({"check": "fixture_window_png", "passed": True})
        if not frame["ocr_available"]:
            raise MacMaestroError("Fixture OCR was unavailable.", code="fixture_ocr_unavailable")
        labels = [region for region in frame["text"] if region["text"].casefold() == "increment"]
        if len(labels) != 1:
            raise MacMaestroError(
                "OCR did not uniquely identify Increment.",
                code="fixture_ocr_target_unresolved",
            )
        label = labels[0]
        evidence["ocr_target"] = {
            "text": label["text"],
            "confidence": label["confidence"],
        }
        run.report["checks"].append({"check": "fixture_increment_ocr", "passed": True})
        x = label["x"] + label["width"] / 2
        y = label["y"] + label["height"] / 2
        await self._phase(run, "visual_click")
        self._check_focus(run, monitor, initial)
        action = {
            "tool": "click_visual_target",
            "ok": None,
            "verification_status": "unverified",
            "may_have_modified": True,
            "error_code": "action_outcome_unknown",
        }
        run.report["actions"].append(action)
        prior_modified = run.report["may_have_modified"]
        run.report["may_have_modified"] = True

        def guard() -> None:
            self._check_focus(run, monitor, initial)

        try:
            result = await visual.click(frame["snapshot_id"], x, y, guard_mutation=guard)
        except MacMaestroError as exc:
            action.update(
                ok=False,
                error_code=exc.code,
                verification_status=exc.verification_status,
                may_have_modified=exc.may_have_modified,
            )
            raise
        else:
            action.update(
                ok=result["ok"],
                error_code=None,
                verification_status=result["verification_status"],
                may_have_modified=result["may_have_modified"],
            )
        finally:
            run.report["may_have_modified"] = prior_modified or action["may_have_modified"]
            self._check_focus(run, monitor, initial)

        await self._phase(run, "verify_visual_counter")
        await self._verify_values(run, bundle_id, "before", "1", monitor, initial)
        run.report["checks"].append({"check": "visual_counter_0_to_1", "passed": True})

    async def _run(self, run: TestRun, *, visual: VisualService | None = None) -> None:
        fixture: NativeFixture | None = None
        monitor: Monitor | None = None
        initial: tuple[int, Any] | None = None
        outcome: Status = "failed"
        run.deadline = asyncio.get_running_loop().time() + self.timeout
        try:
            async with asyncio.timeout(self.timeout):
                await self._phase(run, "preflight")
                self._check_source(run)
                monitor = self.monitor_factory()
                monitor.ensure_accessibility_permissions(prompt=False)
                initial = monitor._focus_state()
                if visual is not None:
                    await self._prepare_visual(visual)
                    self._check_focus(run, monitor, initial)
                fixture = self.fixture_factory(run.directory, run.report["run_id"])
                await self._phase(run, "compile")
                await fixture.prepare()
                await self._phase(run, "before_launch")
                self._check_source(run)
                self._check_focus(run, monitor, initial)
                await self._phase(run, "launch")
                self._check_focus(run, monitor, initial)
                await fixture.launch(prefer_clear_space=visual is not None)
                self._check_focus(run, monitor, initial)
                await self._phase(run, "initial_snapshot")
                field = await self._verify_values(
                    run, fixture.bundle_id, "before", "0", monitor, initial, wait_for_controls=True
                )
                if visual is not None:
                    await self._test_visual(run, visual, fixture.bundle_id, monitor, initial)
                else:
                    await self._test_semantic(run, fixture.bundle_id, field, monitor, initial)
                await self._phase(run, "verification_complete")
                outcome = "passed"
        except asyncio.CancelledError:
            outcome = "interrupted"
            self._error(run, run.cancellation_reason or "server_shutdown")
        except TimeoutError:
            self._error(run, "self_test_timeout")
        except ImportError:
            outcome = "blocked"
            self._error(run, "backend_unavailable")
        except MacMaestroError as exc:
            if (
                run.report["phase"] in {"preflight", "before_launch"}
                or exc.code == "compiler_unavailable"
                or (visual is not None and exc.code in _VISUAL_BLOCKERS)
            ):
                outcome = "blocked"
            self._error(run, exc.code, modified=exc.may_have_modified)
        except OSError:
            self._error(run, "self_test_io_failed")
        finally:
            if outcome == "failed" and not run.report["errors"]:
                self._error(run, "unexpected_self_test_failure")
            run.report["phase"] = "cleanup"
            run.report["cleanup"] = {"status": "running"}
            cleanup_complete = False
            failure_recorded = False
            try:
                async with asyncio.timeout(8):
                    if fixture is not None:
                        try:
                            if monitor is not None and initial is not None:
                                self._check_focus(run, monitor, initial)
                        except MacMaestroError as exc:
                            self._error(run, exc.code)
                            if outcome == "passed":
                                outcome = "failed"
                        finally:
                            await fixture.cleanup()
                    run.report["cleanup"] = {"status": "passed"}
                    run.report["phase"] = "final_checks"
                    if monitor is not None and initial is not None:
                        self._check_focus(run, monitor, initial)
                    if outcome == "passed":
                        self._check_source(run)
                    cleanup_complete = True
            except asyncio.CancelledError:
                outcome = "interrupted"
                failure_recorded = True
                self._error(run, run.cancellation_reason or "server_shutdown")
            except (MacMaestroError, OSError, TimeoutError) as exc:
                code = exc.code if isinstance(exc, MacMaestroError) else "cleanup_failed"
                if run.report["cleanup"]["status"] != "passed":
                    run.report["cleanup"] = {"status": "failed", "error_code": code}
                self._error(run, code)
                failure_recorded = True
                if outcome == "passed" or (
                    outcome != "interrupted" and run.report["cleanup"]["status"] == "failed"
                ):
                    outcome = "failed"
            finally:
                if not cleanup_complete:
                    code = "final_checks_incomplete"
                    if run.report["cleanup"]["status"] == "running":
                        code = "cleanup_incomplete"
                        run.report["cleanup"] = {"status": "failed", "error_code": code}
                    if not failure_recorded:
                        self._error(run, code)
                        if outcome != "interrupted":
                            outcome = "failed"
                if run.cancellation_reason is not None and outcome != "interrupted":
                    self._error(run, run.cancellation_reason)
                    outcome = "interrupted"
                run.report["status"] = outcome
                run.report["phase"] = "complete"
                run.report["finished_at"] = datetime.now(UTC).isoformat()
                self.active_run_id = None
                try:
                    run.save()
                except OSError:
                    self._error(run, "report_io_failed")
                    if outcome == "passed":
                        run.report["status"] = "failed"
