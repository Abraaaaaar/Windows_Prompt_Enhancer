# PromptChord privacy notice

Draft for publisher review · Notice version 2

PromptChord uses Google Gemini to rewrite text for adults working in
professional or business settings. Use it only in a [supported region](https://ai.google.dev/gemini-api/docs/available-regions).
The EEA, Switzerland and the UK require paid Gemini services. You supply your
own API key and are responsible for any provider charges.

## What leaves your device

When you trigger a refinement, the desktop app uses the clipboard to read the
selection. If you enable auto-select for an application, the app can select and
send the entire focused field or document when it cannot capture a selection.
Check the active window and selection before using a shortcut.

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
- Drafts and responses are used in memory for editing and undo. Session counters
  reset on exit. The app does not maintain a disk history of rewrites. Other apps,
  clipboard history or sync, and the destination document may retain copies.
  Closing the app cannot delete those copies.
- **Safety & system → Withdraw consent** stops new Gemini requests. Restart and
  review setup to opt back in. Withdrawal cannot recall earlier submissions.
  Remove the stored key separately before uninstalling if desired.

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
