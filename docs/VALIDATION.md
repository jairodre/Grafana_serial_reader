# Validation report

Validation date: 2026-07-16 (America/Denver)

## 2026-12-02 update: `delimiter`, `plot: false`, `skip: true`

Tested on a copy of the project with all packages from `reader/requirements.txt`:

- 26 Python unit tests pass (18 existing plus 8 new): tab/auto/space separators,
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

Grafana dashboard `grafana/dashboards/serial-by-sensor.json` (“Serial Sensors by
Group”, UID `serial-sensor-groups`) was generated from `serial-overview.json`.
Checked here: valid JSON, unique UID, every datasource reference is
`influxdb-main`, panel repeat variable exists, and the original dashboard is
unchanged. Not yet checked in a running Grafana.

Not tested in this environment: Docker image rebuild and reader containers on a
Raspberry Pi, Grafana display, PowerShell launcher, and packaged reader binaries.
`tests/test_freshinstall.sh` and `tests/test_wipedatabase.sh` fail both before and
after this change because the repository has no `data/csv` directory.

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

Twelve reader tests ran in a temporary Python environment with all packages from `reader/requirements.txt`. They cover:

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
  reader/serial_reader.py reader/reader_manager.py \
  tests/test_reader.py tests/test_reader_manager.py

bash -n scripts/dashboard.sh scripts/package_reader_mac.sh \
  scripts/use_external_data.sh scripts/remove_external_data.sh \
  scripts/tools/scaffold_empty_project.sh tests/test_wipedatabase.sh tests/test_freshinstall.sh \
  tests/test_external_data_setup.sh tests/test_external_data_removal.sh

python3 -m json.tool grafana/dashboards/serial-overview.json
python3 -m json.tool grafana/dashboards/serial-by-sensor.json

# YAML/JSON parsing and the Grafana cross-file assertions were run with
# the dependency-backed validation interpreter described below.

# Manager tests have no optional ROOT dependency.
python3 -m unittest tests.test_reader_manager -v

# Reader tests require the project's pinned dependencies, including uproot.
python3 -m venv /tmp/lab-dashboard-test-venv
/tmp/lab-dashboard-test-venv/bin/python -m pip install -r reader/requirements.txt
/tmp/lab-dashboard-test-venv/bin/python -m unittest tests.test_reader_manager tests.test_reader -v
./tests/test_wipedatabase.sh
./tests/test_freshinstall.sh
./tests/test_external_data_setup.sh
./tests/test_external_data_removal.sh
```

## Required target-machine acceptance commands

Linux/Raspberry Pi/macOS:

```bash
./scripts/dashboard.sh validate
./scripts/dashboard.sh selftest
./scripts/dashboard.sh startservices
./scripts/dashboard.sh status
./scripts/dashboard.sh alllogs
```

Windows:

```powershell
.\scripts\dashboard.ps1 validate
.\scripts\dashboard.ps1 selftest
.\scripts\dashboard.ps1 startservices
.\scripts\dashboard.ps1 status
.\scripts\dashboard.ps1 alllogs
```

After hardware is connected, run `start`, follow `logs`, and verify one matching sample in local files, InfluxDB Data Explorer, and the Grafana starter dashboard.
