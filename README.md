# mac-maestro

macOS automation with strict background execution by default. Mac Maestro reads
the accessibility tree, invokes advertised `AXPress` actions, and writes text
through `AXValue`. It can also inspect a single on-screen window using a screenshot
and local OCR. It preserves explicit control over app focus and permission prompts.

## Supported operations

| MCP tool | Behavior |
| --- | --- |
| `get_runtime_status` | Reads this server's identity, package version, source fingerprint, permissions and focus availability. Optional `bundle_id` checks only the running process. |
| `run_background_self_test` | Starts a job against a private, disposable test panel; takes no arguments. |
| `cancel_background_self_test` | Cancels only the private job named by `run_id`, preserving fixture cleanup. |
| `get_background_self_test_result` | Reads a job by `run_id`, including its local JSON report path. |
| `get_ui_snapshot` | Reads the target window and exposes `actions`, `value_settable`, and `truncated` metadata. |
| `click_element` | Requires one exact selector match and advertised `AXPress`; no coordinate fallback. |
| `type_in_app` | Requires one exact target; writes once and verifies by reading the value back. |
| `get_visual_snapshot` | Returns the selected window as a PNG plus the text recognized locally by Apple Vision. |
| `click_visual_target` | Uses accessibility hit testing and advertised `AXPress` by default. An opt-in foreground method supports controls without an AX action. |
| `press_key`, `double_click_element`, `right_click_element`, `hover_element`, `scroll_in_app` | Retained for client compatibility; return `unsupported_in_background`. |

The target app must already be running. Accessibility permission is required for
AX inspection and all mutations. Mutations require a single running instance and
a known foreground state. Semantic actions also require a complete AX snapshot
and a unique selector. Refreshing the snapshot invalidates its element IDs.

Each supplied selector field must match (case-insensitive, outer whitespace ignored).
A matching role alone cannot override a mismatching title. The strict backend uses
unique exact matching; confidence is selector coverage, not a success probability.
Other backends retain their existing weighted matcher.

## When to use a screenshot

Start with `get_ui_snapshot`. If a control is missing or unlabeled, the tree is
truncated, or the task depends on layout, icons, a canvas or a custom toolbar, call
`get_visual_snapshot` with the app's `bundle_id`. If it returns `choose_window`,
select the intended `window_id` from the result and call it again. The screenshot
stays scoped to that window. `text` contains OCR detections and bounding boxes
normalized to the top-left of the PNG. `ocr_available` distinguishes a Vision
failure from an image in which Vision found no text.

Use the screenshot to choose a point and pass its normalized `x` and `y` in
`[0, 1)` with the returned `snapshot_id` to `click_visual_target`. The default
method uses the exact element under the point when it belongs to that window and
advertises `AXPress`. The snapshot expires in 60 seconds and permits one dispatch.
If the window moves, another window covers the point, or the image changes, get
a fresh screenshot and select the point again.

For a control that exposes no `AXPress`, `method: "foreground"` is available when
the server starts with `MAC_MAESTRO_ALLOW_FOREGROUND_CLICK=1`. It requires the
exact target window to be already focused and sends the click to the target
process. Inspect the resulting application state before considering another action.
The server asks macOS to post the event directly to that process and checks the
focused window before and after dispatch.

Visual capture requires macOS 14 or later, Swift command-line tools and existing
Screen Recording permission for the local MCP host. The first capture compiles
the Swift helper and caches the executable in a private temporary directory.
The server returns a structured error if the permission is unavailable, without
requesting it. The requesting MCP client receives the screenshot and OCR data.

## Focus and verification

The backend checks the foreground application and window before and after each
mutation, after text read-back (including failed read-back), and across actions in a
sequence. Each observation verifies that the window belongs to the foreground
process and rejects a window change during that observation. If focus changes, execution stops without
restoring it or retrying. A target application can activate itself in response to
`AXPress`; this check detects that change but cannot prevent the first change or
prove that no transient change occurred between observations.

MCP results include the same JSON as text and `structuredContent`. Rejections and
action failures set `isError: true`. Successful diagnostic queries keep
`isError: false`, including reports of a blocked or failed test; inspect `status`.
Invalid arguments and unknown run IDs return `isError: true`. Run traces retain `ok` and add:

- `error_code`: machine-readable reason, or `null` on success.
- `verification_status`: `verified`, `unverified`, `failed`, or `not_applicable`.
- `may_have_modified`: true if an action was dispatched or an earlier action in the
  sequence may have changed state. This is not evidence of functional success.

A successful write is `verified` only after exact read-back. A successful click is
`unverified`: AX accepting a click does not prove that saving, sending, or another
business operation completed. Failed or timed-out dispatches may still have acted;
reconcile the actual app state instead of repeating them. Workflow retries stop on
possible mutation, focus errors, and unsupported operations. Native focus comparison
failures also produce structured errors with possible mutation retained. Configured
timeouts and delays must be finite; NaN and infinity are rejected before native calls.
Dry runs never mutate
and do not claim functional verification.

## Usage

See [EXAMPLES.md](EXAMPLES.md) for targeted Python and MCP examples. The existing
`mac-maestro-mcp` entry point starts the stdio server. This change does not modify
client configuration or restart already-running server processes.

## Runtime diagnosis and background self-test

Call `get_runtime_status({})` on the connected MCP server to inspect that process.
Its package version also appears during MCP initialization. The server records an
instance ID, PID, start time and SHA-256 fingerprints of the package's Python and
Swift source files. `matches_startup` compares the files currently on disk with
those recorded at startup. This is a source fingerprint, **not code attestation**
and not proof that a different process has loaded those files. If source files
cannot be read at startup or during inspection, diagnostics remain available with
`source_unavailable`; self-tests stay blocked. Reading the files successfully later
does not retroactively establish the missing startup fingerprint.

Call `run_background_self_test({})`, then poll
`get_background_self_test_result({"run_id": "<returned ID>"})`. The job returns
immediately and reports `running`, `passed`, `failed`, `blocked` or `interrupted`.
Repeated starts reuse the active job. Click and write tools return
`self_test_in_progress` while it runs; reads and diagnostics remain available.
To stop a job without disconnecting, call
`cancel_background_self_test({"run_id": "<returned ID>"})`. Cancellation is
idempotent: repeating it does not interrupt cleanup or alter a finished report.
The response records `cancellation_requested` and `cancellation_reason`; keep polling
until the status is `interrupted`. If the job had already finished, its original
terminal status is preserved. The mutation guard stays active until cleanup ends,
and the server remains available for another test. Unknown run IDs are errors.
Closing the MCP transport also cancels the job and attempts bounded cleanup.

Use `run_background_self_test({"visual": true})` to test the window PNG, recognize
the fixture's Increment button with local OCR, press it via accessibility hit
testing and verify the counter moves from 0 to 1. It needs existing Screen
Recording permission and an unobscured button. The test keeps the panel behind
the active window and stops if it cannot observe the same foreground window.

The job checks existing permissions and focus without prompting, compiles the
packaged Swift fixture in a private temporary directory, checks focus again, and
launches only that fixture with `open -g -n`. It uses the production action logic
to verify a text assignment and the counter transition from 0 to 1. It checks
focus after launch, actions and cleanup, and stops on uncertainty without retries
or focus restoration. Only the fixture's unique bundle ID, matching PID and
executable path authorize its termination. The panel also expires after 30 seconds.
A failed cleanup cannot produce `passed`.

Compilation is limited to 90 seconds; the test has a 120-second deadline followed
by at most 8 seconds of cleanup. An in-flight synchronous AX call must return before
a deadline or cancellation can be acted on; the backend bounds individual AX
message waits. The worker yields between operations to service MCP requests and
checks focus again before launch, writing or clicking. Configured test deadlines
must be finite and positive.
Reports and compiler/launcher logs remain in the private temporary directory.
The JSON contains checks, failures, cleanup and source identity, without titles or
contents from unrelated applications. Its `actions` entries preserve each write or
click outcome, including uncertainty after an interrupted dispatch. The report's
`may_have_modified` flag accumulates possible UI mutations to the fixture; a later
failure cannot erase an earlier write. Completed checks are retained even if the
next step fails. `cleanup` describes fixture closure independently of final focus
and source checks, which can still cause the overall test to fail. Unexpected
cleanup failures always leave a terminal cleanup result.
Run IDs remain queryable only in the server instance that created them. Saved JSON
remains readable until temporary files are removed by the host.

After updating an already-running installation, reconnect the MCP server to expose
the new tools. A test run from another Python process does not verify the connected
server's permissions or behavior.

## Tests

Run `python -m pytest tests -q` in a development environment with pytest and the
macOS optional dependencies installed. The normal suite uses isolated test doubles
and an MCP stdio client; it never opens or types into a user application. AX tests
require the optional PyObjC dependencies; they skip when those are unavailable.

The native fixture test is separate and opt-in:

```sh
MAC_MAESTRO_NATIVE_TESTS=1 python -m pytest tests/test_native_background.py -q
```

It compiles [a dedicated non-activating test panel](src/mac_maestro/fixtures/BackgroundFixture.swift),
launches it with `open -g`, checks a text write and button counter, and terminates only
that fixture. It requires Swift, existing Accessibility permission, and an observable
foreground window. Missing prerequisites are reported as skips, not passing native
coverage. It aborts if the foreground changes; no automatic focus restoration occurs.
