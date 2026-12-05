param(
    [ValidateSet("init", "configure", "validate", "startservices", "start", "stop", "restartall", "resetscripts", "logs", "alllogs", "status", "credentials", "secret", "guards", "retention", "selftest", "wipedatabase", "freshinstall", "help")]
    [string]$Command = "help",
    [string]$Name = ""
)

$ErrorActionPreference = "Stop"
# Project layout:
#   dashboard.ps1 / dashboard.sh   launchers (this file)
#   config\readers.yaml            the one file users edit
#   examples\                      copy-from examples; readers.starter.yaml is the reset template
#   data\                          CSV/ROOT output
#   app\                           code, Compose, Grafana files, tools, tests
#   app\runtime\                   everything the launcher creates (venv, logs, PID, generated files)
$ProjectDir = (Resolve-Path (Split-Path -Parent $MyInvocation.MyCommand.Path)).Path
$AppDir = Join-Path $ProjectDir "app"
$RuntimeDir = Join-Path $AppDir "runtime"
$ReaderDir = Join-Path $AppDir "reader"
$EnvFile = Join-Path $ProjectDir ".env"
$EnvTemplate = Join-Path $ProjectDir "examples\env.example"
$ReadersConfig = Join-Path $ProjectDir "config\readers.yaml"
$ReadersTemplate = Join-Path $ProjectDir "examples\readers.starter.yaml"
$ComposeFile = Join-Path $AppDir "compose.yaml"
$PidFile = Join-Path $RuntimeDir "reader.pid"
$ManagerStopFile = Join-Path $RuntimeDir "manager.stop"
$ManagerLog = Join-Path $RuntimeDir "logs\reader-manager.log"
$ManagerErrorLog = Join-Path $RuntimeDir "logs\reader-manager.error.log"
$ManagerExe = Join-Path $ReaderDir "bin\reader-manager.exe"
$ReaderExe = Join-Path $ReaderDir "bin\reader.exe"
$VenvDir = Join-Path $RuntimeDir "venv"
Set-Location $ProjectDir
New-Item -ItemType Directory -Force (Join-Path $RuntimeDir "logs") | Out-Null

function New-RandomHex([int]$Bytes) {
    $Buffer = New-Object byte[] $Bytes
    $Generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $Generator.GetBytes($Buffer)
    }
    finally {
        $Generator.Dispose()
    }
    return ([BitConverter]::ToString($Buffer)).Replace("-", "").ToLowerInvariant()
}

function Test-InfluxVolume {
    docker volume inspect lab-dashboard_influxdb-data *> $null
    return $LASTEXITCODE -eq 0
}

function Initialize-Environment {
    if ((Test-Path $EnvFile) -and ((Get-Item $EnvFile).Length -gt 0)) { return }
    if (Get-Command docker -ErrorAction SilentlyContinue) {
        if (Test-InfluxVolume) { throw "InfluxDB data exists but .env is missing. Restore .env; if it cannot be recovered, use freshinstall after backing up readers.yaml and local data." }
    }
@"
INFLUX_IMAGE=influxdb:2.9.1
GRAFANA_IMAGE=grafana/grafana:12.4.0
INFLUX_USERNAME=admin
INFLUX_PASSWORD=$(New-RandomHex 18)
INFLUX_ORG=lab
INFLUX_BUCKET=sensors
INFLUX_RETENTION=30d
INFLUX_TOKEN=$(New-RandomHex 32)
GRAFANA_USER=admin
GRAFANA_PASSWORD=$(New-RandomHex 18)
"@ | Set-Content -Encoding ascii $EnvFile
    Write-Host "Created .env with unique InfluxDB/Grafana credentials."
    Write-Host "Reader ports and file formats are in config\readers.yaml."
}

function Import-DotEnv {
    Initialize-Environment
    $RawEnvironment = Get-Content $EnvFile -Raw
    if ($RawEnvironment -notmatch '(?m)^INFLUX_RETENTION=') {
        Add-Content -Encoding ascii $EnvFile "`nINFLUX_RETENTION=30d"
        $RawEnvironment = Get-Content $EnvFile -Raw
        Write-Host "Added default INFLUX_RETENTION=30d to the existing .env."
        if ((Get-Command docker -ErrorAction SilentlyContinue) -and (Test-InfluxVolume)) {
            Write-Host "NOTE: existing bucket retention was not changed; update it in the InfluxDB Buckets UI."
        }
    }
    if ($RawEnvironment -match '(?m)^GRAFANA_IMAGE=grafana/grafana:12\r?$') {
        $RawEnvironment = $RawEnvironment -replace `
            '(?m)^GRAFANA_IMAGE=grafana/grafana:12\r?$', `
            'GRAFANA_IMAGE=grafana/grafana:12.4.0'
        Set-Content -Encoding ascii $EnvFile $RawEnvironment
        Write-Host "Updated obsolete Grafana image tag to grafana/grafana:12.4.0."
    }
    Get-Content $EnvFile | Where-Object { $_ -and !$_.Trim().StartsWith("#") -and $_.Contains("=") } | ForEach-Object {
        $Name, $Value = $_ -split "=", 2
            [Environment]::SetEnvironmentVariable($Name.Trim(), $Value.Trim(), "Process")
    }
    $ImagePattern = '^[A-Za-z0-9][A-Za-z0-9._/-]*:[A-Za-z0-9][A-Za-z0-9._-]*$'
    if ($env:INFLUX_IMAGE -notmatch $ImagePattern) {
        throw "Invalid INFLUX_IMAGE in .env: $env:INFLUX_IMAGE"
    }
    if ($env:GRAFANA_IMAGE -notmatch $ImagePattern) {
        throw "Invalid GRAFANA_IMAGE in .env: $env:GRAFANA_IMAGE"
    }
    if ($env:INFLUX_RETENTION -notmatch '^[0-9]+(ns|us|ms|s|m|h|d|w)$') {
        throw "Invalid INFLUX_RETENTION in .env: $env:INFLUX_RETENTION (examples: 30d, 52w, 0s)"
    }
}

function Test-Docker {
    if (!(Get-Command docker -ErrorAction SilentlyContinue)) { throw "Docker Desktop is not installed." }
    docker version *> $null
    if ($LASTEXITCODE -ne 0) { throw "Docker Desktop is not running." }
    docker compose version *> $null
    if ($LASTEXITCODE -ne 0) { throw "Docker Compose v2 is not available." }
}

function Invoke-Compose([Parameter(ValueFromRemainingArguments=$true)][string[]]$Arguments) {
    & docker compose --env-file $EnvFile -f $ComposeFile @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Docker Compose command failed." }
}

function Install-HostReader {
    if ((Test-Path $ManagerExe) -and (Test-Path $ReaderExe)) { return }
    if (!(Get-Command python -ErrorAction SilentlyContinue)) {
        throw "Python 3.10+ is required unless reader-manager.exe and reader.exe are in app\reader\bin."
    }
    if (!(Test-Path $VenvDir)) { python -m venv $VenvDir }
    $Python = Join-Path $VenvDir "Scripts\python.exe"
    & $Python -m pip install --disable-pip-version-check --requirement (Join-Path $ReaderDir "requirements.txt")
    if ($LASTEXITCODE -ne 0) { throw "Reader dependency installation failed." }
}

function Get-ManagerInvocation {
    if ((Test-Path $ManagerExe) -and (Test-Path $ReaderExe)) { return @{ Program = $ManagerExe; Prefix = @() } }
    $Python = Join-Path $VenvDir "Scripts\python.exe"
    return @{ Program = $Python; Prefix = @("app\reader\reader_manager.py") }
}

function Configure-Readers {
    Install-HostReader
    $Invocation = Get-ManagerInvocation
    $Arguments = @($Invocation.Prefix) + @("--config", "config\readers.yaml", "--project-root", ".", "--configure")
    foreach ($Port in ([System.IO.Ports.SerialPort]::GetPortNames() | Sort-Object)) { $Arguments += @("--port", $Port) }
    & $Invocation.Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Reader configuration failed." }
}

function Test-ReaderConfiguration {
    Install-HostReader
    $Invocation = Get-ManagerInvocation
    $Arguments = @($Invocation.Prefix) + @(
        "--config", "config\readers.yaml", "--project-root", ".", "--validate"
    )
    & $Invocation.Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Reader configuration validation failed." }
}

function Get-ManagerProcess {
    if (!(Test-Path $PidFile)) { return $null }
    return Get-Process -Id ([int](Get-Content $PidFile)) -ErrorAction SilentlyContinue
}

function Wait-Influx {
    Write-Host "Waiting for InfluxDB..."
    for ($Attempt = 0; $Attempt -lt 90; $Attempt++) {
        try {
            $Response = Invoke-WebRequest -Uri http://localhost:8086/health -UseBasicParsing -TimeoutSec 2
            if ($Response.StatusCode -eq 200) { Write-Host "InfluxDB is ready."; return }
        } catch {}
        Start-Sleep -Seconds 1
    }
    Invoke-Compose logs --tail=100 influxdb
    throw "InfluxDB did not become healthy."
}

function Start-Manager {
    Import-DotEnv; Install-HostReader
    $Existing = Get-ManagerProcess
    if ($Existing) { Write-Host "Reader manager already runs as PID $($Existing.Id)."; return }
    $env:INFLUX_URL = "http://localhost:8086"
    $env:PYTHONUNBUFFERED = "1"
    $Invocation = Get-ManagerInvocation
    $Arguments = @($Invocation.Prefix) + @(
        "--config", "config\readers.yaml", "--project-root", ".", "--check-ports", "--run",
        "--manager-stop-file", "app\runtime\manager.stop"
    )
    Remove-Item $ManagerStopFile -Force -ErrorAction SilentlyContinue
    $Process = Start-Process -FilePath $Invocation.Program -ArgumentList $Arguments -WorkingDirectory $ProjectDir -RedirectStandardOutput $ManagerLog -RedirectStandardError $ManagerErrorLog -PassThru
    $Process.Id | Set-Content $PidFile
    Start-Sleep -Seconds 1
    if (!(Get-ManagerProcess)) {
        Get-Content $ManagerErrorLog -ErrorAction SilentlyContinue
        throw "Reader manager failed to start."
    }
    Write-Host "Reader manager started as PID $($Process.Id)."
}

function Stop-Manager {
    $Process = Get-ManagerProcess
    if ($Process) {
        New-Item -ItemType File -Force $ManagerStopFile | Out-Null
        for ($Attempt = 0; $Attempt -lt 44; $Attempt++) {
            Start-Sleep -Milliseconds 250
            if (!(Get-Process -Id $Process.Id -ErrorAction SilentlyContinue)) { break }
        }
        $Process = Get-Process -Id $Process.Id -ErrorAction SilentlyContinue
        if ($Process) { Stop-Process -Id $Process.Id -Force }
    }
    Remove-Item $PidFile, $ManagerStopFile -Force -ErrorAction SilentlyContinue
}

# Rebuild the Grafana dashboards from readers.yaml: one dashboard per reader
# `dashboard:` name, one graph + latest values per sensor or shared sensor title.
# Generated dashboards no reader uses any more are removed. Grafana reloads the
# files within ~30 seconds. A failure only warns, so services and readers still start.
function Update-Dashboard {
    try {
        Install-HostReader
        $Invocation = Get-ManagerInvocation
        $Arguments = @($Invocation.Prefix) + @(
            "--config", "config\readers.yaml", "--project-root", ".",
            "--write-dashboards", "app\grafana\dashboards"
        )
        & $Invocation.Program @Arguments
        if ($LASTEXITCODE -ne 0) { throw "reader manager exit code $LASTEXITCODE" }
    } catch {
        Write-Warning "Grafana dashboards were not updated from readers.yaml; the previous ones are kept. ($_)"
    }
}

function Start-All {
    Test-Docker; Import-DotEnv
    Update-Dashboard
    Invoke-Compose config *> $null
    Invoke-Compose up -d --remove-orphans
    Wait-Influx
    Start-Manager
    Write-Host "Grafana:  http://localhost:3000"
    Write-Host "InfluxDB: http://localhost:8086"
    Write-Host "Run '.\dashboard.ps1 status' to see the reader manager."
}

function Start-Services {
    Test-Docker; Import-DotEnv
    Update-Dashboard
    Invoke-Compose config *> $null
    Invoke-Compose up -d influxdb grafana
    Wait-Influx
    Write-Host "Database services are running; this command did not start any serial readers."
    Write-Host "Grafana:  http://localhost:3000"
    Write-Host "InfluxDB: http://localhost:8086"
}

function Set-BucketRetention {
    Test-Docker; Import-DotEnv
    $Running = docker inspect -f '{{.State.Running}}' lab-influxdb 2>$null
    if ($LASTEXITCODE -ne 0 -or $Running -ne "true") {
        throw "InfluxDB is not running. Run startservices or start first."
    }
    Wait-Influx
    $BucketOutput = & docker exec lab-influxdb influx bucket list `
        --host http://localhost:8086 `
        --org $env:INFLUX_ORG `
        --token $env:INFLUX_TOKEN `
        --name $env:INFLUX_BUCKET `
        --hide-headers
    if ($LASTEXITCODE -ne 0) { throw "Could not list InfluxDB buckets." }
    $FirstRow = @($BucketOutput | Where-Object { $_.Trim() } | Select-Object -First 1)
    if ($FirstRow.Count -eq 0) {
        throw "Could not find bucket '$env:INFLUX_BUCKET' in org '$env:INFLUX_ORG'."
    }
    $BucketId = ($FirstRow[0].Trim() -split '\s+')[0]
    & docker exec lab-influxdb influx bucket update `
        --host http://localhost:8086 `
        --org $env:INFLUX_ORG `
        --token $env:INFLUX_TOKEN `
        --id $BucketId `
        --retention $env:INFLUX_RETENTION
    if ($LASTEXITCODE -ne 0) { throw "Could not update bucket retention." }
    Write-Host "Applied retention $env:INFLUX_RETENTION to bucket $env:INFLUX_BUCKET."
}

function Stop-All { Import-DotEnv; Stop-Manager; Invoke-Compose down --remove-orphans }
function Restart-Readers { Update-Dashboard; Stop-Manager; Start-Manager }

function Show-Status {
    Import-DotEnv; Invoke-Compose ps
    $Process = Get-ManagerProcess
    if ($Process) { Write-Host "reader-manager: running PID $($Process.Id)" } else { Write-Host "reader-manager: stopped" }
}

function Show-Logs {
    $Paths = @($ManagerLog, $ManagerErrorLog) | Where-Object { Test-Path $_ }
    if ($Paths.Count -eq 0) { Write-Host "No reader-manager logs exist yet."; return }
    Get-Content -Path $Paths -Wait -Tail 100
}

function Show-Credentials {
    Import-DotEnv
    Write-Host "Grafana:  http://localhost:3000  user=$env:GRAFANA_USER  password=$env:GRAFANA_PASSWORD"
    Write-Host "InfluxDB: http://localhost:8086  user=$env:INFLUX_USERNAME  password=$env:INFLUX_PASSWORD"
    Write-Host "Org=$env:INFLUX_ORG  Default bucket=$env:INFLUX_BUCKET  Initial retention=$env:INFLUX_RETENTION"
    Write-Host "Token location: $EnvFile (INFLUX_TOKEN); Grafana receives it automatically."
    Write-Host "Reader configuration: $ReadersConfig"
    Show-ActionSecrets
}

# Names given by password_env:/url_env: in readers.yaml (guard actions).
function Get-ActionSecretNames {
    if (!(Test-Path $ReadersConfig)) { return @() }
    $Names = Get-Content $ReadersConfig | Where-Object { $_ -notmatch '^\s*#' } | ForEach-Object {
        [regex]::Matches($_, '(?:password_env|url_env):\s*["'']?([A-Za-z_][A-Za-z0-9_]*)') | ForEach-Object { $_.Groups[1].Value }
    }
    return @($Names | Sort-Object -Unique)
}

function Show-ActionSecrets {
    $Names = Get-ActionSecretNames
    if ($Names.Count -eq 0) { return }
    Write-Host "Action secrets in .env (values not shown):"
    $Lines = Get-Content $EnvFile
    foreach ($SecretName in $Names) {
        if ($Lines | Where-Object { $_ -match "^$SecretName=." }) { Write-Host "  ${SecretName}: set" }
        else { Write-Host "  ${SecretName}: NOT SET (run .\dashboard.ps1 secret $SecretName)" }
    }
}

$ReservedEnvNames = @("INFLUX_IMAGE", "GRAFANA_IMAGE", "INFLUX_USERNAME", "INFLUX_PASSWORD", "INFLUX_ORG",
    "INFLUX_BUCKET", "INFLUX_RETENTION", "INFLUX_TOKEN", "INFLUX_URL", "GRAFANA_USER", "GRAFANA_PASSWORD")

function ConvertFrom-SecureText([Security.SecureString]$Secure) {
    $Pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($Pointer) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($Pointer) }
}

# Store a password or URL for a guard action in .env without showing it.
function Set-Secret {
    if ($Name -notmatch '^[A-Za-z_][A-Za-z0-9_]*$') {
        throw "Usage: .\dashboard.ps1 secret NAME   (the name given in password_env: or url_env:, such as PDU_PASSWORD)"
    }
    if ($ReservedEnvNames -contains $Name) { throw "$Name is managed by the launcher; choose another name." }
    Initialize-Environment
    $Value = ConvertFrom-SecureText (Read-Host "Value for $Name (not shown)" -AsSecureString)
    $Again = ConvertFrom-SecureText (Read-Host "Again" -AsSecureString)
    if ($Value -cne $Again) { throw "The two entries differ; nothing was changed." }
    if (!$Value) { throw "Empty value; nothing was changed." }
    $Special = '[\s$"#\\`]'
    $Line = "$Name=$Value"
    if ($Value.Contains("'")) {
        if ($Value.StartsWith("'") -or $Value -match $Special) {
            throw "This value mixes ' with spaces or `$ `" # \ `` characters, which .env cannot store safely; nothing was changed."
        }
    } elseif ($Value -match $Special) {
        $Line = "$Name='$Value'"   # single quotes: Docker Compose takes the value literally
    }
    $Lines = @(Get-Content $EnvFile | Where-Object { $_ -notmatch "^$Name=" }) + $Line
    [IO.File]::WriteAllLines($EnvFile, [string[]]$Lines, (New-Object Text.UTF8Encoding $false))
    Write-Host "Saved $Name in .env. Check it with .\dashboard.ps1 selftest, then apply it with .\dashboard.ps1 resetscripts."
}

# Outlet states (read from the devices; nothing is switched) and each guard's state.
function Show-Guards {
    Install-HostReader
    $Invocation = Get-ManagerInvocation
    $Arguments = @($Invocation.Prefix) + @("--config", "config\readers.yaml", "--project-root", ".", "--guards")
    & $Invocation.Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Could not show the guards." }
}

function Invoke-SelfTest {
    Install-HostReader
    $Invocation = Get-ManagerInvocation
    $Arguments = @($Invocation.Prefix) + @("--config", "config\readers.yaml", "--project-root", ".", "--self-test")
    & $Invocation.Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Reader self-test failed." }
}

function Clear-Database {
    Write-Host @"
WARNING: wipedatabase deletes only Docker-managed dashboard/database state:
  - InfluxDB measurements, buckets, users, tokens, and configuration;
  - Grafana dashboards, users, and settings stored in its Docker volume;

It preserves:
  - .env credentials, token, bucket name, and retention setting;
  - config\readers.yaml;
  - all local files under data\csv and data\root.
"@
    $Answer = Read-Host "Type WIPE DATABASE to continue"
    if ($Answer -ne "WIPE DATABASE") { Write-Host "Cancelled."; return }
    Test-Docker; Import-DotEnv; Stop-Manager; Invoke-Compose down -v --remove-orphans
    Write-Host "Database/dashboard wipe complete. Existing .env credentials, reader configuration, CSV files, and ROOT files remain unchanged."
}

function Invoke-FreshInstall {
    Write-Host @"
WARNING: freshinstall removes:
  - all lab-dashboard containers and Docker networks;
  - all InfluxDB and Grafana volumes/data;
  - .env credentials and generated state;
  - config\readers.yaml customizations;
  - everything under app\runtime\: launcher logs, PID files, generated files,
    and managed virtual environments.

It preserves only local acquisition files under:
  $ProjectDir\data\

Downloaded Grafana/InfluxDB images are kept as a reusable Docker cache.
"@
    $Answer = Read-Host "Type FRESH INSTALL to continue"
    if ($Answer -ne "FRESH INSTALL") {
        Write-Host "Cancelled."
        return
    }

    Test-Docker
    if (!(Test-Path $ReadersTemplate)) {
        throw "Missing clean reader template: $ReadersTemplate"
    }
    Stop-Manager

    $CleanupEnv = $EnvTemplate
    if ((Test-Path $EnvFile) -and ((Get-Item $EnvFile).Length -gt 0)) {
        $CleanupEnv = $EnvFile
    }
    & docker compose `
        --env-file $CleanupEnv `
        -f $ComposeFile `
        down -v --remove-orphans
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Compose cleanup was incomplete; continuing with project-label cleanup."
    }

    $ContainerIds = @(
        docker ps -aq --filter "label=com.docker.compose.project=lab-dashboard"
    ) | Where-Object { $_ }
    if ($ContainerIds.Count -gt 0) {
        & docker rm -f @ContainerIds *> $null
    }
    & docker rm -f lab-influxdb lab-grafana *> $null

    foreach ($Volume in @(
        "lab-dashboard_influxdb-data",
        "lab-dashboard_influxdb-config",
        "lab-dashboard_grafana-data"
    )) {
        docker volume inspect $Volume *> $null
        if ($LASTEXITCODE -eq 0) {
            & docker volume rm $Volume *> $null
        }
    }
    & docker network rm lab-dashboard_default *> $null
    & docker image rm lab-dashboard-reader:local *> $null

    Remove-Item $EnvFile -Force -ErrorAction SilentlyContinue
    # Everything the launcher created lives in app\runtime\ (keep its .gitkeep).
    Get-ChildItem $RuntimeDir -Force -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -ne ".gitkeep" } |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    # Leftovers from the earlier layout (scripts\, logs\, .venv at the top level).
    foreach ($Path in @(
        (Join-Path $ProjectDir ".venv"),
        (Join-Path $ProjectDir ".build-venv"),
        (Join-Path $ProjectDir "build"),
        (Join-Path $ProjectDir "dist"),
        (Join-Path $ProjectDir "logs"),
        (Join-Path $ProjectDir "config\generated.linux.yaml"),
        (Join-Path $ProjectDir "reader\reader.pid"),
        (Join-Path $ProjectDir "reader\manager.stop")
    )) {
        Remove-Item $Path -Recurse -Force -ErrorAction SilentlyContinue
    }
    Get-ChildItem $ProjectDir -Filter "*.spec" -File -ErrorAction SilentlyContinue |
        Remove-Item -Force -ErrorAction SilentlyContinue

    foreach ($Directory in @(
        (Join-Path $RuntimeDir "logs"),
        (Join-Path $ProjectDir "data\csv"),
        (Join-Path $ProjectDir "data\root")
    )) {
        New-Item -ItemType Directory -Force $Directory | Out-Null
    }
    New-Item -ItemType File -Force (Join-Path $RuntimeDir ".gitkeep") |
        Out-Null
    Copy-Item $ReadersTemplate $ReadersConfig -Force
    Initialize-Environment

    Write-Host ""
    Write-Host "Fresh installation state created."
    Write-Host "Preserved local CSV/ROOT files under: $ProjectDir\data"
    Write-Host "Generated new credentials in: $EnvFile"
    Write-Host "Reset reader configuration from: $ReadersTemplate"
    Write-Host ""
    Write-Host "Next:"
    Write-Host "  .\dashboard.ps1 configure"
    Write-Host "  .\dashboard.ps1 validate"
    Write-Host "  .\dashboard.ps1 selftest"
    Write-Host "  .\dashboard.ps1 start"
}

function Show-Help {
@"
Usage: .\dashboard.ps1 init|configure|validate|startservices|start|stop|restartall|resetscripts|logs|alllogs|status|credentials|secret NAME|guards|retention|selftest|wipedatabase|freshinstall
  init          generate InfluxDB/Grafana credentials in .env
  configure     set up the reader step by step: COM port, baud rate, separator, a pasted
                device line (creates matching fields), and saved file types
  validate      validate reader YAML without opening COM ports
  startservices start only InfluxDB and Grafana (useful before hardware is connected)
  start         start databases plus every enabled reader
  stop          stop everything without deleting data
  restartall    stop and start the complete stack
  resetscripts  restart only enabled readers and refresh the Grafana dashboards
  logs          follow all reader logs
  alllogs       follow InfluxDB and Grafana logs
  status        show databases and reader-manager status
  credentials   show URLs, usernames, passwords, token location, and which action secrets are set
  secret NAME   store a password or URL for a guard action in .env (asked without showing it)
  guards        show the outlet states (read only) and whether each guard is armed or tripped
  retention     apply INFLUX_RETENTION from .env to the existing default bucket
  selftest      test every enabled sensor configuration, CSV/ROOT writing, and guard actions
                (actions are only checked: nothing is switched and no message is sent)
  wipedatabase  delete InfluxDB/Grafana volumes only; preserve .env, readers.yaml, and data
  freshinstall  remove all runtime/configuration state but preserve data\csv and data\root
"@ | Write-Host
}

switch ($Command) {
    "init" { Initialize-Environment; Show-Credentials }
    "configure" { Configure-Readers }
    "validate" { Test-ReaderConfiguration }
    "startservices" { Start-Services }
    "start" { Start-All }
    "stop" { Stop-All }
    "restartall" { Stop-All; Start-All }
    "resetscripts" { Restart-Readers }
    "logs" { Show-Logs }
    "alllogs" { Import-DotEnv; Invoke-Compose logs -f --tail=100 }
    "status" { Show-Status }
    "credentials" { Show-Credentials }
    "secret" { Set-Secret }
    "guards" { Show-Guards }
    "retention" { Set-BucketRetention }
    "selftest" { Invoke-SelfTest }
    "wipedatabase" { Clear-Database }
    "freshinstall" { Invoke-FreshInstall }
    default { Show-Help }
}
