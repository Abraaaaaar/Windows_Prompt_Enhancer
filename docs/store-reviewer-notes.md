# PromptChord certification notes

**Publisher only — hold certification.** Confirm Microsoft's approved access
method for the Gemini API before submission. Test it in an eligible region.
Keep keys out of these notes, screenshots, reports, source and packages.
Provide approved instructions through the private certification process.
If authorized, use an isolated, quota-limited test project and revoke access
after review. Verify these steps against the rebuilt Phase 8 package.

## Restricted capability justification

PromptChord needs runFullTrust to run its packaged Win32 desktop process, register global shortcuts, verify the active editor, copy selected text and paste the rewrite into that editor. It attempts to restore the previous clipboard without overwriting newer copies. It uses Windows Credential Manager and a tray icon, runs as the signed-in user and does not request elevation or install a service or driver.

## Additional Testing Information

PromptChord is a Windows x64 app for professional or business use by adults
aged 18+ in supported regions. Internet access and an eligible Gemini API key
are required for live refinement. Paid Gemini services are required in the
EEA, Switzerland and the UK. Google may charge for usage. Use a clean Windows
test profile and only synthetic text. The setup screen asks users to confirm
eligibility and consent to sharing with Google.

For support or private reports, contact support.promptchord@gmail.com. Do not send keys, prompts or sensitive data by email.

## How to review

1. Launch from Start. Cancel setup and relaunch. Review notice version 3,
   enter the authorized test key and confirm both checkboxes if eligible.
2. In non-elevated Notepad type “we has moved the team meeting to friday”.
   Select the sentence and press Ctrl+Alt+P. Keep the selection and window
   unchanged. General mode should improve the sentence in place.
3. Select that replacement in the same window within 10 minutes and press
   Ctrl+Alt+Z. Expect the original text. Select “plan a searchable project
   dashboard” and press Ctrl+Alt+C. Expect a structured prompt in Detailed mode.
4. Press Ctrl+Alt+X to pause. Confirm the refinement shortcuts do not submit
   text while paused. Resume and verify that the tray can reopen the dashboard.
5. Under Safety & system, verify that auto-select is disabled by default.
   If testing a listed native editor with auto-select enabled, place the caret
   in a supported field without selecting text. Cancel the whole-field prompt.
   The field should remain unchanged. Unsupported controls require manual selection.
6. Open Report AI output and cancel the public GitHub warning. No report
   should be sent. Withdraw consent. Refinement and model refresh should
   stop. Pending results and undo should clear. Already sent data cannot be recalled.
7. Remove the test key under Safety & system. Close the dashboard to hide it
   to the tray. Press Ctrl+Alt+Q to exit, then relaunch to verify setup returns.
   Cancel and uninstall via Windows Settings.

## AI and privacy declarations

PromptChord uses live generative AI. Gemini receives the selected text and mode instructions
and can return inaccurate or inappropriate content. Model refresh also contacts
Google. The app checks provider safety and completion status, rejects certain
secret patterns and offers user-initiated reports. No prompt or response is
attached to a report. Manual insertion dialogs expire after 10 minutes.
Clipboard history and other apps may retain copies.
