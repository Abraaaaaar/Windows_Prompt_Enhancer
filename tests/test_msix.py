"""Exercise package-specific behavior without registering a package on the host."""

import sys

import pytest

from prompt_enhancer import app, config, launcher, package_context, tray


@pytest.fixture
def packaged(tmp_path, monkeypatch):
    family = "Local.WindowsPromptEnhancer_test"
    for module in (package_context, launcher, app, tray):
        monkeypatch.setattr(module, "package_family", lambda: family)
    monkeypatch.delenv("WPE_CONFIG_PATH", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    return tmp_path / "local" / "Packages" / family / "LocalState"


def test_frozen_unregistered_process(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert package_context.package_family.__wrapped__() is None


def test_package_first_run_and_update(packaged):
    old = config.AppConfig(privacy_notice_accepted=True, register_launcher_shortcut=True)
    old.hotkeys.activate_app = "ctrl+alt+j"
    old.modes["coding"].system_prompt = "My custom prompt"
    legacy = config.save_config(old, config._unpackaged_config_path())
    before = legacy.read_bytes()
    cfg, path = config.load_config()
    assert path == packaged / "config.json"
    assert launcher.default_icon_path() == packaged / "app.ico"
    assert cfg.hotkeys.activate_app == "ctrl+alt+j"
    assert cfg.modes["coding"].system_prompt == "My custom prompt"
    assert not cfg.register_launcher_shortcut
    assert not cfg.privacy_notice_accepted
    cfg.privacy_notice_accepted = True
    cfg.hotkeys.activate_app = "ctrl+alt+k"
    config.save_config(cfg)
    assert config.load_config()[0].to_dict() == cfg.to_dict()
    assert legacy.read_bytes() == before


def test_package_bad_legacy_config(packaged):
    legacy = config._unpackaged_config_path()
    legacy.parent.mkdir(parents=True)
    legacy.write_text("{invalid")
    cfg, path = config.load_config()
    assert path.is_file() and legacy.read_text() == "{invalid"
    assert cfg.model == "gemini-3.5-flash-lite"
    assert cfg.thinking_level == "minimal"


def test_package_overrides_and_read_only(packaged, monkeypatch, tmp_path):
    config.load_config(create_if_missing=False)
    assert not packaged.exists()
    monkeypatch.setenv("WPE_CONFIG_PATH", str(tmp_path / "env.json"))
    assert config.load_config()[1] == tmp_path / "env.json"
    explicit = tmp_path / "explicit.json"
    assert config.load_config(explicit)[1] == explicit
    assert not packaged.exists()


def test_package_preserves_standalone_shortcuts(packaged, tmp_path):
    link = tmp_path / "existing.lnk"
    link.write_bytes(b"existing")
    with pytest.raises(RuntimeError, match="Windows manages"):
        launcher.install_launcher_shortcut(hotkey_combo=None, shortcut_path=link)
    with pytest.raises(RuntimeError, match="Windows manages"):
        launcher.uninstall_launcher_shortcut(link)
    assert link.read_bytes() == b"existing"
    assert not launcher.set_process_app_user_model_id()
    instance = app.PromptEnhancerApp.__new__(app.PromptEnhancerApp)
    instance.config = config.AppConfig(register_launcher_shortcut=True)
    instance._sync_launcher_shortcut()


@pytest.mark.parametrize("flag", ["--install-launcher", "--uninstall-launcher", "--desktop-shortcut"])
def test_package_rejects_manual_shortcut_cli(packaged, flag):
    with pytest.raises(SystemExit) as error:
        app.main([flag])
    assert error.value.code == 2
    assert not packaged.exists()
