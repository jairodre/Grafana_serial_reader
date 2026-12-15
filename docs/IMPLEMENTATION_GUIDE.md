# Serial Sensor Dashboard: implementation and operations guide

This is the project’s single authoritative guide. It contains installation,
configuration, daily operation, source-code architecture, Docker/Compose,
Bash/PowerShell, YAML/JSON, InfluxDB, Grafana provisioning, storage, testing,
troubleshooting, and extension guidance. The main [README](../README.md) is only
a short entry point and quick command reference.

## Navigation

- [Part I — Install and start](#part-i--install-and-start-the-project)
- [System architecture](#1-the-whole-system-at-a-glance)
- [Project tree and file ownership](#3-the-project-tree)
- [Credentials, token, first initialization, and retention](#4-why-env-exists-and-what-it-protects)
- [Docker and Compose fundamentals](#6-docker-and-compose-what-the-commands-mean)
- [The one reader configuration](#7-configreadersyaml-the-central-serial-device-configuration)
- [Python manager and reader](#8-what-reader_managerpy-does)
- [Complete Grafana datasource/provider/JSON dashboard chain](#11-how-grafana-is-created-and-how-the-plot-works)
- [Lifecycle commands and destructive-operation boundaries](#12-launcher-commands-and-safe-lifecycle-choices)
- [External HDD procedure](#14-external-hdd-output-for-a-short-raspberry-pi-test)
- [Complete Bash, PowerShell, and Python function maps](#24-python-architecture-manager-first-reader-second)
- [Adding readers, sensors, containers, outputs, or protocols](#26-extension-recipes-change-configuration-first)
- [Grafana query model](#28-grafana-panels-and-the-time-series-query-model)
- [Design history, limitations, and acceptance](#part-iii--design-lineage-limitations-and-acceptance)
- [Optional full Docker repository installation](#appendix-a--optional-full-docker-repository-installation)

The project solves one specific acquisition problem:

```text
One or more serial devices emit numeric lines (comma, tab, semicolon, or space separated),
and/or Thorlabs PM100/PM103/PM400 power meters are polled over USB.
The project names those columns, saves local files, sends measurements to InfluxDB,
and presents them in Grafana.
```

An example device line is:

```text
8281,0.2527161,109.2492,33.939,33.958,20.673,20.692,0
```

The project does not ask the Arduino, Raspberry Pi Pico, or other device to send field names every time. The field names live in one configuration file on the acquisition computer.

---

# Part I — Install and start the project

## A. Choose the platform path

| Platform | InfluxDB/Grafana | Readers (serial devices and power meters) | Host Python needed? |
|---|---|---|---|
| Linux | Docker | One Docker container per enabled reader (serial port or power meter) | No |
| 64-bit Raspberry Pi OS | Docker | One Docker container per enabled reader (serial port or power meter) | No |
| macOS | Docker Desktop | Host manager plus one child process per enabled port or power meter | Yes, unless packaged macOS binaries exist |
| Windows 10/11 | Docker Desktop | Host manager plus one child process per enabled COM port or power meter | Yes, unless packaged `.exe` files exist |

Linux/Raspberry Pi can map `/dev/tty...` devices into containers. Docker
Desktop on macOS/Windows runs Linux containers in a virtual machine, so this
project keeps serial ownership on the host there.

## B. Install Linux or Raspberry Pi prerequisites

For a standalone acquisition computer, Docker’s convenience script is the
shortest supported path. Docker recommends it primarily for development/testing
rather than tightly managed production because it installs the current stable
release and offers limited version selection.

Ubuntu Linux:

```bash
sudo apt update
sudo apt install -y curl git openssl unzip
curl -fsSL https://get.docker.com -o get-docker.sh

# Optional but sensible: inspect before giving it root privileges.
less get-docker.sh

sudo sh get-docker.sh
sudo systemctl enable --now docker
sudo docker run --rm hello-world
sudo usermod -aG docker,dialout "$USER"
```

Raspberry Pi OS must be 64-bit for this project’s documented deployment:

```bash
uname -m
```

Expected result: `aarch64`. Then run:

```bash
sudo apt update
sudo apt install -y curl git openssl unzip
curl -fsSL https://get.docker.com -o get-docker.sh
less get-docker.sh
sudo sh get-docker.sh
sudo systemctl enable --now docker
sudo docker run --rm hello-world
sudo usermod -aG docker,dialout "$USER"
sudo reboot
```

On Ubuntu, log out completely and back in (or reboot). A new terminal alone may
not refresh group membership. Verify without `sudo`:

```bash
docker version
docker compose version
docker run --rm hello-world
groups
```

`groups` should contain `docker` and `dialout`. `docker` grants
administrator-equivalent control of Docker; add only trusted users. `dialout`
normally grants serial-port access. Use normal package upgrades later rather
than rerunning the convenience installer:

```bash
sudo apt update
sudo apt upgrade
```

For explicit repository configuration and version control, see Appendix A at
the end of this guide. Official references: [Ubuntu installation](https://docs.docker.com/engine/install/ubuntu/),
[Raspberry Pi OS installation](https://docs.docker.com/engine/install/raspberry-pi-os/),
and [Linux Compose plugin](https://docs.docker.com/compose/install/linux/).

## C. Install macOS prerequisites

1. Run `uname -m`: `arm64` is Apple silicon; `x86_64` is Intel.
2. Install the matching [Docker Desktop for Mac](https://docs.docker.com/desktop/setup/install/mac-install/).
3. Start Docker.app and wait until its engine reports ready.
4. Install Python 3.10 or newer unless packaged readers are supplied.

With Homebrew:

```bash
brew install --cask docker
brew install python
open -a Docker
```

Verify:

```bash
docker version
docker compose version
docker run --rm hello-world
python3 --version
```

The launcher creates an isolated `app/runtime/venv`; do not install project packages
globally.

## D. Install Windows prerequisites

Hardware virtualization must be enabled in BIOS/UEFI.

1. In Administrator PowerShell, install/update WSL:

```powershell
wsl --install
wsl --update
wsl --version
```

2. Restart if Windows requests it.
3. Install [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/).
4. Use the WSL 2 backend and Linux-container mode; wait for the engine.
5. Install Python 3.10+ from [python.org](https://www.python.org/downloads/windows/)
   and select **Add python.exe to PATH**, unless packaged reader executables are
   already under `app\reader\bin`.

Verify in ordinary PowerShell:

```powershell
docker version
docker compose version
docker run --rm hello-world
python --version
[System.IO.Ports.SerialPort]::GetPortNames()
```

## E. Extract the delivery

Linux, Raspberry Pi, or macOS:

```bash
unzip lab-dashboard.zip
cd lab-dashboard
chmod +x dashboard.sh app/tools/*.sh
```

Or:

```bash
tar -xzf lab-dashboard.tar.gz
cd lab-dashboard
chmod +x dashboard.sh app/tools/*.sh
```

Windows PowerShell:

```powershell
Expand-Archive .\lab-dashboard.zip -DestinationPath .
Set-Location .\lab-dashboard
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

Run all later commands from the extracted project folder.

## F. Exact first-run sequence

Linux, Raspberry Pi, or macOS:

```bash
./dashboard.sh init
./dashboard.sh configure
./dashboard.sh validate
./dashboard.sh selftest
./dashboard.sh startservices
./dashboard.sh status
```

At this point InfluxDB and Grafana can be checked without serial hardware. Open
`http://localhost:8086` and `http://localhost:3000`; obtain credentials with:

```bash
./dashboard.sh credentials
```

Then stop the service-only test, connect hardware, and start everything:

```bash
./dashboard.sh stop
./dashboard.sh start
./dashboard.sh logs
```

Windows uses the same command names through PowerShell:

```powershell
.\dashboard.ps1 init
.\dashboard.ps1 configure
.\dashboard.ps1 validate
.\dashboard.ps1 selftest
.\dashboard.ps1 startservices
.\dashboard.ps1 status
.\dashboard.ps1 credentials
.\dashboard.ps1 stop
.\dashboard.ps1 start
.\dashboard.ps1 logs
```

`configure` edits the one live `config/readers.yaml`. It selects enabled
readers, serial ports, baud rates, output modes, and file rotation. You may edit
that YAML directly instead; field names/order and `sample_line` usually need a
text editor because an interactive port chooser cannot infer your firmware’s
meaning.

---

# Part II — Architecture, configuration, and operation

## 1. The whole system at a glance

On Linux and Raspberry Pi, all three runtime components are containers:

```text
Arduino / RP Pico / serial instrument
                 │ USB serial, for example /dev/ttyACM0
                 ▼
        lab-reader-rtd container
          │          │
          │          ├── data/csv/*.csv
          │          └── data/root/*.root
          ▼
     lab-influxdb container
          ▼
     lab-grafana container
          ▼
  Browser: http://localhost:3000
```

On macOS and Windows, the first box is a host process instead of a container because Docker Desktop does not normally give Linux containers direct access to macOS `/dev/cu.*` ports or Windows `COM` ports:

```text
serial device → host Python program or packaged executable → Docker InfluxDB → Docker Grafana
```

The data flow and `config/readers.yaml` are the same on every platform.

### What is a container in this project?

A container is an isolated running application with its dependencies. It is not a virtual machine and does not copy the whole operating system.

| Container | Purpose | Persistent information |
|---|---|---|
| `lab-reader-rtd` | Reads the enabled serial reader named `rtd` | Local CSV/ROOT files are written through the mounted `data/` folder |
| `lab-influxdb` | Stores time-series values for Grafana and Data Explorer | Docker volumes `influxdb-data` and `influxdb-config` |
| `lab-grafana` | Web dashboard and plots | Docker volume `grafana-data` |

`lab-reader-rtd` means **the reader entry named `rtd`**. It does not mean one container per temperature value or one container per YAML field. One enabled physical serial port creates one reader container. If you enable `scale` on another port, Linux creates `lab-reader-scale`; if you enable `opc4`, it creates `lab-reader-opc4`.

Multiple logical sensors may still share one reader/container when they arrive in one line from the same serial port.

---

## 2. Which files you normally edit

There are only two normal configuration files:

| File | Purpose | Edit it when… |
|---|---|---|
| `.env` | InfluxDB/Grafana credentials, default bucket, retention, image versions | Changing database policy or intentionally using custom credentials |
| `config/readers.yaml` | Ports, baud rates, enabled readers, value separator (`delimiter`), power-meter settings (`pm1xx`), local file formats, column names, units, optional numeric types, which columns are plotted (`plot`) or ignored (`skip`) | Adding/changing serial devices or their line layout |

Everything else is code, generated state, a template, or documentation.

### Files that must not be edited during normal operation

| File/path | Why it exists | What to do instead |
|---|---|---|
| `app/runtime/generated.linux.yaml` | Generated reader-container overlay for Linux/Raspberry Pi | Edit `config/readers.yaml`, then run `resetscripts` or `start` |
| `examples/` | Ready-to-copy setups; `readers.starter.yaml` is also the `freshinstall` template; nothing here is loaded | Copy a file to `config/readers.yaml`, then edit that |
| `app/runtime/` | Everything the launcher creates: Python environment, logs, PID/stop files, generated reader overlay | Nothing; `freshinstall` empties it |
| `data/` | Output data, not configuration | Copy/archive files; do not hand-edit an open file |
| Docker volumes | InfluxDB/Grafana state outside the project folder | Use the launcher’s `stop`, `wipedatabase`, or `freshinstall` commands deliberately |
| `app/reader/bin/` | Optional packaged macOS/Windows programs | Rebuild with the packager only when Python code changes |

---

## 3. The project tree

The folders are arranged by what you do with them:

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
    ├── reader/                   reader.py, reader_manager.py, pm1xx.py, actions.py, slots.py, Dockerfile, requirements
    │   └── bin/                  optional packaged macOS/Windows programs
    ├── grafana/
    │   ├── provisioning/         datasource + dashboard-folder registration
    │   └── dashboards/           dashboards generated from config/readers.yaml
    ├── runtime/                  created by the launcher: venv, logs, PID/stop files,
    │                             generated.linux.yaml (reader containers)
    ├── tools/                    packaging and external-drive scripts
    └── tests/                    automated checks
```

- **Run** the launcher in the top folder.
- **Edit** only `config/readers.yaml`.
- **Copy from** `examples/`; nothing there is loaded automatically.
- **Results** are written to `data/`.
- **`app/`** holds code, Docker/Grafana files, tools, and tests; `app/runtime/`
  holds everything the launcher generates and is ignored by git.

### Moving an existing installation to the new layout

Earlier versions had `scripts/`, `reader/`, `grafana/`, `tests/`, `logs/`,
`.venv/`, and `compose.yaml` at the top level. To move a running installation:

1. In the old folder, stop everything: `./scripts/dashboard.sh stop`.
2. Put the new project files in place (new folder or over the old one).
3. Keep these three from the old installation: `.env`, `config/readers.yaml`,
   and `data/`.
4. Start with `./dashboard.sh start`. The first `start` rebuilds the reader
   image and regenerates the dashboards.

The InfluxDB and Grafana Docker volumes are named after the Compose project
name `lab-dashboard`, not the folder layout, so database contents and Grafana
settings are kept. Old leftovers (`scripts/`, `reader/`, `grafana/`, `tests/`,
`logs/`, `.venv/`, top-level `compose.yaml`, `config/generated.linux.yaml`) can
be deleted after the new layout runs; `freshinstall` also removes the generated
ones.

---

## 4. Why `.env` exists and what it protects

`.env` is generated by:

```bash
./dashboard.sh init
```

or on Windows:

```powershell
.\dashboard.ps1 init
```

It contains values like:

```env
INFLUX_IMAGE=influxdb:2.9.1
GRAFANA_IMAGE=grafana/grafana:12.4.0

INFLUX_USERNAME=admin
INFLUX_PASSWORD=<random password>
INFLUX_ORG=lab
INFLUX_BUCKET=sensors
INFLUX_RETENTION=30d
INFLUX_TOKEN=<random API token>

GRAFANA_USER=admin
GRAFANA_PASSWORD=<random password>
```

### Why this is better than putting credentials in Python or YAML

1. **Secrets are separated from source code.** `reader.py` can be copied, reviewed, and version-controlled without exposing an API token.
2. **The same credentials are supplied consistently.** Docker Compose gives them to InfluxDB and Grafana; the reader receives the Influx credentials as environment variables.
3. **It is easy to back up one small file.** Back up `.env` securely together with `config/readers.yaml` and `data/`.
4. **It avoids accidental Git commits.** `.env` is listed in `.gitignore`.

`.env` is not encrypted. It is a plain-text secret file because the programs must read it. On Linux/macOS the launcher applies file mode `600` where possible, meaning only the owning user should read it. Do not post it in chat, commit it, or email it unprotected.

### Important: keep `.env` with an existing InfluxDB volume

InfluxDB stores tokens in a form that cannot later reveal the original token value. If you delete `.env` while retaining the InfluxDB Docker volume, creating a new `.env` token does not grant access to the old database. Restore the old `.env` backup, or deliberately use `wipedatabase`/`freshinstall` if discarding the database is acceptable.

---

## 5. First-run initialization: how the user, token, bucket, and Grafana connection are created

### 5.1 The launcher generates credentials before Docker starts

`init` creates random values. It does **not** yet pull images, create containers, or open serial ports.

The important initial setup variables in `app/compose.yaml` are:

```yaml
DOCKER_INFLUXDB_INIT_MODE: setup
DOCKER_INFLUXDB_INIT_USERNAME: ${INFLUX_USERNAME}
DOCKER_INFLUXDB_INIT_PASSWORD: ${INFLUX_PASSWORD}
DOCKER_INFLUXDB_INIT_ORG: ${INFLUX_ORG}
DOCKER_INFLUXDB_INIT_BUCKET: ${INFLUX_BUCKET}
DOCKER_INFLUXDB_INIT_RETENTION: ${INFLUX_RETENTION}
DOCKER_INFLUXDB_INIT_ADMIN_TOKEN: ${INFLUX_TOKEN}
```

On the **first** start of an empty `influxdb-data` Docker volume, InfluxDB reads these values and creates:

```text
user + password
organization
default bucket
bucket retention period
administrator API token
```

On later starts, the volume already exists. InfluxDB reuses it; it does not overwrite the user/token/bucket merely because `.env` changed.

### 5.2 Retention policy

The generated default is:

```env
INFLUX_RETENTION=30d
```

It means database measurements older than approximately 30 days become eligible for deletion. It does **not** delete local CSV or ROOT files.

For a new database, edit `.env` before the first `start` if you want a different value:

```env
INFLUX_RETENTION=7d    # one week
# or
INFLUX_RETENTION=0s    # no automatic expiration
```

For an already-created bucket, change `.env` and then deliberately apply it:

```bash
./dashboard.sh retention
```

The command finds the configured bucket and runs InfluxDB’s bucket-update command. Shortening retention can permanently remove older database data, so back up important work first.

### 5.3 How Grafana learns the InfluxDB token

Grafana datasource provisioning is stored in:

```text
app/grafana/provisioning/datasources/influxdb.yaml
```

It declares:

```yaml
url: http://influxdb:8086
jsonData:
  version: Flux
  organization: $INFLUX_ORG
  defaultBucket: $INFLUX_BUCKET
secureJsonData:
  token: $INFLUX_TOKEN
```

Inside the Compose network, `influxdb` is the service name, so Grafana can reach `http://influxdb:8086` without exposing that internal address to the host. Compose passes `INFLUX_ORG`, `INFLUX_BUCKET`, and `INFLUX_TOKEN` into Grafana. Grafana substitutes them while provisioning the data source.

You normally do **not** type the token into Grafana manually. Use this only if you create another manual datasource:

```bash
./dashboard.sh credentials
```

The output identifies the `.env` location containing `INFLUX_TOKEN`.

---

## 6. Docker and Compose: what the commands mean

Docker has two closely related concepts:

| Term | Meaning here |
|---|---|
| Image | Downloaded/built template, such as `influxdb:2.9.1` or `lab-dashboard-reader:local` |
| Container | Running instance of an image, such as `lab-influxdb` |
| Volume | Persistent Docker-managed disk storage, used for InfluxDB/Grafana state |
| Bind mount | A real project folder shared with a container, such as `../data:/app/data` (relative to `app/`) |

The launcher hides most Compose syntax. These are the important underlying commands:

```bash
docker compose --env-file .env -f app/compose.yaml up -d --remove-orphans
```

| Part | Meaning |
|---|---|
| `docker compose` | Run Docker Compose v2 |
| `--env-file .env` | Load credentials/image choices from the protected file |
| `-f app/compose.yaml` | Use the base service definition |
| `up` | Create/start services; download images if absent |
| `-d` | Detached/background mode; return the terminal prompt |
| `--remove-orphans` | Remove old containers from this project that are no longer defined |

On Linux/Raspberry Pi, the launcher adds the generated reader overlay:

```bash
docker compose --env-file .env -f app/compose.yaml -f app/runtime/generated.linux.yaml up -d --remove-orphans
```

`app/runtime/generated.linux.yaml` contains one service per enabled reader. For example, the `rtd` configuration produces a service conceptually like:

```yaml
serial-reader-rtd:
  image: lab-dashboard-reader:local
  container_name: lab-reader-rtd
  devices:
    - /dev/ttyACM0:/dev/ttyACM0
  volumes:                     # relative to app/, the folder of app/compose.yaml
    - ../data:/app/data
    - ../config/readers.yaml:/app/readers.yaml:ro
  environment:
    INFLUX_URL: http://influxdb:8086
    INFLUX_ORG: ${INFLUX_ORG}
    INFLUX_BUCKET: ${INFLUX_BUCKET}
    INFLUX_TOKEN: ${INFLUX_TOKEN}
```

The `devices` line is what lets a Linux container use the selected physical serial port. The `:ro` suffix means the configuration is read-only inside the container. The `data` bind mount makes files written inside `/app/data` appear in the project’s real `data/` directory.

### Why images are pulled at `start`

The first `start` must obtain the images if they are not already on the machine. Docker stores downloaded images locally, so later `start` commands reuse them unless you change image tags, remove images, or ask Docker to update them.

`start` is not a package installation each time. It is primarily a request to ensure the desired containers are running.

### Why the reader image is built

The reader has project-specific Python code and packages. Its Dockerfile says:

```dockerfile
FROM python:3.12-slim
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir --requirement requirements.txt
COPY reader.py reader_manager.py pm1xx.py actions.py slots.py ./
```

It starts from a small Python image, installs the packages in `app/reader/requirements.txt`, and copies the two Python programs. `dashboard.sh` builds it as:

```text
lab-dashboard-reader:local
```

Docker caches build layers. If the requirements and Dockerfile have not changed, rebuilds are much faster.

---

## 7. `config/readers.yaml`: the central serial-device configuration

This is the active file to edit. The configuration deliberately has one file, not separate per-device YAML files.

```yaml
defaults:
  baudrate: 115200
  outputs: [csv, root]
  measurement: arduino_data
  root_batch_size: 64
  csv_rotate: 1d
  root_rotate: 1d
  device_reset_seconds: 2

readers:
  rtd:
    enabled: true
    port: /dev/ttyACM0
    output_basename: rtd_data
    setup: rtd_setup
    sample_line: "8281,0.2527161,109.2492,33.939,33.958,20.673,20.692,0"
    sensors:
      RTD1:
        enabled: true
        channels: 8
        fields:
          - {name: raw, type: int, unit: ADC}
          - {name: ratio, unit: ratio}
          - {name: R_rtd_ohm, unit: ohm}
          - {name: T_raw_C, unit: C}
          - {name: T_raw_kal_C, unit: C}
          - {name: T_cal_C, unit: C}
          - {name: T_cal_kal_C, unit: C}
          - {name: fault_decimal, type: int, unit: code}
```

### `defaults`

These values apply to every reader unless a reader overrides them. They prevent repeated lines for common settings.

| Setting | Meaning |
|---|---|
| `baudrate` | UART speed; must match the microcontroller firmware |
| `delimiter` | Separator between values: `comma` (default), `tab`, `semicolon`, `space`, `auto`, or one symbol such as `\|` |
| `dashboard` | Grafana dashboard the reader's graphs go to (default `Serial Sensor Overview`) |
| `outputs` | Local formats: `[csv]`, `[root]`, or `[csv, root]` |
| `measurement` | InfluxDB measurement name used for all points from this reader unless overridden |
| `root_batch_size` | Number of rows accumulated before writing a ROOT batch; 64 balances small memory use and file efficiency |
| `csv_rotate` | CSV slot length: `12h`, `36h`, `1d`, `4d` (from 00:00 on the 1st; the last slot of a month ends on the next 1st), `1w`, `2w` (from Monday 00:00, across month ends), or `month`. Default `1d`. The older `csv_rotate_hours: 24` still works (`0` = `month`) |
| `root_rotate` | ROOT slot length, the same way (older form `root_rotate_hours`) |
| `file_slots` | `true` (default): fixed calendar slots, CSV appended across restarts, ROOT pieces merged at the end of each slot. `false`: new files at every start, rotated after that many hours of running |
| `device_reset_seconds` | Wait after opening the serial port, then discard startup text; many Arduino boards reset when their USB port opens |

### One `reader` means one physical serial stream

`rtd` is a reader name chosen by you. It owns:

| Key | Meaning |
|---|---|
| `enabled` | `true` starts it; `false` leaves it inactive |
| `port` | Linux `/dev/ttyACM0`, macOS `/dev/cu.usbmodem...`, Windows `COM5` |
| `baudrate` | Optional override of the global default |
| `output_basename` | Prefix of local files; not a directory path |
| `outputs` | Optional per-reader override of the saved formats |
| `setup` | Stable identifying tag for this setup in InfluxDB/Grafana |
| `measurement` | Optional per-reader InfluxDB measurement override |
| `sample_line` | Test-only example used by `selftest`; it is never read from the live serial port |
| `delimiter` | Separator between values: `comma` (default), `tab`, `semicolon`, `space`, `auto`, or one symbol such as `\|`; may also be set under `defaults` |
| `dashboard` | Name of the Grafana dashboard for this reader's graphs; readers with the same name share it (default `Serial Sensor Overview`) |

### `sensors` and `fields`: naming columns in order

Every field of every sensor, in YAML order, maps to one value of the incoming line.

```text
incoming: 8281,0.2527,109.2492,...
field:    raw, ratio, R_rtd_ohm,...
```

The parser requires exactly one value per field. It does not infer missing columns.

Fields can be kept out of Grafana or ignored without changing the column count:

| Field or sensor setting | Column in the line | CSV/ROOT | InfluxDB/Grafana |
|---|---|---|---|
| default | required | saved | sent |
| `plot: false` | required | saved | not sent |
| `skip: true` | required, not checked | not saved | not sent |
| sensor `enabled: false` | required for each of its fields, not checked | not saved | not sent |

```yaml
fields:
  - {name: T_cal_C, unit: C}
  - {name: T_raw_kal_C, unit: C, plot: false}
  - {name: spare, skip: true}
```

Use these settings instead of moving fields to another sensor or renaming them:
the sensor and channel names identify a series in InfluxDB, so moving or renaming
a field creates a new series and leaves the old one visible in Grafana until it
leaves the time range or the bucket retention removes it. A field set to
`plot: false` simply stops receiving new points.

`color:` on a field (`green`, `dark-blue`, `"#ff8800"`, ...; `check_color`) gives
that series a fixed color: `color_override()` adds a Grafana override to its
graph and latest-values panel, matched by a regular expression on the series
name Grafana builds from the InfluxDB labels (`value {channel="CH0", sensor=...}`)
or on the short `sensor/channel` name. Fields without `color` keep Grafana's
automatic colors, and latest values stay plain unless the panel has colors.

The separator is set with `delimiter` (default `comma`). `auto` picks tab, comma,
or semicolon from each line, otherwise runs of spaces. Write tabs in `sample_line`
as `\t` inside double quotes.

One reader can contain several logical sensors. If two enabled sensor blocks have two fields and three fields, the device must send five values in that order:

```yaml
sensors:
  Power:
    enabled: true
    channels: 2
    fields:
      - {name: voltage, unit: V}
      - {name: current, unit: A}
  Environment:
    enabled: true
    channels: 3
    fields:
      - {name: temperature, unit: C}
      - {name: humidity, unit: percent}
      - {name: pressure, unit: hPa}
```

The serial line must then be:

```text
voltage,current,temperature,humidity,pressure
```

That is still one reader process/container because it is still one serial port and one line protocol.

### Do I need `type: float` everywhere?

No. Omit `type` for normal measurements; it defaults to `float`.

Use:

```yaml
- {name: fault_decimal, type: int, unit: code}
```

only when the value must be an exact integer. The benefits are stricter validation and an integer ROOT branch. InfluxDB stores the generic `value` field as a numeric value; you normally do not need to think about types for plotting.

### `sample_line` is not device input

`sample_line` lets:

```bash
./dashboard.sh selftest
```

test the expected column count, numeric conversions, selected output mode, CSV writer, and ROOT writer without the hardware connected. It does not affect live readings and is not sent to the device.

### Configure interactively or edit directly

The shipped `config/readers.yaml` (a copy of `examples/readers.starter.yaml`)
has one generic reader, `device1`, with four fields and `enabled: false`.
`configure` sets it up step by step:

```bash
./dashboard.sh configure
```

| Question | What it does |
|---|---|
| `Enable reader 'device1'?` | `y` continues; `n` saves the file with the reader disabled and prints what to edit by hand (no error) |
| `Device type` | `serial` (default) asks the questions below; `pm` makes it a Thorlabs power-meter reader: it adds the `pm1xx:` block, removes `sample_line`/`delimiter`/`baudrate`, and asks the meter (`auto` or serial number), readings per second, wavelength, bandwidth, and whether to save the sensor-head temperature, then writes the `power`/`temperature` fields |
| `Port`, `Baudrate` | Serial only. Pick a listed port by number or type one |
| `Separator between values` | `comma`, `tab`, `semicolon`, `space`, or `auto`; the example `sample_line` is rewritten with the new separator so validation keeps passing |
| `Paste one line exactly as your device sends it` | Enter keeps the fields. A pasted line becomes `sample_line` when its value count matches the fields; otherwise `configure` offers to replace the fields with that many generic ones (`CH1` … `CHn`). A line that is not all numbers with the chosen separator is refused and asked again |
| `Saved files`, CSV/ROOT rotation (`12h`, `1d`, `1w`, `month`, …), `Output basename` | Local CSV/ROOT output |

You never enter a channel count: it comes from the fields, the pasted line, or
the power-meter answers. Use an editor afterwards to rename fields, add units,
split them into sensors for separate graphs, or set `plot`/`skip`/`title`/`dashboard`.

When `configure` saves, a reader keeps only the settings that differ from
`defaults:` (an answer equal to the default is not written), its settings follow
a fixed order (`enabled`, `port`, … `sample_line`, `delimiter`, `pm1xx`,
`outputs`, rotations, and `sensors` last), and short lists are written on one
line (`outputs: [csv, root]`, `- {name: CH1}`). `configure` rewrites
`readers.yaml` and drops its comments; `examples/` keeps commented references.

`validate` stops a serial reader whose `port` is not a `/dev/...` path or `COMn`,
with a hint: a Thorlabs meter's serial number used as a serial port means the
reader is missing its `pm1xx:` block.

```bash
nano config/readers.yaml
```

After any edit:

```bash
./dashboard.sh validate
./dashboard.sh selftest
./dashboard.sh resetscripts
```

---

### Power-meter readers: `pm1xx`

A reader with a `pm1xx:` block reads a Thorlabs PM100/PM103/PM400-family power
meter over USB (VISA/USBTMC) instead of a serial line. It is still one reader:
its own process or container, its own section in Grafana, its own files.

| Setting | Meaning |
|---|---|
| `port` | `auto` (default; the only connected meter), the meter serial number (`P0044739`), or a full VISA resource |
| `pm1xx.sample_rate_hz` | Readings per second (default 10, at most 1000); the reader warns in its log if the meter cannot keep up |
| `pm1xx.wavelength_nm` | Sent as `SENSE:CORR:WAV` when the meter connects; omitted = keep the meter's setting |
| `pm1xx.bandwidth` | `high` or `low`, sent with the same command fallbacks as pm1xx_datalogger; omitted = unchanged |
| `pm1xx.visa_backend` | pyvisa backend, default `@py` (pyvisa-py); `@ivi` uses an installed NI-VISA |
| fields | names starting with `power` (`MEAS:POW?`, W) and/or `temp` (`MEAS:TEMP?`, °C, only when the sensor head reports a temperature sensor; otherwise saved as `nan` and not sent to Grafana); letter case is ignored and anything may follow, e.g. `Power2`, `POWER_laser1`, `temperature`, `Temp_head`; default: one `power` field |
| stop / Local | On stop (SIGTERM in Docker, stop file on macOS/Windows), the reader returns the meter to Local before closing it: `control_ren(deassert_gtl)`, or on PyVISA-py 0.8.1 (no USB `control_ren`) the USBTMC/USB488 class requests GO_TO_LOCAL and REN_CONTROL on the open transport, as in UV_calibration_v1 `pm1xx_acquisition.py`. Discovery does the same after `*IDN?`. Meter services get `stop_grace_period: 30s`. A failed handoff (meter unplugged) prints a warning and still closes |
| power `unit` | `W` (default), `mW`, `uW`/`µW`, `nW`, `pW`. CSV/ROOT files, ROOT metadata, and the InfluxDB `unit` tag always hold W; any other unit is applied only in the generated dashboard query (`map()` multiplying by 1e3–1e12 after `aggregateWindow`/`last`) and as a fixed Grafana suffix. `W` uses Grafana's `watt` unit, which picks the prefix automatically. The data metadata file adds `grafana_display_units` when a unit other than W is shown |

`delimiter`, `baudrate`, `device_reset_seconds`, and `sample_line` are not used.
The meter is identified with `*IDN?`; `SYST:SENS:IDN?` gives the sensor head and
its temperature capability; `SENS:POW:RANG:AUTO?` gives the range mode. The
wavelength is read back after setting it. The bandwidth command used is
recorded as `bandwidth_set`, and the answer to `INP:PDI:FILT:LPAS:STAT?` as
`bandwidth_readback` (or "not reported by the meter"), uninterpreted.

The reader opens its files only once the meter has answered, so the metadata
always describes the real meter. Every new data file gets
`<data file>_metadata.csv` (`key,value` rows) beside the CSV file, or beside the
ROOT file when CSV is not selected; ROOT files also store it under
`instrument` in their `metadata` object. After a disconnect the reader retries
every `--reconnect-seconds`, continues in the same files, and appends a
`reconnected_utc` line to the metadata file.

On Linux/Raspberry Pi the reader container gets `/dev/bus/usb` and the rule
`c 189:* rmw` (USB device nodes) instead of a serial device, so a replugged
meter is found again. pyvisa-py detaches the kernel `usbtmc` driver itself, and
`libusb-package` supplies libusb, so nothing is installed on the host. `start`
prints a warning when a power-meter reader is enabled but no Thorlabs USB device
(vendor `1313`) is present. `configure` sets up a power-meter reader when you answer `pm` to `Device type`
(meter, rate, wavelength, bandwidth, temperature). `selftest` uses a simulated
PM103; `reader.py --simulate-meter` runs the full reader against it.

---

## 8. What `reader_manager.py` does

`reader_manager.py` is the control program. It does not parse live serial lines itself; it turns YAML entries into correctly configured `reader.py` instances.

Its major responsibilities are:

1. Load and merge `defaults` with each enabled reader.
2. Validate unique ports, unique output basenames, legal output modes, field counts, field names, `delimiter`, `plot`/`skip` values, and `sample_line`.
3. On Linux/Raspberry Pi, print a generated Compose service for each enabled reader.
4. On macOS/Windows, start and supervise one child reader process per enabled reader.
5. Restart a reader child that exits unexpectedly, unless the manager itself is stopping.

The simplified command it creates for `rtd` is:

```bash
python reader.py \
  --serial /dev/ttyACM0 \
  --baudrate 115200 \
  --config config/readers.yaml \
  --reader rtd \
  --file rtd_data \
  --setup rtd_setup \
  --measurement arduino_data \
  --outputs csv,root \
  --csv-rotate 1d \
  --root-rotate 1d
```

`delimiter`, `plot`, and `skip` are not passed as arguments: the reader reads
them from its own entry in `readers.yaml` (selected with `--reader`). A
`--delimiter` argument, when given by hand, overrides the YAML value.

This keeps the port and baud rate out of the Python source. The launcher/configuration selects them, following the same idea as a shell launcher that invokes multiple scripts with different `--serial` arguments.

---

## 9. What `reader.py` does

`reader.py` handles one reader: a serial stream, or a Thorlabs power meter when
the reader has a `pm1xx:` block (see “Power-meter readers” above; that loop polls
the meter at `sample_rate_hz` instead of reading lines). The serial loop is
conceptually:

```text
open serial port
wait device_reset_seconds
discard startup buffer

repeat:
    read one newline-delimited byte string
    decode UTF-8 safely
    split at the reader's delimiter (comma by default)
    check the value count (skipped columns included)
    keep the saved columns; check numbers and optional integer types
    timestamp the row in UTC
    write CSV if selected
    write ROOT if selected
    queue the InfluxDB copy (only fields without plot: false)
```

### Parsing rules

- Empty lines are ignored.
- Non-numeric/status text from a microcontroller is printed as `[MESSAGE]` rather than written as measurement data.
- A wrong number of values is printed as `[IGNORED]`, with the expected count (for example `expected 10 values (9 saved + 1 skipped)`).
- Columns from `skip: true` fields and disabled sensors must be present but are not checked or saved.
- `nan`, `inf`, and `-inf` are rejected deliberately.
- A configured `int` field rejects `12.5`.

### Local CSV sink

CSV files are created in:

```text
data/csv/<output_basename>_<UTC timestamp>.csv
```

Each row is flushed immediately. This favors recoverability: after an unexpected shutdown, completed rows are usually already in the file.

### Local ROOT sink

ROOT files are created in:

```text
data/root/<output_basename>_<UTC timestamp>.root
```

Each file contains:

```text
sensor_data TTree
timestamp_ns branch
one branch per enabled YAML field
metadata describing sensors, units, original types, and ROOT branch names
```

ROOT output uses the Python `uproot` package. A full CERN ROOT installation is not needed to acquire the file. You can later open the resulting ROOT files with ROOT/C++ or Python analysis tools.

### Why CSV and ROOT rotation are independent

CSV and ROOT have separate slots. For example:

```yaml
outputs: [csv, root]
csv_rotate: 12h
root_rotate: 1w
```

gives one CSV per 12 hours (00:00 and 12:00) and one ROOT file per week
(Monday to Monday). Switching CSV files does not close ROOT, and vice versa.

With file slots (the default), `stop`, `start`, and `restartall` continue the
CSV of the current slot and add a ROOT piece that is merged when the slot ends;
see README section [7]. With `file_slots: false`, every start creates new
timestamped files, and existing files are never appended to.

### InfluxDB queue

The serial loop writes local files first. It puts the InfluxDB copy into a bounded background queue. This prevents a slow database from blocking serial reads forever or consuming unlimited RAM.

If the queue fills or InfluxDB rejects a write, the log reports an error such as:

```text
[INFLUX QUEUE FULL] ... CSV/ROOT logging continues
[INFLUX ERROR] ... this sample remains in CSV/ROOT
```

Local files are the durable fallback. This version intentionally does not replay missed database writes from CSV/ROOT later.

---

## 10. How one serial line becomes InfluxDB data

For every valid serial line, the reader creates one InfluxDB point per saved field, except fields set to `plot: false` (those go only to CSV/ROOT; `skip: true` fields are not saved anywhere). The points share the same host timestamp.

For `T_cal_C`, the logical representation is:

```text
measurement: arduino_data
tags:
  setup = rtd_setup
  sensor = RTD1
  channel = T_cal_C
  unit = C
field:
  value = 20.673
time:
  host UTC timestamp
```

Why this shape?

- `measurement` identifies the broad kind of data.
- `setup`, `sensor`, `channel`, and `unit` are tags used to select series in Grafana.
- `value` is one generic numeric field, so adding a new YAML field does not require a new InfluxDB schema or Python change.
- all fields from one input line receive one common timestamp.

The current protocol does **not** carry a device timestamp. The acquisition computer stamps the data when it receives the line. Keep the host clock synchronized with NTP for meaningful time-series plots.

---

## 11. How Grafana is created and how the plot works

Grafana starts from the `grafana/grafana:12.4.0` image. Compose maps its internal port to:

```text
http://127.0.0.1:3000
```

`127.0.0.1` means local machine only. This is intentional for a standalone acquisition computer. It is not automatically exposed to the LAN.

### Provisioning

At startup Grafana reads two mounted directories:

```text
app/grafana/provisioning/  → datasource registration
app/grafana/dashboards/    → dashboard JSON generated from readers.yaml (one file per dashboard)
```

The datasource file creates an InfluxDB datasource named `InfluxDB` with UID `influxdb-main`. The dashboard provider file registers the JSON dashboard in the **Serial Sensors** folder. Therefore a new deployment has a datasource and dashboard without manually clicking through configuration pages.

### The complete automatic-dashboard chain

Three different files are necessary because they answer three different
questions:

| File | Question answered |
|---|---|
| `app/grafana/provisioning/datasources/influxdb.yaml` | Which database can Grafana query, at what URL, with which organization/bucket/token? |
| `app/grafana/provisioning/dashboards/default.yaml` | Where should Grafana look on disk for dashboard definitions, and in which Grafana folder should it place them? |
| `app/grafana/dashboards/serial-overview.json` and `serial-dashboard-*.json` | What panels, layout, refresh rate, and Flux queries should appear? Generated from `readers.yaml` by the launcher, one file per dashboard name. |

They are connected by `app/compose.yaml`:

```yaml
environment:
  INFLUX_ORG: ${INFLUX_ORG}
  INFLUX_BUCKET: ${INFLUX_BUCKET}
  INFLUX_TOKEN: ${INFLUX_TOKEN}
volumes:
  - ./grafana/provisioning:/etc/grafana/provisioning:ro
  - ./grafana/dashboards:/var/lib/grafana/dashboards:ro
```

The left sides of the mounts are repository folders. The right sides are paths
inside `lab-grafana`. `:ro` makes them read-only inside the container. Compose
also copies the three `INFLUX_*` values from the project `.env` into the Grafana
container environment.

When `lab-grafana` starts, this exact sequence occurs:

1. Grafana scans `/etc/grafana/provisioning/datasources/`.
2. It reads `influxdb.yaml`, expands `$INFLUX_ORG`, `$INFLUX_BUCKET`, and
   `$INFLUX_TOKEN` from the container environment, and creates/updates a
   datasource with stable UID `influxdb-main`.
3. Grafana scans `/etc/grafana/provisioning/dashboards/`.
4. `default.yaml` registers a file provider whose path is
   `/var/lib/grafana/dashboards`.
5. Compose has mounted the repository dashboard folder at exactly that path, so
   Grafana finds the dashboard files the launcher generated from `readers.yaml`
   just before starting the services (`serial-overview.json` and, for other
   `dashboard:` names, `serial-dashboard-<name>.json`).
6. Grafana reads each JSON file and creates/updates the dashboard with its stable
   UID (for example `serial-sensor-overview`) in the **Serial Sensors** folder.
7. Each dashboard panel refers to datasource UID `influxdb-main`; that exact UID
   matches the datasource created in step 2.
8. Grafana stores its working database representation in the `grafana-data`
   named volume. The YAML/JSON files remain the portable definition for a new
   deployment.

This chain is why opening Grafana after a fresh start shows an already-created
dashboard. No launcher code calls the Grafana browser and no Python reader
creates panels. Grafana itself imports the mounted provisioning files.

### `influxdb.yaml`, explained line by line

The file contains:

```yaml
apiVersion: 1

deleteDatasources:
  - name: InfluxDB
    orgId: 1

datasources:
  - name: InfluxDB
    uid: influxdb-main
    type: influxdb
    access: proxy
    url: http://influxdb:8086
    isDefault: true
    editable: true
    jsonData:
      version: Flux
      organization: $INFLUX_ORG
      defaultBucket: $INFLUX_BUCKET
      httpMode: POST
    secureJsonData:
      token: $INFLUX_TOKEN
```

| Key | Meaning |
|---|---|
| `apiVersion: 1` | Version of Grafana’s provisioning-file schema, not Grafana 1.x and not the datasource version. |
| `deleteDatasources` | Removes a previous datasource with this name/org before applying the desired definition, avoiding stale settings. |
| `orgId: 1` | Grafana’s default internal organization ID. It is unrelated to `INFLUX_ORG=lab`. |
| `name: InfluxDB` | Human-visible datasource name. |
| `uid: influxdb-main` | Stable machine identifier used by dashboard JSON. Changing it requires updating every dashboard reference. |
| `type: influxdb` | Selects Grafana’s built-in InfluxDB datasource plugin. |
| `access: proxy` | Grafana’s server performs queries; the browser does not connect directly to InfluxDB. |
| `url: http://influxdb:8086` | Docker service-to-service address. Inside Grafana, `localhost` would mean the Grafana container itself and would be wrong. |
| `isDefault: true` | New panels select this datasource by default. Only one datasource per Grafana org should be default. |
| `editable: true` | Allows local UI inspection/editing of datasource settings. Re-provisioning can restore the file definition. |
| `jsonData.version: Flux` | Uses InfluxDB 2.x Flux query mode. |
| `organization` / `defaultBucket` | Expanded from container environment supplied by `.env` through Compose. |
| `httpMode: POST` | Sends Flux queries as HTTP POST requests. |
| `secureJsonData.token` | Stores the token as a protected datasource secret in Grafana rather than normal visible JSON data. |

Grafana officially supports environment-variable lookup in provisioning files.
This project uses `$INFLUX_TOKEN` rather than copying the plaintext token into a
tracked YAML file.

### `default.yaml`, explained line by line

Despite its name, this file does not contain the dashboard. Its name is arbitrary;
its job is to register a dashboard **provider**:

```yaml
apiVersion: 1

providers:
  - name: Serial Sensor Dashboards
    orgId: 1
    folder: Serial Sensors
    type: file
    disableDeletion: false
    allowUiUpdates: true
    updateIntervalSeconds: 30
    options:
      path: /var/lib/grafana/dashboards
```

| Key | Meaning |
|---|---|
| `providers` | List of places from which Grafana should load dashboards. |
| `name` | Internal descriptive provider name. |
| `folder` | Grafana UI folder created/used for imported dashboards. |
| `type: file` | Dashboards come from files on the container filesystem. |
| `disableDeletion: false` | Removing a dashboard from the provisioning source may remove it from Grafana. Keep backups/version control. |
| `allowUiUpdates: true` | UI saves are allowed into Grafana’s database volume. Dashboard editability itself is declared by `editable: true` in the dashboard JSON. UI saves are not written back to that JSON file. |
| `updateIntervalSeconds: 30` | Grafana polls the directory every 30 seconds for changed JSON. A value above ten seconds deliberately uses polling, which is reliable for Docker bind mounts. |
| `options.path` | Container path containing dashboard JSON files; it matches the Compose bind mount. |

### Dashboards generated from `readers.yaml`

The visible dashboards are written by `reader_manager.py --write-dashboards
app/grafana/dashboards` every time `start`, `startservices`, `restartall`, or
`resetscripts` runs. By default every reader goes to **Serial Sensor Overview**
(`serial-overview.json`); see “Several dashboards” below. A file is rewritten
only when its result changes, and the provider picks the change up within 30
seconds, so no Grafana restart is needed. If `readers.yaml` is invalid, the
launcher prints a warning and keeps the previous dashboards; services and
readers still start.

Layout:

```text
row: <reader name> (<port>)
  [ graph: <title>               18 columns ][ <title> - latest   6 columns ]
  [ graph: <next title>                     ][ <next title> - latest        ]
  ...
row: <next reader on this dashboard> (<port>)
  ...
```

Each reader is one section (row) named `<reader name> (<port>)`; all of that
reader's graphs sit inside it, and clicking the section header folds it.

How `readers.yaml` maps onto it:

| `readers.yaml` | Dashboard |
|---|---|
| each enabled reader | a row titled with the reader name and port |
| each enabled sensor | one graph and, to its right, a panel with the latest value of each channel; both titled with the sensor name |
| sensor `title: ...` | graph title; sensors of one reader with the same `title` share one graph and one latest-values panel |
| field names | legend and latest-value names as `sensor/channel`, for example `L2T/L2 Total` |
| field `unit` | axis/value unit when every channel of a graph has the same unit (`A` amp, `mA`, `V` volt, `mV`, `W`, `kW`, `C` celsius, `F`, `ohm`, `Hz`, `%`, `Pa`, `hPa`, `g`, `kg`, `s`, `ms`; any other text is shown as a suffix) |
| field `plot: false` or `skip: true` | not shown |
| sensor or reader `enabled: false` | not shown |

Example: values 1–3 and 4 in one graph, values 5–7 in another:

```yaml
    sensors:
      L2:
        enabled: true
        title: Line 2 currents
        channels: 3
        fields:
          - {name: L2 U1, unit: A}
          - {name: L2 U2, unit: A}
          - {name: L2 U3, unit: A}
      L2T:
        enabled: true
        title: Line 2 currents     # same title: drawn in the same graph as L2
        channels: 1
        fields:
          - {name: L2 Total, unit: A}
      L3:                          # no title: graph titled "L3"
        enabled: true
        channels: 3
        fields:
          - {name: L3 U1, unit: A}
          - {name: L3 U2, unit: A}
          - {name: L3 U3, unit: A}
```

A sensor is always a run of consecutive values in the line; `title` can join
several consecutive sensors in one graph. Changing a `title` only changes the
dashboard, not the stored data, so it creates no new InfluxDB series.

Each graph asks only for the channels currently listed in `readers.yaml`:

```flux
from(bucket: v.defaultBucket)
  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "arduino_data" and r._field == "value"
      and r.setup == "currentsensor_setup"
      and ((r.sensor == "L2" and (r.channel == "L2 U1" or r.channel == "L2 U2" or r.channel == "L2 U3")) or (r.sensor == "L2T" and r.channel == "L2 Total")))
  |> aggregateWindow(every: v.windowPeriod, fn: last, createEmpty: false)
  |> yield(name: "series")
```

The filter uses only `==`, `and`, and `or` on tags, so InfluxDB applies it in
its storage engine (a pushdown) and only the selected series are read;
`contains()` would load every point of the setup into memory first, which made
long time ranges slow on a Raspberry Pi. `aggregateWindow` right after the
filter is pushed down too.

The latest-values panel has no query of its own: it uses Grafana's
`-- Dashboard --` datasource with `panelId` set to the graph beside it, and
shows the last non-null value of each series of that result (the last window of
`aggregateWindow(fn: last)` holds the most recent reading). Each graph therefore
costs one InfluxDB query per refresh. Because channels are listed explicitly, renamed, removed, or
regrouped channels leave the graphs as soon as the dashboard is regenerated.
Their old data stays in InfluxDB until retention removes it; to look at it,
use Grafana **Explore** with the InfluxDB datasource.

`v.windowPeriod` is chosen by Grafana from the time range and panel width;
`last` keeps the newest value in each window. Do not add `group(columns: ...)`
(it displayed series incorrectly in this deployment), and do not leave a
diagnostic `|> limit(n: 20)` in a panel; it returns only 20 records.

Every panel and query refers to the datasource as:

```json
{"type": "influxdb", "uid": "influxdb-main"}
```

That UID is the bridge to `influxdb.yaml`. The JSON contains no token, password,
or container URL.

Main top-level JSON values:

| JSON location | Effect |
|---|---|
| `uid` | Stable dashboard identity and URL, made from the dashboard name (`Serial Sensor Overview` → `serial-sensor-overview`) |
| `title` | The dashboard name, for example **Serial Sensor Overview** |
| `refresh: "5s"`, `time: now-30m` | Auto-refresh interval and initial time range |
| `timezone: "browser"` | Shows times in the browser time zone; stored timestamps stay UTC |
| `templating.list: []` | No dropdowns: the panels already follow `readers.yaml` |
| `panels` | `row`, `timeseries`, and `stat` panels as described above; `gridPos` places them on Grafana's 24-column grid |
| `description`, `tags` | Marks the dashboard as generated |

### Guard event markers

When a reader on a dashboard has guards, the generated dashboard gets one
annotation query, "Guard events": the `guard_events` points those readers write
(field `text`, filtered by their `setup`), shown as red markers on every graph
with the event text. Dashboards without guards have no annotations, exactly as
before.

### Several dashboards: `dashboard:`

Each reader's graphs go to the dashboard named by its `dashboard` setting.
Readers with the same name share that dashboard, each as its own row; readers
without it go to **Serial Sensor Overview**. It can also be set once under
`defaults`.

```yaml
readers:
  currentsensor:
    enabled: true
    dashboard: Current monitoring
    port: /dev/ttyACM0
    ...
  scale:
    enabled: true
    dashboard: Scale
    port: /dev/ttyACM1
    ...
```

Result in Grafana:

```text
Dashboards
└── Serial Sensors
    ├── Current monitoring    currentsensor row and its graphs
    └── Scale                 scale row and its graphs
```

| Dashboard name | File in `app/grafana/dashboards/` | Grafana UID |
|---|---|---|
| `Serial Sensor Overview` (default) | `serial-overview.json` | `serial-sensor-overview` |
| `Current monitoring` | `serial-dashboard-current-monitoring.json` | `current-monitoring` |
| `Scale` | `serial-dashboard-scale.json` | `scale` |

When no enabled reader uses a dashboard name any more, its generated file is
deleted and Grafana removes that dashboard. Only files the generator wrote are
deleted (they carry the description “Generated from config/readers.yaml”); your
own JSON files in that folder are never touched. Renaming a dashboard gives it a
new UID and URL, so update any bookmark. Two names that differ only in case or
punctuation (`Scale` and `scale`) map to the same UID; `validate` rejects them.

### Panel layout: `dashboards:` / `layout`

The optional top-level `dashboards:` section arranges one dashboard's panels on
Grafana's 24-column grid. Without it, `default_placements()` gives each reader a
row header and, per graph group, the graph (18 columns) with its latest-values
panel (6 columns), 9 units high, exactly as before.

```yaml
dashboards:
  1OPC CH552:
    layout:
      - [L2 latest, L2_Total latest, L3 latest, L3_Total latest]
      - [L2, L2_Total]
      - [L3:16, L3_Total:8]
      - {row: Power meter}
      - {height: 6, panels: [L3_Power, L3_Temp]}
    others: show            # or hide
```

`layout_placements()` reads it line by line:

| Entry | Effect |
|---|---|
| list of names, or a `"| a | b |"` string | one row of panels; `name` is a graph, `name latest` its stat panel, `name:N` sets N columns |
| `{row: Title}` | a Grafana row panel (collapsible section header) |
| `{height: N, panels: [...]}` | a row N units high |

- Names are sensor names; a graph is found through any sensor of its title group.
  `reader.sensor` resolves a name used by two readers on the same dashboard;
  without it the name is rejected as ambiguous.
- Widths not given share the remaining columns equally (the first panels get
  the extra column when it does not divide evenly). Default height: 6 for a row
  of only latest-values panels, otherwise 9.
- Errors (raised by `build_dashboards()`, so `validate` reports them): unknown
  name (with the list of sensors on the dashboard), a sensor whose fields are all
  `plot: false`/`skip: true`, a panel placed twice, widths over 24, a bad entry,
  and a `dashboards:` name that no reader's `dashboard:` uses.
- Names of a disabled reader or sensor are skipped silently
  (`dashboard_sensor_states()` knows every sensor, enabled or not), and the row
  is divided among the panels left.
- `others: show` appends every panel not placed, under its reader's row header;
  `others: hide` leaves them out.
- A latest-values panel uses the `-- Dashboard --` datasource with the graph's
  `panelId` only when that graph is on the dashboard in the same section (the
  same row header, or both before the first header). Otherwise it runs its own
  query ending in `last()`, because Grafana does not load panels inside a
  collapsed row, which would leave the stat panel without data.
- `configure` keeps the section and writes each layout row on one line.
- If dashboard generation fails on `start`, `startservices`, or `resetscripts`,
  the launcher prints a warning and keeps the previous dashboard files; readers
  are not affected.

### Customizing a dashboard

Because the files are generated, changes saved in the browser to a generated
dashboard are replaced the next time its file changes (after a `readers.yaml`
change followed by `start` or `resetscripts`). To keep your own layout,
thresholds, or styling:

- arrange panels with `dashboards: <name>: layout:` (above), which survives
  every regeneration;
- use **Save dashboard → Save as** in Grafana to make a copy with a new title;
  the copy is stored in the `grafana-data` volume and is never overwritten; or
- add your own JSON file with a different `uid` to `app/grafana/dashboards/`.

Long straight lines across hours without data (for example overnight) are drawn
by Grafana between the last point before the gap and the first point after it.
In your copy, set **Graph styles → Disconnect values → Threshold** (for example
`10m`) to break them. It is not preset because a fixed threshold can hide every
line when zooming out to many days.

---

## 12. Launcher commands and safe lifecycle choices

The Linux/Raspberry Pi/macOS launcher is:

```bash
./dashboard.sh <command>
```

The Windows equivalent is:

```powershell
.\dashboard.ps1 <command>
```

| Command | What it does | Does it delete measurements/dashboards? |
|---|---|---|
| `init` | Generates `.env` if missing | No |
| `configure` | Interactive reader configuration | No |
| `validate` | Checks YAML structure, fields, ports/config consistency without reading the device | No |
| `selftest` | Uses `sample_line` and temporary files to test parsing/CSV/ROOT writes | No |
| `startservices` | Regenerates the dashboards from `readers.yaml`, starts InfluxDB + Grafana only | No |
| `start` | Regenerates the dashboards, starts InfluxDB, Grafana, and every enabled reader | No |
| `stop` | Gracefully stops the complete stack | No |
| `restartall` | Runs `stop`, then `start` | No |
| `resetscripts` | Regenerates the dashboards, restarts/rebuilds only readers | No |
| `logs` | Follows reader logs | No |
| `alllogs` | Follows readers + InfluxDB + Grafana logs | No |
| `status` | Shows running containers/processes | No |
| `credentials` | Displays URLs and credentials from `.env`, and which guard-action secrets are set (names only) | No |
| `secret NAME` | Stores a guard action's password or URL in `.env` without echoing it | No |
| `guards` | Shows the outlet states (read-only) and each guard's state from `data/logs/<reader>_guards.json` | No |
| `retention` | Applies `.env` retention to the existing default bucket | May delete old data later if retention is shortened |
| `wipedatabase` | Deletes InfluxDB/Grafana volumes; keeps `.env`, `readers.yaml`, and local CSV/ROOT files | **Yes: database and Grafana state** |
| `freshinstall` | Removes runtime state and restores clean reader configuration but preserves local `data/` files | **Yes: database and Grafana state** |

### The practical distinction: `stop`, `restartall`, `wipedatabase`, and `freshinstall`

```text
stop / start / restartall
    normal operation
    preserves Docker volumes, .env, readers.yaml, CSV, ROOT

resetscripts
    after reader code, port, YAML, or output changes
    preserves database/dashboard/local files

wipedatabase
    discard only InfluxDB + Grafana state, keep .env, readers.yaml, and local CSV/ROOT

freshinstall
    clean deployment state, reset readers.yaml to template,
    preserve only local data/csv and data/root
```

After `wipedatabase`, run `start`. InfluxDB sees an empty new volume and initializes a new empty database using the *same* organization, bucket, username, password, token, and retention values still stored in `.env`. You do **not** need to run `configure` again; your serial ports, field layout, and CSV/ROOT choices remain in `readers.yaml`.

`restartall` has the same intent as a traditional `resetall` launcher that stops Python scripts and Docker, then starts them again. It is the normal choice for a temporary Grafana/InfluxDB/port problem. It does **not** use Docker’s `-v` option and does not erase stored measurements.

---

## 13. Platform differences

### Linux / Raspberry Pi

1. `configure` builds the reader image temporarily to run the manager interactively.
2. `start` validates real `/dev/tty*` paths and read/write permissions.
3. The manager generates `app/runtime/generated.linux.yaml`.
4. Compose starts a reader container per enabled port. Power-meter readers get the USB bus instead of a serial device.

You normally need membership in the serial group:

```bash
sudo usermod -aG dialout "$USER"
```

Log out/in after this command.

### macOS

Docker Desktop runs InfluxDB/Grafana. The launcher creates a local `app/runtime/venv` only if packaged reader binaries are absent, then runs `reader_manager.py` as a background host process. Its log is:

```text
app/runtime/logs/reader-manager.log
```

Use `/dev/cu.*` serial ports, not `/dev/tty.*`, for normal outgoing serial connections.

### Windows

Docker Desktop runs InfluxDB/Grafana. The PowerShell launcher runs the manager on the host, using Python in `app/runtime/venv` or files such as:

```text
app/reader/bin/reader-manager.exe
app/reader/bin/reader.exe
```

Power-meter readers use pyvisa-py by default, as pm1xx_datalogger does; if the meter is not found, install the Thorlabs/NI-VISA driver and set `visa_backend: "@ivi"`.

Use `COM5`, `COM6`, etc. Only one program can normally hold a COM port, so close Arduino Serial Monitor, PuTTY, VS Code serial monitors, and old readers first.

---

## 14. External HDD output for a short Raspberry Pi test

The external-drive helpers redirect only `data/`. They do not move InfluxDB/Grafana Docker volumes from the SD card.

```bash
./dashboard.sh stop
./app/tools/use_external_data.sh "/media/$USER/DRIVE_LABEL"
# type EXTERNAL
./dashboard.sh start
```

The setup helper saves the original local directory as:

```text
data.sd-before-external
```

and creates a symbolic link:

```text
data → /media/<user>/DRIVE_LABEL/lab-dashboard-test-data
```

When finished:

```bash
./dashboard.sh stop
./app/tools/remove_external_data.sh
# type RESTORE
sudo umount "/media/$USER/DRIVE_LABEL"
```

The removal helper verifies that `data` is a symbolic link before calling `unlink`; it never uses `rm -rf` on the target drive. Never disconnect the disk while readers are running.

---

## 15. Useful Docker inspection commands

The launcher is preferred, but these commands help when learning or debugging:

```bash
# Running containers for this project
docker ps

# Disk usage: images, containers, volumes, build cache
docker system df -v

# InfluxDB/Grafana service status through the project definition
docker compose --env-file .env -f app/compose.yaml ps

# Base service logs
docker compose --env-file .env -f app/compose.yaml logs --tail=100 influxdb grafana

# One Linux reader’s logs
docker logs --tail=100 -f lab-reader-rtd

# The resolved Compose definition, after environment substitutions
docker compose --env-file .env -f app/compose.yaml config
```

Avoid generic destructive cleanup such as:

```bash
docker system prune -a --volumes
```

unless you understand every Docker workload on the machine. It can remove unused Docker resources outside this project. Use the project’s `wipedatabase` or `freshinstall` commands when the intention is specifically to reset this dashboard.

---

## 16. A safe learning workflow

Use this sequence when adding a new serial device:

```text
1. Confirm its serial output in a terminal monitor.
2. Decide whether it is a new physical port (new reader) or extra values on an existing line (same reader, more fields).
3. Configure/enable the reader and its port.
4. Enter fields in exact CSV order.
5. Set a representative sample_line.
6. validate
7. selftest
8. startservices and confirm Grafana/InfluxDB work
9. start acquisition
10. inspect logs, CSV/ROOT, InfluxDB Data Explorer, then Grafana.
```

Commands:

```bash
./dashboard.sh configure
./dashboard.sh validate
./dashboard.sh selftest
./dashboard.sh startservices
./dashboard.sh start
./dashboard.sh logs
```

For another physical port, create/enable another entry such as `scale:` or `opc4:` in the same `readers.yaml`. Do not duplicate the Python program.

---

## 17. Where to look when something is wrong

| Symptom | First place to inspect |
|---|---|
| Port cannot open | `config/readers.yaml`, `ls /dev/ttyACM* /dev/ttyUSB*`, user `dialout` group |
| Reader starts but rejects lines | Reader logs; verify `delimiter`, value count/order (skipped columns count too), and numeric values |
| CSV works but Grafana has no data | `logs` for `[INFLUX ERROR]` / `[INFLUX QUEUE FULL]`; InfluxDB Data Explorer |
| Grafana has a short/odd plot | Verify panel Flux query has no diagnostic `limit`; choose a wider time range; compare in Data Explorer |
| Credentials stop working | Restore matching `.env`; do not create a new token against an old InfluxDB volume |
| Files fill the SD card | Check `du -sh data/csv data/root`; reduce retention/archival period or use an external HDD workflow |
| Dashboard page works but serial reader does not | `startservices` is intentionally database-only; run `start` after hardware is ready |
| Need a clean retry without losing measurements | Use `restartall`, not `wipedatabase` |
| `validate` says "Not set in .env" | `./dashboard.sh secret NAME` for each name it lists |
| A guard did not switch | `guards` (armed/tripped, value, outlet state); `[GUARD]` lines in `logs`; `data/csv/<basename>_guard_events.csv`; `dry_run` still set; `selftest` for the action's login |
| Need log lines from before a restart | `data/logs/<reader>_<date>.log` (kept `log_days` days); `./dashboard.sh logs` only shows the current containers/run |
| `data/logs` grows | Lower `log_days` or `log_max_mb`; a repeated `[IGNORED]` line usually means the fields or `delimiter` do not match the device |

Useful commands:

```bash
./dashboard.sh status
./dashboard.sh logs
./dashboard.sh alllogs
./dashboard.sh credentials
```

---

## 18. What the project intentionally does not do yet

- It accepts flat numeric lines (comma, tab, semicolon, space, or one chosen symbol between values) and Thorlabs PM1xx power meters over USB only. JSON, binary packets, TCP, MQTT, OPC UA, and other protocols are not abstracted prematurely.
- It does not replay InfluxDB failures from local CSV/ROOT automatically.
- It uses the host receive time, not a device-provided timestamp.
- It uses one shared configured InfluxDB bucket. More buckets can be created through InfluxDB if needed, but managed readers use `INFLUX_BUCKET` from `.env` by design.
- It does not expose Grafana/InfluxDB to the LAN by default; ports bind to `127.0.0.1` for safety.
- Guards only switch things **off** and are a software interlock: if the computer, its network, or the reader stops, nothing trips. They do not replace hardware protection.

These are deliberate boundaries for a simple, maintainable first version. Add a new abstraction only when a real second protocol or workflow requires it.

---

## 19. Before asking “where do I edit this?”

Use this mapping:

| You want to change… | File/command |
|---|---|
| Serial port or baud rate | `./dashboard.sh configure` or `config/readers.yaml` |
| CSV names/order/units | `config/readers.yaml` |
| Which readers run | `enabled: true/false` in `config/readers.yaml` |
| CSV vs ROOT vs both | `outputs:` in `config/readers.yaml` |
| File rotation (slot length) | `csv_rotate` / `root_rotate` in `config/readers.yaml` (`12h`, `1d`, `1w`, `month`, …) |
| How long reader log files are kept | `log_days` / `log_max_mb` in `config/readers.yaml` |
| Dates in local time instead of UTC | `timezone: America/Denver` in `config/readers.yaml` |
| Database retention | `.env`, then `./dashboard.sh retention` for an existing bucket |
| Grafana username/password | `.env` before first initialization; change through Grafana or edit `.env` only before a new initialization |
| InfluxDB username/password/token | `.env` before first initialization; preserve it with the database. `wipedatabase` keeps these values. |
| Grafana panel styling/query | Grafana browser UI, then **Save dashboard** |
| Value separator, hidden or ignored columns | `delimiter`, `plot: false`, `skip: true` in `config/readers.yaml` |
| Reader parser behavior | `app/reader/reader.py` only when the flat line protocol itself changes |
| Multiple physical devices | Add/configure another reader entry in `config/readers.yaml` |
| Panel arrangement of a dashboard | `dashboards: <name>: layout:` in `config/readers.yaml` |
| Switch an outlet or send a message when a value is too high/low | `actions:` and a sensor's `guards:` in `config/readers.yaml` |
| A password or URL for an action | `./dashboard.sh secret NAME` (stored in `.env`, named by `password_env:`/`url_env:`) |
| A script for a `command` action | `scripts/` |

That separation is the central design choice: YAML describes the acquisition layout, `.env` describes protected service configuration, launchers manage lifecycle, and Python stays general.

---

## 20. `tmux`: original launcher versus this generated dashboard

Your original `run_2opc.sh` uses `tmux` to keep several Python programs alive after the terminal closes. That is an important part of the original launcher design and should be explained when working with that script.

The generated dashboard project delivered here currently has a different process-management implementation:

| Platform | What keeps readers running | Where to inspect output |
|---|---|---|
| Linux / Raspberry Pi | Docker containers with `restart: unless-stopped` | `./dashboard.sh logs` |
| macOS | `nohup` host manager plus `app/runtime/reader.pid` | `./dashboard.sh logs` |
| Windows | PowerShell `Start-Process` plus `app/runtime/reader.pid` | `.\dashboard.ps1 logs` |

There are therefore no `tmux new-session`, `tmux send-keys`, or `tmux attach-session` calls in the generated `dashboard.sh`. Docker restart policies currently keep Linux/Raspberry Pi readers alive; macOS and Windows launchers track a host manager PID and log. This is a difference from your original launcher, not a reason to dismiss or erase its tmux design.

If the project you are running on the Raspberry Pi has tmux lines, it is a different/earlier launcher version or the original `run_2opc.sh`, not the generated `dashboard.sh` in this delivery. I incorrectly described the lack of tmux as a deliberate replacement without clearly separating those two codebases. The documentation should not have implied that your original project did not use tmux.

You may still use tmux as a convenient terminal workspace, for example:

```bash
tmux new -s dashboard
./dashboard.sh logs
```

That only keeps the *log-viewing terminal* open. It does not own, stop, or restart the generated dashboard services. Pressing `Ctrl+C` leaves the containers/readers running; use `dashboard.sh stop` when you actually want to stop acquisition.

---

## 21. Bash launcher: `dashboard.sh`

The first lines establish a predictable execution environment:

```bash
#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
```

- `#!/usr/bin/env bash` asks the operating system to run the file using Bash found in `PATH`.
- `set -e` stops on a failed command instead of continuing with a half-completed deployment.
- `set -u` treats an unset variable as an error; this catches missing configuration early.
- `set -o pipefail` makes a pipeline fail if any command inside it fails, not only the last one.
- `${BASH_SOURCE[0]}` is the path to this script. The launcher sits in the project folder, so its own folder is `PROJECT_DIR`; commands work even when launched from another directory, such as `~/Downloads`.

The launcher records important paths once:

```bash
APP_DIR="$PROJECT_DIR/app"
RUNTIME_DIR="$APP_DIR/runtime"
READER_DIR="$APP_DIR/reader"
ENV_FILE="$PROJECT_DIR/.env"
BASE_COMPOSE="$APP_DIR/compose.yaml"
GENERATED_COMPOSE="$RUNTIME_DIR/generated.linux.yaml"
READERS_CONFIG="$PROJECT_DIR/config/readers.yaml"
READERS_TEMPLATE="$PROJECT_DIR/examples/readers.starter.yaml"
DASHBOARD_DIR="$APP_DIR/grafana/dashboards"
PID_FILE="$RUNTIME_DIR/reader.pid"
VENV_DIR="$RUNTIME_DIR/venv"
```

This avoids fragile relative paths such as `../../config/readers.yaml`, and
keeps everything the launcher creates under `app/runtime/`. The generated Linux Compose file is intentionally separate: it is recreated from `readers.yaml` and must not be edited by hand.

### Credentials are generated before Docker initializes InfluxDB

`init_env` creates `.env` only when it is absent. It uses random values rather than a shared hard-coded password. A shortened version of the generated file is:

```dotenv
INFLUX_USERNAME=admin
INFLUX_PASSWORD=<random-password>
INFLUX_ORG=lab
INFLUX_BUCKET=sensors
INFLUX_TOKEN=<random-64-hex-token>
INFLUX_RETENTION=30d

GRAFANA_USER=admin
GRAFANA_PASSWORD=<random-password>
INFLUX_IMAGE=influxdb:2.9.1
GRAFANA_IMAGE=grafana/grafana:12.4.0
```

On the first `docker compose up`, InfluxDB consumes `DOCKER_INFLUXDB_INIT_*` variables and creates the initial user, organization, bucket, retention policy, and operator token. The launcher therefore does not need to “discover” a token afterward: it creates the exact token first, keeps it in the local `.env`, and supplies it consistently to InfluxDB, Grafana, and readers.

`load_env` reads `NAME=value` entries without executing arbitrary shell code from `.env`. It also validates image references and retention syntax before a deployment starts. Keep `.env` private and back it up together with the Docker volumes. It is not included in the delivery archives.

### Docker command wrapper

Instead of repeating a long command in every function, the script has wrappers conceptually equivalent to:

```bash
docker compose --env-file .env -f app/compose.yaml up -d
```

The pieces mean:

- `docker compose`: Compose subcommand supplied by Docker.
- `--env-file .env`: substitute `${VARIABLE}` in Compose using this project’s credentials/configuration.
- `-f app/compose.yaml`: choose the base service definition.
- `up`: create or start services.
- `-d`: detach so the launcher returns to the terminal while services continue in the background.

On Linux/Raspberry Pi, an extra generated file is included with a second `-f` flag. Compose merges both files: the base file defines InfluxDB and Grafana; the generated overlay defines one reader container per enabled reader.

### What each lifecycle command actually does

| Command | Implementation meaning | Preserves Influx/Grafana data? |
|---|---|---|
| `init` | Creates `.env` only | Yes |
| `configure` | Interactively changes `config/readers.yaml` | Yes |
| `validate` | Runs reader-manager checks without opening a port | Yes |
| `startservices` | Regenerates the dashboards; starts only InfluxDB and Grafana | Yes |
| `start` | Regenerates the dashboards, generates Linux reader overlay if needed, starts services/readers | Yes |
| `stop` | Stops managed readers and `docker compose down` | Yes, named volumes remain |
| `restartall` | Equivalent to safe `stop` then `start` | Yes |
| `resetscripts` | Regenerates the dashboards; rebuilds/restarts readers only | Yes |
| `wipedatabase` | Requires `WIPE DATABASE`; removes Docker volumes while preserving `.env`, YAML, CSV, and ROOT | No database/dashboard data |
| `freshinstall` | Requires `FRESH INSTALL`; removes project runtime state but preserves `data/` | No database/dashboard data; CSV/ROOT files survive |

This distinction is important: **normal stop/start and `restartall` do not delete database volumes**. Only the destructive commands use Compose’s `down -v` behavior.

---

## 22. Docker Compose and the container architecture

`app/compose.yaml` is the stable base definition. It contains services that are always the same for every setup:

```text
app/compose.yaml
├── influxdb       persistent time-series database
└── grafana         dashboard web application

generated.linux.yaml
├── reader-rtd     generated only when reader `rtd` is enabled
├── reader-scale   generated only when reader `scale` is enabled
└── ...
```

One reader container is created **per enabled reader**, not per logical sensor. The current `lab-reader-rtd` container means “the process that owns the `rtd` physical serial port.” It is not a special RTD implementation. If a future reader is named `scale`, Linux creates `lab-reader-scale`; if it is disabled, it creates no container.

### InfluxDB service

The important Compose concepts are:

```yaml
services:
  influxdb:
    image: ${INFLUX_IMAGE}
    container_name: lab-influxdb
    ports:
      - "127.0.0.1:8086:8086"
    volumes:
      - influxdb-data:/var/lib/influxdb2
      - influxdb-config:/etc/influxdb2
```

- `image` selects a published container image. The actual pinned tag comes from `.env`.
- `container_name` gives a convenient stable name for `docker logs lab-influxdb`.
- `127.0.0.1:8086:8086` maps host port 8086 only to the local computer. The left side is the host address/port; the right side is the port inside the container. This default avoids unintentionally exposing credentials to the LAN.
- Named `volumes` are Docker-managed persistent disks. They live outside the project folder, so deleting the project folder alone does not remove measurements.

The health check runs InfluxDB’s own `influx ping` command. Grafana and Linux readers use `depends_on: condition: service_healthy`, so they wait for the database to become usable rather than merely waiting for its process to start.

### Grafana service and provisioned datasource

Grafana has its own named volume for users, dashboards saved through the browser, and settings. It mounts this repository directory read-only:

```yaml
volumes:
  - ./grafana/provisioning:/etc/grafana/provisioning:ro
  - ./grafana/dashboards:/var/lib/grafana/dashboards:ro
```

`ro` means read-only inside the container: Grafana can load the supplied datasource/dashboard templates but cannot silently alter source-controlled project files. The datasource YAML uses `${INFLUX_ORG}`, `${INFLUX_BUCKET}`, and `${INFLUX_TOKEN}`. Grafana performs this substitution from its container environment, so it connects automatically after first start.

Inside Compose, services use Docker DNS. Therefore a reader or Grafana reaches InfluxDB at:

```text
http://influxdb:8086
```

Inside a container, `localhost` means that same container, not the Raspberry Pi/host. Host readers on macOS/Windows instead use `http://localhost:8086`, because they run outside Docker.

### Linux reader overlay

The reader manager generates service fragments similar to:

```yaml
services:
  serial-reader-rtd:
    image: lab-dashboard-reader:local
    container_name: lab-reader-rtd
    restart: unless-stopped
    devices:
      - "/dev/ttyACM0:/dev/ttyACM0"
    volumes:                   # relative to app/, the folder of app/compose.yaml
      - ../data:/app/data
      - ../config/readers.yaml:/app/readers.yaml:ro
    command:
      - python
      - /app/reader.py
      - --serial
      - /dev/ttyACM0
      - --reader
      - rtd
```

Each generated service also gets `logging: {driver: json-file, options: {max-size: "10m", max-file: "3"}}` and, unless `log_days: 0`, `--log-dir /app/data/logs --log-days N --log-max-mb M` in its command; readers with guards get the `.env`/`scripts/` mounts and `--project-root /app` (section 24).

`devices` passes a Linux character device into the container at the same path. This is why Linux/Raspberry Pi can containerize the serial reader. Docker Desktop on macOS/Windows runs Linux containers in a VM and does not provide this direct serial device path reliably, so those platforms run the same Python code on the host.

`restart: unless-stopped` makes Docker restart a container after a crash or host reboot, except when you deliberately stopped it. It replaces the “keep this terminal or tmux pane open” role from the original scripts.

### Images are downloaded once, then reused

The first `start` asks Docker to pull InfluxDB/Grafana images because the machine has no local copy. A later `start` checks whether the configured image tag is already present and normally reuses it; it does **not** reinstall the applications each time. The local reader image is built from `app/reader/Dockerfile` and Docker reuses unchanged build layers. `resetscripts` is the preferred command after changing reader Python code.

To inspect real state:

```bash
docker compose --env-file .env -f app/compose.yaml ps
docker image ls
docker volume ls
docker volume inspect lab-dashboard_influxdb-data
```

---

## 23. `config/readers.yaml`: the single acquisition edit file

This is the normal file to edit. It is not necessary to create a separate YAML file for every sensor/device. The file has one defaults block plus one reader entry for every physical input stream:

```yaml
defaults:
  baudrate: 115200
  outputs: [csv, root]
  measurement: arduino_data

readers:
  rtd:
    enabled: true
    port: /dev/ttyACM0
    output_basename: rtd_data
    setup: rtd_setup
    sensors:
      RTD1:
        enabled: true
        channels: 8
        fields:
          - {name: raw, type: int, unit: ADC}
          - {name: ratio, unit: ratio}
```

YAML indentation defines nesting. Use spaces, not tabs, for indentation (tab-separated *device data* is handled by `delimiter: tab`). Here, `defaults` applies to every reader unless a reader overrides a setting. Under `readers`, `rtd` is an identifier chosen by you. It corresponds to one serial port and one incoming line.

The file has up to four top-level sections, in any order:

| Section | Required | Holds |
|---|---|---|
| `readers:` | yes | one entry per device; under each, `sensors:` with `fields:` and optional `guards:` |
| `defaults:` | no | settings every reader inherits |
| `dashboards:` | no | `layout:` (and `others:`) per dashboard name (section 11) |
| `actions:` | no | named actions that guards run (section 24, `actions.py`) |

### The difference between reader, sensor, and field

```text
reader  = one physical serial connection / one flat line
sensor  = one logical group of consecutive values in that line
field   = one column of that line (saved, plot: false, or skip: true)
```

For an RTD board line (`examples/rtd-8-values.yaml`):

```text
8281,0.2527161,109.2492,33.939,33.958,20.673,20.692,0
```

there is one reader (`rtd`), one sensor (`RTD1`), and eight fields. If a microcontroller later sends RTD values followed by scale values on the *same* port and line, define two sensors under the one reader in their transmitted order. This still creates one reader/container because the serial source is one port.

If the scale is connected through a different port, create a second top-level reader. That creates a second Linux container or a second child host-reader process.

### Field types: optional, not busywork

The reader already converts the text values into numbers; it does not require every field to state `type: float`. Missing `type` defaults to `float`, so the concise form is valid:

```yaml
- {name: T_cal_C, unit: C}
```

Set `type: int` only when the source is truly integral and you want an integer ROOT branch, such as `raw` ADC counts or a fault code. Values such as `19.541` must remain floats. The validation step catches an invalid integer in `sample_line` before the live port is opened.

### Output selection and independent rotation

`outputs` controls outputs per reader:

```yaml
outputs: [csv]        # only CSV
outputs: [root]       # only ROOT
outputs: [csv, root]  # both, the default
```

CSV and ROOT are separate sink objects. A reader set to CSV-only does not import/create a ROOT sink; a ROOT-only reader does not open a CSV file. They have their own clocks:

```yaml
csv_rotate: 1d
root_rotate: 1d
```

Changing one does not conflict with the other. Files are created below `data/csv/` and `data/root/`; with file slots a restart continues the CSV of the slot and adds a ROOT piece, and nothing is ever overwritten.

### Time zone of dates: `timezone`

```yaml
timezone: America/Denver   # under defaults: or one reader; left out = UTC
```

Each reader reads `timezone` from its own configuration at start
(`reader.apply_timezone`), so `selftest` and live acquisition behave the same;
`validate` rejects unknown names (`check_timezone`). It sets the module-level
`DISPLAY_TZ` used by `local_time()` and `file_stamp()`:

- data file names: `<basename>_20261204T205001_123456MST.csv` instead of
  `..._20261205T035001_123456Z.csv` (the abbreviation keeps the two 01:xx hours of
  the November change apart);
- CSV: with `local` in `csv_times`, a `timestamp_local` column (ISO 8601 with
  offset). The default CSV time is `timestamp_ns` only (UTC nanoseconds, exact:
  `timestamp_ns()` subtracts the epoch instead of multiplying a float), the same
  number as in ROOT files and InfluxDB. `csv_times` (`--csv-times`) chooses any
  of `ns`, `utc`, `local`, written in the order utc, ns, local; it changes only
  the CSV, ROOT and InfluxDB always get `timestamp_ns`;
- `_metadata.csv`: `file_started_local`, `timezone`, `meter_connected_local`,
  `reconnected_local` in addition to the UTC keys;
- `data/logs`: file date and line times in local time (new file at local
  midnight), console status lines too;
- guard events file: a `time_local` column for new files (an existing file keeps
  its columns); guard status, `./dashboard.sh guards`, and `{time}` in messages
  use `2026-12-04 20:50:01 MST` (`actions.time_text`); the status file also has
  `updated_epoch`, which `guards` uses to detect a stale reader.

Python's `zoneinfo` provides the rules (daylight saving included); the `tzdata`
package in `requirements.txt` supplies them in the slim Docker image and the
PyInstaller programs (`--collect-data tzdata`). Grafana is unaffected: it
always shows times in the browser's time zone.

### Log files and Docker log limits

Each reader also writes everything it prints to
`data/logs/<reader>_<YYYY-MM-DD>.log` (date and line times in `timezone`, else UTC):

```yaml
log_days: 30      # keep this many days of files; 0 = no log files
log_max_mb: 50    # per reader and day; then one "[LOG] daily limit" line and nothing more that day
```

`reader.py` does this with `DailyLog` and `TeeStream`: `sys.stdout` and
`sys.stderr` are wrapped so each complete line goes to the console (Docker or
the manager log, as before) and to the day's file. A new day opens a new file
and deletes that reader's files older than `log_days`. A write error (disk full)
is ignored so acquisition never stops because of a log. The manager passes
`--log-dir` (`<project>/data/logs`, or `/app/data/logs` in Docker, inside the
existing `../data` mount), `--log-days`, and `--log-max-mb`; with `log_days: 0`
it passes none. `selftest` writes no log files.

Docker's own logs are now bounded: InfluxDB and Grafana (`x-logging` in
`app/compose.yaml`) and every generated reader service use the `json-file`
driver with `max-size: 10m` and `max-file: 3`, so each container keeps at most
about 30 MB. These logs still disappear when a container is replaced
(`stop`, `restartall`, `resetscripts`); `data/logs` is the lasting record.

### What `sample_line` does

`sample_line` is **not sent to the microcontroller and never used as live data**. It is a representative line used by `validate` and `selftest` to prove that the field count/types match the expected protocol. Keep it updated when you change the layout. Delete neither the actual hardware reader nor the live serial flow uses this value.

`readers.starter.yaml` (one disabled generic reader) is the reset template. `freshinstall` restores `readers.yaml` from it so an accidental experimental configuration is not silently retained. Daily use only requires `readers.yaml`.

---

## 24. Python architecture: manager first, reader second

The Python code is split by responsibility rather than by sensor type:

```text
reader_manager.py     reads/validates readers.yaml and supervises readers
reader.py             owns one serial port or power meter, reads values, writes outputs
pm1xx.py              talks to Thorlabs power meters (used by reader.py)
actions.py            guards and their actions (used by reader.py and reader_manager.py)
slots.py              file slots and the ROOT merge (used by reader.py)
```

This is why adding a new sensor does not require a new Python file. The manager starts one copy of `reader.py` for each enabled top-level reader and passes arguments such as `--serial /dev/ttyACM0 --reader rtd`.

### `reader_manager.py`

The manager converts YAML into validated `ReaderSpec` records. Before deployment it checks, among other things:

- every enabled reader has a unique port and output basename;
- `channels` equals the number of listed `fields`;
- field names and ROOT-safe branch names do not collide;
- only valid output formats (`csv`, `root`) and number types (`float`, `int`) are used;
- `delimiter` is a supported separator, and `skip`/`plot` are `true` or `false`;
- `sample_line`, when present, contains one value per field (skipped and disabled-sensor columns included) and compatible types for saved fields.

It uses Python argument lists rather than a shell command string:

```python
command = [
    sys.executable,
    reader_path,
    "--serial", spec.port,
    "--reader", spec.name,
]
```

This avoids shell quoting problems when file paths contain spaces and avoids interpreting configuration text as shell code.

On Linux the same validated configuration is converted into `generated.linux.yaml`. On macOS/Windows the manager supervises host child processes. Thus, the configuration semantics are the same even though the process launcher differs.

#### Complete `reader_manager.py` function map

| Code element | Purpose and reason it exists |
|---|---|
| `ReaderSpec` | Dataclass holding one fully resolved reader: name, port, baud, output choice, measurement/setup, rotations, sample and configuration path. It replaces loosely related dictionaries after validation. |
| `ReaderSpec.slug` | Converts the reader name into a Compose/container-safe suffix. |
| `stop_requested` | Signal handler that tells the host manager to stop supervising/restarting children. |
| `read_yaml` | Opens YAML with safe loading and requires a mapping at the top level. |
| `normalize_outputs` | Converts YAML output syntax into a canonical tuple and rejects anything except `csv`/`root`. |
| `validate_output_basename` | Rejects separators, `..`, or unsafe names that could escape `data/`. |
| `validate_sensor_config` | Validates enabled sensors, channel counts, field names, units/types, duplicate display/ROOT names, and sample compatibility. |
| `load_specs` | Merges `defaults` with each reader override and returns normalized enabled `ReaderSpec` records. |
| `available_windows_serial_ports` | Uses pyserial enumeration for `COM` ports; Windows COM names are not filesystem paths. |
| `validate_specs` | Checks uniqueness across readers (ports and basenames) and optionally verifies real port availability. |
| `reader_arguments` | Builds the controlled argument list sent to one `reader.py` process. This is where YAML becomes `--serial`, `--baudrate`, `--outputs`, rotations, log-file settings, and other CLI values. |
| `parse_log_days`, `parse_log_max_mb`, `log_arguments` | Check `log_days` (0–3650) and `log_max_mb` (> 0) and build the reader's log arguments for the host or Docker. |
| `reader_program` | Chooses packaged reader executable when available or the current Python interpreter/source file otherwise. |
| `configure` | Interactive editor for enabling readers and selecting port, baud, outputs, and rotation; it writes the one `readers.yaml`. |
| `compose_overlay` | Serializes one Linux Compose service per enabled reader, including device mapping, mounts, labels, environment, dependencies, and command arguments. |
| `run_self_tests` | Invokes each reader in self-test mode against its configured sample without opening hardware/InfluxDB, then `test_actions`. |
| `test_actions` | Checks each action used by a guard of an enabled reader without switching or sending (netBooter `$A5`, TCP connect for http/notify, program exists for command); unused actions are listed as such. |
| `show_guards` | `--guards`: reads each used action's device state (netBooter `$A5`, read-only) and each enabled reader's `data/logs/<reader>_guards.json`; reports stopped readers, status older than `STALE_STATUS_SECONDS` (60 s), and readers that have not written one yet. A guard whose label is not in the file is matched by sensor and field (`_watched`) and reported as changed since the reader started, or as not in the running reader. |
| `load_specs` (guards) | Parses `actions:` once and each enabled reader's guards; sets `has_guards`/`uses_commands` on the `ReaderSpec`; fails when a `.env` name used by those guards is missing. |
| `run_manager` | Desktop supervisor: starts one child per enabled reader, monitors exits, restarts unexpected failures, and stops children during shutdown. |
| nested `start` | Creates one concrete child process with inherited Influx environment and controlled stdout/stderr. |
| `build_parser` | Defines manager CLI modes (`--validate`, `--configure`, `--print-compose`, `--self-test`, `--run`, etc.). |
| `main` | Selects exactly one requested mode, loads config/root paths, and returns a meaningful process exit code. |

### `reader.py`

The reader has one task: turn one valid serial line, or one round of power-meter readings, into timestamped samples and deliver them to independent output sinks. For serial readers:

```text
serial bytes
  -> UTF-8 decode (invalid characters ignored)
  -> strip newline
  -> split by the reader's delimiter
  -> validate count (skipped columns included) and number types of saved columns
  -> host UTC timestamp
  -> CSV sink / ROOT sink / Influx queue (plot: true fields only)
```

If a line is incomplete, contains text, has the wrong number of columns, a non-number, a non-finite value (`nan`, `inf`), or a fractional value in an `int` field, it is counted and rejected. The process remains alive and waits for the next line. This is important when an Arduino resets and prints a startup message.

The receive timestamp is generated on the computer in UTC. It is a deliberate simple policy: all outputs use the same timestamp and no device clock synchronization is needed. If you later add an embedded timestamp, that is the one place where the parsing/timestamp stage should be extended.

### CSV sink

The CSV sink writes a header and flushes each accepted row. A row looks conceptually like:

```csv
DateTime,RTD1.raw[ADC],RTD1.ratio[ratio],RTD1.T_cal_C[C]
2026-07-16T19:21:15.123456+00:00,8281,0.2527161,20.673
```

Immediate flushing makes the CSV useful if power fails, with the tradeoff of slightly more write activity. This follows your original workflow: existing analysis can continue to use CSV files.

### ROOT sink

The ROOT sink uses `uproot`, which writes a ROOT `TTree` without requiring the full CERN ROOT framework on the acquisition computer. Each ROOT file contains a `sensor_data` tree with:

```text
timestamp_ns
RTD1_raw
RTD1_ratio
RTD1_T_cal_C
...
```

The original field name is preserved in metadata and a ROOT-safe branch name is used for the tree. ROOT data is buffered in small batches (`root_batch_size`, default 64) then flushed. On ordinary stop, the reader flushes the final batch and closes the ROOT file. A forced power loss can lose the unflushed final batch; CSV is flushed more frequently.

### Influx sink and failure isolation

Influx writes happen through a bounded background queue. This prevents a temporary database/network delay from blocking serial reads. If InfluxDB is down, the reader reports the failure while local enabled CSV/ROOT logging continues. The queue is deliberately bounded, so a long outage cannot consume unlimited RAM.

This version does not replay old database writes from CSV/ROOT automatically. The local files are the durable acquisition record; import/replay can be added later once a real recovery workflow is needed.

#### Complete `reader.py` function/class map

| Code element | Purpose and reason it exists |
|---|---|
| `Channel` | Immutable sensor/field/unit/type record, with its column position and `plot` setting, shared by parsing and all sinks. |
| `display_name` | Produces human-readable CSV/Influx series identity. |
| `root_name` | Produces a ROOT-safe branch identifier. |
| `request_stop`, `should_stop` | Combine OS signals and optional manager stop-file into graceful shutdown state. |
| `load_selected_config` | Selects one reader entry from the consolidated YAML. |
| `load_layout` | Flattens all sensors/fields in YAML order into the serial-column layout; returns the saved channels and the total values per line (skipped and disabled-sensor columns counted, not saved). |
| `load_channels` | Returns only the saved channels from `load_layout`. |
| `resolve_delimiter`, `split_fields`, `effective_delimiter` | Turn `delimiter` (`comma`, `tab`, `semicolon`, `space`, `auto`, or one symbol) into a splitter; the command line `--delimiter` overrides the YAML value. |
| `parse_csv_line` | Splits by delimiter, handles optional leading column, validates the total count, picks the saved columns, and checks finite numbers and strict integers. Skipped columns are not parsed. |
| `configured_sample_line` | Retrieves only the reader’s self-test sample; live acquisition never calls it for input. |
| `validate_basename` | Keeps generated file paths inside the intended data directories. |
| `utc_stamp` | Creates UTC filename timestamps. |
| `CsvSink` | Opens a timestamped CSV, writes header/rows, flushes each row, and closes safely (`file_slots: false`). |
| `SlotCsvSink`, `repair_last_line`, `lock_exclusive` | The CSV of one slot: appended only when the header is identical (else `_2`, `_3`, …), an incomplete last line cut off first, and an exclusive lock against a second writer. |
| `RootSink` | Defines a TTree schema, buffers typed NumPy arrays, extends the tree by batches, flushes, and closes. |
| `InfluxSink` | Owns the bounded queue, Influx client, writer thread, point creation (only `plot: true` channels), error reporting, drain, and close. |
| `looks_like_status_message` | Distinguishes normal device text/status output from a numeric record. |
| `validate_environment` | Requires Influx URL/org/bucket/token before live acquisition starts. |
| `parse_outputs` | Turns `csv`, `root`, or `csv,root` CLI text into a validated set. |
| `resolve_rotation` | CSV and ROOT periods from `--csv-rotate`/`--root-rotate` (`12h`, `1d`, `1w`, `month`), else the older `--csv-rotate-hours`/`--root-rotate-hours`/`--rotate-hours`, else `1d`. |
| `Outputs` | Opens the selected CSV/ROOT files plus InfluxDB and for power meters writes `<file>_metadata.csv` and adds `reconnected_utc` lines. With file slots it switches files by each row's time stamp (never backwards), writes ROOT pieces into `data/root/<day>/`, and runs the merge of ended slots in a background thread that `close()` stops within about 3 s. Without, it rotates by elapsed time. |
| `run_reader` | Serial reconnect/read/parse/timestamp/write/status loop; hands readers with a `pm1xx:` block to `run_power_meter_reader`. |
| `run_power_meter_reader` | Connects to the meter, opens the outputs with its metadata, polls the fields at `sample_rate_hz`, and reconnects after USB errors. |
| `pm1xx.py` | Meter discovery and selection (`auto`, serial, VISA resource), wavelength/bandwidth setup with read-back, `MEAS:POW?`/`MEAS:TEMP?`, and `SimulatedResourceManager` for tests. |
| `self_test` | Parses the configured sample (or, for a power meter, reads a simulated PM103) and creates temporary selected-format files without serial/Influx access. |
| `build_parser` | Declares every reader command-line argument and default (including `--simulate-meter`, `--project-root`, `--log-dir`, `--log-days`, `--log-max-mb`). |
| `apply_timezone`, `set_display_timezone`, `local_time`, `file_stamp` | The reader's `timezone`: local times for file names, the optional `timestamp_local`, metadata, logs, and guard events. |
| `set_csv_times`, `csv_header`, `csv_time_cells`, `timestamp_ns` | The CSV time columns from `csv_times` (default only `timestamp_ns`), and exact integer nanoseconds for CSV and ROOT. |
| `DailyLog`, `TeeStream`, `start_log_files`, `stop_log_files` | The per-reader daily log file in `data/logs`: rotation by UTC date, deletion after `log_days`, daily `log_max_mb` cap, and console streams restored on exit. |
| `main` | Installs signal handlers, chooses self-test/live mode, starts the log file for live mode, reports fatal errors (also into the log file), and returns exit status. |

### `slots.py`: file slots and the ROOT merge

`slots.py` is imported by the reader (copied into the image by the Dockerfile,
`--hidden-import slots` in the packaged Mac/Windows reader).

| Name | Role |
|---|---|
| `Period`, `parse_period`, `rotation_setting` | A rotation: whole hours, days, or weeks, or `month` (old numbers are hours, `0` = month). `rotation_setting` reads `csv_rotate`/`root_rotate` or the older `_hours` keys, the reader's own value before `defaults:`, and refuses both forms at one level. `Period.key` is equal for `96h` and `4d`. |
| `slot_for(moment, period, tz)` | The `Slot` of a time stamp, on the local wall clock. Hours/days: `the 1st 00:00 + k × length`, the last slot cut at the next 1st. Weeks: `Monday 2001-01-01 + k × weeks`, not cut at month ends, label `YYYY-Www` (ISO week of the start). Month: the calendar month. Start and end are converted to UTC with the time zone, so daylight-saving days are 23 or 25 hours long. |
| `preview` | The line `validate` prints per output: the slots of the current month (or the next weeks). |
| `piece_path`, `parse_piece`, `find_pieces` | ROOT piece names: `data/root/<day>/<basename>_slot<label>+<span>_<stamp>.root`. The span (`96h`, `month`) is stored so a piece is merged by the length it was written with. |
| `closed_slots` | Pieces whose slot has ended (by the writer's clock), without the open piece. |
| `merge_slot` | Leftover pieces already listed in a merged file are removed (stop after the rename); readable pieces are grouped by branch signature; each group is copied in chunks of `MERGE_STEP_ENTRIES` into `<target>.root.merging` (the stop event is checked at every chunk), read back (entries, branch names, time order), renamed with `os.replace`, and only then are its pieces and empty day folders deleted. Unreadable pieces are kept. |
| `remove_stale_temporaries` | At start: deletes this reader's own `*.root.merging` files left by a stop or power cut. |

### `actions.py`: guards and actions

`actions.py` is imported by both the reader and the manager (like `pm1xx.py`).
The user-facing description is in the README section "Guards"; this is how it
is built.

**Configuration.** `parse_actions()` reads the top-level `actions:` section into
one object per action, by `type:` (`ACTION_TYPES`):

| Class | `run()` | `state()` | `selftest()` (never switches or sends) |
|---|---|---|---|
| `NetBooter` | GET `http://<host>/cmd.cgi?$A3 <outlet> 0` with HTTP Basic auth; `$AF` in the answer is a failure; then `$A5` confirms the outlet is off | `$A5`: the first all-0/1 token, rightmost bit = outlet 1 | `$A5`: login works and the outlet exists |
| `HttpAction` | GET/POST/PUT the URL; HTTP 2xx is success | — | TCP connect to the host |
| `CommandAction` | `subprocess.run(run, cwd=project root, timeout)`; exit 0 is success | — | the program (and any `scripts/...` path) exists |
| `NotifyAction` | nothing (`switches = False`) | — | TCP connect to the webhook host |

Each action may carry a `Notifier` (`notify:` block; for `NotifyAction` its own
settings): `message` (event `trip`), `message_on_again`, `message_normal`.
Messages are templates; `fill()` replaces only the known `{placeholders}`, so
JSON braces in a `body:` survive, and values are JSON-escaped when the body is
JSON (`is_json_template()`) or URL-quoted when they go into a GET URL. Without
`body:`, a message is POSTed as `{"text": "<message>"}`.

`parse_guards()` reads a sensor's `guards:` list into `GuardSpec`s and checks
them against the sensor's fields and the actions: one of `above`/`below`,
`clear_below`/`clear_above` on the correct side, `for_seconds` 0–86400, known and
unique action names, `skip: true` fields rejected, and `message_on_again` only
with an action that can read state. `reader_guards()` collects the guards of a
reader's enabled sensors; `needed_secrets()` lists the `.env` names their
actions use.

**Secrets.** `Secrets` reads `<project>/.env` directly (literal `NAME=value`,
optional surrounding single quotes) and falls back to the environment. Readers
do not get these values through Docker Compose, whose `.env` interpolation would
change a `$` in a password. `load_specs()` fails when a name used by a guard of
an enabled reader is missing, naming the `./dashboard.sh secret` command.

**Runtime.** `reader.start_guards()` maps each guard to the index of its field in
the saved values (and, for a power-meter field shown in mW/µW, the factor from
W), then starts a `GuardRunner`:

- `update(values)` runs on the reader thread after each written sample. Per
  guard it tracks `past_since` (first reading of the current run past the limit)
  and `normal_since`; non-finite values are ignored. Armed and past for
  `for_seconds` -> state tripped, job `trip`. Tripped and normal for
  `for_seconds` -> armed, job `normal`. Tripped, past for `for_seconds`, and the
  last device read said "on" -> job `trip` again (not before
  `FAILED_RETRY_SECONDS` after a failed switch).
- A worker thread runs the jobs: switching actions first (3 attempts,
  `RETRY_DELAY_SECONDS` apart), then the messages with `{result}`. After a
  trip it reads the device state, and while tripped every `STATUS_SECONDS`
  (10 s); an off -> on change sends `message_on_again`. `dry_run` replaces the
  switching with "WOULD switch ..." and skips the state reads.
- Each event goes to `on_event`: a `[GUARD]` log line, a row of
  `data/csv/<basename>_guard_events.csv`, and an InfluxDB point
  (`guard_events`, tags `setup`/`guard`/`event`, fields `text`/`value`), which
  the generated dashboards show as "Guard events" annotations.
- `close()` (on stop) lets running jobs finish for up to 5 s.
- `write_status()` keeps `data/logs/<reader>_guards.json` current: at start,
  after every job, and every `STATUS_FILE_SECONDS` (10 s, for the latest value),
  written to a temporary file and renamed so readers of the file never see half
  of it. On stop it is written once more with `"stopped": true`. Per guard it
  holds the limit, unit, actions, `dry_run`, `state` (armed/tripped), `since`,
  the last value, the last device state read, and the last event with its time.
  `reader_manager.py --guards` (`./dashboard.sh guards`) combines these files
  with a live, read-only `state()` of each action that can report one.

**Deployment.** Readers with guards get `--project-root`: the project folder on
macOS/Windows, `/app` in Docker, where the overlay mounts `../.env:/app/.env:ro`
and, for `command` actions, `../scripts:/app/scripts:ro`. Readers without
guards are unchanged. `run_self_tests()` ends with `test_actions()`.

---

## 25. PowerShell launcher and host-reader process control

`dashboard.ps1` offers the same command names as Bash:

```powershell
.\dashboard.ps1 start
.\dashboard.ps1 status
.\dashboard.ps1 resetscripts
```

At its top, a `param` block uses `ValidateSet`. This lets PowerShell reject misspelled commands before it alters anything. The script resolves its own directory with `Split-Path`/`Resolve-Path`, the PowerShell equivalent of the Bash path setup.

It creates random credentials with .NET’s cryptographically secure random-number generator, imports `.env` into the **current process environment**, starts Compose, waits for `http://localhost:8086/health`, and then starts the manager using `Start-Process`.

The significant PowerShell pattern is:

```powershell
$Process = Start-Process `
  -FilePath $VenvPython `
  -ArgumentList $Arguments `
  -WorkingDirectory $ProjectDir `
  -RedirectStandardOutput $LogFile `
  -RedirectStandardError "$LogFile.error" `
  -PassThru
$Process.Id | Set-Content $PidFile
```

- The backtick continues one PowerShell command across lines.
- `-ArgumentList` passes controlled arguments without constructing a command shell string.
- `-WorkingDirectory` ensures relative project paths work.
- `-RedirectStandardOutput` and `-RedirectStandardError` keep a persistent log.
- `-PassThru` returns the started process, whose numeric identifier is saved to `app/runtime/reader.pid`.

Later `stop` reads that PID and asks Windows to stop the manager. The manager then stops its child readers. On macOS, Bash uses the same architecture through `nohup ... &`, `$!` (the background PID), and a PID file.

On Windows a packaged `app/reader/bin/reader.exe` may be used when supplied; otherwise the launcher creates `app/runtime/venv` and installs Python requirements. The EXE is platform-specific, so build it on Windows. macOS packaging likewise must happen on macOS.

### Complete `dashboard.ps1` function map

| PowerShell function | Purpose |
|---|---|
| `New-RandomHex` | Uses .NET cryptographic randomness to create credentials without OpenSSL. |
| `Test-InfluxVolume` | Detects an existing database volume, preventing accidental generation of credentials that cannot authenticate with it. |
| `Initialize-Environment` | Creates `.env` once with pinned images, random credentials, bucket, org, token, and `30d` retention. |
| `Import-DotEnv` | Parses validated `NAME=value` lines into the current process environment; it does not execute `.env` as PowerShell code. |
| `Test-Docker` | Verifies Docker Desktop daemon and Compose v2 are usable. |
| `Invoke-Compose` | Central wrapper that always supplies the same `.env` and `app/compose.yaml`. |
| `Install-HostReader` | Chooses packaged executables or creates `app/runtime/venv` and installs dependencies. |
| `Get-ManagerInvocation` | Returns executable plus controlled manager arguments. |
| `Configure-Readers` | Enumerates COM ports and invokes interactive YAML configuration. |
| `Test-ReaderConfiguration` | Runs manager validation, optionally checking actual ports. |
| `Get-ManagerProcess` | Resolves the saved PID to a currently running Windows process. |
| `Wait-Influx` | Polls InfluxDB health and prints service logs if readiness times out. |
| `Start-Manager` | Starts the host manager detached, redirects stdout/stderr, records PID, and verifies startup. |
| `Stop-Manager` | Creates the graceful stop file, waits, then force-stops only if necessary and removes stale state. |
| `Start-All`, `Start-Services`, `Stop-All` | Implement full stack, database-only, and clean stop workflows. |
| `Set-BucketRetention` | Applies the current `.env` retention to an existing default bucket through Influx CLI. |
| `Restart-Readers` | Regenerates the dashboards and restarts only host acquisition processes. |
| `Update-Dashboard` | Runs the manager with `--write-dashboards grafana\dashboards`; on failure it only warns and keeps the previous dashboards. |
| `Show-Status`, `Show-Logs`, `Show-Credentials` | Read-only operational inspection; `Show-Credentials` ends with `Show-ActionSecrets`. |
| `Show-Guards` | `guards`: runs the manager's `--guards` mode on the host. |
| `Get-ActionSecretNames`, `Show-ActionSecrets` | List the `.env` names guard actions use and whether each is set. |
| `Set-Secret`, `ConvertFrom-SecureText` | `secret NAME`: read the value twice with `Read-Host -AsSecureString`, apply the same quoting rules as the Bash launcher, and rewrite `.env` as UTF-8 without BOM. |
| `Invoke-SelfTest` | Runs all enabled reader self-tests and the guard-action checks. |
| `Clear-Database` | Implements exact-confirmation `wipedatabase`, retaining `.env`, YAML and local files. |
| `Invoke-FreshInstall` | Implements broad clean deployment state while preserving `data/`. |
| `Show-Help` and final `switch` | Describe and dispatch the validated command parameter. |

---

## 26. Extension recipes: change configuration first

### A. Add a second physical serial device

Add another reader at the same indentation as `rtd`:

```yaml
  scale:
    enabled: true
    port: /dev/ttyACM1
    baudrate: 9600
    output_basename: scale_data
    setup: scale_setup
    outputs: [csv]
    sensors:
      Scale1:
        enabled: true
        channels: 2
        fields:
          - {name: mass_g, unit: g}
          - {name: stable, type: int, unit: flag}
```

Then run:

```bash
./dashboard.sh validate
./dashboard.sh resetscripts
```

Linux/Raspberry Pi generates a `lab-reader-scale` container. macOS/Windows add a second child reader under the one manager. Nothing needs to be added to `app/compose.yaml` manually.

### B. Add another logical sensor to the current line

If the firmware sends RTD’s eight values followed by two scale values on the *same* port, add this after `RTD1` under the existing `rtd.sensors` mapping:

```yaml
      Scale1:
        enabled: true
        channels: 2
        fields:
          - {name: mass_g, unit: g}
          - {name: stable, type: int, unit: flag}
```

Firmware must now send ten values in exactly this order. Update the example too:

```yaml
sample_line: "8281,0.2527,109.2492,33.939,33.958,20.673,20.692,0,152.4,1"
```

Run `validate` before `resetscripts`. This creates no extra container because there remains one physical port.

### B2. Hide or ignore values the device already sends

If the firmware sends values you do not want in Grafana, or do not want at all,
keep every field in order and mark them instead of deleting, moving, or renaming
fields:

```yaml
        channels: 10
        fields:
          # ... the eight RTD fields ...
          - {name: debug_v, unit: V, plot: false}   # CSV/ROOT only
          - {name: spare, skip: true}               # ignored completely
```

The line must still contain all ten values, and `sample_line` must show all ten.
Keeping names unchanged keeps the same InfluxDB series, so Grafana shows no
duplicate or leftover channels. If the device separates values with tabs, set
`delimiter: tab` on the reader and write tabs in `sample_line` as `\t`.

### C. Add a custom non-reader container

Edit `app/compose.yaml` only for a service independent of serial-reader generation,
such as an MQTT broker, Node-RED, API, report worker, reverse proxy, or another
database. Before adding one, answer:

1. Which tested image tag will run it? Avoid `latest` for a deployment you need
   to reproduce.
2. Does it need persistent state? Use a named volume or a carefully chosen bind
   mount.
3. Must a browser/LAN reach it? If not, publish no host port. If local-only,
   bind `127.0.0.1` as this project does.
4. Does it need InfluxDB? Inside Compose use `http://influxdb:8086`, never
   `localhost:8086`.
5. Does it need a secret? Put the real value in ignored `.env` and its public
   placeholder/name in `examples/env.example`.
6. Does it depend on readiness? Add a healthcheck and
   `depends_on: condition: service_healthy` only for a real dependency.
7. Which command/log/volume backup will diagnose and preserve it?

Generic example (not a service included in this project):

```yaml
  report-worker:
    image: example/report-worker:1.4.2
    restart: unless-stopped
    environment:
      INFLUX_URL: http://influxdb:8086
      INFLUX_TOKEN: ${REPORT_WORKER_TOKEN}
    volumes:
      - reports-data:/var/lib/report-worker
    depends_on:
      influxdb:
        condition: service_healthy

volumes:
  reports-data:
```

Add `REPORT_WORKER_TOKEN` to `.env` and `examples/env.example`, then validate and
start only that service while developing it:

```bash
docker compose --env-file .env -f app/compose.yaml config
docker compose --env-file .env -f app/compose.yaml up -d report-worker
docker compose --env-file .env -f app/compose.yaml logs -f report-worker
```

Do not put a manually written reader service in `app/compose.yaml`; generated reader services belong in the overlay so they remain synchronized with `readers.yaml`.

### D. Add a new output format or protocol

CSV, ROOT, and Influx are implemented as output sinks in `reader.py`. A real new format such as Parquet should follow the same shape: create a sink that opens, writes accepted rows, flushes, and closes; then extend validation and the allowed `outputs` list. A non-flat protocol (binary, JSON, TCP) is a larger change: keep the manager/configuration contract, but replace or extend the “read bytes -> parse numeric line” section. Do not introduce generic `drivers/` or `parsers/` folders until a second protocol actually exists.

### E. Add a new guard action type

A device that has a URL already works with `type: http`, and anything scriptable
with `type: command`. For a device that deserves its own type (its own protocol,
or the ability to report its state), add a subclass of `Action` in
`actions.py` with `type_name`, `keys` (its settings), `__init__` (check them),
`run()`, `selftest()`, and, if it can read its device, `reads_state = True` and
`state()` returning "on"/"off"/None. Register it in `ACTION_TYPES`, add a test
with a simulated device in `app/tests/test_actions.py`, and a row to the README
table. Guards, secrets, dry runs, messages, events, and the launcher need no
change. A new Python dependency goes in `app/reader/requirements.txt`.

---

## 27. Support files, data folders, and test tools

| Path | Why it exists | Normally edited? |
|---|---|---|
| `config/readers.yaml` | Live acquisition configuration | Yes |
| `examples/readers.starter.yaml` | Default setup and fresh-install template | Usually no |
| `app/runtime/generated.linux.yaml` | Generated Compose reader overlay | Never manually |
| `data/csv/` | CSV acquisition files | Data only |
| `data/root/` | ROOT acquisition files | Data only |
| `app/runtime/logs/` | Manager/readers console logs on host systems (emptied at each `start`) | Inspect only |
| `scripts/` | Your programs for guard actions of `type: command`; mounted read-only into reader containers that use them | Yes, your own scripts |
| `data/csv/<basename>_guard_events.csv` | One row per guard event (trip, on again, normal, error) | Data only |
| `data/logs/<reader>_<date>.log` | Everything each reader printed that day, with UTC times; kept `log_days` days | Read; delete freely |
| `data/logs/<reader>_guards.json` | Current state of that reader's guards, for `./dashboard.sh guards` | Never; rewritten by the reader |
| `app/grafana/provisioning/` | Datasource and dashboard-provider definitions | Rarely |
| `app/grafana/dashboards/` | Dashboard JSON generated from `readers.yaml` (generated files are ignored by git) | Do not edit; use Grafana **Save as** or add another JSON file |
| `app/reader/Dockerfile` | Repeatable Linux/RPi reader image | Only dependency/runtime changes |
| `app/tests/` | Automated checks of reader/config/lifecycle behavior | Run, do not modify for normal deployment |
| `app/tools/` | Packaging and external-drive scripts | Only for those optional tasks |
| `app/runtime/` | Everything the launcher creates (venv, logs, PID/stop files, generated overlay) | Never; ignored by git |
| `examples/` | Ready-to-copy `readers.yaml` setups and `env.example` | Copy from; never loaded |
| `docs/IMPLEMENTATION_GUIDE.md` | The one authoritative install/architecture/operations/source guide | Read/update with project changes |
| `docs/VALIDATION.md` | Test commands, results, and target acceptance work | Update after verification |

`data/` is deliberately independent from Docker named volumes. The external-drive scripts safely replace `data` with a symbolic link to an external disk, while Docker continues mounting the project `data/` folder (`../data` from `app/`) into each reader. `remove_external_data.sh` uses `unlink` to remove only the link and then restores the original SD-card folder; it never deletes the external drive’s files.

---

## 28. Grafana panels and the time-series query model

The reader stores one Influx point per channel. A point has tags such as `setup`, `sensor`, `channel`, and `unit`, plus the numeric field `value`. Grafana uses Flux to select the desired series.

Each generated graph uses a query of this form (section 11 shows how it is built
from `readers.yaml`):

```flux
from(bucket: v.defaultBucket)
  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "arduino_data" and r._field == "value"
      and r.setup == "rtd_setup"
      and r.sensor == "RTD1" and (r.channel == "raw" or r.channel == "ratio"))
  |> aggregateWindow(every: v.windowPeriod, fn: last, createEmpty: false)
  |> yield(name: "series")
```

`v.defaultBucket` comes from the provisioned datasource; it avoids hard-coding `sensors` in every panel. `v.timeRangeStart`/`v.timeRangeStop` are the dashboard time picker. The measurement, setup, sensor, and channel names are written into the query by the generator, so each graph shows exactly the channels currently in `readers.yaml`. `_field == "value"` selects the numeric field used by all reader channels. Only tag comparisons (`==`, `and`, `or`) are used, so the filter runs in InfluxDB's storage engine. The latest-values panel next to each graph runs no query: it reuses the graph's result through the `-- Dashboard --` datasource.

`aggregateWindow(every: v.windowPeriod, fn: last, createEmpty: false)` adapts the display resolution to the visible time range. It returns the last acquired value in each display window, preserves trends without asking Grafana to draw every high-rate raw point, and does not create artificial empty records. `yield(name: "series")` explicitly returns the final table to Grafana.

There is deliberately **no `group(...)` step** in this panel query. In this dashboard, grouping changed the result-table grouping in a way that caused Grafana to display incomplete/incorrect time series. The identifying tags already travel with each record, so removing that extra grouping lets Grafana keep the channel series separate correctly.

Do not leave a debugging `sort(desc: true) |> limit(n: 20)` in a normal graph panel: it intentionally returns only the newest twenty points and reverses their order. It is useful in **Explore** only to confirm records exist.

---

## 29. A reliable deployment sequence

When using this repository as the basis of another deployment, follow this order rather than editing many files at once:

1. Copy/clone the project and install Docker using Part I of this guide.
2. Edit only `config/readers.yaml`: port, baud rate, delimiter, sensors, fields (with `plot`/`skip` where needed), outputs, rotations, and `sample_line`.
3. Run `init` so `.env` is created once; secure a copy of it.
4. Run `configure` only if you prefer its guided prompts; otherwise direct YAML editing is enough.
5. Run `validate` and fix every reported mismatch before connecting live acquisition.
6. Run `startservices`; log into Grafana/InfluxDB with `credentials` if you want to inspect them before acquisition.
7. Run `start`, then use `logs` and confirm the valid-line counter rises.
8. Confirm a CSV/ROOT file appears according to `outputs`, inspect InfluxDB Data Explorer, and then configure/save Grafana panels.
9. Use `restartall` for normal recovery or a port change; use `wipedatabase` only when deletion of database/dashboard state is intended.

This staged flow makes faults understandable: configuration failures appear in `validate`, Docker/service failures appear in `startservices`, and serial-device failures appear after readers start.

---

## 30. Decisions that are intentionally conservative

- Images are pinned in `.env` instead of `latest`, so a future upstream release does not silently change your dashboard stack.
- Credentials live in a local ignored `.env`, not in Compose/YAML tracked with the project. This reduces accidental sharing and lets each deployment get unique secrets.
- The project uses one configuration file rather than one file per sensor. It is easy to see all active ports and field order at once.
- Docker owns Linux/RPi reader life cycles; host launchers own macOS/Windows readers because direct serial device passthrough differs.
- Local CSV/ROOT files remain usable even if InfluxDB/Grafana is unavailable.
- Reader services are generated rather than copied manually. This avoids the common error where a changed port/YAML entry no longer matches a stale Compose service.

These choices are not the only possible design. They were chosen to make the current flat serial CSV use case deployable, inspectable, and expandable without rebuilding the project from zero.

---

## 31. How the dashboard stays running without `tmux`

The short answer is: **the Docker daemon runs containers in the background**, not the terminal that launched `dashboard.sh`.

On Linux/Raspberry Pi, `start` ultimately runs Compose with:

```bash
docker compose ... up -d --remove-orphans
```

`up` creates any missing network, named volumes, and containers. `-d` means *detached*: Compose sends the request to the Docker daemon, then returns control to your shell. The Docker daemon is a background system service (`dockerd`); it continues running after the terminal closes. The containers have:

```yaml
restart: unless-stopped
```

Therefore Docker restarts them after an unexpected process exit or after the computer reboots, unless you deliberately used `dashboard.sh stop`. This is the current lifecycle owner for Linux/Raspberry Pi readers, InfluxDB, and Grafana.

The complete Linux/Raspberry Pi start sequence is:

```text
you run dashboard.sh start
  -> Bash resolves the project directory
  -> checks Docker and reads/creates .env
  -> builds the local reader image when needed
  -> reader_manager validates readers.yaml
  -> reader_manager writes generated.linux.yaml
  -> dashboard checks every configured /dev/tty... path and permission
  -> Docker Compose creates/starts InfluxDB + Grafana + reader containers in detached mode
  -> dashboard.sh exits; Docker continues running the containers
```

On macOS and Windows, Docker Desktop still runs InfluxDB and Grafana in detached containers, but the host owns serial ports. The launcher starts `reader_manager.py` as a detached host process (`nohup ... &` on macOS; `Start-Process` on Windows), records its PID in `app/runtime/reader.pid`, and writes its terminal output to `app/runtime/logs/reader-manager.log`. The manager launches/supervises one child reader per enabled physical port.

This is why `dashboard.sh logs` works after the original command exits: it attaches to existing container log streams using `docker compose logs -f`; it does not need the original terminal to remain open.

---

## 32. Complete `dashboard.sh` function map

The Bash launcher is a small command-line program. Its final `case` statement maps the word you type to one function. No function is hidden; the following table covers each one.

| Function | What it does | Why it exists |
|---|---|---|
| `die` | Prints `ERROR:` to standard error and exits non-zero | Stops unsafe continuation after a missing port/configuration failure |
| `have` | Tests whether a command exists in `PATH` | Lets the script check `docker`, `openssl`, `python3`, or `curl` before use |
| `random_hex` | Uses `openssl rand`, otherwise `/dev/urandom`, to make random values | Generates credentials without a shared default password |
| `volume_exists` | Asks Docker whether the InfluxDB named volume exists | Detects a dangerous missing `.env` with an existing database |
| `init_env` | Creates `.env` only once, sets permissions `600` | Creates first-run credentials while preventing accidental reuse/overwrite |
| `load_env` | Parses every valid `NAME=value` line, exports variables, validates images/retention | Makes the same configuration available to Bash and Compose without executing `.env` as shell code |
| `require_docker` | Verifies Docker CLI, daemon, and Compose v2 | Gives a direct error instead of a later obscure Compose failure |
| `compose_base` | Calls Compose with `.env` and `app/compose.yaml` | Defines InfluxDB/Grafana operations once |
| `compose_linux` | Calls base Compose plus `generated.linux.yaml` | Adds one generated serial-reader service per enabled reader |
| `build_reader_image` | Runs `docker build --tag lab-dashboard-reader:local app/reader/` | Packages Python and dependencies reproducibly for Linux/RPi readers |
| `host_ports` | Lists likely serial device names on Linux/RPi/macOS | Supplies choices to interactive configuration |
| `prepare_host_python` | Creates `app/runtime/venv` and installs reader requirements when no packaged binary exists | Keeps macOS host Python dependencies isolated from system Python |
| `manager_command` | Selects packaged manager executable or `app/runtime/venv` Python manager | Gives both host approaches one common interface |
| `configure_readers` | Calls the manager’s interactive YAML editor, passing discovered ports | Lets you select port, baud, enabled state, CSV/ROOT without editing syntax manually |
| `generate_linux_compose` | Calls manager `--print-compose`, writes generated overlay, checks enabled device paths/permissions | Keeps Docker reader services exactly synchronized with `readers.yaml` |
| `wait_influx` | Polls `http://localhost:8086/health` for up to 90 seconds | Avoids starting host readers before the database is ready |
| `manager_running` | Tests the saved PID with `kill -0` | Checks whether the host manager still exists without sending it a signal |
| `start_host_manager` | Starts macOS manager through `nohup`, captures log/PID, checks it survived one second | Runs host serial readers after Docker database services are ready |
| `stop_host_manager` | Sends normal `TERM`, waits, then uses `KILL` only if necessary; removes PID file | Gives readers a chance to flush CSV/ROOT before forced termination |
| `update_dashboard` | Runs the manager with `--write-dashboards` (in the reader image on Linux, on the host on macOS); on failure it only warns | Keeps the Grafana dashboards synchronized with `readers.yaml` |
| `start_all` | Regenerates the dashboards. Linux: generate overlay + detached Compose. macOS: detached base Compose + host manager | Implements the normal `start` command |
| `stop_all` | Stops host manager if applicable, then `compose down --remove-orphans` | Stops processes/containers but preserves named volumes and `data/` |
| `start_services` | Regenerates the dashboards; starts only `influxdb` and `grafana` | Lets you inspect database/dashboard before connecting hardware |
| `apply_retention` | Uses `docker exec` and Influx CLI to update existing default bucket retention | `.env` init variables affect only first creation; this updates an already-created bucket |
| `validate_readers` | Runs manager validation without opening a port or writing data | Catches YAML/field/sample-line errors safely |
| `reset_readers` | Regenerates the dashboards. Linux: recreates only generated reader services. macOS: restarts host manager | Applies reader code/YAML changes without resetting InfluxDB/Grafana |
| `status` | Displays Compose status plus host-manager PID when applicable | Shows which components are actually running |
| `reader_logs` | Follows only generated reader container logs or host manager log | Focused diagnosis for acquisition problems |
| `all_logs` | Follows all Compose logs | Diagnoses database, Grafana, and readers together |
| `credentials` | Displays local URLs/credentials and token file location, then `action_secrets_status` | Avoids hunting through `.env` |
| `action_secret_names`, `action_secrets_status` | Collect the names given by `password_env:`/`url_env:` in `readers.yaml` (comment lines ignored) and report each as set or NOT SET | Shows what guards still need without printing any value |
| `show_guards` | `guards`: runs the manager's `--guards` mode (in the reader image on Linux, with the project mounted read-only) | Answers "is the outlet on, is the guard tripped?" without switching anything |
| `set_secret` | `secret NAME`: checks the name (not a launcher-managed one), reads the value twice without echo (or once from a pipe), single-quotes values with spaces or `$ " # \ `` and refuses one that mixes them with `'`, rewrites `.env` with mode 600 | Keeps passwords out of `readers.yaml`, the shell history, and Compose interpolation |
| `self_test` | Uses `sample_line` to test configuration and selected CSV/ROOT writers, then checks the guard actions (`test_actions`) | Verifies output and action logins before opening real hardware; nothing is switched or sent |
| `wipe_database` | Requires `WIPE DATABASE`, stops/removes only Docker volumes | Intentional database/dashboard wipe; `.env`, YAML, and local files remain |
| `fresh_install` | Requires `FRESH INSTALL`, removes project runtime state and restores `readers.yaml` template while keeping `data/` | Safe preparation of a reused machine for a new setup |
| `help_text` | Prints command usage | Documents the exact supported CLI |

The command dispatch is this syntax:

```bash
case "${1:-help}" in
  start) start_all ;;
  stop) stop_all ;;
  *) help_text ;;
esac
```

`${1:-help}` means “first argument, or `help` if none was supplied.” `;;` ends one branch. Thus `./dashboard.sh start` calls `start_all`; `./dashboard.sh` prints help.

### Important shell syntax used in the launcher

```bash
[[ -s "$ENV_FILE" ]]          # true when file exists and has non-zero size
"${array[@]}"                 # passes each array element as one safe argument
while IFS= read -r line; do    # reads a full line without trimming backslashes
command >file 2>&1 &           # redirect output/error, run in background
echo $! > app/runtime/reader.pid    # save the PID of that background command
```

The script uses arrays for commands such as Docker/manager arguments. This is safer than building one quoted text string because a path with spaces remains one argument and configuration cannot be accidentally interpreted as shell syntax.

---

## 33. Every project configuration/artifact and how it is used

### `.env` and `examples/env.example`

`.env` is generated locally by `init`; `examples/env.example` is only a public/template reference. `.gitignore` excludes the real `.env` because it contains passwords and the InfluxDB token.

```dotenv
INFLUX_IMAGE=influxdb:2.9.1
GRAFANA_IMAGE=grafana/grafana:12.4.0
INFLUX_USERNAME=admin
INFLUX_PASSWORD=<generated>
INFLUX_ORG=lab
INFLUX_BUCKET=sensors
INFLUX_RETENTION=30d
INFLUX_TOKEN=<generated>
GRAFANA_USER=admin
GRAFANA_PASSWORD=<generated>
```

- Image values choose exact tested image tags. Change only after checking an available compatible tag.
- `INFLUX_RETENTION` is used while the bucket is first created. Later edits require `./dashboard.sh retention` because changing text in `.env` cannot alter an already-created bucket by itself.
- `INFLUX_TOKEN` authenticates writers and Grafana’s datasource; it is not something you type into a normal Grafana plot. The provisioned datasource receives it automatically.
- `chmod 600 .env` means only the project owner can read/write it on Unix-like systems.
- Guard actions add their own lines, named by `password_env:`/`url_env:` in
  `readers.yaml` (for example `PDU_PASSWORD`, `NOTIFY_URL`). `./dashboard.sh secret
  NAME` writes them without echoing the value; values containing spaces or
  `$ " # \ `` are stored in single quotes so Docker Compose reads them literally.
  Readers with guards read `.env` themselves (mounted read-only in Docker).

### `app/compose.yaml`

This is not an installation script. It is a declarative request to Docker: “these services, images, environment variables, volumes, network ports, health rules, and dependencies should exist.” Compose compares that request with Docker’s current state and creates/starts what is missing.

The file contains only stable database/dashboard services. Reader services are generated because the number of serial ports depends on `readers.yaml`.

```yaml
name: lab-dashboard             # prefix for named resources
services:                       # named runnable containers
volumes:                        # persistent Docker-managed storage
```

The `influxdb-data`, `influxdb-config`, and `grafana-data` named volumes persist after `stop`; they disappear only with destructive `wipedatabase`/`freshinstall` or an explicit Docker volume removal. This is why deleting only a project directory does not guarantee removal of old measurements.

### `config/readers.yaml` and `examples/readers.starter.yaml`

`readers.yaml` is the one live acquisition configuration file. `readers.starter.yaml` is a known-clean copy used only by `freshinstall` to rebuild a new configuration state.

```yaml
defaults:                       # inherited by every reader unless overridden
  delimiter: comma              # comma, tab, semicolon, space, auto, or one symbol
  baudrate: 115200
  outputs: [csv, root]
  measurement: arduino_data
  root_batch_size: 64
  csv_rotate: 1d
  root_rotate: 1d
  device_reset_seconds: 2
```

`outputs: [csv, root]` is YAML inline-list syntax, equivalent to a two-line list. A reader may override defaults, for example `outputs: [csv]` for the scale or `baudrate: 9600` for a device that differs from 115200.

Each reader uses this shape:

```yaml
  reader_name:
    enabled: true
    port: /dev/ttyACM0
    output_basename: rtd_data
    setup: rtd_setup
    sample_line: "..."
    sensors:
      SensorName:
        enabled: true
        channels: 2
        fields:
          - {name: first_value, type: int, unit: count}
          - {name: second_value, unit: C}
          - {name: third_value, unit: V, plot: false}   # CSV/ROOT only
          - {name: unused, skip: true}                 # in the line, ignored
```

A reader may also set its own `delimiter`. With the extra fields above,
`channels` would be 4 and the line must carry four values.

`output_basename` controls only output file prefixes; it is validated so it cannot escape `data/csv` or `data/root`. `setup`, reader/sensor names, field names, and units become Influx tags/metadata and Grafana labels, so choose stable clear names. Renaming a field or moving it to another sensor creates a new series; the old one stays in InfluxDB until retention removes it. Use `plot: false` or `skip: true` to hide or drop a value instead.

### `app/reader/Dockerfile` and dependency files

The Dockerfile defines the local reader image:

```dockerfile
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir --requirement requirements.txt
COPY reader.py reader_manager.py pm1xx.py actions.py slots.py ./
```

`FROM` chooses a compact Linux Python base. `ENV` disables `.pyc` files and makes log output immediately visible to Docker. `WORKDIR` makes `/app` the default directory. `COPY` copies files into the image; `RUN` happens during image build, not every reading. The final `CMD` only provides a harmless default; Compose/manager supplies the actual reader command.

`app/reader/requirements.txt` is the runtime package contract:

| Package | Purpose |
|---|---|
| `pyserial` | Opens COM or `/dev/tty...` serial ports |
| `influxdb-client` | Writes measurements to InfluxDB 2.x |
| `PyYAML` | Reads `readers.yaml` |
| `numpy` | Numeric arrays/types for ROOT output |
| `tzdata` | Time zone rules for the `timezone:` setting (daylight saving), where the system has none |
| `uproot` | Writes ROOT TTrees without a full ROOT installation |
| `pyvisa`, `pyvisa-py` | Talk to Thorlabs power meters over USB (VISA/USBTMC) |
| `pyusb`, `libusb-package` | USB access for pyvisa-py, with libusb included (nothing to install on the host) |
| `zeroconf`, `psutil` | Same packages as pm1xx_datalogger; pyvisa-py uses them for network-instrument discovery (the reader only searches USB) |
| `matplotlib` | Same packages as pm1xx_datalogger, for its plotting scripts; not used by the reader |

`requirements-build.txt` adds PyInstaller only for building macOS/Windows standalone executables. It is not needed at normal Linux/Raspberry Pi runtime.

### Reader Python files

`reader_manager.py` parses YAML into `ReaderSpec` records, validates them, produces the Linux reader Compose overlay, supports the interactive configurator, runs self tests, and supervises host child reader processes.

`reader.py` is sensor-agnostic. It accepts command-line arguments from the manager, selects one reader configuration, opens its serial port (splitting each flat numeric line with the reader's `delimiter` and keeping the saved columns) or its power meter (through `pm1xx.py`), and sends each sample to the enabled CSV/ROOT sinks and its `plot: true` values to InfluxDB. Power-meter readers also write `<file>_metadata.csv`. Sensor-specific names/order live only in YAML.

`pm1xx.py` finds and selects Thorlabs meters, applies wavelength and bandwidth, reads power and temperature, and provides the simulated meter used by `selftest`.

`actions.py` holds the guards and their actions (netBooter, HTTP, command, message): configuration checks, the guard state machine, and the background worker that switches and sends messages (section 24).

### Grafana provisioning YAML and dashboard JSON

Section 11 is the authoritative, line-by-line explanation of this chain. In
short: datasource YAML creates UID `influxdb-main`; provider YAML points Grafana
at its mounted dashboard directory; JSON files generated from `readers.yaml`
(UID `serial-sensor-overview` plus one per other `dashboard:` name) define
panels, layout and queries; matching datasource UID references
join them. Keep credentials in `.env`, never dashboard JSON.

### Other executable scripts

| Script | Use |
|---|---|
| `dashboard.ps1` | Windows equivalent of dashboard commands. Uses Docker Desktop for Influx/Grafana and host reader manager for COM ports. |
| `app/tools/package_reader_mac.sh` | On macOS, builds PyInstaller `reader-macos` and `reader-manager-macos` into `app/reader/bin/`. |
| `app/tools/package_reader_windows.ps1` | On Windows, builds `.exe` reader/manager binaries into `app/reader/bin/`. |
| `app/tools/use_external_data.sh` | Safely redirects project `data/` to a mounted external drive using a symbolic link, only after readers stop. |
| `app/tools/remove_external_data.sh` | Safely removes that link and restores the saved local data directory; it does not delete external-drive files. |

### Tests and documentation

`app/tests/test_reader.py` tests line parsing (including delimiters and
`plot`/`skip` layouts), types, outputs, ROOT trees, InfluxDB channel selection,
and self-test behavior. `app/tests/test_reader_manager.py` tests YAML validation
(including `delimiter`, `plot`, `skip`, and disabled-sensor columns), generated
services and dashboards, every file in `examples/`, and the `configure` dialogue
with scripted answers. The tests use their own `app/tests/fixtures/readers.yaml`,
never your `config/readers.yaml`. Shell smoke tests cover fresh-install, database-wipe, and
external-drive safety. `docs/VALIDATION.md` records validation evidence; this
implementation guide contains the design/source explanation. Neither document
runs during acquisition.

---

# Part III — Design lineage, limitations, and acceptance

## 34. What was preserved from the original working setup

This implementation was derived after reviewing the working Arduino/Python/
InfluxDB/Grafana notes, the original serial reader, the multi-process
`run_2opc.sh` pattern, and the earlier deployment draft. The reference sources
were not overwritten.

Preserved behavior:

- the launcher owns serial-port selection and process startup;
- every input is one flat numeric line (comma-separated by default; other separators via `delimiter`);
- sensor/channel order is configured rather than transmitted by name;
- status text is printed but not stored as a measurement;
- local files and InfluxDB are written in parallel;
- several physical ports run simultaneously as independent readers;
- readers restart without deleting Grafana/InfluxDB data;
- Docker volumes persist database/dashboard state.

Intentional improvements include one consolidated `readers.yaml`, one generic
reader program, per-port supervision, CSV+ROOT parallel output, generated
first-run credentials, automatic Grafana provisioning, bounded asynchronous
Influx writes, independent file rotations, realistic `sample_line` self-tests,
safe basenames, explicit retention, and guarded destructive operations.

## 35. Known limitations and operational responsibilities

- Failed/queue-full Influx writes are not replayed automatically. CSV/ROOT are
  the durable fallback.
- Rotation limits individual file duration, not total disk use. Operators need
  an archive/deletion policy and should monitor `docker system df`, `du -sh
  data`, and `df -h`.
- Default `30d` retention deletes older InfluxDB points. Choose/apply another
  value deliberately; it does not delete CSV/ROOT.
- Changing `.env` credentials does not migrate an existing InfluxDB volume.
  Preserve the original `.env` with its volume.
- InfluxDB series are identified by `setup`, sensor, and channel names. Renaming
  or moving a field leaves the old series in place until retention removes it;
  prefer `plot: false` / `skip: true` for hiding or dropping values.
- Columns of `skip: true` fields and disabled sensors must still be sent by the
  device; delete a sensor from the YAML if the device no longer sends it.
- Column naming does not recreate unknown sensor-specific calculations from an
  older specialized program. Firmware/reader calculations must be implemented
  explicitly.
- Real USB ownership, cable/drivers, reconnection, and Docker Desktop behavior
  must be accepted on each target machine.
- PyInstaller binaries must be built/tested on their target operating system.
- The stored timestamp is host reception UTC; the current protocol has no
  device timestamp.
- Guards are a software interlock that only switches off: if the computer, its
  network, or the reader stops, nothing trips. Hardware protection stays the
  safety layer. The netBooter `$A5` answer format follows Synaccess
  documentation and must be confirmed with `selftest` on the real device.
- The console logs (`./dashboard.sh logs`) are not an archive: on Linux they
  belong to the reader containers, which `stop`/`restartall`/`resetscripts`
  replace (each container keeps at most 3 × 10 MB), and on macOS/Windows the
  manager log is emptied at each `start`. The lasting record is
  `data/logs/<reader>_<date>.log` (`log_days`, `log_max_mb`), together with the
  guard events, power-meter metadata, and data files. The manager's own lines
  on macOS/Windows (start/restart of readers) are not copied to `data/logs`.
- CSV flushes every valid row for recoverability. Very high-rate/kHz acquisition
  requires target benchmarking and may need deliberate buffering/binary input.

## 36. Target-machine acceptance sequence

1. Verify Docker using `docker run --rm hello-world`.
2. Run `init`; back up `.env` privately.
3. Run `configure`, `validate`, and `selftest`.
4. Run `startservices`; verify both UIs and the provisioned datasource/dashboard.
5. Stop, connect one device, start, and confirm valid counters, local files,
   Influx Data Explorer, and Grafana history.
6. Add remaining devices one at a time, keeping ports/basenames unique.
7. Test `resetscripts`, `stop`, `start`, and `restartall` with nonvaluable data.
8. For guards: store each secret (`secret NAME`), confirm `selftest` reports the
   actions OK, trip each guard once with `dry_run: true` (temporarily lower
   limit), check the log line, the events file, the dashboard marker, and
   `guards` (TRIPPED, then armed), then remove `dry_run` and confirm one real
   switch on a harmless load.
9. Do not test `wipedatabase` against valuable database/dashboard state.

---

# Appendix A — Optional full Docker repository installation

Use this instead of `get-docker.sh` when you need explicit repository setup,
predictable package management, production provisioning, or exact version
selection. Do not combine both methods on a fresh machine. Review Docker’s
“uninstall old versions” procedure first if Docker/containerd packages already
exist; removing packages does not automatically remove `/var/lib/docker` data.

## A.1 Ubuntu repository installation

```bash
sudo apt update
sudo apt install -y ca-certificates curl git openssl unzip
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
```

Create Docker’s deb822 repository definition:

```bash
sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
```

Install the engine, Buildx, and Compose v2 plugin:

```bash
sudo apt update
sudo apt install -y \
  docker-ce docker-ce-cli containerd.io \
  docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo docker run --rm hello-world
sudo usermod -aG docker,dialout "$USER"
```

Log out/in or reboot, then verify without `sudo`:

```bash
docker version
docker compose version
docker run --rm hello-world
groups
```

Follow the current [official Ubuntu repository guide](https://docs.docker.com/engine/install/ubuntu/#install-using-the-apt-repository)
if its supported distributions or commands differ in the future.

## A.2 Raspberry Pi OS 64-bit repository installation

Docker’s current Raspberry Pi OS documentation explicitly directs 64-bit ARM
users to the Debian `arm64` packages. Confirm:

```bash
uname -m
dpkg --print-architecture
```

Expected: `aarch64` and `arm64`. Then configure the Debian repository:

```bash
sudo apt update
sudo apt install -y ca-certificates curl git openssl unzip
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/debian/gpg \
  -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
```

```bash
sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/debian
Suites: $(. /etc/os-release && echo "$VERSION_CODENAME")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
```

```bash
sudo apt update
sudo apt install -y \
  docker-ce docker-ce-cli containerd.io \
  docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo docker run --rm hello-world
sudo usermod -aG docker,dialout "$USER"
sudo reboot
```

After reconnecting, run the same `docker version`, `docker compose version`,
`hello-world`, and `groups` checks. Consult Docker’s current
[Raspberry Pi OS guidance](https://docs.docker.com/engine/install/raspberry-pi-os/)
and [Debian arm64 repository guide](https://docs.docker.com/engine/install/debian/)
before using this on a newer Raspberry Pi OS release.

## A.3 Optional exact Docker version

After configuring the appropriate repository, list available versions:

```bash
apt-cache madison docker-ce
```

Install matching `docker-ce` and `docker-ce-cli` version strings plus
`containerd.io`, Buildx, and Compose according to Docker’s current guide. Test
the complete dashboard on a disposable machine before changing a production
acquisition host.

---

# Appendix B — Official conceptual references

- [Docker Engine installation](https://docs.docker.com/engine/install/)
- [Docker Compose plugin installation](https://docs.docker.com/compose/install/linux/)
- [Grafana provisioning](https://grafana.com/docs/grafana/latest/administration/provisioning/)
- [InfluxDB 2 Docker Compose setup](https://docs.influxdata.com/influxdb/v2/install/use-docker-compose/)

These upstream references define external software behavior. This guide defines
how this repository combines those behaviors.
