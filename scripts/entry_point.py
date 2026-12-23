"""PyInstaller frozen-executable entrypoint for Windows Prompt Enhancer."""

from prompt_enhancer.app import main

if __name__ == "__main__":
    raise SystemExit(main())
