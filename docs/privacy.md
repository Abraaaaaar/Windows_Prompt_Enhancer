# PromptChord privacy notice

Publisher: Abrar Labib · Notice version 3 · Pending publication

PromptChord uses Google Gemini to rewrite text for adults aged 18+ working in
professional or business settings. Use it only in a [supported region](https://ai.google.dev/gemini-api/docs/available-regions).
The EEA, Switzerland and the UK require paid Gemini services. You supply your
own API key and are responsible for any provider charges.

## What leaves your device

When you trigger a refinement, the desktop app uses the clipboard to read the
selection. Check the window and highlight just the text you want to send.
Some editors copy a whole line without a selection. PromptChord checks for
known cases but cannot verify the selection in every application.

Auto-select is off by default. If you enable it and list an app, PromptChord
asks each time it detects an empty selection in a supported field. The dialog
shows the app and length. Choosing **Send entire field** can send a whole
document. Cancel or let the dialog time out to stop the operation.

The app sends the draft, rewriting instructions, selected mode's system prompt
(including any custom instructions), model and generation settings to Google
over HTTPS using your key. Google also receives connection and usage information.
Refreshing the model list contacts Google with your key without sending a draft.
The developer does not operate a prompt relay. The app listens for configured
shortcuts and does not maintain a keystroke history.

Do not send personal data, credentials, private keys, confidential material or
another person's information. The app checks for a limited set of secret patterns.
It cannot recognize every sensitive value. AI output can replace the selection
automatically. Review it before relying on it or sending it elsewhere.

## Google processing

Under [Google's Gemini API terms](https://ai.google.dev/gemini-api/terms),
where unpaid processing terms apply, Google may use inputs and outputs to improve
products and human reviewers may read them. Under paid processing terms Google
does not use prompts or responses for product improvement, but may retain them
for a limited period for safety, abuse prevention and legal obligations.
Google's terms describe regional exceptions, usage data and retention.
See also [Google's privacy policy](https://policies.google.com/privacy).

## Local storage and controls

- Windows Credential Manager holds the key. In **Safety & system**, choose
  **Remove** to delete the stored key. Copies of the app using the same Windows
  credential may share it. Removing it locally does not revoke it at Google.
  Revoke a compromised key with the provider.
- Settings, consent, shortcuts, app allowlists and custom instructions persist
  in local configuration files. Avoid putting secrets in custom instructions.
  Use **Open config.json** to inspect your settings. A packaged installation can
  copy settings from a standalone installation once, leaving the original intact.
  Review and remove unwanted custom modes and allowlist entries in the dashboard.
- PromptChord temporarily holds a copy of supported clipboard formats in memory.
  It clears the captured draft from the clipboard before contacting Gemini and
  attempts to restore the previous contents if you have not copied something
  else. Some formats cannot be restored. PromptChord requests Windows history
  and cloud sync exclusions for its own writes. Other apps, the original copy,
  clipboard tools and the destination document may retain data. A manual copy
  remains on the clipboard until replaced or cleared.
- PromptChord keeps the latest eligible original and rewrite in memory for
  up to 10 minutes for undo. Successful undo, a newer replacement, withdrawal
  or exit releases that text. A manual insertion dialog closes after 10 minutes
  or sooner if dismissed, replaced or consent is withdrawn. Session counters
  reset on exit. The app does not maintain a disk history of rewrites.
- **Safety & system → Withdraw consent** stops new Gemini requests and clears
  undo and pending results. It cannot recall earlier submissions or reverse an
  edit already made. Restart and review setup to opt back in. If settings
  cannot be saved, withdrawal applies only for the session. Remove the stored
  key separately before uninstalling if desired.

## Website visits

The [PromptChord website](https://abraaaaaar.github.io/Prompt_Chord/) uses
[GitHub Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages).
GitHub logs visitor IP addresses for security. The website's examples run in
your browser without sending text to Gemini.

## Reporting and contact

**Report AI output** opens a public GitHub issue form after confirmation. No
prompt, response, key, screenshot or diagnostic payload is attached. Opening
GitHub involves a separate service subject to [GitHub's privacy statement](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement).
Only submit a general description. Public reports and your GitHub identity can
be visible to anyone. Never post private details, including for a privacy request.

For private support, privacy requests or AI output concerns, email
[support.promptchord@gmail.com](mailto:support.promptchord@gmail.com).
Include only a general description. Do not send API keys, prompts, responses,
personal data or screenshots containing confidential information. The support
mailbox receives your email address and the information you choose to include
so the maintainer can respond. Sending a support email is optional.
For information held by Google, use Google's privacy controls.
