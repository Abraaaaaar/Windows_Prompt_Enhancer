"""Reproducible Phase 3 PyInstaller build script for PromptChord.

Produces `dist/PromptChord.exe` (windowless single-file executable by
default, or `--onedir` for faster cold start) with an embedded multi-resolution
icon and all Windows runtime hidden imports included.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

from prompt_enhancer import __version__
from prompt_enhancer.tray import save_app_ico

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENTRY_POINT = PROJECT_ROOT / "scripts" / "entry_point.py"
ICON_PATH = PROJECT_ROOT / "build" / "app.ico"
VERSION_PATH = PROJECT_ROOT / "build" / "PromptChord.version.txt"


def windows_version_resource() -> str:
    """Give both Windows bundles an explicit Task Manager display name."""
    version = (*map(int, __version__.split(".")), 0)
    return f"""VSVersionInfo(
    ffi=FixedFileInfo(filevers={version}, prodvers={version}, fileType=1, OS=0x40004),
    kids=[
        StringFileInfo([StringTable('040904B0', [
            StringStruct('FileDescription', 'PromptChord'),
            StringStruct('ProductName', 'PromptChord'),
            StringStruct('InternalName', 'PromptChord'),
            StringStruct('OriginalFilename', 'PromptChord.exe'),
            StringStruct('FileVersion', '{__version__}'),
            StringStruct('ProductVersion', '{__version__}')
        ])]),
        VarFileInfo([VarStruct('Translation', [1033, 1200])])
    ])"""

HIDDEN_IMPORTS = [
    "pynput.keyboard._win32",
    "pynput.mouse._win32",
    "keyring.backends.Windows",
    "win32ctypes.pywin32",
    "win32ctypes.core.cffi",
    "pystray._win32",
    "win32timezone",
    "google.genai",
]


def build_pyinstaller_command(
    onedir: bool = False,
    console: bool = False,
    icon_path: Path = ICON_PATH,
) -> List[str]:
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--name",
        "PromptChord",
        "--onedir" if onedir else "--onefile",
        "--console" if console else "--noconsole",
        "--icon",
        str(icon_path),
        "--version-file",
        str(VERSION_PATH),
        "--paths",
        str(PROJECT_ROOT / "src"),
        "--specpath",
        str(PROJECT_ROOT / "build"),
        "--collect-data",
        "customtkinter",
        "--additional-hooks-dir",
        str(PROJECT_ROOT / "scripts" / "hooks"),
        "--exclude-module",
        "darkdetect._mac_detect",
        "--exclude-module",
        "PIL.ImageMath",
        "--exclude-module",
        "PIL._imagingmath",
        "--add-data",
        f"{PROJECT_ROOT / 'src' / 'prompt_enhancer' / 'fonts'};prompt_enhancer/fonts",
        "--add-data",
        f"{PROJECT_ROOT / 'src' / 'prompt_enhancer' / 'prism.png'};prompt_enhancer",
    ]
    for mod in HIDDEN_IMPORTS:
        cmd.extend(["--hidden-import", mod])
    cmd.append(str(ENTRY_POINT))
    return cmd


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build standalone PromptChord.exe")
    parser.add_argument(
        "--onedir",
        action="store_true",
        help="Build a directory bundle instead of a single-file .exe (faster cold start).",
    )
    parser.add_argument(
        "--console",
        action="store_true",
        help="Attach a console window for debugging builds.",
    )
    parser.add_argument("--release", action="store_true", help="Check the Windows release lock and bundle notices")
    args = parser.parse_args(argv)
    if args.release:
        subprocess.run([sys.executable, str(PROJECT_ROOT / "scripts" / "release_check.py"), "--notices"],
                       cwd=PROJECT_ROOT, check=True)

    ico = save_app_ico(ICON_PATH)
    VERSION_PATH.write_text(windows_version_resource(), encoding="utf-8")
    print(f"Generated multi-resolution icon: {ico}")

    cmd = build_pyinstaller_command(onedir=args.onedir, console=args.console, icon_path=ico)
    if args.release:
        cmd[-1:-1] = ["--add-data", f"{PROJECT_ROOT / 'build' / 'Python-Wheel-Notices.txt'};."]
    print("Running PyInstaller...")
    proc = subprocess.run(cmd, cwd=str(PROJECT_ROOT))
    if proc.returncode != 0:
        return proc.returncode

    artifact = (
        PROJECT_ROOT / "dist" / "PromptChord" / "PromptChord.exe"
        if args.onedir
        else PROJECT_ROOT / "dist" / "PromptChord.exe"
    )
    print(f"\nBuild succeeded: {artifact}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
