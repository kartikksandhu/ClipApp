# One-command build:  powershell -ExecutionPolicy Bypass -File build\build.ps1
# Result: dist\ClipApp\ClipApp.exe (runs on its own) and Output\ClipApp-Setup.exe (the installer)
param([switch]$RunTests)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Run($label, [scriptblock]$cmd) {
    Write-Host "`n=== $label ===" -ForegroundColor Cyan
    & $cmd
    if ($LASTEXITCODE -ne 0) { Write-Host "FAILED: $label (exit code $LASTEXITCODE)" -ForegroundColor Red; exit 1 }
}

$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if ($py) {
    Run "Create virtual environment" { & $py -m venv .venv }
} else {
    Run "Create virtual environment" { py -m venv .venv }
}
Run "Upgrade pip"                { .\.venv\Scripts\python -m pip install --upgrade pip }
Run "Install dependencies"       { .\.venv\Scripts\python -m pip install -r requirements-dev.txt }
Run "Download ffmpeg and yt-dlp" { powershell -ExecutionPolicy Bypass -File "$PSScriptRoot\fetch_tools.ps1" }

if ($RunTests) {
    # tests need ffmpeg and ffprobe on PATH
    Run "Run tests" { .\.venv\Scripts\python -m pytest -q tests }
}

Run "Build ClipApp.exe" { .\.venv\Scripts\python -m PyInstaller build\clipapp.spec --noconfirm --distpath dist --workpath build\work }

$iscc = (Get-Command iscc -ErrorAction SilentlyContinue).Source
if (-not $iscc) { $iscc = "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" }
if (-not (Test-Path $iscc)) {
    Write-Host "`nInno Setup was not found, so no installer was made." -ForegroundColor Yellow
    Write-Host "You can still run dist\ClipApp\ClipApp.exe. To make the installer, install Inno Setup 6 and run this script again."
    exit 0
}
Run "Build installer" { & $iscc build\installer.iss }
Write-Host "`nDONE. Installer: $root\Output\ClipApp-Setup.exe" -ForegroundColor Green
