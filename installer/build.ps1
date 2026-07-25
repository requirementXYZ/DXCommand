# Builds the DX Command MSI (CW Studio pattern).
#
# Prerequisites:
#   pip install pyinstaller pywin32
#   dotnet tool install --global wix --version 5.0.2
#   wix extension add --global WixToolset.Util.wixext/5.0.2
#
# Produces build_out\DXCommand-<version>-x64.msi

$ErrorActionPreference = 'Stop'
$version = '1.9.0'
$root = Split-Path $PSScriptRoot -Parent
$out = Join-Path $root 'build_out'
$env:PATH += ";$env:USERPROFILE\.dotnet\tools"

New-Item -ItemType Directory -Force -Path $out | Out-Null
$icon = Join-Path $root 'dxcommand.ico'

# PyInstaller needs .py sources; the tray ships as .pyw so it runs without a console
$trayBuild = Join-Path $env:TEMP 'dxcommand_tray_build.py'
Copy-Item (Join-Path $root 'tray.pyw') $trayBuild -Force

Write-Host 'Building DXCommand.exe (tray launcher)...'
python -m PyInstaller --noconfirm --clean --onefile --windowed --name DXCommand `
    --icon "$icon" --distpath "$out\dist" --workpath "$out\work" --specpath $out $trayBuild | Out-Null

# NOTE: the service builds as a CONSOLE exe (uvicorn misbehaves under
# PyInstaller --windowed); the tray starts it with CREATE_NO_WINDOW so no
# console is ever shown, and a direct double-click stays debuggable.
Write-Host 'Building DXCommandService.exe (local server)...'
python -m PyInstaller --noconfirm --clean --onefile --name DXCommandService `
    --icon "$icon" --add-data "$root\static;static" --add-data "$root\app\bundled;app\bundled" `
    --distpath "$out\dist" --workpath "$out\work" --specpath $out (Join-Path $root 'run_app.py') | Out-Null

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
        -ext WixToolset.Util.wixext
}
finally { Pop-Location }

Write-Host "Done: $out\DXCommand-$version-x64.msi"
