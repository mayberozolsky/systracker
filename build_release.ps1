<#
.SYNOPSIS
    Reproducible release build script for systracker.
    Produces:
      - dist\systracker-v<Version>-portable-win64.zip  (transparent PyInstaller --onedir build)
      - dist\systracker-v<Version>-setup.exe           (Inno Setup Windows installer, if ISCC is installed)
      - dist\SHA256SUMS.txt                            (SHA-256 verification checksums)
#>
param(
    [string]$Version = "1.3.1"
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$pyi = Join-Path $PSScriptRoot ".venv\Scripts\pyinstaller.exe"
if (-not (Test-Path $pyi)) {
    throw "PyInstaller not found at $pyi. Run: .\.venv\Scripts\pip install pyinstaller"
}

Write-Host "[1/4] Building transparent --onedir distribution..." -ForegroundColor Cyan
Remove-Item "build","dist\systracker" -Recurse -Force -ErrorAction SilentlyContinue
& $pyi --noconfirm --clean --onedir --windowed --name systracker `
    --icon "assets\systracker.ico" `
    --add-data "libs;libs" `
    --add-data "assets\systracker.ico;assets" `
    --collect-data sv_ttk `
    --collect-all pythonnet `
    --collect-all clr_loader `
    --exclude-module rich `
    systracker_gui.pyw

Copy-Item "LICENSE","README.md" "dist\systracker\" -Force
Copy-Item "libs\THIRD_PARTY_NOTICES.md" "dist\systracker\" -Force

$zipPath = Join-Path $PSScriptRoot "dist\systracker-v$Version-portable-win64.zip"
Write-Host "[2/4] Packaging portable ZIP ($zipPath)..." -ForegroundColor Cyan
Remove-Item $zipPath -Force -ErrorAction SilentlyContinue
Compress-Archive -Path "dist\systracker" -DestinationPath $zipPath -CompressionLevel Optimal

$iscc = @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

$setupPath = Join-Path $PSScriptRoot "dist\systracker-v$Version-setup.exe"
if ($iscc) {
    Write-Host "[3/4] Compiling Windows Setup installer ($setupPath)..." -ForegroundColor Cyan
    & $iscc "/DMyAppVersion=$Version" "installer.iss"
} else {
    Write-Warning "Inno Setup 6 (ISCC.exe) not found; skipping Setup installer. Install via: winget install -e --id JRSoftware.InnoSetup"
}

Write-Host "[4/4] Generating SHA256SUMS.txt..." -ForegroundColor Cyan
$artifacts = @($zipPath)
if (Test-Path $setupPath) { $artifacts += $setupPath }
$lines = foreach ($f in $artifacts) {
    $h = (Get-FileHash -Algorithm SHA256 -Path $f).Hash.ToLowerInvariant()
    "$h  $(Split-Path -Leaf $f)"
}
$sumsPath = Join-Path $PSScriptRoot "dist\SHA256SUMS.txt"
Set-Content -Path $sumsPath -Value ($lines -join "`n") -Encoding ascii

Write-Host "`nRelease artifacts ready in dist\:" -ForegroundColor Green
Get-Item $artifacts | Select-Object Name,@{N='MB';E={[math]::Round($_.Length/1MB,2)}} | Format-Table -AutoSize
Get-Content $sumsPath
