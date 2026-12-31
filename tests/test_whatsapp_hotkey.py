"""Verify foreground-scoped WhatsApp shortcut dispatch without sending keys."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import win32con as vk

from prompt_enhancer.app import PromptEnhancerApp
from prompt_enhancer.config import AppConfig
from prompt_enhancer.hotkeys import PynputHotkeyBackend
from prompt_enhancer.pipeline import PipelineState


@pytest.fixture
def shortcut(monkeypatch):
    app = PromptEnhancerApp.__new__(PromptEnhancerApp)
    app.config = AppConfig()
    app.pipeline = Mock(state=PipelineState.IDLE)
    app.window_inspector = Mock()
    app.window_inspector.foreground_key.return_value = (123, 456)
    app._dispatch_async = Mock()
    backend = app.hotkey_backend = PynputHotkeyBackend()
    app._register_hotkeys()
    backend._listener = Mock()
    keys = {vk.VK_CONTROL, vk.VK_MENU}
    monkeypatch.setattr("win32api.GetAsyncKeyState", lambda key: 0x8000 if key in keys else 0)
    path = Mock(return_value=r"C:\Apps\WhatsApp.Root.exe")
    monkeypatch.setattr("prompt_enhancer.app.get_process_image_path", path)
    return app, backend, keys, path, SimpleNamespace(vkCode=ord("P"), flags=0)


@pytest.mark.parametrize("name", ["WhatsApp.Root.exe", "WHATSAPP.EXE"])
def test_whatsapp_profile_chord_dispatches_once(shortcut, name):
    app, backend, _, path, event = shortcut
    path.return_value = name
    for msg in (vk.WM_SYSKEYDOWN, vk.WM_SYSKEYDOWN, vk.WM_KEYUP):
        assert not backend._filter_scoped_chords(msg, event)
    assert backend._listener.suppress_event.call_count == 3
    app._dispatch_async.assert_called_once()
    app.window_inspector.foreground_key.return_value = (444, 555)
    app._dispatch_async.call_args.args[0]()
    app.pipeline.refine_selection.assert_called_once_with("general", expected_target=(123, 456))


@pytest.mark.parametrize("name", ["", "chrome.exe", "msedgewebview2.exe", "NotWhatsApp.exe"])
def test_non_whatsapp_shortcuts_pass_through(shortcut, name):
    app, backend, _, path, event = shortcut
    path.return_value = name
    assert backend._filter_scoped_chords(vk.WM_KEYDOWN, event)
    app._dispatch_async.assert_not_called()
    backend._listener.suppress_event.assert_not_called()


def test_other_modifiers_paused_and_rebound_pass_through(shortcut):
    app, backend, keys, _, event = shortcut
    for modifier in (vk.VK_SHIFT, vk.VK_RMENU, vk.VK_LWIN):
        keys.add(modifier)
        assert backend._filter_scoped_chords(vk.WM_KEYDOWN, event)
        keys.remove(modifier)
    event.flags = 0x10
    assert backend._filter_scoped_chords(vk.WM_KEYDOWN, event)
    event.flags = 0
    app.pipeline.state = PipelineState.PAUSED
    assert backend._filter_scoped_chords(vk.WM_KEYDOWN, event)
    app.pipeline.state = PipelineState.IDLE
    app.config.hotkeys.general_mode = "ctrl+alt+g"
    app._register_hotkeys()
    assert backend._filter_scoped_chords(vk.WM_KEYDOWN, event)
    app._dispatch_async.assert_not_called()
    backend._listener.suppress_event.assert_not_called()
