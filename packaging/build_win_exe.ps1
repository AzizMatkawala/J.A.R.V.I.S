$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $ProjectDir

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    python -m venv .venv
}

.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install ".[build]"
.\.venv\Scripts\pyinstaller.exe --noconfirm --clean packaging\jarvis_win.spec

Write-Host "Built portable executable: dist\JARVIS-Windows.exe"

if (Get-Command ISCC.exe -ErrorAction SilentlyContinue) {
    ISCC.exe packaging\installer_win.iss
    Write-Host "Built installer: dist\JARVIS-Windows-Setup.exe"
} else {
    Write-Host "Tip: Install Inno Setup (ISCC.exe) to also build JARVIS-Windows-Setup.exe."
}
