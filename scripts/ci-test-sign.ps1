# Windows PowerShell on a disposable GitHub-hosted runner only.
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:PHASE8H_RUNNER -ne 'github-hosted' -or
    $env:GITHUB_REF -ne 'refs/heads/store/msix-packaging' -or $env:RUNNER_OS -ne 'Windows') {
    throw 'Refusing to create a test certificate outside the hosted Windows test job.'
}

$tool = Join-Path $env:SDK_BIN 'signtool.exe'
$source = 'dist\PromptChord_1.0.0.0_x64_provisional_unsigned.msix'
$originalHash = (Get-FileHash $source).Hash
$copy = Join-Path $env:RUNNER_TEMP 'PromptChord-test.msix'
Copy-Item -LiteralPath $source -Destination $copy

Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [IO.Compression.ZipFile]::OpenRead($copy)
try {
    $reader = [IO.StreamReader]::new($zip.GetEntry('AppxManifest.xml').Open())
    try { $identity = ([xml]$reader.ReadToEnd()).Package.Identity }
    finally { $reader.Dispose() }
    if ($identity.Name -ne 'Local.WindowsPromptEnhancer' -or
        $identity.Publisher -ne 'CN=Local Packaging Test' -or
        $identity.ProcessorArchitecture -ne 'x64' -or $identity.Version -ne '1.0.0.0' -or
        $zip.GetEntry('AppxSignature.p7x')) {
        throw 'Expected the unsigned provisional x64 test package.'
    }
} finally { $zip.Dispose() }

# The private key never leaves CurrentUser\My. Only the public leaf is trusted.
$cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject $identity.Publisher `
    -KeyAlgorithm RSA -KeyLength 2048 -KeyExportPolicy NonExportable -HashAlgorithm SHA256 `
    -CertStoreLocation Cert:\CurrentUser\My -NotAfter (Get-Date).AddDays(1)
try {
    $thumb = $cert.Thumbprint
    $public = Join-Path $env:RUNNER_TEMP 'PromptChord-test.cer'
    Export-Certificate -Cert $cert -FilePath $public | Out-Null
    Import-Certificate -FilePath $public -CertStoreLocation Cert:\LocalMachine\TrustedPeople | Out-Null
    & $tool sign /fd SHA256 /sha1 $thumb /s My $copy
    if ($LASTEXITCODE -ne 0) { throw 'Signing failed.' }
    & $tool verify /pa /v $copy
    if ($LASTEXITCODE -ne 0) { throw 'MSIX signature verification failed.' }
    if ((Get-FileHash $source).Hash -ne $originalHash) { throw 'Unsigned input changed.' }
    "- Disposable test MSIX SHA256 $((Get-FileHash $copy).Hash)" |
        Set-Content build/test-signatures.txt -Encoding ASCII
    # Keep the public test leaf trusted through removal, including failure paths.
    . "$PSScriptRoot\ci-msix-lifecycle.ps1"
    Test-ProvisionalPackage -PackagePath $copy
} finally {
    try {
        $leaf = "Cert:\LocalMachine\TrustedPeople\$($cert.Thumbprint)"
        if (Test-Path $leaf) { Remove-Item -LiteralPath $leaf }
    } finally {
        Remove-Item -LiteralPath "Cert:\CurrentUser\My\$($cert.Thumbprint)" -DeleteKey
    }
}
