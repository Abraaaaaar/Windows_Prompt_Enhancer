"""Phase 0 Spike 2: Standalone Hotkey, Focus & Privilege Compatibility Harness.

Validates:
- Active window & process identity inspection (HWND, title, class, PID, exe name).
- Current process and target window elevation detection (UIPI / privilege mismatch
  detection so blocked elevated windows are reported explicitly, never silently).
- Clean SendInput Ctrl+C / Ctrl+V injection with modifier-key release handling.
- Side-by-side empirical comparison of `keyboard` vs `pynput` hotkey backends
  (registering ONLY specific hotkeys with zero arbitrary keystroke logging).
- Interactive compatibility matrix recording across target applications.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import os
import threading
import time
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import win32api
import win32con
import win32gui
import win32process

from spikes.clipboard_harness import TransactionalClipboard

# Win32 constants for process & token elevation inspection
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION = 20
ERROR_ACCESS_DENIED = 5

# SendInput structures
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_MENU = 0x12
VK_LMENU = 0xA4
VK_RMENU = 0xA5
VK_SHIFT = 0x10
VK_C = 0x43
VK_V = 0x56

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)

_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE

_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL

_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

_advapi32.OpenProcessToken.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.HANDLE),
]
_advapi32.OpenProcessToken.restype = wintypes.BOOL

_advapi32.GetTokenInformation.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
]
_advapi32.GetTokenInformation.restype = wintypes.BOOL


class _TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", wintypes.DWORD)]


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("ki", _KEYBDINPUT),
        ("mi", _MOUSEINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT

_user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
_user32.GetLastInputInfo.restype = wintypes.BOOL


class ElevationState(str, Enum):
    STANDARD = "standard"
    ELEVATED = "elevated"
    ELEVATED_OR_PROTECTED = "elevated_or_protected"
    UNKNOWN = "unknown"


@dataclass
class TargetContext:
    hwnd: int
    window_title: str
    class_name: str
    pid: int
    exe_name: str
    exe_path: str
    elevation: ElevationState
    self_elevated: bool
    privilege_mismatch: bool


def is_process_elevated(pid: Optional[int] = None) -> ElevationState:
    """Determine whether `pid` (default: current process) is elevated.

    When a non-elevated process inspects an elevated process, OpenProcessToken
    fails with ERROR_ACCESS_DENIED; we report that explicitly as
    ELEVATED_OR_PROTECTED so UIPI privilege mismatches are never missed.
    """
    target_pid = pid if pid is not None else os.getpid()
    h_proc = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, target_pid)
    if not h_proc:
        err = ctypes.get_last_error()
        if err == ERROR_ACCESS_DENIED:
            return ElevationState.ELEVATED_OR_PROTECTED
        return ElevationState.UNKNOWN

    try:
        h_token = wintypes.HANDLE()
        if not _advapi32.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(h_token)):
            err = ctypes.get_last_error()
            if err == ERROR_ACCESS_DENIED:
                return ElevationState.ELEVATED_OR_PROTECTED
            return ElevationState.UNKNOWN

        try:
            elevation = _TOKEN_ELEVATION()
            ret_len = wintypes.DWORD()
            ok = _advapi32.GetTokenInformation(
                h_token,
                TOKEN_ELEVATION,
                ctypes.byref(elevation),
                ctypes.sizeof(elevation),
                ctypes.byref(ret_len),
            )
            if not ok:
                return ElevationState.UNKNOWN
            return (
                ElevationState.ELEVATED
                if elevation.TokenIsElevated != 0
                else ElevationState.STANDARD
            )
        finally:
            _kernel32.CloseHandle(h_token)
    finally:
        _kernel32.CloseHandle(h_proc)


def get_process_image_path(pid: int) -> str:
    """Return executable image path for `pid`, or empty string if unavailable."""
    h_proc = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h_proc:
        return ""
    try:
        buf_size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_size.value)
        if _kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(buf_size)):
            return buf.value
        return ""
    finally:
        _kernel32.CloseHandle(h_proc)


def get_last_input_tick() -> int:
    """Return Windows tick count of the most recent user input event (no keylogging)."""
    lii = _LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if _user32.GetLastInputInfo(ctypes.byref(lii)):
        return int(lii.dwTime)
    return 0


class WindowInspector:
    """Captures active window identity and checks UIPI elevation compatibility."""

    def __init__(self) -> None:
        self._self_elevation = is_process_elevated()

    @property
    def self_elevated(self) -> bool:
        return self._self_elevation == ElevationState.ELEVATED

    def capture_foreground(self) -> Optional[TargetContext]:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return None
        try:
            window_title = win32gui.GetWindowText(hwnd)
        except Exception:
            window_title = ""
        try:
            class_name = win32gui.GetClassName(hwnd)
        except Exception:
            class_name = ""
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
        except Exception:
            pid = 0

        exe_path = get_process_image_path(pid) if pid else ""
        exe_name = Path(exe_path).name if exe_path else ""
        elevation = is_process_elevated(pid) if pid else ElevationState.UNKNOWN
        privilege_mismatch = (not self.self_elevated) and elevation in (
            ElevationState.ELEVATED,
            ElevationState.ELEVATED_OR_PROTECTED,
        )
        return TargetContext(
            hwnd=int(hwnd),
            window_title=window_title,
            class_name=class_name,
            pid=int(pid),
            exe_name=exe_name,
            exe_path=exe_path,
            elevation=elevation,
            self_elevated=self.self_elevated,
            privilege_mismatch=privilege_mismatch,
        )

    def is_same_foreground(self, expected: TargetContext) -> bool:
        current = self.capture_foreground()
        if current is None:
            return False
        return current.hwnd == expected.hwnd and current.pid == expected.pid


def _make_key_input(vk: int, key_up: bool = False) -> _INPUT:
    flags = KEYEVENTF_KEYUP if key_up else 0
    return _INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(
            ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=None)
        ),
    )


def wait_for_alt_shift_release(timeout_s: float = 0.45) -> bool:
    """Wait briefly for user to release Alt/Shift after pressing Ctrl+Alt+<key>."""
    deadline = time.monotonic() + timeout_s
    keys_to_check = (VK_MENU, VK_LMENU, VK_RMENU, VK_SHIFT)
    while time.monotonic() < deadline:
        pressed = any((win32api.GetAsyncKeyState(vk) & 0x8000) != 0 for vk in keys_to_check)
        if not pressed:
            return True
        time.sleep(0.01)
    return False


def send_ctrl_shortcut(vk_letter: int) -> int:
    """Inject a clean Ctrl+<letter> shortcut using Win32 SendInput.

    Explicitly sends KEYUP for Alt/Shift if still depressed so the target window
    receives Ctrl+C / Ctrl+V instead of Ctrl+Alt+C.
    Returns the number of input events successfully inserted by Windows.
    """
    wait_for_alt_shift_release(timeout_s=0.35)
    events: List[_INPUT] = []
    for mod_vk in (VK_LMENU, VK_RMENU, VK_MENU, VK_SHIFT):
        if (win32api.GetAsyncKeyState(mod_vk) & 0x8000) != 0:
            events.append(_make_key_input(mod_vk, key_up=True))

    events.extend(
        [
            _make_key_input(VK_CONTROL, key_up=False),
            _make_key_input(vk_letter, key_up=False),
            _make_key_input(vk_letter, key_up=True),
            _make_key_input(VK_CONTROL, key_up=True),
        ]
    )
    arr = (_INPUT * len(events))(*events)
    return int(_user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT)))


def capture_selection_for_spike(
    clipboard: TransactionalClipboard,
    inspector: WindowInspector,
    copy_timeout_s: float = 0.45,
) -> Dict[str, object]:
    """Run one safe capture cycle (no paste) to test focus, privilege, and Ctrl+C."""
    target = inspector.capture_foreground()
    if target is None:
        return {"status": "error", "reason": "no_foreground_window"}

    if target.privilege_mismatch:
        return {
            "status": "blocked_privilege_mismatch",
            "reason": (
                f"Target '{target.exe_name}' (PID {target.pid}) is elevated while this "
                "utility is non-elevated; Windows UIPI blocks simulated Ctrl+C/Ctrl+V."
            ),
            "target": asdict(target),
        }

    snap = clipboard.snapshot()
    pre_copy_seq = clipboard.clear_for_capture(exclude_from_history=True)
    snap.utility_write_sequence_number = pre_copy_seq

    sent = send_ctrl_shortcut(VK_C)
    changed, post_copy_seq = clipboard.wait_for_sequence_change(
        pre_copy_seq, timeout_s=copy_timeout_s
    )

    if not changed:
        restore_res = clipboard.restore_if_unchanged(snap, expected_sequence=pre_copy_seq)
        return {
            "status": "empty_or_blocked_copy",
            "sent_events": sent,
            "restore_outcome": restore_res.outcome.value,
            "target": asdict(target),
        }

    captured_text = clipboard.read_unicode_text() or ""
    snap.utility_write_sequence_number = post_copy_seq
    restore_res = clipboard.restore_if_unchanged(snap, expected_sequence=post_copy_seq)
    focus_still_same = inspector.is_same_foreground(target)

    return {
        "status": "captured",
        "sent_events": sent,
        "captured_chars": len(captured_text),
        "focus_still_same": focus_still_same,
        "restore_outcome": restore_res.outcome.value,
        "target": asdict(target),
    }


class HotkeyBackendBase:
    """Minimal hotkey interface registering ONLY explicit hotkeys (no keystroke logging)."""

    def register(self, bindings: Dict[str, Callable[[], None]]) -> None:
        raise NotImplementedError

    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError


class PynputHotkeyBackend(HotkeyBackendBase):
    """Global hotkey backend using `pynput.keyboard.GlobalHotKeys`."""

    @staticmethod
    def _to_pynput_combo(combo: str) -> str:
        parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
        mapped = []
        special = {"ctrl", "alt", "shift", "cmd", "win", "pause", "esc", "tab", "enter"}
        for part in parts:
            if part in special:
                mapped.append(f"<{part}>")
            else:
                mapped.append(part)
        return "+".join(mapped)

    def __init__(self) -> None:
        self._listener = None
        self._bindings: Dict[str, Callable[[], None]] = {}

    def register(self, bindings: Dict[str, Callable[[], None]]) -> None:
        self._bindings = {
            self._to_pynput_combo(combo): callback for combo, callback in bindings.items()
        }

    def start(self) -> None:
        from pynput import keyboard as pynput_keyboard

        self._listener = pynput_keyboard.GlobalHotKeys(self._bindings)
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None


class KeyboardLibHotkeyBackend(HotkeyBackendBase):
    """Global hotkey backend using `keyboard.add_hotkey`."""

    def __init__(self) -> None:
        self._bindings: Dict[str, Callable[[], None]] = {}
        self._handles: List[object] = []

    def register(self, bindings: Dict[str, Callable[[], None]]) -> None:
        self._bindings = dict(bindings)

    def start(self) -> None:
        import keyboard

        self._handles = []
        for combo, callback in self._bindings.items():
            handle = keyboard.add_hotkey(combo, callback, suppress=False)
            self._handles.append(handle)

    def stop(self) -> None:
        import keyboard

        for handle in self._handles:
            try:
                keyboard.remove_hotkey(handle)
            except KeyError:
                pass
        self._handles = []


def create_backend(name: str) -> HotkeyBackendBase:
    if name == "pynput":
        return PynputHotkeyBackend()
    if name == "keyboard":
        return KeyboardLibHotkeyBackend()
    raise ValueError(f"Unsupported backend: {name}")


def run_self_tests() -> Dict[str, object]:
    """Automated verification of window inspection, elevation check, and hotkey backends."""
    inspector = WindowInspector()
    results: List[Dict[str, object]] = []

    # 1. Self elevation detection
    self_elev = is_process_elevated()
    results.append(
        {
            "test": "self_elevation_detection",
            "passed": self_elev in (ElevationState.STANDARD, ElevationState.ELEVATED),
            "elevation": self_elev.value,
        }
    )

    # 2. Foreground window capture
    fg = inspector.capture_foreground()
    results.append(
        {
            "test": "foreground_window_inspection",
            "passed": fg is not None and fg.hwnd != 0 and fg.pid != 0,
            "exe_name": fg.exe_name if fg else "",
            "class_name": fg.class_name if fg else "",
            "elevation": fg.elevation.value if fg else "none",
            "privilege_mismatch": fg.privilege_mismatch if fg else False,
        }
    )

    # 3. Last input tick query
    tick = get_last_input_tick()
    results.append(
        {
            "test": "last_input_tick_query",
            "passed": tick >= 0,
            "tick": tick,
        }
    )

    # 4. Hotkey backend registration + clean teardown for both pynput and keyboard
    for backend_name in ("pynput", "keyboard"):
        try:
            backend = create_backend(backend_name)
            backend.register(
                {
                    "ctrl+alt+p": lambda: None,
                    "ctrl+alt+c": lambda: None,
                    "ctrl+alt+x": lambda: None,
                    "ctrl+alt+q": lambda: None,
                }
            )
            backend.start()
            time.sleep(0.15)
            backend.stop()
            results.append(
                {
                    "test": f"hotkey_backend_lifecycle_{backend_name}",
                    "passed": True,
                    "backend": backend_name,
                }
            )
        except Exception as exc:
            results.append(
                {
                    "test": f"hotkey_backend_lifecycle_{backend_name}",
                    "passed": False,
                    "backend": backend_name,
                    "error": str(exc),
                }
            )

    all_passed = all(bool(r["passed"]) for r in results)
    return {"all_passed": all_passed, "results": results}


def write_matrix_markdown(records: List[Dict[str, object]], out_path: Path) -> None:
    """Write recorded interactive Spike 2 observations as a Markdown compatibility matrix."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Phase 0 Hotkey, Focus & Privilege Compatibility Matrix",
        "",
        "| Backend | Mode | Target Exe | Elevation | Privilege Mismatch | Status | Captured Chars | Focus Preserved | Clipboard Restore |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for rec in records:
        tgt = rec.get("target") or {}
        lines.append(
            f"| {rec.get('backend', '')} "
            f"| {rec.get('mode', '')} "
            f"| {tgt.get('exe_name', 'unknown')} "
            f"| {tgt.get('elevation', 'unknown')} "
            f"| {tgt.get('privilege_mismatch', False)} "
            f"| {rec.get('status', '')} "
            f"| {rec.get('captured_chars', 0)} "
            f"| {rec.get('focus_still_same', '')} "
            f"| {rec.get('restore_outcome', '')} |"
        )
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_interactive(backend_name: str, report_path: Path) -> int:
    """Run live interactive hotkey & privilege testing across target Windows apps."""
    clipboard = TransactionalClipboard()
    inspector = WindowInspector()
    backend = create_backend(backend_name)
    records: List[Dict[str, object]] = []
    paused = {"value": False}
    stop_event = threading.Event()
    op_lock = threading.Lock()

    def handle_mode(mode_name: str) -> None:
        if paused["value"]:
            print(f"[PAUSED] Ignored {mode_name} hotkey.")
            return
        if not op_lock.acquire(blocking=False):
            print("[BUSY] Ignored overlapping trigger (single-flight).")
            return
        try:
            # Small worker thread so hotkey callback returns immediately.
            def _worker() -> None:
                try:
                    outcome = capture_selection_for_spike(clipboard, inspector)
                    outcome["backend"] = backend_name
                    outcome["mode"] = mode_name
                    records.append(outcome)
                    tgt = outcome.get("target") or {}
                    print(
                        f"[{backend_name}] mode={mode_name} app={tgt.get('exe_name')} "
                        f"elev={tgt.get('elevation')} mismatch={tgt.get('privilege_mismatch')} "
                        f"status={outcome.get('status')} chars={outcome.get('captured_chars', 0)} "
                        f"restore={outcome.get('restore_outcome', 'n/a')}"
                    )
                finally:
                    op_lock.release()

            threading.Thread(target=_worker, daemon=True).start()
        except Exception:
            op_lock.release()
            raise

    def handle_pause() -> None:
        paused["value"] = not paused["value"]
        state = "PAUSED" if paused["value"] else "ACTIVE"
        print(f"[{backend_name}] State changed -> {state}")

    def handle_exit() -> None:
        print(f"[{backend_name}] Exit hotkey triggered.")
        stop_event.set()

    backend.register(
        {
            "ctrl+alt+p": lambda: handle_mode("general"),
            "ctrl+alt+c": lambda: handle_mode("coding"),
            "ctrl+alt+x": handle_pause,
            "ctrl+alt+q": handle_exit,
        }
    )

    print(f"\n=== Phase 0 Spike 2 Interactive Harness (backend={backend_name}) ===")
    print(f"Current process elevation: {is_process_elevated().value}")
    print("Hotkeys:")
    print("  Ctrl+Alt+P : Test General trigger + safe Ctrl+C capture + clipboard restore")
    print("  Ctrl+Alt+C : Test Coding trigger + safe Ctrl+C capture + clipboard restore")
    print("  Ctrl+Alt+X : Toggle Pause/Resume")
    print("  Ctrl+Alt+Q : Stop and write compatibility matrix report")
    print("Note: Zero prompt text is logged; only character counts & metadata are recorded.\n")

    backend.start()
    try:
        while not stop_event.is_set():
            stop_event.wait(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        backend.stop()

    write_matrix_markdown(records, report_path)
    print(f"Wrote {len(records)} test record(s) to {report_path}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Phase 0 Spike 2: Hotkey, Focus & Privilege Compatibility Harness"
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run automated window-inspection, elevation, and hotkey-backend lifecycle tests.",
    )
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="Run live interactive hotkey testing across target apps.",
    )
    parser.add_argument(
        "--backend",
        choices=("pynput", "keyboard"),
        default="pynput",
        help="Hotkey backend to test in interactive mode (default: pynput).",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=Path("reports/phase0_compatibility_matrix.md"),
        help="Output Markdown path for interactive compatibility matrix.",
    )
    args = parser.parse_args(argv)

    if args.interactive:
        return run_interactive(args.backend, args.report)

    report = run_self_tests()
    print(json.dumps(report, indent=2))
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
