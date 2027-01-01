from pathlib import Path
from xml.etree import ElementTree

import pytest

from prompt_enhancer import launcher
from prompt_enhancer.tray import create_main_logo_image
from scripts.build_exe import (
    MANIFEST_PATH, VERSION_PATH, build_pyinstaller_command, verify_dpi_manifest, windows_version_resource,
)
from scripts.build_msix import APP


def test_promptchord_build_names_match():
    cmd = build_pyinstaller_command(onedir=True)
    assert cmd[cmd.index("--name") + 1] == APP == "PromptChord"
    assert any(arg.endswith("prism.png;prompt_enhancer") for arg in cmd)
    manifest = Path(__file__).parents[1] / "scripts" / "AppxManifest.xml.in"
    root = ElementTree.parse(manifest)
    assert root.findtext(".//{*}DisplayName") == APP
    assert root.find(".//{*}Application").get("Executable") == APP + ".exe"
    assert root.find(".//{*}VisualElements").get("DisplayName") == APP


@pytest.mark.parametrize("onedir", [True, False])
def test_executable_manifest_keeps_windows_defaults_and_per_monitor_dpi(onedir):
    cmd = build_pyinstaller_command(onedir=onedir)
    assert cmd.count("--manifest") == 1
    assert cmd[cmd.index("--manifest") + 1] == str(MANIFEST_PATH)
    data = MANIFEST_PATH.read_bytes()
    verify_dpi_manifest(data)
    root = ElementTree.fromstring(data)
    assert root.findtext(".//{*}dpiAwareness") == "PerMonitorV2"
    level = root.find(".//{*}requestedExecutionLevel")
    assert level.attrib == {"level": "asInvoker", "uiAccess": "false"}
    assert root.findtext(".//{*}longPathAware") == "true"
    assert root.find("{*}assemblyIdentity").get("name") == APP
    dependency = root.find("{*}dependency/{*}dependentAssembly/{*}assemblyIdentity")
    assert dependency.get("name") == "Microsoft.Windows.Common-Controls"
    assert "{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}" in {
        entry.get("Id") for entry in root.findall(".//{*}supportedOS")
    }


@pytest.mark.parametrize("case", ["missing", "duplicate", "misplaced", "architecture"])
def test_build_requires_executable_identity_even_with_common_controls(case):
    root = ElementTree.parse(MANIFEST_PATH).getroot()
    identity = root.find("{*}assemblyIdentity")
    if case == "architecture":
        identity.set("processorArchitecture", "x86")
    else:
        if case != "duplicate":
            root.remove(identity)
        if case != "missing":
            root.append(identity)
    with pytest.raises(ValueError, match="PromptChord assembly identity"):
        verify_dpi_manifest(ElementTree.tostring(root))


@pytest.mark.parametrize("before,after", [
    (b"true/pm", b"false"),
    (b"PerMonitorV2", b"PerMonitor"),
    (b"PerMonitorV2", b"System"),
    (b"2005/WindowsSettings", b"2016/WindowsSettings"),
    (b"dpiAwareness", b"missing"),
])
def test_build_rejects_incorrect_dpi_resource(before, after):
    with pytest.raises(ValueError, match="Invalid embedded dpi"):
        verify_dpi_manifest(MANIFEST_PATH.read_bytes().replace(before, after))


@pytest.mark.parametrize("onedir", [True, False])
def test_windows_display_name(onedir):
    cmd = build_pyinstaller_command(onedir=onedir)
    assert cmd[cmd.index("--version-file") + 1] == str(VERSION_PATH)
    for field in ("FileDescription", "ProductName"):
        assert f"StringStruct('{field}', '{APP}')" in windows_version_resource()


@pytest.mark.parametrize("size", [16, 24, 32, 44, 48, 50, 64, 128, 150, 256])
def test_transformation_mark(size):
    image = create_main_logo_image(size)
    assert image.size == (size, size)
    assert image.getpixel((0, 0))[3] < 5  # Allow subpixel antialiasing at 16 px.
    # The three strokes remain distinct at tray and package icon sizes.
    # Transparent pixels can retain RGB values. Measure visible coverage instead.
    alpha = image.getchannel("A")
    left, top, right, bottom = alpha.point(lambda value: 255 if value > 48 else 0).getbbox()
    assert right - left >= size * 0.90
    if size >= 128:
        # Preserve the approved taller crop without relying on tiny-icon rounding.
        assert 0.49 <= (bottom - top) / size <= 0.54
    assert alpha.crop((0, 0, size, size // 5)).getextrema()[1] < 10
    assert alpha.crop((0, size * 4 // 5, size, size)).getextrema()[1] < 10
    column = [alpha.getpixel((size // 3, y)) > 127
              for y in range(size // 4, size * 3 // 4)]
    assert sum(on and not prev for prev, on in zip([False] + column, column)) == 3
    sparkle = image.getpixel((int(size * .72), size // 2))
    assert sparkle[3] > 200 and max(sparkle[:3]) > 150
    for y, channel in ((.36, 0), (.50, 1), (.64, 2)):
        rgb = image.getpixel((int(size * .31), int(size * y)))[:3]
        assert rgb[channel] == max(rgb) and max(rgb) - min(rgb) > 65


def test_existing_owned_shortcut_is_reused(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    new = launcher.default_desktop_shortcut_path()
    assert new.name == "PromptChord.lnk"
    new.parent.mkdir()
    legacy = new.with_name("Windows Prompt Enhancer.lnk")
    legacy.touch()
    monkeypatch.setattr(launcher, "read_launcher_shortcut_app_id", lambda _: "Other")
    assert launcher.default_desktop_shortcut_path() == new
    monkeypatch.setattr(launcher, "read_launcher_shortcut_app_id", lambda _: launcher.APP_USER_MODEL_ID)
    assert launcher.default_desktop_shortcut_path() == legacy


def test_owned_shortcut_migrates_on_update(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    current = launcher.default_desktop_shortcut_path()
    legacy = current.with_name(launcher.LEGACY_SHORTCUT_NAME)
    icon = tmp_path / "unused.ico"
    launcher.install_launcher_shortcut(None, shortcut_path=legacy, icon_path=icon)
    assert launcher.default_desktop_shortcut_path() == legacy
    updated = launcher.install_launcher_shortcut(
        "ctrl+alt+o", shortcut_path=legacy, icon_path=icon
    )
    assert updated == current and current.exists() and not legacy.exists()
    assert launcher.read_launcher_shortcut_hotkey(current) == launcher.parse_windows_shortcut_hotkey("ctrl+alt+o")
    assert launcher.read_launcher_shortcut_app_id(current) == launcher.APP_USER_MODEL_ID


def test_dashboard_reopens_reuse_native_icons(monkeypatch):
    from unittest.mock import Mock
    from prompt_enhancer import dashboard

    apply_icon = Mock()
    monkeypatch.setattr(dashboard, "apply_window_icon", apply_icon)
    controller = Mock()
    window = controller._win
    window.winfo_exists.return_value = True
    controller._help = {}
    controller._refresh_job = None

    for _ in range(100):
        dashboard.DashboardWindow.hide(controller)
        dashboard.DashboardWindow.show(controller)

    assert window.deiconify.call_count == window.withdraw.call_count == 100
    controller._build_window.assert_not_called()
    apply_icon.assert_not_called()


def test_prism_cache_retains_only_small_independent_renders():
    from prompt_enhancer.tray import _render_prism

    _render_prism.cache_clear()
    for size in (32, 64, 256):
        logo = create_main_logo_image(size)
        original = logo.tobytes()
        logo.paste("red", (0, 0, size, size))
        assert create_main_logo_image(size).tobytes() == original
        assert _render_prism(size).size == (size, size)
    assert _render_prism.cache_info().currsize == 2


def test_repeated_dashboard_activation_has_one_refresh_timer():
    from unittest.mock import Mock
    from prompt_enhancer.dashboard import DashboardWindow

    controller = Mock()
    controller._refresh_job = None
    controller._help = {}
    controller._root.after.return_value = "timer"
    for _ in range(3):
        DashboardWindow.show(controller)
    controller._root.after.assert_called_once_with(1000, controller._schedule_refresh)
    DashboardWindow.hide(controller)
    controller._root.after_cancel.assert_called_once_with("timer")
    assert controller._refresh_job is None
