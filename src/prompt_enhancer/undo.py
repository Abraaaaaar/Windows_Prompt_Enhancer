"""Dedicated one-level in-memory Undo State Manager.

Security & safety invariants:
- Volatile process memory ONLY (cleared on exit; never persisted to disk).
- Authorizes undo replacement ONLY when:
  1. An `AVAILABLE` UndoRecord exists, AND
  2. Active target window `(hwnd, pid)` matches the original replacement target, AND
  3. Current selected text matches `refined_text` exactly.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional, Tuple


class UndoOperationState(str, Enum):
    AVAILABLE = "AVAILABLE"
    RESTORED = "RESTORED"
    INVALIDATED = "INVALIDATED"


@dataclass
class UndoRecord:
    original_draft: str
    refined_text: str
    target_window_hwnd: int
    target_window_pid: int
    app_identity: str
    operation_state: UndoOperationState = UndoOperationState.AVAILABLE


class UndoManager:
    """Maintains a single-slot volatile UndoRecord with strict verification gates."""

    def __init__(self) -> None:
        self._record: Optional[UndoRecord] = None

    @property
    def record(self) -> Optional[UndoRecord]:
        return self._record

    def store(
        self,
        original_draft: str,
        refined_text: str,
        target_window_hwnd: int,
        target_window_pid: int,
        app_identity: str,
    ) -> UndoRecord:
        self._record = UndoRecord(
            original_draft=original_draft,
            refined_text=refined_text,
            target_window_hwnd=target_window_hwnd,
            target_window_pid=target_window_pid,
            app_identity=app_identity,
            operation_state=UndoOperationState.AVAILABLE,
        )
        return self._record

    def verify_window(self, current_hwnd: int, current_pid: int) -> Tuple[bool, str]:
        if self._record is None:
            return False, "No recent refinement available to undo."
        if self._record.operation_state != UndoOperationState.AVAILABLE:
            return False, f"Undo unavailable (state: {self._record.operation_state.value})."
        if (
            current_hwnd != self._record.target_window_hwnd
            or current_pid != self._record.target_window_pid
        ):
            return False, "Undo aborted: active window differs from original target."
        return True, "Target window verified."

    def verify_text_match(self, current_text: Optional[str]) -> Tuple[bool, str]:
        if self._record is None or self._record.operation_state != UndoOperationState.AVAILABLE:
            return False, "No active undo record."
        if not current_text:
            return False, "Undo skipped: highlight the refined text first to verify match."
        # Normalize CRLF vs LF differences that some Windows editors introduce on paste/copy.
        norm_current = current_text.replace("\r\n", "\n")
        norm_refined = self._record.refined_text.replace("\r\n", "\n")
        if norm_current != norm_refined:
            return False, "Undo aborted: text no longer matches the refined prompt."
        return True, "Refined text verified."

    def mark_restored(self) -> None:
        if self._record is not None:
            self._record.operation_state = UndoOperationState.RESTORED

    def invalidate(self) -> None:
        if self._record is not None:
            self._record.operation_state = UndoOperationState.INVALIDATED

    def clear(self) -> None:
        self._record = None
