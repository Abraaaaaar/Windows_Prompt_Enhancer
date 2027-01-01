"""Synthetic data only. Exercise withdrawal at transaction boundaries."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from prompt_enhancer import undo
from prompt_enhancer.app import PromptEnhancerApp
from prompt_enhancer.config import AppConfig
from prompt_enhancer.dashboard import DashboardWindow
from prompt_enhancer.llm_client import PromptEnhancementEngine, PromptEnhancerError
from prompt_enhancer.ui import TkStatusPresenter
from tests.test_phase1_phase2 import _make_pipeline


def remember(manager):
    return manager.store("private original", "private result", 1, 2, "test.exe")


@pytest.mark.parametrize("action", ["mark_restored", "invalidate", "clear"])
def test_release_drops_payload_even_from_old_references(action):
    manager = undo.UndoManager()
    record = remember(manager)
    assert "private" not in repr(record)
    getattr(manager, action)()
    assert record.original_draft == record.refined_text == ""
    assert not manager.verify_window(1, 2)[0]


def test_expiry_cannot_clear_newer_record(monkeypatch):
    manager = undo.UndoManager()
    old = remember(manager)
    new = remember(manager)
    manager._expire(old)
    assert manager.record is new and not old.original_draft
    assert manager._timer.interval == 600
    with monkeypatch.context() as patch:
        patch.setattr(undo, "time", SimpleNamespace(monotonic=lambda: manager._deadline))
        assert manager.record is None and not new.refined_text


def test_idle_timer_drops_payload_without_lookup():
    manager = undo.UndoManager()
    record = remember(manager)
    manager._timer.function(*manager._timer.args)
    assert not record.original_draft and not record.refined_text


@pytest.mark.parametrize("stage", ["response", "verification", "paste"])
def test_withdraw_during_refinement(stage):
    pipeline, cfg, cb, wi, engine, manager, presenter = _make_pipeline()
    old = remember(manager)
    wi.copy_responses = ["draft"]
    owner, method = {"response": (engine, "handler"), "verification": (pipeline, "_verify_target_unchanged"),
                     "paste": (wi, "send_paste")}[stage]
    original = getattr(owner, method)

    def interrupt(*args, **kwargs):
        pipeline.withdraw_consent()
        return original(*args, **kwargs)

    setattr(owner, method, interrupt)
    assert pipeline.refine_selection("general").status == "cancelled"
    assert not cfg.privacy_notice_accepted and not old.original_draft
    assert not wi.paste_history and not wi.current_target.original_draft and not presenter.fallbacks
    assert cb.current_text == "User existing clipboard" and manager.record is None
    assert pipeline.trigger_undo().status == "uninitialized"


def test_undo_expiry_at_paste_boundary():
    pipeline, _, cb, wi, _, manager, _ = _make_pipeline()
    wi.copy_responses = ["draft"]
    assert pipeline.refine_selection("general").status == "replaced"
    wi.copy_responses = [wi.paste_history[0]]
    send = wi.send_paste

    def expire(**kwargs):
        manager.clear()
        return send(**kwargs)

    wi.send_paste = expire
    assert pipeline.trigger_undo().status == "undo_paste_blocked"
    assert len(wi.paste_history) == 1 and cb.current_text == "User existing clipboard"


def test_withdraw_clears_queued_and_open_results_even_on_save_failure(monkeypatch):
    pipeline, cfg, _, _, _, manager, _ = _make_pipeline()
    remember(manager)
    ui = object.__new__(TkStatusPresenter)
    ui._withdrawn, ui._exit_requested = threading.Event(), threading.Event()
    ui._fallback_lock = threading.Lock()
    ui._fallback_window = win = Mock()
    ui._enqueue, ui._render_fallback_dialog = Mock(), Mock()
    ui.show_fallback_dialog("manual", "private")
    assert "private" not in repr(ui._enqueue.call_args)
    app = SimpleNamespace(config=cfg, presenter=ui, pipeline=pipeline)
    dash = Mock(config=cfg)
    dash._on_withdraw = lambda: PromptEnhancerApp._withdraw_consent(app)
    monkeypatch.setattr("prompt_enhancer.dashboard.messagebox.askokcancel", lambda *a, **k: True)
    monkeypatch.setattr("prompt_enhancer.dashboard.save_config", Mock(side_effect=OSError()))
    DashboardWindow._withdraw_consent(dash)
    ui.show_fallback_dialog("manual", "late")
    ui._show_pending_fallback()
    win.destroy.assert_called_once()
    ui._render_fallback_dialog.assert_not_called()
    assert not cfg.privacy_notice_accepted and manager.record is None and ui._pending_fallback is None


def test_model_page_not_fetched_after_withdrawal():
    cfg = AppConfig(privacy_notice_accepted=True)
    client, creds = Mock(), Mock()

    class First:
        @property
        def name(self):
            cfg.privacy_notice_accepted = False
            return "gemini-test"

    def pages():
        yield First()
        pytest.fail("requested another page")

    client.models.list.return_value = pages()
    engine = PromptEnhancementEngine(cfg, creds, client_factory=lambda *_: client)
    with pytest.raises(PromptEnhancerError):
        engine.list_available_models()
