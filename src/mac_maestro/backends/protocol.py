from typing import Protocol

from ..models import (
    ActionOutcome,
    AXNodeSnapshot,
    ElementMatch,
    PressAction,
    ScrollAction,
    TypeAction,
)


class BackendProtocol(Protocol):
    def snapshot(self, bundle_id: str) -> AXNodeSnapshot: ...

    def click(self, match: ElementMatch) -> ActionOutcome | None: ...

    def double_click(self, match: ElementMatch) -> ActionOutcome | None: ...

    def right_click(self, match: ElementMatch) -> ActionOutcome | None: ...

    def hover(self, match: ElementMatch) -> ActionOutcome | None: ...

    def type_text(self, action: TypeAction, match: ElementMatch | None) -> ActionOutcome | None: ...

    def press(self, action: PressAction) -> ActionOutcome | None: ...

    def scroll(self, action: ScrollAction, match: ElementMatch | None) -> ActionOutcome | None: ...
