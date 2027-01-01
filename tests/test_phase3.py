"""Phase 3 tests: System tray UI, frozen-exe launcher, PyInstaller config, and opt-in Ctrl+A."""

from __future__ import annotations

from pathlib import Path
from typing import List

import pytest

from prompt_enhancer.config import AppConfig
from prompt_enhancer.launcher import (
    install_launcher_shortcut,
    parse_windows_shortcut_hotkey,
    read_launcher_shortcut_hotkey,
    resolve_launch_target,
)
from prompt_enhancer.llm_client import EnhancementResult
from prompt_enhancer.pipeline import PipelineState, RefinementPipeline
from prompt_enhancer.tray import TrayController, create_tray_icon_image, save_app_ico
from prompt_enhancer.undo import UndoManager
from prompt_enhancer.window_inspector import EditSelection
from tests.test_phase1_phase2 import (
    FakeClipboard,
    FakeLLMEngine,
    FakePresenter,
    FakeWindowInspector,
    _make_target,
)


@pytest.mark.parametrize("case", [
    "normal", "password", "readonly", "disabled", "masked", "browser", "timeout", "wrong_pid",
])
def test_auto_select_native_field_checks(monkeypatch, case):
    from types import SimpleNamespace
    from prompt_enhancer import window_inspector as native

    target = _make_target()
    inspector = object.__new__(native.WindowInspector)
    monkeypatch.setattr(inspector, "is_same_foreground", lambda _: True)

    def focus(thread, pointer):
        pointer._obj.active = target.hwnd
        pointer._obj.focus = 303
        return True

    def message(hwnd, code, *args):
        return (case != "timeout", {0xD2: int(case == "masked"), 0x0E: 8, 0xB0: 0}[code])

    style = {"password": 0x20, "readonly": 0x800, "disabled": 0x08000000}.get(case, 0)
    monkeypatch.setattr(native, "_user32", SimpleNamespace(GetGUIThreadInfo=focus))
    monkeypatch.setattr(native.win32process, "GetWindowThreadProcessId",
                        lambda _: (1, 999 if case == "wrong_pid" else target.pid))
    monkeypatch.setattr(native.win32gui, "GetClassName", lambda _: "Chrome" if case == "browser" else "Edit")
    monkeypatch.setattr(native.win32gui, "GetWindowLong", lambda *_: style)
    monkeypatch.setattr(native.win32gui, "SendMessageTimeout", message)
    assert inspector.edit_selection(target) == (EditSelection(303, 0, 0, 8) if case == "normal" else None)
    if case in {"password", "readonly", "disabled", "masked", "timeout"}:
        assert inspector.edit_selection(target, strict=True).length < 0


class SelectAllTrackingInspector(FakeWindowInspector):
    """Extends FakeWindowInspector with opt-in Ctrl+A tracking."""

    def __init__(self, clipboard: FakeClipboard, target, whole_field_text: str = "") -> None:
        super().__init__(clipboard, target)
        self.whole_field_text = whole_field_text
        self.select_all_count = 0
        self.empty_selection = False

    def edit_selection(self, target, *, strict=False):
        if not self.empty_selection:
            return None
        n = len(self.whole_field_text)
        return EditSelection(42, 0, n if self.select_all_count else 0, n)

    def send_select_all(self, *, guard=None) -> int:
        if guard and not guard():
            return 0
        self.select_all_count += 1
        if self.whole_field_text:
            self.copy_responses.insert(0, self.whole_field_text)
        return 4


def _make_phase3_pipeline(
    app_name: str = "notepad.exe",
    auto_select_enabled: bool = False,
    allowlist: List[str] | None = None,
    whole_field_text: str = "whole field draft text",
    state_events: List[PipelineState] | None = None,
):
    cfg = AppConfig(
        privacy_notice_accepted=True,
        auto_select_enabled=auto_select_enabled,
        auto_select_allowlist=allowlist or [],
    )
    cb = FakeClipboard("Existing user clipboard")
    wi = SelectAllTrackingInspector(cb, _make_target(app=app_name), whole_field_text=whole_field_text)
    llm = FakeLLMEngine(
        cfg,
        lambda draft, mode: EnhancementResult(
            refined_text=f"Refined({mode}): {draft}",
            mode_id=mode,
            model=cfg.model,
            latency_ms=120.0,
        ),
    )
    undo = UndoManager()
    presenter = FakePresenter()
    pipeline = RefinementPipeline(
        config=cfg,
        clipboard=cb,  # type: ignore[arg-type]
        window_inspector=wi,  # type: ignore[arg-type]
        llm_engine=llm,  # type: ignore[arg-type]
        undo_manager=undo,
        presenter=presenter,
        paste_settle_seconds=0.0,
        on_state_change=(state_events.append if state_events is not None else None),
    )
    pipeline.initialize(has_api_key=True)
    return pipeline, cfg, cb, wi, llm, undo, presenter


# ---------------------------------------------------------------------------
# Phase 3: Opt-In Per-Application Auto-Select (Ctrl+A) Safety Gates
# ---------------------------------------------------------------------------


def test_auto_select_disabled_by_default_never_sends_ctrl_a() -> None:
    pipeline, _, cb, wi, llm, _, _ = _make_phase3_pipeline(
        app_name="notepad.exe",
        auto_select_enabled=False,
        allowlist=["notepad.exe"],
    )
    wi.copy_responses = [None]

    outcome = pipeline.refine_selection("general")
    assert outcome.status == "capture_failed"
    assert wi.select_all_count == 0
    assert len(llm.calls) == 0
    assert cb.read_unicode_text() == "Existing user clipboard"


def test_auto_select_blocks_non_allowlisted_app() -> None:
    pipeline, _, _, wi, llm, _, _ = _make_phase3_pipeline(
        app_name="Code.exe",
        auto_select_enabled=True,
        allowlist=["notepad.exe"],
    )
    wi.copy_responses = [None]

    outcome = pipeline.refine_selection("coding")
    assert outcome.status == "capture_failed"
    assert wi.select_all_count == 0
    assert len(llm.calls) == 0


def test_auto_select_works_only_for_allowlisted_app_when_empty_and_skips_when_highlighted() -> None:
    # 1. Explicit selection present -> must NOT send Ctrl+A even for allowlisted app
    pipeline, _, _, wi, _, _, _ = _make_phase3_pipeline(
        app_name="Notepad.exe",
        auto_select_enabled=True,
        allowlist=["notepad.exe"],
        whole_field_text="ENTIRE DOCUMENT",
    )
    wi.copy_responses = ["only highlighted sentence"]
    outcome = pipeline.refine_selection("general")
    assert outcome.status == "replaced"
    assert wi.select_all_count == 0
    assert wi.paste_history == ["Refined(general): only highlighted sentence"]

    # 2. Native empty selection and per-operation approval are both required.
    wi.empty_selection = True
    wi.copy_responses = ["ENTIRE DOCUMENT"]  # Independent pre-paste recheck.
    pipeline.presenter.confirm_auto_select = lambda app, size, closing: True
    outcome2 = pipeline.refine_selection("general")
    assert outcome2.status == "replaced"
    assert wi.select_all_count == 1
    assert wi.paste_history[-1] == "Refined(general): ENTIRE DOCUMENT"

    # 3. Undo NEVER triggers Ctrl+A even when app is allowlisted
    wi.copy_responses = [None]
    undo_res = pipeline.trigger_undo()
    assert undo_res.status == "undo_text_mismatch"
    assert wi.select_all_count == 1  # unchanged!


@pytest.mark.parametrize("case", [
    "unknown", "selected_timeout", "cancel", "consent", "disable", "unlist",
    "clipboard", "shutdown", "focus", "changed_length", "too_long", "field_swap",
])
def test_auto_select_fails_closed(case):
    p, cfg, cb, wi, llm, _, presenter = _make_phase3_pipeline(
        auto_select_enabled=True, allowlist=["notepad.exe"], whole_field_text="draft"
    )
    wi.empty_selection = case != "unknown"
    prompts = []
    if case == "selected_timeout":
        wi.edit_selection = lambda target, **kw: EditSelection(42, 0, 3, 5)
    if case == "too_long":
        cfg.max_input_length = 3

    def confirm(app, length, closing):
        prompts.append((app, length))
        if case == "consent":
            cfg.privacy_notice_accepted = False
        elif case == "disable":
            cfg.auto_select_enabled = False
        elif case == "unlist":
            cfg.auto_select_allowlist.clear()
        elif case == "clipboard":
            cb.simulate_external_copy("new clipboard")
        elif case == "shutdown":
            p.begin_shutdown()
        elif case == "focus":
            wi.current_target = _make_target(hwnd=44)
        elif case == "changed_length":
            wi.whole_field_text = "changed"
        elif case == "field_swap":
            wi.edit_selection = lambda target: EditSelection(55, 0, 0, 5)
        return case != "cancel"

    presenter.confirm_auto_select = confirm
    assert p.refine_selection("general").status == "capture_failed"
    assert not llm.calls and not wi.paste_history and not wi.select_all_count
    assert prompts == ([] if case in {"unknown", "selected_timeout", "too_long"}
                       else [("notepad.exe", 5)])
    assert cb.read_unicode_text() == ("new clipboard" if case == "clipboard" else "Existing user clipboard")


def test_malformed_auto_select_settings_are_not_consent():
    cfg = AppConfig.from_dict({"auto_select_enabled": "false", "auto_select_allowlist": {"browser.exe": 1}})
    assert not cfg.auto_select_enabled and not cfg.auto_select_allowlist


# ---------------------------------------------------------------------------
# Phase 3: System Tray Icons, State Sync & Menu Labels
# ---------------------------------------------------------------------------


def test_tray_icon_rendering_and_ico_export(tmp_path: Path) -> None:
    for state in ("active", "refining", "paused"):
        img = create_tray_icon_image(state=state, size=64)
        assert img.size == (64, 64)
        assert img.mode == "RGBA"

    ico_path = tmp_path / "test_app.ico"
    saved = save_app_ico(ico_path)
    assert saved == ico_path
    assert ico_path.exists()
    assert ico_path.stat().st_size > 0


def test_tray_controller_state_transitions_and_dynamic_labels(monkeypatch) -> None:
    state_flags = {"paused": False, "installed": False}
    tray = TrayController(
        model_name="gemini-3.5-flash-lite",
        activate_hotkey="ctrl+alt+o",
        quit_hotkey="ctrl+alt+q",
        on_toggle_pause=lambda: None,
        on_open_setup=lambda: None,
        on_open_config=lambda: None,
        on_toggle_launcher=lambda: None,
        on_quit=lambda: None,
        is_paused=lambda: state_flags["paused"],
        is_launcher_installed=lambda: state_flags["installed"],
    )

    assert tray._pause_label() == "Pause Hotkeys"
    assert "Install Start Menu Hotkey" in tray._launcher_label()
    assert "Active" in tray._status_text()

    from unittest.mock import Mock
    tray._icon = Mock()
    tray.update_state("CAPTURING")
    tray.update_state("REFINING")
    tray.update_state("VERIFYING_TARGET")
    tray._icon.update_menu.assert_called_once()
    assert "Refining" in tray._status_text()

    state_flags["paused"] = True
    state_flags["installed"] = True
    tray.update_state("PAUSED")
    assert "Paused" in tray._status_text()
    assert tray._pause_label() == "Resume Hotkeys"
    assert "Remove Start Menu Hotkey" in tray._launcher_label()
    assert any("Start Menu Hotkey" in str(item.text) for item in tray._build_menu())
    monkeypatch.setattr("prompt_enhancer.tray.package_family", lambda: "Local.Test")
    assert not any("Start Menu Hotkey" in str(item.text) for item in tray._build_menu())


def test_pipeline_emits_state_callbacks_for_tray_sync() -> None:
    events: List[PipelineState] = []
    pipeline, _, _, wi, _, _, _ = _make_phase3_pipeline(state_events=events)
    wi.copy_responses = ["test draft"]

    pipeline.refine_selection("general")
    pipeline.toggle_pause()
    pipeline.activate(debounce_seconds=0.0)

    assert PipelineState.CAPTURING in events
    assert PipelineState.REFINING in events
    assert PipelineState.VERIFYING_TARGET in events
    assert PipelineState.PAUSED in events
    assert events[-1] == PipelineState.IDLE


# ---------------------------------------------------------------------------
# Phase 3: Frozen PyInstaller Exe Launcher & Build Script Verification
# ---------------------------------------------------------------------------


def test_launcher_resolves_frozen_exe_vs_python_source(tmp_path: Path) -> None:
    fake_exe = tmp_path / "WindowsPromptEnhancer.exe"
    fake_exe.write_bytes(b"MZ")
    cfg_path = tmp_path / "custom.json"

    exe_target, exe_args = resolve_launch_target(
        executable=fake_exe, config_path=None, frozen=True
    )
    assert exe_target == fake_exe
    assert exe_args == ""

    exe_target2, exe_args2 = resolve_launch_target(
        executable=fake_exe, config_path=cfg_path, frozen=True
    )
    assert exe_target2 == fake_exe
    assert f'--config "{cfg_path}"' == exe_args2

    lnk_path = tmp_path / "Frozen.lnk"
    ico_path = save_app_ico(tmp_path / "custom.ico")
    install_launcher_shortcut(
        hotkey_combo="ctrl+alt+o",
        shortcut_path=lnk_path,
        pythonw_path=fake_exe,
        frozen=True,
        icon_path=ico_path,
    )
    assert read_launcher_shortcut_hotkey(lnk_path) == parse_windows_shortcut_hotkey("ctrl+alt+o")

    # Desktop shortcut variant (no duplicate hotkey, custom icon)
    desk_lnk = tmp_path / "Desktop.lnk"
    install_launcher_shortcut(
        hotkey_combo=None,
        shortcut_path=desk_lnk,
        icon_path=ico_path,
    )
    assert desk_lnk.exists()
    assert read_launcher_shortcut_hotkey(desk_lnk) == 0


def test_pyinstaller_build_command_contains_required_hidden_imports(tmp_path: Path) -> None:
    from scripts.build_exe import HIDDEN_IMPORTS, build_pyinstaller_command

    cmd = build_pyinstaller_command(onedir=False, console=False, icon_path=tmp_path / "app.ico")
    assert "--onefile" in cmd
    assert "--noconsole" in cmd
    assert "customtkinter" in cmd
    source, destination = cmd[cmd.index("--add-data") + 1].split(";")
    assert destination == "prompt_enhancer/fonts"
    assert (Path(source) / "Inter-Regular.ttf").is_file()
    assert (Path(source) / "OFL.txt").is_file()
    for hidden in HIDDEN_IMPORTS:
        assert hidden in cmd


# ---------------------------------------------------------------------------
# Desktop Dashboard App: SessionStats, Temperature, Custom Modes & Hot-Reload
# ---------------------------------------------------------------------------


def test_session_stats_tracking_and_reset() -> None:
    from prompt_enhancer.stats import SessionStats

    stats = SessionStats()
    stats.record_success(latency_ms=1000.0, prompt_tokens=200, output_tokens=100, fallback=False)
    stats.record_success(latency_ms=2000.0, prompt_tokens=300, output_tokens=200, fallback=True)
    stats.record_failure()
    stats.record_undo()

    snap = stats.snapshot()
    assert snap.total_requests == 3
    assert snap.succeeded == 1
    assert snap.aborted_to_fallback == 1
    assert snap.failed == 1
    assert snap.undo_restored == 1
    assert snap.avg_latency_ms == 1500.0
    assert snap.total_prompt_tokens == 500
    assert snap.total_output_tokens == 300
    assert snap.estimated_cost_usd > 0

    stats.reset()
    assert stats.snapshot().total_requests == 0


def test_config_temperature_and_custom_mode_hotkey_roundtrip(tmp_path: Path) -> None:
    import pytest
    from prompt_enhancer.config import ModeDefinition, load_config, save_config

    cfg_path = tmp_path / "dash_cfg.json"
    cfg = AppConfig(temperature=0.85)
    cfg.modes["email"] = ModeDefinition(
        id="email",
        label="Email Polish",
        system_prompt="Polish this email draft cleanly.",
        hotkey="ctrl+alt+e",
    )
    save_config(cfg, cfg_path)

    loaded, _ = load_config(cfg_path)
    assert loaded.temperature == 0.85
    assert "email" in loaded.modes
    assert loaded.modes["email"].hotkey == "ctrl+alt+e"

    bad = AppConfig(temperature=2.5)
    with pytest.raises(ValueError, match="temperature"):
        bad.validate()


def test_app_hot_reload_registers_custom_mode_hotkeys(tmp_path: Path) -> None:
    import copy
    from prompt_enhancer.app import PromptEnhancerApp
    from prompt_enhancer.config import ModeDefinition, load_config

    cfg_path = tmp_path / "hotreload_cfg.json"
    cfg, _ = load_config(cfg_path)
    app = PromptEnhancerApp(config=cfg, config_path=cfg_path, enable_tray=False)

    events = {"registered": {}, "starts": 0, "stops": 0}

    class SpyBackend:
        def register(self, bindings) -> None:
            events["registered"] = dict(bindings)

        def start(self) -> None:
            events["starts"] += 1

        def stop(self) -> None:
            events["stops"] += 1

    app.hotkey_backend = SpyBackend()  # type: ignore[assignment]
    app.pipeline = _make_phase3_pipeline()[0]

    updated = copy.deepcopy(cfg)
    updated.temperature = 0.7
    updated.model = "gemini-3.8-flash"
    updated.thinking_level = "low"
    updated.modes["summary"] = ModeDefinition(
        id="summary",
        label="Summary",
        system_prompt="Summarize concisely.",
        hotkey="ctrl+alt+s",
    )
    app.apply_config(updated)

    assert app.config.temperature == 0.7
    assert app.llm_engine.config.model == "gemini-3.8-flash"
    assert app.pipeline.config.thinking_level == "low"
    assert load_config(cfg_path)[0].thinking_level == "low"
    assert app.llm_engine.config.temperature == 0.7
    assert "ctrl+alt+s" in events["registered"]
    assert events["stops"] == 1
    assert events["starts"] == 1


def test_llm_list_available_models_filters_non_text_models() -> None:
    from types import SimpleNamespace
    from prompt_enhancer.llm_client import PromptEnhancementEngine

    class FakeCreds:
        def require_api_key(self) -> str:
            return "dummy-key"

    class FakeClient:
        class models:
            @staticmethod
            def list():
                return [
                    SimpleNamespace(name="models/gemini-3.5-flash-lite"),
                    SimpleNamespace(name="models/gemini-3.8-flash"),
                    SimpleNamespace(name="models/gemini-2.5-flash-image"),
                    SimpleNamespace(name="models/text-embedding-004"),
                ]

    engine = PromptEnhancementEngine(
        config=AppConfig(privacy_notice_accepted=True),
        credential_manager=FakeCreds(),  # type: ignore[arg-type]
        client_factory=lambda _k, _t: FakeClient(),  # type: ignore[arg-type]
    )
    models = engine.list_available_models()
    assert models == ["gemini-3.5-flash-lite", "gemini-3.8-flash"]


def test_taskbar_app_user_model_id_set_on_process_and_shortcut(tmp_path: Path) -> None:
    from prompt_enhancer.launcher import (
        APP_USER_MODEL_ID,
        read_launcher_shortcut_app_id,
        set_process_app_user_model_id,
    )

    assert set_process_app_user_model_id(APP_USER_MODEL_ID) is True

    lnk_path = tmp_path / "TaskbarPinned.lnk"
    ico_path = save_app_ico(tmp_path / "taskbar.ico")
    install_launcher_shortcut(
        hotkey_combo="ctrl+alt+o",
        shortcut_path=lnk_path,
        icon_path=ico_path,
    )
    assert read_launcher_shortcut_app_id(lnk_path) == APP_USER_MODEL_ID


def test_design_system_tokens_and_colorref_conversion() -> None:
    import re
    from dataclasses import asdict
    from prompt_enhancer.theme import (
        COLORS,
        PILL_STYLES,
        RADIUS,
        SEMANTIC_STYLES,
        SPACING,
        TYPOGRAPHY,
        _hex_to_colorref,
    )

    hex_re = re.compile(r"^#[0-9A-Fa-f]{6}$")
    for name, val in asdict(COLORS).items():
        assert hex_re.match(val), f"Invalid hex color token {name}={val}"

    assert COLORS.bg_sidebar == COLORS.bg_titlebar
    assert COLORS.btn_secondary == "#111115"
    assert (RADIUS.sm, RADIUS.md, RADIUS.lg) == (6, 10, 12)
    assert COLORS.accent == "#FFFFFF"
    assert COLORS.accent_text == "#000000"
    assert _hex_to_colorref("#000000") == 0x00000000
    assert _hex_to_colorref("#4F8CFF") == 0x00FF8C4F

    from prompt_enhancer.tray import create_main_logo_image

    assert create_main_logo_image(64).tobytes() == create_tray_icon_image("active", 64).tobytes()
    assert set(SEMANTIC_STYLES.keys()) == {"info", "success", "warning", "error"}
    assert set(PILL_STYLES.keys()) == {"active", "refining", "paused", "error"}
    assert SPACING.xs < SPACING.sm < SPACING.md < SPACING.lg < SPACING.xl < SPACING.xxl
    assert RADIUS.xs < RADIUS.sm < RADIUS.md < RADIUS.lg < RADIUS.pill
    assert TYPOGRAPHY.sans_family == "Segoe UI"
    assert TYPOGRAPHY.mono_family == "Consolas"


def test_surface_hierarchy_and_contrast():
    from prompt_enhancer.theme import COLORS, SEMANTIC_STYLES

    def luminance(color):
        channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in channels]
        return sum(x * y for x, y in zip(linear, (.2126, .7152, .0722)))

    surfaces = (COLORS.bg_canvas, COLORS.bg_topbar, COLORS.bg_sidebar, COLORS.bg_surface, COLORS.bg_metric)
    levels = list(map(luminance, surfaces))
    assert all(a < b for a, b in zip(levels, levels[1:]))
    for fg in (COLORS.text_primary, COLORS.text_secondary, COLORS.text_muted, COLORS.highlight):
        assert (luminance(fg) + .05) / (max(levels) + .05) >= 4.5
    for bg, _, _, fg in SEMANTIC_STYLES.values():
        assert (luminance(fg) + .05) / (luminance(bg) + .05) >= 4.5


def test_native_frame_materials_and_opaque_fallback(monkeypatch):
    from unittest.mock import Mock
    from prompt_enhancer import theme

    dwm = Mock()
    dwm.DwmSetWindowAttribute.return_value = 0
    monkeypatch.setattr(theme, "glass_enabled", lambda: True)
    for dialog, expected in [(False, 2), (True, 3)]:
        assert theme._apply_backdrop(dwm, 1, dialog)
        assert dwm.DwmSetWindowAttribute.call_args.args[2]._obj.value == expected
    dwm.DwmSetWindowAttribute.return_value = -1
    assert not theme._apply_backdrop(dwm, 1, True)
    dwm.DwmSetWindowAttribute.side_effect = OSError("DWM unavailable")
    assert not theme._apply_backdrop(dwm, 1, False)
    dwm.DwmSetWindowAttribute.side_effect = None
    dwm.DwmSetWindowAttribute.return_value = 0
    monkeypatch.setattr(theme, "glass_enabled", lambda: False)
    assert not theme._apply_backdrop(dwm, 1, True)
    assert dwm.DwmSetWindowAttribute.call_args.args[2]._obj.value == 1


def test_private_font_registration_and_fallback(monkeypatch):
    from unittest.mock import Mock
    from prompt_enhancer import theme

    register = Mock(return_value=1)
    monkeypatch.setattr(theme.ctypes.windll.gdi32, "AddFontResourceExW", register)
    resolve = theme.content_family.__wrapped__
    assert resolve() == "Inter"
    assert register.call_args.args[1] == 0x10  # FR_PRIVATE
    register.return_value = 0
    assert resolve() == "Segoe UI"
    register.side_effect = OSError("Font registration blocked")
    assert resolve() == "Segoe UI"


def test_keycap_names_preserve_order_and_special_keys():
    from prompt_enhancer.dashboard import _key_names

    assert _key_names(" Shift + CTRL + f12 ") == ("Shift", "Ctrl", "F12")
    assert _key_names("alt+page down") == ("Alt", "Page Down")
    assert _key_names("ctrl++") == ("ctrl++",)
    assert _key_names("f5") == ("F5",)


@pytest.fixture(scope="module")
def ui_presenter(tmp_path_factory):
    """Keep widgets and Tk images in the same Tcl interpreter."""
    from prompt_enhancer.ui import TkStatusPresenter

    icon = save_app_ico(tmp_path_factory.mktemp("ui") / "presenter.ico")
    presenter = TkStatusPresenter(icon_path=icon)
    try:
        # Resolve Tk's lazy focus.tcl commands before any dialogs or event
        # callbacks run. A missing navigation command must fail setup.
        interp = presenter.root.tk
        for command in ("tk_focusNext", "tk_focusPrev"):
            if not interp.call("info", "commands", command):
                interp.call("auto_load", command)
            assert interp.call("info", "commands", command), command
        yield presenter
    finally:
        presenter.root.destroy()


def test_privacy_setup_needs_both_confirmations(ui_presenter):
    import customtkinter as ctk
    from unittest.mock import Mock

    root = ui_presenter.root
    cfg = AppConfig()
    creds = Mock()
    creds.has_api_key.return_value = True
    results = []

    def descendants(parent):
        for child in parent.winfo_children():
            yield child
            yield from descendants(child)

    def exercise(remaining=40):
        dialog = root.grab_current()
        if remaining and (dialog is None or not dialog.winfo_viewable()):
            root.after(50, exercise, remaining - 1)
            return
        try:
            dialog.update_idletasks()
            widgets = list(descendants(dialog))
            consent, eligible = [w for w in widgets if isinstance(w, ctk.CTkCheckBox)]
            accept = next(w for w in widgets if isinstance(w, ctk.CTkButton)
                          and w.cget("text") == "Accept & Continue")
            results.append(all(w.winfo_ismapped() for w in (consent, eligible, accept)))
            accept.invoke()
            results.append(cfg.privacy_notice_accepted)
            consent.select()
            accept.invoke()
            results.append(cfg.privacy_notice_accepted)
            eligible.select()
            accept.invoke()
        finally:
            if dialog.winfo_exists():
                dialog.destroy()

    root.after(250, exercise)
    assert ui_presenter.show_first_run_setup(cfg, creds)
    assert results == [True, False, False]
    assert cfg.privacy_notice_accepted
    creds.set_api_key.assert_not_called()


def test_shortcut_reference_reflows_without_changing_bindings(tmp_path, ui_presenter):
    import customtkinter as ctk
    from prompt_enhancer.config import load_config, save_config
    from prompt_enhancer.dashboard import ShortcutReference

    cfg = AppConfig()
    cfg.hotkeys.general_mode = "ctrl+alt+shift+f12"
    cfg.hotkeys.coding_mode = "ctrl+shift+enter"
    cfg.hotkeys.undo = "ctrl+alt+backspace"
    cfg.hotkeys.pause_toggle = "ctrl+shift+space"
    original = cfg.to_dict()
    path = save_config(cfg, tmp_path / "test.json")
    loaded, _ = load_config(path)
    root = ctk.CTkToplevel(ui_presenter.root)
    try:
        strip = ShortcutReference(root)
        strip.pack(fill="x")
        strip.sync(loaded.hotkeys)
        assert list(strip.groups) == ["general_mode", "coding_mode", "undo", "pause_toggle"]
        for width, rows in [(980, 1), (550, 2), (300, 4), (980, 1)]:
            root.geometry(f"{width}x220")
            root.update()
            groups = list(strip.groups.values())
            assert len({group.winfo_y() for group in groups}) == rows
            for group in groups:
                assert group.winfo_width() >= group.winfo_reqwidth()
                assert 0 <= group.winfo_x() <= strip.winfo_width() - group.winfo_width()
        for field, labels in strip.keycaps.items():
            assert "+".join(cap.cget("text").lower() for cap in labels) == getattr(cfg.hotkeys, field)
        assert loaded.to_dict() == original
    finally:
        root.destroy()


def test_context_help_navigation_and_wrapping(ui_presenter):
    import customtkinter as ctk
    import tkinter as tk
    from prompt_enhancer.dashboard import ContextHelp

    root = ctk.CTkToplevel(ui_presenter.root)
    try:
        root.geometry("360x240")
        page = ctk.CTkScrollableFrame(root)
        page.pack(fill="both", expand=True)
        previous = tk.Entry(page)
        previous.pack()
        help_item = ContextHelp(page, page, "Temperature", "Lower values reduce variation. " * 3)
        help_item.pack(fill="x")
        root.update()
        button = help_item.trigger
        assert not help_item.detail.winfo_ismapped()
        assert previous.tk_focusNext() == button
        assert button.tk_focusPrev() == previous
        button.focus_force()
        root.update()
        for key in ("<Return>", "<space>"):
            button.event_generate(key)
            root.update()
            assert help_item.detail.winfo_ismapped()
            assert help_item.detail.winfo_reqwidth() <= help_item.winfo_width()
            button.event_generate("<Escape>")
            root.update()
            assert not help_item.detail.winfo_ismapped()
            assert root.focus_get() == button
        button.event_generate("<Enter>")
        button.event_generate("<ButtonPress-1>", x=6, y=6)
        button.event_generate("<ButtonRelease-1>", x=6, y=6)
        root.update()
        assert help_item.expanded
        button.invoke()
        assert not help_item.expanded
    finally:
        root.destroy()


@pytest.mark.parametrize("packaged", [False, True])
def test_real_tk_ui_surfaces_render_without_widget_errors(
    tmp_path: Path, ui_presenter, monkeypatch, packaged
) -> None:
    """Build every real CustomTkinter/Tk UI surface to catch widget attribute errors."""
    from prompt_enhancer.dashboard import DashboardWindow
    from prompt_enhancer.stats import SessionStats

    if packaged:
        monkeypatch.setattr("prompt_enhancer.dashboard.package_family", lambda: "Local.Test")

    class FakeCredMgr:
        def has_api_key(self) -> bool:
            return True

        def set_api_key(self, _k: str) -> None:
            pass

        def delete_api_key(self) -> bool:
            return True

    ico_path = save_app_ico(tmp_path / "ui_smoke.ico")
    presenter = ui_presenter
    try:
        # 1. Floating toasts (Refining pulse + Done)
        presenter._render_toast("Refining (General Mode)...", level="info", duration_ms=0)
        import ctypes
        from prompt_enhancer.ui import GWL_EXSTYLE, WS_EX_NOACTIVATE

        user = ctypes.windll.user32
        hwnd = user.GetAncestor(presenter._toast_win.winfo_id(), 2)
        assert user.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_NOACTIVATE
        assert user.GetForegroundWindow() != hwnd
        presenter._render_toast("Done", level="success", duration_ms=1000)
        presenter._destroy_toast()

        # 2. Manual-insertion fallback dialog
        presenter._render_fallback_dialog("Window focus changed.", "Sample refined prompt.")

        # 3. Full 4-tab Dashboard window
        cfg = AppConfig(privacy_notice_accepted=True)
        stats = SessionStats()
        stats.record_success(latency_ms=850.0, prompt_tokens=100, output_tokens=50)
        state_box = {"val": "IDLE"}
        dash = DashboardWindow(
            root=presenter.root,
            config=cfg,
            config_path=tmp_path / "config.json",
            credential_manager=FakeCredMgr(),  # type: ignore[arg-type]
            session_stats=stats,
            get_pipeline_state=lambda: state_box["val"],
            on_apply_config=lambda _c: None,
            on_toggle_pause=lambda: None,
            on_list_models=lambda: ["gemini-3.5-flash-lite"],
            on_open_config_file=lambda: None,
            on_install_shortcuts=lambda _d: "OK",
            on_uninstall_shortcuts=lambda _d: "OK",
            is_start_menu_installed=lambda: False,
            is_desktop_installed=lambda: False,
            on_quit=lambda: None,
            icon_path=ico_path,
        )
        dash._build_window()
        dash._sync_from_config()
        assert set(dash._pages) == {"model"}
        dash._select_tab("modes")
        editor = dash._mode_prompt_box
        dash._select_tab("model")
        dash._select_tab("modes")
        assert dash._mode_prompt_box is editor
        assert "Detailed Mode" in dash._mode_selector.cget("values")
        dash._mode_selector.cget("command")("Detailed Mode")
        assert dash._selected_mode_id == "coding"
        assert dash._mode_hotkey_var.get() == dash.config.hotkeys.coding_mode
        dash._mode_selector.cget("command")("General Mode")
        from prompt_enhancer.theme import content_family

        for widget in [*dash._stat_labels.values(), dash._temp_value_lbl, dash._topbar_crumb_lbl]:
            face = widget.cget("font")
            assert face.actual("family") == content_family()
            assert face.actual("weight") == "normal"
        assert dash._temp_value_lbl.cget("text") == "0.30"
        assert dash._stat_labels["latency"].cget("text") == "850 ms"
        assert dash._stat_labels["tokens"].cget("text") == "150"
        assert dash._stat_labels["cost"].cget("text") == "$0.0000"
        assert dash._mode_prompt_box.cget("font").actual("family") == "Consolas"
        for field, labels in dash._shortcuts.keycaps.items():
            assert all(cap.cget("font").actual("family") == "Consolas" for cap in labels)
            assert "+".join(cap.cget("text").lower() for cap in labels) == getattr(cfg.hotkeys, field)
        dash._select_tab("hotkeys")
        first = dash._shortcuts.keycaps["general_mode"]
        dash._hk_vars["general_mode"].set("")
        dash._save_hotkeys_settings()
        assert dash._shortcuts.keycaps["general_mode"] is first
        dash._hk_vars["general_mode"].set("ctrl+alt+g")
        dash._save_hotkeys_settings()
        assert [key.cget("text") for key in dash._shortcuts.keycaps["general_mode"]] == ["Ctrl", "Alt", "G"]
        from prompt_enhancer.config import load_config, save_config

        dash._on_apply_config = lambda c: save_config(c, tmp_path / "config.json")
        dash._model_var.set("gemini-3.8-flash")
        dash._model_combo.cget("command")("gemini-3.8-flash")
        assert dash._thinking_menu.cget("values") == ["low", "medium", "high", "default"]
        assert dash._thinking_var.get() == "low"
        assert "adjusted to low" in dash._feedback_lbl.cget("text")
        assert cfg.thinking_level == "minimal"  # pending until Save & Apply
        dash._save_model_settings()
        saved, _ = load_config(tmp_path / "config.json")
        assert (saved.model, saved.thinking_level) == ("gemini-3.8-flash", "low")
        dash._model_var.set(cfg.model)
        dash._update_thinking_options()
        assert "minimal" in dash._thinking_menu.cget("values")
        assert dash._thinking_var.get() == "low"
        dash._model_var.set("new-unverified-model")
        dash._save_model_settings()
        assert dash._thinking_menu.cget("values") == ["default"]
        assert dash.config.thinking_level == "default"
        dash.config = saved
        dash._sync_from_config()
        assert dash._thinking_var.get() == "low"
        assert "minimal" not in dash._thinking_menu.cget("values")
        dash._win.geometry("880x580")
        dash._win.update()
        before = dash.config.to_dict()
        feedback = dash._feedback_lbl.cget("text")
        for tab, topic in (("model", "thinking"), ("model", "temperature"),
                           ("modes", "prompt"), ("hotkeys", "hotkeys"),
                           ("hotkeys", "limits"), ("safety", "shortcuts")):
            dash._select_tab(tab)
            dash._win.update()
            assert not any(h.expanded for h in dash._help.values())
            item = dash._help[topic]
            item.trigger.invoke()
            dash._win.update()
            assert item.detail.winfo_ismapped()
            assert item.detail.winfo_reqwidth() <= item.winfo_width()
            assert item.detail.winfo_rooty() + item.detail.winfo_height() <= dash._feedback_lbl.winfo_rooty()
        assert dash._key_status_lbl.winfo_ismapped()
        assert ("Windows manages" in dash._shortcut_status_lbl.cget("text")) == packaged
        assert "Privacy Notice" in dash._key_status_lbl.cget("text")
        assert dash.config.to_dict() == before
        assert dash._feedback_lbl.cget("text") == feedback
        for tab_id in ("model", "modes", "hotkeys", "safety"):
            dash._select_tab(tab_id)
            for key, button in dash._nav_buttons.items():
                font = button.cget("font")
                assert font.actual("family") == "Segoe UI"
                assert font.actual("weight") == ("bold" if key == tab_id else "normal")
        for st in ("IDLE", "REFINING", "PAUSED"):
            state_box["val"] = st
            dash._refresh_live_metrics()
        dash.destroy()
    finally:
        presenter._destroy_toast()


def test_presenter_worker_notifications_preserve_order_and_shutdown():
    import threading
    import customtkinter as ctk
    from prompt_enhancer.ui import TkStatusPresenter

    interval = ctk.AppearanceModeTracker.update_loop_interval
    presenter = TkStatusPresenter()
    seen = []
    main_thread = threading.get_ident()

    def submit():
        for i in range(50):
            presenter.schedule_callback(lambda i=i: seen.append((i, threading.get_ident())))
        presenter.request_shutdown()

    presenter.schedule_callback(lambda: seen.append((-1, threading.get_ident())))
    worker = threading.Thread(target=submit)
    presenter.root.after(50, worker.start)
    presenter.root.after(5000, presenter.root.quit)
    presenter.run_mainloop()
    worker.join(timeout=1)
    assert not worker.is_alive()
    assert seen == [(i, main_thread) for i in range(-1, 50)]
    assert ctk.AppearanceModeTracker.update_loop_interval == interval
