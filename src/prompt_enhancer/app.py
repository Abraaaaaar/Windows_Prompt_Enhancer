"""Application lifecycle and CLI entrypoint for PromptChord."""

from __future__ import annotations

import argparse
import json
import logging
import os
import threading
from pathlib import Path
from typing import List, Optional

from prompt_enhancer.clipboard import TransactionalClipboard
from prompt_enhancer.config import AppConfig, load_config, save_config
from prompt_enhancer.credentials import CredentialManager, configure_safe_logging
from prompt_enhancer.sensitive import SensitiveSettingError
from prompt_enhancer.dashboard import DashboardWindow
from prompt_enhancer.hotkeys import PynputHotkeyBackend, create_hotkey_backend
from prompt_enhancer.launcher import (
    SingleInstanceGuard,
    default_desktop_shortcut_path,
    default_icon_path,
    install_launcher_shortcut,
    is_launcher_shortcut_installed,
    set_process_app_user_model_id,
    uninstall_launcher_shortcut,
)
from prompt_enhancer.llm_client import PromptEnhancementEngine, PromptEnhancerError, load_sdk
from prompt_enhancer.package_context import package_family
from prompt_enhancer.pipeline import PipelineState, RefinementPipeline
from prompt_enhancer.stats import SessionStats
from prompt_enhancer.tray import TrayController, save_app_ico
from prompt_enhancer.ui import TkStatusPresenter
from prompt_enhancer.undo import UndoManager
from prompt_enhancer.window_inspector import WindowInspector, get_process_image_path


class PromptEnhancerApp:
    """Wires all seven architecture components and runs the background utility."""

    def __init__(
        self,
        config: AppConfig,
        config_path: Path,
        explicit_config_path: Optional[Path] = None,
        enable_tray: bool = True,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self._explicit_config_path = explicit_config_path
        self._enable_tray = enable_tray
        self.logger = configure_safe_logging(logging.INFO)
        self._shutdown_started = threading.Lock()
        self.instance_guard = SingleInstanceGuard()
        self.credential_manager = CredentialManager()
        self.clipboard = TransactionalClipboard()
        self.window_inspector = WindowInspector()
        self.llm_engine = PromptEnhancementEngine(config, self.credential_manager)
        self.undo_manager = UndoManager()
        self.session_stats = SessionStats()
        self.presenter: Optional[TkStatusPresenter] = None
        self.dashboard: Optional[DashboardWindow] = None
        self.pipeline: Optional[RefinementPipeline] = None
        self.tray: Optional[TrayController] = None
        self.hotkey_backend = create_hotkey_backend(config.hotkey_backend)

    def _on_pipeline_state_change(self, state: PipelineState) -> None:
        if self.tray is not None:
            self.tray.update_state(state.value)

    def _warm_sdk(self) -> None:
        # Import only. Credentials and network access stay on the request path.
        try:
            load_sdk()
        except PromptEnhancerError:
            self.logger.warning("Gemini SDK warmup failed. Will retry on first use.")

    def _init_ui_and_pipeline(self) -> None:
        set_process_app_user_model_id()
        ico_path: Optional[Path] = None
        try:
            ico_path = save_app_ico(default_icon_path())
        except Exception:
            ico_path = None

        self.presenter = TkStatusPresenter(
            toast_position=self.config.toast_position,
            on_copy_fallback=self._copy_fallback_text,
            icon_path=ico_path,
        )
        self.pipeline = RefinementPipeline(
            config=self.config,
            clipboard=self.clipboard,
            window_inspector=self.window_inspector,
            llm_engine=self.llm_engine,
            undo_manager=self.undo_manager,
            presenter=self.presenter,
            on_state_change=self._on_pipeline_state_change,
            session_stats=self.session_stats,
        )

        self.dashboard = DashboardWindow(
            root=self.presenter.root,
            config=self.config,
            config_path=self.config_path,
            credential_manager=self.credential_manager,
            session_stats=self.session_stats,
            get_pipeline_state=lambda: self.pipeline.state.value if self.pipeline else "IDLE",
            on_apply_config=self.apply_config,
            on_withdraw=self._withdraw_consent,
            on_toggle_pause=lambda: self._dispatch_async(self.pipeline.toggle_pause),  # type: ignore[union-attr]
            on_list_models=self.llm_engine.list_available_models,
            on_open_config_file=self._open_config_file,
            on_install_shortcuts=self._install_shortcuts,
            on_uninstall_shortcuts=self._uninstall_shortcuts,
            is_start_menu_installed=is_launcher_shortcut_installed,
            is_desktop_installed=lambda: is_launcher_shortcut_installed(default_desktop_shortcut_path()),
            on_quit=self.shutdown,
            icon_path=ico_path,
        )
        if self._enable_tray:
            self.tray = TrayController(
                model_name=self.config.model,
                activate_hotkey=self.config.hotkeys.activate_app,
                quit_hotkey=self.config.hotkeys.exit_app,
                on_open_dashboard=self.open_dashboard,
                on_toggle_pause=lambda: self._dispatch_async(self.pipeline.toggle_pause),  # type: ignore[union-attr]
                on_open_setup=self._open_setup_from_tray,
                on_open_config=self._open_config_file,
                on_toggle_launcher=self._toggle_launcher_from_tray,
                on_quit=self.shutdown,
                is_paused=lambda: self.pipeline is not None and self.pipeline.state == PipelineState.PAUSED,
                is_launcher_installed=is_launcher_shortcut_installed,
            )

    def open_dashboard(self) -> None:
        if self.presenter is not None and self.dashboard is not None:
            self.presenter.schedule_callback(self.dashboard.show)

    def _install_shortcuts(self, include_desktop: bool = True) -> str:
        install_launcher_shortcut(
            hotkey_combo=self.config.hotkeys.activate_app,
            config_path=self._explicit_config_path,
        )
        if include_desktop:
            install_launcher_shortcut(
                hotkey_combo=None,
                config_path=self._explicit_config_path,
                shortcut_path=default_desktop_shortcut_path(),
            )
        if self.tray is not None:
            self.tray.refresh_menu()
        return f"Installed Start Menu ({self.config.hotkeys.activate_app}) & Desktop shortcuts."

    def _uninstall_shortcuts(self, include_desktop: bool = True) -> str:
        uninstall_launcher_shortcut()
        if include_desktop:
            uninstall_launcher_shortcut(default_desktop_shortcut_path())
        if self.tray is not None:
            self.tray.refresh_menu()
        return "Removed Start Menu & Desktop shortcuts."

    def apply_config(self, new_config: AppConfig) -> None:
        """Validate, save, and hot-reload runtime config and global hotkeys without restarting."""
        # Only the explicit onboarding flow may grant consent. A dashboard
        # settings copy can predate a withdrawal.
        if not self.config.privacy_notice_accepted:
            new_config.privacy_notice_accepted = False
        new_config.validate()
        if new_config.modes != self.config.modes or new_config.model != self.config.model:
            try:
                stored_key = self.credential_manager.get_api_key()
            except Exception:
                raise ValueError("Cannot verify credentials. Check Windows Credential Manager.") from None
            new_config.check_credentials(stored_key or "")
        save_config(new_config, self.config_path)

        backend_changed = new_config.hotkey_backend != self.config.hotkey_backend
        self.config = new_config
        self.llm_engine.config = new_config
        if self.pipeline is not None:
            self.pipeline.config = new_config
        if self.presenter is not None:
            self.presenter.toast_position = new_config.toast_position

        # Hot-reload global hotkey bindings (including custom modes)
        if self.pipeline is not None:
            try:
                self.hotkey_backend.stop()
            except Exception:
                pass
            if backend_changed:
                self.hotkey_backend = create_hotkey_backend(new_config.hotkey_backend)
            self._register_hotkeys()
            self.hotkey_backend.start()

        if self.tray is not None:
            self.tray.update_config_labels(
                model_name=new_config.model,
                activate_hotkey=new_config.hotkeys.activate_app,
                quit_hotkey=new_config.hotkeys.exit_app,
            )
        self.logger.info(
            "Hot-reloaded config (model=%s, temp=%.2f, backend=%s, modes=%d)",
            new_config.model,
            new_config.temperature,
            new_config.hotkey_backend,
            len(new_config.modes),
        )

    def _withdraw_consent(self) -> None:
        self.config.privacy_notice_accepted = False
        if self.pipeline:
            self.pipeline.withdraw_consent()
        if self.presenter:
            self.presenter.withdraw_consent()

    def _open_setup_from_tray(self) -> None:
        if self.presenter is None:
            return
        self.presenter.schedule_setup_dialog(
            self.config,
            self.credential_manager,
            on_saved=lambda: save_config(self.config, self.config_path),
        )

    def _open_config_file(self) -> None:
        try:
            save_config(self.config, self.config_path)
            os.startfile(str(self.config_path))  # type: ignore[attr-defined]
        except Exception as exc:
            self.logger.warning("Could not open config file: %s", exc)
            if self.presenter is not None:
                self.presenter.show_toast("Could not open config.json.", level="error")

    def _toggle_launcher_from_tray(self) -> None:
        try:
            if is_launcher_shortcut_installed():
                uninstall_launcher_shortcut()
                if self.presenter is not None:
                    self.presenter.show_toast("Removed Start Menu activation shortcut.", level="info")
            else:
                install_launcher_shortcut(
                    hotkey_combo=self.config.hotkeys.activate_app,
                    config_path=self._explicit_config_path,
                )
                if self.presenter is not None:
                    self.presenter.show_toast(
                        f"Installed Start Menu hotkey ({self.config.hotkeys.activate_app}).",
                        level="success",
                    )
        except Exception as exc:
            self.logger.warning("Start Menu shortcut toggle failed: %s", exc)
            if self.presenter is not None:
                self.presenter.show_toast("Could not update Start Menu shortcut.", level="error")
        finally:
            if self.tray is not None:
                self.tray.refresh_menu()

    def _copy_fallback_text(self, text: str) -> None:
        self.clipboard.write_text(text, exclude_from_history=True)

    def _dispatch_async(self, fn) -> None:
        threading.Thread(target=fn, daemon=True).start()

    def _dispatch_word_undo(self) -> bool:
        # Word otherwise handles Ctrl+Alt+Z as navigation before Ctrl+C runs.
        pipeline = self.pipeline
        record = self.undo_manager.record
        if not pipeline or not record or record.app_identity.casefold() != "winword.exe":
            return False
        key = self.window_inspector.foreground_key()
        if pipeline.state != PipelineState.IDLE or not self.undo_manager.verify_window(*key)[0]:
            return False
        self._dispatch_async(lambda: pipeline.trigger_undo(expected_target=key))
        return True

    def _dispatch_whatsapp_general(self) -> bool:
        # WhatsApp opens its profile on Ctrl+Alt+P. Pin the target before dispatch.
        pipeline = self.pipeline
        if not pipeline or pipeline.state != PipelineState.IDLE:
            return False
        key = self.window_inspector.foreground_key()
        if not all(key):
            return False
        name = Path(get_process_image_path(key[1])).name.casefold()
        if name not in {"whatsapp.root.exe", "whatsapp.exe"}:
            return False
        self._dispatch_async(lambda: pipeline.refine_selection("general", expected_target=key))
        return True

    def _register_hotkeys(self) -> None:
        assert self.pipeline is not None
        hk = self.config.hotkeys

        def dispatch_edit(mode=None):
            # Bind to the foreground before the worker can be delayed.
            key = self.window_inspector.foreground_key()
            pipeline = self.pipeline
            if pipeline is not None:
                if mode is None:
                    self._dispatch_async(lambda: pipeline.trigger_undo(expected_target=key))
                else:
                    self._dispatch_async(lambda: pipeline.refine_selection(mode, expected_target=key))

        bindings = {
            hk.general_mode: lambda: dispatch_edit("general"),
            hk.coding_mode: lambda: dispatch_edit("coding"),
            hk.undo: dispatch_edit,
            hk.pause_toggle: lambda: self._dispatch_async(self.pipeline.toggle_pause),
            hk.activate_app: lambda: self._dispatch_async(self.pipeline.activate),
            hk.exit_app: self.shutdown,
        }
        for mode_id, mode_def in self.config.modes.items():
            if mode_id not in ("general", "coding") and mode_def.hotkey:
                bindings[mode_def.hotkey] = lambda m=mode_id: dispatch_edit(m)
        if isinstance(self.hotkey_backend, PynputHotkeyBackend):
            chords = self.hotkey_backend.scoped_chords
            chords.clear()
            self.hotkey_backend.exit_key = None
            if hk.exit_app.lower() == "ctrl+alt+q":
                self.hotkey_backend.exit_key = ord("Q")
                chords[ord("Q")] = self._claim_exit
            if hk.undo.lower() == "ctrl+alt+z":
                chords[ord("Z")] = self._dispatch_word_undo
            if hk.general_mode.lower() == "ctrl+alt+p":
                chords[ord("P")] = self._dispatch_whatsapp_general
        self.hotkey_backend.register(bindings)

    def _claim_exit(self) -> bool:
        self.shutdown()
        return True

    def shutdown(self) -> None:
        # Hotkey and tray callbacks must return promptly. Tk owns its widgets
        # and run() releases the listener, tray and mutex once the loop exits.
        if not self._shutdown_started.acquire(blocking=False):
            return
        if self.pipeline is not None:
            self.pipeline.begin_shutdown()
        self._dispatch_async(self._finish_shutdown)

    def _finish_shutdown(self) -> None:
        self.logger.info("Shutting down PromptChord.")
        if self.pipeline is not None:
            self.pipeline.wait_for_idle()
        if self.presenter is not None:
            self.presenter.request_shutdown()

    def _sync_launcher_shortcut(self) -> None:
        if package_family() or not self.config.register_launcher_shortcut:
            return
        try:
            lnk_path = install_launcher_shortcut(
                hotkey_combo=self.config.hotkeys.activate_app,
                config_path=self._explicit_config_path,
            )
            self.logger.info(
                "Synced Windows activation shortcut (%s) at %s",
                self.config.hotkeys.activate_app,
                lnk_path,
            )
        except Exception as exc:
            self.logger.warning("Could not sync Windows activation shortcut: %s", exc)

    def run(self, force_setup: bool = False, start_minimized: bool = False) -> int:
        # Enforce single instance: if already running, wake/activate existing instance and exit.
        if not self.instance_guard.acquire():
            signaled = self.instance_guard.signal_existing_instance()
            self.logger.info(
                "Existing instance already active (wake_signaled=%s); exiting secondary launch.",
                signaled,
            )
            return 0

        try:
            self._init_ui_and_pipeline()
            assert self.presenter is not None and self.pipeline is not None

            # Mandatory first-run privacy acknowledgment + Windows Credential Manager gate
            if not self.presenter.show_first_run_setup(
                self.config, self.credential_manager, force_show=force_setup
            ):
                self.logger.info("Setup cancelled or privacy notice declined; exiting.")
                return 1

            save_config(self.config, self.config_path)

            if not self.pipeline.initialize(has_api_key=self.credential_manager.has_api_key()):
                self.logger.error("Initialization gate failed; exiting.")
                return 1

            self._warm_sdk()
            self._sync_launcher_shortcut()
            self._register_hotkeys()
            self.hotkey_backend.start()
            if self.tray is not None:
                self.tray.start()
            self.instance_guard.start_activation_listener(
                lambda: (self._dispatch_async(self.pipeline.activate), self.open_dashboard())
            )

            hk = self.config.hotkeys
            self.logger.info(
                "Started (model=%s, backend=%s, config=%s)",
                self.config.model,
                self.config.hotkey_backend,
                self.config_path,
            )
            self.logger.info(
                "Hotkeys: General=%s | Detailed=%s | Undo=%s | Pause=%s | Activate=%s | Exit=%s",
                hk.general_mode,
                hk.coding_mode,
                hk.undo,
                hk.pause_toggle,
                hk.activate_app,
                hk.exit_app,
            )
            if not start_minimized:
                self.open_dashboard()
            self.presenter.show_toast(
                (f"Thinking adjusted to {self.config.thinking_level} for {self.config.model}."
                 if self.config.thinking_adjusted else
                 f"PromptChord active ({hk.general_mode} / {hk.coding_mode})"),
                level="success",
                duration_ms=2600,
            )
            try:
                self.presenter.run_mainloop()
            except KeyboardInterrupt:
                pass
            return 0
        finally:
            self.undo_manager.clear()
            if self.tray is not None:
                self.tray.stop()
            try:
                self.hotkey_backend.stop()
            except Exception:
                pass
            self.instance_guard.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="PromptChord — lightweight background prompt refinement utility."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to non-secret config.json (default: %%APPDATA%%\\WindowsPromptEnhancer\\config.json).",
    )
    parser.add_argument(
        "--setup",
        action="store_true",
        help="Open the first-run privacy & Windows Credential Manager key setup dialog.",
    )
    parser.add_argument(
        "--print-config",
        action="store_true",
        help="Print active non-secret configuration JSON and exit.",
    )
    parser.add_argument(
        "--install-launcher",
        action="store_true",
        help="Install/update the Smart App Control-safe Windows Start Menu shortcut (bound to activation hotkey).",
    )
    parser.add_argument(
        "--desktop-shortcut",
        action="store_true",
        help="Also create/remove a Desktop shortcut alongside --install-launcher / --uninstall-launcher.",
    )
    parser.add_argument(
        "--uninstall-launcher",
        action="store_true",
        help="Remove the Windows Start Menu (and optional Desktop) activation shortcut and exit.",
    )
    parser.add_argument(
        "--no-tray",
        action="store_true",
        help="Disable the Windows system tray icon.",
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Start minimized in the Windows system tray without opening the Dashboard window.",
    )
    args = parser.parse_args(argv)
    if package_family() and (args.install_launcher or args.uninstall_launcher or args.desktop_shortcut):
        parser.error("Windows manages shortcuts for the packaged application.")

    try:
        config, cfg_path = load_config(args.config)
    except SensitiveSettingError:
        message = "Possible credential in config.json. Remove it from settings before starting PromptChord."
        if args.print_config:
            print(message)
        else:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, "PromptChord", 0x10)
        return 1

    if args.print_config:
        print(f"# Config path: {cfg_path}")
        print(json.dumps(config.to_dict(), indent=2))
        return 0

    if args.install_launcher:
        lnk_path = install_launcher_shortcut(
            hotkey_combo=config.hotkeys.activate_app,
            config_path=args.config,
        )
        print(
            f"Installed Start Menu shortcut ({config.hotkeys.activate_app}) at:\n  {lnk_path}"
        )
        if args.desktop_shortcut:
            desk_path = install_launcher_shortcut(
                hotkey_combo=None,
                config_path=args.config,
                shortcut_path=default_desktop_shortcut_path(),
            )
            print(f"Installed Desktop shortcut at:\n  {desk_path}")
        return 0

    if args.uninstall_launcher:
        removed = uninstall_launcher_shortcut()
        print("Removed Start Menu shortcut." if removed else "No Start Menu shortcut found.")
        if args.desktop_shortcut:
            desk_removed = uninstall_launcher_shortcut(default_desktop_shortcut_path())
            if desk_removed:
                print("Removed Desktop shortcut.")
        return 0

    app = PromptEnhancerApp(
        config=config,
        config_path=cfg_path,
        explicit_config_path=args.config,
        enable_tray=not args.no_tray,
    )
    return app.run(force_setup=args.setup, start_minimized=args.minimized)


if __name__ == "__main__":
    raise SystemExit(main())
