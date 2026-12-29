"""Core Focus-Verified Prompt Refinement & Gated Undo State Machine.

Implements the exact lifecycle transitions defined in Section 3 of the Build Spec:
- UNINITIALIZED -> IDLE <-> PAUSED
- IDLE -> CAPTURING -> REFINING -> VERIFYING_TARGET -> IDLE
- Single-flight concurrency guard (rejects overlapping triggers cleanly)
- Explicit selection only by default (`auto_select_enabled=False`; never sends Ctrl+A)
- Pre-paste target window + draft-unchanged verification with manual-insert fallback UI
- Conditional clipboard restoration on every exit path
- Dedicated gated one-level in-memory undo
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional

from prompt_enhancer.clipboard import ClipboardLockError, ClipboardSnapshot, TransactionalClipboard
from prompt_enhancer.config import AppConfig
from prompt_enhancer.llm_client import (
    AuthenticationError,
    InputValidationError,
    OutputValidationError,
    PromptEnhancementEngine,
    PromptEnhancerError,
    RateLimitError,
    RequestTimeoutError,
)
from prompt_enhancer.stats import SessionStats
from prompt_enhancer.ui import StatusPresenter
from prompt_enhancer.undo import UndoManager
from prompt_enhancer.window_inspector import TargetContext, WindowInspector

logger = logging.getLogger("prompt_enhancer.pipeline")


class PipelineState(str, Enum):
    UNINITIALIZED = "UNINITIALIZED"
    IDLE = "IDLE"
    PAUSED = "PAUSED"
    CAPTURING = "CAPTURING"
    REFINING = "REFINING"
    VERIFYING_TARGET = "VERIFYING_TARGET"


@dataclass
class OperationOutcome:
    status: str
    detail: str
    fallback_shown: bool = False
    restore_outcome: Optional[str] = None


class RefinementPipeline:
    """Thread-safe orchestrator for safe in-place refinement and gated undo."""

    def __init__(
        self,
        config: AppConfig,
        clipboard: TransactionalClipboard,
        window_inspector: WindowInspector,
        llm_engine: PromptEnhancementEngine,
        undo_manager: UndoManager,
        presenter: StatusPresenter,
        paste_settle_seconds: float = 0.12,
        on_state_change: Optional[Callable[[PipelineState], None]] = None,
        session_stats: Optional[SessionStats] = None,
    ) -> None:
        self.config = config
        self.clipboard = clipboard
        self.window_inspector = window_inspector
        self.llm_engine = llm_engine
        self.undo_manager = undo_manager
        self.presenter = presenter
        self.paste_settle_seconds = paste_settle_seconds
        self._on_state_change = on_state_change
        self.session_stats = session_stats or SessionStats()

        self._state = PipelineState.UNINITIALIZED
        self._state_lock = threading.Lock()
        self._op_lock = threading.Lock()
        self._last_activate_monotonic = 0.0

    @property
    def state(self) -> PipelineState:
        with self._state_lock:
            return self._state

    def _notify_state(self, new_state: PipelineState) -> None:
        if self._on_state_change is not None:
            try:
                self._on_state_change(new_state)
            except Exception:
                pass

    def _set_state(self, new_state: PipelineState) -> None:
        with self._state_lock:
            self._state = new_state
        self._notify_state(new_state)

    def is_auto_select_allowed(self, app_identity: str) -> bool:
        """Return True ONLY when opt-in Ctrl+A is enabled AND `app_identity` is explicitly allowlisted."""
        if not self.config.auto_select_enabled:
            return False
        normalized = app_identity.strip().lower()
        if not normalized:
            return False
        allowset = {entry.strip().lower() for entry in self.config.auto_select_allowlist if entry.strip()}
        return normalized in allowset

    def initialize(self, has_api_key: bool) -> bool:
        """Transition UNINITIALIZED -> IDLE only when privacy notice + key are confirmed."""
        if not self.config.privacy_notice_accepted or not has_api_key:
            self._set_state(PipelineState.UNINITIALIZED)
            return False
        self._set_state(PipelineState.IDLE)
        return True

    def toggle_pause(self) -> PipelineState:
        changed_state: Optional[PipelineState] = None
        with self._state_lock:
            if self._state == PipelineState.IDLE:
                self._state = PipelineState.PAUSED
                changed_state = self._state
                self.presenter.show_toast("PromptChord paused.", level="warning")
                logger.info("Lifecycle state -> PAUSED")
            elif self._state == PipelineState.PAUSED:
                self._state = PipelineState.IDLE
                changed_state = self._state
                self.presenter.show_toast("PromptChord resumed.", level="success")
                logger.info("Lifecycle state -> IDLE")
            current = self._state
        if changed_state is not None:
            self._notify_state(changed_state)
        return current

    def activate(self, debounce_seconds: float = 1.2) -> PipelineState:
        """Activate/resume the utility (turns PAUSED -> IDLE or confirms active)."""
        now = time.monotonic()
        changed_state: Optional[PipelineState] = None
        with self._state_lock:
            if self._state == PipelineState.UNINITIALIZED:
                return self._state
            if now - self._last_activate_monotonic < debounce_seconds:
                return self._state
            self._last_activate_monotonic = now

            if self._state == PipelineState.PAUSED:
                self._state = PipelineState.IDLE
                changed_state = self._state
                self.presenter.show_toast("PromptChord activated.", level="success")
                logger.info("Lifecycle state -> IDLE (activated)")
            elif self._state == PipelineState.IDLE:
                self.presenter.show_toast(
                    "PromptChord is already active.", level="info", duration_ms=1800
                )
            current = self._state
        if changed_state is not None:
            self._notify_state(changed_state)
        return current

    def _capture_selection(
        self,
        allow_auto_select: bool = False,
    ) -> tuple[Optional[str], Optional[ClipboardSnapshot], int, str]:
        """Snapshot clipboard, clear, trigger Ctrl+C, and read selected text.

        Never sends Ctrl+A unless `allow_auto_select` is explicitly True (which
        itself requires both `auto_select_enabled=True` AND target app in
        `auto_select_allowlist`).
        Returns `(captured_text_or_none, snapshot, last_utility_seq, error_reason)`.
        """
        try:
            snap = self.clipboard.snapshot()
            pre_copy_seq = self.clipboard.clear_for_capture(exclude_from_history=True)
            snap.utility_write_sequence_number = pre_copy_seq
        except ClipboardLockError:
            return None, None, 0, "Clipboard is busy; try again."

        sent = self.window_inspector.send_copy()
        if sent == 0:
            self.clipboard.restore_if_unchanged(snap, expected_sequence=pre_copy_seq)
            return None, snap, pre_copy_seq, "Simulated Ctrl+C was blocked by Windows."

        changed, post_copy_seq = self.clipboard.wait_for_sequence_change(
            pre_copy_seq, timeout_s=self.config.copy_timeout_seconds
        )
        if not changed and allow_auto_select:
            # Explicit opt-in per-app fallback: select all field contents and copy once.
            sel_sent = self.window_inspector.send_select_all()
            if sel_sent > 0:
                if self.paste_settle_seconds > 0:
                    time.sleep(0.03)
                copy_sent = self.window_inspector.send_copy()
                if copy_sent > 0:
                    changed, post_copy_seq = self.clipboard.wait_for_sequence_change(
                        pre_copy_seq, timeout_s=self.config.copy_timeout_seconds
                    )

        if not changed:
            self.clipboard.restore_if_unchanged(snap, expected_sequence=pre_copy_seq)
            return None, snap, pre_copy_seq, "No text selected. Highlight draft text first."

        snap.utility_write_sequence_number = post_copy_seq
        try:
            captured_text = self.clipboard.read_unicode_text()
        except ClipboardLockError:
            self.clipboard.restore_if_unchanged(snap, expected_sequence=post_copy_seq)
            return None, snap, post_copy_seq, "Clipboard locked while reading selection."

        if not captured_text or not captured_text.strip():
            self.clipboard.restore_if_unchanged(snap, expected_sequence=post_copy_seq)
            return None, snap, post_copy_seq, "Selected text is empty."

        return captured_text, snap, post_copy_seq, ""

    def _verify_target_unchanged(
        self,
        target: TargetContext,
        post_capture_seq: int,
        post_capture_input_tick: int,
    ) -> tuple[bool, int, str]:
        """Verify target window is still focused AND draft selection has not changed.

        Returns `(verified_ok, latest_utility_seq, abort_reason)`.
        """
        # 1. Verify active window identity (HWND + PID)
        if not self.window_inspector.is_same_foreground(target):
            return False, post_capture_seq, (
                f"Active window changed away from {target.app_identity} during refinement."
            )

        # 2. Check whether user copied something else to the clipboard mid-request
        current_seq = self.clipboard.get_sequence_number()
        if current_seq != post_capture_seq:
            return False, post_capture_seq, (
                "Clipboard changed externally during refinement; preserving your new clipboard item."
            )

        # 3. Check if any user input occurred during the API call (without logging keystrokes)
        current_tick = self.window_inspector.get_last_input_tick()
        if current_tick == post_capture_input_tick:
            return True, post_capture_seq, ""

        # User moved/clicked/typed during API latency — perform non-destructive selection check.
        verify_base_seq = post_capture_seq
        verify_seq = post_capture_seq
        changed = False
        for attempt in range(2):
            try:
                verify_base_seq = self.clipboard.clear_for_capture(exclude_from_history=True)
            except ClipboardLockError:
                return False, post_capture_seq, "Clipboard locked during pre-paste verification."

            sent = self.window_inspector.send_copy()
            if sent == 0:
                return False, verify_base_seq, "Pre-paste verification copy was blocked."

            changed, verify_seq = self.clipboard.wait_for_sequence_change(
                verify_base_seq, timeout_s=self.config.copy_timeout_seconds
            )
            if changed:
                break
            if attempt == 0 and self.paste_settle_seconds > 0:
                time.sleep(0.04)

        if not changed:
            return False, verify_base_seq, (
                "Selection was cleared or edited during refinement; your edits were left untouched."
            )

        try:
            rechecked = self.clipboard.read_unicode_text() or ""
        except ClipboardLockError:
            return False, verify_seq, "Clipboard locked while verifying draft integrity."

        if rechecked.replace("\r\n", "\n") != target.original_draft.replace("\r\n", "\n"):
            return False, verify_seq, (
                "Draft text changed during refinement; your edits were left untouched."
            )

        return True, verify_seq, ""

    def refine_selection(self, mode_id: str) -> OperationOutcome:
        """Execute one complete, safe, focus-verified refinement lifecycle."""
        current_state = self.state
        if current_state == PipelineState.UNINITIALIZED or not self.config.privacy_notice_accepted:
            self.presenter.show_toast(
                "Complete first-run privacy & API key setup first.", level="error"
            )
            return OperationOutcome(status="uninitialized", detail="Setup incomplete.")
        if current_state == PipelineState.PAUSED:
            return OperationOutcome(status="paused", detail="Utility is paused.")
        if mode_id not in self.config.modes:
            return OperationOutcome(status="invalid_mode", detail=f"Unknown mode '{mode_id}'.")

        if not self._op_lock.acquire(blocking=False):
            self.presenter.show_toast("Refinement already in progress...", level="warning", duration_ms=1400)
            return OperationOutcome(status="busy", detail="Overlapping request ignored.")

        try:
            self._set_state(PipelineState.CAPTURING)

            target = self.window_inspector.capture_foreground()
            if target is None:
                self.presenter.show_toast("No active target window detected.", level="error")
                return OperationOutcome(status="no_window", detail="No foreground window.")

            if target.privilege_mismatch:
                msg = (
                    f"{target.app_identity} is running as Administrator; "
                    "Windows blocks simulated copy/paste from a standard process."
                )
                logger.warning("Privilege mismatch on target=%s", target.app_identity)
                self.presenter.show_toast(msg, level="error", duration_ms=4200)
                return OperationOutcome(status="privilege_mismatch", detail=msg)

            draft, snapshot, util_seq, capture_err = self._capture_selection(
                allow_auto_select=self.is_auto_select_allowed(target.app_identity)
            )
            if draft is None or snapshot is None:
                self.presenter.show_toast(capture_err, level="warning", duration_ms=2600)
                return OperationOutcome(status="capture_failed", detail=capture_err)

            target.original_draft = draft

            # Pre-validate input bounds BEFORE switching to REFINING / API call
            try:
                self.llm_engine.validate_input(draft)
            except InputValidationError as exc:
                res = self.clipboard.restore_if_unchanged(snapshot, expected_sequence=util_seq)
                self.presenter.show_toast(str(exc), level="error", duration_ms=3400)
                return OperationOutcome(
                    status="input_invalid",
                    detail=str(exc),
                    restore_outcome=res.outcome.value,
                )

            # Let our own simulated Ctrl+C input tick settle before capturing baseline user tick.
            if self.paste_settle_seconds > 0:
                time.sleep(0.05)
            post_capture_input_tick = self.window_inspector.get_last_input_tick()
            mode_label = self.config.modes[mode_id].label
            self._set_state(PipelineState.REFINING)
            self.presenter.show_toast(f"Refining ({mode_label})...", level="info", duration_ms=0)
            logger.info(
                "Refining mode=%s app=%s input_chars=%d",
                mode_id,
                target.app_identity,
                len(draft),
            )

            try:
                result = self.llm_engine.enhance(draft, mode_id)
            except (
                AuthenticationError,
                RateLimitError,
                RequestTimeoutError,
                OutputValidationError,
                PromptEnhancerError,
            ) as exc:
                self.session_stats.record_failure()
                res = self.clipboard.restore_if_unchanged(snapshot, expected_sequence=util_seq)
                logger.warning("Refinement failed mode=%s error=%s", mode_id, type(exc).__name__)
                self.presenter.show_toast(str(exc), level="error", duration_ms=4000)
                return OperationOutcome(
                    status="api_error",
                    detail=str(exc),
                    restore_outcome=res.outcome.value,
                )

            # Verify target window focus and unchanged draft before pasting
            self._set_state(PipelineState.VERIFYING_TARGET)
            verified, latest_util_seq, abort_reason = self._verify_target_unchanged(
                target=target,
                post_capture_seq=util_seq,
                post_capture_input_tick=post_capture_input_tick,
            )
            if not verified:
                self.session_stats.record_success(
                    latency_ms=result.latency_ms,
                    prompt_tokens=result.prompt_tokens,
                    output_tokens=result.output_tokens,
                    fallback=True,
                )
                res = self.clipboard.restore_if_unchanged(snapshot, expected_sequence=latest_util_seq)
                logger.info(
                    "Auto-paste aborted (%s); opening fallback UI; restore=%s",
                    abort_reason,
                    res.outcome.value,
                )
                self.presenter.show_fallback_dialog(abort_reason, result.refined_text)
                return OperationOutcome(
                    status="aborted_to_fallback",
                    detail=abort_reason,
                    fallback_shown=True,
                    restore_outcome=res.outcome.value,
                )

            # Safe to paste in place
            try:
                paste_seq = self.clipboard.write_text(
                    result.refined_text, exclude_from_history=True
                )
            except ClipboardLockError as exc:
                self.presenter.show_fallback_dialog(
                    "Clipboard locked before paste; copy manually below.",
                    result.refined_text,
                )
                return OperationOutcome(
                    status="clipboard_lock_fallback",
                    detail=str(exc),
                    fallback_shown=True,
                )

            sent = self.window_inspector.send_paste()
            if sent == 0:
                res = self.clipboard.restore_if_unchanged(snapshot, expected_sequence=paste_seq)
                self.presenter.show_fallback_dialog(
                    "Windows blocked simulated Ctrl+V; copy manually below.",
                    result.refined_text,
                )
                return OperationOutcome(
                    status="paste_blocked_fallback",
                    detail="SendInput Ctrl+V returned 0.",
                    fallback_shown=True,
                    restore_outcome=res.outcome.value,
                )

            # Allow target app to consume the pasted clipboard payload before restoring prior clipboard
            if self.paste_settle_seconds > 0:
                time.sleep(self.paste_settle_seconds)

            self.undo_manager.store(
                original_draft=target.original_draft,
                refined_text=result.refined_text,
                target_window_hwnd=target.hwnd,
                target_window_pid=target.pid,
                app_identity=target.app_identity,
            )

            restore_res = self.clipboard.restore_if_unchanged(
                snapshot, expected_sequence=paste_seq
            )
            self.session_stats.record_success(
                latency_ms=result.latency_ms,
                prompt_tokens=result.prompt_tokens,
                output_tokens=result.output_tokens,
                fallback=False,
            )
            logger.info(
                "Refinement complete mode=%s app=%s output_chars=%d latency_ms=%.0f restore=%s",
                mode_id,
                target.app_identity,
                len(result.refined_text),
                result.latency_ms,
                restore_res.outcome.value,
            )
            self.presenter.show_toast("Done", level="success", duration_ms=1800)
            return OperationOutcome(
                status="replaced",
                detail="Refined prompt pasted in place.",
                restore_outcome=restore_res.outcome.value,
            )
        finally:
            if self.state != PipelineState.PAUSED and self.state != PipelineState.UNINITIALIZED:
                self._set_state(PipelineState.IDLE)
            self._op_lock.release()

    def trigger_undo(self) -> OperationOutcome:
        """Gated one-level in-memory undo: requires original window + exact refined text match."""
        current_state = self.state
        if current_state == PipelineState.UNINITIALIZED:
            return OperationOutcome(status="uninitialized", detail="Setup incomplete.")
        if current_state == PipelineState.PAUSED:
            return OperationOutcome(status="paused", detail="Utility is paused.")

        if not self._op_lock.acquire(blocking=False):
            self.presenter.show_toast("Operation in progress; try undo again.", level="warning")
            return OperationOutcome(status="busy", detail="Overlapping request ignored.")

        try:
            target = self.window_inspector.capture_foreground()
            if target is None:
                self.presenter.show_toast("Undo skipped: no active window.", level="warning")
                return OperationOutcome(status="no_window", detail="No foreground window.")

            win_ok, win_reason = self.undo_manager.verify_window(target.hwnd, target.pid)
            if not win_ok:
                self.presenter.show_toast(win_reason, level="warning", duration_ms=3000)
                return OperationOutcome(status="undo_window_mismatch", detail=win_reason)

            if target.privilege_mismatch:
                msg = f"Undo blocked: {target.app_identity} is elevated."
                self.presenter.show_toast(msg, level="error", duration_ms=3400)
                return OperationOutcome(status="privilege_mismatch", detail=msg)

            selected_text, snapshot, util_seq, capture_err = self._capture_selection()
            if snapshot is None:
                self.presenter.show_toast(capture_err, level="warning", duration_ms=2800)
                return OperationOutcome(status="undo_capture_failed", detail=capture_err)

            text_ok, text_reason = self.undo_manager.verify_text_match(selected_text)
            if not text_ok:
                res = self.clipboard.restore_if_unchanged(snapshot, expected_sequence=util_seq)
                self.presenter.show_toast(text_reason, level="warning", duration_ms=3400)
                return OperationOutcome(
                    status="undo_text_mismatch",
                    detail=text_reason,
                    restore_outcome=res.outcome.value,
                )

            assert self.undo_manager.record is not None
            original_draft = self.undo_manager.record.original_draft

            try:
                paste_seq = self.clipboard.write_text(original_draft, exclude_from_history=True)
            except ClipboardLockError as exc:
                self.presenter.show_toast("Undo failed: clipboard locked.", level="error")
                return OperationOutcome(status="undo_clipboard_lock", detail=str(exc))

            sent = self.window_inspector.send_paste()
            if sent == 0:
                res = self.clipboard.restore_if_unchanged(snapshot, expected_sequence=paste_seq)
                self.presenter.show_toast("Undo blocked by Windows.", level="error")
                return OperationOutcome(
                    status="undo_paste_blocked",
                    detail="SendInput Ctrl+V returned 0.",
                    restore_outcome=res.outcome.value,
                )

            if self.paste_settle_seconds > 0:
                time.sleep(self.paste_settle_seconds)

            self.undo_manager.mark_restored()
            self.session_stats.record_undo()
            restore_res = self.clipboard.restore_if_unchanged(
                snapshot, expected_sequence=paste_seq
            )
            logger.info(
                "Undo restored original draft in app=%s restore=%s",
                target.app_identity,
                restore_res.outcome.value,
            )
            self.presenter.show_toast("Original draft restored.", level="success", duration_ms=2200)
            return OperationOutcome(
                status="restored",
                detail="Original draft restored.",
                restore_outcome=restore_res.outcome.value,
            )
        finally:
            self._op_lock.release()
