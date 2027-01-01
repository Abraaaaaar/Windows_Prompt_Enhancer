"""Synthetic Gemini responses only. Never submit a report or call the provider."""
from unittest.mock import Mock

import pytest
from google.genai import types

from prompt_enhancer.dashboard import DashboardWindow
from tests.test_general_mode import completed, engine_for
from tests.test_phase1_phase2 import _make_pipeline


@pytest.mark.parametrize("case", [
    "missing", "multiple", "unfinished", "recitation", "spi", "prompt", "blocked",
    "medium", "high", "empty", "thought", "tool", "nul", "oversize", "key", "token",
])
def test_rejected_outputs_never_reach_editor_or_fallback(case):
    pipeline, cfg, cb, wi, _, undo, presenter = _make_pipeline()
    wi.copy_responses = ["draft"]
    pipeline.llm_engine, generate = engine_for(cfg, "result")
    response = generate.return_value
    candidate = response.candidates[0]
    parts = candidate.content.parts
    if case == "missing":
        response.candidates = []
    elif case == "multiple":
        response.candidates.append(candidate)
    elif case in {"unfinished", "recitation", "spi"}:
        candidate.finish_reason = {"unfinished": None, "recitation": "RECITATION", "spi": "SPII"}[case]
    elif case in {"blocked", "medium", "high", "prompt"}:
        rating = types.SafetyRating(blocked=case in {"blocked", "prompt"},
                                    probability=case.upper() if case in {"medium", "high"} else "LOW")
        if case == "prompt":
            response.prompt_feedback = types.GenerateContentResponsePromptFeedback(safety_ratings=[rating])
        else:
            candidate.safety_ratings = [rating]
    elif case == "tool":
        parts.append(types.Part(function_call=types.FunctionCall(name="ignored")))
    elif case == "thought":
        parts[0].thought = True
    else:
        parts[0].text = {
            "nul": "before\0after", "empty": "\n ", "oversize": "x" * (cfg.max_output_length + 1),
            "key": "dummy", "token": "ghp_" + "a" * 36,
        }[case]
    assert pipeline.refine_selection("coding").status == "api_error"
    assert not wi.paste_history and not presenter.fallbacks and undo.record is None
    assert cb.current_text == "User existing clipboard"
    assert "dummy" not in repr(presenter.toasts)
    generate.assert_called_once()


@pytest.mark.parametrize("mode", ["general", "coding"])
def test_visible_text_and_requested_filters(mode):
    pipeline, cfg, cb, wi, _, _, _ = _make_pipeline()
    wi.copy_responses = ["draft"]
    pipeline.llm_engine, generate = engine_for(cfg, "")
    response = completed("প্রথম লাইন\n")
    parts = response.candidates[0].content.parts
    parts.insert(0, types.Part(text="internal", thought=True))
    parts.append(types.Part(text="Second\tline."))
    generate.return_value = response
    assert pipeline.refine_selection(mode).status == "replaced"
    assert wi.paste_history == ["প্রথম লাইন\nSecond\tline."]
    assert cb.current_text == "User existing clipboard"
    settings = generate.call_args.kwargs["config"].safety_settings
    assert {s.category.value for s in settings} == {
        "HARM_CATEGORY_" + suffix for suffix in
        ("HARASSMENT", "HATE_SPEECH", "SEXUALLY_EXPLICIT", "DANGEROUS_CONTENT")
    }
    assert all(s.threshold.value == "BLOCK_MEDIUM_AND_ABOVE" for s in settings)


@pytest.mark.parametrize("error", [None, OSError("private details")])
def test_reporting_offers_private_route_even_if_browser_fails(monkeypatch, error):
    confirm = Mock(return_value=True)
    browser = Mock(return_value=False, side_effect=error)
    monkeypatch.setattr("prompt_enhancer.dashboard.messagebox.askokcancel", confirm)
    monkeypatch.setattr("prompt_enhancer.dashboard.webbrowser.open", browser)
    dashboard = Mock()
    DashboardWindow._report_ai_output(dashboard)
    assert "support.promptchord@gmail.com" in confirm.call_args.args[1]
    feedback = dashboard._set_feedback.call_args.args[0]
    assert "support.promptchord@gmail.com" in feedback and "private details" not in feedback
