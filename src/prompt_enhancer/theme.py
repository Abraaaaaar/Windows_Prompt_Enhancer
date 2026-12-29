"""Layered charcoal surfaces and optional Windows 11 title-bar materials."""

from __future__ import annotations

import ctypes
import tkinter as tk
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Dict, Tuple


@dataclass(frozen=True)
class ColorTokens:
    # Opaque client surfaces stay legible independently of the desktop backdrop.
    bg_canvas: str = "#0D1016"
    bg_sidebar: str = "#141821"
    bg_titlebar: str = "#141821"
    bg_topbar: str = "#12161E"
    bg_surface: str = "#181D27"
    bg_surface_raised: str = "#1E1E24"
    bg_surface_hover: str = "#26262E"
    bg_input: str = "#040406"
    bg_toast: str = "#191F2B"

    bg_metric: str = "#1C2331"
    bg_keycap: str = "#252E3E"
    keycap_edge: str = "#485871"
    glass_edge: str = "#414F65"
    highlight: str = "#A9C5FF"

    # Crisp 1px neutral zinc hairlines
    border_subtle: str = "#222228"
    surface_edge: str = "#2D3544"
    border_default: str = "#2C2C35"
    border_strong: str = "#3E3E4A"

    # High-contrast neutral text ramp
    text_primary: str = "#FAFAFA"
    text_secondary: str = "#C4C4CC"
    text_muted: str = "#A2ADC1"
    text_disabled: str = "#52525C"

    # Monochrome Antigravity primary action (crisp white pill, pitch-black ink)
    accent: str = "#FFFFFF"
    accent_hover: str = "#E4E4E7"
    accent_text: str = "#000000"
    accent_subtle: str = "#222229"
    accent_border: str = "#3A3A44"

    # Neutral secondary buttons
    btn_secondary: str = "#111115"
    btn_secondary_hover: str = "#1B1B22"

    # Restrained dark-tinted destructive button
    btn_danger_bg: str = "#1A0B0D"
    btn_danger_hover: str = "#2B1115"
    btn_danger_border: str = "#471C22"
    btn_danger_text: str = "#FCA5A5"

    # Semantic status colors (restrained against dark surfaces)
    info: str = "#E4E4E7"
    info_bg: str = "#121216"
    info_border: str = "#2E2E36"

    success: str = "#34D399"
    success_bg: str = "#081C15"
    success_border: str = "#143D2E"

    warning: str = "#FBBF24"
    warning_bg: str = "#1C1608"
    warning_border: str = "#3D2E10"

    error: str = "#F87171"
    error_bg: str = "#1C0B0D"
    error_border: str = "#451A20"


@dataclass(frozen=True)
class SpacingTokens:
    xs: int = 4
    sm: int = 8
    md: int = 12
    lg: int = 16
    xl: int = 20
    xxl: int = 24


@dataclass(frozen=True)
class RadiusTokens:
    xs: int = 4
    sm: int = 6
    md: int = 10
    lg: int = 12
    pill: int = 14


@dataclass(frozen=True)
class TypographyTokens:
    content_family: str = "Inter"
    sans_family: str = "Segoe UI"
    mono_family: str = "Consolas"
    size_page_title: int = 19
    size_section: int = 13
    size_metric: int = 20
    size_body: int = 13
    size_label: int = 12
    size_caption: int = 11
    size_mono: int = 12
    size_toast: int = 10


COLORS = ColorTokens()
SPACING = SpacingTokens()
RADIUS = RadiusTokens()
TYPOGRAPHY = TypographyTokens()


@cache
def content_family() -> str:
    """Register the bundled static 400 face for this process only, once per launch."""
    path = Path(__file__).with_name("fonts") / "Inter-Regular.ttf"
    try:
        if path.is_file() and ctypes.windll.gdi32.AddFontResourceExW(str(path), 0x10, None):
            return TYPOGRAPHY.content_family
    except (AttributeError, OSError):
        pass
    return TYPOGRAPHY.sans_family

# Semantic lookup for toast rendering: (bg, border, indicator_fg, text_fg)
SEMANTIC_STYLES: Dict[str, Tuple[str, str, str, str]] = {
    "info": (COLORS.bg_toast, COLORS.border_default, COLORS.accent, COLORS.text_primary),
    "success": (COLORS.bg_toast, COLORS.success_border, COLORS.success, COLORS.text_primary),
    "warning": (COLORS.bg_toast, COLORS.warning_border, COLORS.warning, COLORS.text_primary),
    "error": (COLORS.bg_toast, COLORS.error_border, COLORS.error, COLORS.text_primary),
}

PILL_STYLES: Dict[str, Tuple[str, str, str]] = {
    "active": (COLORS.success_bg, COLORS.success_border, COLORS.success),
    "refining": (COLORS.info_bg, COLORS.info_border, COLORS.accent),
    "paused": (COLORS.warning_bg, COLORS.warning_border, COLORS.warning),
    "error": (COLORS.error_bg, COLORS.error_border, COLORS.error),
}

# Windows 11 DWM attributes for dark titlebar & rounded toasts
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36
DWMWCP_ROUND = 2
DWMWCP_ROUNDSMALL = 3


def _hex_to_colorref(hex_color: str) -> int:
    """Convert `#RRGGBB` to Win32 COLORREF (`0x00BBGGRR`)."""
    cleaned = hex_color.lstrip("#")
    r = int(cleaned[0:2], 16)
    g = int(cleaned[2:4], 16)
    b = int(cleaned[4:6], 16)
    return (b << 16) | (g << 8) | r


def glass_enabled() -> bool:
    """Only opt in when Windows reports normal contrast and transparency enabled."""
    try:
        import winreg

        class HighContrast(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint), ("flags", ctypes.c_uint),
                        ("scheme", ctypes.c_wchar_p)]

        state = HighContrast()
        state.size = ctypes.sizeof(state)
        if not ctypes.windll.user32.SystemParametersInfoW(
            0x0042, state.size, ctypes.byref(state), 0  # SPI_GETHIGHCONTRAST
        ) or state.flags & 1:
            return False
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            return winreg.QueryValueEx(key, "EnableTransparency")[0] == 1
    except (ImportError, AttributeError, OSError):
        return False


def _apply_backdrop(dwmapi, hwnd: int, dialog: bool) -> bool:
    # DWMWA_SYSTEMBACKDROP_TYPE: main window (Mica), transient (Acrylic), none.
    enabled = glass_enabled()
    kind = ctypes.c_int((3 if dialog else 2) if enabled else 1)
    try:
        status = dwmapi.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(kind), ctypes.sizeof(kind))
        return enabled and status == 0
    except (AttributeError, OSError):
        return False


def apply_dwm_dark_titlebar(window: tk.Misc, *, dialog: bool = False) -> None:
    """Keep opaque Tk content; let DWM composite only the native frame."""
    try:
        window.update_idletasks()
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        hwnd = user32.GetParent(window.winfo_id()) or window.winfo_id()

        dark = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dark), ctypes.sizeof(dark)
        )
        glass = _apply_backdrop(dwmapi, hwnd, dialog)
        # DWMWA_COLOR_DEFAULT releases the custom caption fill to the compositor.
        caption = ctypes.c_uint32(0xFFFFFFFF if glass else _hex_to_colorref(COLORS.bg_titlebar))
        dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_CAPTION_COLOR, ctypes.byref(caption), ctypes.sizeof(caption)
        )
        text_col = ctypes.c_uint32(_hex_to_colorref(COLORS.text_secondary))
        dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_TEXT_COLOR, ctypes.byref(text_col), ctypes.sizeof(text_col)
        )
        border = ctypes.c_uint32(_hex_to_colorref(COLORS.border_subtle))
        dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_BORDER_COLOR, ctypes.byref(border), ctypes.sizeof(border)
        )
    except Exception:
        pass


def apply_dwm_rounded_toast(window: tk.Misc, border_hex: str) -> None:
    """Apply native Windows 11 anti-aliased rounded corners & hairline border to a toast."""
    try:
        window.update_idletasks()
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        hwnd = user32.GetParent(window.winfo_id()) or window.winfo_id()
        pref = ctypes.c_int(DWMWCP_ROUNDSMALL)
        dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref)
        )
        border = ctypes.c_uint32(_hex_to_colorref(border_hex))
        dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_BORDER_COLOR, ctypes.byref(border), ctypes.sizeof(border)
        )
    except Exception:
        pass
