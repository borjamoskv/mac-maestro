"""Resolve a simulated Play button and inspect the action trace without audio output."""

from mac_maestro import AXNodeSnapshot, ClickAction, ElementSelector, MacMaestro, MaestroWorkflow
from mac_maestro.backends.mock import MockBackend


def main() -> None:
    backend = MockBackend(
        AXNodeSnapshot(
            element_id="window",
            role="AXWindow",
            children=[
                AXNodeSnapshot(element_id="play", role="AXButton", title="Play"),
                AXNodeSnapshot(element_id="pause", role="AXButton", title="Pause"),
            ],
        )
    )
    app = MacMaestro("test.macmaestro.music", backend=backend)
    selector = ElementSelector(role="AXButton", title="Play")
    button = MaestroWorkflow(app).wait_for(selector)
    assert button.element_id == "play"
    action = ClickAction(**selector.model_dump())
    assert app.run([action], dry_run=True).ok and not backend.executed
    trace = app.run([action])
    assert trace.ok and backend.executed == [{"kind": "click", "element_id": "play"}]
    print(trace.to_json())


if __name__ == "__main__":
    main()
