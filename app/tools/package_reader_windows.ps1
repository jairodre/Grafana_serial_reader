# Build standalone Windows reader programs into app\reader\bin (optional; Python is
# otherwise used). Build files go to app\runtime\, which the launcher manages.
$ErrorActionPreference = "Stop"
$ProjectDir = (Resolve-Path (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "..\..")).Path
$ReaderDir = Join-Path $ProjectDir "app\reader"
$BuildDir = Join-Path $ProjectDir "app\runtime\build"
if ($env:OS -ne "Windows_NT") { throw "Build the Windows executable on Windows." }
New-Item -ItemType Directory -Force $BuildDir | Out-Null
python -m venv (Join-Path $BuildDir "venv")
$Python = Join-Path $BuildDir "venv\Scripts\python.exe"
& $Python -m pip install --upgrade pip
& $Python -m pip install --requirement (Join-Path $ReaderDir "requirements-build.txt")
foreach ($Pair in @(@("reader", "reader"), @("reader_manager", "reader-manager"))) {
    & $Python -m PyInstaller --clean --onefile --name $Pair[1] `
        --distpath (Join-Path $ReaderDir "bin") --workpath (Join-Path $BuildDir "work") --specpath $BuildDir `
        --paths $ReaderDir --hidden-import pm1xx --hidden-import actions --hidden-import slots --collect-data tzdata --hidden-import pyvisa_py `
        --collect-submodules pyvisa_py --collect-all libusb_package `
        (Join-Path $ReaderDir "$($Pair[0]).py")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed for $($Pair[0])." }
}
Write-Host "Built app\reader\bin\reader.exe and app\reader\bin\reader-manager.exe"
