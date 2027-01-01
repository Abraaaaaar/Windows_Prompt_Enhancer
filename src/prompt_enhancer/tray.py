"""System Tray Controller (`pystray` + `Pillow`) aligned with the centralized theme.

Provides:
- 4x supersampled anti-aliased tray & multi-resolution Windows `.ico` icons.
- Live visual state updates (`active`, `refining`, `paused`).
- Clean right-click menu: Open Dashboard (default), status display, Pause/Resume,
  API Key & Privacy Setup, Open Config File, Toggle Start Menu Activation Shortcut,
  and Quit.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Callable, Optional

from PIL import Image, ImageDraw

from prompt_enhancer.theme import COLORS
from prompt_enhancer.package_context import package_family

logger = logging.getLogger("prompt_enhancer.tray")

@lru_cache(maxsize=2)
def _render_prism(size: int) -> Image.Image:
    """Retain the two common renders, never the full decoded artwork."""
    with Image.open(Path(__file__).with_name("prism.png")) as source:
        inset_x = source.width / 15
        inset_y = source.height / 10
        with source.convert("RGBA") as rgba:
            return rgba.resize(
                (size, size), Image.Resampling.LANCZOS,
                box=(inset_x, inset_y, source.width - inset_x, source.height - inset_y),
            )


def create_main_logo_image(size: int = 64) -> Image.Image:
    """Return a fresh icon so tray state badges cannot alter the master."""
    return _render_prism(size).copy()


def create_tray_icon_image(state: str = "active", size: int = 64) -> Image.Image:
    """Render the system tray icon directly from the canonical main app logo.

    Active state matches the main logo pixel-for-pixel; refining/paused keep the
    exact same main logo with a subtle bottom-right status indicator badge.
    """
    if state == "active":
        return create_main_logo_image(size=size)

    scale = 4 if size < 128 else 2
    hi = size * scale
    img = create_main_logo_image(size=hi)
    draw = ImageDraw.Draw(img)
    pad = max(4, hi // 18)
    stroke = max(4, hi // 22)

    if state == "refining":
        badge_r = hi * 0.14
        bx = hi - pad - badge_r * 0.85
        by = hi - pad - badge_r * 0.85
        draw.ellipse(
            [bx - badge_r, by - badge_r, bx + badge_r, by + badge_r],
            fill=COLORS.warning,
            outline=COLORS.bg_canvas,
            width=max(2, stroke // 2),
        )
    elif state == "paused":
        badge_r = hi * 0.17
        bx = hi - pad - badge_r * 0.9
        by = hi - pad - badge_r * 0.9
        draw.ellipse(
            [bx - badge_r, by - badge_r, bx + badge_r, by + badge_r],
            fill=COLORS.warning_bg,
            outline=COLORS.warning,
            width=max(2, stroke // 2),
        )
        bar_w = max(3, int(badge_r * 0.28))
        bar_h = max(8, int(badge_r * 0.85))
        gap = max(2, int(badge_r * 0.22))
        top = int(by - bar_h / 2)
        draw.rectangle([int(bx - gap / 2 - bar_w), top, int(bx - gap / 2), top + bar_h], fill=COLORS.warning)
        draw.rectangle([int(bx + gap / 2), top, int(bx + gap / 2 + bar_w), top + bar_h], fill=COLORS.warning)

    return img.resize((size, size), Image.Resampling.LANCZOS)


def save_app_ico(out_path: Path) -> Path:
    """Save the canonical main app logo as a multi-resolution `.ico` for taskbar & shortcuts."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    base = create_main_logo_image(size=256)
    base.save(
        out_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    try:
        from win32com.shell import shell, shellcon

        shell.SHChangeNotify(shellcon.SHCNE_ASSOCCHANGED, shellcon.SHCNF_IDLIST, None, None)
    except Exception:
        pass
    return out_path


class TrayController:
    """Manages a detached `pystray` system tray icon synchronized with pipeline state."""

    def __init__(
        self,
        model_name: str,
        activate_hotkey: str,
        quit_hotkey: str,
        on_toggle_pause: Callable[[], None],
        on_open_setup: Callable[[], None],
        on_open_config: Callable[[], None],
        on_toggle_launcher: Callable[[], None],
        on_quit: Callable[[], None],
        is_paused: Callable[[], bool],
        is_launcher_installed: Callable[[], bool],
        on_open_dashboard: Optional[Callable[[], None]] = None,
    ) -> None:
        self.model_name = model_name
        self.activate_hotkey = activate_hotkey
        self.quit_hotkey = quit_hotkey
        self._on_open_dashboard = on_open_dashboard
        self._on_toggle_pause = on_toggle_pause
        self._on_open_setup = on_open_setup
        self._on_open_config = on_open_config
        self._on_toggle_launcher = on_toggle_launcher
        self._on_quit = on_quit
        self._is_paused = is_paused
        self._is_launcher_installed = is_launcher_installed
        self._state = "active"
        self._icon = None

    def _status_text(self, _item=None) -> str:
        label = self._state.capitalize()
        return f"Status: {label} ({self.model_name})"

    def _pause_label(self, _item=None) -> str:
        return "Resume Hotkeys" if self._is_paused() else "Pause Hotkeys"

    def _launcher_label(self, _item=None) -> str:
        if self._is_launcher_installed():
            return f"Remove Start Menu Hotkey ({self.activate_hotkey})"
        return f"Install Start Menu Hotkey ({self.activate_hotkey})"

    def _build_menu(self):
        import pystray

        items = []
        if self._on_open_dashboard is not None:
            items.append(
                pystray.MenuItem(
                    "Open Dashboard",
                    lambda _icon, _item: self._on_open_dashboard(),  # type: ignore[misc]
                    default=True,
                )
            )
        items.extend(
            [
                pystray.MenuItem(self._status_text, None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(self._pause_label, lambda _icon, _item: self._on_toggle_pause()),
                pystray.MenuItem(
                    "API Key & Privacy Setup...",
                    lambda _icon, _item: self._on_open_setup(),
                ),
                pystray.MenuItem(
                    "Open config.json",
                    lambda _icon, _item: self._on_open_config(),
                ),
                pystray.MenuItem(
                    self._launcher_label,
                    lambda _icon, _item: self._on_toggle_launcher(),
                    visible=not bool(package_family()),
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    f"Quit ({self.quit_hotkey})",
                    lambda _icon, _item: self._on_quit(),
                ),
            ]
        )
        return pystray.Menu(*items)

    def update_config_labels(self, model_name: str, activate_hotkey: str, quit_hotkey: str) -> None:
        self.model_name = model_name
        self.activate_hotkey = activate_hotkey
        self.quit_hotkey = quit_hotkey
        self.refresh_menu()

    def start(self) -> bool:
        """Start the Windows system tray icon on a background thread."""
        try:
            import pystray
        except Exception as exc:
            logger.warning("System tray unavailable (%s); continuing without tray icon.", exc)
            return False

        self._icon = pystray.Icon(
            name="PromptChord",
            icon=create_tray_icon_image(state=self._state, size=64),
            title="PromptChord — Active",
            menu=self._build_menu(),
        )
        self._icon.run_detached()
        return True

    def update_state(self, pipeline_state: str) -> None:
        """Update tray icon badge, tooltip, and menu labels for the current pipeline state."""
        upper = pipeline_state.upper()
        if upper == "PAUSED":
            visual = "paused"
            tooltip = "PromptChord — Paused"
        elif upper in ("CAPTURING", "REFINING", "VERIFYING_TARGET"):
            visual = "refining"
            tooltip = "PromptChord — Refining..."
        else:
            visual = "active"
            tooltip = "PromptChord — Active"

        # Capture, refinement and verification share one busy indicator.
        if visual == self._state == "refining":
            return
        self._state = visual
        if self._icon is None:
            return
        try:
            self._icon.icon = create_tray_icon_image(state=visual, size=64)
            self._icon.title = tooltip
            self._icon.update_menu()
        except Exception:
            pass

    def refresh_menu(self) -> None:
        if self._icon is None:
            return
        try:
            self._icon.update_menu()
        except Exception:
            pass

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None
