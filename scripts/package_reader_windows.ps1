$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectDir = (Resolve-Path (Join-Path $ScriptDir "..")).Path
Set-Location $ProjectDir
if ($env:OS -ne "Windows_NT") { throw "Build the Windows executable on Windows." }
python -m venv .build-venv
$Python = Join-Path $ProjectDir ".build-venv\Scripts\python.exe"
& $Python -m pip install --upgrade pip
& $Python -m pip install --requirement reader\requirements-build.txt
& $Python -m PyInstaller --clean --onefile --name serial-reader --distpath reader\bin reader\serial_reader.py
& $Python -m PyInstaller --clean --onefile --name reader-manager --distpath reader\bin reader\reader_manager.py
Write-Host "Built reader\bin\serial-reader.exe and reader\bin\reader-manager.exe"
