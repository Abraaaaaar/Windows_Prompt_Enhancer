# PromptChord Windows release environment

Use CPython 3.13.13 x64 on Windows and a fresh virtual environment. Run each
command from the repository root in PowerShell and stop on failure. Use a new
folder if the example path is already occupied. Keep development installs separate.

```powershell
py -3.13 -m venv build\phase8f
$python = "build\phase8f\Scripts\python.exe"
Get-Content requirements-release.lock | Where-Object { $_ -match '^pip==' } | Set-Content build\phase8f\bootstrap.txt -Encoding ascii
& $python -m pip --isolated --disable-pip-version-check install --only-binary=:all: --require-hashes -r build\phase8f\bootstrap.txt
& $python -m pip --isolated --disable-pip-version-check install --only-binary=:all: --require-hashes -r requirements-release.lock
& $python scripts\release_check.py --notices
& $python scripts\release_check.py --audit
```

The offline check compares installed names and versions and runs pip check.
Hash verification happens at installation. Always start clean because pip may
skip verification for packages already installed. The online audit queries PyPI
using only locked project names and versions. A nonzero exit requires review,
including incomplete lookups, withdrawn wheels or active advisories.

## Phase 8F review

The release lock upgrades pip 26.0.1 to 26.3.1. Pillow 13.0.0 has an open
[ImageMath advisory](https://osv.dev/vulnerability/GHSA-rr9w-vmjp-9cg9).
PromptChord loads bundled artwork and has no direct ImageMath use. The build
excludes PIL.ImageMath and PIL._imagingmath. Keep the finding visible. Check
for a fixed wheel before release and inspect the frozen archive and native
extensions for both modules, then smoke-test icons and dashboard rendering.

Review build/Python-Wheel-Notices.txt alongside the packaged files. This
inventory also covers tools that may not ship. Review bundled native libraries,
Python, fonts and redistribution obligations separately, including pynput and
pystray. Retain the final notices with the release artifacts.

## Regression and packaging

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
& $python -B -m pytest -q -p no:cacheprovider
```

Use the [Store build commands](store-compliance.md) with --release after review.
Record the commit, lock digest, Python installer, Windows SDK version and final
package digest. The lock reproduces Python dependency inputs. Windows tooling,
timestamps and signing can still affect binary output.

For upgrades, review direct and transitive changes and verify the exact compatible
wheel SHA-256 on PyPI. Update the lock and repeat the clean installation, audit,
notice generation, tests and packaging checks before adopting the change.
