# Build a single-file Windows exe: dist/grokLcode.exe
# Usage (from repo root):
#   powershell -ExecutionPolicy Bypass -File scripts/build_exe.ps1

$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

Write-Host "==> sync deps"
uv sync

Write-Host "==> pyinstaller (onefile)"
uv run --with pyinstaller pyinstaller grokLcode.spec --noconfirm --clean

$exe = "dist\grokLcode.exe"
if (-not (Test-Path $exe)) {
    throw "build failed: $exe missing"
}

Copy-Item -Force "pack\HOW-TO-RUN.txt" "dist\HOW-TO-RUN.txt"

$stage = "dist\grokLcode-release"
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Path $stage | Out-Null
Copy-Item -Force $exe "$stage\grokLcode.exe"
Copy-Item -Force "pack\HOW-TO-RUN.txt" "$stage\HOW-TO-RUN.txt"
Copy-Item -Force "config.example.json" "$stage\config.example.json"

$zip = "dist\grokLcode-windows-x64.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path "$stage\*" -DestinationPath $zip -Force

Write-Host "==> done"
Write-Host "    exe: $exe"
Write-Host "    zip: $zip"
Write-Host "Extract the zip, then double-click grokLcode.exe. Chrome required."
