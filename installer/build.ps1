# Builds the DX Command MSI (CW Studio pattern).
#
# Prerequisites:
#   pip install pyinstaller pywin32
#   dotnet tool install --global wix --version 5.0.2
#   wix extension add --global WixToolset.Util.wixext/5.0.2
#
# Produces build_out\DXCommand-<version>-x64.msi

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent

# Single source of truth: app/__init__.py. The MSI takes it as a WiX
# preprocessor variable so the version can never drift between the two.
$versionLine = Select-String -Path (Join-Path $root 'app\__init__.py') `
    -Pattern '__version__\s*=\s*"([^"]+)"'
if (-not $versionLine) { throw 'Could not read __version__ from app\__init__.py' }
$version = $versionLine.Matches[0].Groups[1].Value
Write-Host "Building DX Command $version"
$out = Join-Path $root 'build_out'
$env:PATH += ";$env:USERPROFILE\.dotnet\tools"

New-Item -ItemType Directory -Force -Path $out | Out-Null
$icon = Join-Path $root 'dxcommand.ico'

# Build scratch space lives OUTSIDE the project. When the repo sits in OneDrive,
# sync locks files under work\ and PyInstaller's --clean dies with
# "PermissionError: Access is denied ... localpycs" - which used to fail
# silently and ship a stale exe. See Invoke-PyInstaller below.
$work = Join-Path $env:TEMP 'dxcommand_build'

function Invoke-PyInstaller {
    param([string]$Name, [string[]]$Arguments)
    Write-Host "Building $Name..."
    $before = if (Test-Path "$out\dist\$Name") {
        (Get-Item "$out\dist\$Name").LastWriteTimeUtc } else { [datetime]::MinValue }
    python -m PyInstaller @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Name build FAILED (PyInstaller exit $LASTEXITCODE). Nothing was packaged."
    }
    if (-not (Test-Path "$out\dist\$Name")) { throw "$Name was not produced." }
    if ((Get-Item "$out\dist\$Name").LastWriteTimeUtc -le $before) {
        throw "$Name was not rebuilt - the packaged binary would be stale."
    }
}

# PyInstaller needs .py sources; the tray ships as .pyw so it runs without a console
$trayBuild = Join-Path $env:TEMP 'dxcommand_tray_build.py'
Copy-Item (Join-Path $root 'tray.pyw') $trayBuild -Force

Invoke-PyInstaller 'DXCommand.exe' @(
    '--noconfirm', '--clean', '--onefile', '--windowed', '--name', 'DXCommand',
    '--icon', $icon, '--distpath', "$out\dist", '--workpath', $work,
    '--specpath', $work, $trayBuild)

# The service builds --windowed so no console ever flashes. That leaves
# sys.stdout/stderr == None, which run_app.py handles: it redirects them to
# dxcommand.log at import time and disables uvicorn's default log config
# (which probes sys.stdout.isatty() and would crash). See tests/test_launcher.py.
Invoke-PyInstaller 'DXCommandService.exe' @(
    '--noconfirm', '--clean', '--onefile', '--windowed', '--name', 'DXCommandService',
    '--icon', $icon, '--add-data', "$root\static;static",
    '--add-data', "$root\app\bundled;app\bundled",
    '--distpath', "$out\dist", '--workpath', $work,
    '--specpath', $work, (Join-Path $root 'run_app.py'))

Write-Host 'Staging payload...'
$payload = Join-Path $out 'payload'
if (Test-Path $payload) { Remove-Item $payload -Recurse -Force }
New-Item -ItemType Directory -Force -Path $payload | Out-Null
Copy-Item "$out\dist\DXCommand.exe", "$out\dist\DXCommandService.exe", $icon $payload

Write-Host 'Building MSI...'
Copy-Item (Join-Path $PSScriptRoot 'DXCommand.wxs') $out -Force
Push-Location $out
try {
    wix build DXCommand.wxs -o "DXCommand-$version-x64.msi" -arch x64 `
        -d Version=$version -ext WixToolset.Util.wixext
}
finally { Pop-Location }

Write-Host "Done: $out\DXCommand-$version-x64.msi"
