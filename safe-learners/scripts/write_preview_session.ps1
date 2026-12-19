# Encrypt the preview demo session into SafeLearners.exe's DPAPI LocalMachine
# session vault so the app opens already signed in as the demo student.
param(
    [string]$PlainPath = (Join-Path $PSScriptRoot '..\preview\session_plain.json')
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Security

$resolved = (Resolve-Path $PlainPath).Path
$plainBytes = [System.IO.File]::ReadAllBytes($resolved)
$blob = [System.Security.Cryptography.ProtectedData]::Protect(
    $plainBytes,
    $null,
    [System.Security.Cryptography.DataProtectionScope]::LocalMachine
)
$dir = Join-Path $env:LOCALAPPDATA 'SafeLearners'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$vault = Join-Path $dir 'session.vault'
if (Test-Path $vault) {
    Copy-Item $vault ($vault + '.preview-backup') -Force
}
[System.IO.File]::WriteAllBytes($vault, $blob)
Write-Output "Session vault written: $vault ($($blob.Length) bytes)"
