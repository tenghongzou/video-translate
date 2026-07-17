# Windows packaging: produces dist/VideoTranslate/VideoTranslate.exe (onedir + windowed)
# Usage: powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
# NOTE: keep this file ASCII-only. Windows PowerShell 5.1 reads .ps1 as the ANSI
#       code page (cp950 on zh-TW), so non-ASCII comments corrupt parsing.
$ErrorActionPreference = "Stop"

# cd to project root (this script lives in scripts/)
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$py = Join-Path $root ".venv\Scripts\python.exe"

# Generate the icon if missing (scripts/make_icon_win.py -> packaging/VideoTranslate.ico)
if (-not (Test-Path (Join-Path $root "packaging\VideoTranslate.ico"))) {
    & $py scripts\make_icon_win.py
}

# Fetch the pinned ffmpeg build for bundling (skips if already present)
& $py scripts\fetch_ffmpeg.py --platform windows
if ($LASTEXITCODE -ne 0) { throw "fetch_ffmpeg.py failed (exit $LASTEXITCODE)" }

& $py -m PyInstaller packaging\VideoTranslate.win.spec `
    --noconfirm `
    --distpath dist `
    --workpath build
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed (exit $LASTEXITCODE)" }

$appDir = Join-Path $root "dist\VideoTranslate"
$exe = Join-Path $appDir "VideoTranslate.exe"
$sizeMB = [math]::Round(((Get-ChildItem $appDir -Recurse | Measure-Object Length -Sum).Sum / 1MB), 1)

Write-Host ""
Write-Host "Build finished:"
Write-Host "  Exe:  $exe"
Write-Host "  Size: $sizeMB MB"
