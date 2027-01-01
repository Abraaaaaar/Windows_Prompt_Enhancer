# Loaded by ci-test-sign.ps1 in Windows PowerShell 5.1. No actions on import.
function Start-PackagedProbe([string]$ApplicationId, [string]$FullName) {
    # Activate by AUMID, never by EXE path. Bound the COM call even in session 0.
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using Microsoft.Win32.SafeHandles;
using System.Text;

public static class PackagedProbe {
    [ComImport, Guid("45BA127D-10A8-46EA-8AB7-56EA9078943C")]
    private class ActivationManager {}

    [ComImport, Guid("2E941141-7F97-4756-BA1D-9DECDE894A3D"),
     InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IActivationManager {
        [PreserveSig]
        int ActivateApplication([MarshalAs(UnmanagedType.LPWStr)] string id,
            [MarshalAs(UnmanagedType.LPWStr)] string args, uint options, out uint pid);
    }

    [DllImport("kernel32.dll")]
    private static extern SafeProcessHandle OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("kernel32.dll")]
    private static extern uint WaitForSingleObject(SafeProcessHandle process, uint milliseconds);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, ExactSpelling=true)]
    private static extern int GetPackageFullName(SafeProcessHandle process, ref uint length, StringBuilder name);
    [DllImport("user32.dll")]
    private static extern IntPtr GetDpiAwarenessContextForProcess(SafeProcessHandle process);
    [DllImport("user32.dll")]
    private static extern bool AreDpiAwarenessContextsEqual(IntPtr a, IntPtr b);

    public static string Dpi { get; private set; }

    // Sample inside the activation task before PowerShell resumes. Never query
    // the runner's default context or attribute a recycled PID to the package.
    public static string ReadDpi(uint pid, string expected) {
        try {
            // PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE
            using (var p = OpenProcess(0x00101000, false, pid)) {
                if (p.IsInvalid) return "process unavailable";
                uint size = 128;
                var name = new StringBuilder((int)size);
                if (GetPackageFullName(p, ref size, name) != 0 ||
                    name.ToString() != expected) return "identity unverified";
                string[] labels = {"unaware", "system", "PerMonitor", "PerMonitorV2", "unaware GDI scaled"};
                string result = "unavailable";
                for (int sample = 0; sample < 30; sample++) {
                    var context = GetDpiAwarenessContextForProcess(p);
                    if (context != IntPtr.Zero) {
                        for (int i = 0; i < labels.Length; i++) {
                            if (AreDpiAwarenessContextsEqual(context, new IntPtr(-1-i))) {
                                result = labels[i];
                                break;
                            }
                        }
                    }
                    if (result == "PerMonitorV2" || WaitForSingleObject(p, 10) != 258) break;
                }
                return result;
            }
        } catch (EntryPointNotFoundException) { return "API unavailable"; }
    }

    public static uint Launch(string id, string expected) {
        var task = Task.Run(() => {
            var manager = (IActivationManager)new ActivationManager();
            uint pid;
            int hr = manager.ActivateApplication(id, "--print-config", 2, out pid); // AO_NOERRORUI
            Marshal.ThrowExceptionForHR(hr);
            Dpi = ReadDpi(pid, expected);
            return pid;
        });
        if (!task.Wait(30000)) throw new TimeoutException("Activation timed out.");
        return task.Result;
    }
}
'@
    $processId = [PackagedProbe]::Launch($ApplicationId, $FullName)
    if (!$processId) { throw 'Windows returned no activated process ID.' }
    # A successful short-lived CLI can already have exited by the time COM returns.
    $process = Get-Process -Id $processId -ErrorAction SilentlyContinue
    if ($process) {
        if (!$process.WaitForExit(60000)) { throw 'Packaged CLI did not exit.' }
        if ($null -ne $process.ExitCode -and $process.ExitCode -ne 0) {
            throw 'Packaged CLI returned an error.'
        }
    }
    return [PackagedProbe]::Dpi
}

function Get-InstalledManifestEvidence([string]$InstallLocation) {
    # build_exe.py verified the embedded resource in this exact onedir EXE.
    $installed = Join-Path $InstallLocation 'PromptChord.exe'
    $built = Get-FileHash -LiteralPath 'dist\PromptChord\PromptChord.exe' -Algorithm SHA256
    if (!$built.Hash -or (Get-FileHash -LiteralPath $installed -Algorithm SHA256).Hash -ne $built.Hash) {
        throw 'Installed EXE differs from the verified build.'
    }
    return 'matches PMv2-verified build (SHA256)'
}

function Assert-HostedTestJob {
    if ($env:GITHUB_ACTIONS -ne 'true' -or $env:PHASE8H_RUNNER -ne 'github-hosted' -or
        $env:GITHUB_REF -ne 'refs/heads/store/msix-packaging' -or $env:RUNNER_OS -ne 'Windows') {
        throw 'MSIX lifecycle checks require the hosted Windows test job.'
    }
}

function Invoke-PackageWack([string]$FullName, [string]$InstallLocation) {
    Assert-HostedTestJob
    & ./build/ci/Scripts/python.exe -I -B "$PSScriptRoot\ci_wack.py" $FullName $InstallLocation
    if ($LASTEXITCODE -ne 0) { throw 'WACK did not pass. See the sanitized report.' }
}

function Test-ProvisionalPackage([string]$PackagePath) {
    $ErrorActionPreference = 'Stop'
    Assert-HostedTestJob
    $name = 'Local.WindowsPromptEnhancer'
    $publisher = 'CN=Local Packaging Test'
    $report = 'build/msix-lifecycle.txt'
    $results = [ordered]@{ Installation = 'not run'; Activation = 'not run'; WACK = 'not run'; Removal = 'not run' }
    $attempted = $false
    $stage = 'Installation'
    try {
        if (Get-AppxPackage -Name $name) { throw 'Existing registration detected. Leaving it untouched.' }
        $attempted = $true
        Add-AppxPackage -Path $PackagePath
        $pkg = Get-AppxPackage -Name $name
        if (@($pkg).Count -ne 1 -or $pkg.Name -ne $name -or $pkg.Publisher -ne $publisher -or
            $pkg.Version -ne '1.0.0.0' -or "$($pkg.Architecture)" -ne 'X64' -or
            "$($pkg.Status)" -ne 'Ok' -or !$pkg.PackageFamilyName) {
            throw 'Unexpected installed identity, architecture, version or status.'
        }
        $manifest = Get-AppxPackageManifest -Package $pkg.PackageFullName
        $app = $manifest.Package.Applications.Application
        if ($app.Id -cne 'PromptEnhancer' -or $app.Executable -ne 'PromptChord.exe') {
            throw 'Unexpected installed application entry point.'
        }
        $results.Installation = 'passed (registered x64 1.0.0.0)'
        $stage = 'Activation'
        $config = Join-Path $env:LOCALAPPDATA "Packages\$($pkg.PackageFamilyName)\LocalState\config.json"
        if ($env:WPE_CONFIG_PATH -or (Test-Path -LiteralPath $config)) {
            throw 'Cannot establish a clean first-run state.'
        }
        $stage = 'InstalledEXE'
        $results.InstalledEXE = Get-InstalledManifestEvidence $pkg.InstallLocation
        $stage = 'Activation'
        $results.ProcessDPI = Start-PackagedProbe "$($pkg.PackageFamilyName)!$($app.Id)" $pkg.PackageFullName
        $settings = Get-Content -LiteralPath $config -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($settings.privacy_notice_accepted -isnot [bool] -or $settings.privacy_notice_accepted -or
            $settings.auto_select_enabled -isnot [bool] -or $settings.auto_select_enabled) {
            throw 'First-run settings failed privacy checks.'
        }
        $results.Activation = 'passed (AUMID and fresh private defaults)'
        $stage = 'WACK'
        Invoke-PackageWack $pkg.PackageFullName $pkg.InstallLocation
        $results.WACK = 'passed'
        if ($results.ProcessDPI -ne 'PerMonitorV2') {
            $stage = 'DpiVerification'
            throw 'Installed process PMv2 not established.'
        }
    } catch {
        $results[$stage] = 'failed'
        throw
    } finally {
        try {
            if ($attempted) {
                $results.Removal = 'failed'
                # Also clean up partial registration after a deployment error.
                $current = Get-AppxPackage -Name $name
                if ($current) {
                    if (@($current).Count -ne 1 -or $current.Name -ne $name -or
                        $current.Publisher -ne $publisher -or $current.Version -ne '1.0.0.0' -or
                        "$($current.Architecture)" -ne 'X64') {
                        throw 'Refusing to remove an unexpected package.'
                    }
                    Remove-AppxPackage -Package $current.PackageFullName
                    if (Get-AppxPackage -Name $name) { throw 'Package still registered after removal.' }
                    $results.Removal = 'passed (registration absent)'
                } elseif ($results.Installation -like 'passed*') {
                    throw 'Registration disappeared before the removal test.'
                } else {
                    $results.Removal = 'no registration to remove'
                }
            }
        } finally {
            $results.GetEnumerator() | ForEach-Object { "- MSIX $($_.Key) $($_.Value)" } |
                Set-Content -LiteralPath $report -Encoding ASCII
        }
    }
}
