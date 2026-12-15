# Validation report

Validation date: 2026-07-16 (America/Denver)

## 2026-12-15 update: `color` per field

- A field can set `color:` (Grafana color names such as `green`, `dark-blue`,
  `light-orange`, or `#rrggbb`); anything else is refused by `validate`. The
  generated graph and latest-values panels get one Grafana override per colored
  field (fixed color), and latest values are then shown in their colors.
- The override matches the series by a regular expression on its Grafana name.
  Checked against Grafana 12.4's source: overrides are matched on the default
  name built from the InfluxDB labels in sorted order, `value {channel="CH0",
  sensor="Sensor_2", setup=..., unit=...}`; the pattern also accepts the
  dashboards' short name `Sensor_2/CH0`. Tested in JavaScript with Grafana's own
  pattern parsing: 12 of 12 cases right, including no match for `CH01`, `CH10`,
  `Sensor_1`, or `Sensor_22`, and names with dots, dashes, and slashes.
- Manager test: overrides in graph and latest panels, `colorMode` value only
  where colors are set, readers without colors unchanged, invalid colors refused.

## 2026-12-02 update: `delimiter`, `plot: false`, `skip: true`

Tested on a copy of the project with all packages from `app/reader/requirements.txt`:

- 31 Python unit tests pass (18 existing plus 13 new, including the dashboard and example tests below): tab/auto/space separators,
  rejected separator names, skipped and disabled-sensor columns counted but not
  saved, skipped columns not parsed, `plot: false` channels not sent to InfluxDB,
  self-test CSV/ROOT containing only saved columns, and non-boolean `skip`.
- `validate` and `selftest` pass with the shipped `readers.yaml` and with a
  10-value tab-separated RTD layout (1 field skipped, 1 field `plot: false`).
- Live run through a pseudo-terminal serial port and a local fake InfluxDB
  endpoint: CSV and ROOT held the 9 saved columns, only the 8 plotted channels
  were written to InfluxDB, and a 3-value line was rejected with the expected
  count message.

Behaviour change: a sensor with `enabled: false` now still occupies its columns
in the line (they are skipped). Previously its columns were removed from the
expected count.

Grafana dashboard generation (`reader_manager.py --write-dashboards`, called by
`start`, `startservices`, and `resetscripts`): four new manager tests check one
graph plus one latest-values panel per sensor or shared `title`, side by side;
`sensor/channel` names; units; `plot: false`, `skip: true`, and disabled sensors
left out; Flux string escaping; rewriting only on change; title validation;
readers grouped into dashboards by `dashboard:` name (default Serial Sensor
Overview); removal of generated files no reader uses while hand-made JSON files
stay; and rejection of empty or too-similar dashboard names.
The Bash launcher was run with stand-in `docker`, `curl`, and `uname` commands on
both the Linux and the macOS path: dashboards are written, left unchanged on a
second run, a reader moved to its own `dashboard:` gets a new file, an unused
dashboard file is removed, and an invalid `readers.yaml` only warns while
services still start.
Not yet checked in a running Grafana; `dashboard.ps1` received static review only.

Not tested in this environment: Docker image rebuild and reader containers on a
Raspberry Pi, Grafana display, PowerShell launcher, and packaged reader binaries.

Project layout reorganization (launchers at the top; `config/` holds only
`readers.yaml`; `examples/`; `data/`; everything else under `app/`, with
generated files in `app/runtime/`; `.gitignore` added; scaffold helpers removed):

- All 31 Python unit tests and all 4 shell tests pass. The two shell tests that
  failed before (`test_freshinstall.sh`, `test_wipedatabase.sh`) now pass because
  `data/csv` and `data/root` exist in the repository (`.gitkeep`).
- A new unit test loads every `examples/*.yaml` and builds its dashboards; every
  example also passes `selftest`.
- The Bash launcher was run with stand-in `docker`, `curl`, and `uname` commands:
  `validate`, `selftest`, `start`, `resetscripts` (Linux path) and `validate`,
  `startservices` (macOS path). The generated reader overlay is written to
  `app/runtime/generated.linux.yaml` with `../data` and `../config/readers.yaml`
  volumes, which Docker Compose resolves relative to `app/` (the folder of the
  first `-f` file). The launcher stops before starting readers if Compose ever
  resolves the data folder inside `app/`. Nothing is created at the old paths.
- `freshinstall` empties `app/runtime/` and removes old-layout leftovers.
- Fixed while testing: the reader manager's `selftest` and host `--run` passed
  `config/readers.yaml` to each reader even when the manager was given another
  `--config` file; they now pass the file the manager was given.
- Not run here: real `docker compose` (path resolution checked against the
  Docker documentation), `dashboard.ps1`, and the packaging scripts.

## 2026-12-13 update: CSV time columns (`csv_times`, default only `timestamp_ns`)

- CSV rows now carry one time by default, `timestamp_ns` (UTC nanoseconds since
  1970). `csv_times` chooses any of `ns`, `utc`, `local` (for example `[local]`
  alone, or all three as before); unknown names are refused. Only the CSV
  changes: ROOT and InfluxDB always keep `timestamp_ns` (tested with a
  `[local]`-only CSV: the ROOT piece still holds the exact nanoseconds). Nanoseconds are now computed exactly
  (integer microseconds × 1000) for CSV and ROOT, instead of from a float.
- Tests (147 Python tests and the 4 shell tests pass): default, local-only, and full column
  sets with exact values, refused settings, the value reaching `--csv-times` in
  the Docker command and host arguments, slot CSV append and crash repair with
  the new header.
- Run of the reader program with a simulated PM103 (one field): 30 bytes per row
  with `ns`, 95 bytes with `ns,utc,local`. `selftest` of the PM103 example passes.

## 2026-12-06 update: `csv_rotate` / `root_rotate` with units, weeks from Monday

- New settings `csv_rotate` and `root_rotate`: `12h`, `36h`, `1d`, `4d`, `1w`,
  `2w`, `month` (default `1d`). Hours and days are counted from 00:00 on the 1st
  (the last slot of a month ends on the next 1st); weeks from Monday 00:00,
  across month ends, files named by ISO week (`2026-W49`). The older
  `csv_rotate_hours`/`root_rotate_hours`/`rotate_hours` still work (`0` = month);
  both forms at one level are refused. Any whole number of hours is accepted
  again (the restriction to lengths dividing a day was removed); fractions,
  minutes, and `0h` are refused. `validate` prints where the slots fall this month.
- Tests (146 Python tests pass, and the 4 shell tests): parsing and refusals,
  reader setting before `defaults:`, `96h` and `4d` giving the same slots, 36 h
  slots (00:00/12:00 alternating, last slot 24 h), weeks across the year end
  (2026-W53 to 2027-W01), 2-week slots, a week with a daylight-saving change
  (167 h), the `validate` preview text, `configure` writing `csv_rotate` and
  asking again after `1.5h`, and a run with a weekly ROOT slot across the month
  end and 36 h CSV slots (merged `L3_2025-W52.root`, open `2026-W01` piece).
- Reader program run with a simulated PM103: `--csv-rotate 36h --root-rotate 1w`
  wrote `L3_2026-12-05T1200.csv` and the piece `L3_slot2026-W49+1w_…root`.

## 2026-12-06 update: file slots (CSV append, ROOT pieces and merge)

- New `app/reader/slots.py`; `Outputs` in `reader.py` uses it unless
  `file_slots: false`. Slots start at 00:00 on the 1st of each month in the
  reader's `timezone`; `0` hours = one slot per month.
- New `app/tests/test_slots.py` (31 tests, simulated timestamps and clock):
  slot boundaries, month ends (December, 28- and 29-day February), both daylight
  saving changes (23- and 25-hour days, the repeated 01:00 hour in one slot),
  monthly slots; CSV append across restarts with one header, a
  torn last line removed, a header change going to `_2.csv`, a second writer
  refused by the lock; merge read-back, unreadable piece kept, branch change to
  `_2.root`, empty pieces removed, a stop in the middle (pieces kept, no
  temporary left), a half-written `.merging` file removed at start (another
  reader's left alone), a power cut after the rename (leftover pieces removed,
  nothing merged twice); three restarts in one slot merged into one file at the
  next slot; rows across a month end; the clock going back; metadata of every
  run kept; `close()` stopping a waiting merge in under 3 s; `file_slots: false`
  keeping the older names.
- Manager tests: `file_slots` read from `defaults:`/reader, `--no-file-slots` in
  the Docker command and host arguments, non-boolean refused.
- Run of the real reader program with a simulated PM103 (Mountain time): two
  runs appended to `L3_2026-12-01.csv` (monthly CSV) and left two pieces in
  `data/root/2026-12-06/`; a run killed with `kill -9` left a readable piece; a
  torn CSV line was removed at the next start; pieces of an ended slot plus a
  stale `.merging` file were merged into one file (119 entries = 37 + 37 + 45)
  at start.
- Totals at that point: 141 Python tests and the 4 shell tests passed.

## 2026-12-05 update: `timezone` setting

- `timezone: America/Denver` (defaults or per reader; default UTC) puts the
  dates people read in local time: file names (`...MST.csv`), a
  `timestamp_local` CSV column (UTC columns unchanged), metadata `*_local` keys,
  `data/logs` dates and lines, guard events (`time_local`), guard status,
  `./dashboard.sh guards`, and `{time}`. `validate` rejects unknown names.
  `tzdata` added to the reader requirements and the packaging scripts.
- Tests: winter `-07:00`/MST and summer `-06:00`/MDT; file stamps with and
  without a time zone; CSV header and row; metadata keys; log files split at
  local midnight (06:59:59 vs 07:00:00 UTC); timezone read from defaults and
  overridden per reader; unknown name stops the reader with `FATAL` and
  `validate` with a message; guard events get `time_local` while an older file
  keeps its columns; guard messages and status in MST/MDT. 107 Python and 4
  shell tests pass.
- Not yet checked on the Pi (needs the image rebuilt with `tzdata`; `start`,
  `restartall`, and `resetscripts` rebuild it).

## 2026-12-04 update: `guards` command

- `./dashboard.sh guards` / `.\dashboard.ps1 guards` (manager `--guards`): reads
  each used netBooter's outlet states (`$A5`, read-only) and each enabled
  reader's `data/logs/<reader>_guards.json`, which the reader rewrites at start,
  after each guard job, every 10 s, and on stop (`"stopped": true`).
- Tests: the status file goes from armed to tripped (value, last event, device
  off, time), is written atomically, and is marked stopped on close; the
  command shows the outlet state from a simulated netBooter, guards without a
  status file, a tripped guard with unit, value, last event, actions, and dry
  run, a stale status (over 60 s), a stopped reader, and "No guards are
  configured"; nothing is switched. 100 Python and 4 shell tests pass.
- `dashboard.ps1` received static review only.
- First run on the Pi: the netBooter's outlet state was read correctly and the
  power-meter guard showed armed with its value; the CH552 guard showed "state
  unknown" because its limit had been changed in `readers.yaml` after the reader
  started. The command now says so (matching by sensor and field) and points to
  `resetscripts`, and `guards` no longer prints the Docker build output.

## 2026-12-04 update: reader log files and Docker log limits

- Each reader writes everything it prints to `data/logs/<reader>_<UTC date>.log`
  with a timestamp per line; `log_days` (default 30, `0` = off) and `log_max_mb`
  (default 50 per day) under `defaults:` or per reader.
- Docker logs are limited to 3 × 10 MB per container (`json-file`, `max-size`,
  `max-file`) for InfluxDB, Grafana (`app/compose.yaml`), and every generated
  reader service.
- Tests: day change at UTC midnight opens a new file; files older than
  `log_days` are deleted, other readers' files are kept; the daily cap writes one
  limit line and resumes the next day; partial and `\r\n` lines are split
  correctly; lines written after closing are ignored; `main()` puts the start-up
  line and a `FATAL` error into the file and restores the console streams;
  `log_days: 0` creates nothing; the manager passes the right arguments on the
  host and in Docker (none for `log_days: 0`), rejects invalid values, and adds
  the Docker log limits; `configure` does not write the default values.
  98 Python and 4 shell tests pass.
- Not yet checked on the Pi: the files in a running container and Docker
  applying the log options (InfluxDB and Grafana are recreated once on the next
  `start` because their logging settings changed; their data stays in the
  volumes).

## 2026-12-04 update: guards and actions

- New `app/reader/actions.py`: action types `netbooter`, `http`, `command`,
  `notify`; per-action `notify:` messages; guards under sensors
  (`above`/`below`, `for_seconds`, `clear_below`/`clear_above`, `do`, `dry_run`).
- `app/tests/test_actions.py` runs guards against a simulated netBooter and
  webhook (a local HTTP server with `$A3`/`$A5` and Basic auth): trip after
  `for_seconds` (a normal reading restarts the count), nothing repeated while
  tripped, "on again" detected and switched off again, back to normal, a second
  trip later; `below` with `clear_above`; NaN ignored; dry run switches nothing;
  a wrong password reported after 3 attempts and not retried within 60 s; JSON
  escaping, plain-text body, GET URL placeholders; command success, exit code,
  timeout; `.env` parsing with quotes and `$`; every configuration error.
- `test_reader.py` runs a power-meter reader (simulated meter, ~500 mW) with a
  guard `above: 400` on a `unit: mW` field: the simulated outlet is switched
  off, the message is sent, and `laser_guard_events.csv` and the InfluxDB event
  are written.
- `test_reader_manager.py`: missing `.env` names stop `validate` with the
  `secret` command to run; readers with guards get `--project-root` and the
  `.env` (and `scripts/` for command actions) mounts, others are unchanged;
  "Guard events" annotations only on dashboards with guards; `test_actions()`
  checks without switching or sending and reports a refused login; `configure`
  keeps `actions:` and `guards:`; `examples/guards-and-actions.yaml` validates.
- The launcher's `secret` command was run with plain, `$`, space, and `'`
  values (quoting and refusal checked) and refuses launcher-managed names;
  `credentials` lists action secrets. `dashboard.ps1` received static review
  only (no PowerShell here).
- Without guards, the generated dashboards of every example are identical to
  before. 90 Python and 4 shell tests pass.
- Not yet checked on the Pi: a real NP-05B (the `$A5` answer format is taken
  from Synaccess documentation), real Docker mounts, and the Grafana annotation
  display.
- Documentation brought up to date: the README's complete example now includes
  a layout ([9]) and a guard ([10]) and `examples/complete-example.yaml` is
  rebuilt from it (validated, dashboards checked); a table of the settings that
  read from `.env`; common questions on `secret`, guards that do not switch, and
  where logs are kept; `env.example`, the starter's comments, and the guide's
  command tables, function maps, troubleshooting, limitations, and acceptance
  steps.

## 2026-12-04 update: faster dashboards and `dashboards: layout`

- Graph queries filter with `==`/`or` on tags instead of `contains()`, so
  InfluxDB filters in storage; the Pi user confirmed the hand-edited query was
  more responsive before it was built into the generator.
- Latest-values panels reuse their graph's result (`-- Dashboard --` datasource,
  `panelId`), one InfluxDB query per graph; they run their own `last()` query only
  when their graph is under another section header.
- `dashboards: <name>: layout:` places panels by sensor name (`X`, `X latest`,
  `X:width`, `reader.sensor`), with `{row: ...}` headers, `{height: ...}` rows,
  `"| a | b |"` rows, and `others: show|hide`.
- Without a layout, the generated dashboard JSON of every example is identical to
  the previous version (compared before and after the change).
- Unit tests: placement, widths and heights, sections and own queries, unlisted
  panels, disabled readers and sensors skipped, every error message, `validate`
  output, and `configure` keeping layout rows on one line. 74 Python and 4 shell
  tests pass; `examples/dashboard-layout.yaml` passes the example test.
- The user's 1OPC configuration with both layouts passes `validate`.
- Not yet checked on the Pi: the layout in a running Grafana.

## 2026-12-03 update: `configure` device type and tidy `readers.yaml`

Found on the Raspberry Pi: `configure` could only set up serial readers, so the
PM103's serial number entered as "Port" made a serial reader without `pm1xx:`;
`validate`/`selftest` passed and `start` stopped with "Configured serial port does
not exist: M01286907".

- `configure` now asks `Device type: serial or pm`. `pm` adds the `pm1xx:` block,
  removes `sample_line`/`delimiter`/`baudrate`, asks meter, rate, wavelength,
  bandwidth, and temperature, and writes the `power`/`temperature` fields.
- Only answers that differ from `defaults:` are written; settings are written in
  a fixed order (`delimiter` right after `sample_line`, `sensors` last) with short
  lists on one line.
- `validate` rejects a serial reader whose port is not `/dev/...` or `COMn` and
  points to `pm`.
- Reproduced the Pi session on a copy of the starter: answering `pm` gives a
  power-meter reader that validates; the old file now fails `validate` with the
  hint. 24 manager tests pass (3 new; existing `configure` tests updated for the
  new question).

## 2026-12-03 update: reader program renamed, README example with a power meter

- `app/reader/serial_reader.py` is now `app/reader/reader.py` (it reads serial
  devices and power meters); packaged programs are `reader-macos` and
  `reader.exe`. Docker service names (`serial-reader-<name>`) and container
  names (`lab-reader-<name>`) are unchanged, so updating a running installation
  does not clash with existing containers.
- The README's complete example (= `examples/complete-example.yaml`) now
  includes a power-meter reader, explained as part [8]; the separate README
  power-meter section was folded into it. The example validates and produces
  three dashboards (Current monitoring, Laser, Scale).
- All tests, shell tests, and example selftests were re-run after the rename.

## 2026-12-03 update: Thorlabs power meters (`pm1xx` readers)

- New `app/reader/pm1xx.py` following pm1xx_datalogger's SCPI usage; readers
  with a `pm1xx:` block poll the meter at `sample_rate_hz`.
- 54 Python unit tests pass (18 new): settings validation, `*IDN?` parsing,
  meter selection (`auto`, serial, VISA resource, none/several connected),
  wavelength/bandwidth applied and read back, temperature only when the head
  reports it, metadata file beside CSV or ROOT, `reconnected_utc` after a
  simulated USB drop-out, NaN values not sent to InfluxDB, compose overlay with
  `/dev/bus/usb` and `c 189:* rmw`, dashboard section title, `configure` questions.
- A 2-second run at 20 Hz against the simulated meter wrote 41 rows to CSV and
  ROOT, the metadata file, and only `power` (temperature `plot: false`) to a local
  InfluxDB endpoint. The serial reader was re-run through a pseudo-terminal after
  the output refactor: same output, no metadata file.
- Through `dashboard.sh` on the Linux path with stand-in `docker`:
  `examples/pm103-power-meter.yaml` validates, selftests, generates the `Laser`
  dashboard, and `start` warns that no Thorlabs USB device is present.
- With the real pyvisa-py backend and no meter attached, discovery reports
  "No Thorlabs power meter was found on USB". pyvisa-py 0.8.1 detaches the
  kernel `usbtmc` driver itself and loads libusb from `libusb-package`.
- Not tested: a real PM103, the reader container's USB access on a Raspberry
  Pi, Windows, and the packaged executables (hidden imports added for
  `pyvisa_py` and `libusb_package`). The bandwidth read-back query
  (`INP:PDI:FILT:LPAS:STAT?`) is recorded uninterpreted.

## 2026-12-03 update: `configure` and starter configuration

- The starter (`examples/readers.starter.yaml` = shipped `config/readers.yaml`)
  is one generic reader `device1` (4 fields, `enabled: false`); the former RTD
  reader is `examples/rtd-8-values.yaml`. Tests use their own fixture
  `app/tests/fixtures/readers.yaml`.
- `configure` with scripted answers (unit tests and through `dashboard.sh` on the
  Linux path): answering `n` saves the file disabled and prints what to edit, with
  exit code 0; choosing `tab` rewrites the example `sample_line` with tabs and
  validates; a pasted 6-value line creates `CH1`..`CH6`; a line split by the
  wrong separator is refused and asked again; declining generic fields keeps
  the fields.
- With no reader enabled: `validate`/`start` stop with a message pointing to
  `configure` and `examples/`; `startservices` works and generates no dashboard.
- Generated dashboard files are no longer tracked by git
  (`app/grafana/dashboards/` keeps a `.gitkeep`).
- 36 Python unit tests and 4 shell tests pass; every example except the disabled
  starter passes `selftest`.

## Passed in this delivery environment

- The concise README links to one authoritative `docs/IMPLEMENTATION_GUIDE.md`. The guide now unifies installation, configuration ownership, container/image/volume behavior, launcher functions, Bash/PowerShell syntax, YAML/JSON, reader code flow, CSV/ROOT behavior, the complete Grafana datasource/provider/dashboard import chain, InfluxDB concepts, extension recipes, source/design history, tests, and external-HDD safety.

- Python syntax compilation for both readers and both test modules.
- Bash syntax checks for the Unix launcher, macOS packager, and scaffold script.
- YAML parsing for Compose, the consolidated three-reader configuration, and Grafana provisioning.
- JSON parsing for the provisioned Grafana dashboard.
- A cross-file Grafana provisioning assertion confirmed both Compose mounts, the dashboard-provider scan path, the stable `influxdb-main` datasource UID, every panel/target datasource reference, and the corrected time-series query.
- Local Markdown links in the README, implementation guide, and validation report resolve to existing files.
- The Unix scaffold was moved under `scripts/tools/` and was executed in an isolated temporary directory; it created the documented consolidated structure without overwriting an existing target.
- Six dependency-independent manager unit tests, including output-specific rotation defaults and legacy `rotate_hours` compatibility.
  - three enabled ports generate three separate Linux services;
  - duplicate port assignment is rejected;
  - an invalid sensor `sample_line` is rejected before startup;
  - Windows COM-port validation uses the pyserial port list rather than filesystem existence.
- Dependency-independent parser assertions for all three embedded reader layouts and sample lines, wrong column counts, non-finite values, output selection, and basename containment.
- Static trace of all launcher commands and Compose environment flow.
- Static trace of output-specific CSV/ROOT sink creation, independent rotation, shutdown flush, and Influx queue isolation.
- Dashboard queries no longer contain a hard-coded bucket or measurement. The provisioned starter dashboard uses `aggregateWindow(every: v.windowPeriod, fn: last, createEmpty: false)` plus `yield(name: "series")`, without the incorrect explicit `group(...)` step.
- Compose explicitly initializes new buckets with `INFLUX_RETENTION` (default `30d`), and launchers provide a deliberate command for changing an existing bucket.
- Bash first-run smoke test confirmed `.env` creation with `INFLUX_RETENTION=30d` and rejection of an invalid duration.
- Generated Linux reader overlay contains separate `--csv-rotate-hours` and `--root-rotate-hours` arguments.
- A fake-Docker `wipedatabase` smoke test confirms volume removal while preserving `.env` credentials, generated reader state, `readers.yaml`, CSV files, and ROOT files. A separate `freshinstall` smoke test confirms the broader cleanup restores `readers.yaml` from the pristine template while preserving existing CSV and ROOT files.
- Filesystem-isolated external-HDD setup/restoration smoke tests confirmed that the setup helper preserves the SD-card directory before creating the link, and the removal helper accepts only a `data` symbolic link, restores the saved directory, and leaves external test files untouched.
- Published image-tag review: `influxdb:2.9.1` is available for AMD64/ARM64, and Grafana documents `grafana/grafana:12.4.0`; the invalid shorthand `grafana/grafana:12` was removed.

## Dependency-backed reader tests passed

Twelve reader tests ran in a temporary Python environment with all packages from `app/reader/requirements.txt`. They cover:

- current eight-value RTD parsing;
- scientific notation;
- wrong column count;
- non-finite values;
- non-integral values in `int` fields;
- `csv`, `root`, and parallel `csv,root` selection;
- proof that self-tests create only the selected format directories/files for CSV-only, ROOT-only, and both;
- independent CSV/ROOT rotation arguments and the legacy shared fallback;
- safe output basenames;
- sensor-configured self-test samples;
- equivalent CSV and ROOT data with a reopened ROOT TTree.

## Environment-limited checks

- This Codex environment has no Docker executable, so images could not be pulled and the live Compose stack could not be started.
- It has no PowerShell executable, so `dashboard.ps1`, the Windows scaffold, and Windows packager received static review but were not executed.
- Docker is unavailable here, so the new `retention` command received static/CLI-flow review but could not update a live InfluxDB bucket. On a target machine, test it only after `startservices` and with disposable or backed-up data.
- No physical serial device was attached; port ownership, reconnect behavior, device-reset delay, and simultaneous acquisition remain target-hardware acceptance tests.
- PyInstaller binaries were not built because they must be produced on the corresponding target OS.

## Commands used for static/local validation

```bash
env PYTHONPYCACHEPREFIX=/tmp/lab-dashboard-pycache \
  python3 -m py_compile \
  app/reader/reader.py app/reader/reader_manager.py \
  app/tests/test_reader.py app/tests/test_reader_manager.py

bash -n dashboard.sh app/tools/package_reader_mac.sh \
  app/tools/use_external_data.sh app/tools/remove_external_data.sh \
  app/tests/test_wipedatabase.sh app/tests/test_freshinstall.sh \
  app/tests/test_external_data_setup.sh app/tests/test_external_data_removal.sh

python3 -m json.tool app/grafana/dashboards/serial-overview.json

# YAML/JSON parsing and the Grafana cross-file assertions were run with
# the dependency-backed validation interpreter described below.

# Manager tests have no optional ROOT dependency.
python3 -m unittest discover -s app/tests -t app/tests -p test_reader_manager.py -v

# Reader tests require the project's pinned dependencies, including uproot.
python3 -m venv /tmp/lab-dashboard-test-venv
/tmp/lab-dashboard-test-venv/bin/python -m pip install -r app/reader/requirements.txt
/tmp/lab-dashboard-test-venv/bin/python -m unittest discover -s app/tests -t app/tests -v
./app/tests/test_wipedatabase.sh
./app/tests/test_freshinstall.sh
./app/tests/test_external_data_setup.sh
./app/tests/test_external_data_removal.sh
```

## Required target-machine acceptance commands

Linux/Raspberry Pi/macOS:

```bash
./dashboard.sh validate
./dashboard.sh selftest
./dashboard.sh startservices
./dashboard.sh status
./dashboard.sh alllogs
```

Windows:

```powershell
.\dashboard.ps1 validate
.\dashboard.ps1 selftest
.\dashboard.ps1 startservices
.\dashboard.ps1 status
.\dashboard.ps1 alllogs
```

After hardware is connected, run `start`, follow `logs`, and verify one matching sample in local files, InfluxDB Data Explorer, and the Grafana starter dashboard.
