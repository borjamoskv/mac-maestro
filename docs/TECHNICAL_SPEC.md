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

## Click verification

The optional `verify` object accepts a nonempty `target` containing any combination of `role`, `title` and `description`. Both `from_value` and `to_value` are required, distinct strings. `timeout_ms` is an integer from 1 to 10,000, defaulting to 2,000.

The backend reads a unique visible AX value inside the actual dispatch window. A static text label can be readable without being enabled for input. A separate observer preserves the action's element cache. Each observation checks the process, window, focus, selector uniqueness and AX element identity. The two values are compared verbatim. Missing or ambiguous initial controls block the action. The precondition is checked before a visual snapshot is consumed.

The post-dispatch deadline starts after the backend returns. The server reads immediately and waits up to 50 ms between later observations. Each synchronous AX operation must return before cancellation or a deadline can take effect. Verification never upgrades a failed or uncertain dispatch. A successful transition establishes an observed UI change. It cannot prove who caused that change or whether a remote service accepted it.

The response adds `verification.reads` including the initial check, `duration_ms` for the overall operation and `observation_ms` for post-dispatch reads and waits. Traces describe the dispatch separately. The top-level `verification_status` includes the optional check. The verification metadata excludes observed field contents.

Concurrent writes, clicks and self-test starts return `action_in_progress` during an MCP click. Existing reads remain available. This coordination applies within one server instance. `MaestroWorkflow.run_with_retry` retries eligible selection failures only before a possible mutation. After an action may have modified the UI, `do_until` spends remaining attempts checking its condition. An intentional repeated action requires a new request.

## Visual observations

ScreenCaptureKit selects one window, scales its longest side to at most 1,600 pixels and omits the cursor and shadow. OCR uses Apple Vision on the local image. `ocr_available=false` distinguishes unavailable OCR from an empty recognition result. `timings_ms` reports capture including PNG encoding and OCR separately.

Window-relative coordinates are in [0, 1) from the top left. The service keeps at most 16 snapshot references for 60 seconds each, retaining the window and image digest. Before dispatch it checks the current window and compares a newly captured PNG. AX hit testing is scoped to the process. A covering window from the same app stops the click. When a different app covers the point, only the AX route is eligible. Direct input requires the startup option, an explicit request and an already focused, exposed target. No global input fallback is attempted.

## Diagnostics

`get_runtime_status` reports process identity, permissions, focus observability, the active diagnostic job and local recovery guidance. The source fingerprint covers packaged Python and Swift files. A mismatch or missing startup fingerprint blocks the self-test until a reliable new server instance is started.

`run_background_self_test` returns a run ID. The default variant verifies a write and a counter increment. The visual variant recognizes Increment on a private nonactivating panel and checks the counter independently. Repeated starts with the same mode reuse the active job. A different mode is rejected while a job runs. The job has a 120-second deadline plus up to eight seconds for cleanup. The disposable panel expires independently after 150 seconds.

Poll `get_background_self_test_result` with that ID. A successful query may report a failed job. Check `status`, the individual checks and `cleanup.status`. Cancellation through `cancel_background_self_test` is idempotent and preserves cleanup. Only the matching private app can be terminated. Reports remain in a private temporary directory and are queryable by ID only during the originating server's lifetime.
