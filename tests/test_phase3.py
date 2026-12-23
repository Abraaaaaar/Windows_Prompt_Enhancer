"""Phase 3 tests: System tray UI, frozen-exe launcher, PyInstaller config, and opt-in Ctrl+A."""

from __future__ import annotations

from pathlib import Path
from typing import List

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
from tests.test_phase1_phase2 import (
    FakeClipboard,
    FakeLLMEngine,
    FakePresenter,
    FakeWindowInspector,
    _make_target,
)


class SelectAllTrackingInspector(FakeWindowInspector):
    """Extends FakeWindowInspector with opt-in Ctrl+A tracking."""

    def __init__(self, clipboard: FakeClipboard, target, whole_field_text: str = "") -> None:
        super().__init__(clipboard, target)
        self.whole_field_text = whole_field_text
        self.select_all_count = 0

    def send_select_all(self) -> int:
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

    # 2. Empty selection in allowlisted app -> uses opt-in Ctrl+A fallback cleanly
    wi.copy_responses = [None]
    outcome2 = pipeline.refine_selection("general")
    assert outcome2.status == "replaced"
    assert wi.select_all_count == 1
    assert wi.paste_history[-1] == "Refined(general): ENTIRE DOCUMENT"

    # 3. Undo NEVER triggers Ctrl+A even when app is allowlisted
    wi.copy_responses = [None]
    undo_res = pipeline.trigger_undo()
    assert undo_res.status == "undo_text_mismatch"
    assert wi.select_all_count == 1  # unchanged!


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


def test_tray_controller_state_transitions_and_dynamic_labels() -> None:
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

    tray.update_state("REFINING")
    assert "Refining" in tray._status_text()

    state_flags["paused"] = True
    state_flags["installed"] = True
    tray.update_state("PAUSED")
    assert "Paused" in tray._status_text()
    assert tray._pause_label() == "Resume Hotkeys"
    assert "Remove Start Menu Hotkey" in tray._launcher_label()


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
    for hidden in HIDDEN_IMPORTS:
        assert hidden in cmd
