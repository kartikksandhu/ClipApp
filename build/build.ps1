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

$pyExe = $null
$pyArgs = @()

# Prefer actions/setup-python location in CI, then py launcher for supported 3.11-3.14 versions (onnxruntime lacks 3.15 wheels).
if ($env:pythonLocation -and (Test-Path (Join-Path $env:pythonLocation "python.exe"))) {
    $pyExe = Join-Path $env:pythonLocation "python.exe"
} else {
    $pyLauncher = (Get-Command py -ErrorAction SilentlyContinue).Source
    if ($pyLauncher) {
        foreach ($ver in @("-3.12", "-3.11", "-3.13", "-3.14")) {
            & $pyLauncher $ver -c "import sys" 2>$null
            if ($LASTEXITCODE -eq 0) {
                $pyExe = $pyLauncher
                $pyArgs = @($ver)
                break
            }
        }
    }
    if (-not $pyExe) {
        $cmdPy = (Get-Command python -ErrorAction SilentlyContinue).Source
        if ($cmdPy) { $pyExe = $cmdPy }
    }
}

if (-not $pyExe) {
    Write-Host "FAILED: Python 3.11-3.14 was not found on PATH." -ForegroundColor Red
    exit 1
}

$pyVer = (& $pyExe @pyArgs -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')" 2>$null).Trim()
Write-Host "Using Python $pyVer ($pyExe $($pyArgs -join ' '))" -ForegroundColor Gray
if ([version]$pyVer -ge [version]"3.15" -or [version]$pyVer -lt [version]"3.10") {
    Write-Host "FAILED: Python $pyVer is not supported (dependencies like onnxruntime require Python 3.10-3.14)." -ForegroundColor Red
    exit 1
}

if (Test-Path ".venv\Scripts\python.exe") {
    $venvVer = (& .\.venv\Scripts\python.exe -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')" 2>$null).Trim()
    if ($venvVer -ne $pyVer) {
        Write-Host "Removing existing .venv (Python $venvVer != $pyVer)..." -ForegroundColor Yellow
        Remove-Item -Recurse -Force .venv
    }
}

Run "Create virtual environment" { & $pyExe @pyArgs -m venv .venv }
Run "Upgrade pip"                { .\.venv\Scripts\python -m pip install --upgrade pip }
Run "Install dependencies"       { .\.venv\Scripts\python -m pip install -r requirements-dev.txt }
Run "Download ffmpeg and yt-dlp" { powershell -ExecutionPolicy Bypass -File "$PSScriptRoot\fetch_tools.ps1" }

if ($RunTests) {
    # tests need ffmpeg and ffprobe on PATH
    Run "Run tests" { .\.venv\Scripts\python -m pytest -q tests }
}

Run "Build ClipApp.exe" { .\.venv\Scripts\python -m PyInstaller build\clipapp.spec --noconfirm --distpath dist --workpath build\work }
New-Item -ItemType Directory -Force -Path Output | Out-Null
$exeHash = (Get-FileHash "dist\ClipApp\ClipApp.exe" -Algorithm SHA256).Hash.ToLower()
"$exeHash  ClipApp.exe" | Set-Content -Encoding ascii "Output\ClipApp.exe.sha256"

$iscc = (Get-Command iscc -ErrorAction SilentlyContinue).Source
if (-not $iscc) { $iscc = "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" }
if (-not (Test-Path $iscc)) {
    Write-Host "`nInno Setup was not found, so no installer was made." -ForegroundColor Yellow
    Write-Host "You can still run dist\ClipApp\ClipApp.exe. To make the installer, install Inno Setup 6 and run this script again."
    exit 0
}
$appVer = (& .\.venv\Scripts\python -c "from app.config import VERSION; print(VERSION)" 2>$null).Trim()
if (-not $appVer) { Write-Host "FAILED: Could not read VERSION from app/config.py." -ForegroundColor Red; exit 1 }
Run "Build installer ($appVer)" { & $iscc "/DAppVersion=$appVer" build\installer.iss }
$setupHash = (Get-FileHash "Output\ClipApp-Setup.exe" -Algorithm SHA256).Hash.ToLower()
"$setupHash  ClipApp-Setup.exe" | Set-Content -Encoding ascii "Output\ClipApp-Setup.exe.sha256"
Write-Host "`nDONE. Installer: $root\Output\ClipApp-Setup.exe (SHA256: $setupHash)" -ForegroundColor Green
