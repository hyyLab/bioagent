# Run the BioResearch Agent test suite.
param(
    [string]$Marker = "",
    [switch]$Verbose
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root '.venv\Scripts\python.exe'
Set-Location $root
if ($Marker) {
    & $py -m pytest -q -m $Marker --tb=short
} else {
    & $py -m pytest -q --tb=short
}
if ($LASTEXITCODE -ne 0) { throw "Tests failed with exit code $LASTEXITCODE" }
