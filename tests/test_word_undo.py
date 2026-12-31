"""Offline Word selection, undo and shortcut regression cases."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import win32con

from prompt_enhancer.app import PromptEnhancerApp
from prompt_enhancer.hotkeys import PynputHotkeyBackend
from tests.test_phase1_phase2 import _make_pipeline, _make_target


@pytest.mark.parametrize("original_end", ["", "\r\n"])
@pytest.mark.parametrize("selected_end", ["", "\r", "\r\n"])
def test_word_undo_preserves_selected_paragraph_boundary(original_end, selected_end):
    pipeline, _, cb, wi, _, undo, _ = _make_pipeline(_make_target(app="WINWORD.EXE"))
    draft = "first\r\nsecond"
    wi.copy_responses = [draft + original_end]
    engine = pipeline.llm_engine
    from prompt_enhancer.llm_client import EnhancementResult
    engine.handler = lambda text, mode: EnhancementResult(
        refined_text="First\nSecond", mode_id=mode, model=engine.config.model, latency_ms=1
    )
    assert pipeline.refine_selection("general").status == "replaced"
    assert wi.paste_history == ["First\nSecond" + original_end]
    wi.copy_responses = ["First\rSecond" + selected_end]
    assert pipeline.trigger_undo().status == "restored"
    assert wi.paste_history[-1] == draft + selected_end
    assert cb.current_text == "User existing clipboard"
    assert not undo.verify_window(101, 202)[0]


@pytest.mark.parametrize("app, suffix", [
    ("WINWORD.EXE", "  "), ("notepad.exe", " "), ("WINWORD.EXE", "\t"), ("WINWORD.EXE", "\r\r"), ("WINWORD.EXE", "\r\x07"),
    ("WINWORD.EXE", "!"), ("notepad.exe", "\r\n"),
])
def test_undo_still_rejects_changes(app, suffix):
    pipeline, _, cb, wi, _, undo, _ = _make_pipeline(_make_target(app=app))
    wi.copy_responses = ["draft"]
    assert pipeline.refine_selection("general").status == "replaced"
    wi.copy_responses = [wi.paste_history[0] + suffix]
    assert pipeline.trigger_undo().status == "undo_text_mismatch"
    assert len(wi.paste_history) == 1 and undo.verify_window(101, 202)[0]
    assert cb.current_text == "User existing clipboard"


def test_word_shortcut_is_scoped_and_handles_key_repeat(monkeypatch):
    pipeline, _, _, wi, _, undo, _ = _make_pipeline(_make_target(app="WINWORD.EXE"))
    app = PromptEnhancerApp.__new__(PromptEnhancerApp)
    app.pipeline, app.undo_manager, app.window_inspector = pipeline, undo, wi
    app._dispatch_async = Mock()
    wi.foreground_key = Mock(return_value=(101, 202))
    backend = PynputHotkeyBackend()
    backend._listener = Mock()
    backend.scoped_chords[ord("Z")] = app._dispatch_word_undo
    keys = {win32con.VK_CONTROL, win32con.VK_MENU}
    monkeypatch.setattr("win32api.GetAsyncKeyState", lambda k: 0x8000 if k in keys else 0)
    event = SimpleNamespace(vkCode=ord("Z"), flags=0)
    press = win32con.WM_SYSKEYDOWN
    check = backend._filter_scoped_chords
    assert check(press, event)
    undo.store("draft", "edited", 101, 202, "Notepad.exe")
    assert check(press, event)
    undo.store("draft", "edited", 101, 202, "WINWORD.EXE")
    wi.foreground_key.return_value = (102, 202)
    assert check(press, event)
    wi.foreground_key.return_value = (101, 202)
    keys.add(win32con.VK_SHIFT)
    assert check(press, event)
    keys.remove(win32con.VK_SHIFT)
    pipeline.toggle_pause()
    assert check(press, event)
    pipeline.toggle_pause()
    assert not check(press, event)
    assert not check(press, event)
    assert not check(win32con.WM_SYSKEYUP, event)
    assert backend._listener.suppress_event.call_count == 3
    app._dispatch_async.assert_called_once()
    pipeline.trigger_undo = Mock()
    app._dispatch_async.call_args.args[0]()
    pipeline.trigger_undo.assert_called_once_with(expected_target=(101, 202))
    undo.mark_restored()
    assert check(press, event)


@pytest.mark.parametrize("suffix", [" ", " \r", " \r\n"])
def test_word_undo_accepts_one_selected_separator(suffix):
    pipeline, _, cb, wi, _, undo, _ = _make_pipeline(_make_target(app="WINWORD.EXE"))
    wi.copy_responses = ["draft"]
    assert pipeline.refine_selection("general").status == "replaced"
    wi.copy_responses = [wi.paste_history[0] + suffix]
    assert pipeline.trigger_undo().status == "restored"
    assert wi.paste_history[-1] == "draft" + suffix
    assert cb.current_text == "User existing clipboard"
