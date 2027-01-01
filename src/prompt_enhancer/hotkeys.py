"""Global Hotkey Controller (zero arbitrary keystroke logging).

Registers ONLY explicit user-configured hotkey combinations (`general_mode`,
`coding_mode`, `undo`, `pause_toggle`, `exit_app`). Supports `pynput` (default)
and `keyboard` backends selectable via `config.json`.
"""

from __future__ import annotations

from typing import Callable, Dict, List

import win32api
import win32con


class HotkeyBackend:
    """Abstract interface for global hotkey registration."""

    def register(self, bindings: Dict[str, Callable[[], None]]) -> None:
        raise NotImplementedError

    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError


class PynputHotkeyBackend(HotkeyBackend):
    """Global hotkey listener using `pynput.keyboard.GlobalHotKeys`."""

    _SPECIAL_KEYS = {
        "ctrl",
        "alt",
        "shift",
        "cmd",
        "win",
        "pause",
        "esc",
        "tab",
        "enter",
        "space",
    }

    @classmethod
    def normalize_combo(cls, combo: str) -> str:
        parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
        normalized: List[str] = []
        for part in parts:
            if part in cls._SPECIAL_KEYS or (part.startswith("f") and part[1:].isdigit()):
                normalized.append(f"<{part}>")
            else:
                normalized.append(part)
        return "+".join(normalized)

    def __init__(self) -> None:
        self._bindings: Dict[str, Callable[[], None]] = {}
        self._listener = None
        self.scoped_chords: Dict[int, Callable[[], bool]] = {}
        self.exit_key: int | None = None
        self._claimed_keys: set[int] = set()

    def _filter_scoped_chords(self, msg, data):
        # Only suppress an exact Ctrl+Alt chord claimed by the foreground app handler.
        vk = data.vkCode
        listener = self._listener
        if vk not in self.scoped_chords or listener is None:
            return True
        # GlobalHotKeys ignores SendKeys. Permit automation only for the
        # configured exit chord, never lower-integrity injections or edits.
        if data.flags & 0x02 or (data.flags & 0x10 and vk != self.exit_key):
            return True
        if msg in (win32con.WM_KEYUP, win32con.WM_SYSKEYUP):
            if vk not in self._claimed_keys:
                return True
            self._claimed_keys.remove(vk)
        elif msg in (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN):
            if vk not in self._claimed_keys:
                def down(key):
                    return bool(win32api.GetAsyncKeyState(key) & 0x8000)

                extras = (win32con.VK_SHIFT, win32con.VK_LWIN, win32con.VK_RWIN, win32con.VK_RMENU)
                if (not down(win32con.VK_CONTROL) or not down(win32con.VK_MENU)
                        or any(down(key) for key in extras) or not self.scoped_chords[vk]()):
                    return True
                self._claimed_keys.add(vk)
        else:
            return True
        listener.suppress_event()
        return False

    def register(self, bindings: Dict[str, Callable[[], None]]) -> None:
        self._bindings = {
            self.normalize_combo(combo): callback for combo, callback in bindings.items()
        }

    def start(self) -> None:
        from pynput import keyboard as pynput_keyboard

        self._claimed_keys.clear()
        options = {"win32_event_filter": self._filter_scoped_chords} if self.scoped_chords else {}
        self._listener = pynput_keyboard.GlobalHotKeys(self._bindings, **options)
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None


class KeyboardHotkeyBackend(HotkeyBackend):
    """Global hotkey listener using `keyboard.add_hotkey`."""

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


def create_hotkey_backend(name: str) -> HotkeyBackend:
    normalized = name.strip().lower()
    if normalized == "pynput":
        return PynputHotkeyBackend()
    if normalized == "keyboard":
        return KeyboardHotkeyBackend()
    raise ValueError(f"Unsupported hotkey backend '{name}'. Use 'pynput' or 'keyboard'.")
