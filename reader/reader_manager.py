#!/usr/bin/env python3
"""Configure, validate, and run multiple serial_reader.py instances."""

from __future__ import annotations

import argparse
import math
import re
import signal
import subprocess
import sys
import tempfile
import time
import platform
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


STOP = False


@dataclass(frozen=True)
class ReaderSpec:
    name: str
    port: str
    baudrate: int
    output_basename: str
    outputs: tuple[str, ...]
    setup: str
    measurement: str
    root_batch_size: int
    csv_rotate_hours: float
    root_rotate_hours: float
    device_reset_seconds: float

    @property
    def slug(self) -> str:
        return re.sub(r"[^a-z0-9]+", "-", self.name.lower()).strip("-") or "reader"


def stop_requested(signum: int, frame: Any) -> None:
    del signum, frame
    global STOP
    STOP = True


def read_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as stream:
        data = yaml.safe_load(stream)
    if not isinstance(data, dict) or not isinstance(data.get("readers"), dict):
        raise ValueError("readers.yaml must contain a top-level 'readers' mapping")
    return data


def normalize_outputs(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        values = [item.strip().lower() for item in value.split(",") if item.strip()]
    elif isinstance(value, list):
        values = [str(item).strip().lower() for item in value if str(item).strip()]
    else:
        raise ValueError("outputs must be a list such as [csv, root]")
    unsupported = set(values) - {"csv", "root"}
    if unsupported or not values:
        raise ValueError("outputs must select csv, root, or both")
    return tuple(dict.fromkeys(values))


def validate_output_basename(value: str, reader_name: str) -> str:
    basename = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", basename) or basename in {".", ".."}:
        raise ValueError(
            f"Reader '{reader_name}' output_basename must use only letters, numbers, "
            "dot, underscore, or dash and may not contain a path"
        )
    return basename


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


def validate_sensor_config(data: dict[str, Any], reader_name: str) -> None:
    """Check sensors, fields, delimiter, and sample_line for one reader.

    Every field of every sensor is one column of the line, in YAML order.
    Columns of a disabled sensor and fields with ``skip: true`` are counted but
    not saved; ``plot: false`` fields are saved but not sent to InfluxDB.
    """
    if not isinstance(data.get("sensors"), dict):
        raise ValueError(
            f"Reader '{reader_name}' must contain a 'sensors' mapping"
        )

    # One entry per column: (field name, type) when saved, None when skipped.
    columns: list[tuple[str, str] | None] = []
    root_names: set[str] = {"timestamp_ns"}
    for sensor_name, sensor in data["sensors"].items():
        if not isinstance(sensor, dict):
            continue
        sensor_enabled = bool(sensor.get("enabled", False))
        fields = sensor.get("fields", [])
        if not isinstance(fields, list):
            raise ValueError(f"Sensor '{sensor_name}' fields must be a list")
        if sensor_enabled and not fields:
            raise ValueError(f"Enabled sensor '{sensor_name}' must define a non-empty fields list")
        declared = int(sensor.get("channels", len(fields)))
        if declared != len(fields):
            raise ValueError(
                f"Sensor '{sensor_name}' declares {declared} channels but defines {len(fields)} fields"
            )
        for index, field in enumerate(fields):
            if not isinstance(field, dict):
                raise ValueError(f"Sensor '{sensor_name}' field {index} must be a mapping")
            field_name = str(field.get("name", f"CH{index}"))
            for flag in ("skip", "plot"):
                if flag in field and not isinstance(field[flag], bool):
                    raise ValueError(
                        f"Sensor '{sensor_name}' field '{field_name}' {flag} must be true or false"
                    )
            if not sensor_enabled or field.get("skip", False):
                columns.append(None)
                continue
            dtype = str(field.get("type", "float")).lower()
            if dtype not in {"float", "int"}:
                raise ValueError(
                    f"Sensor '{sensor_name}' field '{field_name}' type must be float or int"
                )
            root_name = re.sub(r"[^A-Za-z0-9_]", "_", f"{sensor_name}.{field_name}") or "channel"
            if root_name and root_name[0].isdigit():
                root_name = f"ch_{root_name}"
            if root_name in root_names:
                raise ValueError(
                    f"Reader '{reader_name}' has duplicate ROOT branch name: {root_name}"
                )
            root_names.add(root_name)
            columns.append((field_name, dtype))

    saved = [column for column in columns if column is not None]
    if not saved:
        raise ValueError(
            f"Reader '{reader_name}' sensor config has no enabled fields "
            "(every sensor is disabled or every field is skipped)"
        )

    try:
        delimiter = resolve_delimiter(data.get("delimiter", ","))
    except ValueError as error:
        raise ValueError(f"Reader '{reader_name}' {error}") from None

    sample = data.get("sample_line")
    if sample is not None:
        if not isinstance(sample, str):
            raise ValueError(f"Reader '{reader_name}' sample_line must be a quoted string")
        parts = split_fields(sample, delimiter)
        if len(parts) != len(columns):
            skipped = len(columns) - len(saved)
            detail = f" = {len(saved)} saved + {skipped} skipped" if skipped else ""
            raise ValueError(
                f"Reader '{reader_name}' sample_line has {len(parts)} values; "
                f"expected {len(columns)}{detail} (delimiter {delimiter!r})"
            )
        for text, column in zip(parts, columns):
            if column is None:
                continue
            field_name, dtype = column
            try:
                value = float(text)
            except ValueError:
                raise ValueError(
                    f"Reader '{reader_name}' sample field '{field_name}' is not a number: {text!r}"
                ) from None
            if not math.isfinite(value):
                raise ValueError(f"Reader '{reader_name}' sample field '{field_name}' is not finite")
            if dtype == "int" and not value.is_integer():
                raise ValueError(
                    f"Reader '{reader_name}' sample field '{field_name}' must be an integer"
                )


def load_specs(path: Path, project_root: Path) -> list[ReaderSpec]:
    data = read_yaml(path)
    defaults = data.get("defaults", {}) or {}
    if not isinstance(defaults, dict):
        raise ValueError("defaults must be a mapping")
    specs: list[ReaderSpec] = []
    slugs: set[str] = set()
    ports: set[str] = set()
    basenames: set[str] = set()

    for name, raw in data["readers"].items():
        if not isinstance(raw, dict) or not raw.get("enabled", False):
            continue
        merged = {**defaults, **raw}
        validate_sensor_config(merged, str(name))

        legacy_rotate_hours = float(merged.get("rotate_hours", 24))
        spec = ReaderSpec(
            name=str(name),
            port=str(merged.get("port", "")).strip(),
            baudrate=int(merged.get("baudrate", 115200)),
            output_basename=validate_output_basename(
                str(merged.get("output_basename", name)), str(name)
            ),
            outputs=normalize_outputs(merged.get("outputs", ["csv", "root"])),
            setup=str(merged.get("setup", name)),
            measurement=str(merged.get("measurement", "arduino_data")),
            root_batch_size=int(merged.get("root_batch_size", 64)),
            csv_rotate_hours=float(
                merged.get("csv_rotate_hours", legacy_rotate_hours)
            ),
            root_rotate_hours=float(
                merged.get("root_rotate_hours", legacy_rotate_hours)
            ),
            device_reset_seconds=float(merged.get("device_reset_seconds", 2)),
        )
        if not spec.port:
            raise ValueError(f"Reader '{name}' has no port")
        if not spec.setup.strip():
            raise ValueError(f"Reader '{name}' has an empty setup")
        if not spec.measurement.strip():
            raise ValueError(f"Reader '{name}' has an empty measurement")
        if spec.slug in slugs:
            raise ValueError(f"Reader names produce duplicate service name '{spec.slug}'")
        if spec.port in ports:
            raise ValueError(f"Serial port '{spec.port}' is assigned to more than one reader")
        if spec.output_basename in basenames:
            raise ValueError(
                f"Output basename '{spec.output_basename}' is assigned to more than one reader"
            )
        slugs.add(spec.slug)
        ports.add(spec.port)
        basenames.add(spec.output_basename)
        specs.append(spec)

    if not specs:
        raise ValueError("No reader instances are enabled in readers.yaml")
    return specs


def available_windows_serial_ports() -> set[str]:
    """Return normalized COM port names reported by pyserial."""
    from serial.tools import list_ports

    return {item.device.upper() for item in list_ports.comports()}


def validate_specs(specs: list[ReaderSpec], check_ports: bool) -> None:
    if check_ports:
        if platform.system() == "Windows":
            available = available_windows_serial_ports()
            missing = [spec.port for spec in specs if spec.port.upper() not in available]
        else:
            missing = [spec.port for spec in specs if not Path(spec.port).exists()]
        if missing:
            raise ValueError("Serial port(s) not found: " + ", ".join(missing))
    for spec in specs:
        if spec.baudrate <= 0:
            raise ValueError(f"Reader '{spec.name}' has an invalid baudrate")
        if spec.root_batch_size < 1:
            raise ValueError(f"Reader '{spec.name}' has an invalid root_batch_size")
        if spec.csv_rotate_hours < 0:
            raise ValueError(f"Reader '{spec.name}' has an invalid csv_rotate_hours")
        if spec.root_rotate_hours < 0:
            raise ValueError(f"Reader '{spec.name}' has an invalid root_rotate_hours")
        if spec.device_reset_seconds < 0:
            raise ValueError(f"Reader '{spec.name}' has an invalid device_reset_seconds")


def reader_arguments(spec: ReaderSpec, project_root: Path, stop_file: Path | None = None) -> list[str]:
    arguments = [
        "--serial", spec.port,
        "--baudrate", str(spec.baudrate),
        "--file", spec.output_basename,
        "--config", str((project_root / "config" / "readers.yaml").resolve()),
        "--reader", spec.name,
        "--data-dir", str((project_root / "data").resolve()),
        "--setup", spec.setup,
        "--measurement", spec.measurement,
        "--outputs", ",".join(spec.outputs),
        "--root-batch-size", str(spec.root_batch_size),
        "--csv-rotate-hours", str(spec.csv_rotate_hours),
        "--root-rotate-hours", str(spec.root_rotate_hours),
        "--device-reset-seconds", str(spec.device_reset_seconds),
    ]
    if stop_file is not None:
        arguments += ["--stop-file", str(stop_file)]
    return arguments


def reader_program(project_root: Path) -> list[str]:
    executable_name = "serial-reader.exe" if platform.system() == "Windows" else "serial-reader-macos"
    packaged = project_root / "reader" / "bin" / executable_name
    if packaged.is_file():
        return [str(packaged)]
    if getattr(sys, "frozen", False):
        raise FileNotFoundError(
            f"Packaged manager requires its companion executable: {packaged}"
        )
    return [sys.executable, "-u", str(project_root / "reader" / "serial_reader.py")]


def configure(path: Path, available_ports: list[str]) -> None:
    data = read_yaml(path)
    defaults = data.get("defaults", {}) or {}
    readers = data["readers"]
    print("\nConfigure reader instances. Press Enter to keep the value shown.\n")
    for name, raw in readers.items():
        if not isinstance(raw, dict):
            continue
        effective = {**defaults, **raw}
        default_enabled = bool(raw.get("enabled", False))
        answer = input(f"Enable '{name}'? [{'Y/n' if default_enabled else 'y/N'}]: ").strip().lower()
        enabled = default_enabled if not answer else answer in {"y", "yes"}
        raw["enabled"] = enabled
        if not enabled:
            continue
        if available_ports:
            print("  Available ports:")
            for index, port in enumerate(available_ports, start=1):
                print(f"    {index}) {port}")
        current_port = str(effective.get("port", ""))
        answer = input(f"  Port [{current_port}]: ").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(available_ports):
            raw["port"] = available_ports[int(answer) - 1]
        elif answer:
            raw["port"] = answer
        answer = input(f"  Baudrate [{effective.get('baudrate', 115200)}]: ").strip()
        if answer:
            raw["baudrate"] = int(answer)
        current_delimiter = effective.get("delimiter", "comma")
        answer = input(
            f"  Delimiter comma, tab, semicolon, space, auto [{current_delimiter}]: "
        ).strip()
        if answer:
            resolve_delimiter(answer)
            raw["delimiter"] = answer.lower()
        current_outputs = ",".join(
            normalize_outputs(effective.get("outputs", ["csv", "root"]))
        )
        answer = input(f"  Saved files csv, root, or csv,root [{current_outputs}]: ").strip()
        if answer:
            raw["outputs"] = list(normalize_outputs(answer))
        selected_outputs = normalize_outputs(raw.get("outputs", effective.get("outputs", ["csv", "root"])))
        legacy_rotate = float(effective.get("rotate_hours", 24))
        if "csv" in selected_outputs:
            current_csv_rotation = effective.get("csv_rotate_hours", legacy_rotate)
            answer = input(
                f"  CSV rotation hours; 0 disables [{current_csv_rotation}]: "
            ).strip()
            if answer:
                raw["csv_rotate_hours"] = float(answer)
        if "root" in selected_outputs:
            current_root_rotation = effective.get("root_rotate_hours", legacy_rotate)
            answer = input(
                f"  ROOT rotation hours; 0 disables [{current_root_rotation}]: "
            ).strip()
            if answer:
                raw["root_rotate_hours"] = float(answer)
        answer = input(
            f"  Output basename [{effective.get('output_basename', name)}]: "
        ).strip()
        if answer:
            raw["output_basename"] = validate_output_basename(answer, str(name))
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            yaml.safe_dump(data, stream, sort_keys=False, default_flow_style=False)
        specs = load_specs(temporary, path.parent.parent)
        validate_specs(specs, check_ports=False)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"\nSaved and validated {path}")


def compose_overlay(specs: list[ReaderSpec]) -> str:
    services: dict[str, Any] = {}
    for spec in specs:
        service_name = f"serial-reader-{spec.slug}"
        services[service_name] = {
            "image": "lab-dashboard-reader:local",
            "container_name": f"lab-reader-{spec.slug}",
            "restart": "unless-stopped",
            "environment": {
                "INFLUX_URL": "http://influxdb:8086",
                "INFLUX_ORG": "${INFLUX_ORG}",
                "INFLUX_TOKEN": "${INFLUX_TOKEN}",
                "INFLUX_BUCKET": "${INFLUX_BUCKET}",
            },
            "devices": [f"{spec.port}:{spec.port}"],
            "volumes": [
                "./data:/app/data",
                "./config/readers.yaml:/app/readers.yaml:ro",
            ],
            "command": [
                "python", "/app/serial_reader.py",
                "--serial", spec.port,
                "--baudrate", str(spec.baudrate),
                "--file", spec.output_basename,
                "--config", "/app/readers.yaml",
                "--reader", spec.name,
                "--data-dir", "/app/data",
                "--setup", spec.setup,
                "--measurement", spec.measurement,
                "--outputs", ",".join(spec.outputs),
                "--root-batch-size", str(spec.root_batch_size),
                "--csv-rotate-hours", str(spec.csv_rotate_hours),
                "--root-rotate-hours", str(spec.root_rotate_hours),
                "--device-reset-seconds", str(spec.device_reset_seconds),
            ],
            "depends_on": {"influxdb": {"condition": "service_healthy"}},
            "labels": {"lab-dashboard.reader": "true", "lab-dashboard.reader-name": spec.name},
        }
    return yaml.safe_dump({"services": services}, sort_keys=False)


def run_self_tests(specs: list[ReaderSpec], project_root: Path) -> int:
    with tempfile.TemporaryDirectory(prefix="lab-dashboard-self-test-") as temporary:
        for spec in specs:
            print(f"Self-testing {spec.name}...")
            command = [
                *reader_program(project_root), "--self-test",
                "--config", str((project_root / "config" / "readers.yaml").resolve()),
                "--reader", spec.name,
                "--data-dir", temporary,
                "--outputs", ",".join(spec.outputs),
            ]
            result = subprocess.run(command, check=False)
            if result.returncode:
                return result.returncode
    print("All enabled reader self-tests passed; temporary test files were removed.")
    return 0


def run_manager(
    specs: list[ReaderSpec], project_root: Path, manager_stop_file: Path | None = None
) -> int:
    stop_dir = project_root / "logs" / "stop-files"
    stop_dir.mkdir(parents=True, exist_ok=True)
    processes: dict[str, subprocess.Popen[Any]] = {}
    stop_files: dict[str, Path] = {}

    def start(spec: ReaderSpec) -> subprocess.Popen[Any]:
        stop_file = stop_dir / f"{spec.slug}.stop"
        stop_file.unlink(missing_ok=True)
        stop_files[spec.name] = stop_file
        command = [*reader_program(project_root), *reader_arguments(spec, project_root, stop_file)]
        print(f"[manager] starting {spec.name}: {spec.port} @ {spec.baudrate}", flush=True)
        return subprocess.Popen(command, cwd=project_root)

    try:
        for spec in specs:
            processes[spec.name] = start(spec)
        while not STOP and not (manager_stop_file and manager_stop_file.exists()):
            for spec in specs:
                process = processes[spec.name]
                code = process.poll()
                if code is not None:
                    print(f"[manager] {spec.name} exited with {code}; restarting in 3 seconds", flush=True)
                    for _ in range(6):
                        if STOP or (manager_stop_file and manager_stop_file.exists()):
                            break
                        time.sleep(0.5)
                    if not STOP and not (manager_stop_file and manager_stop_file.exists()):
                        processes[spec.name] = start(spec)
            time.sleep(0.5)
    finally:
        print("[manager] stopping readers", flush=True)
        for stop_file in stop_files.values():
            stop_file.touch()
        deadline = time.monotonic() + 10
        for process in processes.values():
            remaining = max(0.0, deadline - time.monotonic())
            try:
                process.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
        for stop_file in stop_files.values():
            stop_file.unlink(missing_ok=True)
        if manager_stop_file:
            manager_stop_file.unlink(missing_ok=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--project-root", type=Path, default=None)
    parser.add_argument("--check-ports", action="store_true")
    parser.add_argument("--validate", action="store_true")
    parser.add_argument("--configure", action="store_true")
    parser.add_argument("--port", action="append", default=[], dest="ports")
    parser.add_argument("--print-compose", action="store_true")
    parser.add_argument("--print-ports", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--manager-stop-file", type=Path, default=None)
    return parser


def main() -> int:
    signal.signal(signal.SIGINT, stop_requested)
    signal.signal(signal.SIGTERM, stop_requested)
    args = build_parser().parse_args()
    config_path = args.config.resolve()
    project_root = (args.project_root or config_path.parent.parent).resolve()
    try:
        if args.configure:
            configure(config_path, args.ports)
            return 0
        specs = load_specs(config_path, project_root)
        validate_specs(specs, args.check_ports)
        if args.validate:
            for spec in specs:
                print(
                    f"OK {spec.name}: {spec.port} @ {spec.baudrate}, "
                    f"outputs={','.join(spec.outputs)}"
                )
            return 0
        if args.print_compose:
            print(compose_overlay(specs), end="")
            return 0
        if args.print_ports:
            for spec in specs:
                print(spec.port)
            return 0
        if args.self_test:
            return run_self_tests(specs, project_root)
        if args.run:
            return run_manager(specs, project_root, args.manager_stop_file)
        raise ValueError(
            "Select --validate, --configure, --print-compose, --print-ports, --self-test, or --run"
        )
    except Exception as error:
        print(f"FATAL: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
