# Downloads ffmpeg.exe and yt-dlp.exe into ..\tools (run once before building).
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root = Split-Path -Parent $PSScriptRoot
$tools = Join-Path $root "tools"
New-Item -ItemType Directory -Force -Path $tools | Out-Null

Write-Host "Downloading yt-dlp..."
Invoke-WebRequest "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe" -OutFile (Join-Path $tools "yt-dlp.exe")

Write-Host "Downloading ffmpeg (release essentials build)..."
$zip = Join-Path $env:TEMP "ffmpeg.zip"
Invoke-WebRequest "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" -OutFile $zip
$ex = Join-Path $env:TEMP "ffmpeg_extract"
if (Test-Path $ex) { Remove-Item -Recurse -Force $ex }
Expand-Archive $zip -DestinationPath $ex
$exe = Get-ChildItem $ex -Recurse -Filter ffmpeg.exe | Select-Object -First 1
Copy-Item $exe.FullName (Join-Path $tools "ffmpeg.exe") -Force
$lic = Get-ChildItem $ex -Recurse -Filter LICENSE* | Select-Object -First 1
if ($lic) { Copy-Item $lic.FullName (Join-Path $tools "FFMPEG-LICENSE.txt") -Force }

Write-Host "Downloading deno (YouTube JS runtime for yt-dlp)..."
$dzip = Join-Path $env:TEMP "deno.zip"
$dex = Join-Path $env:TEMP "deno_extract"
if (Test-Path $dex) { Remove-Item -Recurse -Force $dex }
Invoke-WebRequest "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip" -OutFile $dzip
Expand-Archive $dzip -DestinationPath $dex
$dexe = Get-ChildItem $dex -Recurse -Filter deno.exe | Select-Object -First 1
if ($dexe) { Copy-Item $dexe.FullName (Join-Path $tools "deno.exe") -Force }
Write-Host "Done. Tools are in $tools"
