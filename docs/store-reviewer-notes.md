# PromptChord certification notes

**Internal draft.** Arrange and verify authorized reviewer access before submitting.
Do not share a production credential or paste a key in these notes. Provide the
approved access instructions through the private certification process.

## Restricted capability justification

PromptChord is a packaged Win32 desktop application using Python and Tk.
It requests runFullTrust to register global shortcuts, inspect foreground window
identity, copy selected text, restore clipboard state, and send ordinary paste
input to the original editor. It uses a notification-area icon and Windows
Credential Manager. It runs as the signed-in user and does not request elevation.
It does not install a driver or background service. Closing the dashboard hides
it to the tray. Choose Quit App to exit.

For support or private reports, contact support.promptchord@gmail.com. Do not send keys, prompts or sensitive data by email.

## How to review

1. Launch from Start. Review the Gemini disclosure and eligibility checks.
   Use the authorized test key only if eligible. Network access to Google's
   Gemini API is required. Verify that setup can be cancelled.
2. In a normal, non-elevated Notepad window, type “draft a team update about
   the revised timeline”. Select it and press Ctrl+Alt+P. Expect a rewrite,
   not an answer to the draft. Leave the active window unchanged during the request.
3. Select the replacement and press Ctrl+Alt+Z to exercise guarded undo.
   Try Ctrl+Alt+C on “plan a searchable project dashboard” for Detailed Mode.
4. Press Ctrl+Alt+X to pause. Confirm the refinement shortcuts do not submit
   text while paused. Resume and verify that the tray can reopen the dashboard.
5. Under Safety & system, verify that auto-select is disabled by default.
   Open Report AI output and cancel the public issue warning. No report should
   be sent. Withdraw consent. Model refresh and refinement should stop.
6. Remove the test key, quit and relaunch to verify the consent and key prompts.
   Uninstall via Windows Settings after testing. Revoke the reviewer key separately.

## AI and privacy declarations

Declare live generative AI. Gemini receives the selected text and mode instructions
and can return inaccurate or inappropriate content. Model refresh also contacts
Google. The app checks provider safety and completion status, rejects certain
secret patterns and offers user-initiated reports. No prompt or response is
attached to a report. Use only synthetic input during review.
