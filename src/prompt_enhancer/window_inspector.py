"""Window & Focus Inspector and safe Win32 keyboard shortcut injection.

Provides:
- Active window & process identity (`TargetContext`: HWND, PID, exe name, title).
- UIPI elevation mismatch detection so elevated target windows are never
  silently ignored when the utility runs non-elevated.
- `GetLastInputInfo` tick tracking (detects user input without keylogging).
- Clean `SendInput` `Ctrl+C` / `Ctrl+V` injection with Alt/Shift release safety.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable, List, Optional

import win32api
import win32gui
import win32process

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION = 20
ERROR_ACCESS_DENIED = 5

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_MENU = 0x12
VK_LMENU = 0xA4
VK_RMENU = 0xA5
VK_SHIFT = 0x10
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_A = 0x41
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


class _GuiThreadInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD)] + [
        (name, wintypes.HWND) for name in ("active", "focus", "capture", "menu", "move", "caret")
    ] + [("rect", wintypes.RECT)]


@dataclass(frozen=True)
class EditSelection:
    hwnd: int
    start: int
    end: int
    length: int


class ElevationState(str, Enum):
    STANDARD = "standard"
    ELEVATED = "elevated"
    ELEVATED_OR_PROTECTED = "elevated_or_protected"
    UNKNOWN = "unknown"


@dataclass
class TargetContext:
    """In-memory snapshot of the active target application at trigger time."""

    hwnd: int
    pid: int
    app_identity: str
    window_title: str
    class_name: str
    elevation: ElevationState
    self_elevated: bool
    privilege_mismatch: bool
    original_draft: str = ""
    auto_field: Optional[EditSelection] = None
    manual_field: Optional[EditSelection] = None


def is_process_elevated(pid: Optional[int] = None) -> ElevationState:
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


def _make_key_input(vk: int, key_up: bool = False) -> _INPUT:
    flags = KEYEVENTF_KEYUP if key_up else 0
    return _INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(
            ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=None)
        ),
    )


class WindowInspector:
    """Inspects foreground window identity, elevation, user input tick, and sends Ctrl+C/V."""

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
        app_identity = Path(exe_path).name if exe_path else f"pid:{pid}"
        elevation = is_process_elevated(pid) if pid else ElevationState.UNKNOWN
        privilege_mismatch = (not self.self_elevated) and elevation in (
            ElevationState.ELEVATED,
            ElevationState.ELEVATED_OR_PROTECTED,
        )
        return TargetContext(
            hwnd=int(hwnd),
            pid=int(pid),
            app_identity=app_identity,
            window_title=window_title,
            class_name=class_name,
            elevation=elevation,
            self_elevated=self.self_elevated,
            privilege_mismatch=privilege_mismatch,
        )

    @staticmethod
    def foreground_key() -> tuple[int, int]:
        hwnd = win32gui.GetForegroundWindow()
        try:
            if hwnd:
                return int(hwnd), win32process.GetWindowThreadProcessId(hwnd)[1]
        except win32gui.error:
            pass
        return 0, 0

    def is_same_foreground(self, expected: TargetContext) -> bool:
        return bool(expected.pid and self.foreground_key() == (expected.hwnd, expected.pid))

    def edit_selection(self, target: TargetContext, *, strict: bool = False) -> Optional[EditSelection]:
        """Only trust selection metadata from a focused, native, editable control."""
        if target.elevation != ElevationState.STANDARD or not self.is_same_foreground(target):
            return None
        info = _GuiThreadInfo()
        info.cbSize = ctypes.sizeof(info)
        if not _user32.GetGUIThreadInfo(0, ctypes.byref(info)) or info.active != target.hwnd:
            return None
        hwnd = info.focus
        if not hwnd or info.flags & ~1:  # GUI_CARETBLINKING is normal.
            return None
        try:
            if win32process.GetWindowThreadProcessId(hwnd)[1] != target.pid:
                return None
            if win32gui.GetClassName(hwnd).casefold() not in {
                "edit", "richedit20w", "richedit50w", "richeditd2dpt",
            }:
                return None
            # Unsupported controls can still use manual copy. Known native fields
            # with unsafe or unreadable state must not fall through to that path.
            blocked = EditSelection(hwnd, -1, -1, -1) if strict else None
            if win32gui.GetWindowLong(hwnd, -16) & (0x20 | 0x800 | 0x08000000):
                return blocked

            def query(message):
                ok, result = win32gui.SendMessageTimeout(hwnd, message, 0, 0, 2, 80)
                if not ok:
                    raise TimeoutError
                return result

            if query(0xD2):  # EM_GETPASSWORDCHAR
                return blocked
            length = query(0x0E)  # WM_GETTEXTLENGTH
            selection = query(0xB0)  # EM_GETSEL packed offsets
            start, end = selection & 0xffff, (selection >> 16) & 0xffff
            if not 0 <= start <= end < 0xffff or end > length:
                return blocked
            return EditSelection(hwnd, start, end, length)
        except (OSError, win32gui.error):
            return EditSelection(hwnd, -1, -1, -1) if strict else None

    @staticmethod
    def get_last_input_tick() -> int:
        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if _user32.GetLastInputInfo(ctypes.byref(lii)):
            return int(lii.dwTime)
        return 0

    @staticmethod
    def _wait_for_modifiers_release(timeout_s: float = 0.45) -> None:
        """Wait for user to release trigger hotkey modifiers (Ctrl/Alt/Shift)."""
        deadline = time.monotonic() + timeout_s
        keys = (
            VK_CONTROL,
            VK_LCONTROL,
            VK_RCONTROL,
            VK_MENU,
            VK_LMENU,
            VK_RMENU,
            VK_SHIFT,
            VK_LSHIFT,
            VK_RSHIFT,
        )
        while time.monotonic() < deadline:
            if not any((win32api.GetAsyncKeyState(vk) & 0x8000) != 0 for vk in keys):
                return
            time.sleep(0.01)

    @staticmethod
    def _send_single_key(vk: int, key_up: bool = False) -> int:
        evt = _make_key_input(vk, key_up=key_up)
        return int(_user32.SendInput(1, ctypes.byref(evt), ctypes.sizeof(_INPUT)))

    def send_ctrl_shortcut(self, vk_letter: int, step_delay_s: float = 0.015,
                           *, guard: Optional[Callable[[], bool]] = None) -> int:
        """Inject a stepped Ctrl+<letter> shortcut reliable in Chromium/Electron & Win32 apps."""
        self._wait_for_modifiers_release(timeout_s=0.45)
        if guard and not guard():
            return 0
        for mod_vk in (VK_LMENU, VK_RMENU, VK_MENU, VK_LSHIFT, VK_RSHIFT, VK_SHIFT):
            if (win32api.GetAsyncKeyState(mod_vk) & 0x8000) != 0:
                self._send_single_key(mod_vk, key_up=True)

        total_sent = 0
        sequence = (
            (VK_CONTROL, False),
            (vk_letter, False),
            (vk_letter, True),
            (VK_CONTROL, True),
        )
        for vk, is_up in sequence:
            # Focus can change during modifier release or between Ctrl and the letter.
            if not is_up and guard and not guard():
                if total_sent:
                    self._send_single_key(VK_CONTROL, key_up=True)
                return 0
            sent = self._send_single_key(vk, key_up=is_up)
            if sent == 0:
                # Best-effort release Ctrl if a mid-sequence SendInput was blocked
                if not is_up and vk == vk_letter:
                    self._send_single_key(VK_CONTROL, key_up=True)
                return 0
            total_sent += sent
            if step_delay_s > 0:
                time.sleep(step_delay_s)
        return total_sent

    def send_select_all(self, *, guard: Optional[Callable[[], bool]] = None) -> int:
        return self.send_ctrl_shortcut(VK_A, guard=guard)

    def send_copy(self, *, guard: Optional[Callable[[], bool]] = None) -> int:
        return self.send_ctrl_shortcut(VK_C, guard=guard)

    def send_paste(self, *, guard: Optional[Callable[[], bool]] = None) -> int:
        return self.send_ctrl_shortcut(VK_V, guard=guard)
