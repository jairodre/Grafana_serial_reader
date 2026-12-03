#!/usr/bin/env python3
"""Read flat numeric sensor lines and write CSV, ROOT, and InfluxDB in parallel."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import queue
import re
import signal
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np
import uproot
import yaml


STOP_REQUESTED = False


@dataclass(frozen=True)
class Channel:
    sensor: str
    name: str
    unit: str
    dtype: str
    column: int = -1
    plot: bool = True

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
        return {**defaults, **selected}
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
        raise ValueError("No enabled sensor channels were found")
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
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")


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
        self._writer.writerow(
            ["timestamp_utc", "timestamp_ns"]
            + [channel.display_name for channel in channels]
        )
        self._stream.flush()

    def write(self, timestamp: datetime, values: Sequence[int | float]) -> None:
        timestamp_ns = int(timestamp.timestamp() * 1_000_000_000)
        self._writer.writerow([timestamp.isoformat(), timestamp_ns, *values])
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
    ) -> None:
        if batch_size < 1:
            raise ValueError("ROOT batch size must be at least 1")
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / f"{basename}_{session_stamp or utc_stamp()}.root"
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
            },
            indent=2,
        )

    def write(self, timestamp: datetime, values: Sequence[int | float]) -> None:
        self._buffer["timestamp_ns"].append(int(timestamp.timestamp() * 1_000_000_000))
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
            if not channel.plot:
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


def resolve_rotation_hours(args: argparse.Namespace) -> tuple[float, float]:
    """Resolve independent rotations while accepting the legacy shared option."""
    legacy = 24.0 if args.rotate_hours is None else float(args.rotate_hours)
    csv_hours = legacy if args.csv_rotate_hours is None else float(args.csv_rotate_hours)
    root_hours = legacy if args.root_rotate_hours is None else float(args.root_rotate_hours)
    if csv_hours < 0:
        raise ValueError("--csv-rotate-hours may not be negative")
    if root_hours < 0:
        raise ValueError("--root-rotate-hours may not be negative")
    return csv_hours, root_hours


def run_reader(args: argparse.Namespace) -> int:
    import serial

    channels, columns = load_layout(Path(args.config).resolve(), args.reader)
    outputs = parse_outputs(args.outputs)
    basename = validate_basename(args.file)
    delimiter = effective_delimiter(args)
    csv_rotate_hours, root_rotate_hours = resolve_rotation_hours(args)
    if args.device_reset_seconds < 0:
        raise ValueError("--device-reset-seconds may not be negative")
    influx_url, influx_token, influx_org, influx_bucket = validate_environment(args.bucket)
    data_dir = Path(args.data_dir).resolve()
    def open_csv_sink() -> CsvSink:
        return CsvSink(data_dir / "csv", basename, channels)

    def open_root_sink() -> RootSink:
        return RootSink(
            data_dir / "root",
            basename,
            channels,
            batch_size=args.root_batch_size,
        )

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
    csv_sink: CsvSink | None = None
    root_sink: RootSink | None = None
    try:
        if "csv" in outputs:
            csv_sink = open_csv_sink()
        if "root" in outputs:
            root_sink = open_root_sink()
    except Exception:
        if csv_sink:
            csv_sink.close()
        influx_sink.close()
        raise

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
    print(f"  Saved files: {','.join(sorted(outputs))}")
    if csv_sink:
        print(f"  CSV:         {csv_sink.path}")
    if root_sink:
        print(f"  ROOT:        {root_sink.path}")
    print(f"  InfluxDB:    {influx_url} / {influx_bucket}")
    print(f"  Measurement: {args.measurement}")
    if csv_sink:
        print(
            "  CSV rotation: "
            + ("disabled" if csv_rotate_hours == 0 else f"{csv_rotate_hours:g} h")
        )
    if root_sink:
        print(
            "  ROOT rotation: "
            + ("disabled" if root_rotate_hours == 0 else f"{root_rotate_hours:g} h")
        )

    valid = 0
    invalid = 0
    last_status = time.monotonic()
    csv_next_rotation = (
        time.monotonic() + csv_rotate_hours * 3600
        if csv_sink is not None and csv_rotate_hours > 0
        else None
    )
    root_next_rotation = (
        time.monotonic() + root_rotate_hours * 3600
        if root_sink is not None and root_rotate_hours > 0
        else None
    )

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
                        monotonic_now = time.monotonic()
                        if (
                            csv_sink is not None
                            and csv_next_rotation is not None
                            and monotonic_now >= csv_next_rotation
                        ):
                            csv_sink.close()
                            csv_sink = None
                            csv_sink = open_csv_sink()
                            csv_next_rotation = monotonic_now + csv_rotate_hours * 3600
                            print(f"Rotated CSV:  {csv_sink.path}", flush=True)
                        if (
                            root_sink is not None
                            and root_next_rotation is not None
                            and monotonic_now >= root_next_rotation
                        ):
                            root_sink.close()
                            root_sink = None
                            root_sink = open_root_sink()
                            root_next_rotation = monotonic_now + root_rotate_hours * 3600
                            print(f"Rotated ROOT: {root_sink.path}", flush=True)
                        if csv_sink:
                            csv_sink.write(timestamp, values)
                        if root_sink:
                            root_sink.write(timestamp, values)
                        influx_sink.write(timestamp, values)
                        valid += 1
                        if time.monotonic() - last_status >= args.status_seconds:
                            print(f"[{timestamp.isoformat()}] valid={valid}, invalid={invalid}")
                            last_status = time.monotonic()
            except serial.SerialException as error:
                print(f"[SERIAL ERROR] {error}; retrying in {args.reconnect_seconds}s")
                time.sleep(args.reconnect_seconds)
    finally:
        try:
            if root_sink:
                root_sink.close()
        finally:
            try:
                if csv_sink:
                    csv_sink.close()
            finally:
                influx_sink.close()
        print(f"Stopped. valid={valid}, invalid={invalid}")
    return 0


def self_test(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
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


def default_project_dir() -> Path:
    """Project folder when run from source (app/reader/serial_reader.py); defaults only."""
    here = Path(__file__).resolve()
    return here.parents[2] if len(here.parents) > 2 else here.parent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Flat numeric-line serial logger with CSV, ROOT, and InfluxDB outputs"
    )
    parser.add_argument("--serial", help="COM5, /dev/ttyACM0, /dev/ttyUSB0, etc.")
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
        "--csv-rotate-hours",
        type=float,
        default=None,
        help="Rotate CSV files independently; 0 disables (default: 24)",
    )
    parser.add_argument(
        "--root-rotate-hours",
        type=float,
        default=None,
        help="Rotate ROOT files independently; 0 disables (default: 24)",
    )
    parser.add_argument(
        "--rotate-hours",
        type=float,
        default=None,
        help="Legacy shared CSV/ROOT rotation fallback; 0 disables",
    )
    parser.add_argument("--influx-queue-size", type=int, default=1000)
    parser.add_argument("--reconnect-seconds", type=float, default=3.0)
    parser.add_argument("--device-reset-seconds", type=float, default=2.0)
    parser.add_argument("--status-seconds", type=float, default=1800.0)
    parser.add_argument("--stop-file", default=None, help="Optional graceful-stop flag file")
    parser.add_argument("--self-test", action="store_true")
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    args = build_parser().parse_args(argv)
    try:
        if args.self_test:
            return self_test(args)
        if not args.serial:
            raise ValueError("--serial is required unless --self-test is used")
        return run_reader(args)
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        print(f"FATAL: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
