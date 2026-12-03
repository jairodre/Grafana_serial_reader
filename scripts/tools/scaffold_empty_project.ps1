param([string]$ProjectPath = "lab-dashboard")
$ErrorActionPreference = "Stop"

if (Test-Path $ProjectPath) { throw "$ProjectPath already exists" }

$Directories = @(
    "config", "reader\bin", "tests", "data\csv", "data\root", "logs", "scripts\tools", "docs",
    "grafana\provisioning\datasources", "grafana\provisioning\dashboards", "grafana\dashboards"
)
$Files = @(
    "README.md", ".gitignore", "compose.yaml", "config\env.example", "config\readers.example.yaml",
    "config\readers.yaml", "reader\Dockerfile", "reader\requirements.txt", "reader\requirements-build.txt",
    "reader\serial_reader.py", "reader\reader_manager.py", "reader\bin\.gitkeep", "data\csv\.gitkeep",
    "data\root\.gitkeep", "logs\.gitkeep", "docs\IMPLEMENTATION_GUIDE.md", "docs\VALIDATION.md",
    "scripts\dashboard.sh", "scripts\dashboard.ps1", "scripts\package_reader_mac.sh",
    "scripts\package_reader_windows.ps1", "scripts\use_external_data.sh", "scripts\remove_external_data.sh",
    "scripts\tools\scaffold_empty_project.sh", "scripts\tools\scaffold_empty_project.ps1",
    "grafana\provisioning\datasources\influxdb.yaml", "grafana\provisioning\dashboards\default.yaml",
    "grafana\dashboards\serial-overview.json", "grafana\dashboards\serial-by-sensor.json"
)

foreach ($Directory in $Directories) {
    New-Item -ItemType Directory -Force (Join-Path $ProjectPath $Directory) | Out-Null
}
foreach ($File in $Files) {
    New-Item -ItemType File -Force (Join-Path $ProjectPath $File) | Out-Null
}
Get-ChildItem -Recurse $ProjectPath
