"""PyInstaller frozen-executable entrypoint for PromptChord."""

from prompt_enhancer.app import main

if __name__ == "__main__":
    raise SystemExit(main())
