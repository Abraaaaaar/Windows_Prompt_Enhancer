"""Consent, redaction and moderation tests. No live provider or browser calls."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from prompt_enhancer.config import AppConfig, load_config, save_config
from prompt_enhancer.sensitive import SensitiveSettingError, contains_credential
from prompt_enhancer.dashboard import DashboardWindow
from prompt_enhancer.llm_client import (
    InputValidationError, PromptEnhancementEngine, PromptEnhancerError,
)
from tests.test_phase1_phase2 import _make_pipeline


SYNTHETIC = [
    "ghp_" + "x" * 36, "github_pat_" + "x" * 60, "sk-proj-" + "X" * 40,
    "AKIA" + "Z" * 16, "xoxb-" + "1" * 30,
    "Bearer " + "A" * 21, "Authorization: Basic " + "B" * 20,
    "eyJ" + "a" * 12 + ".eyJ" + "b" * 15 + "." + "c" * 16,
    '{"client_secret": "dummy-test-value"}', 'PASSWORD="sample-value"',
    "postgres://test:example@localhost/db", "-----BEGIN OPENSSH PRIVATE KEY-----",
]


@pytest.mark.parametrize("sample", SYNTHETIC)
def test_sensitive_mode_save_leaves_existing_config_intact(tmp_path, sample):
    cfg = AppConfig()
    path = tmp_path / "config.json"
    save_config(cfg, path)
    original = path.read_bytes()
    cfg.modes["general"].system_prompt = "Edit this\n" + sample
    with pytest.raises(SensitiveSettingError) as error:
        save_config(cfg, path)
    assert sample not in str(error.value)
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]
    with pytest.raises(SensitiveSettingError):
        AppConfig.from_dict(cfg.to_dict())


@pytest.mark.parametrize("text", [
    "Tell me how to change my password.", "API_KEY=$" + "{API_KEY}", "password: <password>",
    "Explain bearer authentication and JWTs.", "https://example.org/docs",
    "task-using-a-long-descriptive-name", "Authorization: Bearer <token>",
])
def test_ordinary_technical_text(text):
    assert not contains_credential(text)


def test_log_redaction_after_formatting():
    import logging
    from prompt_enhancer.credentials import RedactingLogFilter
    for args in [("ghp_", "a" * 30), ({"value": SYNTHETIC[0]},)]:
        fmt = "%s%s" if len(args) == 2 else "%(value)s"
        record = logging.LogRecord("test", 20, "", 1, fmt, args, None)
        record.exc_text = SYNTHETIC[1]
        assert RedactingLogFilter().filter(record)
        assert logging.Formatter().format(record) == "[REDACTED_KEY]"


@pytest.mark.parametrize("locked", [True, False])
def test_mode_save_checks_exact_vault_key(tmp_path, locked):
    from prompt_enhancer.app import PromptEnhancerApp
    app = object.__new__(PromptEnhancerApp)
    app.config, app.config_path = AppConfig(), tmp_path / "config.json"
    app.credential_manager = Mock()
    app.credential_manager.get_api_key.return_value = "synthetic-opaque-key"
    if locked:
        app.credential_manager.get_api_key.side_effect = RuntimeError("synthetic-opaque-key")
    cfg = AppConfig()
    cfg.modes["general"].system_prompt = "Use synthetic-opaque-key"
    with pytest.raises(ValueError) as error:
        app.apply_config(cfg)
    assert "synthetic-opaque-key" not in str(error.value)
    assert not app.config_path.exists()


def test_notice_migration_and_strict_boolean():
    assert not AppConfig.from_dict({"privacy_notice_accepted": True}).privacy_notice_accepted
    raw = AppConfig(privacy_notice_accepted=True).to_dict()
    assert AppConfig.from_dict(raw).privacy_notice_accepted
    raw["privacy_notice_accepted"] = "false"
    assert not AppConfig.from_dict(raw).privacy_notice_accepted


def test_withdrawal_stops_capture_models_and_requests(tmp_path, monkeypatch):
    pipeline, cfg, _, target, _, _, _ = _make_pipeline()
    dash = Mock(config=cfg, config_path=tmp_path / "config.json")
    monkeypatch.setattr("prompt_enhancer.dashboard.messagebox.askokcancel", lambda *a, **k: True)
    DashboardWindow._withdraw_consent(dash)
    assert not load_config(dash.config_path)[0].privacy_notice_accepted
    target.capture_foreground = Mock()
    assert pipeline.refine_selection("coding").status == "uninitialized"
    target.capture_foreground.assert_not_called()
    creds, factory = Mock(), Mock()
    engine = PromptEnhancementEngine(cfg, creds, client_factory=factory)
    with pytest.raises(PromptEnhancerError, match="sharing is off"):
        engine.list_available_models()
    with pytest.raises(PromptEnhancerError, match="sharing is off"):
        engine.enhance("edit", "general")
    creds.require_api_key.assert_not_called()
    factory.assert_not_called()


@pytest.mark.parametrize("secret", SYNTHETIC + ["-----BEGIN RSA PRIVATE KEY-----", "AIza" + "a" * 35, "stored-key"])
@pytest.mark.parametrize("custom", [True, False])
def test_secrets_never_reach_provider(secret, custom):
    cfg = AppConfig(privacy_notice_accepted=True)
    if custom:
        cfg.modes["coding"].system_prompt = secret
    creds, factory = Mock(), Mock()
    creds.require_api_key.return_value = "stored-key"
    engine = PromptEnhancementEngine(cfg, creds, client_factory=factory)
    with pytest.raises(InputValidationError):
        engine.enhance("draft" if custom else secret, "coding")
    factory.assert_not_called()


@pytest.mark.parametrize("reason", ["SAFETY", "MAX_TOKENS", "BLOCKED_PROMPT", "WITHDRAW"])
def test_unsafe_or_revoked_output_preserves_clipboard(reason):
    pipeline, cfg, clipboard, target, _, undo, presenter = _make_pipeline()
    target.copy_responses = ["edit my text"]
    creds, client = Mock(), Mock()
    creds.require_api_key.return_value = "stored-key"

    def generate(**kwargs):
        assert len(kwargs["config"].safety_settings) == 4
        if reason == "WITHDRAW":
            cfg.privacy_notice_accepted = False
        if reason == "BLOCKED_PROMPT":
            return SimpleNamespace(prompt_feedback=SimpleNamespace(block_reason="SAFETY"), text="unsafe")
        finish = "STOP" if reason == "WITHDRAW" else reason
        return SimpleNamespace(candidates=[SimpleNamespace(finish_reason=finish)], text="unsafe")

    client.models.generate_content.side_effect = generate
    pipeline.llm_engine = PromptEnhancementEngine(cfg, creds, client_factory=lambda *_: client)
    assert pipeline.refine_selection("coding").status == "api_error"
    client.models.generate_content.assert_called_once()
    assert not target.paste_count and undo.record is None and not presenter.fallbacks
    assert clipboard.read_unicode_text() == "User existing clipboard"


def test_withdraw_during_retry(monkeypatch):
    from google.genai import errors

    cfg = AppConfig(privacy_notice_accepted=True)
    creds, client = Mock(), Mock()
    creds.require_api_key.return_value = "stored-key"
    client.models.generate_content.side_effect = errors.APIError(503, {"message": "busy"})
    engine = PromptEnhancementEngine(cfg, creds, client_factory=lambda *_: client)
    monkeypatch.setattr("prompt_enhancer.llm_client.time.sleep",
                        lambda _: setattr(cfg, "privacy_notice_accepted", False))
    with pytest.raises(PromptEnhancerError, match="sharing is off"):
        engine.enhance("edit me", "general")
    client.models.generate_content.assert_called_once()


def test_reporting_is_opt_in_and_contains_no_payload(monkeypatch):
    confirm, browser = Mock(side_effect=[False, True]), Mock()
    monkeypatch.setattr("prompt_enhancer.dashboard.messagebox.askokcancel", confirm)
    monkeypatch.setattr("prompt_enhancer.dashboard.webbrowser.open", browser)
    DashboardWindow._report_ai_output(Mock())
    browser.assert_not_called()
    DashboardWindow._report_ai_output(Mock())
    browser.assert_called_once_with(
        "https://github.com/Abraaaaaar/Windows_Prompt_Enhancer/issues/new?title=AI%20output%20report"
    )
