"""Flagship Dark Desktop Dashboard GUI built with CustomTkinter & Design Tokens.

Visual direction: Apple HIG precision + Google Antigravity obsidian developer
aesthetic — layered dark surfaces, 1px hairline borders, restrained accent
lighting, and generous spacing across four panels:
1. Model & Stats: model selector (+ live Refresh Models), creativity/temperature
   slider, thinking level, active shortcut reference, and volatile session stats.
2. Modes & Prompts: edit General/Detailed system prompts and create/edit/delete
   custom prompt modes with optional global hotkeys.
3. Hotkeys & Settings: visual hotkey editor, backend, toast position, and
   timeout/length guardrails with instant live hot-reload.
4. Safety & System: Windows Credential Manager API key controls, opt-in Ctrl+A
   app allowlist editor, and Start Menu / Desktop shortcut management.
"""

from __future__ import annotations

import copy
import re
import threading
import tkinter as tk
import webbrowser
from tkinter import messagebox
from pathlib import Path
from typing import Callable, Dict, List, Optional

import customtkinter as ctk
from PIL import Image, ImageDraw

from prompt_enhancer.config import (
    AppConfig,
    HotkeysConfig,
    ModeDefinition,
    SUPPORTED_HOTKEY_BACKENDS,
    SUPPORTED_TOAST_POSITIONS,
    default_modes,
    save_config,
)
from prompt_enhancer.credentials import CredentialManager, PRIVACY_NOTICE_TEXT
from prompt_enhancer.model_capabilities import compatible_level, thinking_options
from prompt_enhancer.package_context import package_family
from prompt_enhancer.sensitive import contains_credential
from prompt_enhancer.stats import SessionStats
from prompt_enhancer.theme import COLORS, PILL_STYLES, RADIUS, SPACING, TYPOGRAPHY, content_family
from prompt_enhancer.tray import create_main_logo_image
from prompt_enhancer.ui import apply_window_icon

DEFAULT_MODEL_CHOICES = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.6-flash",
    "gemini-3.7-flash",
    "gemini-3.8-flash",
]


def _font(size: int, weight: str = "normal", mono: bool = False) -> ctk.CTkFont:
    family = TYPOGRAPHY.mono_family if mono else TYPOGRAPHY.sans_family
    return ctk.CTkFont(family=family, size=size, weight=weight)


def _content_font(size: int) -> ctk.CTkFont:
    return ctk.CTkFont(family=content_family(), size=size, weight="normal")


def _metric_icon(key: str) -> ctk.CTkImage:
    """Small line marks for the read-only summary, independent of installed fonts."""
    image = Image.new("RGBA", (64, 64))
    draw = ImageDraw.Draw(image)
    ink = COLORS.highlight
    if key == "refinements":
        draw.line([(26, 9), (32, 29), (51, 35), (32, 41), (26, 60),
                   (20, 41), (2, 35), (20, 29), (26, 9)], ink, 5, joint="curve")
        draw.line((49, 3, 49, 21), ink, 5)
        draw.line((40, 12, 58, 12), ink, 5)
    elif key == "latency":
        draw.ellipse((4, 4, 60, 60), outline=ink, width=5)
        draw.line([(32, 15), (32, 32), (44, 40)], ink, 5)
    elif key == "tokens":
        draw.line([(3, 20), (32, 5), (61, 20), (32, 35), (3, 20)], ink, 5)
        for y in (32, 44):
            draw.line([(3, y), (32, y + 15), (61, y)], ink, 5)
    elif key == "cost":
        draw.rounded_rectangle((3, 10, 61, 54), radius=9, outline=ink, width=5)
        draw.line((5, 24, 58, 24), ink, 5)
        draw.line((14, 40, 28, 40), ink, 5)
    return ctk.CTkImage(light_image=image, dark_image=image, size=(16, 16))


def _make_card(parent, *, metric=False) -> ctk.CTkFrame:
    return ctk.CTkFrame(
        parent,
        fg_color=COLORS.bg_metric if metric else COLORS.bg_surface,
        border_width=1,
        border_color=COLORS.glass_edge if metric else COLORS.surface_edge,
        corner_radius=RADIUS.lg,
    )


def _make_divider(parent) -> ctk.CTkFrame:
    return ctk.CTkFrame(parent, height=1, fg_color=COLORS.surface_edge, corner_radius=0)


def _key_names(binding: str) -> tuple[str, ...]:
    """Display only. Keep ambiguous combinations intact rather than dropping keys."""
    parts = [part.strip() for part in binding.split("+")]
    if not all(parts):
        return (binding.strip() or "—",)
    return tuple(part.upper() if len(part) == 1 else part.title() for part in parts)


class ShortcutReference(ctk.CTkFrame):
    """Read-only summary. Wrap whole actions together with their keys."""

    ACTIONS = (("general_mode", "General"), ("coding_mode", "Detailed"),
               ("undo", "Undo"), ("pause_toggle", "Pause"))

    def __init__(self, parent):
        super().__init__(parent, fg_color="transparent", height=24)
        self.groups = {}
        self.keycaps = {}
        self._columns = 0
        for field, title in self.ACTIONS:
            group = ctk.CTkFrame(self, fg_color="transparent", height=24)
            self.groups[field] = group
            ctk.CTkLabel(group, text=title, height=22, font=_content_font(TYPOGRAPHY.size_label),
                         text_color=COLORS.text_secondary).pack(side="left", padx=(0, SPACING.xs))
            tk.Misc.bind(group, "<Configure>", self._layout, add="+")
        tk.Misc.bind(self, "<Configure>", self._layout, add="+")
        self._layout()

    def sync(self, hotkeys: HotkeysConfig) -> None:
        for field, group in self.groups.items():
            names = _key_names(getattr(hotkeys, field))
            labels = self.keycaps.get(field, [])
            if tuple(label.cget("text") for label in labels) == names:
                continue
            for label in labels:
                label.master.destroy()
            self.keycaps[field] = []
            for name in names:
                cap = ctk.CTkFrame(group, fg_color=COLORS.bg_keycap, border_width=1,
                                  border_color=COLORS.keycap_edge, corner_radius=RADIUS.xs)
                cap.pack(side="left", padx=(3, 0))
                label = ctk.CTkLabel(cap, text=name, width=12, height=18,
                                     font=_font(TYPOGRAPHY.size_caption, mono=True),
                                     text_color=COLORS.text_primary)
                label.pack(padx=4, pady=2)
                self.keycaps[field].append(label)
        self.after_idle(self._layout)

    def _layout(self, event=None):
        # Measure rendered pixels so DPI and variable-length key names are included.
        gap = round(self._apply_widget_scaling(SPACING.sm))
        widths = [group.winfo_reqwidth() for group in self.groups.values()]
        available = self.winfo_width()
        columns = 1
        for count in (4, 2):
            if sum(max(widths[i::count]) + gap for i in range(count)) <= available:
                columns = count
                break
        if columns == self._columns:
            return
        self._columns = columns
        for i, group in enumerate(self.groups.values()):
            self.grid_columnconfigure(i, weight=int(i < columns))
            group.grid(row=i // columns, column=i % columns, padx=SPACING.xs,
                       pady=(SPACING.sm if i >= columns else 0, 0))


class ContextHelp(ctk.CTkFrame):
    """A keyboard-focusable disclosure within the current scrollable card."""

    def __init__(self, parent, page, title: str, explanation: str, *, section=False):
        super().__init__(parent, fg_color="transparent")
        self._page = page
        self._title = title
        self._title_size = TYPOGRAPHY.size_section if section else TYPOGRAPHY.size_label
        self.expanded = False
        self.header = ctk.CTkFrame(self, fg_color="transparent")
        self.header.pack(fill="x")
        # Native button semantics and a visible focus ring for keyboard navigation.
        self.trigger = tk.Button(
            self.header, text=f"{title}  ⓘ", command=self.toggle, takefocus=True,
            relief="flat", borderwidth=0, highlightthickness=2, padx=2, pady=2,
            font=self._scaled_font(self._title_size), cursor="hand2",
            bg=COLORS.bg_surface, activebackground=COLORS.bg_surface,
            fg=COLORS.text_primary if section else COLORS.text_secondary,
            activeforeground=COLORS.highlight, highlightbackground=COLORS.bg_surface,
            highlightcolor=COLORS.highlight,
        )
        self._normal_color = self.trigger.cget("fg")
        self.trigger.pack(side="left")
        self.detail = tk.Label(
            self, text=explanation, font=self._scaled_font(TYPOGRAPHY.size_label), anchor="w",
            justify="left", bg=COLORS.bg_surface, fg=COLORS.text_secondary,
            wraplength=380, padx=4, pady=5,
        )
        tk.Misc.bind(self, "<Configure>", self._wrap, add="+")
        self.trigger.bind("<FocusIn>", self._reveal)
        self.trigger.bind("<ButtonPress-1>", lambda _: self.trigger.focus_set())
        for key in ("<Return>", "<KP_Enter>", "<space>"):
            self.trigger.bind(key, self.toggle)
        self.trigger.bind("<Escape>", self.close)

    def _scaled_font(self, size):
        # Negative Tk sizes use pixels, matching the surrounding CTk labels.
        return content_family(), -round(self._apply_widget_scaling(size))

    def _set_scaling(self, *args, **kwargs):
        super()._set_scaling(*args, **kwargs)
        self.trigger.configure(font=self._scaled_font(self._title_size))
        self.detail.configure(font=self._scaled_font(TYPOGRAPHY.size_label))

    def _wrap(self, event):
        if event.width > 16:
            self.detail.configure(wraplength=event.width - 12)

    def _reveal(self, event=None):
        # CTkScrollableFrame hosts its content frame in a Tk canvas.
        canvas = self._page.master
        if not self.winfo_ismapped() or not isinstance(canvas, tk.Canvas):
            return
        top = self.winfo_rooty() - canvas.winfo_rooty()
        overflow = top + self.winfo_height() - canvas.winfo_height()
        delta = top if top < 0 else max(0, overflow)
        if delta:
            canvas.yview_moveto((canvas.canvasy(0) + delta) / max(1, self._page.winfo_height()))

    def toggle(self, event=None):
        if self.expanded:
            return self.close()
        self.expanded = True
        self.trigger.configure(text=f"{self._title}  −", fg=COLORS.highlight)
        self.detail.pack(fill="x")
        self.update_idletasks()
        self._reveal()
        return "break"

    def close(self, event=None):
        if self.expanded:
            self.detail.pack_forget()
            self.trigger.configure(text=f"{self._title}  ⓘ", fg=self._normal_color)
            self.expanded = False
            return "break"


class DashboardWindow:
    """Main-thread CustomTkinter dashboard window (minimizes cleanly to System Tray)."""

    def __init__(
        self,
        root: tk.Tk,
        config: AppConfig,
        config_path: Path,
        credential_manager: CredentialManager,
        session_stats: SessionStats,
        get_pipeline_state: Callable[[], str],
        on_apply_config: Callable[[AppConfig], None],
        on_toggle_pause: Callable[[], None],
        on_list_models: Callable[[], List[str]],
        on_open_config_file: Callable[[], None],
        on_install_shortcuts: Callable[[bool], str],
        on_uninstall_shortcuts: Callable[[bool], str],
        is_start_menu_installed: Callable[[], bool],
        is_desktop_installed: Callable[[], bool],
        on_quit: Callable[[], None],
        icon_path: Optional[Path] = None,
        on_withdraw: Optional[Callable[[], None]] = None,
    ) -> None:
        self._root = root
        self.config = config
        self.config_path = config_path
        self.credential_manager = credential_manager
        self.session_stats = session_stats
        self._get_pipeline_state = get_pipeline_state
        self._on_apply_config = on_apply_config
        self._on_withdraw = on_withdraw
        self._on_toggle_pause = on_toggle_pause
        self._on_list_models = on_list_models
        self._on_open_config_file = on_open_config_file
        self._on_install_shortcuts = on_install_shortcuts
        self._on_uninstall_shortcuts = on_uninstall_shortcuts
        self._is_start_menu_installed = is_start_menu_installed
        self._is_desktop_installed = is_desktop_installed
        self._on_quit = on_quit
        self._icon_path = icon_path

        self._win: Optional[ctk.CTkToplevel] = None
        self._brand_image: Optional[ctk.CTkImage] = None
        self._help: Dict[str, ContextHelp] = {}
        self._active_tab = "model"
        self._nav_buttons: Dict[str, ctk.CTkButton] = {}
        self._pages: Dict[str, ctk.CTkScrollableFrame] = {}
        self._selected_mode_id = "general"
        self._refresh_job: Optional[str] = None

        # Dynamic widget references populated on build
        self._status_pill_frame: Optional[ctk.CTkFrame] = None
        self._status_pill_lbl: Optional[ctk.CTkLabel] = None
        self._topbar_crumb_lbl: Optional[ctk.CTkLabel] = None
        self._topbar_model_lbl: Optional[ctk.CTkLabel] = None
        self._pause_btn: Optional[ctk.CTkButton] = None
        self._feedback_lbl: Optional[ctk.CTkLabel] = None
        self._stat_labels: Dict[str, ctk.CTkLabel] = {}
        self._shortcuts: Optional[ShortcutReference] = None

        # Model tab vars
        self._model_var = tk.StringVar(value=config.model)
        self._thinking_var = tk.StringVar(value=config.thinking_level)
        self._temp_var = tk.DoubleVar(value=config.temperature)
        self._temp_value_lbl: Optional[ctk.CTkLabel] = None
        self._model_combo: Optional[ctk.CTkComboBox] = None

        # Modes tab vars
        self._mode_selector: Optional[ctk.CTkOptionMenu] = None
        self._mode_label_var = tk.StringVar()
        self._mode_hotkey_var = tk.StringVar()
        self._mode_prompt_box: Optional[ctk.CTkTextbox] = None
        self._delete_mode_btn: Optional[ctk.CTkButton] = None
        self._new_mode_id_var = tk.StringVar()

        # Hotkeys & settings vars
        self._hk_vars: Dict[str, tk.StringVar] = {}
        self._backend_var = tk.StringVar(value=config.hotkey_backend)
        self._toast_pos_var = tk.StringVar(value=config.toast_position)
        self._timeout_var = tk.StringVar(value=str(config.request_timeout_seconds))
        self._max_in_var = tk.StringVar(value=str(config.max_input_length))
        self._max_out_var = tk.StringVar(value=str(config.max_output_length))

        # Safety & system vars
        self._auto_select_var = tk.BooleanVar(value=config.auto_select_enabled)
        self._allowlist_entry_var = tk.StringVar()
        self._allowlist_frame: Optional[ctk.CTkFrame] = None
        self._key_status_lbl: Optional[ctk.CTkLabel] = None
        self._new_key_var = tk.StringVar()
        self._shortcut_status_lbl: Optional[ctk.CTkLabel] = None

    def show(self) -> None:
        """Show (or create and bring to front) the Dashboard window."""
        if self._win is None or not self._win.winfo_exists():
            self._build_window()
        assert self._win is not None
        self._sync_from_config()
        self._win.deiconify()
        # _build_window sets the icon once. Withdraw/deiconify retains the native icons.
        self._win.lift()
        self._win.focus_force()
        # Sync already refreshed the metrics. Repeated activations share one timer.
        if self._refresh_job is None:
            self._refresh_job = self._root.after(1000, self._schedule_refresh)

    def hide(self) -> None:
        for item in self._help.values():
            item.close()
        if self._refresh_job is not None:
            try:
                self._root.after_cancel(self._refresh_job)
            except Exception:
                pass
            self._refresh_job = None
        if self._win is not None and self._win.winfo_exists():
            self._win.withdraw()

    def destroy(self) -> None:
        self.hide()
        if self._win is not None and self._win.winfo_exists():
            try:
                self._win.destroy()
            except Exception:
                pass
        self._win = None
        self._help.clear()

    def _set_feedback(self, message: str, color: str = COLORS.info) -> None:
        if self._feedback_lbl is not None and self._feedback_lbl.winfo_exists():
            self._feedback_lbl.configure(text=message, text_color=color)

    def _build_window(self) -> None:
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        win = ctk.CTkToplevel(self._root)
        win.title("PromptChord")
        win.geometry("980x668")
        win.minsize(880, 580)
        win.configure(fg_color=COLORS.bg_canvas)
        apply_window_icon(win, self._icon_path)
        win.protocol("WM_DELETE_WINDOW", self.hide)
        self._win = win

        win.grid_columnconfigure(2, weight=1)
        win.grid_rowconfigure(0, weight=1)

        # Left Sidebar
        sidebar = ctk.CTkFrame(win, width=236, corner_radius=0, fg_color=COLORS.bg_sidebar)
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)

        # Crisp 1px vertical separator between sidebar and main workspace
        ctk.CTkFrame(win, width=1, corner_radius=0, fg_color=COLORS.surface_edge).grid(
            row=0, column=1, sticky="ns"
        )

        # Brand Header
        brand_row = ctk.CTkFrame(sidebar, fg_color="transparent")
        brand_row.pack(fill="x", padx=SPACING.lg, pady=(SPACING.xl, SPACING.md))

        try:
            pil_logo = create_main_logo_image(size=64)
            self._brand_image = ctk.CTkImage(light_image=pil_logo, dark_image=pil_logo, size=(28, 28))
            ctk.CTkLabel(brand_row, text="", image=self._brand_image).pack(
                side="left", padx=(0, SPACING.sm + 2)
            )
        except Exception:
            pass

        title_col = ctk.CTkFrame(brand_row, fg_color="transparent")
        title_col.pack(side="left", fill="x")
        ctk.CTkLabel(
            title_col,
            text="PromptChord",
            font=_font(15, "bold"),
            text_color=COLORS.text_primary,
        ).pack(anchor="w")
        ctk.CTkLabel(
            title_col,
            text="Better prompts. One shortcut.",
            font=_font(TYPOGRAPHY.size_caption),
            text_color=COLORS.text_muted,
        ).pack(anchor="w")

        # Status Pill moved to Antigravity-style Top Bar; add subtle divider under Brand Header
        _make_divider(sidebar).pack(fill="x", padx=SPACING.lg, pady=(0, SPACING.md))

        ctk.CTkLabel(
            sidebar,
            text="WORKSPACE",
            font=_font(10, "bold"),
            text_color=COLORS.text_muted,
        ).pack(anchor="w", padx=SPACING.lg, pady=(SPACING.xs, SPACING.xs))

        nav_items = [
            ("model", "◈   Model & Stats"),
            ("modes", "≡   Modes & Prompts"),
            ("hotkeys", "↔   Hotkeys & Settings"),
            ("safety", "◎   Safety & System"),
        ]
        self._nav_buttons = {}
        for tab_id, label in nav_items:
            btn = ctk.CTkButton(
                sidebar,
                text=label,
                anchor="w",
                height=38,
                corner_radius=RADIUS.sm + 2,
                border_width=0,
                border_color=COLORS.bg_sidebar,
                fg_color="transparent",
                hover_color=COLORS.bg_surface_raised,
                text_color=COLORS.text_secondary,
                font=_font(TYPOGRAPHY.size_body),
                command=lambda t=tab_id: self._select_tab(t),
            )
            btn.pack(fill="x", padx=SPACING.md, pady=2)
            self._nav_buttons[tab_id] = btn

        # Bottom Controls
        bottom = ctk.CTkFrame(sidebar, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=SPACING.md, pady=SPACING.lg)

        _make_divider(bottom).pack(fill="x", pady=(0, SPACING.md))

        self._pause_btn = ctk.CTkButton(
            bottom,
            text="Pause Hotkeys",
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.btn_secondary,
            hover_color=COLORS.btn_secondary_hover,
            border_width=1,
            border_color=COLORS.border_default,
            text_color=COLORS.text_primary,
            font=_font(TYPOGRAPHY.size_label, "bold"),
            command=self._handle_pause_click,
        )
        self._pause_btn.pack(fill="x", pady=(0, SPACING.sm))

        ctk.CTkButton(
            bottom,
            text="Minimize to Tray",
            height=32,
            corner_radius=RADIUS.sm,
            fg_color="transparent",
            hover_color=COLORS.bg_surface_raised,
            border_width=1,
            border_color=COLORS.border_subtle,
            text_color=COLORS.text_secondary,
            font=_font(TYPOGRAPHY.size_label),
            command=self.hide,
        ).pack(fill="x", pady=(0, SPACING.sm))

        ctk.CTkButton(
            bottom,
            text="Quit App",
            height=32,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.btn_danger_bg,
            hover_color=COLORS.btn_danger_hover,
            border_width=1,
            border_color=COLORS.btn_danger_border,
            text_color=COLORS.btn_danger_text,
            font=_font(TYPOGRAPHY.size_label, "bold"),
            command=self._on_quit,
        ).pack(fill="x")

        # Right Pane: Antigravity-style Top Bar + Pitch-Black Workspace Canvas
        right_pane = ctk.CTkFrame(win, fg_color=COLORS.bg_canvas, corner_radius=0)
        right_pane.grid(row=0, column=2, sticky="nsew")
        right_pane.grid_rowconfigure(2, weight=1)
        right_pane.grid_columnconfigure(0, weight=1)

        topbar = ctk.CTkFrame(right_pane, height=48, corner_radius=0, fg_color=COLORS.bg_topbar)
        topbar.grid(row=0, column=0, sticky="ew")
        topbar.grid_propagate(False)

        self._topbar_crumb_lbl = ctk.CTkLabel(
            topbar,
            text="Workspace  /  Model & Stats",
            font=_content_font(TYPOGRAPHY.size_label),
            text_color=COLORS.highlight,
        )
        self._topbar_crumb_lbl.pack(side="left", padx=SPACING.xl)

        # Right-aligned live status pill + active model chip inside Top Bar
        pill_bg, pill_border, pill_fg = PILL_STYLES["active"]
        self._status_pill_frame = ctk.CTkFrame(
            topbar,
            fg_color=pill_bg,
            border_width=1,
            border_color=pill_border,
            corner_radius=RADIUS.pill,
        )
        self._status_pill_frame.pack(side="right", padx=(SPACING.sm, SPACING.xl), pady=10)
        self._status_pill_lbl = ctk.CTkLabel(
            self._status_pill_frame,
            text="●  Active",
            font=_content_font(TYPOGRAPHY.size_caption),
            text_color=pill_fg,
            padx=10,
            pady=2,
        )
        self._status_pill_lbl.pack()

        model_chip = ctk.CTkFrame(
            topbar,
            fg_color=COLORS.bg_surface,
            border_width=1,
            border_color=COLORS.border_subtle,
            corner_radius=RADIUS.pill,
        )
        model_chip.pack(side="right", pady=10)
        self._topbar_model_lbl = ctk.CTkLabel(
            model_chip,
            text=self.config.model,
            font=_font(TYPOGRAPHY.size_caption, mono=True),
            text_color=COLORS.text_muted,
            padx=10,
            pady=2,
        )
        self._topbar_model_lbl.pack()

        _make_divider(right_pane).grid(row=1, column=0, sticky="ew")

        main_area = ctk.CTkFrame(right_pane, fg_color=COLORS.bg_canvas, corner_radius=0)
        main_area.grid(row=2, column=0, sticky="nsew", padx=SPACING.xxl, pady=SPACING.xl)
        main_area.grid_rowconfigure(0, weight=1)
        main_area.grid_columnconfigure(0, weight=1)

        # Build secondary pages on first visit. Keep each page and its edits until
        # this native window is destroyed.
        self._main_area = main_area
        self._pages = {"model": self._build_model_page(main_area)}

        # Subtle bottom status strip
        status_bar = ctk.CTkFrame(
            main_area,
            fg_color=COLORS.bg_surface,
            border_width=1,
            border_color=COLORS.border_subtle,
            corner_radius=RADIUS.sm + 2,
            height=34,
        )
        status_bar.grid(row=1, column=0, sticky="ew", pady=(SPACING.md, 0))
        status_bar.grid_propagate(False)

        self._feedback_lbl = ctk.CTkLabel(
            status_bar,
            text="Ready",
            font=_content_font(TYPOGRAPHY.size_caption),
            text_color=COLORS.text_muted,
            anchor="w",
        )
        self._feedback_lbl.pack(fill="both", expand=True, padx=SPACING.md)

        self._select_tab(self._active_tab)

    def _select_tab(self, tab_id: str) -> None:
        for item in self._help.values():
            item.close()
        if tab_id not in self._pages:
            build = {
                "modes": self._build_modes_page,
                "hotkeys": self._build_hotkeys_page,
                "safety": self._build_safety_page,
            }[tab_id]
            self._pages[tab_id] = build(self._main_area)
            if tab_id == "modes":
                self._refresh_mode_selector()
        if tab_id == "safety":
            self._refresh_allowlist_ui()
            self._refresh_security_labels()
        self._active_tab = tab_id
        for key, frame in self._pages.items():
            if key == tab_id:
                frame.grid(row=0, column=0, sticky="nsew")
            else:
                frame.grid_forget()
        tab_titles = {
            "model": "Workspace  /  Model & Stats",
            "modes": "Workspace  /  Modes & Prompts",
            "hotkeys": "Workspace  /  Hotkeys & Settings",
            "safety": "Workspace  /  Safety & System",
        }
        if self._topbar_crumb_lbl is not None and self._topbar_crumb_lbl.winfo_exists():
            self._topbar_crumb_lbl.configure(text=tab_titles.get(tab_id, "Workspace"))
        for key, btn in self._nav_buttons.items():
            if key == tab_id:
                btn.configure(
                    fg_color=COLORS.accent_subtle,
                    border_width=1,
                    border_color=COLORS.accent_border,
                    text_color=COLORS.text_primary,
                    font=_font(TYPOGRAPHY.size_body, "bold"),
                )
            else:
                btn.configure(
                    fg_color="transparent",
                    border_width=0,
                    border_color=COLORS.bg_sidebar,
                    text_color=COLORS.text_secondary,
                    font=_font(TYPOGRAPHY.size_body),
                )

    def _add_page_header(self, page, title: str) -> None:
        ctk.CTkLabel(
            page,
            text=title,
            font=_content_font(TYPOGRAPHY.size_page_title),
            text_color=COLORS.text_primary,
        ).pack(anchor="w", pady=(0, SPACING.lg))

    # ------------------------------------------------------------------
    # Tab 1: Model, Creativity & Live Session Stats
    # ------------------------------------------------------------------
    def _build_model_page(self, parent) -> ctk.CTkScrollableFrame:
        page = ctk.CTkScrollableFrame(
            parent,
            fg_color="transparent",
            scrollbar_button_color=COLORS.border_default,
            scrollbar_button_hover_color=COLORS.border_strong,
        )
        self._add_page_header(page, "Model & session stats")

        # 4 Session Stat Cards
        stats_row = ctk.CTkFrame(page, fg_color="transparent")
        stats_row.pack(fill="x", pady=(0, SPACING.lg))
        for idx in range(4):
            stats_row.grid_columnconfigure(idx, weight=1, uniform="metric")

        cards = [
            ("refinements", "REFINEMENTS", "0"),
            ("latency", "AVG LATENCY", "0 ms"),
            ("tokens", "SESSION TOKENS", "0"),
            ("cost", "EST. COST", "$0.0000"),
        ]
        self._stat_labels = {}
        for idx, (key, title, init_val) in enumerate(cards):
            card = _make_card(stats_row, metric=True)
            card.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else SPACING.sm + 2, 0))
            ctk.CTkLabel(
                card,
                text=title,
                image=_metric_icon(key),
                compound="left",
                padx=5,
                font=_content_font(10),
                text_color=COLORS.text_secondary,
            ).pack(anchor="w", padx=SPACING.md + 2, pady=(SPACING.md, 2))
            val_lbl = ctk.CTkLabel(
                card,
                text=init_val,
                font=_content_font(TYPOGRAPHY.size_metric),
                text_color=COLORS.text_primary,
            )
            val_lbl.pack(anchor="w", padx=SPACING.md + 2, pady=(0, SPACING.md))
            self._stat_labels[key] = val_lbl

        # Active Shortcut Quick Strip
        shortcut_bar = _make_card(page)
        shortcut_bar.pack(fill="x", pady=(0, SPACING.lg))
        self._shortcuts = ShortcutReference(shortcut_bar)
        self._shortcuts.pack(fill="x", padx=SPACING.sm, pady=SPACING.sm + 2)

        # Model & Creativity Settings Card
        cfg_card = _make_card(page)
        cfg_card.pack(fill="x", pady=(0, SPACING.md))

        ctk.CTkLabel(
            cfg_card,
            text="Gemini model",
            font=_content_font(TYPOGRAPHY.size_label),
            text_color=COLORS.text_secondary,
        ).pack(anchor="w", padx=SPACING.lg, pady=(SPACING.lg, SPACING.xs))

        model_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        model_row.pack(fill="x", padx=SPACING.lg, pady=(0, SPACING.md))

        choices = list(dict.fromkeys([self.config.model, *DEFAULT_MODEL_CHOICES]))
        self._model_combo = ctk.CTkComboBox(
            model_row,
            variable=self._model_var,
            command=self._update_thinking_options,
            values=choices,
            width=330,
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.bg_input,
            border_color=COLORS.border_default,
            border_width=1,
            button_color=COLORS.bg_surface_raised,
            button_hover_color=COLORS.bg_surface_hover,
            dropdown_fg_color=COLORS.bg_surface_raised,
            dropdown_hover_color=COLORS.bg_surface_hover,
            text_color=COLORS.text_primary,
            font=_font(TYPOGRAPHY.size_mono, mono=True),
        )
        self._model_combo.pack(side="left", padx=(0, SPACING.sm + 2))
        # For manually typed IDs, wait until editing ends before repairing the level.
        self._model_combo.bind("<FocusOut>", self._update_thinking_options)
        self._model_combo.bind("<Return>", self._update_thinking_options)

        ctk.CTkButton(
            model_row,
            text="Refresh Models",
            width=132,
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.btn_secondary,
            hover_color=COLORS.btn_secondary_hover,
            border_width=1,
            border_color=COLORS.border_default,
            text_color=COLORS.text_primary,
            font=_font(TYPOGRAPHY.size_label),
            command=self._handle_refresh_models,
        ).pack(side="left")

        self._help["thinking"] = ContextHelp(
            cfg_card, page, "Thinking level",
            "Higher levels can take longer and use more tokens. Choose default to let "
            "Gemini decide. Available levels depend on the model.",
        )
        self._help["thinking"].pack(fill="x", padx=SPACING.lg, pady=SPACING.xs)

        self._thinking_menu = ctk.CTkOptionMenu(
            cfg_card,
            variable=self._thinking_var,
            values=list(thinking_options(self.config.model)),
            width=220,
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.bg_input,
            button_color=COLORS.bg_surface_raised,
            button_hover_color=COLORS.bg_surface_hover,
            dropdown_fg_color=COLORS.bg_surface_raised,
            dropdown_hover_color=COLORS.bg_surface_hover,
            text_color=COLORS.text_primary,
            font=_content_font(TYPOGRAPHY.size_label),
        )
        self._thinking_menu.pack(anchor="w", padx=SPACING.lg, pady=(0, SPACING.md))

        self._help["temperature"] = ContextHelp(
            cfg_card, page, "Temperature",
            "Lower values give more consistent rewrites. Higher values allow more variation "
            "in phrasing. The default is 0.30.",
        )
        self._help["temperature"].pack(fill="x", padx=SPACING.lg, pady=SPACING.xs)
        temp_header = self._help["temperature"].header
        self._temp_value_lbl = ctk.CTkLabel(
            temp_header,
            text=f"{self.config.temperature:.2f}",
            font=_content_font(TYPOGRAPHY.size_body),
            text_color=COLORS.info,
        )
        self._temp_value_lbl.pack(side="right")

        ctk.CTkSlider(
            cfg_card,
            from_=0.0,
            to=1.5,
            number_of_steps=30,
            variable=self._temp_var,
            progress_color=COLORS.accent,
            button_color=COLORS.text_primary,
            button_hover_color=COLORS.info,
            fg_color=COLORS.bg_input,
            command=self._on_temp_slide,
        ).pack(fill="x", padx=SPACING.lg, pady=(0, SPACING.lg))

        btn_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        btn_row.pack(fill="x", padx=SPACING.lg, pady=(0, SPACING.lg))
        ctk.CTkButton(
            btn_row,
            text="Save & Apply",
            height=36,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.accent,
            hover_color=COLORS.accent_hover,
            text_color=COLORS.accent_text,
            font=_font(TYPOGRAPHY.size_label, "bold"),
            command=self._save_model_settings,
        ).pack(side="left")

        ctk.CTkButton(
            btn_row,
            text="Reset Session Stats",
            height=36,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.btn_secondary,
            hover_color=COLORS.btn_secondary_hover,
            border_width=1,
            border_color=COLORS.border_default,
            text_color=COLORS.text_secondary,
            font=_font(TYPOGRAPHY.size_label),
            command=self._reset_stats,
        ).pack(side="right")

        return page

    # ------------------------------------------------------------------
    # Tab 2: Custom Modes & System Prompt Editor
    # ------------------------------------------------------------------
    def _build_modes_page(self, parent) -> ctk.CTkScrollableFrame:
        page = ctk.CTkScrollableFrame(
            parent,
            fg_color="transparent",
            scrollbar_button_color=COLORS.border_default,
            scrollbar_button_hover_color=COLORS.border_strong,
        )
        self._add_page_header(page, "Modes & prompts")

        top_card = _make_card(page)
        top_card.pack(fill="x", pady=(0, SPACING.md))

        select_row = ctk.CTkFrame(top_card, fg_color="transparent")
        select_row.pack(fill="x", padx=SPACING.lg, pady=(SPACING.md + 2, SPACING.sm))
        ctk.CTkLabel(
            select_row,
            text="Active mode",
            font=_content_font(TYPOGRAPHY.size_label),
            text_color=COLORS.text_secondary,
        ).pack(side="left", padx=(0, SPACING.md))

        self._mode_selector = ctk.CTkOptionMenu(
            select_row,
            values=[""],
            width=210,
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.bg_input,
            button_color=COLORS.bg_surface_raised,
            button_hover_color=COLORS.bg_surface_hover,
            dropdown_fg_color=COLORS.bg_surface_raised,
            dropdown_hover_color=COLORS.bg_surface_hover,
            text_color=COLORS.text_primary,
            font=_font(TYPOGRAPHY.size_label),
        )
        self._mode_selector.pack(side="left", padx=(0, SPACING.md))

        self._delete_mode_btn = ctk.CTkButton(
            select_row,
            text="Delete Mode",
            width=116,
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.btn_danger_bg,
            hover_color=COLORS.btn_danger_hover,
            border_width=1,
            border_color=COLORS.btn_danger_border,
            text_color=COLORS.btn_danger_text,
            font=_font(TYPOGRAPHY.size_label, "bold"),
            command=self._delete_selected_mode,
        )
        self._delete_mode_btn.pack(side="right")

        _make_divider(top_card).pack(fill="x", padx=SPACING.lg, pady=SPACING.sm)

        add_row = ctk.CTkFrame(top_card, fg_color="transparent")
        add_row.pack(fill="x", padx=SPACING.lg, pady=(SPACING.xs, SPACING.md + 2))
        ctk.CTkEntry(
            add_row,
            textvariable=self._new_mode_id_var,
            placeholder_text="Mode ID (e.g. email)",
            height=34,
            width=320,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.bg_input,
            border_color=COLORS.border_default,
            border_width=1,
            text_color=COLORS.text_primary,
            placeholder_text_color=COLORS.text_disabled,
            font=_font(TYPOGRAPHY.size_label),
        ).pack(side="left", padx=(0, SPACING.sm + 2))
        ctk.CTkButton(
            add_row,
            text="+ Create Mode",
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.btn_secondary,
            hover_color=COLORS.btn_secondary_hover,
            border_width=1,
            border_color=COLORS.accent_border,
            text_color=COLORS.info,
            font=_font(TYPOGRAPHY.size_label, "bold"),
            command=self._create_custom_mode,
        ).pack(side="left")

        # Editor card
        edit_card = _make_card(page)
        edit_card.pack(fill="both", expand=True)

        meta_row = ctk.CTkFrame(edit_card, fg_color="transparent")
        meta_row.pack(fill="x", padx=SPACING.lg, pady=(SPACING.lg, SPACING.md))
        meta_row.grid_columnconfigure(0, weight=1)
        meta_row.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            meta_row,
            text="Display name",
            font=_content_font(TYPOGRAPHY.size_label),
            text_color=COLORS.text_secondary,
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            meta_row,
            text="Hotkey (optional, e.g. ctrl+alt+e)",
            font=_content_font(TYPOGRAPHY.size_label),
            text_color=COLORS.text_secondary,
        ).grid(row=0, column=1, sticky="w", padx=(SPACING.md, 0))

        ctk.CTkEntry(
            meta_row,
            textvariable=self._mode_label_var,
            font=_content_font(TYPOGRAPHY.size_label),
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.bg_input,
            border_color=COLORS.border_default,
            border_width=1,
            text_color=COLORS.text_primary,
        ).grid(row=1, column=0, sticky="ew", pady=(SPACING.xs, 0))

        ctk.CTkEntry(
            meta_row,
            textvariable=self._mode_hotkey_var,
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.bg_input,
            border_color=COLORS.border_default,
            border_width=1,
            text_color=COLORS.text_primary,
            font=_font(TYPOGRAPHY.size_mono, mono=True),
        ).grid(row=1, column=1, sticky="ew", padx=(SPACING.md, 0), pady=(SPACING.xs, 0))

        self._help["prompt"] = ContextHelp(
            edit_card, page, "System prompt",
            "These instructions guide how Gemini rewrites the selection. The app wraps your draft in "
            "<rough_draft> tags automatically.",
        )
        self._help["prompt"].pack(fill="x", padx=SPACING.lg, pady=(0, SPACING.xs))

        self._mode_prompt_box = ctk.CTkTextbox(
            edit_card,
            height=210,
            corner_radius=RADIUS.sm + 2,
            font=_font(TYPOGRAPHY.size_mono, mono=True),
            fg_color=COLORS.bg_input,
            border_width=1,
            border_color=COLORS.border_default,
            text_color=COLORS.text_primary,
            scrollbar_button_color=COLORS.border_default,
            scrollbar_button_hover_color=COLORS.border_strong,
        )
        self._mode_prompt_box.pack(fill="both", expand=True, padx=SPACING.lg, pady=(0, SPACING.md))

        actions = ctk.CTkFrame(edit_card, fg_color="transparent")
        actions.pack(fill="x", padx=SPACING.lg, pady=(0, SPACING.lg))
        ctk.CTkButton(
            actions,
            text="Save Mode & Apply",
            height=36,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.accent,
            hover_color=COLORS.accent_hover,
            text_color=COLORS.accent_text,
            font=_font(TYPOGRAPHY.size_label, "bold"),
            command=self._save_selected_mode,
        ).pack(side="left")

        ctk.CTkButton(
            actions,
            text="Reset Built-in Default",
            height=36,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.btn_secondary,
            hover_color=COLORS.btn_secondary_hover,
            border_width=1,
            border_color=COLORS.border_default,
            text_color=COLORS.text_secondary,
            font=_font(TYPOGRAPHY.size_label),
            command=self._reset_builtin_mode,
        ).pack(side="right")

        return page

    # ------------------------------------------------------------------
    # Tab 3: Visual Hotkeys & Runtime Settings
    # ------------------------------------------------------------------
    def _build_hotkeys_page(self, parent) -> ctk.CTkScrollableFrame:
        page = ctk.CTkScrollableFrame(
            parent,
            fg_color="transparent",
            scrollbar_button_color=COLORS.border_default,
            scrollbar_button_hover_color=COLORS.border_strong,
        )
        self._add_page_header(page, "Hotkeys & limits")

        hk_card = _make_card(page)
        hk_card.pack(fill="x", pady=(0, SPACING.md))

        self._help["hotkeys"] = ContextHelp(
            hk_card, page, "Global shortcuts",
            "Use + between keys, for example ctrl+alt+p. To undo a rewrite, select the rewritten "
            "text in the original window within 10 minutes. Only the latest rewrite is retained.",
            section=True,
        )
        self._help["hotkeys"].pack(fill="x", padx=SPACING.lg, pady=(SPACING.lg, SPACING.sm))
        _make_divider(hk_card).pack(fill="x", padx=SPACING.lg, pady=(0, SPACING.sm))

        hk_fields = [
            ("general_mode", "General Mode"),
            ("coding_mode", "Detailed Mode"),
            ("undo", "Gated Undo"),
            ("pause_toggle", "Pause / Resume"),
            ("activate_app", "Activate"),
            ("exit_app", "Quit App"),
        ]
        self._hk_vars = {}
        grid = ctk.CTkFrame(hk_card, fg_color="transparent")
        grid.pack(fill="x", padx=SPACING.lg, pady=(SPACING.xs, SPACING.lg))
        grid.grid_columnconfigure(1, weight=1)
        grid.grid_columnconfigure(3, weight=1)

        for idx, (field_key, label) in enumerate(hk_fields):
            r = idx // 2
            c = (idx % 2) * 2
            var = tk.StringVar(value=getattr(self.config.hotkeys, field_key))
            self._hk_vars[field_key] = var
            ctk.CTkLabel(
                grid,
                text=label,
                font=_content_font(TYPOGRAPHY.size_label),
                text_color=COLORS.text_secondary,
            ).grid(row=r, column=c, sticky="w", padx=(0 if c == 0 else SPACING.lg, SPACING.sm), pady=6)
            ctk.CTkEntry(
                grid,
                textvariable=var,
                height=34,
                corner_radius=RADIUS.sm,
                fg_color=COLORS.bg_input,
                border_color=COLORS.border_default,
                border_width=1,
                text_color=COLORS.text_primary,
                font=_font(TYPOGRAPHY.size_mono, mono=True),
            ).grid(row=r, column=c + 1, sticky="ew", pady=6)

        rt_card = _make_card(page)
        rt_card.pack(fill="x", pady=(0, SPACING.lg))

        self._help["limits"] = ContextHelp(
            rt_card, page, "Request limits & preferences",
            "Timeout sets how long to wait for a response. Input and output limits count characters. "
            "If either limit is exceeded, the original selection stays in place.",
            section=True,
        )
        self._help["limits"].pack(fill="x", padx=SPACING.lg, pady=(SPACING.lg, SPACING.sm))
        _make_divider(rt_card).pack(fill="x", padx=SPACING.lg, pady=(0, SPACING.sm))

        rt_grid = ctk.CTkFrame(rt_card, fg_color="transparent")
        rt_grid.pack(fill="x", padx=SPACING.lg, pady=(SPACING.xs, SPACING.lg))
        rt_grid.grid_columnconfigure(1, weight=1)
        rt_grid.grid_columnconfigure(3, weight=1)

        def _opt(var, values):
            return ctk.CTkOptionMenu(
                rt_grid,
                variable=var,
                values=list(values),
                height=34,
                corner_radius=RADIUS.sm,
                fg_color=COLORS.bg_input,
                button_color=COLORS.bg_surface_raised,
                button_hover_color=COLORS.bg_surface_hover,
                dropdown_fg_color=COLORS.bg_surface_raised,
                dropdown_hover_color=COLORS.bg_surface_hover,
                text_color=COLORS.text_primary,
                font=_content_font(TYPOGRAPHY.size_label),
            )

        def _entry(var):
            return ctk.CTkEntry(
                rt_grid,
                textvariable=var,
                height=34,
                corner_radius=RADIUS.sm,
                fg_color=COLORS.bg_input,
                border_color=COLORS.border_default,
                border_width=1,
                text_color=COLORS.text_primary,
                font=_content_font(TYPOGRAPHY.size_mono),
            )

        ctk.CTkLabel(rt_grid, text="Hotkey backend", text_color=COLORS.text_secondary, font=_content_font(12)).grid(
            row=0, column=0, sticky="w", pady=6
        )
        _opt(self._backend_var, SUPPORTED_HOTKEY_BACKENDS).grid(row=0, column=1, sticky="ew", padx=(8, 16), pady=6)

        ctk.CTkLabel(rt_grid, text="Notification position", text_color=COLORS.text_secondary, font=_content_font(12)).grid(
            row=0, column=2, sticky="w", pady=6
        )
        _opt(self._toast_pos_var, SUPPORTED_TOAST_POSITIONS).grid(row=0, column=3, sticky="ew", padx=(8, 0), pady=6)

        ctk.CTkLabel(rt_grid, text="Timeout (s)", text_color=COLORS.text_secondary, font=_content_font(12)).grid(
            row=1, column=0, sticky="w", pady=6
        )
        _entry(self._timeout_var).grid(row=1, column=1, sticky="ew", padx=(8, 16), pady=6)

        ctk.CTkLabel(rt_grid, text="Input limit (chars)", text_color=COLORS.text_secondary, font=_content_font(12)).grid(
            row=1, column=2, sticky="w", pady=6
        )
        _entry(self._max_in_var).grid(row=1, column=3, sticky="ew", padx=(8, 0), pady=6)

        ctk.CTkLabel(rt_grid, text="Output limit (chars)", text_color=COLORS.text_secondary, font=_content_font(12)).grid(
            row=2, column=0, sticky="w", pady=6
        )
        _entry(self._max_out_var).grid(row=2, column=1, sticky="ew", padx=(8, 16), pady=6)

        ctk.CTkButton(
            page,
            text="Save & Hot-Reload Hotkeys",
            height=38,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.accent,
            hover_color=COLORS.accent_hover,
            text_color=COLORS.accent_text,
            font=_font(TYPOGRAPHY.size_label, "bold"),
            command=self._save_hotkeys_settings,
        ).pack(anchor="w")

        return page

    # ------------------------------------------------------------------
    # Tab 4: Safety, Credentials, Allowlist & Shortcuts
    # ------------------------------------------------------------------
    def _build_safety_page(self, parent) -> ctk.CTkScrollableFrame:
        page = ctk.CTkScrollableFrame(
            parent,
            fg_color="transparent",
            scrollbar_button_color=COLORS.border_default,
            scrollbar_button_hover_color=COLORS.border_strong,
        )
        self._add_page_header(page, "Safety & system")

        # Credential Manager Card
        cred_card = _make_card(page)
        cred_card.pack(fill="x", pady=(0, SPACING.md))

        ctk.CTkLabel(
            cred_card,
            text="Gemini API key  •  Stored in Windows Credential Manager, never in .env",
            font=_content_font(TYPOGRAPHY.size_section),
            text_color=COLORS.text_primary,
        ).pack(anchor="w", padx=SPACING.lg, pady=(SPACING.lg, 2))

        self._key_status_lbl = ctk.CTkLabel(
            cred_card,
            text="",
            font=_content_font(TYPOGRAPHY.size_label),
            text_color=COLORS.text_muted,
        )
        self._key_status_lbl.pack(anchor="w", padx=SPACING.lg, pady=(0, SPACING.md))

        key_row = ctk.CTkFrame(cred_card, fg_color="transparent")
        key_row.pack(fill="x", padx=SPACING.lg, pady=(0, SPACING.lg))
        ctk.CTkEntry(
            key_row,
            textvariable=self._new_key_var,
            show="•",
            height=34,
            placeholder_text="Paste your Gemini API key",
            corner_radius=RADIUS.sm,
            fg_color=COLORS.bg_input,
            border_color=COLORS.border_default,
            border_width=1,
            text_color=COLORS.text_primary,
            placeholder_text_color=COLORS.text_disabled,
            font=_font(TYPOGRAPHY.size_mono, mono=True),
        ).pack(side="left", padx=(0, SPACING.sm), fill="x", expand=True)

        ctk.CTkButton(
            key_row,
            text="Save Key",
            width=96,
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.accent,
            hover_color=COLORS.accent_hover,
            text_color=COLORS.accent_text,
            font=_font(TYPOGRAPHY.size_label, "bold"),
            command=self._save_api_key,
        ).pack(side="left", padx=(0, SPACING.xs + 2))

        ctk.CTkButton(
            key_row,
            text="Remove",
            width=86,
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.btn_danger_bg,
            hover_color=COLORS.btn_danger_hover,
            border_width=1,
            border_color=COLORS.btn_danger_border,
            text_color=COLORS.btn_danger_text,
            font=_font(TYPOGRAPHY.size_label, "bold"),
            command=self._delete_api_key,
        ).pack(side="left")

        # Opt-in Auto-Select Allowlist Card
        allow_card = _make_card(page)
        allow_card.pack(fill="x", pady=(0, SPACING.md))

        ctk.CTkSwitch(
            allow_card,
            text="Ask before selecting all in supported fields of listed apps",
            variable=self._auto_select_var,
            command=self._save_allowlist_settings,
            progress_color=COLORS.accent,
            fg_color=COLORS.border_strong,
            button_color=COLORS.text_primary,
            font=_content_font(TYPOGRAPHY.size_label),
            text_color=COLORS.text_primary,
        ).pack(anchor="w", padx=SPACING.lg, pady=(SPACING.lg, SPACING.md))

        add_app_row = ctk.CTkFrame(allow_card, fg_color="transparent")
        add_app_row.pack(fill="x", padx=SPACING.lg, pady=(0, SPACING.sm))
        ctk.CTkEntry(
            add_app_row,
            textvariable=self._allowlist_entry_var,
            placeholder_text="Executable name (e.g. notepad.exe)",
            width=260,
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.bg_input,
            border_color=COLORS.border_default,
            border_width=1,
            text_color=COLORS.text_primary,
            placeholder_text_color=COLORS.text_disabled,
            font=_font(TYPOGRAPHY.size_mono, mono=True),
        ).pack(side="left", padx=(0, SPACING.sm))

        ctk.CTkButton(
            add_app_row,
            text="+ Add App",
            width=102,
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.btn_secondary,
            hover_color=COLORS.btn_secondary_hover,
            border_width=1,
            border_color=COLORS.accent_border,
            text_color=COLORS.info,
            font=_font(TYPOGRAPHY.size_label, "bold"),
            command=self._add_allowlist_app,
        ).pack(side="left")

        self._allowlist_frame = ctk.CTkFrame(
            allow_card,
            fg_color=COLORS.bg_input,
            border_width=1,
            border_color=COLORS.border_subtle,
            corner_radius=RADIUS.sm + 2,
        )
        self._allowlist_frame.pack(fill="x", padx=SPACING.lg, pady=(0, SPACING.lg))

        # Windows Shortcuts & Config Card
        sys_card = _make_card(page)
        sys_card.pack(fill="x")

        packaged = bool(package_family())
        shortcut_help = (
            "Open the app from Start after quitting. The activation hotkey works while the app is running."
            if packaged else
            "The Start menu and desktop shortcuts launch the app or bring it to the front. Removing "
            "shortcuts keeps the app and its settings."
        )
        self._help["shortcuts"] = ContextHelp(
            sys_card, page, "Windows shortcuts", shortcut_help,
            section=True,
        )
        self._help["shortcuts"].pack(fill="x", padx=SPACING.lg, pady=(SPACING.lg, 2))

        self._shortcut_status_lbl = ctk.CTkLabel(
            sys_card,
            text="",
            font=_content_font(TYPOGRAPHY.size_label),
            text_color=COLORS.text_muted,
        )
        self._shortcut_status_lbl.pack(anchor="w", padx=SPACING.lg, pady=(0, SPACING.md))

        sys_row = ctk.CTkFrame(sys_card, fg_color="transparent")
        sys_row.pack(fill="x", padx=SPACING.lg, pady=(0, SPACING.lg))
        if not packaged:
            ctk.CTkButton(
                sys_row,
                text="Install Start Menu + Desktop",
                height=34,
                corner_radius=RADIUS.sm,
                fg_color=COLORS.accent,
                hover_color=COLORS.accent_hover,
                text_color=COLORS.accent_text,
                font=_font(TYPOGRAPHY.size_label, "bold"),
                command=lambda: self._handle_shortcut_action(install=True),
            ).pack(side="left", padx=(0, SPACING.sm))

            ctk.CTkButton(
                sys_row,
                text="Remove Shortcuts",
                height=34,
                corner_radius=RADIUS.sm,
                fg_color=COLORS.btn_secondary,
                hover_color=COLORS.btn_secondary_hover,
                border_width=1,
                border_color=COLORS.border_default,
                text_color=COLORS.text_secondary,
                font=_font(TYPOGRAPHY.size_label),
                command=lambda: self._handle_shortcut_action(install=False),
            ).pack(side="left", padx=(0, SPACING.sm))

        ctk.CTkButton(
            sys_row,
            text="Open config.json",
            height=34,
            corner_radius=RADIUS.sm,
            fg_color=COLORS.btn_secondary,
            hover_color=COLORS.btn_secondary_hover,
            border_width=1,
            border_color=COLORS.border_default,
            text_color=COLORS.text_secondary,
            font=_font(TYPOGRAPHY.size_label),
            command=self._on_open_config_file,
        ).pack(side="right")

        privacy = _make_card(page)
        privacy.pack(fill="x", pady=(SPACING.md, 0))
        ctk.CTkLabel(
            privacy, text="Privacy and AI output", text_color=COLORS.text_primary,
            font=_content_font(TYPOGRAPHY.size_section),
        ).pack(anchor="w", padx=SPACING.lg, pady=SPACING.sm)
        actions = ctk.CTkFrame(privacy, fg_color="transparent")
        actions.pack(fill="x", padx=SPACING.lg, pady=(0, SPACING.md))
        for label, action in (
            ("Privacy notice", lambda: messagebox.showinfo(
                "Gemini privacy notice", PRIVACY_NOTICE_TEXT, parent=self._win)),
            ("Withdraw consent", self._withdraw_consent),
            ("Report AI output", self._report_ai_output),
        ):
            ctk.CTkButton(
                actions, text=label, command=action, width=130, height=34,
                fg_color=COLORS.btn_secondary, hover_color=COLORS.btn_secondary_hover,
                text_color=COLORS.text_primary, font=_content_font(TYPOGRAPHY.size_label),
            ).pack(side="left", padx=(0, SPACING.sm))

        return page

    # ------------------------------------------------------------------
    # State Sync & Event Handlers
    # ------------------------------------------------------------------
    def _sync_from_config(self) -> None:
        self._model_var.set(self.config.model)
        if self._topbar_model_lbl is not None and self._topbar_model_lbl.winfo_exists():
            self._topbar_model_lbl.configure(text=self.config.model)
        self._thinking_var.set(self.config.thinking_level)
        self._update_thinking_options()
        self._temp_var.set(self.config.temperature)
        if self._temp_value_lbl is not None:
            self._temp_value_lbl.configure(text=f"{self.config.temperature:.2f}")

        if self._shortcuts is not None:
            self._shortcuts.sync(self.config.hotkeys)

        for key, var in self._hk_vars.items():
            var.set(getattr(self.config.hotkeys, key))
        self._backend_var.set(self.config.hotkey_backend)
        self._toast_pos_var.set(self.config.toast_position)
        self._timeout_var.set(str(self.config.request_timeout_seconds))
        self._max_in_var.set(str(self.config.max_input_length))
        self._max_out_var.set(str(self.config.max_output_length))
        self._auto_select_var.set(self.config.auto_select_enabled)

        self._refresh_mode_selector()
        # Avoid rebuilding hidden rows and querying Vault and shortcuts on reopen.
        if self._active_tab == "safety":
            self._refresh_allowlist_ui()
            self._refresh_security_labels()
        self._refresh_live_metrics()

    def _refresh_live_metrics(self) -> None:
        state = self._get_pipeline_state().upper()
        if (
            self._status_pill_frame is not None
            and self._status_pill_lbl is not None
            and self._status_pill_frame.winfo_exists()
        ):
            if state == "PAUSED":
                bg, border, fg = PILL_STYLES["paused"]
                label = "●  Paused"
            elif state in ("CAPTURING", "REFINING", "VERIFYING_TARGET"):
                bg, border, fg = PILL_STYLES["refining"]
                label = "✦  Refining..."
            else:
                bg, border, fg = PILL_STYLES["active"]
                label = "●  Active"
            self._status_pill_frame.configure(fg_color=bg, border_color=border)
            self._status_pill_lbl.configure(text=label, text_color=fg)

        if self._pause_btn is not None and self._pause_btn.winfo_exists():
            self._pause_btn.configure(text="Resume Hotkeys" if state == "PAUSED" else "Pause Hotkeys")

        snap = self.session_stats.snapshot()
        if self._stat_labels:
            self._stat_labels["refinements"].configure(
                text=f"{snap.succeeded}" if snap.aborted_to_fallback == 0 else f"{snap.succeeded} (+{snap.aborted_to_fallback} fb)"
            )
            self._stat_labels["latency"].configure(text=f"{snap.avg_latency_ms:.0f} ms")
            total_tok = snap.total_prompt_tokens + snap.total_output_tokens
            self._stat_labels["tokens"].configure(text=f"{total_tok:,}")
            self._stat_labels["cost"].configure(text=f"${snap.estimated_cost_usd:.4f}")

    def _schedule_refresh(self) -> None:
        self._refresh_job = None
        if self._win is None or not self._win.winfo_exists() or self._win.state() == "withdrawn":
            return
        self._refresh_live_metrics()
        self._refresh_job = self._root.after(1000, self._schedule_refresh)

    def _on_temp_slide(self, value: float) -> None:
        if self._temp_value_lbl is not None:
            self._temp_value_lbl.configure(text=f"{float(value):.2f}")

    def _handle_pause_click(self) -> None:
        self._on_toggle_pause()
        self._root.after(120, self._refresh_live_metrics)

    def _handle_refresh_models(self) -> None:
        self._set_feedback("Querying Gemini API for available models...", COLORS.info)

        def _worker() -> None:
            try:
                models = self._on_list_models()
                if not models:
                    self._root.after(0, lambda: self._set_feedback("No Gemini models returned.", COLORS.warning))
                    return
                def _apply() -> None:
                    if self._model_combo is not None and self._model_combo.winfo_exists():
                        merged = list(dict.fromkeys([self._model_var.get(), *models]))
                        self._model_combo.configure(values=merged)
                    self._set_feedback(f"Loaded {len(models)} models from your Gemini API key.", COLORS.success)

                self._root.after(0, _apply)
            except Exception:
                message = "Model refresh failed. Check privacy consent, key and connection."
                self._root.after(0, lambda: self._set_feedback(message, COLORS.error))

        threading.Thread(target=_worker, daemon=True).start()

    def _update_thinking_options(self, _event=None) -> bool:
        model = self._model_var.get().strip()
        if not model:
            return False
        self._thinking_menu.configure(values=list(thinking_options(model)))
        current = self._thinking_var.get()
        level = compatible_level(model, current)
        if level == current:
            return False
        self._thinking_var.set(level)
        reason = (f"No verified levels for {model}." if level == "default"
                  else f"{model} does not support {current}.")
        self._set_feedback(f"Thinking adjusted to {level}. {reason}", COLORS.warning)
        return True

    def _save_model_settings(self) -> None:
        try:
            adjusted = self._update_thinking_options()
            new_cfg = copy.deepcopy(self.config)
            new_cfg.model = self._model_var.get().strip()
            new_cfg.thinking_level = self._thinking_var.get().strip().lower()
            new_cfg.temperature = round(float(self._temp_var.get()), 2)
            new_cfg.validate()
            self._on_apply_config(new_cfg)
            self.config = new_cfg
            if self._topbar_model_lbl is not None and self._topbar_model_lbl.winfo_exists():
                self._topbar_model_lbl.configure(text=new_cfg.model)
            self._set_feedback(
                (f"Saved {new_cfg.model}. Thinking adjusted to {new_cfg.thinking_level} for compatibility."
                 if adjusted else
                 f"Applied model={new_cfg.model}  •  thinking={new_cfg.thinking_level}  •  temp={new_cfg.temperature:.2f}"),
                COLORS.success,
            )
        except Exception as exc:
            self._set_feedback(f"Could not save model settings: {exc}", COLORS.error)

    def _reset_stats(self) -> None:
        self.session_stats.reset()
        self._refresh_live_metrics()
        self._set_feedback("Session statistics reset.", COLORS.info)

    # Modes handlers
    def _refresh_mode_selector(self) -> None:
        mode_ids = list(self.config.modes.keys())
        if self._selected_mode_id not in self.config.modes:
            self._selected_mode_id = mode_ids[0]
        if self._mode_selector is not None and self._mode_selector.winfo_exists():
            options = {}
            for mode_id, mode in self.config.modes.items():
                title = mode.label or mode_id
                while title in options:
                    title = f"{title} ({mode_id})"
                options[title] = mode_id
                if mode_id == self._selected_mode_id:
                    selected_title = title
            self._mode_selector.configure(
                values=list(options),
                command=lambda title: self._load_mode_into_editor(options[title]),
            )
            self._mode_selector.set(selected_title)
        self._load_mode_into_editor(self._selected_mode_id)

    def _load_mode_into_editor(self, mode_id: str) -> None:
        self._selected_mode_id = mode_id
        mode = self.config.modes[mode_id]
        self._mode_label_var.set(mode.label)
        if mode_id == "general":
            self._mode_hotkey_var.set(self.config.hotkeys.general_mode)
        elif mode_id == "coding":
            self._mode_hotkey_var.set(self.config.hotkeys.coding_mode)
        else:
            self._mode_hotkey_var.set(mode.hotkey or "")

        if self._mode_prompt_box is not None and self._mode_prompt_box.winfo_exists():
            self._mode_prompt_box.delete("1.0", "end")
            self._mode_prompt_box.insert("1.0", mode.system_prompt)
        if self._delete_mode_btn is not None and self._delete_mode_btn.winfo_exists():
            is_builtin = mode_id in ("general", "coding")
            self._delete_mode_btn.configure(state="disabled" if is_builtin else "normal")

    def _create_custom_mode(self) -> None:
        entered_id = self._new_mode_id_var.get().strip()
        if contains_credential(entered_id):
            self._set_feedback("Remove credentials from the mode ID.", COLORS.error)
            return
        raw_id = entered_id.lower()
        clean_id = re.sub(r"[^a-z0-9_-]+", "_", raw_id).strip("_")
        if not clean_id:
            self._set_feedback("Enter a valid custom mode ID (letters/numbers).", COLORS.warning)
            return
        if clean_id in self.config.modes:
            self._set_feedback(f"Mode '{clean_id}' already exists.", COLORS.warning)
            return

        new_cfg = copy.deepcopy(self.config)
        new_cfg.modes[clean_id] = ModeDefinition(
            id=clean_id,
            label=clean_id.replace("_", " ").title(),
            system_prompt=(
                "You are a prompt editor. Rewrite the text inside <rough_draft>...</rough_draft> "
                "into a clear, concise prompt tailored to this custom mode. Output ONLY the improved prompt."
            ),
            hotkey=None,
        )
        try:
            self._on_apply_config(new_cfg)
        except ValueError:
            self._set_feedback("Check the mode ID for credentials and verify vault access.", COLORS.error)
            return
        self.config = new_cfg
        self._new_mode_id_var.set("")
        self._selected_mode_id = clean_id
        self._refresh_mode_selector()
        self._set_feedback(f"Created custom mode '{clean_id}'. Edit its prompt and hotkey below.", COLORS.success)

    def _save_selected_mode(self) -> None:
        if self._mode_prompt_box is None:
            return
        try:
            mode_id = self._selected_mode_id
            new_cfg = copy.deepcopy(self.config)
            prompt_text = self._mode_prompt_box.get("1.0", "end-1c").strip()
            if not prompt_text:
                raise ValueError("System prompt cannot be empty.")
            label = self._mode_label_var.get().strip() or mode_id.title()
            hotkey = self._mode_hotkey_var.get().strip() or None

            if mode_id == "general":
                if hotkey:
                    new_cfg.hotkeys.general_mode = hotkey
                new_cfg.modes[mode_id] = ModeDefinition(id="general", label=label, system_prompt=prompt_text)
            elif mode_id == "coding":
                if hotkey:
                    new_cfg.hotkeys.coding_mode = hotkey
                new_cfg.modes[mode_id] = ModeDefinition(id="coding", label=label, system_prompt=prompt_text)
            else:
                new_cfg.modes[mode_id] = ModeDefinition(
                    id=mode_id, label=label, system_prompt=prompt_text, hotkey=hotkey
                )
            new_cfg.validate()
            self._on_apply_config(new_cfg)
            self.config = new_cfg
            self._sync_from_config()
            self._set_feedback(f"Saved mode '{label}' and reloaded hotkeys.", COLORS.success)
        except Exception as exc:
            self._set_feedback(f"Could not save mode: {exc}", COLORS.error)

    def _delete_selected_mode(self) -> None:
        mode_id = self._selected_mode_id
        if mode_id in ("general", "coding"):
            return
        new_cfg = copy.deepcopy(self.config)
        new_cfg.modes.pop(mode_id, None)
        self._on_apply_config(new_cfg)
        self.config = new_cfg
        self._selected_mode_id = "general"
        self._refresh_mode_selector()
        self._set_feedback(f"Deleted custom mode '{mode_id}'.", COLORS.info)

    def _reset_builtin_mode(self) -> None:
        mode_id = self._selected_mode_id
        defaults = default_modes()
        if mode_id not in defaults:
            self._set_feedback("Reset is only available for built-in General / Detailed modes.", COLORS.warning)
            return
        new_cfg = copy.deepcopy(self.config)
        new_cfg.modes[mode_id] = defaults[mode_id]
        self._on_apply_config(new_cfg)
        self.config = new_cfg
        self._refresh_mode_selector()
        self._set_feedback(f"Reset '{defaults[mode_id].label}' system prompt to default.", COLORS.success)

    # Hotkeys & settings handler
    def _save_hotkeys_settings(self) -> None:
        try:
            new_cfg = copy.deepcopy(self.config)
            for key, var in self._hk_vars.items():
                val = var.get().strip().lower()
                if not val:
                    raise ValueError(f"Hotkey '{key}' cannot be empty.")
                setattr(new_cfg.hotkeys, key, val)
            new_cfg.hotkey_backend = self._backend_var.get().strip().lower()
            new_cfg.toast_position = self._toast_pos_var.get().strip().lower()
            new_cfg.request_timeout_seconds = float(self._timeout_var.get().strip())
            new_cfg.max_input_length = int(self._max_in_var.get().strip())
            new_cfg.max_output_length = int(self._max_out_var.get().strip())
            new_cfg.validate()
            self._on_apply_config(new_cfg)
            self.config = new_cfg
            self._sync_from_config()
            self._set_feedback("Saved settings and hot-reloaded global hotkeys.", COLORS.success)
        except Exception as exc:
            self._set_feedback(f"Invalid setting: {exc}", COLORS.error)

    # Safety & credentials handlers
    def _refresh_security_labels(self) -> None:
        if self._key_status_lbl is not None and self._key_status_lbl.winfo_exists():
            has_key = self.credential_manager.has_api_key()
            privacy = "Accepted" if self.config.privacy_notice_accepted else "Pending"
            self._key_status_lbl.configure(
                text=f"API Key: {'Configured in Windows Vault' if has_key else 'Not Configured'}   •   Privacy Notice: {privacy}",
                text_color=COLORS.success if has_key else COLORS.warning,
            )
        if self._shortcut_status_lbl is not None and self._shortcut_status_lbl.winfo_exists():
            if package_family():
                self._shortcut_status_lbl.configure(text="Windows manages the Start menu entry.")
                return
            sm = "Installed" if self._is_start_menu_installed() else "Not installed"
            dk = "Installed" if self._is_desktop_installed() else "Not installed"
            self._shortcut_status_lbl.configure(
                text=f"Start Menu ({self.config.hotkeys.activate_app}): {sm}   •   Desktop Icon: {dk}"
            )

    def _withdraw_consent(self) -> None:
        if not messagebox.askokcancel(
            "Withdraw consent?",
            "Stop Gemini requests and clear undo and pending results? Already sent data cannot be recalled. Your key stays "
            "in Windows Credential Manager until you remove it. Restart to review consent again.",
            parent=self._win,
        ):
            return
        # Shared by the dashboard, pipeline and engine. Disable even if persistence fails.
        self.config.privacy_notice_accepted = False
        if self._on_withdraw:
            self._on_withdraw()
        self._refresh_security_labels()
        try:
            save_config(self.config, self.config_path)
        except (OSError, ValueError):
            self._set_feedback("Sharing off for this session only. Could not save settings.", COLORS.error)
            return
        self._set_feedback("Gemini sharing off. Restart to review consent.", COLORS.info)

    def _report_ai_output(self) -> None:
        if messagebox.askokcancel(
            "Open a public GitHub issue?",
            "Anyone can read public reports and see your GitHub identity. "
            "For a private report, cancel and email support.promptchord@gmail.com.\n\n"
            "For either option, describe the problem in general terms only. "
            "Do not include prompts, responses, screenshots, keys or personal information. "
            "No app data is attached. You decide whether to submit the issue on GitHub.",
            parent=self._win,
        ):
            try:
                opened = webbrowser.open(
                    "https://github.com/Abraaaaaar/Windows_Prompt_Enhancer/issues/new?title=AI%20output%20report"
                )
            except (OSError, webbrowser.Error):
                opened = False
            if not opened:
                self._set_feedback("Browser unavailable. Email support.promptchord@gmail.com without sensitive details.",
                                   COLORS.warning)

    def _save_api_key(self) -> None:
        key = self._new_key_var.get().strip()
        if not key:
            self._set_feedback("Enter an API key first.", COLORS.warning)
            return
        try:
            self.credential_manager.set_api_key(key)
            self._new_key_var.set("")
            self._refresh_security_labels()
            self._set_feedback("Saved Gemini API key in Windows Credential Manager.", COLORS.success)
        except Exception:
            self._set_feedback("Could not save key. Check Windows Credential Manager.", COLORS.error)

    def _delete_api_key(self) -> None:
        try:
            removed = self.credential_manager.delete_api_key()
            self._refresh_security_labels()
            self._set_feedback(
                "Removed API key from Windows Credential Manager." if removed else "No stored API key.",
                COLORS.info,
            )
        except Exception:
            self._set_feedback("Could not remove key. Check Windows Credential Manager.", COLORS.error)

    def _refresh_allowlist_ui(self) -> None:
        if self._allowlist_frame is None or not self._allowlist_frame.winfo_exists():
            return
        for child in self._allowlist_frame.winfo_children():
            child.destroy()
        if not self.config.auto_select_allowlist:
            ctk.CTkLabel(
                self._allowlist_frame,
                text="No apps listed. Automatic Ctrl+A is off.",
                text_color=COLORS.text_muted,
                font=_content_font(TYPOGRAPHY.size_caption),
            ).pack(anchor="w", padx=SPACING.md, pady=SPACING.sm + 2)
            return
        for app_name in self.config.auto_select_allowlist:
            row = ctk.CTkFrame(self._allowlist_frame, fg_color="transparent")
            row.pack(fill="x", padx=SPACING.md, pady=SPACING.xs)
            ctk.CTkLabel(
                row,
                text=app_name,
                font=_font(TYPOGRAPHY.size_mono, mono=True),
                text_color=COLORS.text_primary,
            ).pack(side="left")
            ctk.CTkButton(
                row,
                text="Remove",
                width=74,
                height=26,
                corner_radius=RADIUS.xs,
                fg_color=COLORS.btn_danger_bg,
                hover_color=COLORS.btn_danger_hover,
                border_width=1,
                border_color=COLORS.btn_danger_border,
                text_color=COLORS.btn_danger_text,
                font=_font(TYPOGRAPHY.size_caption, "bold"),
                command=lambda name=app_name: self._remove_allowlist_app(name),
            ).pack(side="right")

    def _save_allowlist_settings(self) -> None:
        new_cfg = copy.deepcopy(self.config)
        new_cfg.auto_select_enabled = bool(self._auto_select_var.get())
        self._on_apply_config(new_cfg)
        self.config = new_cfg
        self._set_feedback(
            f"Opt-in Ctrl+A fallback {'enabled' if new_cfg.auto_select_enabled else 'disabled'}.",
            COLORS.success,
        )

    def _add_allowlist_app(self) -> None:
        exe = self._allowlist_entry_var.get().strip().lower()
        if not exe:
            return
        if not exe.endswith(".exe"):
            exe += ".exe"
        new_cfg = copy.deepcopy(self.config)
        if exe not in [x.lower() for x in new_cfg.auto_select_allowlist]:
            new_cfg.auto_select_allowlist.append(exe)
        self._on_apply_config(new_cfg)
        self.config = new_cfg
        self._allowlist_entry_var.set("")
        self._refresh_allowlist_ui()
        self._set_feedback(f"Added '{exe}' to opt-in Ctrl+A allowlist.", COLORS.success)

    def _remove_allowlist_app(self, app_name: str) -> None:
        new_cfg = copy.deepcopy(self.config)
        new_cfg.auto_select_allowlist = [
            x for x in new_cfg.auto_select_allowlist if x.lower() != app_name.lower()
        ]
        self._on_apply_config(new_cfg)
        self.config = new_cfg
        self._refresh_allowlist_ui()
        self._set_feedback(f"Removed '{app_name}' from allowlist.", COLORS.info)

    def _handle_shortcut_action(self, install: bool) -> None:
        try:
            msg = self._on_install_shortcuts(True) if install else self._on_uninstall_shortcuts(True)
            self._refresh_security_labels()
            self._set_feedback(msg, COLORS.success if install else COLORS.info)
        except Exception as exc:
            self._set_feedback(f"Shortcut action failed: {exc}", COLORS.error)
