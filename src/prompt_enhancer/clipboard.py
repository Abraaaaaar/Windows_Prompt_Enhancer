"""Transactional Windows Clipboard Manager.

Provides:
- Clipboard sequence-number tracking (`GetClipboardSequenceNumber`).
- Multi-format snapshot/restore preserving plain text and rich formats
  (`HTML Format`, `Rich Text Format`, `CF_DIB`, `CF_HDROP`, etc.) where safe.
- Windows Clipboard History & Cloud Sync exclusion flags on utility writes and
  restores so transient prompts do not pollute `Win+V` history.
- Conditional restoration that never overwrites newer items copied by the user
  or another application mid-request.
"""

from __future__ import annotations

import ctypes
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Iterator, List, Optional, Tuple

import pywintypes
import win32clipboard
import win32con

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.GetClipboardData.argtypes = [ctypes.c_uint]
_user32.GetClipboardData.restype = ctypes.c_void_p

_kernel32.GlobalSize.argtypes = [ctypes.c_void_p]
_kernel32.GlobalSize.restype = ctypes.c_size_t

_kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
_kernel32.GlobalLock.restype = ctypes.c_void_p

_kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
_kernel32.GlobalUnlock.restype = ctypes.c_int

_UNSUPPORTED_STANDARD_FORMATS = {
    win32con.CF_BITMAP,
    win32con.CF_METAFILEPICT,
    win32con.CF_PALETTE,
    win32con.CF_ENHMETAFILE,
    win32con.CF_OWNERDISPLAY,
    win32con.CF_DSPTEXT,
    win32con.CF_DSPBITMAP,
    win32con.CF_DSPMETAFILEPICT,
    win32con.CF_DSPENHMETAFILE,
}

_EXCLUSION_FORMAT_NAMES = (
    "ExcludeClipboardContentFromMonitorProcessing",
    "CanIncludeInClipboardHistory",
    "CanUploadToCloudClipboard",
)

_DWORD_ZERO = b"\x00\x00\x00\x00"
DEFAULT_MAX_FORMAT_BYTES = 16 * 1024 * 1024  # 16 MiB safety cap per format


class ClipboardLockError(RuntimeError):
    """Raised when the Windows clipboard remains locked beyond timeout."""


class RestoreOutcome(str, Enum):
    RESTORED = "restored"
    RESTORED_EMPTY = "restored_empty"
    SKIPPED_EXTERNAL_CHANGE = "skipped_external_change"
    FAILED_LOCK = "failed_lock"


@dataclass
class ClipboardSnapshot:
    """Ephemeral in-memory snapshot captured before a refinement or undo operation."""

    sequence_number: int
    formats_payload: Dict[int, bytes | str] = field(default_factory=dict)
    format_names: Dict[int, str] = field(default_factory=dict)
    skipped_formats: List[str] = field(default_factory=list)
    utility_write_sequence_number: Optional[int] = None


@dataclass
class RestoreResult:
    outcome: RestoreOutcome
    expected_sequence: int
    observed_sequence: int
    restored_format_count: int = 0
    detail: str = ""


class TransactionalClipboard:
    """Sequence-tracked, multi-format Windows clipboard manager."""

    def __init__(
        self,
        lock_timeout_s: float = 0.6,
        lock_poll_interval_s: float = 0.01,
        max_format_bytes: int = DEFAULT_MAX_FORMAT_BYTES,
    ) -> None:
        self.lock_timeout_s = lock_timeout_s
        self.lock_poll_interval_s = lock_poll_interval_s
        self.max_format_bytes = max_format_bytes
        self._exclusion_format_ids: Dict[str, int] = {
            name: win32clipboard.RegisterClipboardFormat(name)
            for name in _EXCLUSION_FORMAT_NAMES
        }
        self._exclusion_id_set = set(self._exclusion_format_ids.values())

    def get_sequence_number(self) -> int:
        return int(win32clipboard.GetClipboardSequenceNumber())

    @staticmethod
    def get_format_name(fmt: int) -> str:
        standard_names = {
            win32con.CF_TEXT: "CF_TEXT",
            win32con.CF_OEMTEXT: "CF_OEMTEXT",
            win32con.CF_UNICODETEXT: "CF_UNICODETEXT",
            win32con.CF_LOCALE: "CF_LOCALE",
            win32con.CF_DIB: "CF_DIB",
            win32con.CF_DIBV5: "CF_DIBV5",
            win32con.CF_HDROP: "CF_HDROP",
            win32con.CF_BITMAP: "CF_BITMAP",
            win32con.CF_ENHMETAFILE: "CF_ENHMETAFILE",
            win32con.CF_METAFILEPICT: "CF_METAFILEPICT",
            win32con.CF_PALETTE: "CF_PALETTE",
        }
        if fmt in standard_names:
            return standard_names[fmt]
        if fmt >= 0xC000:
            try:
                return str(win32clipboard.GetClipboardFormatName(fmt))
            except pywintypes.error:
                return f"RegisteredFormat({fmt})"
        return f"Format({fmt})"

    @contextmanager
    def _open_clipboard(self) -> Iterator[None]:
        deadline = time.monotonic() + self.lock_timeout_s
        last_err: Optional[Exception] = None
        while True:
            try:
                win32clipboard.OpenClipboard()
                break
            except pywintypes.error as exc:
                last_err = exc
                if time.monotonic() >= deadline:
                    raise ClipboardLockError(
                        f"Clipboard locked for >{self.lock_timeout_s:.2f}s."
                    ) from last_err
                time.sleep(self.lock_poll_interval_s)
        try:
            yield
        finally:
            try:
                win32clipboard.CloseClipboard()
            except pywintypes.error:
                pass

    def _is_skippable_format(self, fmt: int) -> bool:
        if fmt in self._exclusion_id_set:
            return True
        if fmt in _UNSUPPORTED_STANDARD_FORMATS:
            return True
        if 0x0200 <= fmt <= 0x03FF:
            return True
        return False

    def _read_raw_hglobal(self, fmt: int) -> Optional[bytes]:
        handle = _user32.GetClipboardData(fmt)
        if not handle:
            return None
        size = _kernel32.GlobalSize(handle)
        if size == 0 or size > self.max_format_bytes:
            return None
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.string_at(ptr, size)
        finally:
            _kernel32.GlobalUnlock(handle)

    def _apply_exclusion_flags(self) -> None:
        for fmt_id in self._exclusion_format_ids.values():
            try:
                win32clipboard.SetClipboardData(fmt_id, _DWORD_ZERO)
            except pywintypes.error:
                pass

    def snapshot(self) -> ClipboardSnapshot:
        """Capture current clipboard sequence number and copyable formats."""
        with self._open_clipboard():
            seq = self.get_sequence_number()
            snap = ClipboardSnapshot(sequence_number=seq)

            enumerated: List[int] = []
            fmt = win32clipboard.EnumClipboardFormats(0)
            while fmt != 0:
                enumerated.append(fmt)
                fmt = win32clipboard.EnumClipboardFormats(fmt)

            has_unicode = win32con.CF_UNICODETEXT in enumerated

            for fmt in enumerated:
                name = self.get_format_name(fmt)
                if self._is_skippable_format(fmt):
                    snap.skipped_formats.append(name)
                    continue
                if has_unicode and fmt in (win32con.CF_TEXT, win32con.CF_OEMTEXT):
                    continue

                if fmt == win32con.CF_UNICODETEXT:
                    try:
                        text_val = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                        if isinstance(text_val, str):
                            snap.formats_payload[fmt] = text_val
                            snap.format_names[fmt] = name
                            continue
                    except pywintypes.error:
                        snap.skipped_formats.append(name)
                        continue

                raw = self._read_raw_hglobal(fmt)
                if raw is not None:
                    snap.formats_payload[fmt] = raw
                    snap.format_names[fmt] = name
                else:
                    snap.skipped_formats.append(name)

            return snap

    def read_unicode_text(self) -> Optional[str]:
        with self._open_clipboard():
            if not win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                return None
            try:
                data = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                return data if isinstance(data, str) else None
            except pywintypes.error:
                return None

    def clear_for_capture(self, exclude_from_history: bool = True) -> int:
        with self._open_clipboard():
            win32clipboard.EmptyClipboard()
            if exclude_from_history:
                self._apply_exclusion_flags()
        return self.get_sequence_number()

    def write_text(self, text: str, exclude_from_history: bool = True) -> int:
        with self._open_clipboard():
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
            if exclude_from_history:
                self._apply_exclusion_flags()
        return self.get_sequence_number()

    def restore_if_unchanged(
        self,
        snapshot: ClipboardSnapshot,
        expected_sequence: Optional[int] = None,
        exclude_restore_from_history: bool = True,
    ) -> RestoreResult:
        """Restore `snapshot` ONLY if clipboard sequence still equals `expected_sequence`."""
        target_seq = (
            expected_sequence
            if expected_sequence is not None
            else snapshot.utility_write_sequence_number
        )
        if target_seq is None:
            target_seq = snapshot.sequence_number

        observed_before = self.get_sequence_number()
        if observed_before != target_seq:
            return RestoreResult(
                outcome=RestoreOutcome.SKIPPED_EXTERNAL_CHANGE,
                expected_sequence=target_seq,
                observed_sequence=observed_before,
                detail="Clipboard changed externally; skipping restore to preserve newer item.",
            )

        try:
            with self._open_clipboard():
                observed_in_lock = self.get_sequence_number()
                if observed_in_lock != target_seq:
                    return RestoreResult(
                        outcome=RestoreOutcome.SKIPPED_EXTERNAL_CHANGE,
                        expected_sequence=target_seq,
                        observed_sequence=observed_in_lock,
                        detail="Clipboard changed while acquiring lock; skipping restore.",
                    )

                win32clipboard.EmptyClipboard()
                restored_count = 0
                for fmt, payload in snapshot.formats_payload.items():
                    try:
                        win32clipboard.SetClipboardData(fmt, payload)
                        restored_count += 1
                    except pywintypes.error:
                        continue

                if exclude_restore_from_history and restored_count > 0:
                    self._apply_exclusion_flags()

                outcome = (
                    RestoreOutcome.RESTORED
                    if restored_count > 0
                    else RestoreOutcome.RESTORED_EMPTY
                )
                return RestoreResult(
                    outcome=outcome,
                    expected_sequence=target_seq,
                    observed_sequence=observed_in_lock,
                    restored_format_count=restored_count,
                    detail=f"Restored {restored_count} clipboard format(s).",
                )
        except ClipboardLockError as exc:
            return RestoreResult(
                outcome=RestoreOutcome.FAILED_LOCK,
                expected_sequence=target_seq,
                observed_sequence=self.get_sequence_number(),
                detail=str(exc),
            )

    def wait_for_sequence_change(
        self,
        baseline_sequence: int,
        timeout_s: float = 0.45,
        poll_interval_s: float = 0.01,
    ) -> Tuple[bool, int]:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            current = self.get_sequence_number()
            if current != baseline_sequence:
                return True, current
            time.sleep(poll_interval_s)
        current = self.get_sequence_number()
        return current != baseline_sequence, current
