"""Preview a selector in memory or inspect an already running TextEdit instance."""

import argparse

from mac_maestro import AXNodeSnapshot, ElementSelector, MacMaestro, TypeAction
from mac_maestro.backends.mock import MockBackend


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspect", action="store_true", help="Read the live AX tree of TextEdit")
    options = parser.parse_args()
    if options.inspect:
        from mac_maestro.backends.ax import AXBackend

        app = MacMaestro("com.apple.TextEdit", backend=AXBackend())
    else:
        mock = MockBackend(AXNodeSnapshot(element_id="body", role="AXTextArea"))
        app = MacMaestro("test.macmaestro.document", backend=mock)
    action = TypeAction(target=ElementSelector(role="AXTextArea"), text="Preview")
    trace = app.run([action], dry_run=True)
    if not trace.ok:
        raise SystemExit(trace.error_code or "Preview failed")
    assert trace.dry_run and not trace.may_have_modified
    print("Selector resolved. No text was written.")


if __name__ == "__main__":
    main()
