"""Comprehensive Phase 1 & Phase 2 unit and integration test suite.

Covers all specification acceptance criteria:
- Config loader, mode registry, secret rejection, and safe defaults.
- Privacy gate, log redaction, and Windows Credential Manager enforcement.
- Focus-verified refinement pipeline (happy path, window switch abort, draft edit
  abort, harmless mouse move verify, concurrent clipboard copy protection, empty
  selection, oversized draft, API/timeout/rate-limit/empty-output errors,
  UIPI privilege mismatch, pause/resume, single-flight concurrency).
- Gated one-level in-memory undo (valid restore, double-undo guard, window
  mismatch abort, modified-text abort).
- Real Win32 transactional clipboard integration.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pytest
import win32clipboard
import win32con

from prompt_enhancer.clipboard import (
    ClipboardSnapshot,
    RestoreOutcome,
    RestoreResult,
    TransactionalClipboard,
)
from prompt_enhancer.config import AppConfig, load_config, save_config
from prompt_enhancer.credentials import CredentialManager, RedactingLogFilter
from prompt_enhancer.llm_client import (
    AuthenticationError,
    EnhancementResult,
    InputValidationError,
    OutputValidationError,
    PromptEnhancementEngine,
    RateLimitError,
    RequestTimeoutError,
)
from prompt_enhancer.pipeline import PipelineState, RefinementPipeline
from prompt_enhancer.undo import UndoManager, UndoOperationState
from prompt_enhancer.window_inspector import ElevationState, TargetContext


class FakePresenter:
    """In-memory UI presenter capturing toasts and fallback dialogs."""

    def __init__(self) -> None:
        self.toasts: List[Tuple[str, str, int]] = []
        self.fallbacks: List[Tuple[str, str]] = []
        self.shutdown_requested = False

    def show_toast(self, message: str, level: str = "info", duration_ms: int = 2400) -> None:
        self.toasts.append((message, level, duration_ms))

    def hide_toast(self) -> None:
        pass

    def show_fallback_dialog(self, reason: str, refined_text: str) -> None:
        self.fallbacks.append((reason, refined_text))

    def request_shutdown(self) -> None:
        self.shutdown_requested = True


class FakeClipboard:
    """Deterministic in-memory transactional clipboard simulating Win32 sequence numbers."""

    def __init__(self, initial_text: str = "User existing clipboard") -> None:
        self.seq = 100
        self.current_text: Optional[str] = initial_text
        self.restore_calls: List[RestoreResult] = []
        self.writes: List[str] = []

    def get_sequence_number(self) -> int:
        return self.seq

    def snapshot(self) -> ClipboardSnapshot:
        payload = {}
        if self.current_text is not None:
            payload[win32con.CF_UNICODETEXT] = self.current_text
        return ClipboardSnapshot(
            sequence_number=self.seq,
            formats_payload=payload,
            format_names={win32con.CF_UNICODETEXT: "CF_UNICODETEXT"} if payload else {},
        )

    def _check_sequence(self, expected_sequence):
        if expected_sequence is not None and expected_sequence != self.seq:
            from prompt_enhancer.clipboard import ClipboardChangedError
            raise ClipboardChangedError("Clipboard changed")

    def read_unicode_text(self, *, expected_sequence=None, owner_pid=None, check_editor=False) -> Optional[str]:
        self._check_sequence(expected_sequence)
        return self.current_text

    def clear_for_capture(self, exclude_from_history: bool = True, *, expected_sequence=None) -> int:
        self._check_sequence(expected_sequence)
        self.seq += 1
        self.current_text = None
        return self.seq

    def write_text(self, text: str, exclude_from_history: bool = True, *, expected_sequence=None) -> int:
        self._check_sequence(expected_sequence)
        self.seq += 1
        self.current_text = text
        self.writes.append(text)
        return self.seq

    def simulate_external_copy(self, new_text: str) -> int:
        self.seq += 1
        self.current_text = new_text
        return self.seq

    def wait_for_sequence_change(
        self, baseline_sequence: int, timeout_s: float = 0.45, poll_interval_s: float = 0.01
    ) -> Tuple[bool, int]:
        return (self.seq != baseline_sequence), self.seq

    def restore_if_unchanged(
        self,
        snapshot: ClipboardSnapshot,
        expected_sequence: Optional[int] = None,
        exclude_restore_from_history: bool = True,
    ) -> RestoreResult:
        target_seq = (
            expected_sequence
            if expected_sequence is not None
            else snapshot.utility_write_sequence_number
        )
        assert target_seq is not None
        if self.seq != target_seq:
            res = RestoreResult(
                outcome=RestoreOutcome.SKIPPED_EXTERNAL_CHANGE,
                expected_sequence=target_seq,
                observed_sequence=self.seq,
                detail="Skipped external change.",
            )
            self.restore_calls.append(res)
            return res
        self.seq += 1
        self.current_text = snapshot.formats_payload.get(win32con.CF_UNICODETEXT)  # type: ignore[assignment]
        res = RestoreResult(
            outcome=RestoreOutcome.RESTORED if self.current_text else RestoreOutcome.RESTORED_EMPTY,
            expected_sequence=target_seq,
            observed_sequence=target_seq,
            restored_format_count=1 if self.current_text else 0,
        )
        self.restore_calls.append(res)
        return res


class FakeWindowInspector:
    """Deterministic active-window & simulated-input harness."""

    def __init__(self, clipboard: FakeClipboard, target: TargetContext) -> None:
        self.clipboard = clipboard
        self.current_target = target
        self.last_input_tick = 5000
        self.copy_responses: List[Optional[str]] = []
        self.paste_history: List[str] = []
        self.copy_count = 0
        self.paste_count = 0
        self.block_copy = False
        self.block_paste = False

    def edit_selection(self, target, *, strict=False):
        return None

    def capture_foreground(self) -> Optional[TargetContext]:
        return self.current_target

    def is_same_foreground(self, expected: TargetContext) -> bool:
        return (
            self.current_target is not None
            and self.current_target.hwnd == expected.hwnd
            and self.current_target.pid == expected.pid
        )

    def get_last_input_tick(self) -> int:
        return self.last_input_tick

    def send_copy(self, *, guard=None) -> int:
        if guard and not guard():
            return 0
        self.copy_count += 1
        if self.block_copy:
            return 0
        if self.copy_responses:
            val = self.copy_responses.pop(0)
            if val is not None:
                self.clipboard.simulate_external_copy(val)
        return 4

    def send_paste(self, *, guard=None) -> int:
        if guard and not guard():
            return 0
        self.paste_count += 1
        if self.block_paste:
            return 0
        self.paste_history.append(self.clipboard.read_unicode_text() or "")
        return 4


class FakeLLMEngine:
    """Deterministic LLM stub supporting callbacks to simulate mid-request user actions."""

    def __init__(self, config: AppConfig, handler) -> None:
        self.config = config
        self.handler = handler
        self.calls: List[Tuple[str, str]] = []

    def validate_input(self, draft: str) -> str:
        if not draft.strip():
            raise InputValidationError("Empty selection.")
        if len(draft) > self.config.max_input_length:
            raise InputValidationError(
                f"Selection too long ({len(draft)} > {self.config.max_input_length})."
            )
        return draft

    def enhance(self, draft: str, mode_id: str) -> EnhancementResult:
        self.calls.append((draft, mode_id))
        return self.handler(draft, mode_id)


def _make_target(
    hwnd: int = 101,
    pid: int = 202,
    app: str = "Code.exe",
    privilege_mismatch: bool = False,
) -> TargetContext:
    return TargetContext(
        hwnd=hwnd,
        pid=pid,
        app_identity=app,
        window_title=f"Test Window - {app}",
        class_name="Chrome_WidgetWin_1",
        elevation=ElevationState.ELEVATED_OR_PROTECTED if privilege_mismatch else ElevationState.STANDARD,
        self_elevated=False,
        privilege_mismatch=privilege_mismatch,
    )


def _make_pipeline(
    target: Optional[TargetContext] = None,
    llm_handler=None,
    initial_clipboard: str = "User existing clipboard",
    privacy_accepted: bool = True,
    initialized: bool = True,
):
    cfg = AppConfig(privacy_notice_accepted=privacy_accepted)
    cb = FakeClipboard(initial_text=initial_clipboard)
    wi = FakeWindowInspector(cb, target or _make_target())
    handler = llm_handler or (
        lambda draft, mode: EnhancementResult(
            refined_text=f"[{mode.upper()}] Refined: {draft}",
            mode_id=mode,
            model=cfg.model,
            latency_ms=420.0,
        )
    )
    llm = FakeLLMEngine(cfg, handler)
    undo = UndoManager()
    presenter = FakePresenter()
    pipeline = RefinementPipeline(
        config=cfg,
        clipboard=cb,  # type: ignore[arg-type]
        window_inspector=wi,  # type: ignore[arg-type]
        llm_engine=llm,  # type: ignore[arg-type]
        undo_manager=undo,
        presenter=presenter,
        paste_settle_seconds=0.0,
    )
    if initialized:
        pipeline.initialize(has_api_key=True)
    return pipeline, cfg, cb, wi, llm, undo, presenter


# ---------------------------------------------------------------------------
# Phase 1 Tests: Config, Privacy Gate, Secret Ban, & Log Redaction
# ---------------------------------------------------------------------------


def test_config_defaults_and_reload(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg, created_path = load_config(cfg_path)
    assert created_path == cfg_path
    assert cfg.model == "gemini-3.5-flash-lite"
    assert cfg.thinking_level == "minimal"
    assert cfg.hotkey_backend == "pynput"
    assert cfg.auto_select_enabled is False
    assert cfg.auto_select_allowlist == []
    assert cfg.privacy_notice_accepted is False
    assert cfg.max_input_length == 8000
    assert cfg.max_output_length == 12000
    assert cfg.request_timeout_seconds == 15.0

    # Edit hotkey in JSON without code edits and reload
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    raw["hotkeys"]["general_mode"] = "ctrl+alt+g"
    raw["privacy_notice_accepted"] = True
    cfg_path.write_text(json.dumps(raw), encoding="utf-8")

    reloaded, _ = load_config(cfg_path)
    assert reloaded.hotkeys.general_mode == "ctrl+alt+g"
    assert reloaded.privacy_notice_accepted is True


def test_config_rejects_plaintext_api_key(tmp_path: Path) -> None:
    cfg_path = tmp_path / "bad_config.json"
    cfg_path.write_text(json.dumps({"api_key": "AIzaSecretValue12345678901234"}), encoding="utf-8")
    with pytest.raises(ValueError, match="prohibited"):
        load_config(cfg_path)


def test_log_filter_redacts_api_keys() -> None:
    filt = RedactingLogFilter()
    rec = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Failed with key AIzaSyD1234567890abcdefghijklmno",
        args=(),
        exc_info=None,
    )
    assert filt.filter(rec) is True
    assert "AIza" not in rec.msg
    assert "[REDACTED_KEY]" in rec.msg


def test_pipeline_blocks_until_privacy_and_key_initialized() -> None:
    pipeline, _, _, _, llm, _, presenter = _make_pipeline(privacy_accepted=False, initialized=False)
    assert pipeline.initialize(has_api_key=True) is False
    assert pipeline.state == PipelineState.UNINITIALIZED
    outcome = pipeline.refine_selection("general")
    assert outcome.status == "uninitialized"
    assert len(llm.calls) == 0
    assert presenter.toasts[-1][1] == "error"


# ---------------------------------------------------------------------------
# Phase 2 Tests: Focus-Verified Refinement Pipeline
# ---------------------------------------------------------------------------


def test_happy_path_replaces_in_place_and_restores_clipboard() -> None:
    pipeline, _, cb, wi, _, undo, presenter = _make_pipeline()
    wi.copy_responses = ["rough draft prompt"]

    outcome = pipeline.refine_selection("coding")

    assert outcome.status == "replaced"
    assert outcome.fallback_shown is False
    assert wi.paste_history == ["[CODING] Refined: rough draft prompt"]
    assert cb.read_unicode_text() == "User existing clipboard"
    assert undo.record is not None
    assert undo.record.original_draft == "rough draft prompt"
    assert undo.record.refined_text == "[CODING] Refined: rough draft prompt"
    assert undo.record.operation_state == UndoOperationState.AVAILABLE
    assert presenter.toasts[-1][0] == "Done"
    assert pipeline.state == PipelineState.IDLE


def test_window_switch_mid_request_aborts_paste_and_opens_fallback() -> None:
    other_window = _make_target(hwnd=999, pid=888, app="Discord.exe")

    def switch_during_api(draft: str, mode: str) -> EnhancementResult:
        wi.current_target = other_window
        return EnhancementResult(
            refined_text="Refined prompt text",
            mode_id=mode,
            model="gemini-3.5-flash-lite",
            latency_ms=300.0,
        )

    pipeline, _, cb, wi, _, undo, presenter = _make_pipeline(llm_handler=switch_during_api)
    wi.copy_responses = ["my draft"]

    outcome = pipeline.refine_selection("general")

    assert outcome.status == "aborted_to_fallback"
    assert outcome.fallback_shown is True
    assert wi.paste_count == 0
    assert undo.record is None
    assert cb.read_unicode_text() == "User existing clipboard"
    assert len(presenter.fallbacks) == 1
    assert presenter.fallbacks[0][1] == "Refined prompt text"


def test_draft_edit_mid_request_aborts_paste_and_preserves_edits() -> None:
    def edit_during_api(draft: str, mode: str) -> EnhancementResult:
        # User typed something in the same window -> input tick changed & selection changed
        wi.last_input_tick += 500
        wi.copy_responses.append("user edited draft manually")
        return EnhancementResult(
            refined_text="Refined prompt text",
            mode_id=mode,
            model="gemini-3.5-flash-lite",
            latency_ms=300.0,
        )

    pipeline, _, cb, wi, _, _, presenter = _make_pipeline(llm_handler=edit_during_api)
    wi.copy_responses = ["original draft"]

    outcome = pipeline.refine_selection("general")

    assert outcome.status == "aborted_to_fallback"
    assert outcome.fallback_shown is True
    assert wi.paste_count == 0
    assert cb.read_unicode_text() == "User existing clipboard"
    assert len(presenter.fallbacks) == 1
    assert "changed" in presenter.fallbacks[0][0].lower()


def test_harmless_mouse_move_with_unchanged_selection_still_pastes() -> None:
    def mouse_nudge_during_api(draft: str, mode: str) -> EnhancementResult:
        wi.last_input_tick += 100
        wi.copy_responses.append("original draft")
        return EnhancementResult(
            refined_text="Refined output",
            mode_id=mode,
            model="gemini-3.5-flash-lite",
            latency_ms=250.0,
        )

    pipeline, _, cb, wi, _, _, _ = _make_pipeline(llm_handler=mouse_nudge_during_api)
    wi.copy_responses = ["original draft"]

    outcome = pipeline.refine_selection("general")

    assert outcome.status == "replaced"
    assert wi.paste_history == ["Refined output"]
    assert cb.read_unicode_text() == "User existing clipboard"


def test_concurrent_user_copy_mid_request_is_not_overwritten() -> None:
    def user_copies_elsewhere(draft: str, mode: str) -> EnhancementResult:
        cb.simulate_external_copy("Important password/URL user just copied")
        return EnhancementResult(
            refined_text="Refined prompt",
            mode_id=mode,
            model="gemini-3.5-flash-lite",
            latency_ms=250.0,
        )

    pipeline, _, cb, wi, _, _, presenter = _make_pipeline(llm_handler=user_copies_elsewhere)
    wi.copy_responses = ["original draft"]

    outcome = pipeline.refine_selection("general")

    assert outcome.status == "aborted_to_fallback"
    assert outcome.restore_outcome == RestoreOutcome.SKIPPED_EXTERNAL_CHANGE.value
    assert cb.read_unicode_text() == "Important password/URL user just copied"
    assert len(presenter.fallbacks) == 1


def test_empty_selection_leaves_target_untouched_and_restores_clipboard() -> None:
    pipeline, _, cb, wi, llm, _, presenter = _make_pipeline()
    wi.copy_responses = [None]  # Ctrl+C produces no clipboard change

    outcome = pipeline.refine_selection("general")

    assert outcome.status == "capture_failed"
    assert wi.paste_count == 0
    assert len(llm.calls) == 0
    assert cb.read_unicode_text() == "User existing clipboard"
    assert "No text selected" in presenter.toasts[-1][0]


def test_oversized_draft_rejected_before_api_call() -> None:
    pipeline, _, cb, wi, llm, _, presenter = _make_pipeline()
    wi.copy_responses = ["a" * 8001]

    outcome = pipeline.refine_selection("coding")

    assert outcome.status == "input_invalid"
    assert len(llm.calls) == 0
    assert wi.paste_count == 0
    assert cb.read_unicode_text() == "User existing clipboard"
    assert presenter.toasts[-1][1] == "error"


@pytest.mark.parametrize(
    "exc",
    [
        AuthenticationError("Bad key"),
        RateLimitError("Rate limited"),
        RequestTimeoutError("Timed out"),
        OutputValidationError("Empty response"),
    ],
)
def test_api_errors_leave_original_text_untouched_and_restore_clipboard(exc: Exception) -> None:
    def failing_api(draft: str, mode: str) -> EnhancementResult:
        raise exc

    pipeline, _, cb, wi, _, undo, presenter = _make_pipeline(llm_handler=failing_api)
    wi.copy_responses = ["draft text"]

    outcome = pipeline.refine_selection("general")

    assert outcome.status == "api_error"
    assert wi.paste_count == 0
    assert undo.record is None
    assert cb.read_unicode_text() == "User existing clipboard"
    assert presenter.toasts[-1][1] == "error"


def test_privilege_mismatch_detected_explicitly() -> None:
    elevated_target = _make_target(app="notepad.exe", privilege_mismatch=True)
    pipeline, _, cb, wi, llm, _, presenter = _make_pipeline(target=elevated_target)

    outcome = pipeline.refine_selection("general")

    assert outcome.status == "privilege_mismatch"
    assert wi.copy_count == 0
    assert wi.paste_count == 0
    assert len(llm.calls) == 0
    assert cb.read_unicode_text() == "User existing clipboard"
    assert "Administrator" in presenter.toasts[-1][0]


def test_pause_resume_and_single_flight_concurrency() -> None:
    started = threading.Event()
    release = threading.Event()

    def slow_api(draft: str, mode: str) -> EnhancementResult:
        started.set()
        release.wait(timeout=2.0)
        return EnhancementResult("Refined", mode, "gemini-3.5-flash-lite", 100.0)

    pipeline, _, _, wi, _, _, _ = _make_pipeline(llm_handler=slow_api)
    wi.copy_responses = ["draft"]

    # Pause suppresses trigger
    assert pipeline.toggle_pause() == PipelineState.PAUSED
    assert pipeline.refine_selection("general").status == "paused"
    assert pipeline.toggle_pause() == PipelineState.IDLE

    # Concurrent trigger rejected while first is in flight
    first_result: Dict[str, object] = {}

    def run_first() -> None:
        first_result["outcome"] = pipeline.refine_selection("general")

    t = threading.Thread(target=run_first)
    t.start()
    assert started.wait(timeout=1.0)
    second_outcome = pipeline.refine_selection("coding")
    assert second_outcome.status == "busy"
    release.set()
    t.join(timeout=2.0)
    assert first_result["outcome"].status == "replaced"  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Phase 2 Tests: Gated One-Level In-Memory Undo
# ---------------------------------------------------------------------------


def test_gated_undo_restores_original_draft_and_blocks_double_undo() -> None:
    pipeline, _, cb, wi, _, undo, presenter = _make_pipeline()
    wi.copy_responses = ["rough draft"]
    assert pipeline.refine_selection("general").status == "replaced"

    # Simulate user highlighting the pasted refined text (with CRLF) and pressing Undo
    wi.copy_responses = ["[GENERAL] Refined: rough draft\r\n".strip()]
    undo_outcome = pipeline.trigger_undo()

    assert undo_outcome.status == "restored"
    assert wi.paste_history[-1] == "rough draft"
    assert undo.record is not None
    assert undo.record.operation_state == UndoOperationState.RESTORED
    assert cb.read_unicode_text() == "User existing clipboard"
    assert "restored" in presenter.toasts[-1][0].lower()

    # Second undo attempt must abort safely
    second = pipeline.trigger_undo()
    assert second.status == "undo_window_mismatch"


def test_gated_undo_aborts_on_wrong_window_or_edited_text() -> None:
    pipeline, _, cb, wi, _, undo, _ = _make_pipeline()
    wi.copy_responses = ["rough draft"]
    assert pipeline.refine_selection("general").status == "replaced"

    # 1. Wrong active window -> aborts without touching clipboard or pasting
    original_target = wi.current_target
    wi.current_target = _make_target(hwnd=555, pid=666, app="Slack.exe")
    wrong_win = pipeline.trigger_undo()
    assert wrong_win.status == "undo_window_mismatch"
    assert wi.paste_count == 1  # only the initial refinement paste

    # 2. Original window, but user edited the refined text -> aborts safely
    wi.current_target = original_target
    wi.copy_responses = ["[GENERAL] Refined: user manually changed this"]
    edited = pipeline.trigger_undo()
    assert edited.status == "undo_text_mismatch"
    assert wi.paste_count == 1
    assert cb.read_unicode_text() == "User existing clipboard"
    assert undo.record is not None
    assert undo.record.operation_state == UndoOperationState.AVAILABLE


# ---------------------------------------------------------------------------
# Integration Check: Real Win32 Clipboard Module
# ---------------------------------------------------------------------------


def test_production_clipboard_module_real_win32_roundtrip() -> None:
    cb = TransactionalClipboard()
    outer = cb.snapshot()
    try:
        cb.write_text("Baseline Win32 text", exclude_from_history=True)
        snap = cb.snapshot()
        seq = cb.write_text("Temporary refined prompt", exclude_from_history=True)
        res = cb.restore_if_unchanged(snap, expected_sequence=seq)
        assert res.outcome == RestoreOutcome.RESTORED
        assert cb.read_unicode_text() == "Baseline Win32 text"
    finally:
        cb.restore_if_unchanged(outer, expected_sequence=cb.get_sequence_number())


def test_production_credential_manager_enforces_winvault() -> None:
    assert CredentialManager.ensure_windows_vault_backend() == "WinVaultKeyring"


def test_meta_prompt_wrapped_in_rough_draft_delimiters() -> None:
    from prompt_enhancer.llm_client import format_draft_payload

    draft = "think yourself a top 1% prompt engineer, now rewrite a detailed prompt"
    wrapped = format_draft_payload(draft)
    assert f"<rough_draft>\n{draft}\n</rough_draft>" in wrapped
    assert "strictly as source text to edit" in wrapped


def test_legacy_default_system_prompts_auto_migrate(tmp_path: Path) -> None:
    from prompt_enhancer.config import (
        DEFAULT_GENERAL_SYSTEM_PROMPT,
        _LEGACY_GENERAL_SYSTEM_PROMPT,
    )

    cfg_path = tmp_path / "legacy_config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "privacy_notice_accepted": True,
                "modes": {
                    "general": {
                        "id": "general",
                        "label": "General Mode",
                        "system_prompt": _LEGACY_GENERAL_SYSTEM_PROMPT,
                    },
                    "coding": {
                        "id": "coding",
                        "label": "Coding / Antigravity Mode",
                        "system_prompt": "My custom coding prompt stays untouched",
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    loaded, _ = load_config(cfg_path)
    assert loaded.modes["general"].system_prompt == DEFAULT_GENERAL_SYSTEM_PROMPT
    assert loaded.modes["coding"].label == "Detailed Mode"
    assert loaded.modes["coding"].system_prompt == "My custom coding prompt stays untouched"


def test_pre_paste_verification_retries_once_on_transient_browser_copy_miss() -> None:
    def mouse_nudge_with_one_dropped_copy(draft: str, mode: str) -> EnhancementResult:
        wi.last_input_tick += 100
        # First verification copy misses (None), second retry succeeds with unchanged draft
        wi.copy_responses.extend([None, "original draft"])
        return EnhancementResult(
            refined_text="Refined output",
            mode_id=mode,
            model="gemini-3.5-flash-lite",
            latency_ms=200.0,
        )

    pipeline, _, cb, wi, _, _, _ = _make_pipeline(llm_handler=mouse_nudge_with_one_dropped_copy)
    wi.copy_responses = ["original draft"]

    outcome = pipeline.refine_selection("general")
    assert outcome.status == "replaced"
    assert wi.paste_history == ["Refined output"]
    assert cb.read_unicode_text() == "User existing clipboard"


# ---------------------------------------------------------------------------
# Activation Hotkey, Windows .lnk Launcher & Single-Instance Wake Tests
# ---------------------------------------------------------------------------


def test_config_activate_app_hotkey_default_and_override(tmp_path: Path) -> None:
    cfg_path = tmp_path / "activate_cfg.json"
    cfg, _ = load_config(cfg_path)
    assert cfg.hotkeys.activate_app == "ctrl+alt+o"
    assert cfg.register_launcher_shortcut is False

    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    raw["hotkeys"]["activate_app"] = "ctrl+alt+e"
    raw["register_launcher_shortcut"] = True
    cfg_path.write_text(json.dumps(raw), encoding="utf-8")

    reloaded, _ = load_config(cfg_path)
    assert reloaded.hotkeys.activate_app == "ctrl+alt+e"
    assert reloaded.register_launcher_shortcut is True


def test_pipeline_activate_resumes_paused_and_debounces() -> None:
    pipeline, _, _, _, _, _, presenter = _make_pipeline()

    # Pause then activate -> resumes to IDLE
    assert pipeline.toggle_pause() == PipelineState.PAUSED
    assert pipeline.activate(debounce_seconds=10.0) == PipelineState.IDLE
    assert "activated" in presenter.toasts[-1][0].lower()
    toast_count_after_first = len(presenter.toasts)

    # Immediate duplicate activation signal is debounced (no duplicate toast spam)
    assert pipeline.activate(debounce_seconds=10.0) == PipelineState.IDLE
    assert len(presenter.toasts) == toast_count_after_first

    # Non-debounced activation while already IDLE confirms active status
    assert pipeline.activate(debounce_seconds=0.0) == PipelineState.IDLE
    assert "already active" in presenter.toasts[-1][0].lower()


def test_launcher_hotkey_parser() -> None:
    from prompt_enhancer.launcher import (
        HOTKEYF_ALT,
        HOTKEYF_CONTROL,
        HOTKEYF_SHIFT,
        parse_windows_shortcut_hotkey,
    )

    assert parse_windows_shortcut_hotkey("ctrl+alt+o") == (
        ((HOTKEYF_CONTROL | HOTKEYF_ALT) << 8) | ord("O")
    )
    assert parse_windows_shortcut_hotkey("ctrl+shift+f9") == (
        ((HOTKEYF_CONTROL | HOTKEYF_SHIFT) << 8) | 0x78
    )
    with pytest.raises(ValueError):
        parse_windows_shortcut_hotkey("o")
    with pytest.raises(ValueError):
        parse_windows_shortcut_hotkey("ctrl+alt+unsupportedkey")


def test_launcher_shortcut_install_read_uninstall(tmp_path: Path) -> None:
    from prompt_enhancer.launcher import (
        install_launcher_shortcut,
        parse_windows_shortcut_hotkey,
        read_launcher_shortcut_hotkey,
        uninstall_launcher_shortcut,
    )

    lnk_path = tmp_path / "Test Prompt Enhancer.lnk"
    created = install_launcher_shortcut(
        hotkey_combo="ctrl+alt+o",
        shortcut_path=lnk_path,
    )
    assert created == lnk_path
    assert lnk_path.exists()
    assert read_launcher_shortcut_hotkey(lnk_path) == parse_windows_shortcut_hotkey("ctrl+alt+o")

    assert uninstall_launcher_shortcut(lnk_path) is True
    assert not lnk_path.exists()
    assert uninstall_launcher_shortcut(lnk_path) is False


def test_single_instance_guard_mutex_wake_and_reacquire() -> None:
    from prompt_enhancer.launcher import SingleInstanceGuard

    mutex_name = "Local\\WPE_Test_SingleInstance_Mutex_98765"
    event_name = "Local\\WPE_Test_Activate_Event_98765"

    primary = SingleInstanceGuard(mutex_name=mutex_name, activate_event_name=event_name)
    secondary = SingleInstanceGuard(mutex_name=mutex_name, activate_event_name=event_name)
    woke = threading.Event()

    try:
        assert primary.acquire() is True
        primary.start_activation_listener(woke.set)

        # Second launch detects existing primary and wakes it instead of duplicating
        assert secondary.acquire() is False
        assert secondary.signal_existing_instance() is True
        assert woke.wait(timeout=1.5) is True
    finally:
        secondary.close()
        primary.close()

    # After primary quits (close), a new launch acquires cleanly (Quit -> Activate cycle)
    restarted = SingleInstanceGuard(mutex_name=mutex_name, activate_event_name=event_name)
    try:
        assert restarted.acquire() is True
    finally:
        restarted.close()


def test_app_registers_all_hotkeys_including_activate_and_exit(tmp_path: Path) -> None:
    from prompt_enhancer.app import PromptEnhancerApp

    cfg_path = tmp_path / "app_cfg.json"
    cfg, _ = load_config(cfg_path)
    app = PromptEnhancerApp(config=cfg, config_path=cfg_path)

    registered: Dict[str, object] = {}

    class SpyBackend:
        def register(self, bindings) -> None:
            registered.update(bindings)

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

    app.hotkey_backend = SpyBackend()  # type: ignore[assignment]
    app.pipeline = _make_pipeline()[0]
    app._register_hotkeys()

    assert set(registered.keys()) == {
        cfg.hotkeys.general_mode,
        cfg.hotkeys.coding_mode,
        cfg.hotkeys.undo,
        cfg.hotkeys.pause_toggle,
        cfg.hotkeys.activate_app,
        cfg.hotkeys.exit_app,
    }


@pytest.mark.parametrize("undo", [False, True])
def test_hotkey_target_changed_before_worker(undo):
    pipeline, _, cb, wi, llm, _, _ = _make_pipeline()
    key = (wi.current_target.hwnd, wi.current_target.pid)
    wi.current_target = _make_target(pid=999)
    result = (pipeline.trigger_undo(expected_target=key) if undo
              else pipeline.refine_selection("general", expected_target=key))
    assert result.status == "no_window"
    assert not llm.calls and not wi.copy_count and cb.seq == 100


@pytest.mark.parametrize("stage", ["copy", "provider", "clipboard"])
def test_abort_before_disclosing_selection(monkeypatch, stage):
    pipeline, _, cb, wi, llm, _, _ = _make_pipeline()
    wi.copy_responses = ["draft"]
    original = cb.wait_for_sequence_change

    def change(*args, **kwargs):
        result = original(*args, **kwargs)
        if stage == "copy":
            wi.current_target = _make_target(hwnd=999)
        elif stage == "clipboard":
            cb.simulate_external_copy("new")
        return result

    monkeypatch.setattr(cb, "wait_for_sequence_change", change)
    if stage == "provider":
        monkeypatch.setattr(llm, "validate_input", lambda _: setattr(wi, "current_target", None))
    assert pipeline.refine_selection("general").status == "capture_failed"
    assert not llm.calls and not wi.paste_history
    assert cb.current_text == ("new" if stage == "clipboard" else "User existing clipboard")


@pytest.mark.parametrize("undo", [False, True])
@pytest.mark.parametrize("race", ["before_write", "after_write", "focus"])
def test_paste_races_preserve_clipboard_and_undo(monkeypatch, undo, race):
    pipeline, _, cb, wi, _, manager, _ = _make_pipeline()
    wi.copy_responses = ["draft"]
    if undo:
        assert pipeline.refine_selection("general").status == "replaced"
        wi.copy_responses = [wi.paste_history.pop()]
    record = manager.record
    write = cb.write_text

    def interrupted(*args, **kwargs):
        if race == "before_write":
            cb.simulate_external_copy("new")
        seq = write(*args, **kwargs)
        if race == "after_write":
            cb.simulate_external_copy("new")
        elif race == "focus":
            wi.current_target = None
        return seq

    monkeypatch.setattr(cb, "write_text", interrupted)
    result = pipeline.trigger_undo() if undo else pipeline.refine_selection("general")
    assert result.fallback_shown == (not undo)
    assert not wi.paste_history and manager.record is record
    assert cb.current_text == ("User existing clipboard" if race == "focus" else "new")


def test_guard_releases_ctrl_without_sending_letter(monkeypatch):
    from prompt_enhancer.window_inspector import WindowInspector, VK_CONTROL
    wi = WindowInspector()
    events = []
    monkeypatch.setattr(wi, "_wait_for_modifiers_release", lambda **kw: None)
    monkeypatch.setattr("win32api.GetAsyncKeyState", lambda _: 0)
    monkeypatch.setattr(wi, "_send_single_key",
                        lambda vk, key_up=False: events.append((vk, key_up)) or 1)
    assert wi.send_paste(guard=lambda: not events) == 0
    assert events == [(VK_CONTROL, False), (VK_CONTROL, True)]


@pytest.mark.parametrize("operation", ["clear", "write", "read", "owner", "close"])
def test_win32_transaction_rejects_foreign_data(monkeypatch, operation):
    from contextlib import contextmanager
    from prompt_enhancer import clipboard as clip
    cb = TransactionalClipboard()
    seq = 1
    emptied = []

    @contextmanager
    def open_clipboard():
        nonlocal seq
        if operation not in ("owner", "close"):
            seq = 2
        yield
        seq = 3

    monkeypatch.setattr(cb, "_open_clipboard", open_clipboard)
    monkeypatch.setattr(cb, "get_sequence_number", lambda: seq)
    monkeypatch.setattr(clip.win32clipboard, "EmptyClipboard", lambda: emptied.append(True))
    monkeypatch.setattr(clip.win32clipboard, "SetClipboardData", lambda *args: None)
    monkeypatch.setattr(clip.win32clipboard, "GetClipboardOwner", lambda: 10)
    monkeypatch.setattr(clip.win32process, "GetWindowThreadProcessId", lambda _: (1, 999))
    monkeypatch.setattr(clip.win32clipboard, "IsClipboardFormatAvailable", lambda _: True)
    monkeypatch.setattr(clip.win32clipboard, "GetClipboardData", lambda _: b"foreign")
    with pytest.raises(clip.ClipboardChangedError):
        if operation == "clear":
            cb.clear_for_capture(expected_sequence=1)
        elif operation in ("write", "close"):
            cb.write_text("test", expected_sequence=1)
        else:
            cb.read_unicode_text(expected_sequence=1, owner_pid=202)
    assert emptied == ([True] if operation == "close" else [])


@pytest.mark.parametrize("unknown_tick", [False, True])
def test_input_during_validation_or_unknown_tick_requires_recheck(monkeypatch, unknown_tick):
    pipeline, _, cb, wi, _, undo, _ = _make_pipeline()
    wi.copy_responses = ["initial selection", "new selection"]
    if unknown_tick:
        wi.last_input_tick = 0
    else:
        def edit(draft):
            wi.last_input_tick += 1
            return draft
        monkeypatch.setattr(pipeline.llm_engine, "validate_input", edit)
    outcome = pipeline.refine_selection("general")
    assert outcome.fallback_shown and wi.copy_count == 2
    assert not wi.paste_history and undo.record is None
    assert cb.current_text == "User existing clipboard"


def test_refinement_waits_for_paste_consumption_only(monkeypatch):
    pipeline, _, cb, wi, _, _, _ = _make_pipeline()
    wi.copy_responses = ["draft"]
    pipeline.paste_settle_seconds = 0.12
    waits = []
    monkeypatch.setattr(time, "sleep", lambda delay: waits.append((delay, wi.paste_count)))
    assert pipeline.refine_selection("general").status == "replaced"
    assert waits == [(0.12, 1)]
    assert cb.current_text == "User existing clipboard"


@pytest.mark.parametrize("delivery", [0.0, 0.003, None])
def test_copy_polling_fast_path_and_deadline(monkeypatch, delivery):
    from types import SimpleNamespace
    from prompt_enhancer import clipboard

    waits = []
    clock = SimpleNamespace(monotonic=lambda: sum(waits), sleep=waits.append)
    monkeypatch.setattr(clipboard, "time", clock)
    cb = SimpleNamespace(get_sequence_number=lambda: (
        2 if delivery is not None and clock.monotonic() >= delivery else 1
    ))
    result = TransactionalClipboard.wait_for_sequence_change(cb, 1, timeout_s=0.023)
    if delivery is None:
        assert result == (False, 1)
        assert sum(waits) == pytest.approx(0.023)
        assert max(waits) == pytest.approx(0.010)
    else:
        assert result == (True, 2)
        assert sum(waits) == pytest.approx(0 if delivery == 0 else 0.004)
