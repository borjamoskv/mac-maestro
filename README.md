# Mac Maestro

Control a running Mac app through Accessibility or inspect a single window with local OCR. Mac Maestro is a Python library and a **stdio MCP server**. It works in the background by default.

A click can include a condition such as **“the counter must go from 0 to 1.”** Mac Maestro checks the starting value, presses once and reads the result. If the interface is slow, it repeats the read. It never clicks again to make the check pass.

[Installation](#installation) · [Codex](#connect-codex) · [Verified clicks](#verify-a-click) · [Examples](EXAMPLES.md) · [Test results](docs/BENCHMARK.md) · [Changelog](CHANGELOG.md)

## Offline desktop assistant · 0.4.0a1

The separate **mac-maestro-local** command runs a native review panel. It applies a process network restriction before opening devices or loading optional models. Use it without a model, or select a reviewed workflow using a single Whisper recording and local Qwen3 inference via MLX. Apple Vision can require a visible line before each Accessibility press. Optional CORTEX-PERSIST receipts record step outcomes.

From this checkout, install the package using the steps below and run the following commands.

```sh
.venv/bin/mac-maestro-local --doctor
.venv/bin/mac-maestro-local --demo
.venv/bin/mac-maestro-local --fixture --panel --with-vision
```

The last command previews a private test plan. Live actions require explicit confirmation per step. Custom workflows also require a matching local policy. Models and the CORTEX backend are installed separately. The network policy covers the local command. Apps it controls and MCP clients have independent network access.

[Full local setup in Spanish](docs/LOCAL.md) · [Whisper](docs/LOCAL_VOICE.md) · [MLX](docs/LOCAL_MLX.md) · [Vision](docs/LOCAL_VISION.md) · [CORTEX](docs/LOCAL_MEMORY.md) · [Policies](docs/LOCAL_POLICY.md)

## Installation

Use Python 3.11 or later. A live target requires a Mac, a running instance of the app and Accessibility access for the host. Window capture additionally needs macOS 14+, Swift command line tools and Screen Recording access.

```sh
git clone https://github.com/borjamoskv/mac-maestro.git
cd mac-maestro
python3 -m venv .venv
.venv/bin/python -m pip install '.[macos]'
.venv/bin/python -m pip check
.venv/bin/python examples/demo_textedit.py
```

The example prints `Mock text assignment recorded once.` It runs in memory without opening TextEdit. The server installs with the package. For mock-only use, omit the `macos` extra.

## Connect Codex

Run `pwd` in the checkout to find the full directory path. Set the command to the installed executable in your [Codex MCP configuration](https://developers.openai.com/codex/mcp/).

```toml
[mcp_servers.mac-maestro]
command = "/absolute/path/to/mac-maestro/.venv/bin/mac-maestro-mcp"
startup_timeout_sec = 30
tool_timeout_sec = 240
```

Reconnect the server and call `get_runtime_status` with `{}`. Check the package version, `source.matches_startup`, `accessibility.available`, `focus.observable` and `visual.screen_recording_available`. The `guidance` list explains missing prerequisites. The server checks existing permissions without requesting them. The longer tool timeout allows for compilation of the Swift helper on first use.

For a first live test, ask the connected client to run the following task.

> Call get_runtime_status. If focus is observable, the source matches startup and the required permissions are present, run run_background_self_test with visual set to true. Poll get_background_self_test_result with the returned run_id until it finishes. Report the OCR result, counter transition, focus checks and cleanup. Use only the private test panel.

## Verify a click

Use `get_ui_snapshot` first. Choose one button and a readable control in the same window. The following `click_element` example uses illustrative labels from a counter app.

```json
{
  "bundle_id": "test.macmaestro.counter",
  "role": "AXButton",
  "title": "Increment",
  "verify": {
    "target": {"role": "AXStaticText", "description": "Fixture count"},
    "from_value": "0",
    "to_value": "1",
    "timeout_ms": 2000
  }
}
```

The same `verify` object works with `click_visual_target`. Identify a visible label by role, title or description and supply two different string values. A static label can report the result even if it cannot receive input. Mac Maestro checks that the button is still in the original window after reading the starting value. For a visual AX press, the same control must still be under the selected point.

The optional deadline of 1–10,000 ms starts after dispatch and defaults to 2,000 ms. The server checks focus, searches for a unique match and reads only that match's value during each observation. It compares values exactly and waits up to 50 ms between attempts. A native call already in progress and the final focus check can outlast the deadline. The response includes the read count and elapsed times.

| Result | What to do |
| --- | --- |
| `verified` | The requested value transition or text read-back was observed. Confirm any further effects separately. |
| `unverified` | A click without a condition only confirms dispatch. Inspect the result. |
| `precondition_failed` | The initial value differed. The server did not click. |
| `element_stale` before dispatch | Inspect the window again. The selected control moved, changed or lost its action. |
| `verification_timeout` or `verification_unavailable` | The click may have taken effect. Read the actual state before deciding what to do next. |
| `focus_changed` or `target_process_changed` | Stop the sequence and inspect the new context. |
| `action_in_progress` or `self_test_in_progress` | Another operation owns the mutation guard. Reads and diagnostics remain available. |

**Always check `isError`, `verification_status` and `may_have_modified`.** An error after dispatch can still mean the app changed. If a client disconnects, inspect the app before sending another command. The server provides no cross-request deduplication for independent semantic clicks.

## Choose a tool

| Tools | Behavior |
| --- | --- |
| `get_ui_snapshot` | Inspect an AX tree, its truncation, available actions and writable values. |
| `click_element` | Invoke advertised AXPress on one exact target. |
| `type_in_app` | Set AXValue once and read it back. Replacement is the MCP default. |
| `get_visual_snapshot` | Capture one window as PNG and identify text with Apple Vision. |
| `click_visual_target` | Press an AX control at a point in the captured window. |
| `get_runtime_status` | Inspect the connected server, permissions, source fingerprint and optional target process. |
| `run_background_self_test`, `get_background_self_test_result`, `cancel_background_self_test` | Start, inspect or cancel the private diagnostic job. |
| `press_key`, `double_click_element`, `right_click_element`, `hover_element`, `scroll_in_app` | Retained for compatibility. The strict backend returns `unsupported_in_background`. |

For a custom toolbar, canvas or missing label, call `get_visual_snapshot`. If it returns `choose_window`, repeat with the intended `window_id`. Use the normalized top-left coordinates in the PNG. The 60-second `snapshot_id` allows one dispatch. Changed image, geometry or process identity requires a new capture. A window on another Space can be inspected without switching Spaces. Off-screen clicks are refused.

Direct visual input requires both `MAC_MAESTRO_ALLOW_FOREGROUND_CLICK=1` at server startup and `method: "foreground"` in the call. The exact window must already be focused and the point exposed. The server never activates it. Keep this option disabled for background work.

## Compare saved runs

Save two click results as JSON using the MCP client's `structuredContent`, or export Python runs with `RunTrace.to_json()` or `to_ndjson()`. Compare them locally without opening a window or repeating the action.

```sh
mac-maestro-diff before.json after.ndjson
mac-maestro-diff --require-verified before.json after.ndjson
```

The JSON report lists the outcome of each run and the differences. Exit code `0` means the comparison passed, `1` means a material difference or an unmet verification requirement, and `2` means the input could not be read or validated. **Two identical failures can match.** Use `--require-verified` when both runs must have succeeded with a verified result.

The report omits control labels, text values and raw errors. Keep the original traces private. See the [offline example](EXAMPLES.md#compare-saved-runs) and [comparison rules](docs/TECHNICAL_SPEC.md#trace-comparison).

## Limits and privacy

- The target app can bring itself forward. Mac Maestro checks the foreground process and window around mutations and stops on a detected change. Changes between observations can go unnoticed.
- Screenshots and OCR are processed locally and returned to the requesting MCP client. Snapshots and traces can contain private UI data. Review what the client receives and avoid publishing raw reports.
- Source fingerprints compare installed files with their state at startup. Reconnect after updates. A separate process cannot confirm the permissions or identity of an existing connection.
- A multi-step workflow can partially succeed. No rollback is performed.

See the [technical specification](docs/TECHNICAL_SPEC.md) for action semantics and [contributing guide](CONTRIBUTING.md) for isolated tests and native validation. Licensed under [Apache-2.0](LICENSE).
