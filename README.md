# Serial Sensor Dashboard

This project reads one or more flat numeric serial streams (comma, tab,
semicolon, or space separated),
writes them to InfluxDB, displays them in a provisioned Grafana dashboard, and
optionally saves CSV files, ROOT files, or both.

The complete installation, architecture, source-code, Docker, YAML, JSON,
InfluxDB, Grafana, storage, troubleshooting, and extension documentation is in
[the implementation guide](docs/IMPLEMENTATION_GUIDE.md). It is the single
technical source of truth for this project.

## Runtime by platform

| Platform | InfluxDB/Grafana | Serial readers |
|---|---|---|
| Linux | Docker | Docker, one container per enabled port |
| 64-bit Raspberry Pi OS | Docker | Docker, one container per enabled port |
| macOS | Docker Desktop | Host process per enabled `/dev/cu.*` port |
| Windows | Docker Desktop | Host process per enabled COM port |

macOS/Windows need Python 3.10+ unless packaged reader binaries are present.
Linux/Raspberry Pi do not need host Python.

## Install summary

For Linux/Raspberry Pi standalone installations, the default documented method
is Docker’s convenience installer:

```bash
sudo apt update
sudo apt install -y curl git openssl unzip
curl -fsSL https://get.docker.com -o get-docker.sh
less get-docker.sh
sudo sh get-docker.sh
sudo systemctl enable --now docker
sudo usermod -aG docker,dialout "$USER"
```

Log out/in or reboot, then verify:

```bash
docker version
docker compose version
docker run --rm hello-world
groups
```

For macOS install Docker Desktop and Python; for Windows install WSL 2, Docker
Desktop, and Python. Exact steps and the optional full Linux/Raspberry Pi
repository installation are in Part I and Appendix A of the implementation
guide.

## Extract and initialize

Linux, Raspberry Pi, or macOS:

```bash
unzip lab-dashboard.zip
cd lab-dashboard
chmod +x scripts/*.sh scripts/tools/*.sh

./scripts/dashboard.sh init
./scripts/dashboard.sh configure
./scripts/dashboard.sh validate
./scripts/dashboard.sh selftest
./scripts/dashboard.sh start
```

Windows PowerShell:

```powershell
Expand-Archive .\lab-dashboard.zip -DestinationPath .
Set-Location .\lab-dashboard
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned

.\scripts\dashboard.ps1 init
.\scripts\dashboard.ps1 configure
.\scripts\dashboard.ps1 validate
.\scripts\dashboard.ps1 selftest
.\scripts\dashboard.ps1 start
```

Open:

- Grafana: `http://localhost:3000`, then **Dashboards → Serial Sensors**:
  **Serial Sensor Overview** (every channel in one graph) or
  **Serial Sensors by Group** (one graph per sensor)
- InfluxDB: `http://localhost:8086`

Show generated credentials and token location:

```bash
./scripts/dashboard.sh credentials
```

or:

```powershell
.\scripts\dashboard.ps1 credentials
```

## What to edit

There are two live configuration files:

| File | Purpose |
|---|---|
| `.env` | Generated image tags, Influx/Grafana credentials, org, default bucket, token, and retention |
| `config/readers.yaml` | Reader enablement, port, baud, output mode, rotations, sample line, sensors, fields, units, and optional numeric types |

Do not edit generated `config/generated.linux.yaml`; it is recreated from
`config/readers.yaml`.

One top-level reader means one physical serial port. Several logical sensors may
share that reader when all values arrive in the same line. Several physical
ports are several enabled reader entries and become independently supervised
processes/containers.

Local output per reader is selected with:

```yaml
outputs: [csv]
outputs: [root]
outputs: [csv, root]
```

`sample_line` is used only by validation/self-test. It is never sent to the
device and never inserted as acquired data.

### Separators, hidden values, and skipped values

```yaml
readers:
  rtd:
    delimiter: tab          # comma (default), tab, semicolon, space, auto, or one symbol like |
    sample_line: "8281\t0.2527\t109.2"
    sensors:
      RTD1:
        enabled: true
        channels: 3
        fields:
          - {name: raw, type: int, unit: ADC}
          - {name: ratio, unit: ratio, plot: false}   # saved to CSV/ROOT, not sent to Grafana
          - {name: spare, skip: true}                 # in the line, but ignored everywhere
```

To plot groups of values on separate graphs, make each group its own sensor
and open the **Serial Sensors by Group** dashboard (one graph per sensor).

Every field is one value of the line, in order. `skip: true` and sensors with
`enabled: false` still count as columns, so you can hide or drop values without
moving fields between sensors. After editing, run `validate`, then `resetscripts`.

## Daily commands

Linux/Raspberry Pi/macOS commands use `./scripts/dashboard.sh`; Windows uses
`.\scripts\dashboard.ps1` with the same command word.

| Command | Meaning |
|---|---|
| `startservices` | Start only InfluxDB/Grafana, no serial readers |
| `start` | Start services and all enabled readers |
| `stop` | Stop everything without deleting volumes or local files |
| `restartall` | Normal full restart; preserves database/dashboard/local files |
| `resetscripts` | Rebuild/restart readers only |
| `status` | Show service and reader status |
| `logs` | Follow reader logs |
| `alllogs` | Follow reader, InfluxDB, and Grafana logs |
| `credentials` | Show URLs/logins and token location |
| `retention` | Apply `.env` retention to an existing default bucket |
| `validate` | Check YAML without opening serial ports |
| `selftest` | Test configured sample parsing and selected CSV/ROOT writers |
| `wipedatabase` | Delete InfluxDB/Grafana volumes only; preserve `.env`, YAML, CSV, ROOT |
| `freshinstall` | Remove runtime/config state and reset readers; preserve `data/` |

`wipedatabase` and `freshinstall` require exact typed confirmations. Neither is
a normal restart command.

## Project structure

```text
lab-dashboard/
├── README.md
├── compose.yaml
├── .env                         generated, private, ignored
├── config/                      live reader YAML and clean templates
├── data/                        local CSV and ROOT acquisition files
├── docs/
│   ├── IMPLEMENTATION_GUIDE.md  authoritative documentation
│   └── VALIDATION.md            verification record
├── grafana/
│   ├── provisioning/            datasource and dashboard-provider YAML
│   └── dashboards/              dashboard JSON: overview + one graph per sensor
├── logs/                        host manager runtime logs
├── reader/                      manager, reader, Dockerfile, dependencies
├── scripts/                     operational/package/storage scripts
│   └── tools/                   optional empty-project scaffold helpers
└── tests/                       unit and lifecycle safety tests
```

The Grafana YAML/JSON folders are intentionally separate: datasource YAML
defines how Grafana authenticates to InfluxDB, provider YAML tells Grafana where
dashboard files live, and dashboard JSON defines the visible dashboard itself.
Section 11 of the implementation guide explains the complete import sequence
line by line.

## Before unattended acquisition

1. Back up `.env` privately and `config/readers.yaml`.
2. Run `validate` and `selftest`.
3. Confirm `status` and a rising valid-line count in `logs`.
4. Verify selected CSV/ROOT files appear.
5. Verify measurements in InfluxDB Data Explorer and history in Grafana.
6. Monitor `docker system df`, `du -sh data`, and `df -h` on constrained hosts.

See [VALIDATION.md](docs/VALIDATION.md) for what was tested in the delivery
environment and which checks still require a target machine and real hardware.
