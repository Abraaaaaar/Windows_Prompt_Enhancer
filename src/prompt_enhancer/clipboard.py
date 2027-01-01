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
import re
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Iterator, List, Optional, Tuple

import pywintypes
import win32api
import win32clipboard
import win32con
import win32process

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

_WHATSAPP_FAMILY = "5319275A.WhatsAppDesktop_cv1g1gvanyjgm"
_QUERY_LIMITED = 0x1000


class _ProcessEntry(ctypes.Structure):
    """PROCESSENTRY32W for a read-only Windows process snapshot."""

    _fields_ = [
        ("size", ctypes.c_ulong), ("usage", ctypes.c_ulong), ("pid", ctypes.c_ulong),
        ("heap", ctypes.c_size_t), ("module", ctypes.c_ulong), ("threads", ctypes.c_ulong),
        ("parent", ctypes.c_ulong), ("priority", ctypes.c_long), ("flags", ctypes.c_ulong),
        ("image", ctypes.c_wchar * 260),
    ]


_kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
_kernel32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
for _query in (_kernel32.Process32FirstW, _kernel32.Process32NextW):
    _query.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessEntry)]
_kernel32.GetPackageFamilyName.argtypes = [
    ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_wchar_p,
]


def _process_family(handle) -> Optional[str]:
    name = ctypes.create_unicode_buffer(256)
    length = ctypes.c_uint32(len(name))
    if _kernel32.GetPackageFamilyName(int(handle), ctypes.byref(length), name) != 0:
        return None
    return name.value


def _whatsapp_process_pair(target_pid: int, owner_pid: int) -> bool:
    snapshot = _kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snapshot in (None, ctypes.c_void_p(-1).value):
        return False
    try:
        entry = _ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        found = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        root = child = False
        while found:
            if entry.pid == target_pid:
                root = entry.image.casefold() == "whatsapp.root.exe"
            elif entry.pid == owner_pid:
                child = (entry.parent == target_pid and entry.image.casefold() == "msedgewebview2.exe")
            if root and child:
                return True
            found = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        return False
    finally:
        win32api.CloseHandle(snapshot)


def _verified_whatsapp_owner(target_pid: int, owner_pid: int) -> bool:
    """Only the packaged desktop host's own WebView2 browser can delegate a copy."""
    if not target_pid or not owner_pid:
        return False
    try:
        target = win32api.OpenProcess(_QUERY_LIMITED, False, target_pid)
        try:
            if _process_family(target) != _WHATSAPP_FAMILY:
                return False
            owner = win32api.OpenProcess(_QUERY_LIMITED, False, owner_pid)
            try:
                # Hold both handles through the snapshot. Reject stale parent IDs.
                return (
                    _process_family(owner) == _WHATSAPP_FAMILY
                    and win32process.GetProcessTimes(target)["CreationTime"]
                    <= win32process.GetProcessTimes(owner)["CreationTime"]
                    and _whatsapp_process_pair(target_pid, owner_pid)
                )
            finally:
                owner.Close()
        finally:
            target.Close()
    except (OSError, pywintypes.error):
        return False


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


class ClipboardChangedError(ClipboardLockError):
    """The clipboard no longer belongs to this transaction."""


def _ambiguous_editor_copy(text: str, metadata: Optional[bytes]) -> bool:
    """Electron may wrap VS Code's JSON in Chromium's UTF-16 custom MIME data."""
    if metadata:
        data = metadata.replace(b"\0", b"")
        if b"vscode-editor-data" in data or b"isFromEmptySelection" in data:
            flags = re.findall(rb'"isFromEmptySelection"\s*:\s*(true|false)', data)
            return flags != [b"false"]
    # Without selection metadata a line copy is indistinguishable from selecting the EOL.
    return text.endswith(("\n", "\r"))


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
        self._transaction_format = win32clipboard.RegisterClipboardFormat("PromptChord.Transaction")
        self._editor_formats = tuple(win32clipboard.RegisterClipboardFormat(name) for name in (
            "vscode-editor-data", "Chromium Web Custom MIME Data Format",
        ))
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

    def _require_sequence(self, expected: Optional[int]) -> None:
        if expected is not None and (not expected or self.get_sequence_number() != expected):
            raise ClipboardChangedError("Clipboard changed. Your newer copy was preserved.")

    def read_unicode_text(self, *, expected_sequence: Optional[int] = None,
                          owner_pid: Optional[int] = None, check_editor: bool = False) -> Optional[str]:
        with self._open_clipboard():
            self._require_sequence(expected_sequence)
            if owner_pid is not None:
                try:
                    owner = win32clipboard.GetClipboardOwner()
                    pid = win32process.GetWindowThreadProcessId(owner)[1] if owner else None
                except pywintypes.error:
                    pid = None
                if not pid or (pid != owner_pid and not _verified_whatsapp_owner(owner_pid, pid)):
                    raise ClipboardChangedError("Could not verify the source of the copied text.")
                if pid != owner_pid:
                    self._require_sequence(expected_sequence)
                    try:
                        if (win32clipboard.GetClipboardOwner() != owner
                                or win32process.GetWindowThreadProcessId(owner)[1] != pid):
                            raise ClipboardChangedError("Clipboard owner changed during verification.")
                    except pywintypes.error as exc:
                        raise ClipboardChangedError("Clipboard owner unavailable.") from exc
            if not win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                return None
            try:
                data = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                if check_editor and isinstance(data, str):
                    for fmt in self._editor_formats:
                        if win32clipboard.IsClipboardFormatAvailable(fmt):
                            raw = self._read_raw_hglobal(fmt)
                            if not raw or _ambiguous_editor_copy(data, raw):
                                return None
                            break
                    else:
                        if _ambiguous_editor_copy(data, None):
                            return None
                return data if isinstance(data, str) else None
            except pywintypes.error:
                return None

    def _replace(self, text: Optional[str], exclude_from_history: bool,
                 expected_sequence: Optional[int]) -> int:
        marker = uuid.uuid4().hex.encode("ascii")
        with self._open_clipboard():
            self._require_sequence(expected_sequence)
            win32clipboard.EmptyClipboard()
            if text is not None:
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
            if exclude_from_history:
                self._apply_exclusion_flags()
            win32clipboard.SetClipboardData(self._transaction_format, marker)
            written = self.get_sequence_number()

        # Windows can synthesize formats on CloseClipboard, advancing the sequence.
        # Never adopt a later sequence without verifying our per-write marker.
        if self.get_sequence_number() == written:
            return written
        with self._open_clipboard():
            try:
                if win32clipboard.IsClipboardFormatAvailable(self._transaction_format):
                    data = win32clipboard.GetClipboardData(self._transaction_format)
                    if data.rstrip(b"\0") == marker:
                        return self.get_sequence_number()
            except pywintypes.error:
                pass
            raise ClipboardChangedError("Clipboard changed after writing.")

    def clear_for_capture(self, exclude_from_history: bool = True,
                          *, expected_sequence: Optional[int] = None) -> int:
        return self._replace(None, exclude_from_history, expected_sequence)

    def write_text(self, text: str, exclude_from_history: bool = True,
                   *, expected_sequence: Optional[int] = None) -> int:
        return self._replace(text, exclude_from_history, expected_sequence)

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
        # Check promptly for late copy delivery, then back off for slow apps.
        deadline = time.monotonic() + timeout_s
        fast_until = time.monotonic() + 0.010
        while True:
            current = self.get_sequence_number()
            if current != baseline_sequence:
                return True, current
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                return False, current
            delay = min(0.002, poll_interval_s) if now < fast_until else poll_interval_s
            time.sleep(min(delay, remaining))
