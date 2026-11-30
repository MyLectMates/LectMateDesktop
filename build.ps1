#Requires -Version 5.1
<#
.SYNOPSIS
    Build the one-file LectMate Windows executable with the repo-local venv.

.EXAMPLE
    .\build.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Python venv not found at '$python'. Create it with: py -3.12 -m venv .venv"
}

& $python -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller is not installed in .venv. Run: `"$python`" -m pip install -r requirements.txt -r requirements-build.txt"
}

$spec = Join-Path $PSScriptRoot 'LectMate.spec'
if (-not (Test-Path -LiteralPath $spec -PathType Leaf)) {
    throw "Spec file not found: $spec"
}

Write-Host "Building LectMate with $python"
& $python -m PyInstaller --clean --noconfirm LectMate.spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE."
}

$exe = Join-Path $PSScriptRoot 'dist\LectMate.exe'
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {
    throw "Build completed but '$exe' was not produced."
}

$item = Get-Item -LiteralPath $exe
$sizeMb = [math]::Round($item.Length / 1MB, 1)
Write-Host ''
Write-Host "Built: $($item.FullName)"
Write-Host "Size:  $sizeMb MB"
