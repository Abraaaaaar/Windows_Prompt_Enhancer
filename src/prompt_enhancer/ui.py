"""Lightweight Tkinter Status Toast, First-Run Privacy Gate, and Manual-Insert Fallback UI.

Design invariants:
- The floating status toast sets Win32 `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW` so
  showing `Refining...`, `Done`, or error notices NEVER steals keyboard focus
  from the target application.
- All UI commands are marshaled onto the main Tkinter thread via a thread-safe
  `queue.Queue` so background hotkey/worker threads never touch Tk directly.
"""

from __future__ import annotations

import ctypes
from pathlib import Path
import queue
import tkinter as tk
from tkinter import scrolledtext
from typing import Callable, Optional, Protocol

import win32gui

from prompt_enhancer.config import AppConfig
from prompt_enhancer.credentials import PRIVACY_NOTICE_TEXT, CredentialManager
from prompt_enhancer.launcher import set_process_app_user_model_id

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080

WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
SM_CXICON = 11
SM_CYICON = 12
SM_CXSMICON = 49
SM_CYSMICON = 50

_TOAST_COLORS = {
    "info": ("#1E293B", "#38BDF8", "#F8FAFC"),
    "success": ("#14291E", "#22C55E", "#F0FDF4"),
    "warning": ("#2D2110", "#F59E0B", "#FFFBEB"),
    "error": ("#2E1518", "#EF4444", "#FEF2F2"),
}


class StatusPresenter(Protocol):
    """Protocol decoupling pipeline logic from Tkinter for clean unit testing."""

    def show_toast(self, message: str, level: str = "info", duration_ms: int = 2400) -> None: ...

    def hide_toast(self) -> None: ...

    def show_fallback_dialog(self, reason: str, refined_text: str) -> None: ...

    def request_shutdown(self) -> None: ...


def _apply_no_activate_style(window: tk.Toplevel) -> None:
    """Prevent a floating toast window from ever stealing focus on Windows."""
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        if not hwnd:
            hwnd = window.winfo_id()
        style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        ctypes.windll.user32.SetWindowLongW(
            hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        )
    except Exception:
        pass


def apply_window_icon(
    window: tk.Misc,
    icon_path: Optional[Path],
    is_root: bool = False,
) -> None:
    """Apply `.ico` to a Tk/CustomTkinter window for Titlebar, Alt+Tab, and Taskbar.

    Defeats CustomTkinter's 200ms delayed default-icon overwrite on CTkToplevel
    and sends Win32 WM_SETICON (ICON_BIG + ICON_SMALL) directly to the top-level HWND.
    """
    if icon_path is None or not icon_path.exists():
        return
    ico_str = str(icon_path)

    def _apply_once() -> None:
        try:
            if not window.winfo_exists():
                return
        except Exception:
            return

        try:
            if is_root:
                window.iconbitmap(default=ico_str)  # type: ignore[attr-defined]
            else:
                window.wm_iconbitmap(ico_str)  # type: ignore[attr-defined]
        except Exception:
            pass

        try:
            window.update_idletasks()
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(window.winfo_id()) or window.winfo_id()
            cx_big = user32.GetSystemMetrics(SM_CXICON) or 32
            cy_big = user32.GetSystemMetrics(SM_CYICON) or 32
            cx_sm = user32.GetSystemMetrics(SM_CXSMICON) or 16
            cy_sm = user32.GetSystemMetrics(SM_CYSMICON) or 16

            user32.LoadImageW.restype = ctypes.c_void_p
            h_big = user32.LoadImageW(None, ico_str, IMAGE_ICON, cx_big, cy_big, LR_LOADFROMFILE)
            h_sm = user32.LoadImageW(None, ico_str, IMAGE_ICON, cx_sm, cy_sm, LR_LOADFROMFILE)
            if h_big:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, h_big)
            if h_sm:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, h_sm)
        except Exception:
            pass

    _apply_once()
    # CustomTkinter schedules an internal after(200, ...) that resets CTkToplevel icons.
    try:
        window.after(260, _apply_once)
    except Exception:
        pass


class TkStatusPresenter:
    """Main-thread Tkinter presenter implementing non-intrusive toasts & fallback UI."""

    def __init__(
        self,
        toast_position: str = "cursor",
        on_copy_fallback: Optional[Callable[[str], None]] = None,
        icon_path: Optional[Path] = None,
    ) -> None:
        set_process_app_user_model_id()
        self.toast_position = toast_position
        self._on_copy_fallback = on_copy_fallback
        self._icon_path = icon_path
        self._queue: "queue.Queue[tuple[str, tuple]]" = queue.Queue()
        try:
            import customtkinter as ctk

            ctk.set_appearance_mode("dark")
            ctk.set_default_color_theme("blue")
            self._root = ctk.CTk()
        except Exception:
            self._root = tk.Tk()
        self._root.withdraw()
        self._root.title("Windows Prompt Enhancer")
        apply_window_icon(self._root, self._icon_path, is_root=True)
        self._toast_win: Optional[tk.Toplevel] = None
        self._toast_after_id: Optional[str] = None
        self._stopped = False

    @property
    def root(self) -> tk.Tk:
        return self._root

    def show_first_run_setup(
        self,
        config: AppConfig,
        credential_manager: CredentialManager,
        force_show: bool = False,
    ) -> bool:
        """Show blocking first-run privacy disclosure & Windows Credential Manager key dialog.

        Returns True only when privacy notice is accepted AND a valid API key is stored
        in Windows Credential Manager.
        """
        has_key = credential_manager.has_api_key()
        if not force_show and config.privacy_notice_accepted and has_key:
            return True

        accepted = {"ok": False}

        dialog = tk.Toplevel(self._root)
        dialog.title("Windows Prompt Enhancer — Setup & Privacy Notice")
        dialog.geometry("560x470")
        dialog.resizable(False, False)
        dialog.configure(bg="#0F172A")
        dialog.attributes("-topmost", True)
        apply_window_icon(dialog, self._icon_path)

        frame = tk.Frame(dialog, bg="#0F172A", padx=20, pady=16)
        frame.pack(fill="both", expand=True)

        tk.Label(
            frame,
            text="Windows Prompt Enhancer — First-Run Setup",
            font=("Segoe UI", 13, "bold"),
            bg="#0F172A",
            fg="#F8FAFC",
            anchor="w",
        ).pack(fill="x", pady=(0, 8))

        notice_box = scrolledtext.ScrolledText(
            frame,
            height=9,
            wrap="word",
            font=("Segoe UI", 9),
            bg="#1E293B",
            fg="#E2E8F0",
            relief="flat",
            padx=10,
            pady=8,
        )
        notice_box.insert("1.0", PRIVACY_NOTICE_TEXT)
        notice_box.configure(state="disabled")
        notice_box.pack(fill="x", pady=(0, 10))

        consent_var = tk.BooleanVar(value=config.privacy_notice_accepted)
        tk.Checkbutton(
            frame,
            text="I understand explicitly selected text is sent externally to Google's Gemini API.",
            variable=consent_var,
            bg="#0F172A",
            fg="#F8FAFC",
            selectcolor="#1E293B",
            activebackground="#0F172A",
            activeforeground="#F8FAFC",
            font=("Segoe UI", 9, "bold"),
            anchor="w",
            wraplength=510,
            justify="left",
        ).pack(fill="x", pady=(0, 12))

        key_status_text = (
            "Gemini API Key (already saved in Windows Credential Manager — leave blank to keep):"
            if has_key
            else "Gemini API Key (saved securely in Windows Credential Manager, never in .env):"
        )
        tk.Label(
            frame,
            text=key_status_text,
            font=("Segoe UI", 9),
            bg="#0F172A",
            fg="#CBD5E1",
            anchor="w",
            wraplength=510,
            justify="left",
        ).pack(fill="x", pady=(0, 4))

        key_var = tk.StringVar()
        key_entry = tk.Entry(
            frame,
            textvariable=key_var,
            show="*",
            font=("Consolas", 10),
            bg="#1E293B",
            fg="#F8FAFC",
            insertbackground="#F8FAFC",
            relief="flat",
        )
        key_entry.pack(fill="x", ipady=6, pady=(0, 6))

        error_label = tk.Label(
            frame,
            text="",
            font=("Segoe UI", 9),
            bg="#0F172A",
            fg="#F87171",
            anchor="w",
        )
        error_label.pack(fill="x", pady=(0, 10))

        btn_row = tk.Frame(frame, bg="#0F172A")
        btn_row.pack(fill="x", side="bottom")

        def on_save() -> None:
            if not consent_var.get():
                error_label.configure(
                    text="Please confirm the privacy disclosure before continuing."
                )
                return
            entered = key_var.get().strip()
            if entered:
                try:
                    credential_manager.set_api_key(entered)
                except Exception as exc:
                    error_label.configure(text=f"Could not save key: {exc}")
                    return
            elif not credential_manager.has_api_key():
                error_label.configure(
                    text="Please enter your Gemini API key (from Google AI Studio)."
                )
                return

            config.privacy_notice_accepted = True
            accepted["ok"] = True
            dialog.destroy()

        def on_cancel() -> None:
            accepted["ok"] = False
            dialog.destroy()

        dialog.protocol("WM_DELETE_WINDOW", on_cancel)

        tk.Button(
            btn_row,
            text="Cancel / Exit",
            command=on_cancel,
            bg="#334155",
            fg="#F8FAFC",
            relief="flat",
            padx=14,
            pady=6,
            font=("Segoe UI", 9),
        ).pack(side="right", padx=(8, 0))

        tk.Button(
            btn_row,
            text="Accept & Save",
            command=on_save,
            bg="#2563EB",
            fg="#FFFFFF",
            relief="flat",
            padx=16,
            pady=6,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="right")

        dialog.grab_set()
        self._root.wait_window(dialog)
        return accepted["ok"]

    # Thread-safe external API (safe to call from hotkey/worker threads)
    def show_toast(self, message: str, level: str = "info", duration_ms: int = 2400) -> None:
        self._queue.put(("toast", (message, level, duration_ms)))

    def hide_toast(self) -> None:
        self._queue.put(("hide_toast", ()))

    def show_fallback_dialog(self, reason: str, refined_text: str) -> None:
        self._queue.put(("fallback", (reason, refined_text)))

    def schedule_setup_dialog(
        self,
        config: AppConfig,
        credential_manager: CredentialManager,
        on_saved: Optional[Callable[[], None]] = None,
    ) -> None:
        """Open the privacy/API-key setup dialog safely from a background thread (e.g. tray menu)."""
        self._queue.put(("setup", (config, credential_manager, on_saved)))

    def schedule_callback(self, fn: Callable[[], None]) -> None:
        """Schedule an arbitrary UI callback safely onto the main Tk thread."""
        self._queue.put(("callback", (fn,)))

    def request_shutdown(self) -> None:
        self._queue.put(("shutdown", ()))

    def _compute_toast_xy(self, width: int, height: int) -> tuple[int, int]:
        screen_w = self._root.winfo_screenwidth()
        screen_h = self._root.winfo_screenheight()
        margin = 18
        if self.toast_position == "cursor":
            try:
                cx, cy = win32gui.GetCursorPos()
                x = min(max(margin, cx + 16), screen_w - width - margin)
                y = min(max(margin, cy + 20), screen_h - height - 56)
                return x, y
            except Exception:
                pass
        return screen_w - width - margin, screen_h - height - 64

    def _render_toast(self, message: str, level: str, duration_ms: int) -> None:
        self._destroy_toast()
        bg, accent, fg = _TOAST_COLORS.get(level, _TOAST_COLORS["info"])

        win = tk.Toplevel(self._root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-alpha", 0.95)
        except Exception:
            pass
        win.configure(bg=accent)

        inner = tk.Frame(win, bg=bg, padx=14, pady=8)
        inner.pack(padx=1, pady=1, fill="both", expand=True)

        dot = tk.Label(inner, text="●", bg=bg, fg=accent, font=("Segoe UI", 10))
        dot.pack(side="left", padx=(0, 8))

        lbl = tk.Label(
            inner,
            text=message,
            bg=bg,
            fg=fg,
            font=("Segoe UI", 9, "bold"),
            justify="left",
            wraplength=360,
        )
        lbl.pack(side="left")

        win.update_idletasks()
        w = win.winfo_reqwidth()
        h = win.winfo_reqheight()
        x, y = self._compute_toast_xy(w, h)
        win.geometry(f"+{x}+{y}")
        _apply_no_activate_style(win)
        self._toast_win = win

        if duration_ms > 0:
            self._toast_after_id = self._root.after(duration_ms, self._destroy_toast)

    def _destroy_toast(self) -> None:
        if self._toast_after_id is not None:
            try:
                self._root.after_cancel(self._toast_after_id)
            except Exception:
                pass
            self._toast_after_id = None
        if self._toast_win is not None:
            try:
                self._toast_win.destroy()
            except Exception:
                pass
            self._toast_win = None

    def _render_fallback_dialog(self, reason: str, refined_text: str) -> None:
        self._destroy_toast()
        win = tk.Toplevel(self._root)
        win.title("Refined Prompt — Manual Insertion Fallback")
        win.geometry("620x420")
        win.configure(bg="#0F172A")
        win.attributes("-topmost", True)
        apply_window_icon(win, self._icon_path)

        frame = tk.Frame(win, bg="#0F172A", padx=16, pady=14)
        frame.pack(fill="both", expand=True)

        tk.Label(
            frame,
            text="Auto-paste aborted to protect your text",
            font=("Segoe UI", 11, "bold"),
            bg="#0F172A",
            fg="#F59E0B",
            anchor="w",
        ).pack(fill="x")

        tk.Label(
            frame,
            text=reason,
            font=("Segoe UI", 9),
            bg="#0F172A",
            fg="#CBD5E1",
            anchor="w",
            wraplength=580,
            justify="left",
        ).pack(fill="x", pady=(2, 10))

        text_area = scrolledtext.ScrolledText(
            frame,
            wrap="word",
            font=("Segoe UI", 10),
            bg="#1E293B",
            fg="#F8FAFC",
            insertbackground="#F8FAFC",
            relief="flat",
            padx=10,
            pady=8,
        )
        text_area.insert("1.0", refined_text)
        text_area.pack(fill="both", expand=True, pady=(0, 10))

        status_lbl = tk.Label(
            frame,
            text="Copy the refined prompt below and paste it manually when ready.",
            font=("Segoe UI", 9),
            bg="#0F172A",
            fg="#94A3B8",
            anchor="w",
        )
        status_lbl.pack(fill="x", pady=(0, 8))

        btn_row = tk.Frame(frame, bg="#0F172A")
        btn_row.pack(fill="x")

        def copy_and_confirm() -> None:
            content = text_area.get("1.0", "end-1c")
            if self._on_copy_fallback is not None:
                self._on_copy_fallback(content)
            else:
                self._root.clipboard_clear()
                self._root.clipboard_append(content)
                self._root.update()
            status_lbl.configure(text="Copied to clipboard!", fg="#22C55E")

        tk.Button(
            btn_row,
            text="Close",
            command=win.destroy,
            bg="#334155",
            fg="#F8FAFC",
            relief="flat",
            padx=14,
            pady=6,
            font=("Segoe UI", 9),
        ).pack(side="right", padx=(8, 0))

        tk.Button(
            btn_row,
            text="Copy to Clipboard",
            command=copy_and_confirm,
            bg="#2563EB",
            fg="#FFFFFF",
            relief="flat",
            padx=14,
            pady=6,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="right")

    def _poll_queue(self) -> None:
        if self._stopped:
            return
        try:
            while True:
                action, args = self._queue.get_nowait()
                if action == "toast":
                    self._render_toast(*args)
                elif action == "hide_toast":
                    self._destroy_toast()
                elif action == "fallback":
                    self._render_fallback_dialog(*args)
                elif action == "setup":
                    cfg, cred_mgr, on_saved = args
                    if self.show_first_run_setup(cfg, cred_mgr, force_show=True) and on_saved:
                        on_saved()
                elif action == "callback":
                    (fn,) = args
                    fn()
                elif action == "shutdown":
                    self._stopped = True
                    self._destroy_toast()
                    self._root.quit()
                    return
        except queue.Empty:
            pass
        self._root.after(40, self._poll_queue)

    def run_mainloop(self) -> None:
        self._root.after(40, self._poll_queue)
        try:
            self._root.mainloop()
        finally:
            self._stopped = True
            self._destroy_toast()
            try:
                self._root.destroy()
            except Exception:
                pass
