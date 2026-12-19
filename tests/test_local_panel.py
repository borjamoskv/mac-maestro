import sys
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, call

import pytest

from mac_maestro.errors import MacMaestroError
from mac_maestro.local_panel import approve_step, ask_intent, show_result


@pytest.fixture
def cocoa(monkeypatch: pytest.MonkeyPatch) -> Mock:
    ak = Mock(NSAlertSecondButtonReturn=1001)
    monkeypatch.setitem(sys.modules, "AppKit", ak)
    app = ak.NSApplication.sharedApplication.return_value
    app.activationPolicy.return_value = ak.NSApplicationActivationPolicyProhibited
    app.isActive.return_value = True
    app.isHidden.return_value = False
    app.windows.return_value = []
    alert = ak.NSAlert.alloc.return_value.init.return_value
    alert.addButtonWithTitle_.side_effect = [ak.cancel, ak.accept]
    alert.runModal.return_value = 1001
    return ak


def test_alias_selection_returns_the_trusted_label_at_the_selected_index(cocoa: Mock) -> None:
    picker = cocoa.NSPopUpButton.alloc.return_value.initWithFrame_pullsDown_.return_value
    picker.indexOfSelectedItem.return_value = 1
    assert ask_intent(("Buscar", "Abrir"), use_model=False) == "Abrir"
    picker.addItemsWithTitles_.assert_called_once_with(["Buscar", "Abrir"])
    cocoa.NSComboBox.alloc.assert_not_called()


def test_alias_menu_cannot_return_an_unselected_or_unlisted_value(cocoa: Mock) -> None:
    picker = cocoa.NSPopUpButton.alloc.return_value.initWithFrame_pullsDown_.return_value
    picker.indexOfSelectedItem.return_value = -1
    assert ask_intent(("Buscar",), use_model=False) is None


@pytest.mark.parametrize(("typed", "expected"), [("  Abrir notas  ", "Abrir notas"), (" ", None)])
def test_local_model_accepts_a_typed_intent_or_stops_on_blank(
    cocoa: Mock, typed: str, expected: str | None
) -> None:
    field = cocoa.NSComboBox.alloc.return_value.initWithFrame_.return_value
    field.stringValue.return_value = typed
    assert ask_intent(("Buscar",), use_model=True) == expected
    field.addItemsWithObjectValues_.assert_called_once_with(["Buscar"])


def test_only_the_second_button_approves_the_displayed_step(cocoa: Mock) -> None:
    summary = "Notas · Pulsar Buscar"
    assert approve_step(summary)
    alert = cocoa.NSAlert.alloc.return_value.init.return_value
    alert.setInformativeText_.assert_called_once_with(summary)
    assert alert.addButtonWithTitle_.call_args_list == [
        call("Cancelar"),
        call("Autorizar una vez"),
    ]
    alert.window().setDefaultButtonCell_.assert_called_once_with(cocoa.cancel.cell())
    cocoa.cancel.setKeyEquivalent_.assert_called_once_with("\x1b")
    cocoa.accept.setKeyEquivalent_.assert_called_once_with("")
    alert.window().orderOut_.assert_called_once_with(None)
    cocoa.NSApplication.sharedApplication().hide_.assert_called_once_with(None)


@pytest.mark.parametrize("response", [1000, -1001, 0, 1002])
def test_dismissal_or_unexpected_response_cannot_trigger_an_action(
    cocoa: Mock, response: int
) -> None:
    alert = cocoa.NSAlert.alloc.return_value.init.return_value
    alert.runModal.return_value = response
    assert not approve_step("Notas · Pulsar Buscar")
    alert.addButtonWithTitle_.side_effect = [cocoa.cancel, cocoa.accept]
    assert ask_intent(("Buscar",), use_model=True) is None
    cocoa.NSComboBox.alloc().initWithFrame_().stringValue.assert_not_called()


def test_result_only_offers_close_and_leaves_other_windows_alone(cocoa: Mock) -> None:
    app = cocoa.NSApplication.sharedApplication.return_value
    app.windows.return_value = [Mock(isVisible=Mock(return_value=True))]
    show_result("Verificado")
    alert = cocoa.NSAlert.alloc.return_value.init.return_value
    alert.addButtonWithTitle_.assert_called_once_with("Cerrar")
    alert.setInformativeText_.assert_called_once_with("Verificado")
    app.hide_.assert_not_called()


def test_empty_options_and_empty_steps_stop_without_appkit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "AppKit", None)
    assert not approve_step("  ")
    assert ask_intent((), use_model=False) is None
    with pytest.raises(MacMaestroError, match="PyObjC"):
        show_result("Prueba")


def test_background_thread_never_calls_appkit(cocoa: Mock) -> None:
    with ThreadPoolExecutor(max_workers=1) as pool, pytest.raises(MacMaestroError, match="hilo"):
        pool.submit(approve_step, "Notas · Pulsar Buscar").result()
    cocoa.NSApplication.sharedApplication.assert_not_called()


def test_mic_permission_is_a_separate_button_with_default_cancellation(cocoa: Mock) -> None:
    from mac_maestro.local_panel import approve_recording

    assert not approve_recording("")
    assert approve_recording("Toma local")
    alert = cocoa.NSAlert.alloc.return_value.init.return_value
    alert.addButtonWithTitle_.assert_called_with("Grabar una vez")
