# Targeted background operations

Use an already-running app you intend to modify. Inspect its snapshot first and
choose unique selectors from the reported attributes. These examples use a fixture
bundle; replace it with the intended application.

```python
from mac_maestro import ClickAction, ElementSelector, MacMaestro, TypeAction
from mac_maestro.backends.ax import AXBackend

backend = AXBackend()
maestro = MacMaestro("test.macmaestro.fixture", backend=backend)
snapshot = backend.snapshot(maestro.bundle_id)
print(snapshot.model_dump_json(indent=2))

trace = maestro.run([
    TypeAction(
        target=ElementSelector(role="AXTextField", title="Name"),
        text="Example",
        clear_first=True,
    ),
])
print(trace.model_dump_json(indent=2))
assert trace.ok and trace.verification_status == "verified"

# AX acceptance is reported separately from the application-level outcome.
trace = maestro.run([ClickAction(role="AXButton", title="Save")])
print(trace.model_dump_json(indent=2))
```

The Python `TypeAction` default is append (`clear_first=False`). The MCP tool retains
its existing replacement default (`clear_first=True`). Both compute the final text
and set `AXValue` once; neither clears first with a separate operation.

MCP arguments for a targeted write:

```json
{
  "bundle_id": "test.macmaestro.fixture",
  "role": "AXTextField",
  "title": "Name",
  "text": "Example",
  "clear_first": true
}
```

At least one of `role`, `title`, or `description` is required, and it must uniquely
identify the target. An empty selector or an uneditable target is rejected.

For a read-only selection preview, use `maestro.run(actions, dry_run=True)`. The
preview resolves selectors but does not promise that the later action will succeed.
Raw keys, hover, double click, right click, and scroll are unavailable in this strict
backend. See [README.md](README.md) for error and verification semantics.
