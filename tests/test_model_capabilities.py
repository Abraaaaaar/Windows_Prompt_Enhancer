"""Offline model, configuration and error recovery regression tests."""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from google.genai import errors

from prompt_enhancer.config import AppConfig, load_config, save_config
from prompt_enhancer.llm_client import build_thinking_config, request_options
from prompt_enhancer.model_capabilities import compatible_level, thinking_options
from prompt_enhancer.pipeline import PipelineState
from spikes import prompt_benchmark as benchmark
from tests.test_general_mode import engine_for
from tests.test_phase1_phase2 import _make_pipeline

FLASH = "gemini-3.8-flash"
LITE = "gemini-3.5-flash-lite"


@pytest.mark.parametrize("model", [FLASH, "models/" + FLASH, FLASH.upper()])
def test_minimal_blocked_at_config_and_request_boundaries(model):
    assert compatible_level(model, "minimal") == "low"
    with pytest.raises(ValueError, match="Unsupported"):
        AppConfig(model=model, thinking_level="minimal").validate()
    with pytest.raises(ValueError, match="Unsupported"):
        build_thinking_config(model, "minimal")


@pytest.mark.parametrize("level", ["low", "medium", "high", "default"])
def test_valid_levels_survive_switch_and_match_request(level):
    for model in (FLASH, LITE):
        assert compatible_level(model, level) == level
        engine, generate = engine_for(AppConfig(model=model, thinking_level=level), "Rewrite this.")
        engine.enhance("draft", "general")
        thinking = generate.call_args.kwargs["config"].thinking_config
        if level == "default":
            assert thinking is None
        else:
            assert thinking.thinking_level.value == level.upper()


def test_defaults_unknown_models_and_numeric_budgets():
    assert (AppConfig().model, AppConfig().thinking_level) == (LITE, "minimal")
    assert build_thinking_config(LITE, "minimal").thinking_level.value == "MINIMAL"
    assert thinking_options(FLASH + "-unknown") == ("default",)
    assert build_thinking_config("future-model", "default") is None
    with pytest.raises(ValueError):
        build_thinking_config("future-model", "high")
    assert build_thinking_config("gemini-2.5-flash", "minimal").thinking_budget == 0
    assert build_thinking_config("models/gemini-2.5-pro", "low").thinking_budget == 1024
    with pytest.raises(ValueError):
        build_thinking_config("gemini-2.5-pro", "minimal")


def test_reload_repairs_once_and_preserves_custom_settings(tmp_path):
    path = tmp_path / "config.json"
    cfg = AppConfig()
    cfg.modes["general"].system_prompt = "Keep me."
    path.write_text(json.dumps(dict(cfg.to_dict(), model=FLASH)), encoding="utf8")
    repaired, _ = load_config(path)
    assert repaired.thinking_adjusted and repaired.thinking_level == "low"
    save_config(repaired, path)
    restored, _ = load_config(path)
    assert not restored.thinking_adjusted
    assert restored.modes["general"].system_prompt == "Keep me."
    assert restored.thinking_level == "low"
    assert "thinking_adjusted" not in restored.to_dict()


@pytest.mark.parametrize("code", [None, 429, 403, 504])
def test_invalid_pair_or_api_error_protects_selection_and_clipboard(code):
    pipeline, cfg, cb, target, _, undo, presenter = _make_pipeline()
    pipeline.llm_engine, generate = engine_for(cfg, "")
    if code is None:
        cfg.model = FLASH  # bypass normal save validation
    else:
        generate.side_effect = errors.APIError(code, {"message": "offline simulation"})
    target.copy_responses = ["original"]
    assert pipeline.refine_selection("general").status == "api_error"
    assert generate.call_count == (0 if code is None else 1)
    assert cb.read_unicode_text() == "User existing clipboard"
    assert not target.paste_count and undo.record is None
    assert presenter.toasts[-1][1] == "error"
    assert pipeline.state == PipelineState.IDLE


def test_hot_reload_during_retry_keeps_validated_pair(monkeypatch):
    engine, generate = engine_for(AppConfig(), "")
    generate.side_effect = [
        errors.APIError(503, {"message": "busy"}),
        SimpleNamespace(text="Rewrite the draft."),
    ]
    def reload_config(_delay):
        engine.config = AppConfig(model=FLASH, thinking_level="low", privacy_notice_accepted=True)

    monkeypatch.setattr("prompt_enhancer.llm_client.time.sleep", reload_config)
    assert engine.enhance("draft", "general").model == LITE
    assert [c.kwargs["model"] for c in generate.call_args_list] == [LITE, LITE]
    assert engine.config.model == FLASH


def test_benchmark_rejects_invalid_pairs_and_does_not_retry_quota():
    client = Mock()
    assert benchmark.DEFAULT_MODEL == FLASH
    assert benchmark.DEFAULT_THINKING_LEVEL == "low"
    with pytest.raises(ValueError):
        benchmark.enhance_prompt(client, "draft", "general", model=FLASH, thinking_level="minimal")
    client.models.generate_content.assert_not_called()
    client.models.generate_content.side_effect = errors.APIError(429, {"message": "quota"})
    with pytest.raises(errors.APIError):
        benchmark.enhance_prompt(client, "draft", "general")
    client.models.generate_content.assert_called_once()
    options = request_options(1000)
    if hasattr(options, "retry_options"):
        assert options.retry_options.attempts == 1


def test_benchmark_stops_batch_after_quota(monkeypatch, tmp_path):
    client = Mock()
    client.models.generate_content.side_effect = errors.APIError(429, {"message": "quota"})
    monkeypatch.setattr(benchmark, "get_api_key", lambda: "dummy")
    monkeypatch.setattr(benchmark, "build_client", lambda *a, **kw: client)
    dataset = tmp_path / "prompts.json"
    case = dict(id="first", mode="general", draft="draft")
    dataset.write_text(json.dumps({"prompts": [case, dict(case, id="second")]}))
    result = benchmark.run_live_benchmark(
        dataset, FLASH, "low", 5, 8000, 12000, 0, 0, tmp_path / "report.md", None, True,
    )
    assert result == 1
    client.models.generate_content.assert_called_once()


def test_application_import_does_not_initialize_gemini():
    # The parent test runner already imports the SDK during collection.
    src = Path(__file__).resolve().parents[1] / "src"
    subprocess.run(
        [sys.executable, "-I", "-B", "-c", '''
import sys
sys.path.insert(0, sys.argv[1])
from prompt_enhancer import app
assert 'google.genai' not in sys.modules
from prompt_enhancer.llm_client import build_thinking_config
assert build_thinking_config('future-model', 'default') is None
assert 'google.genai' not in sys.modules
assert build_thinking_config('gemini-3.5-flash-lite', 'minimal').thinking_level.value == 'MINIMAL'
''', str(src)],
        check=True, timeout=30,
    )
