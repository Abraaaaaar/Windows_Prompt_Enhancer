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

## DPI verification for the Windows build

The original PMv2 executables at `ef96314` lacked a top-level Win32
`assemblyIdentity`. The only identity described the Common Controls dependency.
Windows could read PerMonitorV2, but the Windows SDK manifest validator rejected
both builds with error `10100ba` (missing definition identity). Adding the EXE's
own identity as the first child of `assembly` fixed that validation error on both
builds. This identity is separate from the MSIX publisher and Store identity.

To reproduce from a Developer PowerShell with the Windows SDK installed, run
the following for the directory build and repeat with `dist\PromptChord.exe`.

```powershell
mt.exe -nologo "-inputresource:dist\PromptChord\PromptChord.exe;#1" -validate_manifest -out:build\checked.manifest
```

The hosted workflow checks the installed file's SHA-256 against the directory
build, reads the activated process DPI context and validates the installed
manifest using `mt.exe`. It also calls `CreateActCtxW` on both paths from the
same unpackaged process. Error 5 on only the installed path means Windows denied
that activation-context query even though ordinary reads succeeded. This probe
cannot establish which API failed inside WACK. If TEST92 reports a processing
failure, preserve that finding separately from its final awareness label.
Neither probe overrides a WACK warning or failure.

## Blocked executables (TEST88)

The local PyInstaller analysis table showed that an unrelated tool directory
on PATH supplied a downlevel UCRT bundle. Its ucrtbase.dll imports CreateProcessW
and contains a cmd.exe string. MSIX staging omits that DLL and the accompanying
Windows core and CRT API-set forwarders from the top-level _internal directory.
The package's minimum Windows build is 19041 and uses the
[system Universal CRT](https://learn.microsoft.com/en-us/cpp/windows/universal-crt-deployment).
The standalone build is unchanged. Check the installed package on Windows
after changing dependencies or the minimum OS version.

The local PE import scan also found CreateProcessW in the PyInstaller EXE,
python313.dll, tcl86t.dll and win32process.pyd, plus ShellExecute variants in
win32api.pyd and shell.pyd. Tcl also contains a cmd.exe string. A static
reference alone cannot establish whether a process launched. Retain these
required components. PromptChord uses OS associations for opening its settings
file and links. Review the sanitized component/reference pairs from TEST88
against the actual runner build before attributing any remaining findings.
The local runtime file count and WACK message count are independent.

### Phase 8H.2K local trace

The Phase 8H.2J sanitizer rendered both bare cmd and cmd.exe as cmd.exe.
Its unknown group represented 23 messages, not 23 observed process launches.
The original report did not retain the paths. The new report preserves the
distinction and recognizes the 23 candidate basenames in CMD_CANDIDATES.

Local provisional MSIX SHA-256
`97a0279c0bb0bbe87c1bf914a06f2626b992a8cb1b24677e90dd49d37fc5aa90`.
Scan each decompressed MSIX entry for the case-insensitive ASCII byte pattern
`\bcmd\b`, excluding the three already attributed files PromptChord.exe,
python313.dll and tcl86t.dll. This produced 176 hits across 23 files.

* 17 Tcl/Tk scripts and modules contained command names or variables.
  Only _tcl_data/init.tcl contained the literal cmd.exe. InitWinEnv sets
  COMSPEC to that value only if missing. This assignment launches no process.
* _socket.pyd describes the ioctl cmd argument. The base_library.zip match
  was an error string in os.pyc. tk86t.dll contained a command usage string.
* _rust.pyd, libssl-3.dll and libcrypto-3.dll contained diagnostic and
  formatting strings including cmd names or values.

The matching count is a hypothesis about TEST88 attribution. The remote build
had 1,661 staged files versus 1,660 locally. Confirm against the next hosted
report before attributing individual warnings. Keep runtime files intact.

### Phase 8H.2L launch investigation

Run 53149700236 retained four unknown reference types. A local scan of the
Phase 8H.2J package (2K only changed reporting) found the following evidence.

| Component | Unknown messages | Local observations |
| --- | ---: | --- |
| PromptChord.exe | 2 | CreateProcessW import already attributed. Multiple other bare tokens overlap Windows utility names. |
| python313.dll | 1 | CreateProcessW and CRT system/spawn imports. ShellExecuteW string present. |
| shell.pyd | 1 | ShellExecuteExW already attributed. Shell COM interface names and short token matches are ambiguous. |

Neither a PE import nor a byte match recovers a discarded WACK target.
The diagnostic fallback now checks the target phrase against fixed names and
distinguishes unresolved launch APIs from unresolved blocked targets.

For local tracing, assign a fresh Python test process to a Windows Job Object
before importing pytest. Read TotalProcesses minus the original process after
the tests, and count Python audit events for subprocess, system, exec, spawn,
startfile and browser opens without recording arguments. A separate control
recorded one deliberate child. The 96-test selection (phase1_phase2, word_undo,
shutdown, output_safety, real Tk surfaces and privacy setup) recorded zero
children and zero launch requests. These tests use simulated services and
mocked browser actions. User-directed settings and website actions can open
external handlers. Brokered processes outside the job are outside this check.
Application Control blocked the local frozen CLI with error 4551 before
startup. Packaged process creation remains unverified by this trace.

### Phase 8H.2M hosted CLI trace

The lifecycle job subscribes to Win32_ProcessStartTrace before AUMID activation
with --print-config. It matches the returned PID and image, then counts direct
children from the root start time. The shell subset includes cmd, powershell
and pwsh. A separate hostname.exe child of the PowerShell runner checks event
delivery after the CLI exits. Only counts or fixed status labels enter the report.
Missing or ambiguous events and subscription failures are inconclusive.
Any detected child or inconclusive result prevents a passing job. The trace
is recorded before WACK so it survives an unrelated kit failure.

This is a bounded startup observation. Event loss, brokered launches and
interactive workflows outside the CLI probe remain outside its guarantees.
