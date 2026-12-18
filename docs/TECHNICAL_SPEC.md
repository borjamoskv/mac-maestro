# Runtime and MCP contracts

## Execution

Mac Maestro exposes a Python API and a stdio server. The server uses a process-local runtime and a visual service for the lifetime of the transport. Each semantic call gets an AX backend for a running bundle ID. The Python API requires an explicit backend. The in-memory backend lets tests record requests without operating a desktop.

| Stage | Contract |
| --- | --- |
| Resolve | Require a single live process, refresh the Cocoa run loop and read the appropriate AX window. A fresh snapshot invalidates previously cached element IDs. |
| Select | The AX action matcher requires a complete tree and one enabled, visible match. Supplied fields are compared after trimming and case folding. Other backends keep their weighted scoring. |
| Prepare | Recheck process and element identity, usability, the requested action and foreground state. A dry run skips dispatch. |
| Dispatch | Use AXPress or a single AXValue assignment. A click may succeed even if its caller times out. |
| Observe | Compare foreground process and window. Verify text by read-back. If a click includes a condition, read the bound value again without dispatching more input. |

A role alone can match a unique control. Add a title or description to identify the intended control precisely. The default safety policy recognizes a small set of explicit destructive labels. Callers remain responsible for deciding whether the operation is appropriate.

The stdio server checks its 14 input schemas at startup and reuses a validator per tool. Discovery returns independent copies of these definitions. Each call still validates its own arguments.

For read-only AX waits, `workflow.wait_for(ElementSelector(role="AXStaticText", description="Fixture count", enabled=None))` accepts a visible label even when AXEnabled is missing. The default `enabled=True` selects enabled controls. `enabled=False` selects controls the snapshot reports as disabled, including those with no AXEnabled attribute. Neither option allows an action to press a hidden or disabled control.

Backends with weighted matching rank candidates once per action. If the score falls below the configured threshold, `fallback_exact` requires one visible, enabled match for every selector field across a complete snapshot. Matching a button's role alone cannot override a conflicting title.

## Click verification

The optional `verify` object accepts a nonempty `target` containing any combination of `role`, `title` and `description`. Both `from_value` and `to_value` are required, distinct strings. `timeout_ms` is an integer from 1 to 10,000, defaulting to 2,000.

Each observation traverses the actual dispatch window without changing the action's element cache. It uses the same depth and child limits as a snapshot and rejects incomplete or ambiguous searches. It reads the requested selector fields, children and candidate visibility. Only the unique match needs an AXValue read. The initial semantic action still uses a full snapshot to select the button.

The backend checks the process, window, focus, selector and AX element identity around each value read. If AXWindow was available on the label, losing that association invalidates the observation. Values are compared verbatim. Before a verified AX press the backend rechecks the control's window, usability and advertised action. A visual press also repeats the hit test and compares the control and its labels before consuming the snapshot. A failed precondition blocks dispatch.

The post-dispatch deadline starts after the backend returns. The server reads immediately and waits up to 50 ms between later observations. Each target attribute read uses the smaller of the remaining budget and the configured AX messaging timeout. Expiry stops the traversal. An in-flight native call and the final focus check can still finish later. A late value cannot verify the click. Verification never upgrades a failed or uncertain dispatch. A successful transition establishes an observed UI change. It cannot prove who caused that change or whether a remote service accepted it.

The response adds `verification.reads` including the initial check, `duration_ms` for the overall operation and `observation_ms` for post-dispatch reads and waits. Traces describe the dispatch separately. The top-level `verification_status` includes the optional check. The verification metadata excludes observed field contents.

Concurrent writes, clicks and self-test starts return `action_in_progress` during an MCP click. Existing reads remain available. This coordination applies within one server instance. `MaestroWorkflow.run_with_retry` retries eligible selection failures only before a possible mutation. After an action may have modified the UI, `do_until` spends remaining attempts checking its condition. An intentional repeated action requires a new request.

## Visual observations

ScreenCaptureKit selects one window, scales its longest side to at most 1,600 pixels and omits the cursor and shadow. OCR uses Apple Vision on the local image. `ocr_available=false` distinguishes unavailable OCR from an empty recognition result. `timings_ms` reports capture including PNG encoding and OCR separately.

Window-relative coordinates are in [0, 1) from the top left. The service keeps at most 16 snapshot references for 60 seconds each, retaining the window and image digest. Before dispatch it checks the current window and compares a newly captured PNG. AX hit testing is scoped to the process. A covering window from the same app stops the click. When a different app covers the point, only the AX route is eligible. Direct input requires the startup option, an explicit request and an already focused, exposed target. No global input fallback is attempted.

## Trace comparison

`mac-maestro-diff` reads two UTF-8 files locally. The command never calls `MacMaestro.run` or `ReplayEngine.replay`. Python callers can use `read_trace(text)` from `mac_maestro.trace_diff` and `TraceDiffEngine().compare(before, after, require_verified=True)` from `mac_maestro.replay`.

- Inputs can be `RunTrace` JSON or NDJSON, an MCP click's `structuredContent`, a tool result containing that object, or a `mac-maestro.moskvbot.trace.v1` envelope. For an envelope, the reader checks the payload hash and compares the embedded trace. The hash checks consistency only. It cannot identify the writer.
- NDJSON contains a `trace_start` header with run metadata, candidates and an event count, followed by one object per event and a `trace_end` footer. The footer must agree with the header. Legacy files lack a count, so a missing middle event may go undetected. The reader recovers older rankings when `emit_candidates` events contain them.
- Both the overall outcome and individual events matter. A verified click can have an unverified dispatch event followed by a successful top-level check. A dry run and a dispatch differ even if both resolved the same selector. Read counts and timing differences do not affect the result.
- Comparison uses action order, kind, recorded arguments, role, subrole, title, description, element path and ranked candidates. For IDs of the form `bundle:generation:root/0/1`, it ignores the generation only if both runs contain a snapshot of that bundle. Mutable field values and focus flags are excluded. A confidence difference of at least 0.05 is low severity and at least 0.20 is high.
- Exit code `0` allows only absent or low-severity differences. Code `1` signals a material difference. With `--require-verified`, either run being a preview, failing or lacking a verified outcome also returns `1`. Code `2` signals a usage or input error.

The CLI reports static messages and outcome summaries. It prints selected action error codes such as `verification_timeout` and substitutes `other` for unfamiliar codes. Keep the source files and raw Python findings private. A comparison can only cover recorded evidence. A compact visual result usually has no control identity (`has_match_identity: false`), and a typing event records length without the submitted text. Even a verified comparison cannot establish that two such targets or strings were identical.

## Diagnostics

`get_runtime_status` reports process identity, permissions, focus observability, the active diagnostic job and local recovery guidance. The source fingerprint covers packaged Python and Swift files. A mismatch or missing startup fingerprint blocks the self-test until a reliable new server instance is started.

`run_background_self_test` returns a run ID. The default variant verifies a write and a counter increment. The visual variant recognizes Increment on a private nonactivating panel and checks the counter independently. Repeated starts with the same mode reuse the active job. A different mode is rejected while a job runs. The job has a 120-second deadline plus up to eight seconds for cleanup. The disposable panel expires independently after 150 seconds.

Poll `get_background_self_test_result` with that ID. A successful query may report a failed job. Check `status`, the individual checks and `cleanup.status`. Cancellation through `cancel_background_self_test` is idempotent and preserves cleanup. Only the matching private app can be terminated. Reports remain in a private temporary directory and are queryable by ID only during the originating server's lifetime.
