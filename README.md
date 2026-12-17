# Mac Maestro

Automate macOS apps from Python using the names and roles of controls in the Accessibility tree. Preview which button a script would click, inspect why it matched and see which actions ran before an error.

**Alpha** · **Python 3.11+** · [Source](src/mac_maestro) · [Tests](tests) · [Technical notes](docs/TECHNICAL_SPEC.md) · [License](LICENSE)

## Try it without a Mac

This example uses an in-memory copy of a **Save** button. It needs no running app, desktop permissions or model API key. Start in an empty directory using Bash or Zsh.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install https://github.com/borjamoskv/mac-maestro/archive/refs/tags/v0.2.1.zip
python -m pip check
```

Paste the next block into the same terminal. It previews **Save**, records one simulated click, then shows what happens when the same app is asked to click **Export**.

```bash
python - <<'PY'
from mac_maestro import AXNodeSnapshot, ClickAction, MacMaestro
from mac_maestro.backends.mock import MockBackend

button = AXNodeSnapshot(element_id="save", role="AXButton", title="Save")
backend = MockBackend(button)
app = MacMaestro(bundle_id="example.editor", backend=backend, min_confidence=0.55)
save = ClickAction(role="AXButton", title="Save")
export = ClickAction(role="AXButton", title="Export")

preview = app.run([save], dry_run=True)
assert preview.ok and preview.dry_run, preview.error
assert backend.executed == []
hit = next(e.payload for e in preview.events if e.phase == "match")
print("Preview", hit["element_id"], hit["confidence"], hit["reasons"])

run = app.run([save], dry_run=False)
assert run.ok, run.error
assert backend.executed == [{"kind": "click", "element_id": "save"}]
print("Recorded", backend.executed)

rejected = app.run([export], dry_run=True)
assert not rejected.ok and "below min_confidence" in (rejected.error or "")
print("Export", rejected.error)
PY
```

Expected output

```text
Preview save 0.55 ['role:exact', 'title:exact']
Recorded [{'kind': 'click', 'element_id': 'save'}]
Export Best match score 0.30 is below min_confidence=0.55. 1 candidate(s) found.
```

The [matcher](src/mac_maestro/matcher.py) adds 0.30 for the role and 0.25 for the title. **Export** only matches the role. The default threshold of zero would allow that partial match. For this two-field selector, `min_confidence=0.55` with the default `abort` policy requires both fields. The score measures how much of the selector matched.

## What happens if a step fails?

A failed sequence can leave earlier clicks in effect. Run this second example in the same environment. Its fresh mock contains **Save** and no **Export** button.

```bash
python - <<'PY'
from mac_maestro import AXNodeSnapshot, ClickAction, MacMaestro
from mac_maestro.backends.mock import MockBackend

backend = MockBackend(AXNodeSnapshot(element_id="save", role="AXButton", title="Save"))
app = MacMaestro(bundle_id="example.editor", backend=backend, min_confidence=0.55)
actions = [ClickAction(role="AXButton", title=t) for t in ("Save", "Export")]
trace = app.run(actions)
assert not trace.ok and "below min_confidence" in (trace.error or "")
assert backend.executed == [{"kind": "click", "element_id": "save"}]
assert trace.events[-1].phase == "error" and trace.events[-1].action_index == 1
print("Save ran once. Export stopped. Check state before retrying.")
PY
```

**Check the app before retrying.** Replaying the whole sequence would click Save a second time. After a live click, verify the expected change in the app, such as a new document appearing.

## Read a trace

| Question | Where to look |
| --- | --- |
| Did the run finish? | `trace.ok` and `trace.error` |
| Which step failed? | The `error` event carries a zero-based `action_index`. |
| Why did a control match? | For a successful click, the `match` event includes the ID, score and reasons. A threshold rejection records the score, threshold and candidates. |
| Did the preview issue a click? | `dry_run=True` skips the click. An `execute` event can describe a skipped step. The mock records actual calls in `backend.executed`. |
| Can I export the run? | `trace.to_json()` returns the full trace. `trace.to_ndjson()` returns a string of event lines with start and end records. |

A preview reads the current interface and rechecks the match on each run. If the first step opens a dialog, preview its controls after the dialog exists. Inspect traces locally before sharing them. Matched nodes can include private titles, values and child elements.

## Connect to a macOS app

For the tagged release, install the native adapter in the same environment.

```bash
python -m pip install "mac-maestro[macos] @ https://github.com/borjamoskv/mac-maestro/archive/refs/tags/v0.2.1.zip"
python -c "from mac_maestro.backends import AXBackend; print(AXBackend.__name__)"
```

The import checks whether Python can load the backend. For a live snapshot, open the target app and pass its bundle ID and an `AXBackend` instance to `MacMaestro`. The app must expose its controls through Accessibility. Use the labels in the app’s current language.

- Only grant Accessibility access to a trusted host when you intend to automate a real app. Use **System Settings → Privacy & Security → Accessibility**.
- Set `dry_run=True` explicitly. The default is `False`. Even a preview can prompt for Accessibility access. To suppress the prompt, use `AXBackend(AXBackendConfig(prompt_for_access=False))` after importing both classes from `mac_maestro.backends`. A snapshot still requires permission.
- Test in a disposable document. Some native operations fall back to mouse or keyboard events in the focused window. With `clear_first=True`, the typing fallback can select and delete the contents of the focused field.
- For clicks, the [default policy](src/mac_maestro/safety.py) checks the requested title or search text against a short list of English labels. A role-only selector can still reach a destructive control. Inspect the match before acting.

## Choose a revision

The examples cover the tagged release and the development code at [448272c](https://github.com/borjamoskv/mac-maestro/tree/448272caed9163e16540d08178a014f577206295). They share the package version `0.2.1`, so record the Git revision when reporting a result.

| Source | Available actions |
| --- | --- |
| [v0.2.1](https://github.com/borjamoskv/mac-maestro/tree/v0.2.1) | Click, type text and press keys. |
| [Development checkout](src/mac_maestro/models.py) | Also double-click, right-click, hover and scroll. |

**MCP compatibility.** The [MCP adapter](src/mac_maestro/mcp_server.py) fails to import with `mcp==2.3.0` at `server.list_tools`. The adapter’s factory also omits the required `backend` argument. Use the Python API with an explicit backend for these revisions.

## Develop locally

Use a new terminal for the development checkout and its virtual environment. The test command excludes the live test that opens TextEdit and can type into the focused application.

```bash
git clone https://github.com/borjamoskv/mac-maestro.git
cd mac-maestro
git rev-parse HEAD
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pip check
python -m pytest -q -rs -k 'not test_ax_snapshot_click_and_type'
```

<details>
<summary>Install with a coding agent</summary>

> Read AGENTS.md and inspect the checked-out revision and dependencies. Use a fresh Python 3.11+ environment and install the development dependencies. Run both in-memory examples, check dependencies and run the test selection above. Report the revision, Python version, pass count, skips and exclusions. Stop on failure. Leave Accessibility permissions and running applications untouched.

</details>

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Backend protocol](src/mac_maestro/backends/protocol.py)
