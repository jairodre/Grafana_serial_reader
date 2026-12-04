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

`configure` sets up the reader step by step: answer `y` to enable it, then
choose the port, baud rate, and separator, and paste one line exactly as your
device sends it. If that line has a different number of values than the
reader's fields, `configure` offers to create matching generic fields (`CH1` …
`CHn`) that you can rename later in `config/readers.yaml`. Answering `n` saves
the file with the reader disabled and prints what to edit by hand; nothing is
acquired until a reader is enabled.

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
The next section explains every setting with one complete example.

## A complete `readers.yaml`, explained

This one example uses every main setting: two devices, a tab separator, several
graphs, values hidden from Grafana, an ignored value, and two dashboards. The
`[n]` markers point to the explanations below. The same file is in
`examples/complete-example.yaml`.

```yaml
defaults:
  delimiter: comma                 # [2] separator unless a reader sets its own
  baudrate: 115200
  outputs: [csv, root]             # [7] files saved for every reader
  measurement: arduino_data

readers:
  currentsensor:                   # [1] reader = one device on one serial port
    enabled: true
    port: /dev/ttyACM0
    output_basename: current_data  # [7] file names: current_data_<time>.csv/.root
    setup: currentsensor_setup
    dashboard: Current monitoring  # [6] Grafana dashboard for this reader
    delimiter: tab                 # [2] this device separates values with tabs
    sample_line: "1.08\t0.00\t1.11\t3.32\t26.6\t0.25\t0"   # [3] 7 values, for validate/selftest only
    sensors:
      L2:                          # [4] sensor = a group of values in the line
        enabled: true
        title: Line 2              # [4] graph title
        channels: 3
        fields:                    # [3] one field per value, in line order
          - {name: L2 U1, unit: A}                # value 1
          - {name: L2 U2, unit: A}                # value 2
          - {name: L2 U3, unit: A}                # value 3
      L2T:
        enabled: true
        title: Line 2              # [4] same title as L2: same graph
        channels: 1
        fields:
          - {name: L2 Total, unit: A}             # value 4
      Rack:
        enabled: true              # [4] its own graph, titled "Rack"
        channels: 3
        fields:
          - {name: Temp, unit: C}                 # value 5
          - {name: Vref, unit: V, plot: false}    # value 6  [5] saved to files, not in Grafana
          - {name: spare, skip: true}             # value 7  [5] must be sent, ignored

  scale:                           # [1] a second device on another port
    enabled: true
    port: /dev/ttyUSB0
    baudrate: 9600
    output_basename: scale_data
    outputs: [csv]                 # [7] this reader saves CSV only
    setup: scale_setup
    dashboard: Scale               # [6] its own Grafana dashboard
    sample_line: "12345,125.5"     # [2] default comma separator
    sensors:
      Scale:
        enabled: true
        title: Weight
        channels: 2
        fields:
          - {name: raw, type: int, unit: count, plot: false}   # [5] file only
          - {name: weight, unit: g}
```

**What it produces in Grafana**

```text
Dashboards → Serial Sensors
├── Current monitoring                            [6]
│   └── currentsensor (/dev/ttyACM0)              [1]
│        ├── graph "Line 2"  L2/L2 U1, L2/L2 U2, L2/L2 U3, L2T/L2 Total   + latest values  [4]
│        └── graph "Rack"    Rack/Temp                                     + latest values  [4][5]
└── Scale                                         [6]
    └── scale (/dev/ttyUSB0)                      [1]
         └── graph "Weight"  Scale/weight                                  + latest values
```

**What it saves to files** `[7]`: `data/csv/current_data_<time>.csv` and
`data/root/current_data_<time>.root` with 6 columns (L2 U1 … Vref; `spare` is
dropped), and `data/csv/scale_data_<time>.csv` with `raw` and `weight`.

### [1] Readers: one per device

Each entry under `readers:` is one device on one serial port (`port:`,
`baudrate:`). It runs as its own process or container and appears as its own
section in Grafana. A new device means a new reader.

### [2] Separator: `delimiter`

How values are separated in the line: `comma` (default), `tab`, `semicolon`,
`space`, `auto` (detects tab, comma, or semicolon per line), or one symbol such
as `|`. Set it under `defaults:` for all readers or on one reader. In
`sample_line`, write a tab as `\t` inside double quotes.

### [3] Fields: one per value, in order

Every field of every sensor is one value of the line, in the order written,
across all sensors of the reader. The `currentsensor` line therefore has 7
values: 3 (L2) + 1 (L2T) + 3 (Rack). `channels:` must equal the number of
fields listed under that sensor. A line with a different number of values is
ignored and reported in the logs. `sample_line` is a made-up line used only by
`validate` and `selftest`; it is never sent to the device or stored.

### [4] Graphs: sensors and `title`

Each sensor gets one graph plus a panel with its latest values, titled with the
sensor name. Give several sensors of one reader the same `title` to draw them in
one graph (`L2` and `L2T` share "Line 2"). A sensor is always a run of
consecutive values, so to split one line into more graphs, split it into more
sensors. Legend names are `sensor/channel`, such as `L2T/L2 Total`.

### [5] Hiding and dropping values: `plot` and `skip`

| Setting | Must be in the line | Saved to CSV/ROOT | Shown in Grafana |
|---|---|---|---|
| (none) | yes | yes | yes |
| `plot: false` (`Vref`, `raw`) | yes | yes | no |
| `skip: true` (`spare`) | yes, not checked | no | no |
| sensor `enabled: false` | yes, for each of its fields | no | no |

Use these instead of deleting, renaming, or moving fields: the other values keep
their names, so Grafana shows no duplicate or leftover channels.

### [6] Dashboards: `dashboard`

Readers with the same `dashboard:` name share that dashboard, each as its own
section. Readers without it go to **Serial Sensor Overview**. Dashboards no
reader uses any more are removed. They are rebuilt from this file on `start`,
`startservices`, and `resetscripts`; changes saved in Grafana to a generated
dashboard are replaced then, so use **Save as** for a custom copy.

### [7] Files: `outputs` and `output_basename`

`outputs: [csv]`, `[root]`, or `[csv, root]` chooses the saved file types (InfluxDB
for Grafana is always written). `output_basename` is the file-name prefix in
`data/csv/` and `data/root/`; `csv_rotate_hours` / `root_rotate_hours` start a new
file after that many hours (`0` = never).

### Applying a change

```bash
./dashboard.sh validate        # checks the file, without opening any port
./dashboard.sh selftest        # parses each sample_line and writes test files
./dashboard.sh resetscripts    # restarts the readers and rebuilds the dashboards
```

Grafana shows the new dashboards within about 30 seconds.

## Thorlabs power meters (PM100, PM103, PM400)

A Thorlabs power meter on USB is one more reader in `config/readers.yaml`. The
`pm1xx:` block makes the reader ask the meter for a reading at a fixed rate
instead of reading lines from a serial port. The commands follow
[pm1xx_datalogger](https://github.com/jairodre/pm1xx_datalogger).

```yaml
readers:
  laser_power:
    enabled: true
    port: auto                 # the only connected meter, or its serial number (P0044739)
    dashboard: Laser           # optional, as for any reader
    setup: laser_setup
    output_basename: laser_power
    pm1xx:
      sample_rate_hz: 10       # readings per second
      wavelength_nm: 1470      # set on the meter when it connects
      bandwidth: high          # high or low
    sensors:
      PM103:
        enabled: true
        title: Optical power
        channels: 2
        fields:
          - {name: power, unit: W}
          - {name: temperature, unit: C, plot: false}   # only if the sensor head reports it
```

- `port:` is not a `/dev` path: the meter is found on USB. With several meters
  connected, give each reader its meter's serial number.
- Fields must be named `power` and/or `temperature`. Without `sensors:`, the
  reader logs `power` in W in a graph titled "Optical power".
- `delimiter`, `baudrate`, and `sample_line` do not apply to power meters.
- Leaving out `wavelength_nm` or `bandwidth` keeps the meter's current setting.

**Files.** Next to each data file, a metadata file with the same name plus
`_metadata` records the meter and its settings:

```text
data/csv/laser_power_20261203T175300_123456Z.csv            timestamp_utc, timestamp_ns, PM103.power, PM103.temperature
data/csv/laser_power_20261203T175300_123456Z_metadata.csv   key,value rows:
    data_file, file_started_utc, reader, setup, measurement, fields,
    meter_connected_utc, meter_model, meter_serial, meter_firmware, visa_resource,
    sensor_head, wavelength_nm_requested, wavelength_nm_set, bandwidth_requested,
    bandwidth_set, bandwidth_readback, range_mode, sample_rate_hz,
    temperature_supported, and a reconnected_utc line after each reconnect
```

The ROOT file carries the same metadata. A new data file (rotation or restart)
gets its own metadata file. If the meter is unplugged, the reader keeps
retrying and continues in the same files when it is back.

**Platforms.** The reader uses `pyvisa` with `pyvisa-py`; libusb comes with the
`libusb-package` Python package, so nothing else is installed on the Raspberry
Pi or the Mac. On the Pi the reader container gets the USB bus, and
`./dashboard.sh start` warns if no Thorlabs device is plugged in. On Windows the
meter is reached as in pm1xx_datalogger; if it is not found, install the
Thorlabs/NI-VISA driver and set `visa_backend: "@ivi"` in the `pm1xx:` block.

**Without the meter.** `./dashboard.sh selftest` uses a simulated PM103 and
writes test data and metadata files, so the settings can be checked before the
meter is connected. A ready-to-copy file is `examples/pm103-power-meter.yaml`.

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
│   ├── readers.starter.yaml      one disabled reader; freshinstall resets config/ to it
│   ├── complete-example.yaml     the fully explained example from README.md
│   ├── rtd-8-values.yaml
│   ├── current-sensor-tab-11-values.yaml
│   ├── scale.yaml
│   ├── two-devices-two-dashboards.yaml
│   ├── pm103-power-meter.yaml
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
    ├── reader/                   serial_reader.py, reader_manager.py, pm1xx.py, Dockerfile, requirements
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
