"""Global Hotkey Controller (zero arbitrary keystroke logging).

Registers ONLY explicit user-configured hotkey combinations (`general_mode`,
`coding_mode`, `undo`, `pause_toggle`, `exit_app`). Supports `pynput` (default)
and `keyboard` backends selectable via `config.json`.
"""

from __future__ import annotations

from typing import Callable, Dict, List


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

    def register(self, bindings: Dict[str, Callable[[], None]]) -> None:
        self._bindings = {
            self.normalize_combo(combo): callback for combo, callback in bindings.items()
        }

    def start(self) -> None:
        from pynput import keyboard as pynput_keyboard

        self._listener = pynput_keyboard.GlobalHotKeys(self._bindings)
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
