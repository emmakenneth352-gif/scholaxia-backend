# Builds SafeLearners_Setup.exe:
#   1. publishes self-contained single-file EXEs for the control app, guard and
#      emergency restore utility (requires .NET 8 SDK);
#   2. compiles installer/SafeLearners.iss with Inno Setup (ISCC.exe).
#
# Usage (from any folder):
#   powershell -NoProfile -ExecutionPolicy Bypass -File safe-learners/scripts/build-installer.ps1
#
# Optional Authenticode signing:
#   $env:SL_CERT_PFX = "C:\path\to\cert.pfx"
#   $env:SL_CERT_PASSWORD = "..."   (or leave unset to prompt)
# The script runs signtool.exe on the three EXEs and the installer when set.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot           # ...\safe-learners
$src = Join-Path $root "src"
$dist = Join-Path $root "dist"

function Find-Dotnet {
    $candidates = @(
        (Join-Path $env:USERPROFILE ".dotnet\dotnet.exe"),
        "C:\Program Files\dotnet\dotnet.exe",
        (Get-Command dotnet.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue)
    )
    foreach ($c in $candidates) { if ($c -and (Test-Path $c)) { return $c } }
    throw "dotnet SDK 8 not found. Install from https://dot.net"
}

function Find-Iscc {
    $candidates = @(
        "C:\Program Files (x86)\Inno Setup 7\ISCC.exe",
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 7\ISCC.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        (Join-Path $env:USERPROFILE "InnoSetup7\ISCC.exe"),
        (Join-Path $env:USERPROFILE "InnoSetup6\ISCC.exe"),
        (Get-Command ISCC.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue)
    )
    foreach ($c in $candidates) { if ($c -and (Test-Path $c)) { return $c } }
    throw "Inno Setup compiler (ISCC.exe) not found. Install Inno Setup 6/7."
}

$dotnet = Find-Dotnet
Write-Host "Using dotnet: $dotnet"

$chromeMsi = Join-Path $root "vendor\chrome_enterprise.msi"
if (-not (Test-Path $chromeMsi)) {
    throw "Missing $chromeMsi. Download the official Chrome Enterprise 64-bit MSI first."
}
Write-Host "Bundling Chrome Enterprise MSI: $chromeMsi"

$apps = @(
    @{ Project = "SafeLearners.ControlApp"; Out = "control" },
    @{ Project = "SafeLearners.Guard";      Out = "guard"   },
    @{ Project = "SafeLearners.EmergencyRestore"; Out = "restore" }
)

foreach ($app in $apps) {
    $outDir = Join-Path $dist "publish\$($app.Out)"
    New-Item -ItemType Directory -Force -Path $outDir | Out-Null
    Write-Host "Publishing $($app.Project) ..."
    & $dotnet publish (Join-Path $src "$($app.Project)\$($app.Project).csproj") `
        -c Release -r win-x64 --self-contained true `
        -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true `
        -p:DebugType=None -p:DebugSymbols=false -o $outDir -v q
    if ($LASTEXITCODE -ne 0) { throw "dotnet publish failed for $($app.Project)" }
}

$iscc = Find-Iscc
Write-Host "Using ISCC: $iscc"
& $iscc (Join-Path $root "installer\SafeLearners.iss")
if ($LASTEXITCODE -ne 0) { throw "ISCC failed" }

$setup = Join-Path $dist "SafeLearners_Setup.exe"
Write-Host "Built: $setup"

if ($env:SL_CERT_PFX) {
    $signtool = (Get-Command signtool.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue)
    if (-not $signtool) {
        $kits = Get-ChildItem "C:\Program Files (x86)\Windows Kits\10\bin" -Recurse -Filter signtool.exe -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -match "x64" } | Select-Object -First 1
        if ($kits) { $signtool = $kits.FullName }
    }
    if (-not $signtool) { Write-Warning "signtool.exe not found; skipping Authenticode signing."; exit 0 }
    $files = @(
        (Join-Path $dist "publish\control\SafeLearners.exe"),
        (Join-Path $dist "publish\guard\SafeLearnersGuard.exe"),
        (Join-Path $dist "publish\restore\SafeLearners_EmergencyRestore.exe"),
        $setup
    )
    $args = @("sign", "/fd", "SHA256", "/tr", "http://timestamp.digicert.com", "/td", "SHA256", "/f", $env:SL_CERT_PFX)
    if ($env:SL_CERT_PASSWORD) { $args += @("/p", $env:SL_CERT_PASSWORD) }
    foreach ($f in $files) {
        Write-Host "Signing $f ..."
        & $signtool @args $f
        if ($LASTEXITCODE -ne 0) { throw "signtool failed for $f" }
    }
    Write-Host "Authenticode signing complete."
}
