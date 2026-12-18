# Examples

## Preview a click without touching the desktop

This Python example uses a fake button. A dry run resolves the selector and records a trace. The second run records one call in memory.

```python
from mac_maestro import AXNodeSnapshot, ClickAction, MacMaestro
from mac_maestro.backends.mock import MockBackend

root = AXNodeSnapshot(element_id="new", role="AXButton", title="New Document")
backend = MockBackend(root)
app = MacMaestro("test.macmaestro.document", backend=backend)
actions = [ClickAction(role="AXButton", title="New Document")]
preview = app.run(actions, dry_run=True)
assert preview.ok and not backend.executed
result = app.run(actions)
assert result.ok and backend.executed == [{"kind": "click", "element_id": "new"}]
```

[Text entry](examples/demo_textedit.py), [music controls](examples/music_control.py) and [selector preview](examples/textedit_ax.py) use simulated controls by default. Only `python examples/textedit_ax.py --inspect` reads a live TextEdit window. It needs an already running instance and existing Accessibility permission. It does not open a document or write text.

## Compare saved runs

Continue the in-memory example above. Save the preview and the simulated dispatch to two files in a temporary directory.

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from mac_maestro import RunTrace
from mac_maestro.trace_diff import main

with TemporaryDirectory() as folder:
    before = Path(folder) / "preview.json"
    after = Path(folder) / "dispatch.ndjson"
    before.write_text(preview.to_json(), encoding="utf-8")
    after.write_text(result.to_ndjson(), encoding="utf-8")
    assert RunTrace.from_ndjson(after.read_text(encoding="utf-8")) == result
    status = main([str(before), str(after)])
    assert status == 1
    assert len(backend.executed) == 1
```

The report includes `dry_run_mismatch`. The preview performed no write. The mock backend recorded one call with an `unverified` outcome. Comparing the files leaves that count at one.

For two saved MCP click responses, run `mac-maestro-diff --require-verified first.json second.json`. The command accepts either the full tool result with `structuredContent` or just that object. Variations in timing and read counts are expected. Losing the verification check or switching the visual input method is a material change.

## Verify an MCP click

Start by calling `get_ui_snapshot` with the intended app's bundle ID. Select the button and a separate, readable value in the same window. These are illustrative arguments for an app that exposes an Increment button and a count label. The actual private test panel is managed by `run_background_self_test`.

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

Pass these arguments to `click_element`. The two values must be different strings. A mismatched starting value stops the click. A delayed update leads to further reads of the original window. A timeout after dispatch means you should inspect the state before deciding what to do next.

## Use OCR when the button is missing from the AX tree

1. Call `get_visual_snapshot` with the bundle ID. If the result is `choose_window`, repeat with the intended `window_id`.
2. Find exactly one matching label in `text`. For a region, use its center at `x + width / 2` and `y + height / 2`. Both coordinates are normalized from the top left. Inspect the PNG if the location is uncertain.
3. Pass the snapshot ID, the computed point and optionally the same `verify` condition to `click_visual_target`. These sample coordinates are illustrative.

```json
{
  "snapshot_id": "<ID from this server>",
  "x": 0.30,
  "y": 0.56,
  "method": "accessibility",
  "verify": {
    "target": {"description": "Fixture count"},
    "from_value": "0",
    "to_value": "1"
  }
}
```

The observation requires a readable AX value, even if the click location came from OCR. When no such value exists, omit `verify` and inspect the app separately. A difference between images alone cannot establish what the action accomplished.

## Replace text in one field

For MCP `type_in_app`, select one editable element and set `clear_first` explicitly.

```json
{
  "bundle_id": "test.macmaestro.counter",
  "role": "AXTextField",
  "description": "Fixture value",
  "text": "Example",
  "clear_first": true
}
```

Python `TypeAction` defaults to appending. The MCP default is replacement. Both compute the final value before one AX assignment and check it by reading the field back. A successful read-back confirms the field value. Saving still requires its own verification.
