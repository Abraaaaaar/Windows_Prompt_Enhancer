"""Windows native activation hotkey (.lnk launcher) & single-instance wake guard.

Because a quit Python process cannot listen for keyboard events on its own, this
module pairs two zero-overhead native Windows mechanisms:
1. A Start Menu `.lnk` shortcut (`%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\PromptChord.lnk`)
   whose native Windows `Hotkey` property (`IShellLink.SetHotkey`) launches
   `pythonw.exe -m prompt_enhancer` silently when the user presses the configured
   activation hotkey (default `ctrl+alt+o`)—even after quitting with `ctrl+alt+q`.
2. A Win32 named mutex + named wake event (`SingleInstanceGuard`) so pressing
   the activation hotkey while the utility is already running never spawns a
   duplicate process; instead it wakes/resumes the existing instance cleanly.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

import pythoncom
import win32api
import win32event
import winerror
from win32com.propsys import propsys, pscon
from win32com.shell import shell, shellcon

from prompt_enhancer.package_context import local_state, package_family

HOTKEYF_SHIFT = 0x01
HOTKEYF_CONTROL = 0x02
HOTKEYF_ALT = 0x04

APP_USER_MODEL_ID = "WindowsPromptEnhancer.DesktopApp"
DEFAULT_SHORTCUT_NAME = "PromptChord.lnk"
LEGACY_SHORTCUT_NAME = "Windows Prompt Enhancer.lnk"
DEFAULT_MUTEX_NAME = "Local\\WindowsPromptEnhancer_SingleInstance_Mutex"
DEFAULT_ACTIVATE_EVENT_NAME = "Local\\WindowsPromptEnhancer_Activate_Event"

_FUNCTION_KEY_VK = {f"f{i}": 0x70 + (i - 1) for i in range(1, 13)}


def set_process_app_user_model_id(app_id: str = APP_USER_MODEL_ID) -> bool:
    """Bind the running Python process to an explicit Windows Taskbar AppUserModelID.

    Must be called before creating any Tk/CustomTkinter windows so Windows groups
    the running app under its own taskbar icon instead of generic `pythonw.exe`.
    """
    if package_family():
        return False  # Keep the manifest-provided taskbar identity.
    try:
        hr = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
        return hr == 0
    except Exception:
        return False


def parse_windows_shortcut_hotkey(combo: str) -> int:
    """Convert a hotkey string like `ctrl+alt+o` into a Win32 IShellLink WORD value."""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if len(parts) < 2:
        raise ValueError(
            f"Activation hotkey '{combo}' must include modifiers and a key (e.g., 'ctrl+alt+o')."
        )

    mod_flags = 0
    key_token: Optional[str] = None
    for part in parts:
        if part in ("ctrl", "control"):
            mod_flags |= HOTKEYF_CONTROL
        elif part == "alt":
            mod_flags |= HOTKEYF_ALT
        elif part == "shift":
            mod_flags |= HOTKEYF_SHIFT
        else:
            if key_token is not None:
                raise ValueError(f"Activation hotkey '{combo}' specifies multiple main keys.")
            key_token = part

    if mod_flags == 0 or key_token is None:
        raise ValueError(
            f"Activation hotkey '{combo}' requires at least one modifier (ctrl/alt/shift) and a key."
        )

    if len(key_token) == 1 and ("a" <= key_token <= "z" or "0" <= key_token <= "9"):
        vk = ord(key_token.upper())
    elif key_token in _FUNCTION_KEY_VK:
        vk = _FUNCTION_KEY_VK[key_token]
    else:
        raise ValueError(
            f"Unsupported key '{key_token}' for Windows shortcut hotkey '{combo}'. "
            "Use A-Z, 0-9, or F1-F12."
        )

    return (mod_flags << 8) | vk


def _shortcut_in(directory: Path) -> Path:
    """Reuse our existing link so upgrades don't register a conflicting hotkey."""
    current = directory / DEFAULT_SHORTCUT_NAME
    legacy = directory / LEGACY_SHORTCUT_NAME
    if not package_family() and not current.exists() and legacy.is_file():
        try:
            if read_launcher_shortcut_app_id(legacy) == APP_USER_MODEL_ID:
                return legacy
        except (OSError, pythoncom.com_error):
            pass
    return current


def default_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return _shortcut_in(
            Path(appdata)
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
        )
    return _shortcut_in(Path.home())


def resolve_pythonw_executable(executable: Optional[Path] = None) -> Path:
    """Resolve `pythonw.exe` alongside the active interpreter for silent background launch."""
    base = Path(executable) if executable is not None else Path(sys.executable)
    if base.name.lower() == "pythonw.exe" and base.exists():
        return base
    sibling = base.with_name("pythonw.exe")
    if sibling.exists():
        return sibling
    return base


def resolve_launch_target(
    executable: Optional[Path] = None,
    config_path: Optional[Path] = None,
    frozen: Optional[bool] = None,
) -> tuple[Path, str]:
    """Resolve the target executable and CLI arguments for both source & PyInstaller `.exe` runs."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if is_frozen:
        target_exe = Path(executable) if executable is not None else Path(sys.executable)
        args = f'--config "{config_path}"' if config_path is not None else ""
        return target_exe, args

    target_exe = resolve_pythonw_executable(executable)
    args = "-m prompt_enhancer"
    if config_path is not None:
        args = f'-m prompt_enhancer --config "{config_path}"'
    return target_exe, args


def is_launcher_shortcut_installed(shortcut_path: Optional[Path] = None) -> bool:
    lnk_path = shortcut_path or default_shortcut_path()
    return lnk_path.exists()


def default_icon_path() -> Path:
    state = local_state()
    if state:
        return state / "app.ico"
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "WindowsPromptEnhancer" / "app.ico"
    return Path.home() / ".windows_prompt_enhancer" / "app.ico"


def default_desktop_shortcut_path() -> Path:
    userprofile = os.environ.get("USERPROFILE")
    base = Path(userprofile) if userprofile else Path.home()
    return _shortcut_in(base / "Desktop")


def install_launcher_shortcut(
    hotkey_combo: Optional[str],
    config_path: Optional[Path] = None,
    shortcut_path: Optional[Path] = None,
    pythonw_path: Optional[Path] = None,
    working_dir: Optional[Path] = None,
    frozen: Optional[bool] = None,
    icon_path: Optional[Path] = None,
) -> Path:
    """Create or update a Windows `.lnk` shortcut (with custom icon and optional hotkey)."""
    if package_family():
        raise RuntimeError("Windows manages the packaged Start menu entry.")
    hotkey_word = parse_windows_shortcut_hotkey(hotkey_combo) if hotkey_combo else 0
    lnk_path = shortcut_path or default_shortcut_path()
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    # Only migrate a verified legacy link, never a custom or unrelated shortcut.
    migrate = (
        lnk_path.name == LEGACY_SHORTCUT_NAME
        and _shortcut_in(lnk_path.parent) == lnk_path
    )

    target_exe, args = resolve_launch_target(
        executable=pythonw_path,
        config_path=config_path,
        frozen=frozen,
    )
    work_dir = working_dir or (target_exe.parent if bool(getattr(sys, "frozen", False)) else Path.cwd())

    resolved_icon = icon_path
    if resolved_icon is None:
        try:
            from prompt_enhancer.tray import save_app_ico

            resolved_icon = save_app_ico(default_icon_path())
        except Exception:
            resolved_icon = None

    pythoncom.CoInitialize()
    try:
        link = pythoncom.CoCreateInstance(
            shell.CLSID_ShellLink,
            None,
            pythoncom.CLSCTX_INPROC_SERVER,
            shell.IID_IShellLink,
        )
        link.SetPath(str(target_exe))
        link.SetArguments(args)
        link.SetWorkingDirectory(str(work_dir))
        desc = (
            f"PromptChord (Activation Hotkey: {hotkey_combo})"
            if hotkey_combo
            else "PromptChord"
        )
        link.SetDescription(desc)
        if hotkey_word:
            link.SetHotkey(hotkey_word)
        if resolved_icon is not None and resolved_icon.exists():
            link.SetIconLocation(str(resolved_icon), 0)

        # Stamp matching System.AppUserModel.ID so pinning the shortcut to the
        # Windows Taskbar unifies the pinned icon with the running window.
        try:
            prop_store = link.QueryInterface(propsys.IID_IPropertyStore)
            prop_store.SetValue(
                pscon.PKEY_AppUserModel_ID,
                propsys.PROPVARIANTType(APP_USER_MODEL_ID, pythoncom.VT_LPWSTR),
            )
            prop_store.Commit()
        except Exception:
            pass

        persist = link.QueryInterface(pythoncom.IID_IPersistFile)
        persist.Save(str(lnk_path), 0)
    finally:
        pythoncom.CoUninitialize()

    if migrate:
        # Windows rename fails rather than overwriting a newly created link.
        try:
            lnk_path = lnk_path.rename(lnk_path.with_name(DEFAULT_SHORTCUT_NAME))
        except OSError:
            logging.getLogger(__name__).warning("Could not rename legacy shortcut", exc_info=True)

    try:
        shell.SHChangeNotify(shellcon.SHCNE_ASSOCCHANGED, shellcon.SHCNF_IDLIST, None, None)
    except Exception:
        pass
    return lnk_path


def read_launcher_shortcut_hotkey(shortcut_path: Optional[Path] = None) -> Optional[int]:
    """Read the raw Win32 hotkey WORD from an existing `.lnk` shortcut, or None if missing."""
    lnk_path = shortcut_path or default_shortcut_path()
    if not lnk_path.exists():
        return None
    pythoncom.CoInitialize()
    try:
        link = pythoncom.CoCreateInstance(
            shell.CLSID_ShellLink,
            None,
            pythoncom.CLSCTX_INPROC_SERVER,
            shell.IID_IShellLink,
        )
        persist = link.QueryInterface(pythoncom.IID_IPersistFile)
        persist.Load(str(lnk_path), 0)
        return int(link.GetHotkey())
    finally:
        pythoncom.CoUninitialize()


def read_launcher_shortcut_app_id(shortcut_path: Optional[Path] = None) -> Optional[str]:
    """Read System.AppUserModel.ID from an existing `.lnk` shortcut, or None."""
    lnk_path = shortcut_path or default_shortcut_path()
    if not lnk_path.exists():
        return None
    pythoncom.CoInitialize()
    try:
        link = pythoncom.CoCreateInstance(
            shell.CLSID_ShellLink,
            None,
            pythoncom.CLSCTX_INPROC_SERVER,
            shell.IID_IShellLink,
        )
        persist = link.QueryInterface(pythoncom.IID_IPersistFile)
        persist.Load(str(lnk_path), 0)
        prop_store = link.QueryInterface(propsys.IID_IPropertyStore)
        val = prop_store.GetValue(pscon.PKEY_AppUserModel_ID).GetValue()
        return str(val) if val else None
    finally:
        pythoncom.CoUninitialize()


def uninstall_launcher_shortcut(shortcut_path: Optional[Path] = None) -> bool:
    """Remove the Start Menu `.lnk` launcher shortcut if present."""
    if package_family():
        raise RuntimeError("Windows manages the packaged Start menu entry.")
    lnk_path = shortcut_path or default_shortcut_path()
    if not lnk_path.exists():
        return False
    lnk_path.unlink()
    try:
        shell.SHChangeNotify(shellcon.SHCNE_ASSOCCHANGED, shellcon.SHCNF_IDLIST, None, None)
    except Exception:
        pass
    return True


class SingleInstanceGuard:
    """Win32 named mutex + wake event ensuring one clean background instance."""

    def __init__(
        self,
        mutex_name: str = DEFAULT_MUTEX_NAME,
        activate_event_name: str = DEFAULT_ACTIVATE_EVENT_NAME,
    ) -> None:
        self.mutex_name = mutex_name
        self.activate_event_name = activate_event_name
        self._mutex_handle = None
        self._activate_event = None
        self._stop_event = None
        self._listener_thread: Optional[threading.Thread] = None
        self._is_primary = False

    @property
    def is_primary(self) -> bool:
        return self._is_primary

    def acquire(self) -> bool:
        """Acquire primary instance lock. Returns False if another instance is already running."""
        handle = win32event.CreateMutex(None, False, self.mutex_name)
        already_exists = win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS
        if already_exists:
            win32api.CloseHandle(handle)
            self._is_primary = False
            return False

        self._mutex_handle = handle
        self._activate_event = win32event.CreateEvent(
            None, False, False, self.activate_event_name
        )
        self._stop_event = win32event.CreateEvent(None, True, False, None)
        self._is_primary = True
        return True

    def signal_existing_instance(self) -> bool:
        """Signal an already-running primary instance to activate/resume."""
        try:
            evt = win32event.OpenEvent(
                win32event.EVENT_MODIFY_STATE, False, self.activate_event_name
            )
        except Exception:
            return False
        try:
            win32event.SetEvent(evt)
            return True
        finally:
            win32api.CloseHandle(evt)

    def start_activation_listener(self, on_activate: Callable[[], None]) -> None:
        """Listen asynchronously (0% CPU idle) for activation signals from secondary launches."""
        if not self._is_primary or self._activate_event is None or self._stop_event is None:
            return

        def _wait_loop() -> None:
            handles = [self._activate_event, self._stop_event]
            while True:
                rc = win32event.WaitForMultipleObjects(handles, False, win32event.INFINITE)
                if rc == win32event.WAIT_OBJECT_0:
                    try:
                        on_activate()
                    except Exception:
                        pass
                else:
                    break

        self._listener_thread = threading.Thread(target=_wait_loop, daemon=True)
        self._listener_thread.start()

    def close(self) -> None:
        if self._stop_event is not None:
            try:
                win32event.SetEvent(self._stop_event)
            except Exception:
                pass
        if self._listener_thread is not None and self._listener_thread.is_alive():
            self._listener_thread.join(timeout=1.0)
        self._listener_thread = None

        for attr in ("_stop_event", "_activate_event", "_mutex_handle"):
            handle = getattr(self, attr)
            if handle is not None:
                try:
                    win32api.CloseHandle(handle)
                except Exception:
                    pass
                setattr(self, attr, None)
        self._is_primary = False
