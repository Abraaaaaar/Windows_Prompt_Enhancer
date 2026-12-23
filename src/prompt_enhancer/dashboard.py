"""Modern dark Desktop Dashboard GUI built with CustomTkinter.

Provides four visual control panels without requiring manual `config.json` edits:
1. Model & Stats: model selector (+ live Refresh Models), creativity/temperature
   slider, thinking level, and volatile in-memory session stats.
2. Modes & Prompts: edit General/Coding system prompts and create/edit/delete
   custom prompt modes with optional global hotkeys.
3. Hotkeys & Settings: visual hotkey editor, backend, toast position, and
   timeout/length guardrails with live hot-reload.
4. Safety & System: Windows Credential Manager API key controls, opt-in Ctrl+A
   app allowlist editor, and Start Menu / Desktop shortcut management.
"""

from __future__ import annotations

import copy
import re
import threading
import tkinter as tk
from pathlib import Path
from typing import Callable, Dict, List, Optional

import customtkinter as ctk

from prompt_enhancer.config import (
    AppConfig,
    ModeDefinition,
    SUPPORTED_HOTKEY_BACKENDS,
    SUPPORTED_THINKING_LEVELS,
    SUPPORTED_TOAST_POSITIONS,
    default_modes,
)
from prompt_enhancer.credentials import CredentialManager
from prompt_enhancer.stats import SessionStats

DEFAULT_MODEL_CHOICES = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.6-flash",
    "gemini-3.7-flash",
    "gemini-3.8-flash",
]

_BG_DARK = "#0B1120"
_BG_SIDEBAR = "#0F172A"
_BG_CARD = "#1E293B"
_ACCENT = "#2563EB"
_ACCENT_HOVER = "#1D4ED8"
_TEXT_MUTED = "#94A3B8"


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
    ) -> None:
        self._root = root
        self.config = config
        self.config_path = config_path
        self.credential_manager = credential_manager
        self.session_stats = session_stats
        self._get_pipeline_state = get_pipeline_state
        self._on_apply_config = on_apply_config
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
        self._active_tab = "model"
        self._nav_buttons: Dict[str, ctk.CTkButton] = {}
        self._pages: Dict[str, ctk.CTkScrollableFrame] = {}
        self._selected_mode_id = "general"
        self._refresh_job: Optional[str] = None

        # Dynamic widget references populated on build
        self._status_pill: Optional[ctk.CTkLabel] = None
        self._pause_btn: Optional[ctk.CTkButton] = None
        self._feedback_lbl: Optional[ctk.CTkLabel] = None
        self._stat_labels: Dict[str, ctk.CTkLabel] = {}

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
        self._win.lift()
        self._win.focus_force()
        self._schedule_refresh()

    def hide(self) -> None:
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

    def _set_feedback(self, message: str, color: str = "#38BDF8") -> None:
        if self._feedback_lbl is not None and self._feedback_lbl.winfo_exists():
            self._feedback_lbl.configure(text=message, text_color=color)

    def _build_window(self) -> None:
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        win = ctk.CTkToplevel(self._root)
        win.title("Windows Prompt Enhancer — Dashboard")
        win.geometry("940x640")
        win.minsize(840, 560)
        win.configure(fg_color=_BG_DARK)
        if self._icon_path is not None and self._icon_path.exists():
            try:
                win.iconbitmap(str(self._icon_path))
            except Exception:
                pass
        win.protocol("WM_DELETE_WINDOW", self.hide)
        self._win = win

        win.grid_columnconfigure(1, weight=1)
        win.grid_rowconfigure(0, weight=1)

        # Sidebar
        sidebar = ctk.CTkFrame(win, width=220, corner_radius=0, fg_color=_BG_SIDEBAR)
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)

        ctk.CTkLabel(
            sidebar,
            text="Prompt Enhancer",
            font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
            text_color="#F8FAFC",
        ).pack(anchor="w", padx=18, pady=(20, 2))

        ctk.CTkLabel(
            sidebar,
            text="Windows Desktop Utility",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=_TEXT_MUTED,
        ).pack(anchor="w", padx=18, pady=(0, 12))

        self._status_pill = ctk.CTkLabel(
            sidebar,
            text="● Active",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            fg_color="#14291E",
            text_color="#22C55E",
            corner_radius=12,
            padx=12,
            pady=4,
        )
        self._status_pill.pack(anchor="w", padx=18, pady=(0, 18))

        nav_items = [
            ("model", "Model & Stats"),
            ("modes", "Modes & Prompts"),
            ("hotkeys", "Hotkeys & Settings"),
            ("safety", "Safety & System"),
        ]
        self._nav_buttons = {}
        for tab_id, label in nav_items:
            btn = ctk.CTkButton(
                sidebar,
                text=label,
                anchor="w",
                height=38,
                corner_radius=8,
                fg_color="transparent",
                hover_color="#1E293B",
                text_color="#E2E8F0",
                font=ctk.CTkFont(family="Segoe UI", size=13),
                command=lambda t=tab_id: self._select_tab(t),
            )
            btn.pack(fill="x", padx=12, pady=3)
            self._nav_buttons[tab_id] = btn

        # Bottom sidebar controls
        bottom = ctk.CTkFrame(sidebar, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=12, pady=16)

        self._pause_btn = ctk.CTkButton(
            bottom,
            text="Pause Hotkeys",
            height=34,
            fg_color="#334155",
            hover_color="#475569",
            command=self._handle_pause_click,
        )
        self._pause_btn.pack(fill="x", pady=(0, 6))

        ctk.CTkButton(
            bottom,
            text="Minimize to Tray",
            height=32,
            fg_color="#1E293B",
            hover_color="#334155",
            command=self.hide,
        ).pack(fill="x", pady=(0, 6))

        ctk.CTkButton(
            bottom,
            text="Quit App",
            height=32,
            fg_color="#7F1D1D",
            hover_color="#991B1B",
            command=self._on_quit,
        ).pack(fill="x")

        # Main Content Container
        main_area = ctk.CTkFrame(win, fg_color=_BG_DARK, corner_radius=0)
        main_area.grid(row=0, column=1, sticky="nsew", padx=20, pady=16)
        main_area.grid_rowconfigure(0, weight=1)
        main_area.grid_columnconfigure(0, weight=1)

        self._pages = {
            "model": self._build_model_page(main_area),
            "modes": self._build_modes_page(main_area),
            "hotkeys": self._build_hotkeys_page(main_area),
            "safety": self._build_safety_page(main_area),
        }

        self._feedback_lbl = ctk.CTkLabel(
            main_area,
            text="",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color="#38BDF8",
            anchor="w",
        )
        self._feedback_lbl.grid(row=1, column=0, sticky="ew", pady=(8, 0))

        self._select_tab(self._active_tab)

    def _select_tab(self, tab_id: str) -> None:
        self._active_tab = tab_id
        for key, frame in self._pages.items():
            if key == tab_id:
                frame.grid(row=0, column=0, sticky="nsew")
            else:
                frame.grid_forget()
        for key, btn in self._nav_buttons.items():
            if key == tab_id:
                btn.configure(fg_color=_ACCENT, text_color="#FFFFFF")
            else:
                btn.configure(fg_color="transparent", text_color="#E2E8F0")

    # ------------------------------------------------------------------
    # Tab 1: Model, Creativity & Live Session Stats
    # ------------------------------------------------------------------
    def _build_model_page(self, parent) -> ctk.CTkScrollableFrame:
        page = ctk.CTkScrollableFrame(parent, fg_color="transparent")

        ctk.CTkLabel(
            page,
            text="Model, Creativity & Session Stats",
            font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"),
        ).pack(anchor="w", pady=(0, 12))

        # Session Stats Cards (volatile memory only)
        stats_row = ctk.CTkFrame(page, fg_color="transparent")
        stats_row.pack(fill="x", pady=(0, 14))
        for idx in range(4):
            stats_row.grid_columnconfigure(idx, weight=1)

        cards = [
            ("refinements", "Refinements", "0"),
            ("latency", "Avg Latency", "0 ms"),
            ("tokens", "Session Tokens", "0"),
            ("cost", "Est. Cost", "$0.0000"),
        ]
        self._stat_labels = {}
        for idx, (key, title, init_val) in enumerate(cards):
            card = ctk.CTkFrame(stats_row, fg_color=_BG_CARD, corner_radius=10)
            card.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 8, 0))
            ctk.CTkLabel(
                card,
                text=title,
                font=ctk.CTkFont(family="Segoe UI", size=11),
                text_color=_TEXT_MUTED,
            ).pack(anchor="w", padx=12, pady=(10, 2))
            val_lbl = ctk.CTkLabel(
                card,
                text=init_val,
                font=ctk.CTkFont(family="Segoe UI", size=17, weight="bold"),
                text_color="#F8FAFC",
            )
            val_lbl.pack(anchor="w", padx=12, pady=(0, 10))
            self._stat_labels[key] = val_lbl

        # Model & Creativity Card
        cfg_card = ctk.CTkFrame(page, fg_color=_BG_CARD, corner_radius=12)
        cfg_card.pack(fill="x", pady=(0, 12))

        ctk.CTkLabel(
            cfg_card,
            text="Gemini Model",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
        ).pack(anchor="w", padx=16, pady=(14, 4))

        model_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        model_row.pack(fill="x", padx=16, pady=(0, 12))

        choices = list(dict.fromkeys([self.config.model, *DEFAULT_MODEL_CHOICES]))
        self._model_combo = ctk.CTkComboBox(
            model_row,
            variable=self._model_var,
            values=choices,
            width=320,
        )
        self._model_combo.pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            model_row,
            text="Refresh Models",
            width=130,
            fg_color="#334155",
            hover_color="#475569",
            command=self._handle_refresh_models,
        ).pack(side="left")

        ctk.CTkLabel(
            cfg_card,
            text="Thinking Level (latency vs reasoning depth)",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
        ).pack(anchor="w", padx=16, pady=(4, 4))

        ctk.CTkOptionMenu(
            cfg_card,
            variable=self._thinking_var,
            values=list(SUPPORTED_THINKING_LEVELS),
            width=220,
        ).pack(anchor="w", padx=16, pady=(0, 12))

        temp_header = ctk.CTkFrame(cfg_card, fg_color="transparent")
        temp_header.pack(fill="x", padx=16, pady=(4, 2))
        ctk.CTkLabel(
            temp_header,
            text="Creativity (Temperature)",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
        ).pack(side="left")
        self._temp_value_lbl = ctk.CTkLabel(
            temp_header,
            text=f"{self.config.temperature:.2f}",
            font=ctk.CTkFont(family="Consolas", size=13, weight="bold"),
            text_color="#38BDF8",
        )
        self._temp_value_lbl.pack(side="right")

        ctk.CTkSlider(
            cfg_card,
            from_=0.0,
            to=1.5,
            number_of_steps=30,
            variable=self._temp_var,
            command=self._on_temp_slide,
        ).pack(fill="x", padx=16, pady=(0, 4))

        ctk.CTkLabel(
            cfg_card,
            text="0.0 = strict & deterministic   •   0.3 = balanced default   •   1.0+ = more creative phrasing",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=_TEXT_MUTED,
        ).pack(anchor="w", padx=16, pady=(0, 14))

        btn_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(0, 14))
        ctk.CTkButton(
            btn_row,
            text="Save & Apply Model Settings",
            fg_color=_ACCENT,
            hover_color=_ACCENT_HOVER,
            command=self._save_model_settings,
        ).pack(side="left")

        ctk.CTkButton(
            btn_row,
            text="Reset Session Stats",
            fg_color="#334155",
            hover_color="#475569",
            command=self._reset_stats,
        ).pack(side="right")

        return page

    # ------------------------------------------------------------------
    # Tab 2: Custom Modes & System Prompt Editor
    # ------------------------------------------------------------------
    def _build_modes_page(self, parent) -> ctk.CTkScrollableFrame:
        page = ctk.CTkScrollableFrame(parent, fg_color="transparent")

        ctk.CTkLabel(
            page,
            text="Modes & System Prompts",
            font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"),
        ).pack(anchor="w", pady=(0, 12))

        top_card = ctk.CTkFrame(page, fg_color=_BG_CARD, corner_radius=12)
        top_card.pack(fill="x", pady=(0, 12))

        select_row = ctk.CTkFrame(top_card, fg_color="transparent")
        select_row.pack(fill="x", padx=16, pady=12)
        ctk.CTkLabel(select_row, text="Select Mode:", font=ctk.CTkFont(size=13, weight="bold")).pack(
            side="left", padx=(0, 10)
        )
        self._mode_selector = ctk.CTkOptionMenu(
            select_row,
            values=list(self.config.modes.keys()),
            command=self._load_mode_into_editor,
            width=200,
        )
        self._mode_selector.pack(side="left", padx=(0, 12))

        self._delete_mode_btn = ctk.CTkButton(
            select_row,
            text="Delete Custom Mode",
            fg_color="#7F1D1D",
            hover_color="#991B1B",
            width=150,
            command=self._delete_selected_mode,
        )
        self._delete_mode_btn.pack(side="right")

        # Add new custom mode row
        add_row = ctk.CTkFrame(top_card, fg_color="transparent")
        add_row.pack(fill="x", padx=16, pady=(0, 12))
        ctk.CTkEntry(
            add_row,
            textvariable=self._new_mode_id_var,
            placeholder_text="New custom mode ID (e.g. email, summarize)",
            width=280,
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            add_row,
            text="+ Create Custom Mode",
            fg_color="#0F766E",
            hover_color="#115E59",
            command=self._create_custom_mode,
        ).pack(side="left")

        # Mode editor card
        edit_card = ctk.CTkFrame(page, fg_color=_BG_CARD, corner_radius=12)
        edit_card.pack(fill="both", expand=True)

        meta_row = ctk.CTkFrame(edit_card, fg_color="transparent")
        meta_row.pack(fill="x", padx=16, pady=(14, 8))
        meta_row.grid_columnconfigure(0, weight=1)
        meta_row.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(meta_row, text="Display Label", font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=0, column=0, sticky="w"
        )
        ctk.CTkLabel(
            meta_row,
            text="Custom Hotkey (optional, e.g. ctrl+alt+e)",
            font=ctk.CTkFont(size=12, weight="bold"),
        ).grid(row=0, column=1, sticky="w", padx=(12, 0))

        ctk.CTkEntry(meta_row, textvariable=self._mode_label_var).grid(
            row=1, column=0, sticky="ew", pady=(4, 0)
        )
        ctk.CTkEntry(meta_row, textvariable=self._mode_hotkey_var).grid(
            row=1, column=1, sticky="ew", padx=(12, 0), pady=(4, 0)
        )

        ctk.CTkLabel(
            edit_card,
            text="System Prompt (input is automatically wrapped in <rough_draft>...</rough_draft>)",
            font=ctk.CTkFont(size=12, weight="bold"),
        ).pack(anchor="w", padx=16, pady=(8, 4))

        self._mode_prompt_box = ctk.CTkTextbox(
            edit_card,
            height=220,
            font=ctk.CTkFont(family="Consolas", size=12),
            fg_color="#0F172A",
        )
        self._mode_prompt_box.pack(fill="both", expand=True, padx=16, pady=(0, 12))

        actions = ctk.CTkFrame(edit_card, fg_color="transparent")
        actions.pack(fill="x", padx=16, pady=(0, 14))
        ctk.CTkButton(
            actions,
            text="Save Mode & Apply",
            fg_color=_ACCENT,
            hover_color=_ACCENT_HOVER,
            command=self._save_selected_mode,
        ).pack(side="left")

        ctk.CTkButton(
            actions,
            text="Reset Built-in Default",
            fg_color="#334155",
            hover_color="#475569",
            command=self._reset_builtin_mode,
        ).pack(side="right")

        return page

    # ------------------------------------------------------------------
    # Tab 3: Visual Hotkeys & Runtime Settings
    # ------------------------------------------------------------------
    def _build_hotkeys_page(self, parent) -> ctk.CTkScrollableFrame:
        page = ctk.CTkScrollableFrame(parent, fg_color="transparent")

        ctk.CTkLabel(
            page,
            text="Hotkeys & Runtime Settings",
            font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"),
        ).pack(anchor="w", pady=(0, 12))

        hk_card = ctk.CTkFrame(page, fg_color=_BG_CARD, corner_radius=12)
        hk_card.pack(fill="x", pady=(0, 12))

        hk_fields = [
            ("general_mode", "General Mode"),
            ("coding_mode", "Coding / Antigravity Mode"),
            ("undo", "Gated Undo"),
            ("pause_toggle", "Pause / Resume"),
            ("activate_app", "Activate / Turn On"),
            ("exit_app", "Quit App"),
        ]
        self._hk_vars = {}
        grid = ctk.CTkFrame(hk_card, fg_color="transparent")
        grid.pack(fill="x", padx=16, pady=14)
        grid.grid_columnconfigure(1, weight=1)
        grid.grid_columnconfigure(3, weight=1)

        for idx, (field_key, label) in enumerate(hk_fields):
            r = idx // 2
            c = (idx % 2) * 2
            var = tk.StringVar(value=getattr(self.config.hotkeys, field_key))
            self._hk_vars[field_key] = var
            ctk.CTkLabel(grid, text=label, font=ctk.CTkFont(size=12, weight="bold")).grid(
                row=r, column=c, sticky="w", padx=(0 if c == 0 else 16, 8), pady=6
            )
            ctk.CTkEntry(grid, textvariable=var, width=160).grid(
                row=r, column=c + 1, sticky="ew", pady=6
            )

        # Runtime guardrails card
        rt_card = ctk.CTkFrame(page, fg_color=_BG_CARD, corner_radius=12)
        rt_card.pack(fill="x", pady=(0, 12))

        rt_grid = ctk.CTkFrame(rt_card, fg_color="transparent")
        rt_grid.pack(fill="x", padx=16, pady=14)
        rt_grid.grid_columnconfigure(1, weight=1)
        rt_grid.grid_columnconfigure(3, weight=1)

        ctk.CTkLabel(rt_grid, text="Hotkey Backend").grid(row=0, column=0, sticky="w", pady=6)
        ctk.CTkOptionMenu(
            rt_grid, variable=self._backend_var, values=list(SUPPORTED_HOTKEY_BACKENDS)
        ).grid(row=0, column=1, sticky="ew", padx=(8, 16), pady=6)

        ctk.CTkLabel(rt_grid, text="Toast Position").grid(row=0, column=2, sticky="w", pady=6)
        ctk.CTkOptionMenu(
            rt_grid, variable=self._toast_pos_var, values=list(SUPPORTED_TOAST_POSITIONS)
        ).grid(row=0, column=3, sticky="ew", padx=(8, 0), pady=6)

        ctk.CTkLabel(rt_grid, text="Request Timeout (s)").grid(row=1, column=0, sticky="w", pady=6)
        ctk.CTkEntry(rt_grid, textvariable=self._timeout_var).grid(
            row=1, column=1, sticky="ew", padx=(8, 16), pady=6
        )

        ctk.CTkLabel(rt_grid, text="Max Input Chars").grid(row=1, column=2, sticky="w", pady=6)
        ctk.CTkEntry(rt_grid, textvariable=self._max_in_var).grid(
            row=1, column=3, sticky="ew", padx=(8, 0), pady=6
        )

        ctk.CTkLabel(rt_grid, text="Max Output Chars").grid(row=2, column=0, sticky="w", pady=6)
        ctk.CTkEntry(rt_grid, textvariable=self._max_out_var).grid(
            row=2, column=1, sticky="ew", padx=(8, 16), pady=6
        )

        ctk.CTkButton(
            page,
            text="Save & Hot-Reload Hotkeys",
            fg_color=_ACCENT,
            hover_color=_ACCENT_HOVER,
            height=38,
            command=self._save_hotkeys_settings,
        ).pack(anchor="w", pady=(4, 0))

        return page

    # ------------------------------------------------------------------
    # Tab 4: Safety, Allowlist, Credentials & Shortcuts
    # ------------------------------------------------------------------
    def _build_safety_page(self, parent) -> ctk.CTkScrollableFrame:
        page = ctk.CTkScrollableFrame(parent, fg_color="transparent")

        ctk.CTkLabel(
            page,
            text="Safety, Credentials & Shortcuts",
            font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"),
        ).pack(anchor="w", pady=(0, 12))

        # Credential Manager Card
        cred_card = ctk.CTkFrame(page, fg_color=_BG_CARD, corner_radius=12)
        cred_card.pack(fill="x", pady=(0, 12))

        ctk.CTkLabel(
            cred_card,
            text="BYOK Gemini API Key (Windows Credential Manager)",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).pack(anchor="w", padx=16, pady=(12, 2))

        self._key_status_lbl = ctk.CTkLabel(
            cred_card, text="", font=ctk.CTkFont(size=12), text_color=_TEXT_MUTED
        )
        self._key_status_lbl.pack(anchor="w", padx=16, pady=(0, 8))

        key_row = ctk.CTkFrame(cred_card, fg_color="transparent")
        key_row.pack(fill="x", padx=16, pady=(0, 14))
        ctk.CTkEntry(
            key_row,
            textvariable=self._new_key_var,
            show="*",
            placeholder_text="Enter new Gemini API key to save in Windows Credential Manager",
            width=340,
        ).pack(side="left", padx=(0, 8), fill="x", expand=True)
        ctk.CTkButton(
            key_row,
            text="Save Key",
            width=95,
            fg_color=_ACCENT,
            hover_color=_ACCENT_HOVER,
            command=self._save_api_key,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            key_row,
            text="Remove Key",
            width=105,
            fg_color="#7F1D1D",
            hover_color="#991B1B",
            command=self._delete_api_key,
        ).pack(side="left")

        # Opt-in Auto-Select Allowlist Card
        allow_card = ctk.CTkFrame(page, fg_color=_BG_CARD, corner_radius=12)
        allow_card.pack(fill="x", pady=(0, 12))

        ctk.CTkSwitch(
            allow_card,
            text="Enable opt-in Ctrl+A fallback (ONLY for explicitly allowlisted apps below)",
            variable=self._auto_select_var,
            command=self._save_allowlist_settings,
            font=ctk.CTkFont(size=12, weight="bold"),
        ).pack(anchor="w", padx=16, pady=(14, 8))

        add_app_row = ctk.CTkFrame(allow_card, fg_color="transparent")
        add_app_row.pack(fill="x", padx=16, pady=(0, 8))
        ctk.CTkEntry(
            add_app_row,
            textvariable=self._allowlist_entry_var,
            placeholder_text="Executable name (e.g. notepad.exe)",
            width=260,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            add_app_row,
            text="+ Add App",
            width=100,
            fg_color="#0F766E",
            hover_color="#115E59",
            command=self._add_allowlist_app,
        ).pack(side="left")

        self._allowlist_frame = ctk.CTkFrame(allow_card, fg_color="#0F172A", corner_radius=8)
        self._allowlist_frame.pack(fill="x", padx=16, pady=(0, 14))

        # Windows Shortcuts & Config Card
        sys_card = ctk.CTkFrame(page, fg_color=_BG_CARD, corner_radius=12)
        sys_card.pack(fill="x")

        ctk.CTkLabel(
            sys_card,
            text="Windows Shortcuts (Smart App Control Safe)",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).pack(anchor="w", padx=16, pady=(12, 2))

        self._shortcut_status_lbl = ctk.CTkLabel(
            sys_card, text="", font=ctk.CTkFont(size=12), text_color=_TEXT_MUTED
        )
        self._shortcut_status_lbl.pack(anchor="w", padx=16, pady=(0, 8))

        sys_row = ctk.CTkFrame(sys_card, fg_color="transparent")
        sys_row.pack(fill="x", padx=16, pady=(0, 14))
        ctk.CTkButton(
            sys_row,
            text="Install Start Menu + Desktop Shortcuts",
            fg_color=_ACCENT,
            hover_color=_ACCENT_HOVER,
            command=lambda: self._handle_shortcut_action(install=True),
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            sys_row,
            text="Remove Shortcuts",
            fg_color="#334155",
            hover_color="#475569",
            command=lambda: self._handle_shortcut_action(install=False),
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            sys_row,
            text="Open config.json",
            fg_color="#334155",
            hover_color="#475569",
            command=self._on_open_config_file,
        ).pack(side="right")

        return page

    # ------------------------------------------------------------------
    # State Sync & Event Handlers
    # ------------------------------------------------------------------
    def _sync_from_config(self) -> None:
        self._model_var.set(self.config.model)
        self._thinking_var.set(self.config.thinking_level)
        self._temp_var.set(self.config.temperature)
        if self._temp_value_lbl is not None:
            self._temp_value_lbl.configure(text=f"{self.config.temperature:.2f}")

        for key, var in self._hk_vars.items():
            var.set(getattr(self.config.hotkeys, key))
        self._backend_var.set(self.config.hotkey_backend)
        self._toast_pos_var.set(self.config.toast_position)
        self._timeout_var.set(str(self.config.request_timeout_seconds))
        self._max_in_var.set(str(self.config.max_input_length))
        self._max_out_var.set(str(self.config.max_output_length))
        self._auto_select_var.set(self.config.auto_select_enabled)

        self._refresh_mode_selector()
        self._refresh_allowlist_ui()
        self._refresh_security_labels()
        self._refresh_live_metrics()

    def _refresh_live_metrics(self) -> None:
        state = self._get_pipeline_state().upper()
        if self._status_pill is not None and self._status_pill.winfo_exists():
            if state == "PAUSED":
                self._status_pill.configure(text="● Paused", fg_color="#2D2110", text_color="#F59E0B")
            elif state in ("CAPTURING", "REFINING", "VERIFYING_TARGET"):
                self._status_pill.configure(text="● Refining...", fg_color="#1E1B4B", text_color="#38BDF8")
            else:
                self._status_pill.configure(text="● Active", fg_color="#14291E", text_color="#22C55E")

        if self._pause_btn is not None and self._pause_btn.winfo_exists():
            self._pause_btn.configure(text="Resume Hotkeys" if state == "PAUSED" else "Pause Hotkeys")

        snap = self.session_stats.snapshot()
        if self._stat_labels:
            self._stat_labels["refinements"].configure(
                text=f"{snap.succeeded} ({snap.aborted_to_fallback} fb)"
            )
            self._stat_labels["latency"].configure(text=f"{snap.avg_latency_ms:.0f} ms")
            total_tok = snap.total_prompt_tokens + snap.total_output_tokens
            self._stat_labels["tokens"].configure(text=f"{total_tok:,}")
            self._stat_labels["cost"].configure(text=f"${snap.estimated_cost_usd:.4f}")

    def _schedule_refresh(self) -> None:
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
        self._set_feedback("Querying Gemini API for available models...", "#38BDF8")

        def _worker() -> None:
            try:
                models = self._on_list_models()
                if not models:
                    self._root.after(0, lambda: self._set_feedback("No Gemini models returned.", "#F59E0B"))
                    return
                merged = list(dict.fromkeys([self._model_var.get(), *models]))

                def _apply() -> None:
                    if self._model_combo is not None and self._model_combo.winfo_exists():
                        self._model_combo.configure(values=merged)
                    self._set_feedback(f"Loaded {len(models)} models from your Gemini API key.", "#22C55E")

                self._root.after(0, _apply)
            except Exception as exc:
                self._root.after(0, lambda: self._set_feedback(f"Model refresh failed: {exc}", "#EF4444"))

        threading.Thread(target=_worker, daemon=True).start()

    def _save_model_settings(self) -> None:
        try:
            new_cfg = copy.deepcopy(self.config)
            new_cfg.model = self._model_var.get().strip()
            new_cfg.thinking_level = self._thinking_var.get().strip().lower()
            new_cfg.temperature = round(float(self._temp_var.get()), 2)
            new_cfg.validate()
            self._on_apply_config(new_cfg)
            self.config = new_cfg
            self._set_feedback(
                f"Applied model={new_cfg.model}, thinking={new_cfg.thinking_level}, temp={new_cfg.temperature:.2f}.",
                "#22C55E",
            )
        except Exception as exc:
            self._set_feedback(f"Could not save model settings: {exc}", "#EF4444")

    def _reset_stats(self) -> None:
        self.session_stats.reset()
        self._refresh_live_metrics()
        self._set_feedback("Session statistics reset.", "#38BDF8")

    # Modes handlers
    def _refresh_mode_selector(self) -> None:
        mode_ids = list(self.config.modes.keys())
        if self._selected_mode_id not in self.config.modes:
            self._selected_mode_id = mode_ids[0]
        if self._mode_selector is not None and self._mode_selector.winfo_exists():
            self._mode_selector.configure(values=mode_ids)
            self._mode_selector.set(self._selected_mode_id)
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
        raw_id = self._new_mode_id_var.get().strip().lower()
        clean_id = re.sub(r"[^a-z0-9_-]+", "_", raw_id).strip("_")
        if not clean_id:
            self._set_feedback("Enter a valid custom mode ID (letters/numbers).", "#F59E0B")
            return
        if clean_id in self.config.modes:
            self._set_feedback(f"Mode '{clean_id}' already exists.", "#F59E0B")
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
        self._on_apply_config(new_cfg)
        self.config = new_cfg
        self._new_mode_id_var.set("")
        self._selected_mode_id = clean_id
        self._refresh_mode_selector()
        self._set_feedback(f"Created custom mode '{clean_id}'. Edit its prompt and hotkey below.", "#22C55E")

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
            self._set_feedback(f"Saved mode '{label}' and reloaded hotkeys.", "#22C55E")
        except Exception as exc:
            self._set_feedback(f"Could not save mode: {exc}", "#EF4444")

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
        self._set_feedback(f"Deleted custom mode '{mode_id}'.", "#38BDF8")

    def _reset_builtin_mode(self) -> None:
        mode_id = self._selected_mode_id
        defaults = default_modes()
        if mode_id not in defaults:
            self._set_feedback("Reset is only available for built-in General / Coding modes.", "#F59E0B")
            return
        new_cfg = copy.deepcopy(self.config)
        new_cfg.modes[mode_id] = defaults[mode_id]
        self._on_apply_config(new_cfg)
        self.config = new_cfg
        self._load_mode_into_editor(mode_id)
        self._set_feedback(f"Reset '{mode_id}' system prompt to default.", "#22C55E")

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
            self._set_feedback("Saved settings and hot-reloaded global hotkeys.", "#22C55E")
        except Exception as exc:
            self._set_feedback(f"Invalid setting: {exc}", "#EF4444")

    # Safety & credentials handlers
    def _refresh_security_labels(self) -> None:
        if self._key_status_lbl is not None and self._key_status_lbl.winfo_exists():
            has_key = self.credential_manager.has_api_key()
            privacy = "Accepted" if self.config.privacy_notice_accepted else "Pending"
            self._key_status_lbl.configure(
                text=f"API Key: {'Configured in Windows Vault' if has_key else 'Not Configured'}   •   Privacy Notice: {privacy}",
                text_color="#22C55E" if has_key else "#F59E0B",
            )
        if self._shortcut_status_lbl is not None and self._shortcut_status_lbl.winfo_exists():
            sm = "Installed" if self._is_start_menu_installed() else "Not installed"
            dk = "Installed" if self._is_desktop_installed() else "Not installed"
            self._shortcut_status_lbl.configure(
                text=f"Start Menu ({self.config.hotkeys.activate_app}): {sm}   •   Desktop Icon: {dk}"
            )

    def _save_api_key(self) -> None:
        key = self._new_key_var.get().strip()
        if not key:
            self._set_feedback("Enter an API key first.", "#F59E0B")
            return
        try:
            self.credential_manager.set_api_key(key)
            self._new_key_var.set("")
            self._refresh_security_labels()
            self._set_feedback("Saved Gemini API key in Windows Credential Manager.", "#22C55E")
        except Exception as exc:
            self._set_feedback(f"Could not save key: {exc}", "#EF4444")

    def _delete_api_key(self) -> None:
        try:
            removed = self.credential_manager.delete_api_key()
            self._refresh_security_labels()
            self._set_feedback(
                "Removed API key from Windows Credential Manager." if removed else "No stored API key.",
                "#38BDF8",
            )
        except Exception as exc:
            self._set_feedback(f"Could not remove key: {exc}", "#EF4444")

    def _refresh_allowlist_ui(self) -> None:
        if self._allowlist_frame is None or not self._allowlist_frame.winfo_exists():
            return
        for child in self._allowlist_frame.winfo_children():
            child.destroy()
        if not self.config.auto_select_allowlist:
            ctk.CTkLabel(
                self._allowlist_frame,
                text="Allowlist is empty (Ctrl+A will never run automatically).",
                text_color=_TEXT_MUTED,
                font=ctk.CTkFont(size=11),
            ).pack(anchor="w", padx=12, pady=8)
            return
        for app_name in self.config.auto_select_allowlist:
            row = ctk.CTkFrame(self._allowlist_frame, fg_color="transparent")
            row.pack(fill="x", padx=10, pady=3)
            ctk.CTkLabel(row, text=app_name, font=ctk.CTkFont(family="Consolas", size=12)).pack(
                side="left"
            )
            ctk.CTkButton(
                row,
                text="Remove",
                width=70,
                height=24,
                fg_color="#7F1D1D",
                hover_color="#991B1B",
                command=lambda name=app_name: self._remove_allowlist_app(name),
            ).pack(side="right")

    def _save_allowlist_settings(self) -> None:
        new_cfg = copy.deepcopy(self.config)
        new_cfg.auto_select_enabled = bool(self._auto_select_var.get())
        self._on_apply_config(new_cfg)
        self.config = new_cfg
        self._set_feedback(
            f"Opt-in Ctrl+A fallback {'enabled' if new_cfg.auto_select_enabled else 'disabled'}.",
            "#22C55E",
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
        self._set_feedback(f"Added '{exe}' to opt-in Ctrl+A allowlist.", "#22C55E")

    def _remove_allowlist_app(self, app_name: str) -> None:
        new_cfg = copy.deepcopy(self.config)
        new_cfg.auto_select_allowlist = [
            x for x in new_cfg.auto_select_allowlist if x.lower() != app_name.lower()
        ]
        self._on_apply_config(new_cfg)
        self.config = new_cfg
        self._refresh_allowlist_ui()
        self._set_feedback(f"Removed '{app_name}' from allowlist.", "#38BDF8")

    def _handle_shortcut_action(self, install: bool) -> None:
        try:
            msg = self._on_install_shortcuts(True) if install else self._on_uninstall_shortcuts(True)
            self._refresh_security_labels()
            self._set_feedback(msg, "#22C55E" if install else "#38BDF8")
        except Exception as exc:
            self._set_feedback(f"Shortcut action failed: {exc}", "#EF4444")
