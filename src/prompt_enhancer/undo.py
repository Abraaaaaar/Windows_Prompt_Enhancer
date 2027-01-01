"""Dedicated one-level in-memory Undo State Manager.

Security & safety invariants:
- Volatile process memory ONLY (cleared on exit; never persisted to disk).
- Authorizes undo replacement ONLY when:
  1. An `AVAILABLE` UndoRecord exists, AND
  2. Active target window `(hwnd, pid)` matches the original replacement target, AND
  3. Current selected text matches the refinement after editor-specific newline handling.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from functools import wraps
from enum import Enum
from typing import Optional, Tuple


class UndoOperationState(str, Enum):
    AVAILABLE = "AVAILABLE"
    RESTORED = "RESTORED"
    INVALIDATED = "INVALIDATED"


@dataclass
class UndoRecord:
    original_draft: str = field(repr=False)
    refined_text: str = field(repr=False)
    target_window_hwnd: int
    target_window_pid: int
    app_identity: str
    operation_state: UndoOperationState = UndoOperationState.AVAILABLE


def _paragraph_end(text: str) -> str:
    if text.endswith("\r\n"):
        return "\r\n"
    return text[-1:] if text.endswith(("\r", "\n")) else ""


def replacement_text(app_identity: str, selected: str, replacement: str) -> str:
    """Keep the selected Word paragraph boundary without joining adjacent paragraphs."""
    if app_identity.casefold() != "winword.exe":
        return replacement
    end = _paragraph_end(selected)
    body = replacement.removesuffix(_paragraph_end(replacement))
    # A Word selection may contain the separator before the next word.
    if selected.removesuffix(end).endswith(" ") and not body.endswith(" "):
        body += " "
    return body + end


def _locked(method):
    @wraps(method)
    def checked(self, *args, **kwargs):
        with self._lock:
            if self._record is not None and time.monotonic() >= self._deadline:
                self._release()
            return method(self, *args, **kwargs)
    return checked


class UndoManager:
    """Maintains a single-slot volatile UndoRecord with strict verification gates."""

    def __init__(self) -> None:
        self._record: Optional[UndoRecord] = None
        self._lock = threading.RLock()
        self._deadline = 0.0
        self._timer: Optional[threading.Timer] = None

    def _release(self, state=UndoOperationState.INVALIDATED) -> None:
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if self._record:
            self._record.original_draft = self._record.refined_text = ""
            self._record.operation_state = state
            if state != UndoOperationState.RESTORED:
                self._record = None

    def _expire(self, record):
        with self._lock:
            if self._record is record:
                self._release()

    @property
    @_locked
    def record(self) -> Optional[UndoRecord]:
        return self._record

    @_locked
    def store(
        self,
        original_draft: str,
        refined_text: str,
        target_window_hwnd: int,
        target_window_pid: int,
        app_identity: str,
    ) -> UndoRecord:
        self._release()
        self._record = UndoRecord(
            original_draft=original_draft,
            refined_text=refined_text,
            target_window_hwnd=target_window_hwnd,
            target_window_pid=target_window_pid,
            app_identity=app_identity,
            operation_state=UndoOperationState.AVAILABLE,
        )
        lifetime = 600
        self._deadline = time.monotonic() + lifetime
        self._timer = threading.Timer(lifetime, self._expire, args=(self._record,))
        self._timer.daemon = True
        self._timer.start()
        return self._record

    @_locked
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

    @_locked
    def verify_text_match(self, current_text: Optional[str]) -> Tuple[bool, str]:
        if self._record is None or self._record.operation_state != UndoOperationState.AVAILABLE:
            return False, "No active undo record."
        if not current_text:
            return False, "Undo skipped: highlight the refined text first to verify match."
        # Normalize CRLF vs LF differences that some Windows editors introduce on paste/copy.
        norm_current = current_text.replace("\r\n", "\n")
        norm_refined = self._record.refined_text.replace("\r\n", "\n")
        if self._record.app_identity.casefold() == "winword.exe":
            # Allow one Word separator before an optional paragraph mark.
            norm_current = norm_current.replace("\r", "\n")
            norm_refined = norm_refined.replace("\r", "\n")
            if not norm_refined.endswith("\n"):
                norm_current = norm_current.removesuffix("\n")
            if not norm_refined.endswith(" "):
                norm_current = norm_current.removesuffix(" ")
        if norm_current != norm_refined:
            return False, "Undo aborted: text no longer matches the refined prompt."
        return True, "Refined text verified."

    @_locked
    def mark_restored(self) -> None:
        self._release(UndoOperationState.RESTORED)

    @_locked
    def invalidate(self) -> None:
        self._release()

    @_locked
    def clear(self) -> None:
        self._release()
