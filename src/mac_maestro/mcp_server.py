import asyncio
import json
from base64 import b64encode
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

import anyio
import mcp.types as types
from jsonschema import ValidationError as InputValidationError
from jsonschema.protocols import Validator
from jsonschema.validators import validator_for
from mcp.server import NotificationOptions, Server
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server
from pydantic import ValidationError

from mac_maestro import (
    ClickAction,
    ElementSelector,
    MacMaestro,
    TypeAction,
)
from mac_maestro.diagnostics import PACKAGE_VERSION, RuntimeServices
from mac_maestro.errors import MacMaestroError
from mac_maestro.models import RunTrace
from mac_maestro.verification import VERIFY_SCHEMA, ClickVerification
from mac_maestro.visual import VisualService


# Initialize MacMaestro with default config
# We don't specify bundle_id here as tools will take it as an argument
def get_maestro(bundle_id: str, *, verification: ClickVerification | None = None) -> MacMaestro:
    from mac_maestro.backends.ax import AXBackend

    return MacMaestro(
        bundle_id=bundle_id, backend=AXBackend(verification=verification), min_confidence=0.85
    )


def create_runtime() -> RuntimeServices:
    return RuntimeServices(_execute_ui)


def create_visual_service() -> VisualService:
    return VisualService()


@dataclass
class MCPServices:
    runtime: RuntimeServices
    visual: VisualService
    click_active: bool = False


@asynccontextmanager
async def server_lifespan(server: Server) -> AsyncIterator[MCPServices]:
    runtime = create_runtime()
    try:
        visual = create_visual_service()
        try:
            yield MCPServices(runtime, visual)
        finally:
            visual.close()
    finally:
        with anyio.CancelScope(shield=True):
            await runtime.close()


server = Server("mac-maestro", version=PACKAGE_VERSION, lifespan=server_lifespan)


def _build_tools() -> list[types.Tool]:
    tools = [
        types.Tool(
            name="get_ui_snapshot",
            description="Captures the UI accessibility tree for a given application.",
            inputSchema={
                "type": "object",
                "properties": {
                    "bundle_id": {
                        "type": "string",
                        "description": (
                            "The bundle identifier of the app (e.g., com.apple.TextEdit)."
                        ),
                    },
                },
                "required": ["bundle_id"],
            },
        ),
        types.Tool(
            name="click_element",
            description="Performs a semantic click on a UI element.",
            inputSchema={
                "type": "object",
                "properties": {
                    "bundle_id": {"type": "string"},
                    "role": {
                        "type": "string",
                        "description": "AXRole of the element (e.g., AXButton).",
                    },
                    "title": {"type": "string", "description": "Title or label of the element."},
                    "description": {
                        "type": "string",
                        "description": "AXDescription of the element.",
                    },
                },
                "required": ["bundle_id"],
            },
        ),
        types.Tool(
            name="type_in_app",
            description=(
                "Types text into the application. If a selector is provided, "
                "it tries to focus it first."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "bundle_id": {"type": "string"},
                    "text": {"type": "string"},
                    "role": {"type": "string"},
                    "title": {"type": "string"},
                    "clear_first": {"type": "boolean", "default": True},
                },
                "required": ["bundle_id", "text"],
            },
        ),
        types.Tool(
            name="press_key",
            description="Sends a raw key press to the application.",
            inputSchema={
                "type": "object",
                "properties": {
                    "bundle_id": {"type": "string"},
                    "key_code": {"type": "integer", "description": "Virtual key code."},
                    "modifiers": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": ["command", "shift", "option", "control"],
                        },
                    },
                },
                "required": ["bundle_id", "key_code"],
            },
        ),
        types.Tool(
            name="double_click_element",
            description="Performs a double click on a UI element.",
            inputSchema={
                "type": "object",
                "properties": {
                    "bundle_id": {"type": "string"},
                    "role": {
                        "type": "string",
                        "description": "AXRole of the element (e.g., AXButton).",
                    },
                    "title": {"type": "string", "description": "Title of the element."},
                    "description": {
                        "type": "string",
                        "description": "AXDescription of the element.",
                    },
                },
                "required": ["bundle_id"],
            },
        ),
        types.Tool(
            name="right_click_element",
            description="Performs a right click on a UI element.",
            inputSchema={
                "type": "object",
                "properties": {
                    "bundle_id": {"type": "string"},
                    "role": {
                        "type": "string",
                        "description": "AXRole of the element (e.g., AXButton).",
                    },
                    "title": {"type": "string", "description": "Title of the element."},
                    "description": {
                        "type": "string",
                        "description": "AXDescription of the element.",
                    },
                },
                "required": ["bundle_id"],
            },
        ),
        types.Tool(
            name="hover_element",
            description="Hovers the mouse pointer over a UI element.",
            inputSchema={
                "type": "object",
                "properties": {
                    "bundle_id": {"type": "string"},
                    "role": {
                        "type": "string",
                        "description": "AXRole of the element (e.g., AXButton).",
                    },
                    "title": {"type": "string", "description": "Title of the element."},
                    "description": {
                        "type": "string",
                        "description": "AXDescription of the element.",
                    },
                },
                "required": ["bundle_id"],
            },
        ),
        types.Tool(
            name="scroll_in_app",
            description=(
                "Scrolls in a specified direction within the application, "
                "optionally targeting a UI element."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "bundle_id": {"type": "string"},
                    "direction": {
                        "type": "string",
                        "enum": ["up", "down", "left", "right"],
                        "default": "down",
                    },
                    "amount": {"type": "integer", "default": 3},
                    "role": {
                        "type": "string",
                        "description": "AXRole of the target scrollable container element.",
                    },
                    "title": {"type": "string", "description": "Title of the target element."},
                },
                "required": ["bundle_id"],
            },
        ),
    ]
    unsupported = {
        "press_key",
        "double_click_element",
        "right_click_element",
        "hover_element",
        "scroll_in_app",
    }
    for tool in tools:
        tool.inputSchema["additionalProperties"] = False
        tool.inputSchema["properties"]["bundle_id"]["minLength"] = 1
        if tool.name in unsupported:
            tool.description = (
                "Unavailable in strict background mode; returns unsupported_in_background."
            )
        elif tool.name == "click_element":
            tool.description = (
                "Invoke advertised AXPress on one exact match; no mouse fallback. "
                "Functional outcome remains unverified."
            )
        elif tool.name == "type_in_app":
            tool.description = (
                "Write AXValue directly to one exact target and verify by read-back; "
                "never focuses or types globally."
            )
            tool.inputSchema["properties"]["description"] = {"type": "string"}
        if tool.name in {"click_element", "type_in_app"}:
            tool.inputSchema["anyOf"] = [
                {"required": [key]} for key in ("role", "title", "description")
            ]
    tools.extend(
        [
            types.Tool(
                name="get_visual_snapshot",
                description=(
                    "Capture one window from a running app and return its image and local OCR. "
                    "If multiple windows match, choose a returned window ID and call again. "
                    "Use when the accessibility tree omits a control or the task depends on "
                    "layout, an icon, or a custom canvas."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "bundle_id": {"type": "string", "minLength": 1},
                        "window_id": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": (1 << 32) - 1,
                        },
                    },
                    "required": ["bundle_id"],
                    "additionalProperties": False,
                },
                annotations=types.ToolAnnotations(readOnlyHint=True),
            ),
            types.Tool(
                name="click_visual_target",
                description=(
                    "Target one point in a fresh get_visual_snapshot image. The default method "
                    "invokes advertised AXPress at that point. When no AX action is available, "
                    "foreground clicks require local opt-in and the target window already active. "
                    "Observe the app after dispatch to verify the effect."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "snapshot_id": {"type": "string", "minLength": 1},
                        "x": {
                            "type": "number",
                            "minimum": 0,
                            "exclusiveMaximum": 1,
                            "description": "Horizontal position from the left in [0, 1).",
                        },
                        "y": {
                            "type": "number",
                            "minimum": 0,
                            "exclusiveMaximum": 1,
                            "description": "Vertical position from the top in [0, 1).",
                        },
                        "method": {
                            "type": "string",
                            "enum": ["accessibility", "foreground"],
                            "default": "accessibility",
                        },
                    },
                    "required": ["snapshot_id", "x", "y"],
                    "additionalProperties": False,
                },
            ),
            types.Tool(
                name="get_runtime_status",
                description=(
                    "Read the server's identity, source fingerprint, permissions, focus "
                    "observability and visual click settings. Optionally check a target process."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {"bundle_id": {"type": "string", "minLength": 1}},
                    "additionalProperties": False,
                },
            ),
            types.Tool(
                name="run_background_self_test",
                description=(
                    "Start or reuse the active test of our private nonactivating fixture. "
                    "With visual=true, test a window PNG, OCR, and an accessibility click "
                    "on the recognized button. Poll its run_id for the outcome."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {"visual": {"type": "boolean", "default": False}},
                    "additionalProperties": False,
                },
                annotations=types.ToolAnnotations(
                    readOnlyHint=False,
                    destructiveHint=False,
                    idempotentHint=False,
                    openWorldHint=False,
                ),
            ),
            types.Tool(
                name="cancel_background_self_test",
                description=(
                    "Request cancellation of a private self-test by run_id. "
                    "Cleanup completes before the job becomes interrupted."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {"run_id": {"type": "string", "minLength": 1}},
                    "required": ["run_id"],
                    "additionalProperties": False,
                },
                annotations=types.ToolAnnotations(
                    readOnlyHint=False,
                    destructiveHint=False,
                    idempotentHint=True,
                    openWorldHint=False,
                ),
            ),
            types.Tool(
                name="get_background_self_test_result",
                description="Read a self-test's status, checks, cleanup and local report path.",
                inputSchema={
                    "type": "object",
                    "properties": {"run_id": {"type": "string", "minLength": 1}},
                    "required": ["run_id"],
                    "additionalProperties": False,
                },
                annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False),
            ),
        ]
    )
    for tool in tools:
        if tool.name in {"click_element", "click_visual_target"}:
            tool.inputSchema["properties"]["verify"] = deepcopy(VERIFY_SCHEMA)
            assert tool.description is not None
            tool.description += (
                " Optional verify checks one AXValue transition in the same window. "
                "Without it the outcome remains unverified. Never retry a possible mutation."
            )
        elif tool.name in {"get_ui_snapshot", "get_runtime_status"}:
            tool.annotations = types.ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    return tools


def _input_validator(tool: types.Tool) -> Validator:
    schema = tool.inputSchema
    validator = validator_for(schema)
    validator.check_schema(schema)
    return validator(schema)


_TOOLS = _build_tools()
_VALIDATORS = {tool.name: _input_validator(tool) for tool in _TOOLS}

# MCP 1.x registers handlers in place but leaves the decorator return types unspecified.
_ListHandler = Callable[[], Awaitable[list[types.Tool]]]
_CallHandler = Callable[[str, dict[str, Any] | None], Awaitable[types.CallToolResult]]
_list_tools: Callable[[], Callable[[_ListHandler], _ListHandler]] = server.list_tools
_call_tool: Callable[[_CallHandler], _CallHandler] = server.call_tool(validate_input=False)


@_list_tools()
async def handle_list_tools() -> list[types.Tool]:
    # Discovery clients must not mutate the schemas used by the running server.
    return deepcopy(_TOOLS)


def _result(
    payload: dict[str, Any], *, is_error: bool = False, image: bytes | None = None
) -> types.CallToolResult:
    content: list[types.ContentBlock] = [
        types.TextContent(type="text", text=json.dumps(payload, ensure_ascii=False)),
    ]
    if image is not None:
        content.append(
            types.ImageContent(type="image", mimeType="image/png", data=b64encode(image).decode())
        )
    return types.CallToolResult(
        content=content,
        structuredContent=payload,
        isError=is_error,
    )


def _error_payload(error: MacMaestroError) -> dict[str, Any]:
    trace = RunTrace(
        ok=False,
        error=str(error),
        error_code=error.code,
        verification_status=error.verification_status,
        may_have_modified=error.may_have_modified,
    )
    return trace.model_dump(mode="json")


def _failure(error: MacMaestroError) -> types.CallToolResult:
    return _result(_error_payload(error), is_error=True)


@_call_tool
async def handle_call_tool(
    name: str,
    arguments: dict[str, Any] | None,
) -> types.CallToolResult:
    validator = _VALIDATORS.get(name)
    if validator is None:
        return _failure(MacMaestroError("Unknown tool.", code="unknown_tool"))
    try:
        validator.validate(arguments)
    except InputValidationError as exc:
        message = (
            "Invalid verification arguments."
            if arguments and "verify" in arguments
            else exc.message
        )
        return _failure(MacMaestroError(message, code="invalid_arguments"))
    assert arguments is not None
    if name in {
        "press_key",
        "double_click_element",
        "right_click_element",
        "hover_element",
        "scroll_in_app",
    }:
        return _failure(
            MacMaestroError(
                f"{name} is unavailable in strict background mode.",
                code="unsupported_in_background",
            )
        )
    try:
        services: MCPServices = server.request_context.lifespan_context
        runtime = services.runtime
        if services.click_active and name in {
            "click_element",
            "click_visual_target",
            "type_in_app",
            "run_background_self_test",
        }:
            raise MacMaestroError(
                "A click or its verification is active.", code="action_in_progress"
            )
        if name == "get_runtime_status":
            payload = runtime.capabilities(
                arguments.get("bundle_id"), foreground=services.visual.foreground_enabled
            )
            payload["click_active"] = services.click_active
            return _result(payload)
        if name == "run_background_self_test":
            return _result(
                runtime.start(visual=services.visual if arguments.get("visual", False) else None)
            )
        if name == "cancel_background_self_test":
            return _result(runtime.cancel(arguments["run_id"]))
        if name == "get_background_self_test_result":
            return _result(runtime.result(arguments["run_id"]))
        if name == "get_visual_snapshot":
            payload, image = await services.visual.snapshot(
                arguments["bundle_id"], arguments.get("window_id")
            )
            return _result(payload, is_error=payload.get("ok") is False, image=image)
        if name in {"click_element", "click_visual_target"}:
            runtime.guard_mutation()
            services.click_active = True
            try:
                payload = await _click(services, name, arguments)
            finally:
                services.click_active = False
            return _result(payload, is_error=payload.get("ok") is False)
        if name == "type_in_app":
            runtime.guard_mutation()
        payload = _execute_ui(name, arguments)
        return _result(payload, is_error=payload.get("ok") is False)
    except ValidationError as exc:
        return _failure(MacMaestroError(str(exc), code="invalid_arguments"))
    except MacMaestroError as exc:
        return _failure(exc)
    except OSError:
        return _failure(MacMaestroError("Diagnostic I/O failed.", code="diagnostics_io_failed"))
    except ImportError:
        return _failure(
            MacMaestroError("The macOS AX backend is unavailable.", code="backend_unavailable")
        )


async def _click(services: MCPServices, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    check = ClickVerification(arguments["verify"]) if "verify" in arguments else None
    try:
        if name == "click_visual_target":
            payload = await services.visual.click(
                arguments["snapshot_id"],
                arguments["x"],
                arguments["y"],
                arguments.get("method", "accessibility"),
                guard_mutation=services.runtime.guard_mutation,
                verification=check,
            )
        else:
            payload = _execute_ui(name, arguments, verification=check)
    except MacMaestroError as exc:
        if check is None:
            raise
        payload = _error_payload(exc)
    if check is not None:
        await check.finish(payload)
    return payload


def _execute_ui(
    name: str, arguments: dict[str, Any], *, verification: ClickVerification | None = None
) -> dict[str, Any]:
    bundle = arguments["bundle_id"]
    maestro = (
        get_maestro(bundle, verification=verification) if verification else get_maestro(bundle)
    )
    if name == "get_ui_snapshot":
        return maestro.backend.snapshot(arguments["bundle_id"]).model_dump(mode="json")
    selector = ElementSelector(
        **{key: arguments[key] for key in ("role", "title", "description") if key in arguments}
    )
    action: ClickAction | TypeAction
    if name == "click_element":
        action = ClickAction(**selector.model_dump())
    elif name == "type_in_app":
        action = TypeAction(
            text=arguments["text"],
            target=selector,
            clear_first=arguments.get("clear_first", True),
        )
    else:
        raise MacMaestroError("Unknown UI action.", code="unknown_tool")
    return maestro.run([action]).model_dump(mode="json")


async def _run_server() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            InitializationOptions(
                server_name="mac-maestro",
                server_version=PACKAGE_VERSION,
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )


def main() -> None:
    asyncio.run(_run_server())


if __name__ == "__main__":
    main()
