from types import SimpleNamespace

import Quartz

import mac_maestro.backends.ax as ax
from mac_maestro import MacMaestro
from mac_maestro.matcher import find_exact_match
from mac_maestro.models import ElementSelector


class Harness:
    def __init__(self, patch):
        def forbidden(*args, **kwargs):
            raise AssertionError("A test attempted global input.")

        for name in (
            "CGEventPost",
            "CGEventPostToPid",
            "CGEventCreateMouseEvent",
            "CGEventCreateKeyboardEvent",
        ):
            patch(Quartz, name, forbidden)
            if hasattr(ax, name):
                patch(ax, name, forbidden)
        self.focus_pid = 9
        self.target_pid = 7
        self.calls = []
        self.prompts = []
        self.trusted = True
        self.write_error = 0
        self.press_error = 0
        self.mismatch = False
        self.after_action = lambda: None
        self.nodes = {
            "app7": {"AXFocusedWindow": "window"},
            "app9": {"AXFocusedWindow": "user-window"},
            "app10": {"AXFocusedWindow": "other-window"},
            "window": {
                "AXRole": "AXWindow",
                "AXTitle": "Fixture",
                "AXChildren": ["button", "field", "counter"],
                "AXEnabled": True,
            },
            "counter": {"AXRole": "AXStaticText", "AXDescription": "Fixture count", "AXValue": "0"},
            "button": {"AXRole": "AXButton", "AXTitle": "Increment", "AXEnabled": True},
            "field": {
                "AXRole": "AXTextField",
                "AXTitle": "Value",
                "AXDescription": "Fixture value",
                "AXEnabled": True,
                "AXValue": "before",
            },
        }
        self.actions = {"button": ["AXPress"]}
        self.settable = {"field"}
        self.pids = {
            "window": 7,
            "button": 7,
            "field": 7,
            "counter": 7,
            "user-window": 9,
            "new-window": 9,
            "another-user-window": 9,
            "other-window": 10,
        }
        patch(ax, "AXIsProcessTrustedWithOptions", self.permission)
        patch(ax, "AXUIElementCreateApplication", lambda pid: f"app{pid}")
        patch(ax, "AXUIElementSetMessagingTimeout", lambda element, seconds: 0)
        patch(ax, "AXUIElementCopyAttributeValue", self.read)
        patch(
            ax,
            "AXUIElementCopyActionNames",
            lambda element, out: (0, self.actions.get(element, [])),
        )
        patch(
            ax,
            "AXUIElementIsAttributeSettable",
            lambda element, attr, out: (0, element in self.settable),
        )
        patch(ax, "AXUIElementGetPid", lambda element, out: (0, self.pids.get(element)))
        patch(ax, "AXUIElementPerformAction", self.press)
        patch(ax, "AXUIElementSetAttributeValue", self.write)
        patch(ax, "CFEqual", lambda left, right: left == right)
        patch(ax, "CFRunLoopRunInMode", lambda *args: None)
        patch(
            ax,
            "NSRunningApplication",
            SimpleNamespace(
                runningApplicationsWithBundleIdentifier_=lambda bundle: [self.app(self.target_pid)]
            ),
        )
        patch(
            ax,
            "NSWorkspace",
            SimpleNamespace(
                sharedWorkspace=lambda: SimpleNamespace(
                    frontmostApplication=lambda: self.app(self.focus_pid)
                )
            ),
        )
        self.backend = ax.AXBackend(ax.AXBackendConfig(action_delay_seconds=0))

    @staticmethod
    def app(pid):
        return SimpleNamespace(processIdentifier=lambda: pid, isTerminated=lambda: False)

    def permission(self, options):
        self.prompts.append(options)
        return self.trusted

    def read(self, element, attribute, out):
        node = self.nodes.get(element)
        if node is None:
            return -25202, None
        if attribute not in node:
            return -25205, None
        return 0, node[attribute]

    def press(self, element, action):
        self.calls.append(("press", element, action))
        if not self.press_error:
            self.nodes["counter"]["AXValue"] = str(int(self.nodes["counter"]["AXValue"]) + 1)
        self.after_action()
        return self.press_error

    def write(self, element, attribute, value):
        self.calls.append(("write", element, attribute, value))
        if not self.write_error and not self.mismatch:
            self.nodes[element][attribute] = value
        self.after_action()
        return self.write_error

    def match(self, role, title):
        root = self.backend.snapshot("test.fixture")
        return find_exact_match(root, ElementSelector(role=role, title=title))

    def maestro(self):
        return MacMaestro("test.fixture", backend=self.backend, min_confidence=0.85)
