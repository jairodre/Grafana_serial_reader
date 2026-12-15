# Serial Sensor Dashboard

This project reads one or more flat numeric serial streams (comma, tab,
semicolon, or space separated) and Thorlabs PM100/PM103/PM400 power meters on
USB, writes them to InfluxDB, displays them in generated Grafana dashboards, and
optionally saves CSV files, ROOT files, or both.

The complete installation, architecture, source-code, Docker, YAML, JSON,
InfluxDB, Grafana, storage, troubleshooting, and extension documentation is in
[the implementation guide](docs/IMPLEMENTATION_GUIDE.md). It is the single
technical source of truth for this project.

## Runtime by platform

| Platform | InfluxDB/Grafana | Readers (serial devices and power meters) |
|---|---|---|
| Linux | Docker | Docker, one container per enabled reader |
| 64-bit Raspberry Pi OS | Docker | Docker, one container per enabled reader |
| macOS | Docker Desktop | Host process per enabled `/dev/cu.*` port or power meter |
| Windows | Docker Desktop | Host process per enabled COM port or power meter |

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

`configure` sets up the reader step by step. Answer `y` to enable it, then
choose the **device type**:

- `serial` (default): choose the port, baud rate, and separator, and paste one
  line exactly as your device sends it. If that line has a different number of
  values than the reader's fields, `configure` offers to create matching generic
  fields (`CH1` … `CHn`) that you can rename later in `config/readers.yaml`.
- `pm` (Thorlabs power meter on USB): give `auto` or the meter's serial number
  (for example `M01286907`), the readings per second, wavelength, and bandwidth,
  and whether to save the sensor-head temperature. `configure` writes the
  `pm1xx:` block and the `power`/`temperature` fields for you.

Then choose the saved file types and rotation. Only answers that differ from
`defaults:` are written into the reader. Answering `n` to the first question
saves the file with the reader disabled and prints what to edit by hand;
nothing is acquired until a reader is enabled.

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
| `.env` | Generated image tags, Influx/Grafana credentials, org, default bucket, token, and retention; plus the passwords and URLs of guard actions, added with `./dashboard.sh secret NAME` |
| `config/readers.yaml` | Reader enablement, port, baud, delimiter, power-meter settings (`pm1xx`), output mode, rotations, sample line, sensors, graph titles, dashboard names, fields, units, `plot`/`skip`, optional numeric types, log-file settings (`log_days`, `log_max_mb`), the time zone of dates (`timezone`), dashboard layouts (`dashboards:`), and guards with their actions (`actions:`, `guards:`) |

Do not edit generated `app/runtime/generated.linux.yaml`; it is recreated from
`config/readers.yaml`.

To start from a ready-made setup, copy one of the files in `examples/` over
`config/readers.yaml` (see `examples/README.md` for what each one shows).
The next section explains every setting with one complete example.

## A complete `readers.yaml`, explained

This one example uses every main setting: two serial devices and a Thorlabs
power meter, a tab separator, several graphs, values hidden from Grafana, an
ignored value, three dashboards (one with its panels arranged by a layout), and
a guard that switches a netBooter outlet off when a current stays too high.
The `[n]` markers point to the explanations below. The same file is in
`examples/complete-example.yaml`.

```yaml
defaults:
  delimiter: comma                 # [2] separator unless a reader sets its own
  baudrate: 115200
  outputs: [csv, root]             # [7] files saved for every reader
  log_days: 30                     # [7] a log file per reader and day in data/logs, kept 30 days
  timezone: America/Denver         # [7] dates in file names and logs in Mountain time
  measurement: arduino_data

dashboards:                        # [9] optional: arrange a dashboard's panels yourself
  Current monitoring:
    layout:
      - [L2 latest, Rack latest]   # [9] row 1: the two latest-values panels
      - [L2, Rack]                 # [9] row 2: the two graphs

actions:                           # [10] what guards can do
  rack_outlet5_off:
    type: netbooter                # [10] Synaccess netBooter NP-05B outlet
    host: 192.168.1.100
    user: admin
    password_env: PDU_PASSWORD     # [10] the .env line with the password (never written here)
    outlet: 5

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
        guards:                    # [10] above 4 A for 5 s: switch outlet 5 off
          - {field: L2 Total, above: 4, for_seconds: 5, do: [rack_outlet5_off], dry_run: true}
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

  laser_power:                     # [1] a third device: a Thorlabs power meter on USB
    enabled: true
    port: auto                     # [8] the only connected meter, or its serial number
    output_basename: laser_power
    setup: laser_setup
    dashboard: Laser               # [6] its own Grafana dashboard
    pm1xx:                         # [8] makes this a power-meter reader
      sample_rate_hz: 10           # [8] readings per second
      wavelength_nm: 1470          # [8] set on the meter when it connects
      bandwidth: high              # [8] high or low
    sensors:
      PM103:
        enabled: true
        title: Optical power
        channels: 2
        fields:
          - {name: power, unit: W}                      # [8] MEAS:POW?
          - {name: temperature, unit: C, plot: false}   # [8] head temperature, files only
```

**What it produces in Grafana**

```text
Dashboards → Serial Sensors
├── Current monitoring                            [6], arranged by its layout [9]
│   ├── row 1:  "Line 2 - latest"  |  "Rack - latest"
│   └── row 2:  graph "Line 2"     |  graph "Rack"
│        "Line 2" = L2/L2 U1, L2/L2 U2, L2/L2 U3, L2T/L2 Total        [4]
│        "Rack"   = Rack/Temp                                          [4][5]
│        red "Guard events" markers when the L2 Total guard trips      [10]
├── Laser                                         [6]
│   └── laser_power (power meter auto)            [1][8]
│        └── graph "Optical power"  PM103/power                            + latest values  [8]
└── Scale                                         [6]
    └── scale (/dev/ttyUSB0)                      [1]
         └── graph "Weight"  Scale/weight                                  + latest values
```

**What it saves to files** `[7]`:

- `data/csv/current_data_<day>.csv` and `data/root/current_data_<day>.root` with
  6 columns (L2 U1 … Vref; `spare` is dropped), one file per day (the default
  rotation `1d`), whatever the number of restarts `[7]`;
- `data/csv/scale_data_<day>.csv` with `raw` and `weight`;
- `data/csv/laser_power_<day>.csv` and `data/root/laser_power_<day>.root` with
  `power` and `temperature`, plus `data/csv/laser_power_<day>_metadata.csv` with
  the meter and its settings `[8]`;
- `data/csv/current_data_guard_events.csv`: one line each time the L2 Total
  guard trips or is back to normal `[10]`;
- `data/logs/currentsensor_<date>.log`, `scale_<date>.log`, and
  `laser_power_<date>.log`: everything each reader printed that day, with a
  time on every line `[7]`.

### [1] Readers: one per device

Each entry under `readers:` is one device: a serial device on its port (`port:`,
`baudrate:`), or a Thorlabs power meter on USB (`pm1xx:`, see [8]). It runs as
its own process or container and appears as its own section in Grafana. A new
device means a new reader.

### [2] Separator: `delimiter`

How values are separated in the line: `comma` (default), `tab`, `semicolon`,
`space`, `auto` (detects tab, comma, or semicolon per line), or one symbol such
as `|`. Set it under `defaults:` for all readers or on one reader. In
`sample_line`, write a tab as `\t` inside double quotes. Power meters do not use it.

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

**Colors: `color`.** By default Grafana colors the lines of a graph in order
(green, yellow, blue, orange, red, ...), and the latest-values panel shows plain
numbers. To give a value a fixed color, add `color` to its field:

```yaml
        fields:
          - {name: CH0, unit: C, color: green}
          - {name: CH2, unit: C, color: yellow}
          - {name: CH4, unit: C, color: "#3274d9"}
```

The line keeps that color in its graph, whatever the order or the other lines,
and its number in the latest-values panel is shown in the same color. Names:
`green`, `yellow`, `blue`, `orange`, `red`, `purple`, each also with `light-`,
`super-light-`, `semi-dark-`, or `dark-` (e.g. `dark-blue`), plus `white`,
`black`, `gray`; or a hex color `#rrggbb` (in quotes in YAML, because of the `#`).
Fields without `color` keep Grafana's automatic colors.

### [5] Hiding and dropping values: `plot` and `skip`

| Setting | Must be in the line | Saved to CSV/ROOT | Shown in Grafana |
|---|---|---|---|
| (none) | yes | yes | yes |
| `plot: false` (`Vref`, `raw`, `temperature`) | yes | yes | no |
| `skip: true` (`spare`) | yes, not checked | no | no |
| sensor `enabled: false` | yes, for each of its fields | no | no |

Use these instead of deleting, renaming, or moving fields: the other values keep
their names, so Grafana shows no duplicate or leftover channels.

### [6] Dashboards: `dashboard`

Readers with the same `dashboard:` name share that dashboard, each as its own
section. Readers without it go to **Serial Sensor Overview**. Dashboards no
reader uses any more are removed. They are rebuilt from this file on `start`,
`startservices`, and `resetscripts`; changes saved in Grafana to a generated
dashboard are replaced then, so use **Save as** for a custom copy. To arrange
the panels yourself, see [Arranging a dashboard](#arranging-a-dashboard-dashboards-and-layout).

### [7] Files: `outputs` and `output_basename`

`outputs: [csv]`, `[root]`, or `[csv, root]` chooses the saved file types (InfluxDB
for Grafana is always written). `output_basename` is the file-name prefix in
`data/csv/` and `data/root/`.

**Rotation: fixed slots of the calendar.** `csv_rotate` and `root_rotate`
(default `1d`) set the slot length, a whole number with a unit. Slots are on the
local clock (`timezone`, else UTC). Every row goes to the slot of its own time
stamp, so stops, restarts, and `resetscripts` do not create extra files:

| Setting | Slots | File names |
|---|---|---|
| `12h`, `36h`, `1d`, `4d`, … | from 00:00 on the 1st, one every period; the last one of the month ends on the next 1st, so each month starts fresh | `L3_2026-12-05.csv` (whole days), `L3_2026-12-02T1200.csv` (hours) |
| `1w`, `2w`, … | from Monday 00:00, running across month ends | `L3_2026-W49.csv` (ISO week of the first Monday) |
| `month` | the calendar month | `L3_2026-12-01.csv` |

For example `4d` gives Dec 1–4, 5–8, …, 25–28, and then Dec 29–31 (3 days);
`36h` starts at 00:00 and 12:00 on alternate days. `./dashboard.sh validate`
shows where the slots of each reader fall this month:

```
OK laser_power: power meter auto, outputs=csv,root
   csv 36h: 21 per month from the 1st 00:00: Tue Dec 1 00:00, Wed Dec 2 12:00, Fri Dec 4 00:00, ..., Thu Dec 31 00:00, last one shorter (24h, ends Fri Jan 1 00:00)
   root 1w: from Monday 00:00: Mon Nov 30 00:00, Mon Dec 7 00:00, Mon Dec 14 00:00, ...
```

Not accepted: fractions or minutes (`1.5h`, `90m`), `0h`, and other units.
`csv_rotate_hours: 24` / `root_rotate_hours: 24` from older files still work and
mean `24h` (`0` = `month`); set either the old or the new form, not both.
Daylight saving is handled: on the days the clocks change a `1d` slot lasts 23 or
25 real hours, and the slots stay at the same times on the clock.

| | CSV | ROOT |
|---|---|---|
| File | `data/csv/<basename>_<slot>.csv`, e.g. `current_data_2026-12-05.csv` | `data/root/<basename>_<slot>.root` |
| A restart in the same slot | appends to the same file (one header) | writes a new piece in `data/root/<day>/` (ROOT files are never appended) |
| When the slot ends | the next row opens the next file | the pieces of the slot are merged into `<basename>_<slot>.root`; the pieces and the empty day folders are deleted only after the merged file was read back and checked |

What protects the data:

- CSV rows are flushed one by one. A last line cut by a crash or power cut is
  removed at the next start (`[FILES] … removed an incomplete last line`).
- An existing CSV file is appended to only when its header is exactly the same;
  after a change of fields the slot continues in `<basename>_<slot>_2.csv`.
- A CSV file is locked while a reader writes it, so a second reader process
  cannot write into the same file.
- A merge writes `<file>.root.merging` first, reads it back (same number of
  entries, same branches), and only then renames it and deletes the pieces. A
  stop during a merge stops it within a few seconds and leaves the pieces; the
  next start removes the half-written temporary file and merges again. Pieces
  with other branches (fields changed during the slot) go to
  `<basename>_<slot>_2.root`; a piece that cannot be read is kept and reported.
- If the computer's clock goes back, rows stay in the current files (one
  warning in the log).

`file_slots: false` (under `defaults:` or on one reader) brings back the older
naming: new `<basename>_<start time>.csv`/`.root` files at every start, rotated
after that much running time (`month` = never).

**Time zone.** By default every date people read is UTC. With
`timezone: America/Denver` (Mountain time; any name such as `America/Chicago`,
`America/New_York`, `Europe/Berlin` works) under `defaults:` or on one reader,
those dates are in that time zone, with daylight saving handled automatically:

| Where | Without `timezone` | With `timezone: America/Denver` |
|---|---|---|
| File names (slots) | `current_data_2026-12-05.csv`: the UTC day | `current_data_2026-12-04.csv`: the Mountain-time day |
| ROOT piece names (and the names with `file_slots: false`) | `…_20261205T035001_123456Z.root` | `…_20261204T205001_123456MST.root` |
| CSV column `timestamp_local` (only with `local` in `csv_times`) | UTC | e.g. `2026-12-04T20:50:01.123-07:00` |
| `data/logs` file dates and line times | UTC, new file at UTC midnight | Mountain time, new file at local midnight |
| Guard events, `./dashboard.sh guards`, messages' `{time}`, power-meter metadata | UTC | Mountain time (`MST`/`MDT`), plus UTC where it was already written |

CSV and ROOT files and InfluxDB all keep the time zone-free `timestamp_ns`, so
data from before and after the change line up. Every local time carries its
offset (`-07:00` in winter, `-06:00` in summer), so the hour that repeats when
clocks go back in November is never ambiguous. Grafana already shows times in
your browser's time zone.

**Time columns in CSV files: `csv_times`.** By default a CSV row has one time,
`timestamp_ns`: the exact UTC time in nanoseconds since 1970, the same number as
in ROOT and InfluxDB, and the smallest column (20 bytes per row). Readable dates
are easy to get back, for example in Python
`pd.to_datetime(df["timestamp_ns"], unit="ns", utc=True).dt.tz_convert("America/Denver")`,
or in Excel `=A2/86400000000000+DATE(1970,1,1)` (UTC). `csv_times` (under
`defaults:` or on one reader) chooses any of the three columns:

| `csv_times` | CSV time columns | Example |
|---|---|---|
| `[ns]` (default) | `timestamp_ns` | `1796442601123456000` |
| `[local]` | `timestamp_local` (local time of `timezone`, with its offset) | `2026-12-04T20:50:01.123456-07:00` |
| `[utc]` | `timestamp_utc` | `2026-12-05T03:50:01.123456+00:00` |
| `[ns, local]`, `[ns, utc, local]`, … | those columns, in the order utc, ns, local | |

Only the CSV changes: the reader still records `timestamp_ns` for every row, and
ROOT files and InfluxDB always keep it. The offset (`-07:00`, `-06:00` in summer)
keeps `timestamp_local` unambiguous, even in the November hour that happens
twice; without `timezone`, `local` is UTC (`+00:00`). A change of `csv_times`
changes the CSV header, so the current slot continues in
`<basename>_<slot>_2.csv`; the next slot is normal again.

Everything a reader prints (start-up details, `[IGNORED]` lines, serial or meter
errors, `[GUARD]` lines) is also kept in `data/logs/<reader>_<YYYY-MM-DD>.log`,
one file per reader and day (in `timezone`, else UTC), with the time on every line:

| Setting | Default | Meaning |
|---|---|---|
| `log_days` | `30` | days of log files to keep; older ones are deleted. `0` = no log files |
| `log_max_mb` | `50` | at most this much per reader and day; after that the file notes the limit and the rest of the day is only in `./dashboard.sh logs` (protects the SD card from a device that floods errors) |

`timezone`, `log_days`, and `log_max_mb` can be set under `defaults:` or per reader.

### [8] Thorlabs power meters: `pm1xx`

A reader with a `pm1xx:` block reads a Thorlabs PM100, PM103, or PM400-family
power meter over USB, using the same commands as
[pm1xx_datalogger](https://github.com/jairodre/pm1xx_datalogger). Instead of
reading lines, it asks the meter for each field `sample_rate_hz` times per second.

| Setting | Meaning |
|---|---|
| `port` | `auto` (default): the only connected meter. With several meters, each reader gets its meter's serial number, such as `P0044739`. Not a `/dev` path. |
| `pm1xx.sample_rate_hz` | Readings per second (default 10); the log warns if the meter cannot keep up |
| `pm1xx.wavelength_nm` | Set on the meter when it connects; left out = keep the meter's setting |
| `pm1xx.bandwidth` | `high` or `low`; left out = unchanged |
| fields | names starting with `power` (W) and/or `temp` (°C, saved only when the sensor head has a temperature sensor, otherwise `nan`). Any letter case, and anything may follow: `Power2`, `POWER_laser1`, `Temp_head` (see [Common questions](#power-meters-how-must-the-fields-be-named)). Power is always stored in W; `unit: mW`, `uW`, `nW` or `pW` converts it only in Grafana (see [W, mW, µW](#power-meters-w-mw-µw-nw)). Without `sensors:`, one `power` field in a graph "Optical power" |

`delimiter`, `baudrate`, and `sample_line` do not apply to power meters.

Next to each data file, `<data file>_metadata.csv` (`key,value` rows) records
when the file started and the meter connected, the meter model, serial number,
firmware, VISA address, sensor head, the requested and actual wavelength and
bandwidth, range mode, sample rate, and whether temperature is supported. The
ROOT file carries the same metadata. Each slot gets its own metadata file, and
each restart in the slot adds its settings to it after a `run_started_utc` line,
so the settings of earlier runs are kept. If the meter is unplugged, the reader keeps retrying,
continues in the same files, and adds a `reconnected_utc` line.

On the Raspberry Pi and the Mac nothing extra is installed (libusb comes with the
Python packages); `./dashboard.sh start` warns if a power-meter reader is enabled
but no Thorlabs USB device is plugged in. On Windows, if the meter is not found,
install the Thorlabs/NI-VISA driver and add `visa_backend: "@ivi"` to `pm1xx:`.
`configure` sets up a power-meter reader when you answer `pm` to **Device
type** (meter, rate, wavelength, bandwidth, temperature), and `selftest` checks them against a simulated PM103. A ready-to-copy
file with only the meter is `examples/pm103-power-meter.yaml`.

### [9] Panel layout: `dashboards:`

Optional. Without it, each reader is a section with every graph and its latest
values side by side. With `dashboards: <name>: layout:`, each line is a row of
panels named by **sensor name**: `L2` is the graph, `L2 latest` its
latest-values panel. Panels not listed are added below. Details:
[Arranging a dashboard](#arranging-a-dashboard-dashboards-and-layout).

### [10] Guards and actions: `actions:` and `guards:`

Optional. `actions:` (top level) says what can be done, such as switching a
netBooter outlet off; `guards:` under a sensor says when: here, once L2 Total has
stayed above 4 A for 5 seconds. `dry_run: true` only logs "WOULD switch" until
you remove it. The netBooter's password is not in this file: `password_env:
PDU_PASSWORD` names the line of `.env` that holds it, stored with
`./dashboard.sh secret PDU_PASSWORD`. Details: [Guards](#guards-act-when-a-value-stays-too-high-or-too-low).

### Arranging a dashboard: `dashboards:` and `layout`

By default each reader is a section with every graph and its latest values side
by side. To place the panels yourself, add a top-level `dashboards:` section
(next to `defaults:` and `readers:`) and give the dashboard a `layout`. Each
line of the layout is one row of panels across the screen:

```yaml
dashboards:
  1OPC CH552:                       # the name used in the readers' dashboard:
    layout:
      - [L2 latest, L2_Total latest, L3 latest, L3_Total latest]   # 4 latest-values panels
      - [L3_Power latest, L3_Temp latest, Rack latest]
      - [L2, L2_Total]                                             # 2 graphs
      - [L3:16, L3_Total:8]                                        # chosen widths
      - {row: Power meter}                                         # a section header
      - {height: 6, panels: [L3_Power, L3_Temp]}                   # a chosen height
    others: show                    # show (default) or hide the panels not listed
```

| Write | Means |
|---|---|
| `L2` | the graph of sensor `L2` (sensors sharing a `title` are one graph; any of their names works) |
| `L2 latest` | the latest-values panel of sensor `L2` |
| `ch552.L2` | sensor `L2` of reader `ch552`, needed only when two readers on the dashboard have a sensor `L2` |
| `L2:16` | 16 of the 24 columns; panels without a width share what is left equally |
| `{row: Title}` | a collapsible section header; the rows below belong to it until the next header |
| `{height: 6, panels: [...]}` | the row's height (default: 6 when the row has only latest-values panels, else 9) |
| `"\| L2 latest \| L2_Total latest \|"` | the same row written with bars instead of brackets |

- The names are **sensor names** from `sensors:`, not graph titles.
- Panels not listed are added below the layout under their reader's section
  header, so nothing disappears silently; `others: hide` leaves them out.
- Panels of a disabled reader or sensor are skipped, and the row closes the gap,
  so a reader can be switched off without editing the layout.
- Without a layout, or with no `{row: ...}` lines, there are no section headers.
  A latest-values panel shows the last value of its graph's query; if its graph
  is under a different header (which could be collapsed), it runs its own short
  query instead.
- `validate` checks the layout: unknown names (it lists the valid ones), a panel
  placed twice, rows wider than 24 columns, and a `dashboards:` name no reader
  uses. A layout mistake never stops acquisition: on `start` or `resetscripts`
  the launcher warns and keeps the previous dashboards.

### Guards: act when a value stays too high (or too low)

A **guard** watches one value of a sensor and runs **actions** when that value
stays past a limit, for example switching a netBooter outlet off when the L3
power stays above 1.5 W for 5 seconds. Actions are defined once at the top
level; guards go under the sensor they watch and only watch that sensor.

```yaml
actions:                                   # top level, like dashboards: and readers:
  rack_outlet5_off:
    type: netbooter
    host: 192.168.1.100
    user: admin
    password_env: PDU_PASSWORD             # the .env line with the password (never here)
    outlet: 5
    notify:                                # optional: this action's own messages
      url_env: NOTIFY_URL
      message: "Rack outlet 5 OFF: {reason} ({result})"
      message_on_again: "Rack outlet 5 was turned back on"
      message_normal: "{sensor} back to normal: {value} {unit}"

readers:
  l3power:
    ...
    sensors:
      L3_Power:
        ...
        fields:
          - {name: power, unit: W}
        guards:
          - {field: power, above: 1.5, for_seconds: 5, do: [rack_outlet5_off], dry_run: true}
```

**Action types** (`type:`); each takes its own settings:

| `type` | For | Settings | Knows the device is really off |
|---|---|---|---|
| `netbooter` | Synaccess netBooter NP-05B outlets (`cmd.cgi`, `$A3`/`$A5`) | `host`, `user`, `password_env`, `outlet` | yes: reads the outlet states |
| `http` | anything with a URL: relay boards, other PDUs | `url` or `url_env`, `method` (default GET), `body`, `user`, `password_env` | no, only that the request succeeded (HTTP 2xx) |
| `command` | anything you can script: `run: [python, scripts/relay_off.py, "1"]` | `run`, `timeout_seconds` (default 10) | no, only that the program exited with 0 |
| `notify` | a message only, switches nothing | `url`/`url_env`, `message`, `message_normal`, `method`, `body` | — |

Every action except `notify` can have a `notify:` block with its own messages:
`message` (each time the action runs), `message_on_again` (the outlet was
switched back on while the guard is tripped; `netbooter` only) and
`message_normal` (the guard's value is back to normal). A message is sent as
`{"text": "..."}` (accepted by Slack, Teams, and similar webhooks); set
`body:` for another format, e.g. `body: "{message}"` for plain text, and
`method: GET` with `{message}` in the URL for services that take it there.
Placeholders: `{reason}` (what happened, e.g. "L3_Power.power above 1.5 W for
5 s (now 1.62 W)"), `{result}` (what the actions did), `{value}`, `{unit}`,
`{limit}`, `{direction}` (above/below), `{sensor}`, `{field}`, `{reader}`,
`{for_seconds}`, `{time}`, `{action}`.

**Guard settings:**

| Setting | Meaning |
|---|---|
| `field` | the value to watch; may be left out when the sensor has one field |
| `above` / `below` | the limit, in the field's unit (with `unit: mW` the limit is in mW) |
| `for_seconds` | every reading must stay past the limit this long; one normal reading restarts the count, so a single spike or `err` line never trips it (default 0) |
| `clear_below` / `clear_above` | optional: "normal" only below/above this level (default: the limit), so a value hovering at the limit does not trip again and again |
| `do` | the actions to run, by name: `[rack_outlet5_off]`, or several |
| `dry_run: true` | test: nothing is switched; the log, events, and messages say "WOULD switch" |

**What a guard does**, always the same way:

1. The value stays past the limit for `for_seconds`: the actions run **once**
   and their messages are sent.
2. While it stays past the limit, nothing is repeated. A `netbooter` action
   reads the outlet every 10 s: if the outlet is switched on again while the
   value is still past the limit, `message_on_again` is sent and the outlet is
   switched off again after `for_seconds`.
3. Once the value has been normal for `for_seconds`, the guard is armed again
   (`message_normal`), and the next time the value goes past the limit it trips
   again.

A guard **never switches anything on**; that is always done by hand. Actions
run in the background, so a slow or unreachable device never delays the
readings or the files; a failed action is tried 3 times, reported in the log
and in `{result}`, and tried again at most once a minute.

**Passwords and webhook URLs** stay in `.env`, never in `readers.yaml` (which
is shared through git). `password_env:` / `url_env:` name the `.env` line, and
you choose the name (letters, digits, `_`; for example `PDU_PASSWORD`,
`NOTIFY_URL`, `LAB_CHAT_URL`). These are the settings that read from `.env`:

| In | Setting | Holds |
|---|---|---|
| a `netbooter` action | `password_env` | the netBooter login password |
| an `http` action | `url_env` | a URL that contains a key or token |
| an `http` action | `password_env` | the password for its `user` (HTTP Basic login) |
| a `notify` action, or a `notify:` block | `url_env` | the webhook URL (anyone with it can post to your channel) |
| a `notify` action, or a `notify:` block | `password_env` | the password for its `user`, if the service needs one |

A URL that is not secret can be written directly with `url:` instead of
`url_env:`. Several actions can share one `.env` line, for example two outlets on
the same netBooter. The launcher's own names (`INFLUX_...`, `GRAFANA_...`) cannot
be used. Values may contain any character except a line break; `secret` writes
values with spaces or `$ " # \ `` in single quotes, and refuses only a value
that mixes `'` with those characters.

```bash
./dashboard.sh validate              # names every .env line that is still missing
./dashboard.sh secret PDU_PASSWORD   # asks for the value without showing it, saves it in .env
./dashboard.sh selftest              # checks each action: switches nothing, sends nothing
./dashboard.sh credentials           # lists which action secrets are set (names only)
./dashboard.sh guards                # outlet states and whether each guard is armed or tripped
```

**Setting one up:** add the action and the guard with `dry_run: true`; run
`validate`, `secret` for each name it asks for, `selftest`, and
`resetscripts`; `./dashboard.sh guards` then shows each guard armed. Lower the limit for a moment to see a "WOULD switch" line in
`./dashboard.sh logs`, put it back, then remove `dry_run` and run
`resetscripts` again.

**Where events show up:** `[GUARD]` lines in `./dashboard.sh logs`; one line
per event in `data/csv/<output_basename>_guard_events.csv`; and markers on the
reader's Grafana dashboard ("Guard events" in the dashboard's annotations).

**Checking the guards now:** `./dashboard.sh guards` reads each netBooter's
outlet state (read-only; nothing is switched) and shows every guard:

```text
Actions (read now; nothing is switched):
  rack_outlet5_off     netBooter 192.168.1.100      outlet 5: OFF
Guards:
  ch552    L2_Total.Total above 4           TRIPPED since 2026-12-04 14:32:05 MST, now 4.21  [dry run]
                                            last event: trip at 2026-12-04 14:32:05 MST; does rack_outlet5_off
  l3power  L3_Power.power above 1.5 W       armed since 2026-12-04 09:10:44 MST, now 1.21 W
                                            no event yet; does rack_outlet5_off
```

Times are in the reader's `timezone` (UTC without one). The guard states come from `data/logs/<reader>_guards.json`, which each reader
refreshes every 10 seconds and on every change. The command says when a reader
has stopped (the last known state is shown), has not updated for over a minute,
or has not run with guards yet. A reader reads `readers.yaml` only when it
starts: after you change a guard, the command shows "the running reader still
uses ..." or "not in the running reader" until `./dashboard.sh resetscripts`.

A complete setup is in `examples/guards-and-actions.yaml`. Your own scripts for
`command` actions go in `scripts/` (on Linux it is mounted into the reader's
container, where Python and the reader's packages are available).

> Guards are a software interlock: if the computer, its network, or the reader
> stops, nothing trips. Keep the hardware protection (fuses, current limits)
> as the real safety layer. The netBooter's password travels over plain HTTP on
> the local network; that is how the device works.

### Applying a change

```bash
./dashboard.sh validate        # checks the file, without opening any port or meter
./dashboard.sh selftest        # parses each sample_line (power meters: a simulated meter) and writes test files
./dashboard.sh resetscripts    # restarts the readers and rebuilds the dashboards
```

Grafana shows the new dashboards within about 30 seconds.

## Common questions and mistakes

### Fields: curly braces, not square brackets

| How a field is written | Valid? |
|---|---|
| `- {name: sens, unit: A}` (one line, **curly braces**; what `configure` writes) | yes |
| `- name: sens` and `  unit: A` on the next line | yes, the same thing |
| `- [name: sens, unit: A]` (**square brackets**) | no: `validate` says *"field 0 must be a mapping"* |

Square brackets make a list, so `[name: sens, unit: A]` becomes two separate
pieces instead of one field. Use them only where a setting is a list, such as
`outputs: [csv, root]`. Indent YAML with spaces; a tab character used for
indentation gives *"found character '\t' that cannot start any token"*
(tab-separated device data is handled by `delimiter: tab`, not by the YAML).

### Power meters: how must the fields be named?

For a power meter, the **start of the field name** says what to ask the meter
for:

| Field name starts with (any letter case) | Reads | Examples |
|---|---|---|
| `power` | optical power, `MEAS:POW?`, in W | `power`, `Power2`, `POWER_laser1`, `power-ch3` |
| `temp` | sensor-head temperature, `MEAS:TEMP?`, in °C | `temp`, `temperature`, `TEMP2`, `Temp_head` |

Anything can follow `power` or `temp` to identify the value better; the name
appears as written in the CSV/ROOT columns and in the Grafana legend. A name
that does not start with one of them (`voltage`, `laser_power`) gives *"must
start with power or temp"*. A serial device sends its numbers by itself, so its
fields can have any name; a meter only answers what it is asked.

### Power meters: W, mW, µW, nW?

The meter always measures in watts, and the CSV/ROOT files and InfluxDB always
store watts (like the pm1xx_datalogger files). The `unit` of a power field only
chooses what **Grafana shows**:

| `unit:` of a power field | Grafana shows | Files and InfluxDB |
|---|---|---|
| `W` (default) | Grafana picks the prefix: `3.2 pW`, `520 nW`, `1.4 µW`, `2.1 mW` | W |
| `mW`, `uW` (or `µW`), `nW`, `pW` | always that unit: 2.1 mW with `uW` is `2100 µW` | W |

The conversion is done in the dashboard query, so changing the unit only needs
`./dashboard.sh resetscripts`; no stored data changes. Other units (`kW`,
`dBm`) are refused by `validate`. The metadata file lists the stored units
(`fields`, always `[W]` for power) and, when they differ, the units shown in
Grafana (`grafana_display_units`). A reading near `1e-12` W (1 pW) is the
meter's noise floor: no light is reaching the sensor, or the wavelength is
wrong.

The sensor name and its `title` also help to identify the meter:

```yaml
    sensors:
      Laser1:                      # CSV column Laser1.Power_out, legend Laser1/Power_out
        enabled: true
        title: Laser 1 output      # graph title
        channels: 2
        fields:
          - {name: Power_out, unit: W}
          - {name: Temp_head, unit: C, plot: false}
```

### Power meters: how do I also get the sensor-head temperature?

Add a field whose name starts with `temp` (such as `temperature`). One sensor is enough; use two sensors only if the
temperature should get its own graph.

One sensor, temperature saved to files only (what `configure` creates):

```yaml
    sensors:
      PM103:
        enabled: true
        title: Optical power
        channels: 2
        fields:
          - {name: power, unit: W}
          - {name: temperature, unit: C, plot: false}   # in CSV/ROOT, not in Grafana
```

Two sensors, two graphs (power in W, temperature in °C):

```yaml
    sensors:
      PM103:
        enabled: true
        title: Optical power
        channels: 1
        fields:
          - {name: power, unit: W}
      Head:
        enabled: true
        title: Sensor head temperature
        channels: 1
        fields:
          - {name: temperature, unit: C}
```

Removing `plot: false` in the first form also sends the temperature to Grafana,
but in the same graph as the power, where W and °C share one axis. The
temperature only exists if the sensor head has a temperature sensor: the
metadata file says `temperature_supported,yes` or `no`, and with `no` the
values are saved as `nan`.

### Power meters: what goes in `port`?

`auto` (the only connected meter) or the meter's serial number, such as
`M01286907`; never a `/dev/...` path. The reader also needs its `pm1xx:` block:
in `configure`, answer `pm` to **Device type**. Without the block the serial
number is taken as a serial port, and `validate` says *"port 'M01286907' is not a
serial port … the reader needs a pm1xx: block"*.

### Power meters: is the meter released when I stop?

Yes. While a reader runs, the meter is in **Remote** and its front panel is
locked. When the reader stops (`./dashboard.sh stop`, `restartall`, or
`resetscripts`), it sends the USB "Go To Local" request, turns remote enable
off, and closes the meter, like UV_calibration_v1 does when its window closes.
The front panel works again, and other programs (pm1xx_datalogger, the
calibration GUI) can open the meter. The log shows *"Power meter returned to
Local"*; if the meter was already unplugged it shows *"Could not return … to
Local"* instead, which is harmless. Discovery (`validate`, `--print-meters`)
also gives the meter back after reading its identity. Docker gives a meter
reader 30 seconds to do this before stopping it.

### `validate` and `selftest` pass, but `start` fails or no data arrives

`validate` and `selftest` check the file and the outputs without opening any
port or meter. Problems with the device itself appear at `start` and in
`./dashboard.sh logs`: a serial port that does not exist (*"Configured serial
port does not exist"*), missing permissions (add your user to `dialout` and log
in again), `[IGNORED]` lines (the values do not match the fields or the
separator), or `[METER ERROR]` / a warning that no Thorlabs USB device is
connected.

### "sensor config has no enabled fields"

Every sensor needs `enabled: true`; a sensor without it is treated as disabled.
The same message appears when every field of the reader has `skip: true`.

### "declares 3 channels but defines 2 fields"

`channels:` must equal the number of fields listed under that sensor. It can
also be left out; it is only a check.

### "sample_line has 1 values; expected 2 (delimiter '\t')"

`sample_line` must use the reader's separator. With `delimiter: tab`, write the
tabs as `\t` inside double quotes: `sample_line: "1.0\t2.0"`. `configure`
rewrites it when you change the separator. `sample_line` is only used by
`validate` and `selftest`; it is never sent to the device or stored.

### I changed `readers.yaml`, but nothing changed

The readers read the file only when they start. Run `./dashboard.sh validate`,
then `./dashboard.sh resetscripts`; Grafana shows the rebuilt dashboards within
about 30 seconds.

### Old or duplicated channels appear in Grafana

A channel is identified by its `setup`, sensor, and field names. Renaming a
field or moving it to another sensor starts a new channel; the old one keeps
its past data. The generated graphs show only the channels in `readers.yaml`,
so the old ones disappear from the dashboards after `resetscripts` (their data
stays in InfluxDB until the retention period ends and can be seen in Grafana's
**Explore**). To hide or drop a value, use `plot: false` or `skip: true`
instead of renaming or moving it; to regroup graphs, use `title`.

### My changes in Grafana disappeared

The dashboards are rebuilt from `readers.yaml` on `start`, `startservices`, and
`resetscripts`. Use **Save dashboard → Save as** to keep your own copy.

### Several devices, several graphs, several dashboards

- **Reader** = one device: one serial port or one power meter. A new device is a
  new reader.
- **Sensor** = a group of values inside one reader; each sensor is one graph.
  To split one serial line into more graphs, split it into more sensors (each a
  run of consecutive values). Sensors with the same `title` share one graph.
- **`dashboard:`** puts a reader on a dashboard of that name; readers without it
  go to Serial Sensor Overview.
- **`dashboards: <name>: layout:`** arranges the panels of one dashboard, mixing
  readers in the same rows if you like
  ([Arranging a dashboard](#arranging-a-dashboard-dashboards-and-layout)).

### A disabled sensor still needs its values in the line

A sensor with `enabled: false` (or a field with `skip: true`) is not saved or
plotted, but its values must still be in the serial line: the reader counts
every field of every sensor. Remove the sensor if the device no longer sends
those values.

### What can I store with `./dashboard.sh secret`?

The passwords and URLs that guard actions need, under the name you gave in
`password_env:` or `url_env:` (see the table in
[Guards](#guards-act-when-a-value-stays-too-high-or-too-low)): a netBooter
password, a webhook URL, a password for an HTTP device. `validate` lists every
name that is still missing; `credentials` shows which are set (names only); a
second `secret` with the same name replaces the value. The InfluxDB and Grafana
passwords are not set this way: `init` creates them.

### A guard did not switch anything

Run `./dashboard.sh guards` (is the guard armed or tripped, what is the value,
is the outlet on?), and look for `[GUARD]` lines in `./dashboard.sh logs` (or
`data/logs/`) and in `data/csv/<output_basename>_guard_events.csv`. Then check: is `dry_run: true`
still set (it only logs "WOULD switch")? Did every reading stay past the limit
for the whole `for_seconds` (one normal reading restarts the count)? Is the limit
in the field's unit? Does `./dashboard.sh selftest` say the action's login
works? After a trip, the guard does nothing more until the value is back to
normal, unless the outlet is switched on again while the value is still high.

### Where are the logs saved?

| What | Where | Kept |
|---|---|---|
| Each reader's output, with times | `data/logs/<reader>_<YYYY-MM-DD>.log` | `log_days` days (default 30), at most `log_max_mb` per day (default 50 MB) |
| The live view (`./dashboard.sh logs`), Raspberry Pi / Linux | Docker's log of each reader container | until `stop`, `restartall`, or `resetscripts`; at most 3 × 10 MB per container |
| The live view, Mac / Windows | `app/runtime/logs/reader-manager.log` | until the next `start` |
| InfluxDB and Grafana (`./dashboard.sh alllogs`) | Docker's log of their containers | at most 3 × 10 MB each |

So after a restart, look in `data/logs/` for what happened before it, for
example `grep IGNORED data/logs/ch552_2026-12-04.log`. Guard events and
power-meter metadata are also kept in their own files in `data/csv/`, and the
data itself in CSV/ROOT and InfluxDB.

### What happens to the files when I stop or restart?

Nothing is lost and no extra files appear: within the same slot the CSV file is
continued, and each run leaves one ROOT piece in `data/root/<day>/`. When the
first row of the next slot arrives, the pieces of the ended slot are merged into
`data/root/<basename>_<slot>.root` and deleted; if the reader is stopped then,
the merge happens at the next start. The log shows each step
(`grep FILES data/logs/<reader>_<date>.log`). A piece that stays in a day folder
was not merged for the reason the log gives; it is still a complete ROOT file.

Changing `csv_rotate` or `root_rotate` takes effect at the next
`resetscripts`: the slots are recomputed with the new length (the CSV may
continue in the same file or start a new one), and ROOT pieces written with the
old length are still merged by their own length.

### Why are the times in my files UTC?

Without a `timezone:` setting, file names, logs, and guard events use UTC. Add
`timezone: America/Denver` (or another name) under `defaults:`, run
`./dashboard.sh validate`, then `resetscripts`: new files get local names (and,
with `csv_times: [local]` or `[ns, local]`, a `timestamp_local` column). The CSV time
`timestamp_ns` is UTC in every case, so files before and after line up. Files
written before the change keep their UTC names. See
[[7] Files](#7-files-outputs-and-output_basename) for the full list.

### Short spikes disappear when I zoom out

Over long time ranges each point of a graph is the last value of a time window,
so a short spike inside a window is not drawn. Zoom in to that time, or look at
the full data in the CSV/ROOT files or in Grafana's **Explore**.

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
| `logs` | Follow reader logs live (the same lines are kept in `data/logs/`) |
| `alllogs` | Follow reader, InfluxDB, and Grafana logs |
| `credentials` | Show URLs/logins, token location, and which action secrets are set |
| `secret NAME` | Store a password or URL for a guard action in `.env` (asked without showing it) |
| `guards` | Show the outlet states (read only) and whether each guard is armed or tripped |
| `retention` | Apply `.env` retention to an existing default bucket |
| `validate` | Check YAML without opening serial ports |
| `selftest` | Test configured sample parsing, selected CSV/ROOT writers, and guard actions (nothing switched or sent) |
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
│   ├── dashboard-layout.yaml     panels placed with dashboards: layout:
│   ├── guards-and-actions.yaml   switch a netBooter outlet off when a value is too high
│   └── env.example               what .env contains
│
├── scripts/                 YOURS  programs for guard actions of type: command
│
├── data/                    OUTPUT your CSV and ROOT files, and the readers' log files
│   ├── csv/
│   ├── root/
│   └── logs/                     <reader>_<date>.log, one per reader and day;
│                                 <reader>_guards.json, the current guard states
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

The rules:

- **Run** `./dashboard.sh` (or `.\dashboard.ps1` on Windows) from the top folder.
- **Edit** only `config/readers.yaml` (and, for guards, `.env` through
  `./dashboard.sh secret NAME`, plus your own scripts in `scripts/`).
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
7. If you use guards: `credentials` shows every action secret as set, `selftest`
   reports each action OK, a test with `dry_run: true` showed the expected
   "WOULD switch" line, `dry_run` has been removed, and `guards` shows every
   guard armed and the outlets on.
8. Check that `data/logs/` gets one file per reader, and include it in the disk
   monitoring above (`log_days` and `log_max_mb` bound its size).

See [VALIDATION.md](docs/VALIDATION.md) for what was tested in the delivery
environment and which checks still require a target machine and real hardware.
