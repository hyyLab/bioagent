# BioResearch Agent - Windows PowerShell launcher (native, no WSL2/Docker/Conda).
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { throw "Virtual environment missing. Run: python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r requirements.txt" }

Write-Host "Starting backend at http://127.0.0.1:8000 ..."
Start-Process powershell -ArgumentList @(
    '-NoExit', '-Command',
    "cd '$root'; & '$py' -m uvicorn backend.api.main:app --host 127.0.0.1 --port 8000"
)
Write-Host "Starting frontend at http://localhost:5173 ..."
Start-Process powershell -ArgumentList @(
    '-NoExit', '-Command',
    "cd '$root\frontend'; npm run dev"
)
Write-Host "Open http://localhost:5173"
