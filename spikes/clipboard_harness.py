"""Phase 0 Spike 1: Standalone Clipboard Integrity Harness.

Validates:
- Windows clipboard sequence-number tracking (GetClipboardSequenceNumber).
- Multi-format clipboard snapshot and restoration (plain text + rich formats such
  as HTML Format, Rich Text Format, DIB, HDROP, and custom memory-backed formats).
- Windows Clipboard History / Cloud Sync exclusion metadata on transient writes.
- Conditional restoration (skips restore if another app or user modified the
  clipboard during an async operation).
- Automated self-test suite and interactive live-application verification runner.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

import pywintypes
import win32clipboard
import win32con

# Win32 kernel32 / user32 helpers for safe raw HGLOBAL snapshotting.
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

# Standard non-HGLOBAL or synthesized GDI/owner-display formats that cannot be
# safely snapshotted as raw memory buffers.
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

# Windows Clipboard History / Monitor exclusion format names.
_EXCLUSION_FORMAT_NAMES = (
    "ExcludeClipboardContentFromMonitorProcessing",
    "CanIncludeInClipboardHistory",
    "CanUploadToCloudClipboard",
)

_DWORD_ZERO = b"\x00\x00\x00\x00"

# Guard against huge binary blobs (e.g., 200 MB raw bitmap) exhausting RAM during snapshot.
DEFAULT_MAX_FORMAT_BYTES = 16 * 1024 * 1024  # 16 MiB per format


class ClipboardLockError(RuntimeError):
    """Raised when the Windows clipboard remains locked beyond timeout."""


class RestoreOutcome(str, Enum):
    RESTORED = "restored"
    RESTORED_EMPTY = "restored_empty"
    SKIPPED_EXTERNAL_CHANGE = "skipped_external_change"
    FAILED_LOCK = "failed_lock"


@dataclass
class ClipboardSnapshot:
    """In-memory snapshot of clipboard state captured before a utility operation."""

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

    @staticmethod
    def get_sequence_number() -> int:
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
                        f"Timed out waiting for Windows clipboard lock after {self.lock_timeout_s:.2f}s"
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
        # Private & GDI object format ranges are not safely portable raw memory blocks.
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
        """Mark the current clipboard transaction as excluded from history & cloud sync."""
        for fmt_id in self._exclusion_format_ids.values():
            try:
                win32clipboard.SetClipboardData(fmt_id, _DWORD_ZERO)
            except pywintypes.error:
                # Non-fatal: continue even if a policy restricts a metadata format.
                pass

    def snapshot(self) -> ClipboardSnapshot:
        """Capture clipboard sequence number and all safely copyable formats."""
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
                # Windows auto-synthesizes CF_TEXT/CF_OEMTEXT from CF_UNICODETEXT.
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
        """Read current Unicode text from the clipboard, or None if unavailable."""
        with self._open_clipboard():
            if not win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                return None
            try:
                data = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                return data if isinstance(data, str) else None
            except pywintypes.error:
                return None

    def clear_for_capture(self, exclude_from_history: bool = True) -> int:
        """Empty the clipboard prior to triggering Ctrl+C, returning the new sequence ID."""
        with self._open_clipboard():
            win32clipboard.EmptyClipboard()
            if exclude_from_history:
                self._apply_exclusion_flags()
        return self.get_sequence_number()

    def write_text(self, text: str, exclude_from_history: bool = True) -> int:
        """Write Unicode text to the clipboard and return the resulting sequence number."""
        with self._open_clipboard():
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
            if exclude_from_history:
                self._apply_exclusion_flags()
        return self.get_sequence_number()

    def write_multiformat(
        self,
        formats: Dict[int, bytes | str],
        exclude_from_history: bool = False,
    ) -> int:
        """Write multiple clipboard formats in one atomic clipboard transaction."""
        with self._open_clipboard():
            win32clipboard.EmptyClipboard()
            for fmt, payload in formats.items():
                win32clipboard.SetClipboardData(fmt, payload)
            if exclude_from_history:
                self._apply_exclusion_flags()
        return self.get_sequence_number()

    def restore_if_unchanged(
        self,
        snapshot: ClipboardSnapshot,
        expected_sequence: Optional[int] = None,
        exclude_restore_from_history: bool = True,
    ) -> RestoreResult:
        """Restore `snapshot` ONLY if clipboard sequence matches `expected_sequence`.

        Prevents silently overwriting newer items copied by the user or another app
        while an async API request was in flight.
        """
        target_seq = (
            expected_sequence
            if expected_sequence is not None
            else snapshot.utility_write_sequence_number
        )
        if target_seq is None:
            target_seq = snapshot.sequence_number

        observed_before_lock = self.get_sequence_number()
        if observed_before_lock != target_seq:
            return RestoreResult(
                outcome=RestoreOutcome.SKIPPED_EXTERNAL_CHANGE,
                expected_sequence=target_seq,
                observed_sequence=observed_before_lock,
                detail="Clipboard changed externally before restore; preserving newer user clipboard.",
            )

        try:
            with self._open_clipboard():
                observed_in_lock = self.get_sequence_number()
                if observed_in_lock != target_seq:
                    return RestoreResult(
                        outcome=RestoreOutcome.SKIPPED_EXTERNAL_CHANGE,
                        expected_sequence=target_seq,
                        observed_sequence=observed_in_lock,
                        detail="Clipboard changed externally while acquiring lock; preserving newer clipboard.",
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
        timeout_s: float = 0.5,
        poll_interval_s: float = 0.01,
    ) -> Tuple[bool, int]:
        """Wait until clipboard sequence differs from `baseline_sequence`."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            current = self.get_sequence_number()
            if current != baseline_sequence:
                return True, current
            time.sleep(poll_interval_s)
        current = self.get_sequence_number()
        return current != baseline_sequence, current


def _build_cf_html(fragment: str) -> bytes:
    """Build a valid Windows CF_HTML clipboard payload for self-testing."""
    header_template = (
        "Version:0.9\r\n"
        "StartHTML:{start_html:08d}\r\n"
        "EndHTML:{end_html:08d}\r\n"
        "StartFragment:{start_frag:08d}\r\n"
        "EndFragment:{end_frag:08d}\r\n"
    )
    prefix = "<html><body><!--StartFragment-->"
    suffix = "<!--EndFragment--></body></html>"
    dummy_header = header_template.format(
        start_html=0, end_html=0, start_frag=0, end_frag=0
    )
    start_html = len(dummy_header.encode("utf-8"))
    start_frag = start_html + len(prefix.encode("utf-8"))
    end_frag = start_frag + len(fragment.encode("utf-8"))
    end_html = end_frag + len(suffix.encode("utf-8"))
    header = header_template.format(
        start_html=start_html,
        end_html=end_html,
        start_frag=start_frag,
        end_frag=end_frag,
    )
    return (header + prefix + fragment + suffix).encode("utf-8") + b"\x00"


def run_self_tests() -> Dict[str, object]:
    """Run automated Phase 0 Spike 1 clipboard integrity checks.

    Preserves the user's real clipboard before starting and restores it afterward.
    """
    cb = TransactionalClipboard()
    outer_backup = cb.snapshot()
    results: List[Dict[str, object]] = []

    try:
        # Test 1: Plain text round-trip with exclusion flags
        original_plain = "Original user clipboard plain text — unicode ✓"
        cb.write_text(original_plain, exclude_from_history=True)
        snap1 = cb.snapshot()
        seq_after_utility = cb.write_text("Transient refined prompt", exclude_from_history=True)
        snap1.utility_write_sequence_number = seq_after_utility
        res1 = cb.restore_if_unchanged(snap1)
        restored_plain = cb.read_unicode_text()
        t1_pass = (
            res1.outcome == RestoreOutcome.RESTORED
            and restored_plain == original_plain
        )
        results.append(
            {
                "test": "plain_text_roundtrip",
                "passed": t1_pass,
                "outcome": res1.outcome.value,
                "detail": res1.detail,
            }
        )

        # Test 2: Multi-format (Plain + HTML + RTF) round-trip preservation
        html_fmt = win32clipboard.RegisterClipboardFormat("HTML Format")
        rtf_fmt = win32clipboard.RegisterClipboardFormat("Rich Text Format")
        html_bytes = _build_cf_html("<b>Rich Prompt</b>")
        rtf_bytes = rb"{\rtf1\ansi {\b Rich Prompt}}" + b"\x00"
        cb.write_multiformat(
            {
                win32con.CF_UNICODETEXT: "Rich Prompt",
                html_fmt: html_bytes,
                rtf_fmt: rtf_bytes,
            },
            exclude_from_history=True,
        )
        snap2 = cb.snapshot()
        seq_util2 = cb.write_text("Utility overwrite during refinement", exclude_from_history=True)
        snap2.utility_write_sequence_number = seq_util2
        res2 = cb.restore_if_unchanged(snap2)
        after_snap2 = cb.snapshot()
        t2_pass = (
            res2.outcome == RestoreOutcome.RESTORED
            and after_snap2.formats_payload.get(win32con.CF_UNICODETEXT) == "Rich Prompt"
            and after_snap2.formats_payload.get(html_fmt) == html_bytes
            and after_snap2.formats_payload.get(rtf_fmt) == rtf_bytes
        )
        results.append(
            {
                "test": "multi_format_rich_text_roundtrip",
                "passed": t2_pass,
                "outcome": res2.outcome.value,
                "restored_formats": list(after_snap2.format_names.values()),
            }
        )

        # Test 3: Concurrent external copy mid-request MUST abort restore
        cb.write_text("Before refinement", exclude_from_history=True)
        snap3 = cb.snapshot()
        seq_util3 = cb.write_text("Captured draft", exclude_from_history=True)
        snap3.utility_write_sequence_number = seq_util3
        # Simulate user copying a brand-new item while API call is in flight
        user_new_copy = "User copied this mid-request — MUST NOT BE OVERWRITTEN"
        cb.write_text(user_new_copy, exclude_from_history=True)
        res3 = cb.restore_if_unchanged(snap3)
        observed_after3 = cb.read_unicode_text()
        t3_pass = (
            res3.outcome == RestoreOutcome.SKIPPED_EXTERNAL_CHANGE
            and observed_after3 == user_new_copy
        )
        results.append(
            {
                "test": "concurrent_external_copy_protection",
                "passed": t3_pass,
                "outcome": res3.outcome.value,
                "detail": res3.detail,
            }
        )

        # Test 4: 10 consecutive rapid operations without lock errors or corruption
        baseline_stress = "Baseline item preserved across 10 runs"
        cb.write_text(baseline_stress, exclude_from_history=True)
        stress_ok = True
        for i in range(10):
            s = cb.snapshot()
            w_seq = cb.write_text(f"Transient iteration {i}", exclude_from_history=True)
            s.utility_write_sequence_number = w_seq
            r = cb.restore_if_unchanged(s)
            if r.outcome != RestoreOutcome.RESTORED or cb.read_unicode_text() != baseline_stress:
                stress_ok = False
                break
        results.append(
            {
                "test": "ten_consecutive_roundtrips",
                "passed": stress_ok,
                "detail": "10/10 iterations preserved baseline clipboard." if stress_ok else "Failed during stress loop.",
            }
        )
    finally:
        # Always restore whatever the user had on their clipboard before running the harness.
        outer_seq = cb.get_sequence_number()
        cb.restore_if_unchanged(outer_backup, expected_sequence=outer_seq)

    all_passed = all(bool(item["passed"]) for item in results)
    return {"all_passed": all_passed, "results": results}


def run_interactive_app_check(app_name: str, simulated_delay_s: float) -> int:
    """Interactive check for validating live clipboard round-trip alongside a target app."""
    cb = TransactionalClipboard()
    print(f"\n=== Phase 0 Clipboard Integrity Interactive Check: {app_name} ===")
    print("1. Copy a plain or rich-text item to your clipboard first.")
    input("   Press Enter once your pre-existing clipboard item is ready...")

    before = cb.snapshot()
    print(
        f"   Captured baseline snapshot: seq={before.sequence_number}, "
        f"formats={list(before.format_names.values())}"
    )
    if before.skipped_formats:
        print(f"   Skipped non-serializable formats: {before.skipped_formats}")

    util_seq = cb.write_text(
        f"[Phase0 Clipboard Test Payload for {app_name}]",
        exclude_from_history=True,
    )
    before.utility_write_sequence_number = util_seq
    print(
        f"2. Wrote transient test text (seq={util_seq}). Simulating {simulated_delay_s:.1f}s API delay..."
    )
    print(
        "   (Optional: copy something NEW during this delay to test conditional-restore protection.)"
    )
    time.sleep(simulated_delay_s)

    restore_res = cb.restore_if_unchanged(before)
    print(f"3. Conditional restore result: {restore_res.outcome.value} — {restore_res.detail}")
    after = cb.snapshot()
    print(f"   Post-check clipboard formats: {list(after.format_names.values())}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 0 Spike 1: Clipboard Integrity Harness")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run automated clipboard integrity checks (preserves existing clipboard).",
    )
    parser.add_argument(
        "--interactive-app",
        type=str,
        default="",
        help="Run an interactive round-trip test for a named target app (e.g. Notepad, VS Code).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=2.0,
        help="Simulated async API delay in seconds for interactive mode (default: 2.0).",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional path to write JSON self-test results.",
    )
    args = parser.parse_args(argv)

    if args.interactive_app:
        return run_interactive_app_check(args.interactive_app, args.delay)

    report = run_self_tests()
    print(json.dumps(report, indent=2))
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
