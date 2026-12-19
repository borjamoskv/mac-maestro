"""Short-lived AppKit dialogs for the interactive CLI, owned by its main thread."""

import threading

from .errors import MacMaestroError


class _Panel:
    def __init__(self, title: str, message: str, action: str | None = None) -> None:
        if threading.current_thread() is not threading.main_thread():
            raise MacMaestroError("El panel necesita el hilo principal.", code="panel_unavailable")
        try:
            import AppKit as ak
        except ImportError as exc:
            raise MacMaestroError(
                "El panel requiere macOS y PyObjC Cocoa.", code="panel_unavailable"
            ) from exc

        self.ak = ak
        self.app = ak.NSApplication.sharedApplication()
        if self.app.activationPolicy() == ak.NSApplicationActivationPolicyProhibited:
            self.app.setActivationPolicy_(ak.NSApplicationActivationPolicyAccessory)
        self.alert = ak.NSAlert.alloc().init()
        self.alert.setMessageText_(title)
        self.alert.setInformativeText_(message)
        cancel = self.alert.addButtonWithTitle_("Cancelar" if action else "Cerrar")
        if action:
            self.alert.addButtonWithTitle_(action).setKeyEquivalent_("")
        # AppKit matches the localized Cancel title against the system language.
        # Make Escape and the default Return action independent of that language.
        self.alert.window().setDefaultButtonCell_(cancel.cell())
        cancel.setKeyEquivalent_("\x1b")

    def confirmed(self) -> bool:
        if self.app.isHidden():
            self.app.unhideWithoutActivation()
        if not self.app.isActive() and hasattr(self.app, "activate"):
            self.app.activate()
        try:
            return bool(self.alert.runModal() == self.ak.NSAlertSecondButtonReturn)
        finally:
            self.alert.window().orderOut_(None)
            # Yield focus to macOS without activating any target by name or PID.
            if self.app.isActive() and not any(w.isVisible() for w in self.app.windows()):
                self.app.hide_(None)


def ask_intent(labels: tuple[str, ...], *, use_model: bool) -> str | None:
    if not labels and not use_model:
        return None
    panel = _Panel(
        "Mac Maestro",
        "Elige un alias o escribe una petición para el modelo local."
        if use_model
        else "Elige un alias de la lista.",
        "Revisar",
    )
    frame = panel.ak.NSMakeRect(0, 0, 380, 28)
    if use_model:
        field = panel.ak.NSComboBox.alloc().initWithFrame_(frame)
        field.addItemsWithObjectValues_(list(labels))
        field.setPlaceholderString_("Escribe una petición sin datos sensibles")
    else:
        field = panel.ak.NSPopUpButton.alloc().initWithFrame_pullsDown_(frame, False)
        field.addItemsWithTitles_(list(labels))
    field.setAccessibilityLabel_("Petición" if use_model else "Alias")
    panel.alert.setAccessoryView_(field)
    panel.alert.window().setInitialFirstResponder_(field)
    if not panel.confirmed():
        return None
    if use_model:
        return str(field.stringValue()).strip() or None
    index = int(field.indexOfSelectedItem())
    return labels[index] if 0 <= index < len(labels) else None


def approve_step(summary: str) -> bool:
    return (
        bool(summary.strip())
        and _Panel("¿Autorizar este paso?", summary, "Autorizar una vez").confirmed()
    )


def show_result(summary: str) -> None:
    _Panel("Mac Maestro · Resultado", summary).confirmed()


def approve_recording(notice: str) -> bool:
    return bool(notice.strip()) and _Panel("Whisper local", notice, "Grabar una vez").confirmed()
