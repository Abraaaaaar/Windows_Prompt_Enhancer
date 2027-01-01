# No deployment, trust changes or actual process activation in these tests.
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\..\scripts\ci-msix-lifecycle.ps1"

function Assert-HostedTestJob {}
function Get-AppxPackage($Name) {
    if ($Name -ne 'Local.WindowsPromptEnhancer') { throw 'Unexpected lookup' }
    if ($state.installed) { return $fixture }
}
function Add-AppxPackage($Path) {
    if ($Path -ne 'fixture.msix') { throw 'Unexpected path' }
    $state.installed = $true
    if ($case -eq 'partial') { throw 'Simulated partial registration' }
}
function Get-AppxPackageManifest($Package) {
    [xml]'<Package><Applications><Application Id="PromptEnhancer" Executable="PromptChord.exe"/></Applications></Package>'
}
function Remove-AppxPackage($Package) {
    if ($Package -cne 'fixture_full') { throw 'Unexpected removal target' }
    $state.removed = $true
    if ($case -ne 'stuck') { $state.installed = $false }
}
function Get-InstalledManifestEvidence($InstallLocation) {
    if ($InstallLocation -ne 'fixture_dir' -or $case -eq 'mismatch') { throw 'Unexpected binary' }
    return 'matches PMv2-verified build (SHA256)'
}
function Start-PackagedProbe($ApplicationId, $FullName) {
    if ($FullName -cne 'fixture_full') { throw 'Unexpected package' }
    if ($ApplicationId -cne 'fixture_family!PromptEnhancer') { throw 'Unexpected AUMID' }
    if ($case -eq 'blocked') { throw 'Simulated activation failure' }
    $state.activated = $true
    $dpi = switch ($case) {
        'earlyexit' { 'process unavailable' }
        'unaware' { 'unaware' }
        default { 'PerMonitorV2' }
    }
    return [pscustomobject]@{ProcessId=100; Dpi=$dpi}
}
function Register-WmiEvent($Query,$SourceIdentifier) {
    if ($case -eq 'denied') { throw 'denied' }
    $state.monitor = $true
}
function Unregister-Event($SourceIdentifier) { $state.monitor = $false }
function Remove-Event($SourceIdentifier) {}
function Start-Sleep($Milliseconds) {}
function Start-Process($FilePath,$WindowStyle,[switch]$PassThru) {
    $control = [pscustomobject]@{Id=200; ExitCode=0}
    $control | Add-Member ScriptMethod WaitForExit { return $true }
    return $control
}
function Get-Event($SourceIdentifier) {
    function Emit-Start($id,$parent,$name,$time) {
        @{SourceEventArgs=@{NewEvent=@{ProcessID=$id;ParentProcessID=$parent;ProcessName=$name;TIME_CREATED=$time}}}
    }
    Emit-Start 100 99 'PromptChord.exe' 10
    Emit-Start 101 100 'old.exe' 9
    Emit-Start 102 99 'unrelated.exe' 11
    if ($case -ne 'noControl') { Emit-Start 200 $PID 'hostname.exe' 15 }
    if ($case -eq 'child') {
        Emit-Start 103 100 'cmd.exe' 12
        Emit-Start 104 100 'private.exe' 13
    }
}
function Invoke-PackageWack($FullName, $InstallLocation) {
    if ($InstallLocation -ne 'fixture_dir') { throw 'Unexpected install location' }
    if (!$state.activated -or $FullName -cne 'fixture_full' -or !$state.installed) { throw 'Unexpected WACK target' }
    $state.wack = $true
    if ($case -eq 'wackerror') { throw 'Simulated WACK failure' }
}
function Test-Path($LiteralPath) {
    if ($LiteralPath -notlike '*\Packages\fixture_family\LocalState\config.json') { throw 'Unexpected state path' }
    return $case -eq 'stale'
}
function Get-Content($LiteralPath, [switch]$Raw, $Encoding) {
    if (!$state.activated) { throw 'No activation' }
    if ($case -eq 'missing') { throw 'Missing configuration' }
    if ($case -eq 'consent') { return '{"privacy_notice_accepted":true,"auto_select_enabled":false}' }
    return '{"privacy_notice_accepted":false,"auto_select_enabled":false}'
}
function Set-Content($LiteralPath, $Encoding) {
    process { $state.report += "$_ " }
}

$fixture = [pscustomobject]@{
    Name='Local.WindowsPromptEnhancer'; Publisher='CN=Local Packaging Test'
    PackageFullName='fixture_full'; PackageFamilyName='fixture_family'
    Version='1.0.0.0'; Architecture='X64'; Status='Ok'; InstallLocation='fixture_dir'
}
foreach ($case in 'success','existing','partial','blocked','stale','missing','consent','wackerror','stuck','mismatch','earlyexit','unaware','child','denied','noControl','foreign') {
    $state = @{installed=($case -eq 'existing'); removed=$false; activated=$false; report=''}
    if ($case -eq 'foreign') { $fixture.Publisher = 'CN=Unexpected' }
    $failed = $false
    try { Test-ProvisionalPackage 'fixture.msix' } catch { $failed = $true }
    $stage = switch ($case) {
        'success' { 'Removal passed' }
        'stuck' { 'Removal failed' }
        'wackerror' { 'WACK failed' }
        'mismatch' { 'InstalledEXE failed' }
        { $_ -in 'child','denied','noControl' } { 'ChildVerification failed' }
        { $_ -in 'earlyexit','unaware' } { 'DpiVerification failed' }
        { $_ -in 'existing','partial','foreign' } { 'Installation failed' }
        default { 'Activation failed' }
    }
    if ($failed -ne ($case -ne 'success') -or $state.report -notmatch $stage -or
        [bool]$state.wack -ne ($case -in 'success','wackerror','stuck','earlyexit','unaware','child','denied','noControl') -or
        $state.monitor -or $state.report -match 'private.exe' -or
        ($case -eq 'child' -and $state.report -notmatch 'direct children 2, command shells 1') -or
        ($case -in 'noControl','denied' -and $state.report -notmatch 'ProcessTrace inconclusive') -or
        ($case -eq 'wackerror' -and $state.report -notmatch 'ProcessTrace direct children 0') -or
        ($case -eq 'wackerror' -and $state.report -notmatch 'ProcessDPI PerMonitorV2') -or
        ($case -eq 'earlyexit' -and $state.report -notmatch 'ProcessDPI process unavailable') -or
        ($case -eq 'unaware' -and $state.report -notmatch 'ProcessDPI unaware') -or
        $state.removed -ne ($case -notin 'existing','foreign') -or
        $state.installed -ne ($case -in 'existing','foreign','stuck')) {
        throw "Unexpected result for $case - $($state.report)"
    }
    Write-Host "Passed simulation $case"
}
