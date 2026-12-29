# Windows Prompt Enhancer

## Development roadmap (work branch)

> **Implementation awaiting owner review.** The checklist below records the review criteria. UI 2 remains deferred. The app still defaults to Gemini 3.5 Flash-Lite with Minimal thinking. The [model comparison](reports/model_comparison_report.md) found no usable 3.8 Flash responses in this run. Both Windows packages built, but Windows Application Control blocked startup of the unsigned executables. Do not merge into `main` without owner approval.

### 1. Modernize the desktop UI

Agreed design direction: retain the focused prompt-enhancement utility, using Google Antigravity as a visual reference, not as an IDE or terminal feature reference.

#### UI 1 — Antigravity-inspired design + subtle glassmorphism

- [ ] Layered dark charcoal/near-black surfaces, subtle borders, restrained accent colors, clean spacing and a polished developer-tool aesthetic.
- [ ] Add carefully restrained frosted-glass/translucency effects, primarily for floating notifications, dialogs and navigation where feasible; prioritize readability and provide an opaque fallback if the platform cannot support blur.
- [ ] No IDE, code editor or terminal features. Keep the existing app focused on refining prompts in place.

#### UI 2 — Buttons and rectangular controls (under consideration)

> **Deferred:** The current buttons may already be suitable. Revisit with the owner and obtain approval before implementing this item; it is not an approved change.

- [ ] Redesign the current rectangular buttons and boxes, particularly Save & Apply. Use modest rounded corners, balanced padding, subtle hover/focus feedback and a clear hierarchy between primary and secondary actions.
- [ ] Keep controls compact and professional rather than using oversized pill shapes. Retain their existing functions and accessible contrast.

#### UI 3 — Main-page text typography

- [ ] Use **Inter Regular (weight 400)** for ordinary interface text throughout the main content area, including the General, Coding, Undo and Pause labels. Preserve appropriate distinct styling for actual code, technical identifiers and key combinations. Do not alter prompt content or code to change its typography.
- [ ] Keep keyboard combinations visually distinguishable, e.g. using compact keycaps or a restrained monospace treatment for shortcuts only.
- [ ] Leave the typography of the left-sidebar navigation (Model & Stats, Modes & Prompts, Hotkeys & Settings, Safety & System) unchanged for now. Do not implicitly redesign these fonts as part of this item.

#### UI 4 — Numeric typography

- [ ] Use **Inter Regular (weight 400)** as the chosen starting point for displayed numerical values, including refinements, average latency, session tokens, estimated cost and temperature.
- [ ] Evaluate actual dashboard figures for legibility, spacing and hierarchy. Prefer tabular figures where supported to reduce distracting movement as values change. Keep numerical formatting and units intact.

#### UI 5 — Progressive disclosure and concise interface copy

- [ ] Remove redundant descriptions that repeat a heading or are unnecessary for routine use. Use concise, self-explanatory labels.
- [ ] Move optional explanatory details into accessible information icons or contextual tooltips where appropriate (for example, the Temperature setting). Keep important privacy, safety and error notices visible; ensure help is accessible by keyboard as well as mouse.

#### UI 6 — Compact shortcut reference

- [ ] Replace the long text strip below the dashboard statistics with four compact groups: General, Coding, Undo and Pause. Use Inter Regular 400 for action labels and distinct compact keyboard-style keycaps for each actual shortcut.
- [ ] Display current configured hotkeys dynamically. Do not change hotkey bindings or behavior as part of this visual redesign. Use a compact row or responsive wrap, not oversized cards.

#### Implementation constraints

- [ ] Review `src/prompt_enhancer/dashboard.py`, `theme.py` and `ui.py`; validate visual changes in the actual Windows app, including scaling, focus, interactions and readable fallback surfaces.
- [ ] Preserve existing functionality and configuration, clipboard protection, undo, privacy safeguards and hot-reload behavior. No functional changes should be introduced accidentally by the UI redesign.
- [ ] Keep this development work isolated from `main`; do not merge without owner approval.

### 2. General Mode: rewrite, never converse

- [ ] Fix cases where General Mode answers the draft or asks a clarification question instead of returning the refined prompt.
- [ ] Review `DEFAULT_GENERAL_SYSTEM_PROMPT` in `src/prompt_enhancer/config.py`, including existing custom mode configuration migration. Preserve the original request, intent, language and facts; use a concise placeholder for missing details instead of inventing them or asking the user.
- [ ] Preserve genuine questions as improved questions intended for the destination AI; do not reject all question marks or answer those questions. Return only the rewritten prompt, with no conversational preamble or commentary.
- [ ] Review `src/prompt_enhancer/llm_client.py` output validation, which currently enforces only a non-empty bounded response. Add safe handling for semantic regressions without overwriting the user's draft with an inappropriate response.
- [ ] Regression example: “This cat is good, change its color.” → “Change the cat's color to [desired color], while preserving its existing appearance.” Never return “What color would you like?”
- [ ] Add tests for incomplete instructions, genuine questions, simple editing requests, and requests containing embedded instructions. Preserve Coding Mode behavior and verify clipboard/undo safety after changes.


### 3. Model-aware thinking settings

- [ ] Show only thinking levels supported by the currently selected Gemini model; validate the selection in the configuration and again before an API call. Keep the UI and request behavior consistent.
- [ ] Gemini 3.8 Flash supports Low, Medium and High, not Minimal. When switching to 3.8 Flash with Minimal selected, safely select Low, show a concise notification explaining the adjustment, and persist the valid combination. See [official model documentation](https://aistudio.google.com/docs/models/gemini-3.8-flash).
- [ ] Evidence: the original `spikes/prompt_benchmark.py` defaulted to 3.8 Flash + Minimal, while the published `reports/phase0_benchmark_report.md` used 3.5 Flash-Lite + Minimal. The exact historical error logs are not available; the unsupported combination is a verified compatibility risk, not proof of every earlier issue.
- [ ] Test model switches in both directions, configuration reload, unsupported combinations, and API failure recovery. Avoid sending known-invalid requests; preserve the original draft and clipboard on failure.
- [ ] Compare 3.5 Flash-Lite/Minimal with 3.8 Flash/Low using identical real-world General and Coding prompts and the proposed rewrite instructions. Measure intent preservation, unwanted clarifications, conciseness, reliability, latency and token usage. Retain the current default until the owner selects a model based on the results; High thinking is optional for complex prompts, not the default.
- [ ] During comparison, verify current project-specific request-per-minute, input-token-per-minute and request-per-day quotas using the [Google AI Studio rate-limit dashboard](https://aistudio.google.com/usage?timeRange=last-28-days&tab=rate-limit). Evaluate whether Flash-Lite for frequent general rewrites and 3.8 Flash/Low for occasional complex coding prompts is appropriate; this is a recommendation to test, not an approved default change. Higher thinking may increase latency and billed output tokens. Handle quota errors gracefully without repeated immediate retries or losing selected text. Do not hard-code personal account limits or usage figures.


[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Platform Windows 11](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?style=flat-square&logo=windows&logoColor=white)](#download--installation)
[![Google GenAI SDK](https://img.shields.io/badge/LLM-google--genai%20(Gemini%20Flash)-111115?style=flat-square)](https://ai.google.dev/)
[![License](https://img.shields.io/badge/License-MIT-22C55E?style=flat-square)](LICENSE)

A lightweight, privacy-first Windows desktop utility in Python that transforms explicitly selected rough-draft text into clear, structured prompts **in place** across Windows applications using global hotkeys, transactional clipboard protection, focus/edit verification, and the official Google GenAI SDK (`google-genai`).

<p align="center">
  <img src="docs/dashboard-home.png" alt="Windows Prompt Enhancer Dashboard — Home Page" width="900" />
</p>

---

## Highlights

- **In-Place Refinement with Safety Guardrails:** Highlight draft text anywhere and press `Ctrl + Alt + P` (**General Mode**) or `Ctrl + Alt + C` (**Coding / Antigravity Mode** — structured into **Goal**, **Context**, **Constraints**, and **Acceptance Criteria**).
- **Non-Destructive Explicit Selection Default:** `auto_select_enabled` defaults to `false` (no blind `Ctrl+A` overwrites). Per-app `Ctrl+A` fallback is strictly opt-in via an explicit executable allowlist.
- **Transactional Win32 Clipboard Protection:** Tracks `GetClipboardSequenceNumber()`, snapshots and restores multi-format payloads (plain text, HTML, RTF, DIB, HDROP), sets Windows Clipboard History & Cloud Sync exclusion flags (`ExcludeClipboardContentFromMonitorProcessing`, `CanIncludeInClipboardHistory=0`, `CanUploadToCloudClipboard=0`), and skips restoration if you copy something new mid-request.
- **Pre-Paste Focus & Draft Integrity Checks:** Verifies active window identity (`HWND` + `PID`), clipboard sequence, and `GetLastInputInfo` before pasting. If you switch windows or edit your draft mid-request, auto-paste aborts cleanly and opens a **Manual Insertion Fallback Dialog**.
- **Gated One-Level In-Memory Undo (`Ctrl + Alt + Z`):** Stored strictly in volatile RAM (never written to disk) and only restores your original draft when the original window is focused and the selected text matches the refined output.
- **BYOK Security via Windows Credential Manager:** Your Gemini API key is stored exclusively in Windows Credential Manager (`WinVaultKeyring`). Plaintext `.env` keys, secret fields in `config.json`, keystroke logging, and prompt disk logs are prohibited.
- **Modern Dark Desktop Dashboard + System Tray:** Sleek total-black `#000000` workspace framed by `#141418` charcoal chrome, live in-memory session stats, model/temperature/thinking controls, custom prompt modes with custom hotkeys, instant live hot-reload, and a non-focus-stealing (`SW_SHOWNOACTIVATE`) floating status toast.

---

## Download & Installation

**What you need:** Windows 10/11, [Python 3.11+](https://www.python.org/downloads/) *(check **"Add python.exe to PATH"** when installing)*, and a free [Google Gemini API key](https://aistudio.google.com/apikey).

### 1. Download the App
- **Option A — Git:**
  ```powershell
  git clone https://github.com/Abraaaaaar/Windows_Prompt_Enhancer.git
  cd Windows_Prompt_Enhancer
  ```
- **Option B — ZIP:** Click **Code → Download ZIP** at the top of this page, extract the folder, and open **PowerShell** inside it.

### 2. Install Dependencies (One-Time Setup)
```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pip install -e . --no-deps
```

### 3. Launch & Enter Your API Key
```powershell
.venv\Scripts\pythonw.exe -m prompt_enhancer
```
On first launch, check the privacy notice and paste your Gemini API key — it is saved securely in **Windows Credential Manager** (never in a plaintext file).

### 4. Add Desktop, Start Menu & Taskbar Shortcut *(Optional)*
```powershell
.venv\Scripts\python.exe -m prompt_enhancer --install-launcher --desktop-shortcut
```
- Creates a windowless **Windows Prompt Enhancer** app icon on your Desktop and Start Menu (right-click it → **Pin to taskbar**).
- Binds **`Ctrl + Alt + O`** to launch or wake the app anytime, while staying 100% compatible with **Windows 11 Smart App Control**.

### Quick Usage
1. Highlight any rough text in Notepad, VS Code, Chrome, Discord, Slack, or Antigravity.
2. Press **`Ctrl + Alt + P`** (General Mode) or **`Ctrl + Alt + C`** (Coding Mode).
3. Wait ~1–3 seconds — your text is refined in place while your previous clipboard is safely preserved.

---

## System Design

### High-Level Architecture & Threading Model

All Win32 UI rendering (`CustomTkinter` / `Tkinter`) runs on the **main thread**, while global hotkeys, Gemini API calls, `pystray` tray events, and the single-instance wake listener run on background threads that marshal UI updates safely through a thread-safe `queue.Queue`.

```mermaid
flowchart TD
    subgraph BG["Background Threads"]
        HK["Hotkey Controller\n(pynput / keyboard)\nExplicit hotkeys only"]
        TRAY["System Tray Controller\n(pystray + Pillow)"]
        WAKE["Single-Instance Guard\n(Win32 Mutex + Wake Event)"]
    end

    subgraph CORE["Refinement Pipeline & Safety Core (Worker Thread)"]
        PIPE["RefinementPipeline\nSingle-flight state machine"]
        WIN["Window & Focus Inspector\nHWND / PID / UIPI Elevation\nGetLastInputInfo + SendInput"]
        CLIP["Transactional Clipboard\nSequence tracking + Multi-format\nHistory exclusion + Conditional restore"]
        UNDO["Gated Undo Manager\nVolatile RAM only\nWindow + exact output match"]
        STATS["SessionStats\nVolatile in-memory telemetry"]
    end

    subgraph EXT["Security & External API Boundary"]
        CRED["Credential Manager\nWindows Vault (WinVaultKeyring)"]
        CFG["AppConfig (config.json)\nNon-secret hotkeys, modes & bounds"]
        LLM["Prompt Enhancement Engine\ngoogle-genai + <rough_draft> wrapping\nTimeout / Input-Output bounds"]
        GEMINI[("Google Gemini API\nHTTPS (BYOK)")]
    end

    subgraph UI["Main Thread (Tk / CustomTkinter Event Loop)"]
        QUEUE["Thread-Safe UI Queue"]
        TOAST["Floating Status Toast\nWS_EX_NOACTIVATE + SW_SHOWNOACTIVATE\nDWM Rounded Corners"]
        DASH["DashboardWindow\nModel & Stats | Modes | Hotkeys | Safety"]
        FALLBACK["Manual Insertion Fallback Dialog\n& First-Run Privacy Gate"]
    end

    HK --> PIPE
    TRAY --> QUEUE
    WAKE --> PIPE
    WAKE --> QUEUE
    CFG --> PIPE
    CFG --> LLM
    CRED --> LLM

    PIPE --> WIN
    PIPE --> CLIP
    PIPE --> LLM
    PIPE --> UNDO
    PIPE --> STATS
    PIPE --> TRAY
    PIPE --> QUEUE

    LLM -->|"HTTPS (only on explicit hotkey)"| GEMINI

    QUEUE --> TOAST
    QUEUE --> DASH
    QUEUE --> FALLBACK
    DASH -->|"Hot-reload apply_config()"| CFG
    DASH -->|"Read/Write Key"| CRED
    STATS --> DASH
```

### Focus-Verified Refinement & Safety State Machine

```mermaid
stateDiagram-v2
    [*] --> UNINITIALIZED
    UNINITIALIZED --> IDLE: Privacy accepted & API key in Windows Vault
    IDLE --> PAUSED: Pause hotkey / Tray toggle
    PAUSED --> IDLE: Resume or Activate (Ctrl+Alt+O)

    IDLE --> CAPTURING: Mode hotkey pressed (single-flight lock)
    CAPTURING --> IDLE: UIPI mismatch / empty selection / >8,000 chars\n(Conditionally restore clipboard + toast)
    CAPTURING --> REFINING: Valid draft captured\n(Show pulsing non-focus-stealing toast)

    REFINING --> IDLE: Timeout / Rate limit / API or output error\n(Leave text intact + restore clipboard + error toast)
    REFINING --> VERIFYING_TARGET: Valid refined prompt returned

    VERIFYING_TARGET --> IDLE: Window switched, draft edited, or user copied elsewhere\n(Abort auto-paste + open Manual Fallback Dialog)
    VERIFYING_TARGET --> IDLE: Focus & draft verified unchanged\n(Paste Ctrl+V + store UndoRecord + restore clipboard + Done)
```

### Core Engineering Design Decisions

| Subsystem | Module | Key Mechanism |
| --- | --- | --- |
| **Transactional Clipboard** | [clipboard.py](src/prompt_enhancer/clipboard.py) | Snapshots `GetClipboardSequenceNumber()` and copyable `HGLOBAL` formats (`CF_UNICODETEXT`, `HTML Format`, `Rich Text Format`, `CF_DIB`, `CF_HDROP`). Tags transient writes with Windows Clipboard History/Cloud Sync exclusion formats and skips restore if sequence changed externally. |
| **Window, Elevation & Input** | [window_inspector.py](src/prompt_enhancer/window_inspector.py) | Detects Administrator/UIPI privilege mismatches via `OpenProcessToken(TOKEN_QUERY)` before injecting input. Waits for `Ctrl`/`Alt`/`Shift` release and sends stepped 15ms `SendInput` events for Chromium/Electron reliability. |
| **Instruction-Data Isolation** | [llm_client.py](src/prompt_enhancer/llm_client.py) | Wraps every user draft inside `<rough_draft>...</rough_draft>` delimiters so meta-prompts are edited as data rather than executed as instructions. Enforces 8,000-char input cap, 12,000-char output cap, 15s `HttpOptions` timeout, and model-aware `ThinkingConfig`. |
| **Gated Undo** | [undo.py](src/prompt_enhancer/undo.py) | Volatile single-slot memory store cleared on exit. Requires matching `(hwnd, pid)` and exact normalized refined-text match before restoring the original draft. |
| **Design System & DWM Chrome** | [theme.py](src/prompt_enhancer/theme.py), [ui.py](src/prompt_enhancer/ui.py), [dashboard.py](src/prompt_enhancer/dashboard.py), [tray.py](src/prompt_enhancer/tray.py) | Centralized color/spacing/radius/typography tokens (`#141418` charcoal sidebar & Windows 11 `DWMWA_CAPTION_COLOR` titlebar framing `#000000` canvas), 4× supersampled canonical main logo shared across in-app UI, taskbar `.ico`, and system tray, plus `SW_SHOWNOACTIVATE` toasts that never steal focus. |
| **Smart App Control–Safe Launch** | [launcher.py](src/prompt_enhancer/launcher.py) | Native Windows Start Menu & Desktop `.lnk` shortcuts stamped with `System.AppUserModel.ID` (`WindowsPromptEnhancer.DesktopApp`) targeting Authenticode-signed `pythonw.exe` alongside a Win32 single-instance mutex + wake event. |

---

## Phase 0 Empirical Benchmark Summary

Before building the desktop loop, a 24-prompt benchmark dataset ([benchmark_dataset.json](spikes/benchmark_dataset.json): 12 General + 12 Coding/Antigravity prompts) was evaluated via `google-genai` ([full report](reports/phase0_benchmark_report.md)):

- **Default Model:** `gemini-3.5-flash-lite` (`thinking_level: "minimal"`)
- **Completion Rate:** **24 / 24** (`0.0%` failure rate)
- **Latency:** **p50 = 2.8s**, **p95 = 3.8s**
- **Coding 4-Section Compliance** (`Goal`, `Context`, `Constraints`, `Acceptance Criteria`): **12 / 12 (100%)**
- **Estimated Cost:** **~$0.00012 / refinement** (~$0.003 total for all 24 prompts)

---

## Default Hotkeys (All Configurable & Hot-Reloadable)

| Action | Default Hotkey | Behavior |
| --- | --- | --- |
| **General Mode** | `Ctrl + Alt + P` | Rewrites highlighted draft into a clear, proportional prompt. |
| **Coding / Antigravity Mode** | `Ctrl + Alt + C` | Structures draft into **Goal**, **Context**, **Constraints**, and **Acceptance Criteria**. |
| **Gated Undo** | `Ctrl + Alt + Z` | Highlight the pasted refined prompt in the original window to restore your original draft. |
| **Pause / Resume** | `Ctrl + Alt + X` | Temporarily suppresses refinement & undo hotkeys. |
| **Activate / Turn On** | `Ctrl + Alt + O` | Resumes a paused instance or launches silently via the Start Menu shortcut when stopped. |
| **Quit App** | `Ctrl + Alt + Q` | Clears in-memory undo state, stops hotkeys & tray icon, and exits cleanly. |

*Custom prompt modes created in the **Modes & Prompts** tab can also define their own global hotkeys.*

<details>
<summary><strong>Optional CLI Flags</strong></summary>

- `--minimized` — Start minimized in the Windows System Tray without opening the Dashboard.
- `--setup` — Re-open the privacy & Windows Credential Manager setup dialog.
- `--config <path>` — Use a custom non-secret `config.json` path.
- `--print-config` — Print active non-secret configuration JSON and exit.
- `--no-tray` — Run without the Windows System Tray icon.
- `--uninstall-launcher --desktop-shortcut` — Remove installed Start Menu and Desktop shortcuts.

</details>

---

## Repository Structure

```text
Windows_Prompt_Enhancer/
├── docs/
│   └── dashboard-home.png          # Home Dashboard screenshot
├── reports/
│   └── phase0_benchmark_report.md  # 24-prompt Gemini Flash benchmark metrics
├── scripts/
│   ├── build_exe.py                # Reproducible PyInstaller packaging script
│   └── entry_point.py              # Frozen executable entrypoint
├── spikes/                         # Phase 0 standalone risk-validation harnesses
│   ├── benchmark_dataset.json
│   ├── clipboard_harness.py
│   ├── credential_setup.py
│   ├── hotkey_privilege_harness.py
│   └── prompt_benchmark.py
├── src/prompt_enhancer/            # Main application package
│   ├── app.py                      # Lifecycle orchestrator, hot-reload & CLI
│   ├── clipboard.py                # Transactional sequence-tracked Win32 clipboard
│   ├── config.py                   # Non-secret JSON config & mode registry
│   ├── credentials.py              # Windows Credential Manager & redacting logger
│   ├── dashboard.py                # CustomTkinter dark Dashboard GUI
│   ├── hotkeys.py                  # pynput / keyboard global hotkey backends
│   ├── launcher.py                 # Start Menu/Desktop .lnk, AppUserModelID & mutex
│   ├── llm_client.py               # google-genai client & <rough_draft> wrapping
│   ├── pipeline.py                 # Focus-verified refinement & gated undo state machine
│   ├── stats.py                    # Volatile in-memory session telemetry
│   ├── theme.py                    # Centralized design tokens & Win11 DWM helpers
│   ├── tray.py                     # pystray controller & 4x supersampled icon/ICO
│   ├── ui.py                       # Non-focus-stealing toast, setup & fallback dialogs
│   ├── undo.py                     # Volatile one-level gated undo manager
│   └── window_inspector.py         # Active window, UIPI elevation & stepped SendInput
└── tests/
    ├── test_phase0_spikes.py
    ├── test_phase1_phase2.py
    └── test_phase3.py
```

---

## Testing & Standalone Packaging

```powershell
# Run full automated test suite (Phases 0-3, including real Win32 & Tk UI checks)
.venv\Scripts\python.exe -m pytest -v

# Optional: build standalone Windows executable (requires code signing for Smart App Control)
.venv\Scripts\python.exe scripts\build_exe.py
```

### Privacy & Known Windows Limitations
- **External API Transmission:** Only explicitly selected text submitted via a refinement hotkey is sent over HTTPS to Google's Gemini API using your BYOK key. Do not submit passwords, secrets, or restricted confidential data.
- **Elevated (Administrator) Target Windows (UIPI):** Windows blocks a standard-privilege process from injecting `Ctrl+C`/`Ctrl+V` into an elevated window. The utility detects this mismatch explicitly and displays an error toast rather than failing silently.
- **Third-Party Clipboard Managers:** Transient writes attach Windows Clipboard History & Cloud Sync exclusion flags; non-compliant third-party clipboard tools may still observe transient clipboard updates.
- **Native `Ctrl+Z`:** Per-app native undo behavior varies across editors; use gated `Ctrl + Alt + Z` (with the refined prompt selected in the original window) for verified restoration.

## License

This project is licensed under the **Private License** — see the [LICENSE](./LICENSE) file for details.
