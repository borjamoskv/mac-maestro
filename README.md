# Mac Maestro

Mac Maestro is an alpha Python library for automating macOS apps through Accessibility. Find the **Save** button by its role and title, preview the match, then inspect the trace to see why it matched.

**Python 3.11+** · [Release v0.2.1](https://github.com/borjamoskv/mac-maestro/releases/tag/v0.2.1) · [Technical specification](docs/TECHNICAL_SPEC.md) · [Apache 2.0](LICENSE)

## Try a click in memory

The example uses a simulated button. It needs no running app, PyObjC or Accessibility permission. In an empty directory, run the following in Bash or Zsh.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install https://github.com/borjamoskv/mac-maestro/archive/refs/tags/v0.2.1.zip
python -m pip check
```

Paste this block into the same terminal. The first run finds the button without clicking. The second records a click in memory.

```bash
python - <<'PY'
from mac_maestro import AXNodeSnapshot, ClickAction, MacMaestro
from mac_maestro.backends.mock import MockBackend

button = AXNodeSnapshot(element_id="save", role="AXButton", title="Save")
backend = MockBackend(button)
app = MacMaestro(bundle_id="example.editor", backend=backend, min_confidence=0.55)
actions = [ClickAction(role="AXButton", title="Save")]

preview = app.run(actions, dry_run=True)
assert preview.ok, preview.error
assert backend.executed == []
match = next(event for event in preview.events if event.phase == "match")
hit = match.payload
print(hit["element_id"], hit["confidence"], hit["reasons"])

trace = app.run(actions)
assert trace.ok, trace.error
assert backend.executed == [{"kind": "click", "element_id": "save"}]
print(backend.executed)
PY
```

Expected output

```text
save 0.55 ['role:exact', 'title:exact']
[{'kind': 'click', 'element_id': 'save'}]
```

**Why 0.55?** The [matcher](src/mac_maestro/matcher.py) adds `0.30` for the role and `0.25` for the title. The default threshold is zero, so a role alone can match. This example requires both fields.

Try changing `Save` to `Export` in `ClickAction` only. The preview assertion stops the example before the mock click and shows the remaining score of `0.30`.

## Read the trace

| Question | Where to look |
| --- | --- |
| Did the run finish? | `trace.ok` and `trace.error` |
| Which element matched? | The `match` event contains the element ID, score and reasons. |
| Did the preview execute an action? | `preview.dry_run` records the mode. The example also checks `backend.executed`. |
| How can I export the result? | `trace.to_json()` returns the full run. `trace.to_ndjson()` wraps event lines in start and end records. |

A dry run reads the current UI. If the first step would open a dialog, preview its controls only after the dialog exists. A failed sequence can leave earlier actions in effect. Check the current state before retrying.

## Connect to a macOS app

For the tagged release, install the native adapter in the same environment.

```bash
python -m pip install "mac-maestro[macos] @ https://github.com/borjamoskv/mac-maestro/archive/refs/tags/v0.2.1.zip"
python -c "from mac_maestro.backends import AXBackend; print(AXBackend.__name__)"
```

Importing `AXBackend` checks the installation. To use it, open the target app and pass the target app’s bundle ID and an `AXBackend` instance to `MacMaestro`. The app must expose the control through Accessibility. Labels can vary by language.

- Only grant Accessibility access to a trusted host when you intend to automate a real app. Use **System Settings → Privacy & Security → Accessibility**.
- Start with a snapshot and `dry_run=True`. Some native operations use mouse or keyboard events that can affect the focused window. A bundle ID alone does not isolate input.
- The [default policy](src/mac_maestro/safety.py) blocks a short list of exact titles and limits text length. Review actions separately, and remove private UI data before sharing traces.

## Choose a revision

The example above works with both the tag and the current development branch. They share the package version `0.2.1`, so record the Git revision when reporting a result.

| Source | Available actions |
| --- | --- |
| [v0.2.1](https://github.com/borjamoskv/mac-maestro/tree/v0.2.1) | Click, type text and press keys. |
| [main](src/mac_maestro/models.py) | Also double-click, right-click, hover and scroll. |

**MCP compatibility.** Use the Python API for this walkthrough. With `mcp==2.3.0`, importing the [server](src/mac_maestro/mcp_server.py) fails at `server.list_tools`. The example exercises the Python runtime only.

## Develop locally

Use a separate checkout and environment. These commands exclude the live test that opens TextEdit and can type into the focused application.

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

> Read AGENTS.md and inspect the checked-out revision and dependencies. Use a fresh Python 3.11+ environment and install the development dependencies. Run the in-memory example, check dependencies and run the test selection above. Report the revision, Python version, pass count, skips and exclusions. Stop on failure. Leave Accessibility permissions and running applications untouched.

</details>

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Backend protocol](src/mac_maestro/backends/protocol.py)
