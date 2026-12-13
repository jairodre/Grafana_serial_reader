#!/usr/bin/env python3
"""Read flat numeric sensor lines, or poll a Thorlabs power meter, and write
CSV, ROOT, and InfluxDB in parallel."""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import queue
import re
import signal
import sys
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np
import uproot
import yaml


STOP_REQUESTED = False

# Time zone for the dates people read (file names, log files, guard events, metadata,
# the optional CSV column timestamp_local). None = UTC. Set from the reader's `timezone:`.
DISPLAY_TZ: Any = None
DISPLAY_TZ_NAME = ""

# Time columns of CSV files, from the reader's `csv_times:` setting (default ns only).
# Every row still gets its exact timestamp_ns internally (ROOT, InfluxDB); this only
# chooses what the CSV shows: ns, utc, and/or local (ISO dates with their offset).
CSV_TIME_COLUMNS = {"utc": "timestamp_utc", "ns": "timestamp_ns", "local": "timestamp_local"}
CSV_TIMES: tuple[str, ...] = ("ns",)
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def parse_csv_times(value: Any) -> tuple[str, ...]:
    """Any of ns, utc, local, e.g. `[ns]`, `[local]`, `[ns, utc, local]` (or "ns,local");
    always written in the order utc, ns, local."""
    items = value.split(",") if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)) or not items:
        raise ValueError("csv_times must be a list such as [ns], [local], or [ns, utc, local]")
    names = [str(item).strip().lower() for item in items]
    unknown = [name for name in names if name not in CSV_TIME_COLUMNS]
    if unknown:
        raise ValueError(f"csv_times has unknown column(s) {', '.join(unknown)}; use ns, utc, local")
    return tuple(name for name in CSV_TIME_COLUMNS if name in names)


def set_csv_times(value: Any) -> None:
    global CSV_TIMES
    CSV_TIMES = parse_csv_times(value)


def timestamp_ns(moment: datetime) -> int:
    """Exact UTC nanoseconds since 1970 (no floating-point rounding)."""
    return (moment - EPOCH) // timedelta(microseconds=1) * 1000


def csv_time_cells(moment: datetime) -> list[Any]:
    cells = {"utc": lambda: moment.isoformat(), "ns": lambda: timestamp_ns(moment),
             "local": lambda: local_time(moment).isoformat()}
    return [cells[name]() for name in CSV_TIMES]


def load_timezone(name: Any) -> Any:
    """A zoneinfo time zone such as America/Denver; error for an unknown name."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    text = str(name or "").strip()
    try:
        return ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(
            f"Unknown timezone {text!r}: use a name such as America/Denver, America/Chicago, "
            "Europe/Berlin, or UTC"
        ) from None


def set_display_timezone(name: Any) -> None:
    global DISPLAY_TZ, DISPLAY_TZ_NAME
    if name in (None, ""):
        DISPLAY_TZ, DISPLAY_TZ_NAME = None, ""
        return
    DISPLAY_TZ, DISPLAY_TZ_NAME = load_timezone(name), str(name).strip()


def local_time(moment: datetime) -> datetime:
    """`moment` in the display time zone (UTC when none is set)."""
    return moment.astimezone(DISPLAY_TZ or timezone.utc)


def file_stamp(moment: datetime | None = None) -> str:
    """Time in data file names: 20261205T035001_123456Z (UTC) or 20261204T205001_123456MST."""
    moment = moment or datetime.now(timezone.utc)
    if DISPLAY_TZ is None:
        return moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    local = local_time(moment)
    zone = re.sub(r"[^A-Za-z0-9+-]", "", local.tzname() or "") or local.strftime("%z")
    return local.strftime("%Y%m%dT%H%M%S_%f") + zone


@dataclass(frozen=True)
class Channel:
    sensor: str
    name: str
    unit: str
    dtype: str
    column: int = -1
    plot: bool = True
    grafana_unit: str = ""   # power meters: unit Grafana shows when it differs from the stored one

    @property
    def display_name(self) -> str:
        return f"{self.sensor}.{self.name}"

    @property
    def root_name(self) -> str:
        text = re.sub(r"[^A-Za-z0-9_]", "_", self.display_name)
        if text and text[0].isdigit():
            text = f"ch_{text}"
        return text or "channel"


def request_stop(signum: int, frame: Any) -> None:
    del signum, frame
    global STOP_REQUESTED
    STOP_REQUESTED = True


def should_stop(stop_file: str | None = None) -> bool:
    return STOP_REQUESTED or bool(stop_file and Path(stop_file).exists())


def load_pm1xx() -> Any:
    """Import the power-meter module that sits next to this file."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import pm1xx

    return pm1xx


def load_slots() -> Any:
    """Import the file-slot module that sits next to this file."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import slots

    return slots


def load_actions() -> Any:
    """Import the guards/actions module that sits next to this file."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import actions

    return actions


def guard_events_file(data_dir: Path, basename: str) -> Path:
    return data_dir / "csv" / f"{basename}_guard_events.csv"


def file_safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._") or "reader"


def guard_status_file(data_dir: Path, reader_name: str) -> Path:
    """Read by ./dashboard.sh guards: the current state of this reader's guards."""
    return data_dir / "logs" / f"{file_safe_name(reader_name)}_guards.json"


def start_guards(
    args: argparse.Namespace,
    channels: Sequence[Channel],
    influx_sink: "InfluxSink | None",
) -> Any:
    """Start the guards of this reader's sensors, or return None when it has none."""
    config_path = Path(args.config).resolve()
    with config_path.open("r", encoding="utf-8") as stream:
        full = yaml.safe_load(stream) or {}
    merged = load_selected_config(config_path, args.reader)
    if not any(isinstance(s, dict) and s.get("guards") for s in (merged.get("sensors") or {}).values()):
        return None
    actions_module = load_actions()
    project_root = Path(args.project_root).resolve()
    actions = actions_module.parse_actions(full.get("actions"), workdir=project_root)
    specs = actions_module.reader_guards(merged, actions)
    entries = []
    for spec in specs:
        index = next((i for i, c in enumerate(channels) if c.sensor == spec.sensor and c.name == spec.field), None)
        if index is None:
            continue
        channel = channels[index]
        factor, unit = 1.0, channel.unit
        if channel.grafana_unit:  # power meter field shown in mW/µW/...: limits use that unit
            unit, factor = load_pm1xx().power_unit(channel.grafana_unit)
        entries.append((spec, index, factor, unit))
    if not entries:
        return None
    secrets = actions_module.Secrets(project_root / ".env")
    for name, users in actions_module.needed_secrets([e[0] for e in entries]).items():
        if not secrets.has(name):
            print(f"[GUARD WARNING] {name} is not set in .env (used by {', '.join(users)}); "
                  f"run ./dashboard.sh secret {name}", flush=True)
    events_path = guard_events_file(Path(args.data_dir).resolve(), validate_basename(args.file))

    def on_event(event: Any) -> None:
        print(f"[GUARD] {event.text}", flush=True)
        events_path.parent.mkdir(parents=True, exist_ok=True)
        if events_path.exists():
            # Keep the columns of an existing file (one written before timezone: was set).
            with events_path.open("r", encoding="utf-8") as stream:
                with_local = "time_local" in stream.readline()
            header = None
        else:
            with_local = DISPLAY_TZ is not None
            header = ["time_utc", *(["time_local"] if with_local else []), "guard", "event", "value", "unit", "text"]
        with events_path.open("a", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            if header:
                writer.writerow(header)
            writer.writerow([event.time.isoformat(), *([local_time(event.time).isoformat()] if with_local else []),
                             event.guard, event.event,
                             "" if not math.isfinite(event.value) else f"{event.value:.9g}", event.unit, event.text])
        if influx_sink is not None:
            influx_sink.write_event(event.time, event.guard, event.event, event.text, event.value)

    for spec, _, _, unit in entries:
        what = ", ".join(a.name for a in spec.actions)
        clear = "" if spec.clear == spec.limit else f", normal at {spec.clear:g}"
        print(f"  Guard:       {spec.sensor}.{spec.field} {spec.direction} {spec.limit:g} {unit} "
              f"for {spec.for_seconds:g} s{clear} -> {what}{' (dry run)' if spec.dry_run else ''}")
    status_path = guard_status_file(Path(args.data_dir).resolve(), str(args.reader or args.file))
    print(f"  Guard events: {events_path}")
    print(f"  Guard status: {status_path} (./dashboard.sh guards)")
    return actions_module.GuardRunner(str(args.reader or ""), entries, secrets, on_event,
                                      status_path=status_path, display_tz=DISPLAY_TZ)


def grafana_units_metadata(channels: Sequence[Channel]) -> dict[str, str]:
    """Metadata entry naming the power fields Grafana shows in another unit than the files."""
    shown = [f"{c.display_name} [{c.grafana_unit}]" for c in channels if c.plot and c.grafana_unit]
    return {"grafana_display_units": ",".join(shown)} if shown else {}


def is_power_meter(config: dict[str, Any]) -> bool:
    """A reader with a `pm1xx:` block polls a Thorlabs power meter instead of a serial line."""
    return "pm1xx" in config


def load_selected_config(config_path: Path, reader_name: str | None = None) -> dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as stream:
        config = yaml.safe_load(stream)

    if not isinstance(config, dict):
        raise ValueError("Configuration must be a YAML mapping")
    if isinstance(config.get("readers"), dict):
        if not reader_name:
            raise ValueError("--reader is required when --config contains multiple readers")
        selected = config["readers"].get(reader_name)
        if not isinstance(selected, dict):
            raise ValueError(f"Reader '{reader_name}' was not found in {config_path}")
        defaults = config.get("defaults", {}) or {}
        if not isinstance(defaults, dict):
            raise ValueError("Configuration defaults must be a mapping")
        merged = {**defaults, **selected}
        if is_power_meter(merged) and "sensors" not in merged:
            merged["sensors"] = load_pm1xx().default_sensors()
        return merged
    return config


def field_flag(field: dict[str, Any], key: str, default: bool, label: str) -> bool:
    value = field.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{label} '{key}' must be true or false")
    return value


def load_layout(
    config_path: Path, reader_name: str | None = None
) -> tuple[list[Channel], int]:
    """Return the saved channels and the number of values in each line.

    Every field of every sensor is one column, in YAML order. Columns of a
    disabled sensor and fields with ``skip: true`` are counted but not saved.
    Fields with ``plot: false`` are saved to CSV/ROOT but not sent to InfluxDB.
    """
    config = load_selected_config(config_path, reader_name)

    if not isinstance(config.get("sensors"), dict):
        raise ValueError("Selected reader must contain a 'sensors' mapping")

    channels: list[Channel] = []
    used_root_names: set[str] = {"timestamp_ns"}
    column = 0

    for sensor_name, sensor_config in config["sensors"].items():
        if not isinstance(sensor_config, dict):
            continue
        sensor_enabled = bool(sensor_config.get("enabled", False))

        fields = sensor_config.get("fields", [])
        if not isinstance(fields, list):
            raise ValueError(f"Sensor '{sensor_name}' fields must be a list")

        declared = int(sensor_config.get("channels", len(fields)))
        if declared != len(fields):
            raise ValueError(
                f"Sensor '{sensor_name}' declares {declared} channels but defines "
                f"{len(fields)} fields"
            )

        for index, field in enumerate(fields):
            if not isinstance(field, dict):
                raise ValueError(f"Sensor '{sensor_name}' field {index} must be a mapping")
            name = str(field.get("name", f"CH{index}"))
            label = f"{sensor_name}.{name}"
            skip = field_flag(field, "skip", False, label)
            plot = field_flag(field, "plot", True, label)
            this_column = column
            column += 1
            if skip or not sensor_enabled:
                continue
            channel = Channel(
                sensor=str(sensor_name),
                name=name,
                unit=str(field.get("unit", "")),
                dtype=str(field.get("type", "float")).lower(),
                column=this_column,
                plot=plot,
            )
            if channel.dtype not in {"float", "int"}:
                raise ValueError(
                    f"Unsupported type '{channel.dtype}' for {channel.display_name}; "
                    "use float or int"
                )
            if channel.root_name in used_root_names:
                raise ValueError(f"Duplicate ROOT branch name: {channel.root_name}")
            used_root_names.add(channel.root_name)
            channels.append(channel)

    if not channels:
        raise ValueError(
            "No enabled sensor channels were found (each sensor needs enabled: true "
            "and at least one field without skip: true)"
        )
    if is_power_meter(config):
        pm1xx = load_pm1xx()
        for index, channel in enumerate(channels):
            if pm1xx.quantity_of(channel.name) is None:
                raise ValueError(f"Power-meter field {channel.display_name} {pm1xx.FIELD_NAME_RULE}")
            if channel.dtype != "float":
                raise ValueError(f"Power-meter field {channel.display_name} must not set type: int")
            if pm1xx.quantity_of(channel.name) == "power":
                try:
                    label, _ = pm1xx.power_unit(channel.unit)
                except ValueError as error:
                    raise ValueError(f"Power-meter field {channel.display_name} {error}") from None
                # Files and InfluxDB keep the meter's watts; the unit is applied in Grafana.
                channels[index] = replace(channel, unit="W", grafana_unit="" if label == "W" else label)
    return channels, column


def load_channels(config_path: Path, reader_name: str | None = None) -> list[Channel]:
    """Return only the saved channels; see load_layout for the full line width."""
    return load_layout(config_path, reader_name)[0]


DELIMITER_NAMES = {
    "comma": ",",
    "tab": "\t",
    "semicolon": ";",
    "space": " ",
    "whitespace": " ",
    "auto": "auto",
}


def resolve_delimiter(value: object) -> str:
    """Return ',', tab, ';', ' ' (any whitespace), 'auto', or one symbol."""
    text = "," if value is None else str(value)
    if text in {"\t", " "}:
        return text
    if text == "\\t":
        return "\t"
    key = text.strip().lower()
    if key in DELIMITER_NAMES:
        return DELIMITER_NAMES[key]
    if len(key) == 1 and not key.isalnum() and key not in ".+-":
        return key
    raise ValueError(
        f"delimiter {text!r} is not supported; use comma, tab, semicolon, "
        "space, auto, or one symbol such as |"
    )


def split_fields(line: str, delimiter: str) -> list[str]:
    """Split one data line; 'auto' picks tab, comma, semicolon, then spaces."""
    line = line.strip()
    if delimiter == "auto":
        delimiter = next((d for d in ("\t", ",", ";") if d in line), " ")
    if delimiter == " ":
        return line.split()
    return [part.strip() for part in line.split(delimiter)]


def parse_csv_line(
    line: str,
    channels: Sequence[Channel],
    delimiter: str = ",",
    allow_leading_column: bool = False,
    columns: int | None = None,
) -> list[int | float]:
    """Return the saved values of one line.

    ``columns`` is the total number of values per line, including skipped ones
    (from load_layout). When omitted, every value in the line is a channel.
    """
    parts = split_fields(line, delimiter)
    expected = len(channels) if columns is None else columns
    if allow_leading_column and len(parts) == expected + 1:
        parts = parts[1:]
    if len(parts) != expected:
        skipped = expected - len(channels)
        detail = f" ({len(channels)} saved + {skipped} skipped)" if skipped else ""
        raise ValueError(f"expected {expected} values{detail}, received {len(parts)}")

    values: list[int | float] = []
    for position, channel in enumerate(channels):
        index = channel.column if columns is not None and channel.column >= 0 else position
        text = parts[index]
        number = float(text)
        if not math.isfinite(number):
            raise ValueError(f"{channel.display_name} is not finite: {text!r}")
        if channel.dtype == "int":
            if not number.is_integer():
                raise ValueError(f"{channel.display_name} expected an integer, got {text!r}")
            values.append(int(number))
        else:
            values.append(number)
    return values


def effective_delimiter(args: argparse.Namespace) -> str:
    """Command line wins; otherwise use the reader's 'delimiter' in readers.yaml."""
    if args.delimiter is not None:
        return resolve_delimiter(args.delimiter)
    config = load_selected_config(Path(args.config).resolve(), args.reader)
    return resolve_delimiter(config.get("delimiter", ","))


def configured_sample_line(
    config_path: Path,
    channels: Sequence[Channel],
    reader_name: str | None = None,
    columns: int | None = None,
    delimiter: str = ",",
) -> str:
    config = load_selected_config(config_path, reader_name)
    sample = config.get("sample_line")
    if sample is None:
        joiner = "," if delimiter == "auto" else delimiter
        return joiner.join("0" for _ in range(len(channels) if columns is None else columns))
    if not isinstance(sample, str):
        raise ValueError("sample_line must be a quoted string")
    return sample


def validate_basename(value: str) -> str:
    basename = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", basename) or basename in {".", ".."}:
        raise ValueError(
            "--file must use only letters, numbers, dot, underscore, or dash and may not be a path"
        )
    return basename


def utc_stamp() -> str:
    return file_stamp()


class CsvSink:
    def __init__(
        self,
        directory: Path,
        basename: str,
        channels: Sequence[Channel],
        session_stamp: str | None = None,
    ) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / f"{basename}_{session_stamp or utc_stamp()}.csv"
        self._stream = self.path.open("x", newline="", encoding="utf-8")
        self._writer = csv.writer(self._stream)
        self._writer.writerow(csv_header(channels))
        self._stream.flush()

    def write(self, timestamp: datetime, values: Sequence[int | float]) -> None:
        self._writer.writerow([*csv_time_cells(timestamp), *values])
        self._stream.flush()

    def close(self) -> None:
        self._stream.close()


def csv_header(channels: Sequence[Channel]) -> list[str]:
    return [CSV_TIME_COLUMNS[name] for name in CSV_TIMES] + [channel.display_name for channel in channels]


def csv_line(cells: Sequence[Any]) -> str:
    """One CSV line exactly as csv.writer writes it, without the line ending."""
    buffer = io.StringIO()
    csv.writer(buffer).writerow(cells)
    return buffer.getvalue().rstrip("\r\n")


def lock_exclusive(stream: Any, path: Path) -> None:
    """Stop when another process already writes this file (two writers would mix rows)."""
    try:
        if os.name == "nt":
            import msvcrt

            position = stream.tell()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            stream.seek(position)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        stream.close()
        raise RuntimeError(
            f"{path} is already being written by another reader process; stop the other one "
            "(for example a reader started by hand next to the running dashboard)"
        ) from None


def repair_last_line(path: Path) -> int:
    """Cut off an incomplete last line (crash or power cut while writing). Returns bytes removed."""
    size = path.stat().st_size
    if size == 0:
        return 0
    with path.open("rb") as stream:
        stream.seek(max(0, size - 65536))
        tail = stream.read()
    if tail.endswith(b"\n"):
        return 0
    cut = tail.rfind(b"\n")
    keep = (size - len(tail) + cut + 1) if cut >= 0 else 0
    os.truncate(path, keep)
    return size - keep


class SlotCsvSink:
    """CSV file of one fixed slot: <basename>_<slot>.csv, appended to across restarts.

    An existing file is used only when its header is exactly the same (same fields,
    same timestamp columns); otherwise <basename>_<slot>_2.csv and so on. An
    incomplete last line is removed before appending, and the file is locked so a
    second process cannot write into it at the same time.
    """

    def __init__(self, directory: Path, basename: str, channels: Sequence[Channel], label: str) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        header = csv_line(csv_header(channels))
        self.appended = False
        self.repaired = 0
        number = 1
        while True:
            name = f"{basename}_{label}.csv" if number == 1 else f"{basename}_{label}_{number}.csv"
            path = directory / name
            if not path.exists():
                stream = path.open("x", newline="", encoding="utf-8")
                lock_exclusive(stream, path)
                stream.write(header + "\r\n")
                stream.flush()
                break
            with path.open("r", newline="", encoding="utf-8") as existing:
                first = existing.readline().rstrip("\r\n")
            if first == header:
                stream = path.open("a", newline="", encoding="utf-8")
                lock_exclusive(stream, path)
                self.repaired = repair_last_line(path)
                self.appended = True
                break
            number += 1
        self.path = path
        self._stream = stream
        self._writer = csv.writer(self._stream)

    def write(self, timestamp: datetime, values: Sequence[int | float]) -> None:
        self._writer.writerow([*csv_time_cells(timestamp), *values])
        self._stream.flush()

    def close(self) -> None:
        self._stream.close()


class RootSink:
    """Write one wide TTree entry per valid serial line."""

    def __init__(
        self,
        directory: Path,
        basename: str,
        channels: Sequence[Channel],
        batch_size: int = 64,
        session_stamp: str | None = None,
        extra_metadata: dict[str, str] | None = None,
        path: Path | None = None,
        slot_info: dict[str, str] | None = None,
    ) -> None:
        if batch_size < 1:
            raise ValueError("ROOT batch size must be at least 1")
        self.path = path or directory / f"{basename}_{session_stamp or utc_stamp()}.root"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.channels = list(channels)
        self.batch_size = batch_size
        self._buffer: dict[str, list[int | float]] = {"timestamp_ns": []}
        branch_types: dict[str, Any] = {"timestamp_ns": np.int64}
        for channel in self.channels:
            branch_types[channel.root_name] = np.int64 if channel.dtype == "int" else np.float64
            self._buffer[channel.root_name] = []

        self._file = uproot.recreate(self.path)
        self._tree = self._file.mktree("sensor_data", branch_types)
        self._file["metadata"] = json.dumps(
            {
                "schema_version": 1,
                "tree": "sensor_data",
                "channels": [
                    {
                        "sensor": channel.sensor,
                        "name": channel.name,
                        "unit": channel.unit,
                        "type": channel.dtype,
                        "branch": channel.root_name,
                        "column": channel.column,
                        "plot": channel.plot,
                    }
                    for channel in self.channels
                ],
                **({"instrument": extra_metadata} if extra_metadata else {}),
                **({"slot": slot_info} if slot_info else {}),
            },
            indent=2,
        )

    def write(self, timestamp: datetime, values: Sequence[int | float]) -> None:
        self._buffer["timestamp_ns"].append(timestamp_ns(timestamp))
        for channel, value in zip(self.channels, values):
            self._buffer[channel.root_name].append(value)
        if len(self._buffer["timestamp_ns"]) >= self.batch_size:
            self.flush()

    def flush(self) -> None:
        if not self._buffer["timestamp_ns"]:
            return
        arrays: dict[str, np.ndarray] = {
            "timestamp_ns": np.asarray(self._buffer["timestamp_ns"], dtype=np.int64)
        }
        for channel in self.channels:
            dtype = np.int64 if channel.dtype == "int" else np.float64
            arrays[channel.root_name] = np.asarray(self._buffer[channel.root_name], dtype=dtype)
        self._tree.extend(arrays)
        for values in self._buffer.values():
            values.clear()

    def close(self) -> None:
        self.flush()
        self._file.close()


class InfluxSink:
    def __init__(
        self,
        *,
        url: str,
        token: str,
        org: str,
        bucket: str,
        measurement: str,
        setup: str,
        channels: Sequence[Channel],
        queue_size: int = 1000,
    ) -> None:
        from influxdb_client import InfluxDBClient, Point
        from influxdb_client.client.write_api import SYNCHRONOUS

        self._Point = Point
        if queue_size < 1:
            raise ValueError("InfluxDB queue size must be at least 1")
        self._client = InfluxDBClient(url=url, token=token, org=org, timeout=2_000)
        self._write_api = self._client.write_api(write_options=SYNCHRONOUS)
        self.org = org
        self.bucket = bucket
        self.measurement = measurement
        self.setup = setup
        self.channels = list(channels)
        self._queue: queue.Queue[tuple[datetime, tuple[int | float, ...]]] = queue.Queue(
            maxsize=queue_size
        )
        self._stop = threading.Event()
        self._last_error = 0.0
        self._last_drop_notice = 0.0
        self._dropped = 0
        self._thread = threading.Thread(
            target=self._worker, name="influx-writer", daemon=True
        )
        self._thread.start()

    def write(self, timestamp: datetime, values: Sequence[int | float]) -> None:
        if not any(channel.plot for channel in self.channels):
            return
        try:
            self._queue.put_nowait((timestamp, tuple(values)))
        except queue.Full:
            self._dropped += 1
            now = time.monotonic()
            if now - self._last_drop_notice >= 10:
                print(
                    f"[INFLUX QUEUE FULL] dropped {self._dropped} database sample(s); "
                    "CSV/ROOT logging continues",
                    flush=True,
                )
                self._last_drop_notice = now

    def _write_now(self, timestamp: datetime, values: Sequence[int | float]) -> None:
        points = []
        for channel, value in zip(self.channels, values):
            if not channel.plot or not math.isfinite(float(value)):
                continue
            points.append(
                self._Point(self.measurement)
                .tag("setup", self.setup)
                .tag("sensor", channel.sensor)
                .tag("channel", channel.name)
                .tag("unit", channel.unit)
                .field("value", float(value))
                .time(timestamp)
            )
        if points:
            self._write_api.write(bucket=self.bucket, org=self.org, record=points)

    def write_event(self, timestamp: datetime, guard: str, event: str, text: str, value: float) -> None:
        """A guard event, as measurement guard_events (shown as markers on the dashboards)."""
        point = (
            self._Point("guard_events")
            .tag("setup", self.setup)
            .tag("guard", guard)
            .tag("event", event)
            .field("text", text)
            .time(timestamp)
        )
        if math.isfinite(float(value)):
            point = point.field("value", float(value))
        try:
            self._write_api.write(bucket=self.bucket, org=self.org, record=point)
        except Exception as error:
            print(f"[INFLUX ERROR] guard event not stored: {error}", flush=True)

    def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                timestamp, values = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self._write_now(timestamp, values)
            except Exception as error:
                now = time.monotonic()
                if now - self._last_error >= 10:
                    print(
                        f"[INFLUX ERROR] {error}; this sample remains in CSV/ROOT",
                        flush=True,
                    )
                    self._last_error = now
            finally:
                self._queue.task_done()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        pending = self._queue.qsize()
        if pending:
            print(
                f"[INFLUX] {pending} queued database sample(s) were not sent; "
                "local CSV/ROOT files are unaffected",
                flush=True,
            )
        self._write_api.close()
        self._client.close()


def looks_like_status_message(line: str) -> bool:
    return bool(re.search(r"[A-Za-z]", line))


def validate_environment(bucket_arg: str | None) -> tuple[str, str, str, str]:
    url = os.getenv("INFLUX_URL", "http://localhost:8086")
    token = os.getenv("INFLUX_TOKEN", "")
    org = os.getenv("INFLUX_ORG", "")
    bucket = bucket_arg or os.getenv("INFLUX_BUCKET", "")
    missing = [name for name, value in {
        "INFLUX_TOKEN": token,
        "INFLUX_ORG": org,
        "INFLUX_BUCKET/--bucket": bucket,
    }.items() if not value]
    if missing:
        raise RuntimeError("Missing InfluxDB configuration: " + ", ".join(missing))
    return url, token, org, bucket


def parse_outputs(text: str) -> set[str]:
    outputs = {item.strip().lower() for item in text.split(",") if item.strip()}
    unsupported = outputs - {"csv", "root"}
    if unsupported:
        raise ValueError(
            "Unsupported saved-file output(s): " + ", ".join(sorted(unsupported))
        )
    if not outputs:
        raise ValueError("Select at least one saved-file output: csv, root, or csv,root")
    return outputs


def resolve_rotation(args: argparse.Namespace) -> tuple[Any, Any]:
    """CSV and ROOT rotation periods: --csv-rotate/--root-rotate (12h, 2d, 1w, month),
    else the older --csv-rotate-hours/--root-rotate-hours/--rotate-hours, else 1d."""
    slots = load_slots()
    result = []
    for kind in ("csv", "root"):
        text = getattr(args, f"{kind}_rotate")
        hours = getattr(args, f"{kind}_rotate_hours")
        if text is not None:
            result.append(slots.parse_period(text, f"--{kind}-rotate"))
        elif hours is not None:
            result.append(slots.parse_period(hours, f"--{kind}-rotate-hours"))
        elif args.rotate_hours is not None:
            result.append(slots.parse_period(args.rotate_hours, "--rotate-hours"))
        else:
            result.append(slots.parse_period(slots.DEFAULT_PERIOD))
    return result[0], result[1]


def write_metadata_file(data_path: Path, metadata: dict[str, str], append_run: bool = False) -> Path:
    """Write <data file stem>_metadata.csv next to a data file (key,value rows).

    With `append_run` (file slots), a file that already exists gets one more block
    for this run, so the settings of earlier runs in the same slot are kept."""
    path = data_path.with_name(f"{data_path.stem}_metadata.csv")
    if append_run and path.exists():
        started = datetime.now(timezone.utc)
        with path.open("a", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(["run_started_utc", started.isoformat()])
            if DISPLAY_TZ is not None:
                writer.writerow(["run_started_local", local_time(started).isoformat()])
            for key, value in metadata.items():
                writer.writerow([key, value])
        return path
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["key", "value"])
        writer.writerow(["data_file", data_path.name])
        started = datetime.now(timezone.utc)
        writer.writerow(["file_started_utc", started.isoformat()])
        if DISPLAY_TZ is not None:
            writer.writerow(["file_started_local", local_time(started).isoformat()])
            writer.writerow(["timezone", DISPLAY_TZ_NAME])
        for key, value in metadata.items():
            writer.writerow([key, value])
    return path


def append_metadata(path: Path, key: str, value: str) -> None:
    with path.open("a", newline="", encoding="utf-8") as stream:
        csv.writer(stream).writerow([key, value])


class Outputs:
    """The selected CSV/ROOT files plus InfluxDB, with rotation.

    When `metadata` is given (power-meter readers), every new data file gets a
    <file>_metadata.csv next to it: beside the CSV file, or beside the ROOT file
    when CSV is not selected. ROOT files also carry it inside their metadata.

    With `file_slots` (the default for readers), files follow fixed slots of the
    local calendar instead of the start time of each run:
      * slots start at 00:00 on the 1st of each month and last the rotation hours
        (0 = one slot per month); the last slot of a month ends on the next 1st;
      * every row goes to the slot of its own timestamp;
      * CSV: one file per slot, <basename>_<slot>.csv, appended to across restarts;
      * ROOT: never appended; every run writes a piece into data/root/<day>/, and the
        pieces of an ended slot are merged in the background into
        data/root/<basename>_<slot>.root, then deleted (only after a read-back check).
    `file_slots=False` keeps the older behaviour: new files at every start, rotated
    by elapsed run time.
    """

    def __init__(
        self,
        *,
        data_dir: Path,
        basename: str,
        channels: Sequence[Channel],
        outputs: set[str],
        root_batch_size: int,
        csv_rotate: Any,
        root_rotate: Any,
        influx_sink: "InfluxSink | None",
        metadata: dict[str, str] | None = None,
        file_slots: bool = False,
        now: datetime | None = None,
        merge: bool = True,
        clock: Any = None,
    ) -> None:
        self.data_dir = data_dir
        self.basename = basename
        self.channels = list(channels)
        self.outputs = set(outputs)
        self.root_batch_size = root_batch_size
        self.slots = load_slots()
        self.csv_rotate = self.slots.parse_period(csv_rotate, "csv_rotate")   # 12h, 2d, 1w, month
        self.root_rotate = self.slots.parse_period(root_rotate, "root_rotate")
        self.influx_sink = influx_sink
        self.metadata = metadata
        self.metadata_path: Path | None = None
        self.csv_sink: CsvSink | SlotCsvSink | None = None
        self.root_sink: RootSink | None = None
        self.file_slots = file_slots
        self.csv_slot: Any = None
        self.root_slot: Any = None
        self._backwards_warned = False
        self._merge_enabled = merge
        self._merge_stop = threading.Event()
        self._merge_wake = threading.Event()
        self._merge_lock = threading.Lock()
        self._merge_thread: threading.Thread | None = None
        self._clock = clock or (lambda: datetime.now(timezone.utc))   # tests pass a simulated clock
        start = now or self._clock()
        try:
            if "csv" in self.outputs:
                self.csv_sink = self._open_csv(start)
            if "root" in self.outputs:
                self.root_sink = self._open_root(start)
        except Exception:
            self.close()
            raise
        mono = time.monotonic()
        # file_slots=False: rotation after that much running time (month = never)
        self.csv_next = (mono + self.csv_rotate.hours * 3600
                         if self.csv_sink and self.csv_rotate.hours > 0 and not file_slots else None)
        self.root_next = (mono + self.root_rotate.hours * 3600
                          if self.root_sink and self.root_rotate.hours > 0 and not file_slots else None)
        if self.file_slots and self.root_sink is not None:
            self._request_merge()

    # -- opening files -------------------------------------------------------

    def _open_csv(self, moment: datetime | None = None) -> CsvSink | SlotCsvSink:
        if not self.file_slots:
            sink: CsvSink | SlotCsvSink = CsvSink(self.data_dir / "csv", self.basename, self.channels)
            if self.metadata is not None:
                self.metadata_path = write_metadata_file(sink.path, self.metadata)
            return sink
        self.csv_slot = self.slots.slot_for(moment, self.csv_rotate, DISPLAY_TZ)
        sink = SlotCsvSink(self.data_dir / "csv", self.basename, self.channels, self.csv_slot.label)
        if sink.repaired:
            print(f"[FILES] {sink.path.name}: removed an incomplete last line ({sink.repaired} bytes, "
                  "left by a crash or power cut)", flush=True)
        if self.metadata is not None:
            self.metadata_path = write_metadata_file(sink.path, self.metadata, append_run=True)
        return sink

    def _slot_info(self, slot: Any) -> dict[str, str]:
        return {
            "label": slot.label,
            "span": slot.span,
            "start_local": slot.start_wall.isoformat(),
            "end_local": slot.end_wall.isoformat(),
            "start_utc": slot.start_utc.isoformat(),
            "end_utc": slot.end_utc.isoformat(),
            "timezone": DISPLAY_TZ_NAME or "UTC",
        }

    def _open_root(self, moment: datetime | None = None) -> RootSink:
        if not self.file_slots:
            sink = RootSink(
                self.data_dir / "root",
                self.basename,
                self.channels,
                batch_size=self.root_batch_size,
                extra_metadata=self.metadata,
            )
            if self.metadata is not None and "csv" not in self.outputs:
                self.metadata_path = write_metadata_file(sink.path, self.metadata)
            return sink
        moment = moment or datetime.now(timezone.utc)
        self.root_slot = self.slots.slot_for(moment, self.root_rotate, DISPLAY_TZ)
        day = self.slots.wall_time(moment, DISPLAY_TZ).strftime("%Y-%m-%d")
        root_dir = self.data_dir / "root"
        path = self.slots.piece_path(root_dir, self.basename, self.root_slot, file_stamp(moment), day)
        while path.exists():   # two pieces in the same microsecond: never overwrite
            path = path.with_name(path.stem + "x.root")
        sink = RootSink(
            root_dir,
            self.basename,
            self.channels,
            batch_size=self.root_batch_size,
            extra_metadata=self.metadata,
            path=path,
            slot_info=self._slot_info(self.root_slot),
        )
        if self.metadata is not None and "csv" not in self.outputs:
            merged_name = root_dir / f"{self.basename}_{self.root_slot.label}.root"
            self.metadata_path = write_metadata_file(merged_name, self.metadata, append_run=True)
        return sink

    # -- background merge ----------------------------------------------------

    def _request_merge(self) -> None:
        if not self._merge_enabled:
            return
        with self._merge_lock:
            self._merge_wake.set()
            if self._merge_thread is None or not self._merge_thread.is_alive():
                self._merge_thread = threading.Thread(target=self._merge_loop, name="root-merge", daemon=True)
                self._merge_thread.start()

    def _merge_loop(self) -> None:
        root_dir = self.data_dir / "root"
        first = True
        while not self._merge_stop.is_set():
            with self._merge_lock:
                if not self._merge_wake.is_set():
                    return
                self._merge_wake.clear()
                open_piece = [self.root_sink.path] if self.root_sink is not None else []
            try:
                if first:
                    for path in self.slots.remove_stale_temporaries(root_dir, self.basename):
                        print(f"[FILES] removed {path.name}, left by a merge that was interrupted", flush=True)
                    first = False
                now_wall = self.slots.wall_time(self._clock(), DISPLAY_TZ)
                self.slots.merge_closed_slots(
                    root_dir, self.basename, now_wall, open_piece, self._merge_stop,
                    lambda text: print(text, flush=True),
                )
            except self.slots.MergeAborted:
                print("[FILES] merge stopped by shutdown; the pieces stay and are merged at the next start",
                      flush=True)
                return
            except Exception as error:  # never let a merge problem stop data taking
                print(f"[FILES] merge problem: {error}; the pieces stay and are retried later", flush=True)

    def wait_for_merge(self, timeout: float | None = None) -> None:
        """Tests and tools: wait until the background merge has finished."""
        thread = self._merge_thread
        if thread is not None:
            thread.join(timeout)

    # -- writing -------------------------------------------------------------

    def note(self, key: str, value: str) -> None:
        """Add one line (such as reconnected_utc) to the current metadata file."""
        if self.metadata_path is not None:
            append_metadata(self.metadata_path, key, value)

    def describe(self) -> None:
        print(f"  Saved files: {','.join(sorted(self.outputs))}")
        if self.csv_sink:
            extra = " (appending)" if getattr(self.csv_sink, "appended", False) else ""
            print(f"  CSV:         {self.csv_sink.path}{extra}")
        if self.root_sink:
            print(f"  ROOT:        {self.root_sink.path}")
        if self.metadata_path:
            print(f"  Metadata:    {self.metadata_path}")
        if self.file_slots:
            zone = DISPLAY_TZ_NAME or "UTC"
            for name, slot, period in (("CSV", self.csv_slot, self.csv_rotate),
                                       ("ROOT", self.root_slot, self.root_rotate)):
                if slot is None:
                    continue
                anchor = {"month": "calendar months", "w": "from Monday 00:00"}.get(
                    period.unit, "from the 1st 00:00")
                print(f"  {name + ' slots:':<13}{period.text}, {anchor} ({zone}); "
                      f"this one {slot.label}: {slot.start_wall:%Y-%m-%d %H:%M} to {slot.end_wall:%Y-%m-%d %H:%M}")
            if self.root_sink:
                print(f"  ROOT pieces are merged into {self.data_dir / 'root'}/{self.basename}_<slot>.root "
                      "when their slot ends")
            return
        if self.csv_sink:
            print("  CSV rotation: " + ("disabled" if self.csv_rotate.hours == 0 else f"{self.csv_rotate.hours} h of running"))
        if self.root_sink:
            print("  ROOT rotation: " + ("disabled" if self.root_rotate.hours == 0 else f"{self.root_rotate.hours} h of running"))

    def _check_slots(self, timestamp: datetime) -> None:
        for kind in ("csv", "root"):
            slot = self.csv_slot if kind == "csv" else self.root_slot
            sink = self.csv_sink if kind == "csv" else self.root_sink
            if slot is None or sink is None or slot.contains(timestamp):
                continue
            if timestamp < slot.start_utc:
                if not self._backwards_warned:
                    print(f"[FILES] the clock went back before the current slot ({slot.label}); rows stay in "
                          "the current files", flush=True)
                    self._backwards_warned = True
                continue
            if kind == "csv":
                sink.close()
                self.csv_sink = None
                self.csv_sink = self._open_csv(timestamp)
                print(f"[FILES] new CSV slot {self.csv_slot.label}: {self.csv_sink.path}", flush=True)
            else:
                with self._merge_lock:
                    sink.close()
                    self.root_sink = None
                    self.root_sink = self._open_root(timestamp)
                print(f"[FILES] new ROOT slot {self.root_slot.label}: {self.root_sink.path}", flush=True)
                self._request_merge()

    def write(self, timestamp: datetime, values: Sequence[int | float]) -> None:
        if self.file_slots:
            self._check_slots(timestamp)
        else:
            now = time.monotonic()
            if self.csv_sink is not None and self.csv_next is not None and now >= self.csv_next:
                self.csv_sink.close()
                self.csv_sink = None
                self.csv_sink = self._open_csv()
                self.csv_next = now + self.csv_rotate.hours * 3600
                print(f"Rotated CSV:  {self.csv_sink.path}", flush=True)
            if self.root_sink is not None and self.root_next is not None and now >= self.root_next:
                self.root_sink.close()
                self.root_sink = None
                self.root_sink = self._open_root()
                self.root_next = now + self.root_rotate.hours * 3600
                print(f"Rotated ROOT: {self.root_sink.path}", flush=True)
        if self.csv_sink:
            self.csv_sink.write(timestamp, values)
        if self.root_sink:
            self.root_sink.write(timestamp, values)
        if self.influx_sink:
            self.influx_sink.write(timestamp, values)

    def close(self, merge_wait: float = 3.0) -> None:
        # A merge in progress is aborted quickly: its pieces stay and are merged at the next start.
        self._merge_stop.set()
        thread = self._merge_thread
        if thread is not None and thread.is_alive():
            thread.join(merge_wait)
        try:
            if self.root_sink:
                self.root_sink.close()
        finally:
            try:
                if self.csv_sink:
                    self.csv_sink.close()
            finally:
                if self.influx_sink:
                    self.influx_sink.close()


def run_reader(args: argparse.Namespace) -> int:
    config = load_selected_config(Path(args.config).resolve(), args.reader)
    if is_power_meter(config):
        return run_power_meter_reader(args, config)

    import serial

    channels, columns = load_layout(Path(args.config).resolve(), args.reader)
    outputs = parse_outputs(args.outputs)
    basename = validate_basename(args.file)
    delimiter = effective_delimiter(args)
    csv_rotate, root_rotate = resolve_rotation(args)
    if args.device_reset_seconds < 0:
        raise ValueError("--device-reset-seconds may not be negative")
    influx_url, influx_token, influx_org, influx_bucket = validate_environment(args.bucket)
    influx_sink = InfluxSink(
        url=influx_url,
        token=influx_token,
        org=influx_org,
        bucket=influx_bucket,
        measurement=args.measurement,
        setup=args.setup,
        channels=channels,
        queue_size=args.influx_queue_size,
    )
    files = Outputs(
        data_dir=Path(args.data_dir).resolve(),
        basename=basename,
        channels=channels,
        outputs=outputs,
        root_batch_size=args.root_batch_size,
        csv_rotate=csv_rotate,
        root_rotate=root_rotate,
        influx_sink=influx_sink,
        file_slots=not args.no_file_slots,
    )

    print("Serial sensor reader")
    print(f"  Serial:      {args.serial} @ {args.baudrate}")
    print(
        f"  Values/line: {columns} ({len(channels)} saved, "
        f"{columns - len(channels)} skipped)"
    )
    print(
        f"  To Grafana:  {sum(channel.plot for channel in channels)} of "
        f"{len(channels)} saved values"
    )
    print(f"  Delimiter:   {delimiter!r}")
    files.describe()
    print(f"  InfluxDB:    {influx_url} / {influx_bucket}")
    print(f"  Measurement: {args.measurement}")
    guards = start_guards(args, channels, influx_sink)

    valid = 0
    invalid = 0
    last_status = time.monotonic()
    try:
        while not should_stop(args.stop_file):
            try:
                print(f"Opening {args.serial}...")
                with serial.Serial(args.serial, args.baudrate, timeout=1) as port:
                    time.sleep(args.device_reset_seconds)
                    port.reset_input_buffer()
                    print("Serial port opened.")
                    while not should_stop(args.stop_file):
                        raw = port.readline()
                        if not raw:
                            continue
                        line = raw.decode("utf-8", errors="ignore").strip()
                        if not line:
                            continue
                        try:
                            values = parse_csv_line(
                                line,
                                channels,
                                delimiter=delimiter,
                                allow_leading_column=args.allow_leading_column,
                                columns=columns,
                            )
                        except ValueError as error:
                            if looks_like_status_message(line):
                                print(f"[MESSAGE] {line}")
                            else:
                                invalid += 1
                                print(f"[IGNORED] {line} ({error})")
                            continue

                        timestamp = datetime.now(timezone.utc)
                        files.write(timestamp, values)
                        if guards is not None:
                            guards.update(values)
                        valid += 1
                        if time.monotonic() - last_status >= args.status_seconds:
                            print(f"[{local_time(timestamp).isoformat()}] valid={valid}, invalid={invalid}")
                            last_status = time.monotonic()
            except serial.SerialException as error:
                print(f"[SERIAL ERROR] {error}; retrying in {args.reconnect_seconds}s")
                time.sleep(args.reconnect_seconds)
    finally:
        if guards is not None:
            guards.close()
        files.close()
        print(f"Stopped. valid={valid}, invalid={invalid}")
    return 0


def wait_or_stop(seconds: float, stop_file: str | None) -> None:
    """Sleep up to `seconds`, waking early when a stop is requested."""
    deadline = time.monotonic() + seconds
    while not should_stop(stop_file):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.25, remaining))


def power_meter(args: argparse.Namespace, config: dict[str, Any]) -> Any:
    """Build the Pm1xxMeter for a reader (simulated with --simulate-meter)."""
    pm1xx = load_pm1xx()
    settings = pm1xx.parse_settings(config.get("pm1xx"), args.reader or "")
    factory = (lambda backend: pm1xx.SimulatedResourceManager()) if args.simulate_meter else None
    return pm1xx.Pm1xxMeter(args.serial or "auto", settings, factory)


def run_power_meter_reader(args: argparse.Namespace, config: dict[str, Any]) -> int:
    """Poll a Thorlabs power meter at a fixed rate and write the usual outputs.

    Files are opened once the meter has answered, so their metadata holds the
    real meter, sensor head, wavelength, and bandwidth. After a disconnect the
    reader reconnects and adds a reconnected_utc line to the metadata file.
    """
    channels, _ = load_layout(Path(args.config).resolve(), args.reader)
    outputs = parse_outputs(args.outputs)
    basename = validate_basename(args.file)
    csv_rotate, root_rotate = resolve_rotation(args)
    influx_url, influx_token, influx_org, influx_bucket = validate_environment(args.bucket)
    meter = power_meter(args, config)
    period = 1.0 / meter.settings.sample_rate_hz
    influx_sink = InfluxSink(
        url=influx_url,
        token=influx_token,
        org=influx_org,
        bucket=influx_bucket,
        measurement=args.measurement,
        setup=args.setup,
        channels=channels,
        queue_size=args.influx_queue_size,
    )
    base_metadata = {
        "reader": str(args.reader or ""),
        "setup": args.setup,
        "measurement": args.measurement,
        "fields": ",".join(f"{c.display_name} [{c.unit}]" for c in channels),
        **grafana_units_metadata(channels),
    }

    print("Power-meter reader")
    print(f"  Meter:       {meter.port}{' (simulated)' if args.simulate_meter else ''}")
    print(f"  Rate:        {meter.settings.sample_rate_hz:g} Hz")
    print(f"  Wavelength:  {meter.settings.wavelength_nm if meter.settings.wavelength_nm is not None else 'unchanged'}")
    print(f"  Bandwidth:   {meter.settings.bandwidth or 'unchanged'}")
    print(f"  Fields:      {', '.join(c.display_name for c in channels)}")
    print(f"  InfluxDB:    {influx_url} / {influx_bucket}")
    guards = start_guards(args, channels, influx_sink)

    files: Outputs | None = None
    samples = 0
    errors = 0
    last_status = time.monotonic()
    last_behind = 0.0
    try:
        while not should_stop(args.stop_file):
            try:
                print(f"Connecting to power meter ({meter.port})...", flush=True)
                info = meter.connect()
                print(
                    f"Connected: {info['meter_model']} {info['meter_serial']} "
                    f"({info['visa_resource']}), wavelength {info['wavelength_nm_set']} nm, "
                    f"bandwidth {info['bandwidth_set']}, temperature sensor {info['temperature_supported']}",
                    flush=True,
                )
                pm1xx = load_pm1xx()
                if (any(pm1xx.quantity_of(c.name) == "temperature" for c in channels)
                        and not meter.temperature_supported):
                    print("[NOTE] This sensor head has no temperature sensor; temperature is saved as nan "
                          "and not sent to Grafana.", flush=True)
                metadata = {**base_metadata, **info}
                if DISPLAY_TZ is not None and info.get("meter_connected_utc"):
                    metadata["meter_connected_local"] = local_time(
                        datetime.fromisoformat(info["meter_connected_utc"])).isoformat()
                if files is None:
                    files = Outputs(
                        data_dir=Path(args.data_dir).resolve(),
                        basename=basename,
                        channels=channels,
                        outputs=outputs,
                        root_batch_size=args.root_batch_size,
                        csv_rotate=csv_rotate,
                        root_rotate=root_rotate,
                        influx_sink=influx_sink,
                        file_slots=not args.no_file_slots,
                        metadata=metadata,
                    )
                    files.describe()
                else:
                    files.metadata = metadata
                    files.note("reconnected_utc", info["meter_connected_utc"])
                    if "meter_connected_local" in metadata:
                        files.note("reconnected_local", metadata["meter_connected_local"])
                next_time = time.monotonic()
                while not should_stop(args.stop_file):
                    values = [meter.read(channel.name) for channel in channels]
                    timestamp = datetime.now(timezone.utc)
                    files.write(timestamp, values)
                    if guards is not None:
                        guards.update(values)
                    samples += 1
                    now = time.monotonic()
                    if now - last_status >= args.status_seconds:
                        print(f"[{local_time(timestamp).isoformat()}] samples={samples}, meter errors={errors}", flush=True)
                        last_status = now
                    next_time += period
                    delay = next_time - time.monotonic()
                    if delay > 0:
                        wait_or_stop(delay, args.stop_file)
                    elif -delay > period:
                        if now - last_behind >= 10:
                            print(f"[RATE] The meter cannot keep up with {meter.settings.sample_rate_hz:g} Hz; "
                                  "samples are taken as fast as it answers.", flush=True)
                            last_behind = now
                        next_time = time.monotonic()
            except Exception as error:  # USB/VISA errors, meter unplugged or missing
                errors += 1
                print(f"[METER ERROR] {error}; retrying in {args.reconnect_seconds}s", flush=True)
                meter.close()
                wait_or_stop(args.reconnect_seconds, args.stop_file)
    finally:
        if guards is not None:
            guards.close()
        if meter.close():
            print("Power meter returned to Local (front panel usable again).", flush=True)
        if files is not None:
            files.close()
        else:
            influx_sink.close()
        print(f"Stopped. samples={samples}, meter errors={errors}")
    return 0


def self_test_power_meter(args: argparse.Namespace, config: dict[str, Any]) -> int:
    """Selftest for a power-meter reader: a simulated meter, real files and metadata."""
    channels, _ = load_layout(Path(args.config).resolve(), args.reader)
    outputs = parse_outputs(args.outputs)
    pm1xx = load_pm1xx()
    settings = pm1xx.parse_settings(config.get("pm1xx"), args.reader or "")
    meter = pm1xx.Pm1xxMeter("auto", settings, lambda backend: pm1xx.SimulatedResourceManager())
    info = meter.connect()
    files = Outputs(
        data_dir=Path(args.data_dir).resolve() / "self-test",
        basename="self_test",
        channels=channels,
        outputs=outputs,
        root_batch_size=1,
        csv_rotate="month",
        root_rotate="month",
        influx_sink=None,
        metadata={
            "reader": str(args.reader or ""),
            "fields": ",".join(f"{c.display_name} [{c.unit}]" for c in channels),
            **grafana_units_metadata(channels),
            **info,
        },
    )
    files.write(datetime.now(timezone.utc), [meter.read(c.name) for c in channels])
    files.close()
    meter.close()
    paths: list[str] = []
    if files.csv_sink:
        if len(files.csv_sink.path.read_text(encoding="utf-8").splitlines()) != 2:
            raise RuntimeError("CSV self-test did not write one data row")
        paths.append(f"CSV:      {files.csv_sink.path}")
    if files.root_sink:
        with uproot.open(files.root_sink.path) as root_file:
            if root_file["sensor_data"].num_entries != 1:
                raise RuntimeError("ROOT self-test entry count is not 1")
            if "instrument" not in json.loads(str(root_file["metadata"])):
                raise RuntimeError("ROOT self-test file has no instrument metadata")
        paths.append(f"ROOT:     {files.root_sink.path}")
    if files.metadata_path is None or "meter_serial" not in files.metadata_path.read_text(encoding="utf-8"):
        raise RuntimeError("Power-meter metadata file was not written")
    paths.append(f"Metadata: {files.metadata_path}")
    paths.append(f"Power meter (simulated): {', '.join(c.display_name for c in channels)}; "
                 f"{settings.sample_rate_hz:g} Hz")
    print("SELF-TEST PASS\n" + "\n".join(paths))
    return 0


def self_test(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    config = load_selected_config(config_path, args.reader)
    if is_power_meter(config):
        return self_test_power_meter(args, config)
    channels, columns = load_layout(config_path, args.reader)
    outputs = parse_outputs(args.outputs)
    delimiter = effective_delimiter(args)
    sample = configured_sample_line(
        config_path, channels, args.reader, columns=columns, delimiter=delimiter
    )
    values = parse_csv_line(sample, channels, delimiter=delimiter, columns=columns)
    target = Path(args.data_dir).resolve() / "self-test"
    session_stamp = utc_stamp()
    csv_sink = (
        CsvSink(target / "csv", "self_test", channels, session_stamp=session_stamp)
        if "csv" in outputs
        else None
    )
    root_sink = (
        RootSink(target / "root", "self_test", channels, batch_size=1, session_stamp=session_stamp)
        if "root" in outputs
        else None
    )
    timestamp = datetime.now(timezone.utc)
    paths: list[str] = []
    if csv_sink:
        csv_sink.write(timestamp, values)
        csv_path = csv_sink.path
        csv_sink.close()
        if len(csv_path.read_text(encoding="utf-8").splitlines()) != 2:
            raise RuntimeError("CSV self-test did not write one data row")
        paths.append(f"CSV:  {csv_path}")
    if root_sink:
        root_sink.write(timestamp, values)
        root_path = root_sink.path
        root_sink.close()
        with uproot.open(root_path) as root_file:
            tree = root_file["sensor_data"]
            if tree.num_entries != 1:
                raise RuntimeError("ROOT self-test entry count is not 1")
            if set(tree.keys()) != {"timestamp_ns", *(c.root_name for c in channels)}:
                raise RuntimeError("ROOT self-test branches do not match configuration")
        paths.append(f"ROOT: {root_path}")
    paths.append(
        f"Layout: {columns} values/line, {len(channels)} saved, "
        f"{columns - len(channels)} skipped, "
        f"{sum(channel.plot for channel in channels)} sent to Grafana"
    )
    print("SELF-TEST PASS\n" + "\n".join(paths))
    return 0


class DailyLog:
    """data/logs/<reader>_<YYYY-MM-DD>.log: every line the reader prints, with a
    timestamp. Dates and times are in the reader's `timezone` (UTC when unset). Files older than `keep_days` days are deleted; after
    `max_bytes` in one day, further lines that day go only to the console."""

    def __init__(self, directory: Path, name: str, keep_days: int, max_bytes: int) -> None:
        self.directory = directory
        self.name = file_safe_name(name)
        self.keep_days = keep_days
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._day = ""
        self._stream: Any = None
        self._written = 0
        self._capped = False
        self._closed = False
        self.directory.mkdir(parents=True, exist_ok=True)

    def path_for(self, day: str) -> Path:
        return self.directory / f"{self.name}_{day}.log"

    def _open(self, day: str) -> None:
        if self._stream is not None:
            self._stream.close()
        path = self.path_for(day)
        self._stream = path.open("a", encoding="utf-8")
        self._written = path.stat().st_size
        self._capped = False
        self._day = day
        self._remove_old(day)

    def _remove_old(self, today: str) -> None:
        oldest = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=self.keep_days - 1)).strftime("%Y-%m-%d")
        pattern = re.compile(rf"^{re.escape(self.name)}_(\d{{4}}-\d{{2}}-\d{{2}})\.log$")
        for path in self.directory.iterdir():
            match = pattern.match(path.name)
            if match and match.group(1) < oldest:
                try:
                    path.unlink()
                except OSError:
                    pass

    def write_line(self, line: str) -> None:
        now = local_time(datetime.now(timezone.utc))
        day = now.strftime("%Y-%m-%d")
        stamp = (now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z" if DISPLAY_TZ is None
                 else now.isoformat(timespec="milliseconds"))
        with self._lock:
            try:
                if self._closed:
                    return
                if day != self._day:
                    self._open(day)
                if self._capped:
                    return
                text = f"{stamp} {line}\n"
                if self._written + len(text) > self.max_bytes:
                    text = (f"{stamp} [LOG] daily limit of "
                            f"{self.max_bytes / 1e6:g} MB reached; until midnight ({DISPLAY_TZ_NAME or 'UTC'}) "
                            "new lines appear only in ./dashboard.sh logs\n")
                    self._capped = True
                self._stream.write(text)
                self._stream.flush()
                self._written += len(text)
            except OSError:
                pass  # a full or missing disk must never stop the acquisition

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._stream is not None:
                self._stream.close()
                self._stream = None


class TeeStream:
    """Writes to the console stream and, line by line, to a DailyLog."""

    def __init__(self, stream: Any, log: DailyLog) -> None:
        self._stream = stream
        self._log = log
        self._pending = ""
        self._lock = threading.Lock()

    def write(self, text: str) -> int:
        self._stream.write(text)
        with self._lock:
            self._pending += text
            *lines, self._pending = self._pending.split("\n")
        for line in lines:
            self._log.write_line(line.rstrip("\r"))
        return len(text)

    def flush(self) -> None:
        self._stream.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def start_log_files(args: argparse.Namespace) -> DailyLog | None:
    if not args.log_dir or args.log_days <= 0:
        return None
    log = DailyLog(Path(args.log_dir), str(args.reader or args.file), args.log_days,
                   int(args.log_max_mb * 1_000_000))
    sys.stdout = TeeStream(sys.stdout, log)
    sys.stderr = TeeStream(sys.stderr, log)
    print(f"  Log files:   {log.path_for(local_time(datetime.now(timezone.utc)).strftime('%Y-%m-%d'))} "
          f"(one per day, kept {args.log_days} days)")
    return log


def apply_timezone(args: argparse.Namespace) -> None:
    """Use the reader's `timezone:` (from defaults or the reader) for dates people read."""
    name = None
    try:
        name = load_selected_config(Path(args.config).resolve(), args.reader).get("timezone")
    except (OSError, ValueError):
        pass  # a missing/invalid config is reported by the mode that needs it
    set_display_timezone(name)
    if DISPLAY_TZ is not None:
        print(f"  Time zone:   {DISPLAY_TZ_NAME} (file names, logs, guard events, metadata)")


def stop_log_files(log: DailyLog) -> None:
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if isinstance(stream, TeeStream):
            stream.flush()
            setattr(sys, name, stream._stream)
    log.close()


def default_project_dir() -> Path:
    """Project folder when run from source (app/reader/reader.py); defaults only."""
    here = Path(__file__).resolve()
    return here.parents[2] if len(here.parents) > 2 else here.parent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Flat numeric-line serial logger with CSV, ROOT, and InfluxDB outputs"
    )
    parser.add_argument(
        "--serial",
        help="Serial port (COM5, /dev/ttyACM0, ...), or for a power-meter reader: auto, "
        "the meter serial number, or its VISA resource",
    )
    parser.add_argument("--baudrate", type=int, default=115200)
    parser.add_argument("--file", default="sensor_data", help="Output basename")
    parser.add_argument("--bucket", default=None)
    parser.add_argument(
        "--config",
        default=str(default_project_dir() / "config" / "readers.yaml"),
    )
    parser.add_argument("--reader", help="Reader name inside config/readers.yaml")
    parser.add_argument("--data-dir", default=str(default_project_dir() / "data"))
    parser.add_argument("--setup", default="lab")
    parser.add_argument("--measurement", default="arduino_data")
    parser.add_argument(
        "--outputs",
        default="csv,root",
        help="Saved-file outputs: csv, root, or csv,root (InfluxDB is always enabled)",
    )
    parser.add_argument(
        "--delimiter",
        default=None,
        help="comma, tab, semicolon, space, auto, or one symbol "
        "(default: the reader's delimiter in readers.yaml, else comma)",
    )
    parser.add_argument("--allow-leading-column", action="store_true")
    parser.add_argument("--root-batch-size", type=int, default=64)
    parser.add_argument(
        "--csv-rotate",
        default=None,
        help="CSV slot length: 12h, 36h, 1d, 4d, 1w, month (default: 1d)",
    )
    parser.add_argument(
        "--root-rotate",
        default=None,
        help="ROOT slot length: 12h, 36h, 1d, 4d, 1w, month (default: 1d)",
    )
    parser.add_argument(
        "--csv-rotate-hours",
        type=float,
        default=None,
        help="Older form of --csv-rotate in hours; 0 = month",
    )
    parser.add_argument(
        "--root-rotate-hours",
        type=float,
        default=None,
        help="Older form of --root-rotate in hours; 0 = month",
    )
    parser.add_argument(
        "--rotate-hours",
        type=float,
        default=None,
        help="Legacy shared CSV/ROOT rotation fallback; 0 disables",
    )
    parser.add_argument(
        "--csv-times",
        default="ns",
        help="CSV time columns: any of ns, utc, local, e.g. local or ns,utc (default: ns)",
    )
    parser.add_argument(
        "--no-file-slots",
        action="store_true",
        help="Older file naming: new CSV/ROOT files at every start, rotated by run time "
        "(default: fixed calendar slots from the 1st of each month; CSV appended, ROOT pieces merged)",
    )
    parser.add_argument("--influx-queue-size", type=int, default=1000)
    parser.add_argument("--reconnect-seconds", type=float, default=3.0)
    parser.add_argument("--device-reset-seconds", type=float, default=2.0)
    parser.add_argument("--status-seconds", type=float, default=1800.0)
    parser.add_argument("--stop-file", default=None, help="Optional graceful-stop flag file")
    parser.add_argument("--log-dir", default=None,
                        help="Also write every printed line to <dir>/<reader>_<YYYY-MM-DD>.log")
    parser.add_argument("--log-days", type=int, default=30, help="Days of log files to keep (0 = none)")
    parser.add_argument("--log-max-mb", type=float, default=50.0, help="Log text per day at most (MB)")
    parser.add_argument(
        "--project-root",
        default=str(default_project_dir()),
        help="Project folder: guards read secrets from its .env and run command actions in it",
    )
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument(
        "--simulate-meter",
        action="store_true",
        help="Power-meter readers: use a simulated Thorlabs meter (testing without hardware)",
    )
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    args = build_parser().parse_args(argv)
    log: DailyLog | None = None
    try:
        apply_timezone(args)
        set_csv_times(args.csv_times)
        if args.self_test:
            return self_test(args)
        if not args.serial:
            raise ValueError("--serial is required unless --self-test is used")
        log = start_log_files(args)
        return run_reader(args)
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        print(f"FATAL: {error}", file=sys.stderr)   # also lands in the log file
        return 1
    finally:
        if log is not None:
            stop_log_files(log)


if __name__ == "__main__":
    raise SystemExit(main())
