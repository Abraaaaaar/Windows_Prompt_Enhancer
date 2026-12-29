"""Reproducible Phase 3 PyInstaller build script for Windows Prompt Enhancer.

Produces `dist/WindowsPromptEnhancer.exe` (windowless single-file executable by
default, or `--onedir` for faster cold start) with an embedded multi-resolution
icon and all Windows runtime hidden imports included.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

from prompt_enhancer.tray import save_app_ico

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENTRY_POINT = PROJECT_ROOT / "scripts" / "entry_point.py"
ICON_PATH = PROJECT_ROOT / "build" / "app.ico"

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
        "WindowsPromptEnhancer",
        "--onedir" if onedir else "--onefile",
        "--console" if console else "--noconsole",
        "--icon",
        str(icon_path),
        "--paths",
        str(PROJECT_ROOT / "src"),
        "--specpath",
        str(PROJECT_ROOT / "build"),
        "--collect-data",
        "customtkinter",
        "--add-data",
        f"{PROJECT_ROOT / 'src' / 'prompt_enhancer' / 'fonts'};prompt_enhancer/fonts",
    ]
    for mod in HIDDEN_IMPORTS:
        cmd.extend(["--hidden-import", mod])
    cmd.append(str(ENTRY_POINT))
    return cmd


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build standalone WindowsPromptEnhancer.exe")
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
    args = parser.parse_args(argv)

    ico = save_app_ico(ICON_PATH)
    print(f"Generated multi-resolution icon: {ico}")

    cmd = build_pyinstaller_command(onedir=args.onedir, console=args.console, icon_path=ico)
    print("Running PyInstaller...")
    proc = subprocess.run(cmd, cwd=str(PROJECT_ROOT))
    if proc.returncode != 0:
        return proc.returncode

    artifact = (
        PROJECT_ROOT / "dist" / "WindowsPromptEnhancer" / "WindowsPromptEnhancer.exe"
        if args.onedir
        else PROJECT_ROOT / "dist" / "WindowsPromptEnhancer.exe"
    )
    print(f"\nBuild succeeded: {artifact}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
