"""Status Toast, First-Run Privacy Setup Dialog, and Manual-Insertion Fallback UI.

Design & safety invariants:
- Floating status toast sets Win32 `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW` and is
  shown via `ShowWindow(hwnd, SW_SHOWNOACTIVATE)` so displaying `Refining...`,
  `Done`, or error indicators NEVER steals keyboard focus from the active app.
- Native Windows 11 DWM rounded corners & dark titlebars are applied consistently
  using centralized design tokens from `prompt_enhancer.theme`.
- All UI commands are marshaled onto the main Tk/CustomTkinter thread via a
  thread-safe `queue.Queue`.
"""

from __future__ import annotations

import ctypes
import logging
from pathlib import Path
import queue
import threading
import tkinter as tk
import webbrowser
from typing import Callable, Optional, Protocol

import customtkinter as ctk
import win32gui

from prompt_enhancer.config import AppConfig
from prompt_enhancer.credentials import PRIVACY_NOTICE_TEXT, CredentialManager
from prompt_enhancer.launcher import set_process_app_user_model_id
from prompt_enhancer.theme import (
    COLORS,
    RADIUS,
    SEMANTIC_STYLES,
    SPACING,
    TYPOGRAPHY,
    apply_dwm_dark_titlebar,
    apply_dwm_rounded_toast,
)

logger = logging.getLogger("prompt_enhancer.ui")

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
SW_SHOWNOACTIVATE = 4

WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
SM_CXICON = 11
SM_CYICON = 12
SM_CXSMICON = 49
SM_CYSMICON = 50

_REFINING_PULSE_COLORS = (
    COLORS.accent,
    "#D4D4D8",
    "#A1A1AA",
    "#71717A",
    "#A1A1AA",
    "#D4D4D8",
)


class StatusPresenter(Protocol):
    """Protocol decoupling pipeline logic from Tkinter/CustomTkinter for clean unit testing."""

    def show_toast(self, message: str, level: str = "info", duration_ms: int = 2400) -> None: ...

    def hide_toast(self) -> None: ...

    def show_fallback_dialog(self, reason: str, refined_text: str) -> None: ...

    def confirm_auto_select(self, app: str, length: int, closing: threading.Event) -> bool: ...

    def request_shutdown(self) -> None: ...


def _apply_no_activate_style(window: tk.Toplevel) -> int:
    """Mark a floating toast window non-activatable so it never steals keyboard focus."""
    try:
        window.update_idletasks()
        user32 = ctypes.windll.user32
        hwnd = user32.GetParent(window.winfo_id()) or window.winfo_id()
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(
            hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        )
        return int(hwnd)
    except Exception:
        return 0


def apply_window_icon(
    window: tk.Misc,
    icon_path: Optional[Path],
    is_root: bool = False,
    *, dialog: bool = False,
) -> None:
    """Apply `.ico` and native Windows 11 dark titlebar to any Tk/CustomTkinter window.

    Defeats CustomTkinter's 200ms delayed default-icon overwrite on CTkToplevel
    and sends Win32 WM_SETICON (ICON_BIG + ICON_SMALL) directly to the top-level HWND.
    """
    apply_dwm_dark_titlebar(window, dialog=dialog)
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
            apply_dwm_dark_titlebar(window, dialog=dialog)
        except Exception:
            pass

    _apply_once()
    # CustomTkinter schedules an internal after(200, ...) that resets CTkToplevel icons.
    try:
        window.after(260, _apply_once)
    except Exception:
        pass


class TkStatusPresenter:
    """Main-thread presenter for floating toasts, onboarding setup, and fallback dialog."""

    def __init__(
        self,
        toast_position: str = "cursor",
        on_copy_fallback: Optional[Callable[[str], None]] = None,
        icon_path: Optional[Path] = None,
    ) -> None:
        set_process_app_user_model_id()
        self.toast_position = toast_position
        self._on_copy_fallback = on_copy_fallback
        self._withdrawn = threading.Event()
        self._fallback_lock = threading.Lock()
        self._pending_fallback = None
        self._fallback_window = None
        self._icon_path = icon_path
        self._ui_thread = threading.get_ident()
        self._pending = threading.Event()
        self._draining = False
        self._queue: "queue.Queue[tuple[str, tuple]]" = queue.Queue()
        try:
            ctk.set_appearance_mode("dark")
            ctk.set_default_color_theme("blue")
            self._root = ctk.CTk()
        except Exception:
            self._root = tk.Tk()
        self._root.withdraw()
        self._root.title("PromptChord")
        apply_window_icon(self._root, self._icon_path, is_root=True)

        self._toast_win: Optional[tk.Toplevel] = None
        self._toast_dot_lbl: Optional[tk.Label] = None
        self._toast_after_id: Optional[str] = None
        self._toast_anim_id: Optional[str] = None
        self._toast_pulse_id: Optional[str] = None
        self._stopped = False
        self._exit_requested = threading.Event()
        self._setup_dialog = None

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

        dialog = ctk.CTkToplevel(self._root)
        dialog.title("PromptChord — Setup & Privacy")
        dialog.geometry("640x590")
        dialog.resizable(True, True)
        dialog.configure(fg_color=COLORS.bg_canvas)
        dialog.attributes("-topmost", True)
        apply_window_icon(dialog, self._icon_path, dialog=True)

        container = ctk.CTkFrame(dialog, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=SPACING.xxl, pady=SPACING.xl)
        btn_row = ctk.CTkFrame(container, fg_color="transparent")
        btn_row.pack(fill="x", side="bottom", pady=(SPACING.xs, 0))

        # Header badge + title
        badge = ctk.CTkLabel(
            container,
            text="PRIVACY & BYOK SETUP",
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=10, weight="bold"),
            fg_color=COLORS.accent_subtle,
            text_color=COLORS.info,
            corner_radius=RADIUS.sm,
            padx=10,
            pady=3,
        )
        badge.pack(anchor="w", pady=(0, SPACING.sm))

        ctk.CTkLabel(
            container,
            text="Welcome to PromptChord",
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=TYPOGRAPHY.size_page_title, weight="bold"),
            text_color=COLORS.text_primary,
        ).pack(anchor="w", pady=(0, SPACING.xs))

        links = ctk.CTkFrame(container, fg_color="transparent")
        links.pack(anchor="w", pady=(0, SPACING.sm))
        for label, url in (
            ("Gemini API terms", "https://ai.google.dev/gemini-api/terms"),
            ("Supported regions", "https://ai.google.dev/gemini-api/docs/available-regions"),
        ):
            ctk.CTkButton(
                links, text=label, command=lambda link=url: webbrowser.open(link),
                fg_color=COLORS.btn_secondary, text_color=COLORS.text_primary,
            ).pack(side="left", padx=(0, SPACING.sm))

        # Privacy card with 1px hairline border
        notice_card = ctk.CTkFrame(
            container,
            fg_color=COLORS.bg_surface,
            border_width=1,
            border_color=COLORS.border_subtle,
            corner_radius=RADIUS.md,
        )
        notice_card.pack(fill="x", pady=(0, SPACING.md))

        notice_box = ctk.CTkTextbox(
            notice_card,
            height=155,
            wrap="word",
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=TYPOGRAPHY.size_label),
            fg_color=COLORS.bg_surface,
            text_color=COLORS.text_secondary,
            border_width=0,
            scrollbar_button_color=COLORS.border_default,
            scrollbar_button_hover_color=COLORS.border_strong,
        )
        notice_box.insert("1.0", PRIVACY_NOTICE_TEXT)
        notice_box.configure(state="disabled")
        notice_box.pack(fill="x", padx=SPACING.md, pady=SPACING.sm)

        consent_var = tk.BooleanVar(value=config.privacy_notice_accepted)
        ctk.CTkCheckBox(
            container,
            text="I consent to the described data sharing with Google Gemini.",
            variable=consent_var,
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=TYPOGRAPHY.size_label, weight="bold"),
            text_color=COLORS.text_primary,
            fg_color=COLORS.accent,
            hover_color=COLORS.accent_hover,
            border_color=COLORS.border_strong,
            checkmark_color=COLORS.accent_text,
        ).pack(anchor="w", pady=(SPACING.xs, SPACING.lg))

        eligible = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            container, variable=eligible,
            text="I’m 18+, using Gemini for work in an eligible region with the required plan.",
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=TYPOGRAPHY.size_label),
            text_color=COLORS.text_primary,
        ).pack(anchor="w", pady=(0, SPACING.sm))

        # Credential section
        key_card = ctk.CTkFrame(
            container,
            fg_color=COLORS.bg_surface,
            border_width=1,
            border_color=COLORS.border_subtle,
            corner_radius=RADIUS.md,
        )
        key_card.pack(fill="x", pady=(0, SPACING.sm))

        key_status_text = (
            "Gemini API Key  •  Saved in Windows Vault (leave blank to keep)"
            if has_key
            else "Gemini API Key  •  Stored in Windows Credential Manager (never .env)"
        )
        ctk.CTkLabel(
            key_card,
            text=key_status_text,
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=TYPOGRAPHY.size_label, weight="bold"),
            text_color=COLORS.success if has_key else COLORS.text_secondary,
        ).pack(anchor="w", padx=SPACING.md, pady=(SPACING.md, SPACING.xs))

        key_var = tk.StringVar()
        ctk.CTkEntry(
            key_card,
            textvariable=key_var,
            show="•",
            height=36,
            placeholder_text="AIza... (paste your Google AI Studio API key)",
            font=ctk.CTkFont(family=TYPOGRAPHY.mono_family, size=TYPOGRAPHY.size_mono),
            fg_color=COLORS.bg_input,
            border_color=COLORS.border_default,
            border_width=1,
            text_color=COLORS.text_primary,
            placeholder_text_color=COLORS.text_disabled,
        ).pack(fill="x", padx=SPACING.md, pady=(0, SPACING.md))

        error_label = ctk.CTkLabel(
            container,
            text="",
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=TYPOGRAPHY.size_label),
            text_color=COLORS.error,
        )
        error_label.pack(anchor="w", pady=(0, SPACING.sm))

        def on_save() -> None:
            if not consent_var.get():
                error_label.configure(
                    text="Please confirm the privacy disclosure before continuing."
                )
                return
            if not eligible.get():
                error_label.configure(text="Confirm age, professional use, region and plan eligibility.")
                return
            entered = key_var.get().strip()
            if entered:
                try:
                    credential_manager.set_api_key(entered)
                except Exception:
                    error_label.configure(text="Could not save key. Check Windows Credential Manager.")
                    return
            elif not credential_manager.has_api_key():
                error_label.configure(
                    text="Please enter your Gemini API key from Google AI Studio."
                )
                return

            if self._withdrawn.is_set():
                dialog.destroy()
                return
            config.privacy_notice_accepted = True
            accepted["ok"] = True
            dialog.destroy()

        def on_cancel() -> None:
            accepted["ok"] = False
            dialog.destroy()

        dialog.protocol("WM_DELETE_WINDOW", on_cancel)

        ctk.CTkButton(
            btn_row,
            text="Accept & Continue",
            command=on_save,
            height=36,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.accent,
            hover_color=COLORS.accent_hover,
            text_color=COLORS.accent_text,
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=TYPOGRAPHY.size_label, weight="bold"),
        ).pack(side="right")

        ctk.CTkButton(
            btn_row,
            text="Cancel",
            command=on_cancel,
            width=96,
            height=36,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.btn_secondary,
            hover_color=COLORS.btn_secondary_hover,
            border_width=1,
            border_color=COLORS.border_default,
            text_color=COLORS.text_secondary,
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=TYPOGRAPHY.size_label),
        ).pack(side="right", padx=(0, SPACING.sm))

        dialog.grab_set()
        self._setup_dialog = dialog
        try:
            self._root.wait_window(dialog)
        finally:
            self._setup_dialog = None
        return accepted["ok"]

    def _enqueue(self, item: tuple[str, tuple]) -> None:
        if not self._stopped:
            self._queue.put(item)
            if threading.get_ident() == self._ui_thread:
                self._root.after_idle(self._drain_queue)
            else:
                self._pending.set()

    def _notify_tk(self) -> None:
        # Keep Tk calls out of hotkey and pipeline threads. A worker holding
        # a pipeline lock must never block waiting for the Tk thread.
        while self._pending.wait():
            self._pending.clear()
            if self._stopped:
                return
            try:
                self._root.event_generate("<<PromptChordPending>>", when="tail")
            except (RuntimeError, tk.TclError):
                # Re-enter the wait loop if Tk was temporarily unavailable.
                # The watchdog drains any missed notification on the UI thread.
                if self._stopped:
                    return

    # Thread-safe external API (safe to call from hotkey/worker threads)
    def show_toast(self, message: str, level: str = "info", duration_ms: int = 2400) -> None:
        self._enqueue(("toast", (message, level, duration_ms)))

    def hide_toast(self) -> None:
        self._enqueue(("hide_toast", ()))

    def show_fallback_dialog(self, reason: str, refined_text: str) -> None:
        with self._fallback_lock:
            if self._withdrawn.is_set() or self._exit_requested.is_set():
                return
            self._pending_fallback = (reason, refined_text)
        self._enqueue(("fallback", ()))

    def withdraw_consent(self) -> None:
        """Called on the Tk thread. A restart is required to opt back in."""
        self._withdrawn.set()
        with self._fallback_lock:
            self._pending_fallback = None
        self._close_fallback()

    def _close_fallback(self) -> None:
        win, self._fallback_window = self._fallback_window, None
        if win is not None and win.winfo_exists():
            win.destroy()

    def _show_pending_fallback(self) -> None:
        with self._fallback_lock:
            pending, self._pending_fallback = self._pending_fallback, None
        if pending and not self._withdrawn.is_set() and not self._exit_requested.is_set():
            self._render_fallback_dialog(*pending)

    def confirm_auto_select(self, app: str, length: int, closing: threading.Event) -> bool:
        """Ask on Tk's thread. Never block the event loop or outlive shutdown."""
        done = threading.Event()
        approved = False

        def ask():
            if done.is_set() or closing.is_set() or self._withdrawn.is_set():
                return
            dialog = tk.Toplevel(self._root, bg="#17171b")
            dialog.title("PromptChord")
            dialog.attributes("-topmost", True)
            dialog.resizable(False, False)
            tk.Label(dialog, text=f"Send the entire field to Gemini?\n{app} · {length:,} characters",
                     font=("Segoe UI", 13, "bold"), bg="#17171b", fg="white",
                     justify="left", wraplength=420).pack(padx=24, pady=(22, 10), anchor="w")
            tk.Label(dialog, text="This may include the whole document. Cancel if it contains\n"
                     "private information or select a smaller passage manually.",
                     font=("Segoe UI", 10), bg="#17171b", fg="#ddd", justify="left").pack(padx=24)

            def finish(allow=False):
                nonlocal approved
                dialog.destroy()
                approved = allow
                done.set()

            def poll():
                if done.is_set() or closing.is_set() or self._withdrawn.is_set():
                    finish()
                else:
                    dialog.after(100, poll)

            dialog.protocol("WM_DELETE_WINDOW", finish)
            dialog.bind("<Escape>", lambda _: finish())
            tk.Button(dialog, text="Send entire field", command=lambda: finish(True)).pack(
                side="right", padx=(8, 24), pady=20)
            cancel = tk.Button(dialog, text="Cancel", command=finish, default="active")
            cancel.pack(side="right")
            cancel.bind("<Return>", lambda _: finish())
            cancel.focus_set()
            poll()

        self.schedule_callback(ask)
        for _ in range(300):
            if closing.is_set() or self._withdrawn.is_set():
                break
            if done.wait(0.1):
                return approved and not closing.is_set() and not self._withdrawn.is_set()
        done.set()
        return False

    def schedule_setup_dialog(
        self,
        config: AppConfig,
        credential_manager: CredentialManager,
        on_saved: Optional[Callable[[], None]] = None,
    ) -> None:
        """Open the privacy/API-key setup dialog safely from a background thread (e.g. tray menu)."""
        self._enqueue(("setup", (config, credential_manager, on_saved)))

    def schedule_callback(self, fn: Callable[[], None]) -> None:
        """Schedule an arbitrary UI callback safely onto the main Tk thread."""
        self._enqueue(("callback", (fn,)))

    def request_shutdown(self) -> None:
        self._exit_requested.set()
        self._enqueue(("shutdown", ()))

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

    def _cancel_toast_timers(self) -> None:
        for attr in ("_toast_after_id", "_toast_anim_id", "_toast_pulse_id"):
            job = getattr(self, attr)
            if job is not None:
                try:
                    self._root.after_cancel(job)
                except Exception:
                    pass
                setattr(self, attr, None)

    def _animate_toast_in(self, win: tk.Toplevel, target_x: int, target_y: int, step: int = 1) -> None:
        if self._toast_win is not win:
            return
        total_steps = 6
        progress = min(1.0, step / total_steps)
        # Ease-out slide (6px -> 0px) and opacity (0.0 -> 1.0)
        offset_y = int(round((1.0 - progress) * 6))
        try:
            win.geometry(f"+{target_x}+{target_y + offset_y}")
            win.attributes("-alpha", progress)
        except Exception:
            return
        if step < total_steps:
            self._toast_anim_id = self._root.after(
                16, lambda: self._animate_toast_in(win, target_x, target_y, step + 1)
            )
        else:
            self._toast_anim_id = None

    def _animate_toast_out(self, win: tk.Toplevel, step: int = 1) -> None:
        if self._toast_win is not win:
            return
        total_steps = 5
        remaining = max(0.0, 1.0 - (step / total_steps))
        try:
            win.attributes("-alpha", remaining)
        except Exception:
            self._destroy_toast()
            return
        if step < total_steps:
            self._toast_anim_id = self._root.after(
                16, lambda: self._animate_toast_out(win, step + 1)
            )
        else:
            self._destroy_toast()

    def _tick_refining_pulse(self, win: tk.Toplevel, idx: int = 0) -> None:
        if self._toast_win is not win or self._toast_dot_lbl is None:
            return
        try:
            color = _REFINING_PULSE_COLORS[idx % len(_REFINING_PULSE_COLORS)]
            self._toast_dot_lbl.configure(fg=color)
            self._toast_pulse_id = self._root.after(
                220, lambda: self._tick_refining_pulse(win, idx + 1)
            )
        except Exception:
            self._toast_pulse_id = None

    def _render_toast(self, message: str, level: str, duration_ms: int) -> None:
        self._destroy_toast()
        bg, border, accent, fg = SEMANTIC_STYLES.get(level, SEMANTIC_STYLES["info"])

        win = tk.Toplevel(self._root)
        win.withdraw()
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-alpha", 0.0)
        except Exception:
            pass
        win.configure(bg=border)

        inner = tk.Frame(win, bg=bg, padx=14, pady=9)
        inner.pack(padx=1, pady=1, fill="both", expand=True)

        # A thin illuminated rim gives borderless Tk popups depth without fading text.
        tk.Frame(win, bg=COLORS.glass_edge, height=1).place(x=3, y=1, relwidth=1, width=-6)
        glyph = "✦" if duration_ms == 0 else "●"
        dot = tk.Label(
            inner,
            text=glyph,
            bg=bg,
            fg=accent,
            font=(TYPOGRAPHY.sans_family, 10, "bold"),
        )
        dot.pack(side="left", padx=(0, 9))

        lbl = tk.Label(
            inner,
            text=message,
            bg=bg,
            fg=fg,
            font=(TYPOGRAPHY.sans_family, TYPOGRAPHY.size_toast, "bold"),
            justify="left",
            wraplength=360,
        )
        lbl.pack(side="left")

        win.update_idletasks()
        w = win.winfo_reqwidth()
        h = win.winfo_reqheight()
        target_x, target_y = self._compute_toast_xy(w, h)
        win.geometry(f"+{target_x}+{target_y + 6}")

        hwnd = _apply_no_activate_style(win)
        apply_dwm_rounded_toast(win, border)

        # Show without activating so the active target window never loses keyboard focus.
        if hwnd:
            try:
                ctypes.windll.user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            except Exception:
                win.deiconify()
        else:
            win.deiconify()

        self._toast_win = win
        self._toast_dot_lbl = dot
        self._animate_toast_in(win, target_x, target_y, step=1)

        if duration_ms == 0:
            self._tick_refining_pulse(win, idx=0)
        elif duration_ms > 0:
            self._toast_after_id = self._root.after(
                duration_ms, lambda w_ref=win: self._animate_toast_out(w_ref, step=1)
            )

    def _destroy_toast(self) -> None:
        self._cancel_toast_timers()
        self._toast_dot_lbl = None
        if self._toast_win is not None:
            try:
                self._toast_win.destroy()
            except Exception:
                pass
            self._toast_win = None

    def _render_fallback_dialog(self, reason: str, refined_text: str) -> None:
        self._close_fallback()
        self._destroy_toast()
        win = ctk.CTkToplevel(self._root)
        self._fallback_window = win
        win.protocol("WM_DELETE_WINDOW", self._close_fallback)
        win.after(600_000, self._close_fallback)
        win.title("Refined Prompt — Manual Insertion")
        win.geometry("660x480")
        win.minsize(520, 380)
        win.configure(fg_color=COLORS.bg_canvas)
        win.attributes("-topmost", True)
        apply_window_icon(win, self._icon_path, dialog=True)

        frame = ctk.CTkFrame(win, fg_color="transparent")
        frame.pack(fill="both", expand=True, padx=SPACING.xl, pady=SPACING.xl)

        # Restrained warning banner
        banner = ctk.CTkFrame(
            frame,
            fg_color=COLORS.warning_bg,
            border_width=1,
            border_color=COLORS.warning_border,
            corner_radius=RADIUS.md,
        )
        banner.pack(fill="x", pady=(0, SPACING.md))

        ctk.CTkLabel(
            banner,
            text="Auto-paste aborted to protect your text",
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=TYPOGRAPHY.size_body, weight="bold"),
            text_color=COLORS.warning,
        ).pack(anchor="w", padx=SPACING.md, pady=(SPACING.sm + 2, 2))

        ctk.CTkLabel(
            banner,
            text=reason,
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=TYPOGRAPHY.size_label),
            text_color=COLORS.text_secondary,
            wraplength=580,
            justify="left",
        ).pack(anchor="w", padx=SPACING.md, pady=(0, SPACING.sm + 2))

        # Elevated prompt output card
        editor_card = ctk.CTkFrame(
            frame,
            fg_color=COLORS.bg_surface,
            border_width=1,
            border_color=COLORS.border_subtle,
            corner_radius=RADIUS.md,
        )
        editor_card.pack(fill="both", expand=True, pady=(0, SPACING.md))

        text_area = ctk.CTkTextbox(
            editor_card,
            wrap="word",
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=TYPOGRAPHY.size_body),
            fg_color=COLORS.bg_surface,
            text_color=COLORS.text_primary,
            border_width=0,
            scrollbar_button_color=COLORS.border_default,
            scrollbar_button_hover_color=COLORS.border_strong,
        )
        text_area.insert("1.0", refined_text)
        text_area.pack(fill="both", expand=True, padx=SPACING.sm, pady=SPACING.sm)

        footer = ctk.CTkFrame(frame, fg_color="transparent")
        footer.pack(fill="x")

        status_lbl = ctk.CTkLabel(
            footer,
            text="Copy manually within 10 minutes.",
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=TYPOGRAPHY.size_caption),
            text_color=COLORS.text_muted,
        )
        status_lbl.pack(side="left")

        copy_btn_ref: dict[str, Optional[ctk.CTkButton]] = {"btn": None}

        def copy_and_confirm() -> None:
            if self._withdrawn.is_set() or self._exit_requested.is_set():
                return
            content = text_area.get("1.0", "end-1c")
            if self._on_copy_fallback is not None:
                self._on_copy_fallback(content)
            else:
                self._root.clipboard_clear()
                self._root.clipboard_append(content)
                self._root.update()
            status_lbl.configure(text="Copied to clipboard!", text_color=COLORS.success)
            if copy_btn_ref["btn"] is not None:
                copy_btn_ref["btn"].configure(text="Copied ✓", fg_color=COLORS.success_bg, text_color=COLORS.success)

        ctk.CTkButton(
            footer,
            text="Close",
            command=self._close_fallback,
            width=88,
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.btn_secondary,
            hover_color=COLORS.btn_secondary_hover,
            border_width=1,
            border_color=COLORS.border_default,
            text_color=COLORS.text_secondary,
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=TYPOGRAPHY.size_label),
        ).pack(side="right", padx=(SPACING.sm, 0))

        copy_btn = ctk.CTkButton(
            footer,
            text="Copy to Clipboard",
            command=copy_and_confirm,
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.accent,
            hover_color=COLORS.accent_hover,
            text_color=COLORS.accent_text,
            font=ctk.CTkFont(family=TYPOGRAPHY.sans_family, size=TYPOGRAPHY.size_label, weight="bold"),
        )
        copy_btn.pack(side="right")
        copy_btn_ref["btn"] = copy_btn

    def _drain_queue(self, _event=None) -> None:
        # Nested Tk loops (for example setup dialogs) must not reorder work.
        if self._exit_requested.is_set() and self._setup_dialog is not None:
            # Release a nested wait_window so the outer drain can finish.
            self._setup_dialog.destroy()
            self._setup_dialog = None
        if self._stopped or self._draining:
            return
        self._draining = True
        try:
            while True:
                action, args = self._queue.get_nowait()
                try:
                    if action == "toast":
                        self._render_toast(*args)
                    elif action == "hide_toast":
                        self._destroy_toast()
                    elif action == "fallback":
                        self._show_pending_fallback()
                    elif action == "setup":
                        if self._withdrawn.is_set():
                            self.show_toast("Restart PromptChord to review consent.", level="info")
                            continue
                        cfg, cred_mgr, on_saved = args
                        if self.show_first_run_setup(cfg, cred_mgr, force_show=True) and on_saved:
                            on_saved()
                    elif action == "callback":
                        (fn,) = args
                        fn()
                    elif action == "shutdown":
                        self.withdraw_consent()
                        self._stopped = True
                        self._destroy_toast()
                        self._root.quit()
                        return
                except Exception:
                    logger.exception("Unhandled error in UI queue action '%s'", action)
        except queue.Empty:
            pass
        finally:
            self._draining = False

    def _check_pending(self) -> None:
        # Low-frequency fallback for Tk builds without cross-thread events.
        if not self._stopped:
            self._drain_queue()
            if not self._stopped:
                self._root.after(1000, self._check_pending)

    def run_mainloop(self) -> None:
        self._root.bind("<<PromptChordPending>>", self._drain_queue, add="+")
        # PromptChord fixes the appearance to dark. Leave DPI tracking alone.
        tracker = getattr(ctk, "AppearanceModeTracker", None)
        interval = getattr(tracker, "update_loop_interval", None)
        if interval is not None:
            tracker.update_loop_interval = 1000
        try:
            notifier = threading.Thread(target=self._notify_tk, daemon=True, name="TkWake")
            # CTk can pump events before entering Tcl's main loop. Drain
            # startup work locally before allowing cross-thread notifications.
            def start_notifications() -> None:
                self._pending.clear()
                self._check_pending()
                if not self._stopped:
                    notifier.start()

            self._root.after(0, start_notifications)
            # The root is permanently withdrawn. CTk's titlebar initialization
            # pumps callbacks before mainloop starts, losing an early quit().
            # Enter Tcl directly and let the visible CTk toplevels style themselves.
            tk.Tk.mainloop(self._root)
        finally:
            if interval is not None:
                tracker.update_loop_interval = interval
            self._stopped = True
            self._pending.set()
            self._destroy_toast()
            self._root.destroy()
