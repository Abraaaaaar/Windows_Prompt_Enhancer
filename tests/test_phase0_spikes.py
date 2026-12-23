"""Automated verification tests for all Phase 0 validation spikes."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from spikes import clipboard_harness, credential_setup, hotkey_privilege_harness, prompt_benchmark


def test_clipboard_harness_self_tests_pass() -> None:
    report = clipboard_harness.run_self_tests()
    assert report["all_passed"] is True, f"Clipboard self-tests failed: {report}"


def test_hotkey_privilege_harness_self_tests_pass() -> None:
    report = hotkey_privilege_harness.run_self_tests()
    assert report["all_passed"] is True, f"Hotkey/privilege self-tests failed: {report}"


def test_windows_credential_backend_is_winvault() -> None:
    backend_name = credential_setup.ensure_windows_credential_backend()
    assert backend_name == "WinVaultKeyring"


def test_credential_roundtrip_isolated_account() -> None:
    """Verify real Windows Credential Manager read/write/delete on an isolated test key."""
    import keyring

    test_account = "_phase0_automated_test_key"
    try:
        keyring.set_password(credential_setup.SERVICE_NAME, test_account, "dummy-test-token-123")
        assert keyring.get_password(credential_setup.SERVICE_NAME, test_account) == "dummy-test-token-123"
    finally:
        try:
            keyring.delete_password(credential_setup.SERVICE_NAME, test_account)
        except Exception:
            pass
    assert keyring.get_password(credential_setup.SERVICE_NAME, test_account) is None


def test_benchmark_dry_run_guardrails_pass() -> None:
    dataset = Path("spikes/benchmark_dataset.json")
    report = prompt_benchmark.run_guardrail_dry_checks(dataset)
    assert report["all_passed"] is True, f"Benchmark guardrail dry checks failed: {report}"


def test_enhance_prompt_rejects_oversized_and_empty_before_api_call() -> None:
    called = {"count": 0}

    class FakeModels:
        def generate_content(self, **kwargs):
            called["count"] += 1
            return SimpleNamespace(text="ok", usage_metadata=None)

    fake_client = SimpleNamespace(models=FakeModels())

    with pytest.raises(prompt_benchmark.ValidationError, match="empty"):
        prompt_benchmark.enhance_prompt(fake_client, "   ", mode="general")

    with pytest.raises(prompt_benchmark.ValidationError, match="8000"):
        prompt_benchmark.enhance_prompt(fake_client, "x" * 8001, mode="coding")

    assert called["count"] == 0


def test_enhance_prompt_rejects_empty_and_oversized_model_response() -> None:
    class EmptyModels:
        def generate_content(self, **kwargs):
            return SimpleNamespace(text="   ", usage_metadata=None)

    with pytest.raises(prompt_benchmark.ValidationError, match="empty"):
        prompt_benchmark.enhance_prompt(
            SimpleNamespace(models=EmptyModels()),
            "fix my bug",
            mode="coding",
        )

    class HugeModels:
        def generate_content(self, **kwargs):
            return SimpleNamespace(text="z" * 12001, usage_metadata=None)

    with pytest.raises(prompt_benchmark.ValidationError, match="12000"):
        prompt_benchmark.enhance_prompt(
            SimpleNamespace(models=HugeModels()),
            "fix my bug",
            mode="general",
        )


def test_enhance_prompt_succeeds_with_mocked_client() -> None:
    class GoodModels:
        def generate_content(self, **kwargs):
            assert kwargs["model"] == prompt_benchmark.DEFAULT_MODEL
            return SimpleNamespace(
                text="**Goal**\nFix bug.\n**Context**\nPython.\n**Constraints**\nSafe.\n**Acceptance Criteria**\nPasses tests.",
                usage_metadata=SimpleNamespace(prompt_token_count=42, candidates_token_count=31),
            )

    refined, in_tok, out_tok, latency_ms = prompt_benchmark.enhance_prompt(
        SimpleNamespace(models=GoodModels()),
        "fix python bug",
        mode="coding",
    )
    assert prompt_benchmark.check_coding_structure(refined) is True
    assert in_tok == 42
    assert out_tok == 31
    assert latency_ms >= 0.0
