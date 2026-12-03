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
chmod +x dashboard.sh app/tools/*.sh   # only needed if unpacking lost the permissions

./dashboard.sh init
./dashboard.sh configure
./dashboard.sh validate
./dashboard.sh selftest
./dashboard.sh start
```

Windows PowerShell:

```powershell
Expand-Archive .\lab-dashboard.zip -DestinationPath .
Set-Location .\lab-dashboard
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned

.\dashboard.ps1 init
.\dashboard.ps1 configure
.\dashboard.ps1 validate
.\dashboard.ps1 selftest
.\dashboard.ps1 start
```

Open:

- Grafana: `http://localhost:3000`, then **Dashboards → Serial Sensors →
  Serial Sensor Overview** (one graph and one latest-values panel per sensor),
  or the dashboard named by a reader's `dashboard:` setting
- InfluxDB: `http://localhost:8086`

Show generated credentials and token location:

```bash
./dashboard.sh credentials
```

or:

```powershell
.\dashboard.ps1 credentials
```

## What to edit

There are two live configuration files:

| File | Purpose |
|---|---|
| `.env` | Generated image tags, Influx/Grafana credentials, org, default bucket, token, and retention |
| `config/readers.yaml` | Reader enablement, port, baud, delimiter, output mode, rotations, sample line, sensors, graph titles, dashboard names, fields, units, `plot`/`skip`, and optional numeric types |

Do not edit generated `app/runtime/generated.linux.yaml`; it is recreated from
`config/readers.yaml`.

To start from a ready-made setup, copy one of the files in `examples/` over
`config/readers.yaml` (see `examples/README.md` for what each one shows).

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

### Graphs in Grafana

The **Serial Sensor Overview** dashboard is generated from `readers.yaml` on
`start`, `startservices`, and `resetscripts`: one graph plus a latest-values
panel per sensor, titled with the sensor name, with legend names such as
`L2T/L2 Total`. Give several sensors the same `title` to share one graph:

```yaml
      L2:
        enabled: true
        title: Line 2 currents
        channels: 3
        fields: [...]
      L2T:
        enabled: true
        title: Line 2 currents   # same graph as L2
        channels: 1
        fields: [...]
```

Each reader is a section of the dashboard. To give a reader its own dashboard,
set `dashboard:` on it; readers with the same name share one dashboard:

```yaml
  scale:
    enabled: true
    dashboard: Scale         # Dashboards → Serial Sensors → Scale
    port: /dev/ttyACM1
```

Dashboards no reader uses any more are removed. Changes saved to a generated
dashboard in Grafana are replaced when it is regenerated; use **Save as** for a
custom copy.

Every field is one value of the line, in order. `skip: true` and sensors with
`enabled: false` still count as columns, so you can hide or drop values without
moving fields between sensors. After editing, run `validate`, then `resetscripts`.

## Daily commands

Linux/Raspberry Pi/macOS commands use `./dashboard.sh`; Windows uses
`.\dashboard.ps1` with the same command word.

| Command | Meaning |
|---|---|
| `startservices` | Refresh the dashboards from `readers.yaml`; start only InfluxDB/Grafana, no serial readers |
| `start` | Refresh the dashboards; start services and all enabled readers |
| `stop` | Stop everything without deleting volumes or local files |
| `restartall` | Normal full restart; preserves database/dashboard/local files |
| `resetscripts` | Refresh the dashboards; rebuild/restart readers only |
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
├── dashboard.sh             RUN    launcher for Linux / Raspberry Pi / macOS
├── dashboard.ps1            RUN    launcher for Windows
├── README.md                READ FIRST
├── .env                     private passwords/token, created by init (back it up)
│
├── config/                  EDIT   the only place you change anything
│   └── readers.yaml
│
├── examples/                COPY FROM   never loaded by the system
│   ├── README.md                 what each example shows
│   ├── readers.starter.yaml      default setup; freshinstall resets config/ to it
│   ├── current-sensor-tab-11-values.yaml
│   ├── scale.yaml
│   ├── two-devices-two-dashboards.yaml
│   └── env.example               what .env contains
│
├── data/                    OUTPUT your CSV and ROOT files
│   ├── csv/
│   └── root/
│
├── docs/                    READ   this guide + validation record
│
└── app/                     DON'T TOUCH   code and files the system creates
    ├── compose.yaml              InfluxDB + Grafana services
    ├── reader/                   serial_reader.py, reader_manager.py, Dockerfile, requirements
    │   └── bin/                  optional packaged macOS/Windows programs
    ├── grafana/
    │   ├── provisioning/         datasource + dashboard-folder registration
    │   └── dashboards/           dashboards generated from config/readers.yaml
    ├── runtime/                  created by the launcher: venv, logs, PID/stop files,
    │                             generated.linux.yaml (reader containers)
    ├── tools/                    packaging and external-drive scripts
    └── tests/                    automated checks
```

The rules:

- **Run** `./dashboard.sh` (or `.\dashboard.ps1` on Windows) from the top folder.
- **Edit** only `config/readers.yaml`.
- **Copy from** `examples/` when setting up a new device.
- **Results** go to `data/`.
- **Everything in `app/`** is code or is managed by the launcher.

Moving an older installation (with `scripts/`, `reader/`, `grafana/` at the top)
to this layout is described in the implementation guide, section “Moving an
existing installation to the new layout”.

## Before unattended acquisition

1. Back up `.env` privately and `config/readers.yaml`.
2. Run `validate` and `selftest`.
3. Confirm `status` and a rising valid-line count in `logs`.
4. Verify selected CSV/ROOT files appear.
5. Verify measurements in InfluxDB Data Explorer and history in Grafana.
6. Monitor `docker system df`, `du -sh data`, and `df -h` on constrained hosts.

See [VALIDATION.md](docs/VALIDATION.md) for what was tested in the delivery
environment and which checks still require a target machine and real hardware.
