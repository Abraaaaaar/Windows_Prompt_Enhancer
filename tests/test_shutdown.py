"""Shutdown should not depend on which thread requested it."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import win32con

from prompt_enhancer.app import PromptEnhancerApp
from prompt_enhancer.ui import TkStatusPresenter
from tests.test_phase1_phase2 import _make_pipeline


def test_exit_during_refinement_restores_clipboard_and_blocks_paste():
    pipeline, cfg, cb, wi, engine, undo, presenter = _make_pipeline()
    app = PromptEnhancerApp(cfg, None)
    app.presenter = presenter
    app.pipeline = pipeline
    wi.copy_responses = ["draft"]
    requested = threading.Event()
    presenter.request_shutdown = requested.set
    original = engine.handler

    def interrupt(*args):
        app.shutdown()
        app.shutdown()
        assert not requested.is_set()
        return original(*args)

    engine.handler = interrupt
    pipeline.refine_selection("general")
    assert requested.wait(2)
    assert cb.current_text == "User existing clipboard"
    assert not wi.paste_history and undo.record is None
    assert pipeline.refine_selection("general").status == "closing"
    assert pipeline.trigger_undo().status == "closing"


def test_exit_filter_respects_rebinding_and_integrity(monkeypatch):
    _, cfg, *_ = _make_pipeline()
    cfg.hotkey_backend = "pynput"
    app = PromptEnhancerApp(cfg, None)
    app.pipeline = Mock()
    app.shutdown = Mock()
    app._register_hotkeys()
    backend = app.hotkey_backend
    backend._listener = Mock()
    monkeypatch.setattr("win32api.GetAsyncKeyState",
                        lambda key: 0x8000 if key in (win32con.VK_CONTROL, win32con.VK_MENU) else 0)
    event = SimpleNamespace(vkCode=ord("Q"), flags=0x12)
    assert backend._filter_scoped_chords(win32con.WM_KEYDOWN, event)
    event.flags = 0x10
    assert not backend._filter_scoped_chords(win32con.WM_KEYDOWN, event)
    assert not backend._filter_scoped_chords(win32con.WM_KEYUP, event)
    app.shutdown.assert_called_once()
    cfg.hotkeys.exit_app = "ctrl+alt+e"
    app._register_hotkeys()
    assert backend._filter_scoped_chords(win32con.WM_KEYDOWN, event)


def test_nested_setup_shutdown_exits_without_watchdog():
    import tkinter as tk

    presenter = TkStatusPresenter()
    root = presenter.root
    events = []

    def modal():
        dialog = tk.Toplevel(root)
        presenter._setup_dialog = dialog
        root.after(40, presenter.request_shutdown)
        root.wait_window(dialog)
        events.append("closed")

    def timeout():
        events.append("timeout")
        root.quit()

    root.after(100, lambda: presenter.schedule_callback(modal))
    root.after(2500, timeout)
    presenter.run_mainloop()
    assert events == ["closed"]
