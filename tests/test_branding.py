from pathlib import Path
from xml.etree import ElementTree

import pytest

from prompt_enhancer import launcher
from prompt_enhancer.tray import create_main_logo_image
from scripts.build_exe import build_pyinstaller_command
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


@pytest.mark.parametrize("size", [16, 32, 44, 150, 256])
def test_transformation_mark(size):
    image = create_main_logo_image(size)
    assert image.size == (size, size)
    assert image.getpixel((0, 0))[3] < 5  # Allow subpixel antialiasing at 16 px.
    # The three strokes remain distinct at tray and package icon sizes.
    # Measure the strongest channel, since the lower strokes contain very little red.
    column = [max(image.getpixel((size // 3, y))[:3]) > 130
              for y in range(size // 4, size * 3 // 4)]
    assert sum(on and not prev for prev, on in zip([False] + column, column)) == 3
    assert max(image.getpixel((int(size * .72), size // 2))[:3]) > 150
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
