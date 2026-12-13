"""Simulate a text assignment in memory, without launching TextEdit."""

from mac_maestro import AXNodeSnapshot, ElementSelector, MacMaestro, TypeAction
from mac_maestro.backends.mock import MockBackend


def main() -> None:
    backend = MockBackend(AXNodeSnapshot(element_id="body", role="AXTextArea", title="Body"))
    app = MacMaestro("test.macmaestro.document", backend=backend)
    action = TypeAction(
        target=ElementSelector(role="AXTextArea", title="Body"), text="Hello", clear_first=True
    )
    preview = app.run([action], dry_run=True)
    assert preview.ok and not backend.executed
    result = app.run([action])
    assert result.ok and backend.executed == [
        {"kind": "type", "text": "Hello", "element_id": "body"}
    ]
    print("Mock text assignment recorded once.")


if __name__ == "__main__":
    main()
