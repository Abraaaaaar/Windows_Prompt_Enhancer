# Windows Prompt Enhancer

A lightweight background Windows desktop utility in Python that transforms explicitly selected rough-draft text into clear, structured prompts in place using configurable global hotkeys and the Google GenAI SDK (`google-genai`) targeting Gemini Flash (`gemini-3.5-flash-lite` by default).

## Safety & Privacy Guarantees

- **Explicit Selection Default (`auto_select_enabled: false`):** Only text you actively highlight is captured. Automatic `Ctrl+A` is disabled by default to prevent overwriting entire documents, code files, or chat histories.
- **Transactional Clipboard Integrity:** Tracks Windows clipboard sequence numbers (`GetClipboardSequenceNumber`), preserves multi-format payloads (plain text, HTML, RTF, DIB, HDROP, etc.) where safe, flags transient writes to stay out of Windows Clipboard History (`Win+V`) and cloud sync, and **skips restoration** if you copy something new while a request is in flight.
- **Pre-Paste Focus & Draft Verification:** Before pasting, the utility verifies the original window still has focus and your selected draft has not changed. If you switch windows or edit your draft mid-request, automatic paste aborts cleanly and opens a **Manual-Insertion Fallback Dialog** with the refined prompt.
- **Gated One-Level In-Memory Undo:** Stored strictly in volatile memory (never written to disk). Undo (`Ctrl + Alt + Z`) only restores the original draft when the original window is focused **and** the highlighted text still matches the utility's refined output.
- **Secure BYOK Credential Storage:** Your Gemini API key is stored exclusively in **Windows Credential Manager** (`WinVaultKeyring`). Plaintext `.env` API keys and secret fields in `config.json` are prohibited.
- **Zero Keystroke Logging & Zero Prompt Disk Logs:** Registers only configured hotkey combinations and never writes prompt drafts, refined responses, or API keys to disk logs.

## Privacy Notice

When you press a refinement hotkey, **only your currently highlighted text** is transmitted over HTTPS to Google's Gemini API using your own API key (BYOK). On first launch, the utility blocks all hotkeys and network calls until you explicitly review and accept the privacy disclosure and configure your key in Windows Credential Manager. Do not submit passwords, secrets, or restricted confidential information.

## Quick Start (Windows + Python 3.11+)

### 1. Create a Virtual Environment & Install

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pip install -e . --no-deps
```

### 2. Get & Store Your Gemini API Key (BYOK)

1. Create a Gemini API key in [Google AI Studio](https://aistudio.google.com/apikey).
2. Either launch the utility directly (it opens the **First-Run Setup & Privacy Dialog** automatically) or store the key from PowerShell via Windows Credential Manager:
   ```powershell
   .venv\Scripts\python.exe -m spikes.credential_setup set
   ```
   Verify storage status at any time (never prints your key):
   ```powershell
   .venv\Scripts\python.exe -m spikes.credential_setup status
   ```

### 3. Run the Utility

```powershell
.venv\Scripts\python.exe -m prompt_enhancer
```

Optional flags:
- `--setup`: Re-open the privacy & Windows Credential Manager key dialog.
- `--config <path>`: Use a custom non-secret `config.json` path.
- `--print-config`: Print the active non-secret configuration and exit.
- `--install-launcher`: Install or update the Windows Start Menu shortcut bound to the activation hotkey (`Ctrl + Alt + O` by default).
- `--desktop-shortcut`: Also install/remove a Desktop icon alongside `--install-launcher` / `--uninstall-launcher`.
- `--uninstall-launcher`: Remove the Windows Start Menu activation shortcut.
- `--minimized`: Start minimized in the Windows system tray without opening the Dashboard window.
- `--no-tray`: Run without the Windows system tray icon.

## Desktop Dashboard App (CustomTkinter + System Tray)

Launching the app opens the modern dark **Windows Prompt Enhancer Dashboard** (closing the window minimizes cleanly to the System Tray while hotkeys keep running):

- **Model & Stats:** Switch Gemini models (plus live **Refresh Models** from your API key), tune **Creativity (Temperature)** and **Thinking Level**, and view in-memory **Session Stats** (refinements, average latency, tokens, estimated USD cost).
- **Modes & Prompts:** Edit General and Coding system prompts or **create custom modes** with their own global hotkeys.
- **Hotkeys & Settings:** Visually customize all global hotkeys, backend (`pynput` / `keyboard`), toast position, timeout, and length limits with **instant live hot-reload** (no restart needed).
- **Safety & System:** Manage your BYOK API key in Windows Credential Manager, edit the opt-in `Ctrl+A` app allowlist, and install/remove Smart App Control–safe Start Menu & Desktop shortcuts.

## System Tray & Standalone `.exe` Packaging (Phase 3)

- **System Tray (`pystray`):** Displays a live status icon (`Active`, `Refining...`, `Paused`) with a right-click menu to **Pause/Resume**, open **API Key & Privacy Setup**, open `config.json`, toggle the **Start Menu Activation Hotkey (`Ctrl + Alt + O`)**, or **Quit**.
- **Standalone Windows Executable (`PyInstaller`):**
  ```powershell
  .venv\Scripts\python.exe scripts\build_exe.py
  ```
  Produces a windowless single-file `dist\WindowsPromptEnhancer.exe` (pass `--onedir` for faster cold-start directory bundle).
- **Windows 11 Smart App Control Note:** PyInstaller builds unsigned `.exe` binaries unless you sign them with a trusted Authenticode / Azure Trusted Signing certificate, so Windows 11 Smart App Control will block an unsigned `WindowsPromptEnhancer.exe`. **Do not disable Smart App Control.** Instead, install the native Start Menu + Desktop shortcuts targeting the Authenticode-signed `.venv\Scripts\pythonw.exe` runtime (windowless, custom app icon, full system tray + `Ctrl + Alt + O` launch hotkey):
  ```powershell
  .venv\Scripts\python.exe -m prompt_enhancer --install-launcher --desktop-shortcut
  ```

## Opt-In Per-Application Whole-Field Selection (`Ctrl+A`)

Automatic whole-field selection is **disabled by default** (`"auto_select_enabled": false`, `"auto_select_allowlist": []`). To opt in for a specific, verified single-field app only when nothing is highlighted, set both fields in `config.json`:
```json
"auto_select_enabled": true,
"auto_select_allowlist": ["notepad.exe"]
```
Explicit highlighted text always takes precedence, non-allowlisted apps never receive `Ctrl+A`, and gated Undo never emits `Ctrl+A`.

## Default Hotkeys (Configurable)

| Action | Default Hotkey | Behavior |
| --- | --- | --- |
| **General Mode** | `Ctrl + Alt + P` | Rewrites highlighted draft into a clear, proportional prompt. |
| **Coding / Antigravity Mode** | `Ctrl + Alt + C` | Structures draft into **Goal**, **Context**, **Constraints**, and **Acceptance Criteria**. |
| **Gated Undo** | `Ctrl + Alt + Z` | Highlight the pasted refined prompt in the original window to restore your original draft. |
| **Pause / Resume** | `Ctrl + Alt + X` | Temporarily suppresses refinement & undo hotkeys. |
| **Activate / Turn On** | `Ctrl + Alt + O` | Resumes a paused instance or confirms the utility is active (single-instance safe). When `--install-launcher` is enabled (Phase 3 / opt-in), also launches silently from a stopped state via Windows Start Menu shortcut. |
| **Exit** | `Ctrl + Alt + Q` | Clears in-memory undo state, unregisters hotkeys, and exits cleanly. |

## Configuration (`config.json`)

Default path: `%APPDATA%\WindowsPromptEnhancer\config.json` (auto-created on first run, strictly non-secret).

Key settings you can customize without editing Python code:
- `model`: Default `"gemini-3.5-flash-lite"` (validated in Phase 0: 24/24 pass, p50 2.8s, ~\$0.00012/prompt).
- `thinking_level`: `"minimal"` (default for low latency), `"low"`, `"medium"`, `"high"`, or `"default"`.
- `hotkey_backend`: `"pynput"` (default) or `"keyboard"`.
- `hotkeys`: Customize any of the six shortcuts (`general_mode`, `coding_mode`, `undo`, `pause_toggle`, `activate_app`, `exit_app`).
- `register_launcher_shortcut`: `false` (default for MVP — OS Start Menu shortcut auto-sync is deferred to Phase 3 packaging; opt in anytime via `--install-launcher` or set to `true`).
- `modes`: Edit or extend system prompt templates.
- `request_timeout_seconds` (`15.0`), `max_input_length` (`8000`), `max_output_length` (`12000`).
- `toast_position`: `"cursor"` (default) or `"corner"`.

## Supported Application Matrix & Known Limitations

Compatibility is bounded strictly to explicitly verified Windows applications rather than claiming universal app coverage:

| Target App | Standard Privilege | Elevated (Admin) | Notes / Observed Native `Ctrl+Z` |
| --- | --- | --- | --- |
| Notepad (`notepad.exe`) | Verify locally | Blocked if utility is standard | Classic edit control; test native `Ctrl+Z` per Windows 11 build. |
| VS Code (`Code.exe`) | Verify locally | Blocked if utility is standard | Chromium/Electron; verify selection & `Ctrl+Z` undo step. |
| Google Chrome (`chrome.exe`) | Verify locally | Blocked if utility is standard | Web textareas & contenteditable fields vary on `Ctrl+Z`. |
| Discord (`Discord.exe`) | Verify locally | Blocked if utility is standard | Electron rich input; verify paste & undo behavior. |
| Slack (`slack.exe`) | Verify locally | Blocked if utility is standard | Electron rich input; verify paste & undo behavior. |
| Google Antigravity (`Antigravity.exe`) | Verify locally | Blocked if utility is standard | Verified window capture in Phase 0 (`Chrome_WidgetWin_1`). |

### Known Windows Limitations
- **Elevated (Administrator) Target Windows (UIPI):** Windows blocks a standard-privilege process from injecting `Ctrl+C`/`Ctrl+V` into an elevated window. The utility explicitly detects this mismatch and shows an error toast instead of failing silently.
- **Third-Party Clipboard Managers:** Transient writes set `ExcludeClipboardContentFromMonitorProcessing`, `CanIncludeInClipboardHistory=0`, and `CanUploadToCloudClipboard=0`. Non-compliant third-party clipboard managers that ignore Windows exclusion metadata may still record transient writes.
- **Native `Ctrl+Z`:** Treated as observed per-app behavior, not a guarantee; use gated `Ctrl + Alt + Z` (with the refined text highlighted) for verified restoration.

## Running Tests & Phase 0 Validation Harnesses

```powershell
# Run full automated Phase 0 + Phase 1 + Phase 2 test suite
.venv\Scripts\python.exe -m pytest -v

# Phase 0 standalone harnesses
.venv\Scripts\python.exe -m spikes.clipboard_harness --self-test
.venv\Scripts\python.exe -m spikes.hotkey_privilege_harness --interactive --backend pynput
.venv\Scripts\python.exe -m spikes.prompt_benchmark --model gemini-3.5-flash-lite --thinking-level minimal
```

## Future / Out of Scope

- Windows auto-start on login and offline local LLM fallbacks.
- Multi-provider LLM switching and custom creativity presets.
