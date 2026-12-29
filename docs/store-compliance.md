# Store submission review

This is a checklist for the publisher. No Store declarations have been filed.

## Phase 6 handoff

**Hold submission.** The local 1.0.0.0 x64 MSIX uses a test publisher.
The application source version remains 0.1.0. Do not upload the provisional
file or the review ZIP. Confirm the proposed package version and compare with
any previous Store version first.

- Verify the developer account, reserve PromptChord, and confirm rights to the
  name, artwork, bundled dependencies and redistribution. Review the proprietary
  end-user terms separately with the publisher.
- Use [listing copy](store-listing.md) and [reviewer notes](store-reviewer-notes.md)
  after review. Confirm the public support route, approved privacy URL, age
  questionnaire, audience, markets, AI declarations and full-trust justification.
- The screenshots are source UI previews with simulated package status and
  no personal data. Compare them against the installed release before uploading.
- Run the [Windows App Certification Kit](https://learn.microsoft.com/en-us/windows/uwp/debug-test-perf/windows-app-certification-kit)
  and the installed-app checks below on a trusted Windows test device. Preserve
  the report and resolve failures. Retest after changing package identity.
- Follow Microsoft's [readiness checklist](https://learn.microsoft.com/en-us/windows/apps/publish/store-readiness-checklist)
  and [MSIX requirements](https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/msix/app-package-requirements).

## Rebuild with the verified publisher identity

In the ignored build directory, create store-identity.json with exactly three
string fields named Name, Publisher and PublisherDisplayName. Copy the values
verbatim from Partner Center's Product identity page. Do not include credentials.
The build checks the local format and rejects known placeholders. Only Partner
Center can confirm ownership. Changing the identity creates a separate package
family and a different settings folder.

From the repository root, using the project's virtual environment and SDK:

```powershell
.venv\Scripts\python.exe scripts\build_exe.py --onedir
if ($LASTEXITCODE) { throw "Desktop build failed" }
.venv\Scripts\python.exe scripts\build_msix.py --makeappx build\sdk\bin\10.0.26100.0\x64\makeappx.exe --package-version 1.0.0.0 --store-identity build\store-identity.json
if ($LASTEXITCODE) { throw "MSIX build failed" }
```

Verify the candidate manifest, new checksum, declared publisher and restricted
capability before review. These commands do not submit or install anything.

## Suggested listing disclosure

PromptChord uses live generative AI from Google Gemini to rewrite
selected text in desktop apps. The result can replace your selection. Review
the output for errors. Optional auto-select may submit the entire focused field
in apps you choose. Requires internet access and your own eligible Gemini API
key. Charges may apply. Intended for professional or business use by adults
18 and older in supported markets. Paid API service required in the EEA,
Switzerland and UK. Do not submit personal or confidential information.

## Decisions before distribution

1. Confirm the intended distribution and bring-your-own-key design with the
   [Gemini API terms](https://ai.google.dev/gemini-api/terms) and
   [available regions](https://ai.google.dev/gemini-api/docs/available-regions).
   The confirmation screen relies on user declarations. It cannot verify age,
   location, billing status, or prevent access by minors. Restrict the audience
   and markets accordingly. Keep markets closed where compliance is uncertain.
   A direct link does not restrict who can use the app. Recheck requirements
   when provider terms or distribution change.
2. Review the privacy draft, identify the publisher and confirm that
   support.promptchord@gmail.com is monitored. Check support email retention
   and deletion practices. Publish the approved notice at a stable public HTTPS
   URL and enter it in Partner Center. Test access without sign-in. Confirm any
   applicable jurisdiction-specific rights, retention and deletion obligations.
3. Declare live AI in Partner Center and metadata. Complete the age questionnaire
   accurately. Review [Store policies](https://learn.microsoft.com/en-us/windows/apps/publish/store-policies)
   sections 10.3, 10.5 and 11.16. Verify the report link at release and whenever
   repository visibility changes. A private repository needs a replacement channel.
4. Assign a maintainer to monitor incoming AI reports, remove exposed sensitive
   information where possible, assess severity, reproduce with synthetic input,
   take corrective action and record the outcome without retaining user content.
   Review severe issues promptly and suspend affected functionality if necessary.
   Test [Gemini safety settings](https://ai.google.dev/gemini-api/docs/safety-settings)
   against benign and harmful cases for each supported model. Filters alone do
   not guarantee policy compliance. Verify service access, quotas and provider
   handling on an authorized test project before submission.

## Reviewer access and checks

Arrange an authorized reviewer access method with the provider and Microsoft.
Do not embed a personal or production key, put it in a public issue or ship it
in the package. Confirm a reviewer can exercise the actual service before filing.
If authorized, use a dedicated test project with appropriate restrictions, a
limited quota, secure provisioning and prompt revocation after testing.

On a trusted installed build, review the setup notice and both confirmations,
configure the approved test key, and use synthetic text in Notepad. Test General
and Detailed modes, undo, model refresh and auto-select with a test allowlist.
Confirm that withdrawal blocks refinements and refresh, that reopening asks for
consent, and that removing the key clears the Windows credential. Check the AI
report warning and cancel before posting. Retest packaged updates and uninstall.
The unsigned build's installation and runtime checks remain outstanding.
