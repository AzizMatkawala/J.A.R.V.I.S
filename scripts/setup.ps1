$ErrorActionPreference = "Stop"

# One-command setup for J.A.R.V.I.S. on Windows.
$ProjectDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $ProjectDir

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Error "Python 3.11+ is required. Install it from https://www.python.org/downloads/ (check 'Add Python to PATH')."
    exit 1
}

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creating virtual environment..."
    python -m venv .venv
}

Write-Host "Installing J.A.R.V.I.S. dependencies..."
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

Write-Host "Preloading offline Whisper speech model (base.en)..."
.\.venv\Scripts\python.exe -m jarvis.app --preload

Write-Host "Launching J.A.R.V.I.S. Setup Wizard..."
.\.venv\Scripts\python.exe -m jarvis.app --setup

Write-Host ""
Write-Host "Done! Launch J.A.R.V.I.S. with: .\.venv\Scripts\python.exe -m jarvis.app"
Write-Host "Default Windows hotkey: Ctrl + Alt + Space"
