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
    if ($case -eq 'earlyexit') { return 'process unavailable' }
    if ($case -eq 'unaware') { return 'unaware' }
    return 'PerMonitorV2'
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
foreach ($case in 'success','existing','partial','blocked','stale','missing','consent','wackerror','stuck','mismatch','earlyexit','unaware','foreign') {
    $state = @{installed=($case -eq 'existing'); removed=$false; activated=$false; report=''}
    if ($case -eq 'foreign') { $fixture.Publisher = 'CN=Unexpected' }
    $failed = $false
    try { Test-ProvisionalPackage 'fixture.msix' } catch { $failed = $true }
    $stage = switch ($case) {
        'success' { 'Removal passed' }
        'stuck' { 'Removal failed' }
        'wackerror' { 'WACK failed' }
        'mismatch' { 'InstalledEXE failed' }
        { $_ -in 'earlyexit','unaware' } { 'DpiVerification failed' }
        { $_ -in 'existing','partial','foreign' } { 'Installation failed' }
        default { 'Activation failed' }
    }
    if ($failed -ne ($case -ne 'success') -or $state.report -notmatch $stage -or
        [bool]$state.wack -ne ($case -in 'success','wackerror','stuck','earlyexit','unaware') -or
        ($case -eq 'wackerror' -and $state.report -notmatch 'ProcessDPI PerMonitorV2') -or
        ($case -eq 'earlyexit' -and $state.report -notmatch 'ProcessDPI process unavailable') -or
        ($case -eq 'unaware' -and $state.report -notmatch 'ProcessDPI unaware') -or
        $state.removed -ne ($case -notin 'existing','foreign') -or
        $state.installed -ne ($case -in 'existing','foreign','stuck')) {
        throw "Unexpected result for $case - $($state.report)"
    }
    Write-Host "Passed simulation $case"
}
