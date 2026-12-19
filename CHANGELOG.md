# Changelog

## 0.4.0a1 · Unreleased

- Add a dedicated offline process with a native macOS review panel, a bounded command catalog, an in-memory demo and a private native fixture.
- Transcribe a short local WAV or microphone recording through whisper.cpp. Select a saved alias with optional in-process Qwen3 on MLX.
- Require an exact local policy and per-step confirmation for custom workflows. Check an optional Apple Vision precondition, then verify the AXValue change without resending the press.
- Add an optional local CORTEX-PERSIST adapter for minimal approval and outcome receipts, history and verification.
- Refuse to start the local command if its native network restriction cannot be installed and checked. Keep the existing 14 MCP tools separate.

## 0.3.0

- Run the MCP server through the installed console script. Report the package version, source identity, macOS permission state and recovery guidance.
- Inspect one window using ScreenCaptureKit and Apple Vision. Bind each visual click to a recent snapshot and its original process.
- Verify a requested AXValue transition with the optional `verify` parameter on semantic and visual clicks. Poll the observation without repeating a possible mutation.
- Recheck button identity after the precondition, bound the observation traversal by the remaining time and read the value of the unique match only.
- Honor explicit state filters in AX waits and actions. Use `enabled=None` to wait for a visible static label.
- Score weighted candidates once and require a unique match for all supplied fields under `fallback_exact`.
- Reuse validated MCP schemas across calls and isolate tool discovery responses.
- Exercise text, AXPress, window capture and OCR in a private nonactivating test panel. Support cancellation and local diagnostic reports.
- Require explicit, unique AX targets. Writes use AXValue with read-back. Keep legacy raw input tools discoverable and return `unsupported_in_background` on the strict backend.
- Preserve the original action uncertainty and error codes across workflow waits and failed verification.
- Compare saved JSON, NDJSON and MCP click results offline with `mac-maestro-diff`. Detect changes in verification, possible writes, target identity and candidate rankings. Use `--require-verified` to require two successful verified runs.
- Round-trip ranked candidates in NDJSON, check the event count on import and recover older rankings from `emit_candidates` events when available.

### Upgrading from 0.2.1

Update the environment containing `mac-maestro-mcp` and reconnect its host. The server uses the 1.x MCP SDK. Replace untargeted typing and global key sequences with explicit selectors and advertised AX actions. Direct visual input is disabled unless explicitly enabled at server startup.
