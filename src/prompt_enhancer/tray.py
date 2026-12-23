"""Phase 3 System Tray Controller (`pystray` + `Pillow`).

Provides:
- Programmatically rendered tray & Windows `.ico` icons (zero fragile asset paths).
- Live visual state updates (`active`, `refining`, `paused`).
- Clean right-click menu: status display, Pause/Resume, Setup (Privacy & API Key),
  Open Config File, Toggle Start Menu Activation Shortcut, and Quit.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable, Optional

from PIL import Image, ImageDraw

logger = logging.getLogger("prompt_enhancer.tray")

_STATE_STYLES = {
    "active": ("#0F172A", "#38BDF8", "#E0F2FE"),
    "refining": ("#1E1B4B", "#F59E0B", "#FEF3C7"),
    "paused": ("#1E293B", "#64748B", "#CBD5E1"),
}


def create_tray_icon_image(state: str = "active", size: int = 64) -> Image.Image:
    """Render a crisp rounded-square spark icon for the Windows system tray or `.ico`."""
    bg_hex, accent_hex, core_hex = _STATE_STYLES.get(state, _STATE_STYLES["active"])
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = max(2, size // 16)
    radius = max(4, size // 5)
    draw.rounded_rectangle(
        [pad, pad, size - pad - 1, size - pad - 1],
        radius=radius,
        fill=bg_hex,
        outline=accent_hex,
        width=max(2, size // 18),
    )

    cx = size / 2.0
    cy = size / 2.0
    outer = size * 0.30
    inner = size * 0.10
    spark_points = [
        (cx, cy - outer),
        (cx + inner, cy - inner),
        (cx + outer, cy),
        (cx + inner, cy + inner),
        (cx, cy + outer),
        (cx - inner, cy + inner),
        (cx - outer, cy),
        (cx - inner, cy - inner),
    ]
    draw.polygon(spark_points, fill=accent_hex)

    # Small inner highlight diamond
    core = size * 0.09
    draw.polygon(
        [(cx, cy - core), (cx + core, cy), (cx, cy + core), (cx - core, cy)],
        fill=core_hex,
    )

    if state == "paused":
        # Overlay crisp pause bars in bottom-right corner
        bar_w = max(2, size // 12)
        bar_h = max(6, size // 4)
        bx = size - pad - bar_w * 3 - 2
        by = size - pad - bar_h - 3
        draw.rectangle([bx, by, bx + bar_w, by + bar_h], fill="#F59E0B")
        draw.rectangle(
            [bx + bar_w * 2, by, bx + bar_w * 3, by + bar_h], fill="#F59E0B"
        )

    return img


def save_app_ico(out_path: Path) -> Path:
    """Save a multi-resolution Windows `.ico` file for PyInstaller `.exe` packaging."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    base = create_tray_icon_image(state="active", size=256)
    base.save(
        out_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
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
            name="WindowsPromptEnhancer",
            icon=create_tray_icon_image(state=self._state, size=64),
            title="Windows Prompt Enhancer — Active",
            menu=self._build_menu(),
        )
        self._icon.run_detached()
        return True

    def update_state(self, pipeline_state: str) -> None:
        """Update tray icon badge, tooltip, and menu labels for the current pipeline state."""
        upper = pipeline_state.upper()
        if upper == "PAUSED":
            visual = "paused"
            tooltip = "Windows Prompt Enhancer — Paused"
        elif upper in ("CAPTURING", "REFINING", "VERIFYING_TARGET"):
            visual = "refining"
            tooltip = "Windows Prompt Enhancer — Refining..."
        else:
            visual = "active"
            tooltip = "Windows Prompt Enhancer — Active"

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
