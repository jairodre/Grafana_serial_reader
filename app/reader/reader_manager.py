#!/usr/bin/env python3
"""Configure, validate, and run multiple reader.py instances."""

from __future__ import annotations

import argparse
import json
import math
import re
import signal
import subprocess
import sys
import tempfile
import time
import platform
from dataclasses import dataclass
from datetime import datetime, timezone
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
    csv_rotate: str               # slot length: 12h, 36h, 1d, 4d, 1w, month
    root_rotate: str
    device_reset_seconds: float
    kind: str = "serial"  # "serial" or "pm1xx" (Thorlabs power meter over USB)
    has_guards: bool = False      # a sensor of this reader has guards: (needs .env, --project-root)
    timezone: str = ""            # dates people read (file names, logs, ...); "" = UTC
    log_days: int = 30            # daily log files in data/logs kept this many days (0 = none)
    log_max_mb: float = 50.0      # at most this much log text per reader and day
    uses_commands: bool = False   # one of its guards runs a command action (needs scripts/)
    file_slots: bool = True       # fixed calendar slots from the 1st of the month (False = older naming)
    csv_times: tuple[str, ...] = ("ns",)   # CSV time columns: any of ns, utc, local

    @property
    def slug(self) -> str:
        return re.sub(r"[^a-z0-9]+", "-", self.name.lower()).strip("-") or "reader"


def load_pm1xx() -> Any:
    """Import the power-meter module that sits next to this file."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import pm1xx

    return pm1xx


def load_actions() -> Any:
    """Import the guards/actions module that sits next to this file."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import actions

    return actions


def is_power_meter(reader: dict[str, Any]) -> bool:
    """A reader with a `pm1xx:` block polls a Thorlabs power meter over USB."""
    return "pm1xx" in reader


def reader_config(defaults: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
    """Defaults merged with one reader; power meters get port auto and a power field."""
    merged = {**defaults, **raw}
    if is_power_meter(merged):
        merged.setdefault("port", "auto")
        merged.setdefault("sensors", load_pm1xx().default_sensors())
    return merged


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


GRAFANA_HUES = ("red", "orange", "yellow", "green", "blue", "purple")
GRAFANA_SHADES = ("super-light-", "light-", "", "semi-dark-", "dark-")
GRAFANA_COLORS = {f"{shade}{hue}" for hue in GRAFANA_HUES for shade in GRAFANA_SHADES} | {
    "white", "black", "gray", "grey", "text"}
COLOR_HELP = ("a Grafana color (green, yellow, blue, orange, red, purple, optionally with light-, "
              "super-light-, semi-dark-, or dark-, e.g. dark-blue) or #rrggbb")


def check_color(value: Any, where: str) -> str:
    """`color:` of a field: a Grafana color name or #rgb / #rrggbb."""
    text = str(value).strip().lower() if isinstance(value, str) else ""
    if text in GRAFANA_COLORS or re.fullmatch(r"#(?:[0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})", text):
        return text
    raise ValueError(f"{where} color {value!r} is not a color; use {COLOR_HELP}")


def js_regex_escape(text: str) -> str:
    return re.sub(r"([\\^$.*+?()\[\]{}|/-])", r"\\\1", text)


def color_override(sensor: str, channel: str, color: str) -> dict[str, Any]:
    """Grafana override giving one series a fixed color.

    Grafana matches overrides by the series' default name, which it builds from the
    InfluxDB labels in sorted order: value {channel="CH0", sensor="L2", setup=..., unit=...}.
    The pattern also accepts the short name sensor/channel shown by these dashboards
    (a latest-values panel may see it, as it reuses its graph's data)."""
    s, c = js_regex_escape(sensor), js_regex_escape(channel)
    return {
        "matcher": {"id": "byRegexp", "options": f'/^{s}\\/{c}$|[{{ ]channel="{c}".*[ ]sensor="{s}"/'},
        "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}],
    }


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

    # One entry per column: (field name, type, unit) when saved, None when skipped.
    columns: list[tuple[str, str, str] | None] = []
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
        if "title" in sensor and not (isinstance(sensor["title"], str) and sensor["title"].strip()):
            raise ValueError(f"Sensor '{sensor_name}' title must be non-empty text")
        for index, field in enumerate(fields):
            if not isinstance(field, dict):
                raise ValueError(f"Sensor '{sensor_name}' field {index} must be a mapping")
            field_name = str(field.get("name", f"CH{index}"))
            for flag in ("skip", "plot"):
                if flag in field and not isinstance(field[flag], bool):
                    raise ValueError(
                        f"Sensor '{sensor_name}' field '{field_name}' {flag} must be true or false"
                    )
            if "color" in field:
                check_color(field["color"], f"Sensor '{sensor_name}' field '{field_name}'")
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
            columns.append((field_name, dtype, str(field.get("unit", ""))))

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

    if is_power_meter(data):
        pm1xx = load_pm1xx()
        pm1xx.parse_settings(data.get("pm1xx"), reader_name)
        for field_name, dtype, unit in saved:
            if pm1xx.quantity_of(field_name) is None:
                raise ValueError(
                    f"Reader '{reader_name}' power-meter field '{field_name}' {pm1xx.FIELD_NAME_RULE}"
                )
            if pm1xx.quantity_of(field_name) == "power":
                try:
                    pm1xx.power_unit(unit)
                except ValueError as error:
                    raise ValueError(
                        f"Reader '{reader_name}' power-meter field '{field_name}' {error}"
                    ) from None
            if dtype != "float":
                raise ValueError(
                    f"Reader '{reader_name}' power-meter field '{field_name}' must not set type: int"
                )
        return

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
            field_name, dtype, _ = column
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


def check_timezone(value: Any, reader_name: str) -> str:
    """'' (UTC) or a valid time zone name such as America/Denver."""
    if value in (None, ""):
        return ""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZoneInfo(str(value).strip())
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(
            f"Reader '{reader_name}' timezone {value!r} is not a known time zone: use a name such as "
            "America/Denver (Mountain), America/Chicago, America/New_York, Europe/Berlin, or UTC"
        ) from None
    return str(value).strip()


def parse_log_days(value: Any, reader_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 3650:
        raise ValueError(f"Reader '{reader_name}' log_days must be a whole number of days, 0 to 3650 "
                         "(0 = no log files in data/logs)")
    return value


CSV_TIME_NAMES = ("utc", "ns", "local")   # file order of the CSV time columns


def parse_csv_times(value: Any, reader_name: str) -> tuple[str, ...]:
    """`csv_times: [ns]` (default), `[local]`, `[ns, utc, local]`, ...: the CSV time columns.
    The reader still records timestamp_ns for ROOT and InfluxDB in every case."""
    items = value.split(",") if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)) or not items:
        raise ValueError(f"Reader '{reader_name}' csv_times must be a list such as [ns], [local], "
                         "or [ns, utc, local]")
    names = [str(item).strip().lower() for item in items]
    unknown = [name for name in names if name not in CSV_TIME_NAMES]
    if unknown:
        raise ValueError(f"Reader '{reader_name}' csv_times has unknown column(s) {', '.join(unknown)}; "
                         "use ns, utc, local")
    return tuple(name for name in CSV_TIME_NAMES if name in names)


def parse_file_slots(value: Any, reader_name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"Reader '{reader_name}' file_slots must be true or false "
                         "(true = fixed calendar slots, false = new files at every start)")
    return value


def load_slots() -> Any:
    """Import the file-slot module that sits next to this file."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import slots

    return slots


def reader_rotation(defaults: dict[str, Any], raw: dict[str, Any], kind: str, reader_name: str) -> str:
    """`csv_rotate`/`root_rotate` (or the older `_hours` keys) as text such as 1d, 36h, 1w, month."""
    try:
        return load_slots().rotation_setting(defaults, raw, kind).text
    except ValueError as error:
        raise ValueError(f"Reader '{reader_name}' {error}") from None


def slot_previews(spec: "ReaderSpec", now: datetime | None = None) -> list[str]:
    """For validate: where the slots of each saved file type fall around now."""
    if not spec.file_slots:
        return []
    slots = load_slots()
    if spec.timezone:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(spec.timezone)
    else:
        tz = None
    moment = now or datetime.now(timezone.utc)
    lines = []
    for kind, period in (("csv", spec.csv_rotate), ("root", spec.root_rotate)):
        if kind in spec.outputs:
            lines.append(f"   {kind} {period}: {slots.preview(period, moment, tz)}")
    return lines


def parse_log_max_mb(value: Any, reader_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 10000:
        raise ValueError(f"Reader '{reader_name}' log_max_mb must be a number above 0 (MB per day)")
    return float(value)


def log_arguments(spec: "ReaderSpec", log_dir: str) -> list[str]:
    if spec.log_days <= 0:
        return []
    return ["--log-dir", log_dir, "--log-days", str(spec.log_days), "--log-max-mb", f"{spec.log_max_mb:g}"]


def load_specs(
    path: Path, project_root: Path, allow_none_enabled: bool = False
) -> list[ReaderSpec]:
    data = read_yaml(path)
    defaults = data.get("defaults", {}) or {}
    if not isinstance(defaults, dict):
        raise ValueError("defaults must be a mapping")
    specs: list[ReaderSpec] = []
    slugs: set[str] = set()
    dashboard_names: dict[str, str] = {}
    actions_module = load_actions()
    actions = actions_module.parse_actions(data.get("actions"), workdir=project_root)
    all_guards = []
    ports: set[str] = set()
    basenames: set[str] = set()

    for name, raw in data["readers"].items():
        if not isinstance(raw, dict) or not raw.get("enabled", False):
            continue
        merged = reader_config(defaults, raw)
        validate_sensor_config(merged, str(name))
        try:
            guards = actions_module.reader_guards(merged, actions)
        except ValueError as error:
            raise ValueError(f"Reader '{name}' {error}") from None
        all_guards.extend(guards)
        board = reader_dashboard(merged, str(name))
        if dashboard_names.setdefault(dashboard_uid(board), board) != board:
            raise ValueError(
                f"Dashboard names '{dashboard_names[dashboard_uid(board)]}' and '{board}' "
                "are too similar for Grafana; use the same name or a clearly different one"
            )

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
            csv_rotate=reader_rotation(defaults, raw, "csv", str(name)),
            root_rotate=reader_rotation(defaults, raw, "root", str(name)),
            device_reset_seconds=float(merged.get("device_reset_seconds", 2)),
            kind="pm1xx" if is_power_meter(merged) else "serial",
            timezone=check_timezone(merged.get("timezone"), str(name)),
            log_days=parse_log_days(merged.get("log_days", 30), str(name)),
            log_max_mb=parse_log_max_mb(merged.get("log_max_mb", 50), str(name)),
            file_slots=parse_file_slots(merged.get("file_slots", True), str(name)),
            csv_times=parse_csv_times(merged.get("csv_times", ["ns"]), str(name)),
            has_guards=bool(guards),
            uses_commands=any(a.type_name == "command" for g in guards for a in g.actions),
        )
        if not spec.port:
            raise ValueError(f"Reader '{name}' has no port")
        if spec.kind == "serial" and not looks_like_serial_port(spec.port):
            raise ValueError(
                f"Reader '{name}' port '{spec.port}' is not a serial port (/dev/... or COMn). "
                "If it is a Thorlabs power meter's serial number, the reader needs a pm1xx: "
                "block: run configure and answer pm to 'Device type'"
            )
        if not spec.setup.strip():
            raise ValueError(f"Reader '{name}' has an empty setup")
        if not spec.measurement.strip():
            raise ValueError(f"Reader '{name}' has an empty measurement")
        if spec.slug in slugs:
            raise ValueError(f"Reader names produce duplicate service name '{spec.slug}'")
        if spec.port in ports:
            if spec.kind == "pm1xx":
                raise ValueError(
                    f"Power meter '{spec.port}' is used by more than one reader; "
                    "set port: to each meter's serial number"
                )
            raise ValueError(f"Serial port '{spec.port}' is assigned to more than one reader")
        if spec.output_basename in basenames:
            raise ValueError(
                f"Output basename '{spec.output_basename}' is assigned to more than one reader"
            )
        slugs.add(spec.slug)
        ports.add(spec.port)
        basenames.add(spec.output_basename)
        specs.append(spec)

    secrets = actions_module.Secrets(project_root / ".env")
    missing = [
        f"{secret} (used by {', '.join(users)})"
        for secret, users in actions_module.needed_secrets(all_guards).items()
        if not secrets.has(secret)
    ]
    if missing:
        names = [item.split(" ")[0] for item in missing]
        raise ValueError(
            "Not set in .env: " + "; ".join(missing) + ". Store each with "
            + ", ".join(f"./dashboard.sh secret {n}" for n in names)
        )

    if not specs and not allow_none_enabled:
        raise ValueError(
            "No reader is enabled in readers.yaml. Run the launcher's configure command, "
            "or set enabled: true on a reader whose fields match your device "
            "(ready-made setups are in examples/)"
        )
    return specs


def available_windows_serial_ports() -> set[str]:
    """Return normalized COM port names reported by pyserial."""
    from serial.tools import list_ports

    return {item.device.upper() for item in list_ports.comports()}


def validate_specs(specs: list[ReaderSpec], check_ports: bool) -> None:
    if check_ports:
        serial_specs = [spec for spec in specs if spec.kind == "serial"]
        if platform.system() == "Windows":
            available = available_windows_serial_ports()
            missing = [spec.port for spec in serial_specs if spec.port.upper() not in available]
        else:
            missing = [spec.port for spec in serial_specs if not Path(spec.port).exists()]
        if missing:
            raise ValueError("Serial port(s) not found: " + ", ".join(missing))
    for spec in specs:
        if spec.baudrate <= 0:
            raise ValueError(f"Reader '{spec.name}' has an invalid baudrate")
        if spec.root_batch_size < 1:
            raise ValueError(f"Reader '{spec.name}' has an invalid root_batch_size")
        if spec.device_reset_seconds < 0:
            raise ValueError(f"Reader '{spec.name}' has an invalid device_reset_seconds")


def reader_arguments(
    spec: ReaderSpec,
    project_root: Path,
    stop_file: Path | None = None,
    config_path: Path | None = None,
) -> list[str]:
    arguments = [
        "--serial", spec.port,
        "--baudrate", str(spec.baudrate),
        "--file", spec.output_basename,
        "--config", str((config_path or project_root / "config" / "readers.yaml").resolve()),
        "--reader", spec.name,
        "--data-dir", str((project_root / "data").resolve()),
        "--setup", spec.setup,
        "--measurement", spec.measurement,
        "--outputs", ",".join(spec.outputs),
        "--root-batch-size", str(spec.root_batch_size),
        "--csv-rotate", spec.csv_rotate,
        "--root-rotate", spec.root_rotate,
        "--device-reset-seconds", str(spec.device_reset_seconds),
        *log_arguments(spec, str((project_root / "data" / "logs").resolve())),
        *([] if spec.file_slots else ["--no-file-slots"]),
        "--csv-times", ",".join(spec.csv_times),
    ]
    if stop_file is not None:
        arguments += ["--stop-file", str(stop_file)]
    if spec.has_guards:
        arguments += ["--project-root", str(project_root.resolve())]
    return arguments


def reader_program(project_root: Path) -> list[str]:
    executable_name = "reader.exe" if platform.system() == "Windows" else "reader-macos"
    packaged = project_root / "app" / "reader" / "bin" / executable_name
    if packaged.is_file():
        return [str(packaged)]
    if getattr(sys, "frozen", False):
        raise FileNotFoundError(
            f"Packaged manager requires its companion executable: {packaged}"
        )
    return [sys.executable, "-u", str(project_root / "app" / "reader" / "reader.py")]


def delimiter_joiner(delimiter: str) -> str:
    """Character used to write a sample line for a resolved delimiter."""
    return "," if delimiter == "auto" else delimiter


def reader_columns(reader: dict[str, Any]) -> list[str]:
    """Every field of every sensor of a reader, in line order ("Sensor.field")."""
    names: list[str] = []
    for sensor_name, sensor in (reader.get("sensors") or {}).items():
        if not isinstance(sensor, dict):
            continue
        for index, field in enumerate(sensor.get("fields") or []):
            if isinstance(field, dict):
                names.append(f"{sensor_name}.{field.get('name', f'CH{index + 1}')}")
    return names


def ask_device_line(raw: dict[str, Any], effective: dict[str, Any], delimiter: str) -> None:
    """Optionally take one pasted device line and make the fields match it."""
    columns = reader_columns(effective)
    preview = ", ".join(columns[:4]) + (", ..." if len(columns) > 4 else "")
    print(f"  This reader expects {len(columns)} values per line: {preview}")
    while True:
        line = input(
            "  Paste one line exactly as your device sends it (Enter keeps these fields): "
        ).strip()
        if not line:
            return
        parts = split_fields(line, delimiter)
        try:
            for part in parts:
                float(part)
        except ValueError:
            print(
                f"  Not every value is a number when split by {delimiter!r}. "
                "Check the separator above, paste again, or press Enter to skip."
            )
            continue
        if len(parts) == len(columns):
            raw["sample_line"] = line
            print(f"  OK: {len(parts)} values match the {len(columns)} fields.")
            return
        print(f"  Your line has {len(parts)} values; this reader has {len(columns)} fields.")
        reply = input(
            f"  Replace the fields with {len(parts)} generic ones "
            f"(CH1..CH{len(parts)}, rename them later in readers.yaml)? [Y/n]: "
        ).strip().lower()
        if reply in {"", "y", "yes"}:
            raw["sensors"] = {
                "Sensor1": {
                    "enabled": True,
                    "channels": len(parts),
                    "fields": [{"name": f"CH{index}"} for index in range(1, len(parts) + 1)],
                }
            }
            raw["sample_line"] = line
            print(f"  Created fields CH1..CH{len(parts)} in sensor 'Sensor1'.")
        else:
            print("  Fields kept. Edit them in config/readers.yaml to match your device.")
        return


def configure_serial(
    raw: dict[str, Any], effective: dict[str, Any], defaults: dict[str, Any], available_ports: list[str]
) -> None:
    """Questions for a serial reader: port, baud rate, separator, a pasted device line."""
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

    old_delimiter = resolve_delimiter(effective.get("delimiter", ","))
    answer = input(
        f"  Separator between values: comma, tab, semicolon, space, auto "
        f"[{effective.get('delimiter', 'comma')}]: "
    ).strip()
    if answer:
        new_delimiter = resolve_delimiter(answer)
        raw["delimiter"] = answer.lower()
    else:
        new_delimiter = old_delimiter
    sample = effective.get("sample_line")
    if new_delimiter != old_delimiter and isinstance(sample, str):
        # Keep the example line valid: rewrite it with the new separator.
        raw["sample_line"] = delimiter_joiner(new_delimiter).join(split_fields(sample, old_delimiter))
    ask_device_line(raw, {**defaults, **raw}, new_delimiter)


def _number(text: str) -> float | int:
    value = float(text)
    return int(value) if value.is_integer() else value


def configure_power_meter(raw: dict[str, Any], effective: dict[str, Any]) -> None:
    """Questions for a Thorlabs power-meter reader: meter, rate, wavelength, bandwidth."""
    pm1xx = load_pm1xx()
    block = dict(raw.get("pm1xx") or {})
    current = pm1xx.parse_settings(block)
    answer = input(
        f"  Power meter: auto (the only one connected) or its serial number "
        f"[{effective.get('port', 'auto')}]: "
    ).strip()
    if answer:
        raw["port"] = answer
    answer = input(f"  Sample rate in Hz [{current.sample_rate_hz:g}]: ").strip()
    if answer:
        block["sample_rate_hz"] = _number(answer)
    shown = f"{current.wavelength_nm:g}" if current.wavelength_nm is not None else "unchanged"
    answer = input(f"  Wavelength in nm [{shown}]: ").strip()
    if answer:
        block["wavelength_nm"] = _number(answer)
    answer = input(f"  Bandwidth high or low [{current.bandwidth or 'unchanged'}]: ").strip().lower()
    if answer:
        block["bandwidth"] = answer
    pm1xx.parse_settings(block)
    raw["pm1xx"] = block

    sensors = raw.get("sensors") if isinstance(raw.get("sensors"), dict) else {}
    names = [
        field.get("name")
        for sensor in sensors.values() if isinstance(sensor, dict)
        for field in sensor.get("fields") or [] if isinstance(field, dict)
    ]
    kinds = [pm1xx.quantity_of(name) for name in names]
    valid = bool(names) and None not in kinds
    has_temperature = valid and "temperature" in kinds
    answer = input(
        f"  Also save the sensor-head temperature (files only)? [{'Y/n' if has_temperature else 'y/N'}]: "
    ).strip().lower()
    want_temperature = has_temperature if not answer else answer in {"y", "yes"}
    if not valid:
        fields = [{"name": "power", "unit": "W"}]
        if want_temperature:
            fields.append({"name": "temperature", "unit": "C", "plot": False})
        raw["sensors"] = {
            "PM103": {"enabled": True, "title": "Optical power", "channels": len(fields), "fields": fields}
        }
    elif want_temperature and not has_temperature:
        # Keep the user's own field names; add temperature to the first sensor.
        sensor = next(s for s in sensors.values() if isinstance(s, dict))
        sensor["fields"] = list(sensor.get("fields") or []) + [
            {"name": "temperature", "unit": "C", "plot": False}
        ]
        if "channels" in sensor:
            sensor["channels"] = len(sensor["fields"])
    elif has_temperature and not want_temperature:
        for name in list(sensors):
            sensor = sensors[name]
            if not isinstance(sensor, dict):
                continue
            sensor["fields"] = [
                f for f in sensor.get("fields") or []
                if not (isinstance(f, dict) and pm1xx.quantity_of(f.get("name")) == "temperature")
            ]
            if not sensor["fields"]:
                del sensors[name]
            elif "channels" in sensor:
                sensor["channels"] = len(sensor["fields"])
        if not sensors:
            raw["sensors"] = pm1xx.default_sensors()


# Values used when neither the reader nor `defaults:` sets them.
BUILTIN_DEFAULTS: dict[str, Any] = {
    "baudrate": 115200,
    "delimiter": "comma",
    "outputs": ["csv", "root"],
    "csv_rotate": "1d",
    "root_rotate": "1d",
    "root_batch_size": 64,
    "device_reset_seconds": 2,
    "measurement": "arduino_data",
    "log_days": 30,
    "log_max_mb": 50,
    "file_slots": True,
    "csv_times": ["ns"],
}
# Order of reader settings when configure writes readers.yaml; sensors always last.
READER_KEY_ORDER = (
    "enabled", "port", "baudrate", "output_basename", "setup", "dashboard", "measurement",
    "sample_line", "delimiter", "pm1xx", "outputs", "csv_rotate", "root_rotate",
    "csv_rotate_hours", "root_rotate_hours",
    "root_batch_size", "device_reset_seconds", "timezone", "log_days", "log_max_mb", "file_slots",
    "csv_times",
)
SERIAL_ONLY_KEYS = ("sample_line", "delimiter", "baudrate", "device_reset_seconds")


def same_setting(key: str, left: Any, right: Any) -> bool:
    try:
        if key == "outputs":
            return normalize_outputs(left) == normalize_outputs(right)
        if key == "delimiter":
            return resolve_delimiter(left) == resolve_delimiter(right)
        if key == "csv_times":
            return parse_csv_times(left, "") == parse_csv_times(right, "")
        if key in {"csv_rotate", "root_rotate"}:
            slots = load_slots()
            return slots.parse_period(left).key == slots.parse_period(right).key
        if key in {"baudrate", "csv_rotate_hours", "root_rotate_hours", "root_batch_size",
                   "device_reset_seconds"}:
            return float(left) == float(right)
    except (TypeError, ValueError):
        return False
    return left == right


def drop_default_values(raw: dict[str, Any], defaults: dict[str, Any]) -> None:
    """Remove reader settings that only repeat `defaults:` (or the built-in default)."""
    for key, builtin in BUILTIN_DEFAULTS.items():
        if key in {"csv_rotate", "root_rotate"}:
            kind = key.split("_")[0]
            try:
                inherited = load_slots().rotation_setting(defaults, {}, kind)
            except ValueError:
                continue
            if key in raw and same_setting(key, raw[key], inherited):
                del raw[key]
            continue
        if key in raw and same_setting(key, raw[key], defaults.get(key, builtin)):
            del raw[key]


def ordered_reader(raw: dict[str, Any]) -> dict[str, Any]:
    """Reader settings in a fixed, readable order; unknown keys keep their place before sensors."""
    ordered = {key: raw[key] for key in READER_KEY_ORDER if key in raw}
    ordered.update({key: value for key, value in raw.items() if key not in ordered and key != "sensors"})
    if "sensors" in raw:
        ordered["sensors"] = raw["sensors"]
    return ordered


class _FlowList(list):
    pass


class _FlowMap(dict):
    pass


class ConfigDumper(yaml.SafeDumper):
    """Writes readers.yaml like the examples: `outputs: [csv, root]`, `- {name: CH1}`,
    and list items indented under their key."""

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> Any:
        return super().increase_indent(flow, False)


ConfigDumper.add_representer(
    _FlowList, lambda dumper, value: dumper.represent_sequence("tag:yaml.org,2002:seq", value, flow_style=True)
)
ConfigDumper.add_representer(
    _FlowMap, lambda dumper, value: dumper.represent_mapping("tag:yaml.org,2002:map", value, flow_style=True)
)


def styled_config(data: dict[str, Any]) -> dict[str, Any]:
    """Mark the short lists and field mappings that are written on one line."""
    def style_section(section: dict[str, Any]) -> dict[str, Any]:
        section = dict(section)
        if isinstance(section.get("outputs"), list):
            section["outputs"] = _FlowList(section["outputs"])
        sensors = section.get("sensors")
        if isinstance(sensors, dict):
            section["sensors"] = {
                name: (
                    {**sensor, "fields": [
                        _FlowMap(field) if isinstance(field, dict) else field
                        for field in sensor.get("fields", [])
                    ]} if isinstance(sensor, dict) and isinstance(sensor.get("fields"), list) else sensor
                )
                for name, sensor in sensors.items()
            }
        return section

    styled = dict(data)
    if isinstance(styled.get("defaults"), dict):
        styled["defaults"] = style_section(styled["defaults"])
    styled["readers"] = {
        name: style_section(raw) if isinstance(raw, dict) else raw
        for name, raw in data["readers"].items()
    }
    if isinstance(styled.get("dashboards"), dict):
        # Keep layout rows on one line each: - [L2 latest, L2_Total latest]
        def style_board(board: Any) -> Any:
            if not (isinstance(board, dict) and isinstance(board.get("layout"), list)):
                return board
            rows = []
            for row in board["layout"]:
                if isinstance(row, list):
                    row = _FlowList(row)
                elif isinstance(row, dict) and isinstance(row.get("panels"), list):
                    row = _FlowMap({**row, "panels": _FlowList(row["panels"])})
                elif isinstance(row, dict):
                    row = _FlowMap(row)
                rows.append(row)
            return {**board, "layout": rows}
        styled["dashboards"] = {name: style_board(board) for name, board in styled["dashboards"].items()}
    return styled


def dump_config(data: dict[str, Any], stream: Any) -> None:
    yaml.dump(styled_config(data), stream, Dumper=ConfigDumper, sort_keys=False,
              default_flow_style=False, allow_unicode=True, width=100)


def looks_like_serial_port(port: str) -> bool:
    return port.startswith("/") or bool(re.fullmatch(r"COM\d+", port, re.IGNORECASE))


def ask_device_type(effective: dict[str, Any]) -> str:
    current = "pm" if is_power_meter(effective) else "serial"
    while True:
        answer = input(
            "  Device type: serial (values sent on a serial port) or pm (Thorlabs power "
            f"meter on USB) [{current}]: "
        ).strip().lower()
        if not answer:
            return current
        if answer in {"pm", "pm1xx", "meter", "power", "power meter", "powermeter", "thorlabs"}:
            return "pm"
        if answer in {"serial", "s"}:
            return "serial"
        print("  Please answer serial or pm.")


def make_power_meter(raw: dict[str, Any]) -> None:
    """Turn a reader into a power-meter reader: pm1xx block, no serial-only settings."""
    for key in SERIAL_ONLY_KEYS:
        raw.pop(key, None)
    raw.setdefault("pm1xx", {})
    if looks_like_serial_port(str(raw.get("port", ""))):
        raw["port"] = "auto"


def make_serial(raw: dict[str, Any]) -> None:
    """Turn a power-meter reader back into a serial reader."""
    raw.pop("pm1xx", None)
    if not looks_like_serial_port(str(raw.get("port", ""))):
        raw["port"] = "/dev/ttyACM0"
    fields = [
        field.get("name")
        for sensor in (raw.get("sensors") or {}).values() if isinstance(sensor, dict)
        for field in sensor.get("fields") or [] if isinstance(field, dict)
    ]
    if not fields or all(
        str(name or "").strip().lower().startswith(("power", "temp")) for name in fields
    ):
        raw["sensors"] = {"Sensor1": {"enabled": True, "channels": 1, "fields": [{"name": "CH1"}]}}


NO_READER_WARNING = """
WARNING: no reader is enabled, so nothing will be acquired.
{path} was saved with every reader set to enabled: false.
Edit it so it matches what your serial device sends:
  - one field per value, in the order the device sends them;
  - delimiter: the separator between the values (comma, tab, semicolon, space);
  - sample_line: one real line copied from the device;
  - enabled: true on the reader.
Ready-made setups are in examples/ (see examples/README.md). Then run the
launcher's validate command (./dashboard.sh validate or .\\dashboard.ps1 validate),
or run configure again and answer y.
"""


def configure(path: Path, available_ports: list[str]) -> None:
    data = read_yaml(path)
    defaults = data.get("defaults", {}) or {}
    readers = data["readers"]
    shown = f"{path.parent.name}/{path.name}"
    print(f"\nSet up the readers in {shown}. Press Enter to keep the value shown.\n")
    for name, raw in readers.items():
        if not isinstance(raw, dict):
            continue
        effective = reader_config(defaults, raw)
        default_enabled = bool(raw.get("enabled", False))
        answer = input(f"Enable reader '{name}'? [{'Y/n' if default_enabled else 'y/N'}]: ").strip().lower()
        enabled = default_enabled if not answer else answer in {"y", "yes"}
        raw["enabled"] = enabled
        if not enabled:
            continue
        if ask_device_type(effective) == "pm":
            make_power_meter(raw)
            configure_power_meter(raw, reader_config(defaults, raw))
        else:
            make_serial(raw)
            configure_serial(raw, reader_config(defaults, raw), defaults, available_ports)

        current_outputs = ",".join(
            normalize_outputs(effective.get("outputs", ["csv", "root"]))
        )
        answer = input(f"  Saved files csv, root, or csv,root [{current_outputs}]: ").strip()
        if answer:
            raw["outputs"] = list(normalize_outputs(answer))
        selected_outputs = normalize_outputs(raw.get("outputs", effective.get("outputs", ["csv", "root"])))
        slots = load_slots()
        for kind, label in (("csv", "CSV"), ("root", "ROOT")):
            if kind not in selected_outputs:
                continue
            try:
                current = slots.rotation_setting(defaults, raw, kind).text
            except ValueError:
                current = slots.DEFAULT_PERIOD
            while True:
                answer = input(f"  {label} rotation: 12h, 36h, 1d, 4d, 1w, or month [{current}]: ").strip()
                if not answer:
                    break
                try:
                    period = slots.parse_period(answer, f"{kind}_rotate")
                except ValueError as error:
                    print(f"  {error}")
                    continue
                raw.pop(f"{kind}_rotate_hours", None)
                raw[f"{kind}_rotate"] = period.text
                break
        answer = input(
            f"  Output basename [{effective.get('output_basename', name)}]: "
        ).strip()
        if answer:
            raw["output_basename"] = validate_output_basename(answer, str(name))
    for name, raw in list(readers.items()):
        if isinstance(raw, dict):
            drop_default_values(raw, defaults)
            readers[name] = ordered_reader(raw)
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            dump_config(data, stream)
        specs = load_specs(temporary, path.parent.parent, allow_none_enabled=True)
        validate_specs(specs, check_ports=False)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    if not specs:
        print(NO_READER_WARNING.format(path=shown))
        return
    print(f"\nSaved and validated {shown}")
    print("Next: run selftest, then start (or resetscripts if already running).")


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
            **(
                # Power meter: the USB bus, so the meter is found again after a replug
                # (189 = USB device nodes).
                # Time to return the meter to Local and close the files on stop.
                {"device_cgroup_rules": ["c 189:* rmw"], "stop_grace_period": "30s"}
                if spec.kind == "pm1xx"
                else {"devices": [f"{spec.port}:{spec.port}"]}
            ),
            "volumes": [
                # Relative to app/, the folder of the base compose.yaml.
                "../data:/app/data",
                "../config/readers.yaml:/app/readers.yaml:ro",
                *(["/dev/bus/usb:/dev/bus/usb"] if spec.kind == "pm1xx" else []),
                # Guards read their passwords/URLs from .env and run scripts from scripts/.
                *(["../.env:/app/.env:ro"] if spec.has_guards else []),
                *(["../scripts:/app/scripts:ro"] if spec.uses_commands else []),
            ],
            "command": [
                "python", "/app/reader.py",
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
                "--csv-rotate", spec.csv_rotate,
                "--root-rotate", spec.root_rotate,
                "--device-reset-seconds", str(spec.device_reset_seconds),
                *log_arguments(spec, "/app/data/logs"),
                *([] if spec.file_slots else ["--no-file-slots"]),
                "--csv-times", ",".join(spec.csv_times),
                *(["--project-root", "/app"] if spec.has_guards else []),
            ],
            "depends_on": {"influxdb": {"condition": "service_healthy"}},
            # Docker keeps at most 3 log files of 10 MB per reader (the default has no limit);
            # the lasting record is data/logs/<reader>_<date>.log.
            "logging": {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}},
            "labels": {"lab-dashboard.reader": "true", "lab-dashboard.reader-name": spec.name},
        }
    return yaml.safe_dump({"services": services}, sort_keys=False)


DEFAULT_DASHBOARD = "Serial Sensor Overview"
DEFAULT_DASHBOARD_UID = "serial-sensor-overview"
DEFAULT_DASHBOARD_FILE = "serial-overview.json"
GENERATED_MARKER = "Generated from config/readers.yaml"
DATASOURCE = {"type": "influxdb", "uid": "influxdb-main"}
# Grafana's built-in "-- Dashboard --" source: a panel reuses another panel's query result.
DASHBOARD_SOURCE = {"type": "datasource", "uid": "-- Dashboard --"}
GRAFANA_UNITS = {
    "a": "amp", "ma": "mamp", "v": "volt", "mv": "mvolt", "w": "watt", "kw": "kwatt",
    "c": "celsius", "°c": "celsius", "f": "fahrenheit", "ohm": "ohm", "hz": "hertz",
    "%": "percent", "percent": "percent", "pa": "pressurepa", "hpa": "pressurehpa",
    "g": "massg", "kg": "masskg", "s": "s", "ms": "ms",
}


def reader_dashboard(merged: dict[str, Any], reader_name: str) -> str:
    """Return the dashboard name a reader belongs to (default: Serial Sensor Overview)."""
    value = merged.get("dashboard", DEFAULT_DASHBOARD)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Reader '{reader_name}' dashboard must be non-empty text")
    return value.strip()


def dashboard_uid(name: str) -> str:
    """Stable Grafana UID for a dashboard name: 'Serial Sensor Overview' -> 'serial-sensor-overview'."""
    uid = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-")
    if not uid:
        raise ValueError(f"Dashboard name {name!r} must contain letters or numbers")
    return uid


def dashboard_file_name(uid: str) -> str:
    return DEFAULT_DASHBOARD_FILE if uid == DEFAULT_DASHBOARD_UID else f"serial-dashboard-{uid}.json"


def flux_string(value: str) -> str:
    """Quote text as a Flux string literal."""
    escaped = (
        value.replace("\\", "\\\\").replace('"', '\\"').replace("${", "\\${")
        .replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    )
    return f'"{escaped}"'


def grafana_unit(units: set[str]) -> str | None:
    """Return a Grafana unit when every channel of a graph shares one unit."""
    if len(units) != 1:
        return None
    unit = next(iter(units)).strip()
    if not unit:
        return None
    return GRAFANA_UNITS.get(unit.lower(), f"suffix: {unit}")


def dashboard_groups(path: Path) -> list[dict[str, Any]]:
    """Return one entry per enabled reader, each with its graph groups in YAML order.

    A graph holds the plotted channels of every enabled sensor of the reader that
    shares the same ``title`` (default: the sensor name). Fields with
    ``plot: false`` or ``skip: true`` are left out.
    """
    data = read_yaml(path)
    defaults = data.get("defaults", {}) or {}
    readers: list[dict[str, Any]] = []
    for reader_name, raw in data["readers"].items():
        if not isinstance(raw, dict) or not raw.get("enabled", False):
            continue
        merged = reader_config(defaults, raw)
        meter = is_power_meter(merged)
        pm1xx = load_pm1xx() if meter else None
        groups: dict[str, dict[str, Any]] = {}
        for sensor_name, sensor in merged.get("sensors", {}).items():
            if not isinstance(sensor, dict) or not sensor.get("enabled", False):
                continue
            plotted = [
                (str(field.get("name", f"CH{index}")), str(field.get("unit", "")))
                for index, field in enumerate(sensor.get("fields", []))
                if isinstance(field, dict)
                and not field.get("skip", False)
                and field.get("plot", True)
            ]
            colors = [
                (str(sensor_name), str(field.get("name", f"CH{index}")), str(field["color"]).strip().lower())
                for index, field in enumerate(sensor.get("fields", []))
                if isinstance(field, dict) and field.get("color")
                and not field.get("skip", False) and field.get("plot", True)
            ]
            if not plotted:
                continue
            title = str(sensor.get("title", sensor_name)).strip() or str(sensor_name)
            group = groups.setdefault(
                title, {"title": title, "sensors": [], "units": set(), "scale": [], "colors": []}
            )
            group["sensors"].append((str(sensor_name), [name for name, _ in plotted]))
            group["colors"].extend(colors)
            for name, unit in plotted:
                if pm1xx is not None and pm1xx.quantity_of(name) == "power":
                    # Stored in W; shown in the unit the field sets (mW, µW, ...).
                    unit, factor = pm1xx.power_unit(unit)
                    if factor != 1.0:
                        group["scale"].append((str(sensor_name), name, factor))
                group["units"].add(unit)
        readers.append(
            {
                "name": str(reader_name),
                "dashboard": reader_dashboard(merged, str(reader_name)),
                "setup": str(merged.get("setup", reader_name)),
                "measurement": str(merged.get("measurement", "arduino_data")),
                "port": str(merged.get("port", "")),
                "kind": "pm1xx" if meter else "serial",
                "guards": any(
                    isinstance(sensor, dict) and sensor.get("enabled", False) and sensor.get("guards")
                    for sensor in (merged.get("sensors") or {}).values()
                ),
                "groups": list(groups.values()),
            }
        )
    return readers


def channel_filter(group: dict[str, Any]) -> str:
    """Flux condition for the channels of one graph, written with == and or only.

    Plain tag comparisons let InfluxDB filter inside its storage engine
    (a pushdown); contains() would load every point of the setup into memory first.
    """
    parts = []
    for sensor, channels in group["sensors"]:
        channel_test = " or ".join(f"r.channel == {flux_string(channel)}" for channel in channels)
        if len(channels) > 1:
            channel_test = f"({channel_test})"
        parts.append(f"r.sensor == {flux_string(sensor)} and {channel_test}")
    if len(parts) == 1:
        return parts[0]
    return "(" + " or ".join(f"({part})" for part in parts) + ")"


def group_query(reader: dict[str, Any], group: dict[str, Any], latest: bool = False) -> str:
    """The query of one graph. A latest-values panel normally reuses the graph's
    result; it runs its own query (latest=True, ending in last()) only when its
    graph is not shown in the same dashboard section."""
    lines = [
        "from(bucket: v.defaultBucket)",
        "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)",
        f'  |> filter(fn: (r) => r._measurement == {flux_string(reader["measurement"])} and r._field == "value"',
        f'      and r.setup == {flux_string(reader["setup"])}',
        f"      and {channel_filter(group)})",
        "  |> last()" if latest
        else "  |> aggregateWindow(every: v.windowPeriod, fn: last, createEmpty: false)",
    ]
    if group.get("scale"):
        # Power is stored in W; convert to the unit set in readers.yaml for display only.
        expression = "r._value"
        for sensor, channel, factor in reversed(group["scale"]):
            expression = (
                f"if r.sensor == {flux_string(sensor)} and r.channel == {flux_string(channel)} "
                f"then r._value * {factor:.1f} else {expression}"
            )
        lines.append(f"  |> map(fn: (r) => ({{r with _value: {expression}}}))")
    lines.append('  |> yield(name: "series")')
    return "\n".join(lines)


# ----------------------------------------------------------------------------
# Dashboard layout: where each panel goes on Grafana's 24-column grid
# ----------------------------------------------------------------------------

GRID_WIDTH = 24
GRAPH_WIDTH = 18          # default layout: graph on the left, latest values on the right
GRAPH_HEIGHT = 9
LATEST_ROW_HEIGHT = 6     # layout rows that hold only latest-values panels
DASHBOARD_SETTING_KEYS = {"layout", "others"}


def reader_section_title(reader: dict[str, Any]) -> str:
    if reader.get("kind") == "pm1xx":
        return f"{reader['name']} (power meter {reader['port']})"
    return f"{reader['name']} ({reader['port']})"


def default_placements(readers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A section per reader; per graph, the graph with its latest values beside it."""
    placements: list[dict[str, Any]] = []
    y = 0
    for reader in readers:
        placements.append({"row": reader_section_title(reader), "y": y})
        y += 1
        for group in reader["groups"]:
            placements.append({"kind": "graph", "reader": reader, "group": group,
                               "x": 0, "y": y, "w": GRAPH_WIDTH, "h": GRAPH_HEIGHT})
            placements.append({"kind": "latest", "reader": reader, "group": group,
                               "x": GRAPH_WIDTH, "y": y, "w": GRID_WIDTH - GRAPH_WIDTH,
                               "h": GRAPH_HEIGHT})
            y += GRAPH_HEIGHT
    return placements


def dashboard_settings(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The optional top-level `dashboards:` section, checked."""
    section = data.get("dashboards")
    if section is None:
        return {}
    if not isinstance(section, dict):
        raise ValueError("dashboards must be a mapping of dashboard names")
    settings: dict[str, dict[str, Any]] = {}
    for name, value in section.items():
        label = f"dashboards: '{name}'"
        if value is None:
            value = {}
        if not isinstance(value, dict):
            raise ValueError(f"{label} must be a mapping (layout:, others:)")
        unknown = set(value) - DASHBOARD_SETTING_KEYS
        if unknown:
            raise ValueError(f"{label} has unknown setting(s): {', '.join(sorted(map(str, unknown)))}; "
                             "use layout and others")
        if "layout" in value and not isinstance(value["layout"], list):
            raise ValueError(f"{label} layout must be a list of rows")
        others = str(value.get("others", "show")).strip().lower()
        if others not in {"show", "hide"}:
            raise ValueError(f"{label} others must be show or hide")
        settings[str(name).strip()] = {"layout": value.get("layout"), "others": others}
    return settings


def dashboard_sensor_states(data: dict[str, Any]) -> dict[str, dict[tuple[str, str], str]]:
    """Every sensor of every reader (enabled or not), by dashboard:
    {dashboard: {(reader, sensor): "plotted" | "unplotted" | "disabled"}}."""
    defaults = data.get("defaults", {}) or {}
    states: dict[str, dict[tuple[str, str], str]] = {}
    for reader_name, raw in data["readers"].items():
        if not isinstance(raw, dict):
            continue
        merged = reader_config(defaults, raw)
        try:
            board = reader_dashboard(merged, str(reader_name))
        except ValueError:
            continue
        reader_on = bool(raw.get("enabled", False))
        sensors = merged.get("sensors") if isinstance(merged.get("sensors"), dict) else {}
        for sensor_name, sensor in sensors.items():
            if not isinstance(sensor, dict):
                continue
            if not (reader_on and sensor.get("enabled", False)):
                state = "disabled"
            elif any(isinstance(f, dict) and not f.get("skip", False) and f.get("plot", True)
                     for f in sensor.get("fields", []) or []):
                state = "plotted"
            else:
                state = "unplotted"
            states.setdefault(board, {})[(str(reader_name), str(sensor_name))] = state
    return states


def parse_panel_ref(text: Any, where: str) -> tuple[str, bool, int | None]:
    """'L2' -> graph, 'L2 latest' -> latest values; an optional ':width' (1-24)."""
    ref = str(text).strip()
    width = None
    match = re.fullmatch(r"(.+?)\s*:\s*(\d+)", ref)
    if match:
        ref, width = match.group(1).strip(), int(match.group(2))
        if not 1 <= width <= GRID_WIDTH:
            raise ValueError(f"{where}: width of '{text}' must be 1 to {GRID_WIDTH}")
    latest = False
    match = re.fullmatch(r"(.+?)\s+latest", ref, re.IGNORECASE)
    if match:
        ref, latest = match.group(1).strip(), True
    if not ref:
        raise ValueError(f"{where}: empty panel name")
    return ref, latest, width


def layout_rows(layout: list[Any], label: str) -> list[dict[str, Any]]:
    """Normalize layout entries to {"row": title} or {"panels": [...], "height": n|None}."""
    rows: list[dict[str, Any]] = []
    for number, entry in enumerate(layout, 1):
        where = f"{label} layout line {number}"
        if isinstance(entry, dict) and set(entry) == {"row"}:
            title = str(entry["row"] or "").strip()
            if not title:
                raise ValueError(f"{where}: row needs a title")
            rows.append({"row": title})
            continue
        height = None
        if isinstance(entry, dict):
            unknown = set(entry) - {"panels", "height"}
            if unknown or "panels" not in entry:
                raise ValueError(f"{where}: use a list of panels, {{row: Title}}, "
                                 "or {height: N, panels: [...]}")
            height = entry.get("height")
            if not isinstance(height, int) or isinstance(height, bool) or not 1 <= height <= 50:
                raise ValueError(f"{where}: height must be a whole number from 1 to 50")
            entry = entry["panels"]
        if isinstance(entry, str):
            # "| L2 latest | L2_Total latest |" or a single panel name
            entry = [part for part in (p.strip() for p in entry.split("|")) if part]
        if not isinstance(entry, list) or not entry:
            raise ValueError(f"{where}: a row needs at least one panel")
        rows.append({"panels": [parse_panel_ref(item, where) for item in entry],
                     "height": height, "where": where})
    return rows


def layout_placements(
    title: str,
    readers: list[dict[str, Any]],
    settings: dict[str, Any],
    states: dict[tuple[str, str], str],
) -> list[dict[str, Any]]:
    """Place the panels named in `layout:`; unlisted panels follow (others: show)."""
    label = f"Dashboard '{title}'"
    by_sensor: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    for reader in readers:
        for group in reader["groups"]:
            for sensor, _ in group["sensors"]:
                by_sensor.setdefault(sensor, []).append((reader, group))
    names = sorted({f"{s}" for s in by_sensor})

    def resolve(ref: str, where: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        matches = list(by_sensor.get(ref, []))
        qualified = None
        if not matches:
            for index in [i for i, char in enumerate(ref) if char == "."]:
                reader_name, sensor_name = ref[:index], ref[index + 1:]
                if (reader_name, sensor_name) in states:
                    qualified = (reader_name, sensor_name)
                    matches = [m for m in by_sensor.get(sensor_name, []) if m[0]["name"] == reader_name]
                    break
        if len(matches) > 1:
            choices = " or ".join(f"{reader['name']}.{ref}" for reader, _ in matches)
            raise ValueError(f"{where}: '{ref}' is a sensor of several readers; write {choices}")
        if matches:
            return matches[0]
        keys = [qualified] if qualified else [key for key in states if key[1] == ref]
        if keys and all(states[key] == "disabled" for key in keys):
            return None  # its reader or sensor is disabled: leave the panel out for now
        if keys:
            raise ValueError(f"{where}: sensor '{ref}' has no plotted fields (plot: false or skip: true)")
        raise ValueError(f"{where}: unknown panel '{ref}'. Use a sensor name, optionally followed by "
                         f"' latest'; sensors on this dashboard: {', '.join(names) or 'none'}")

    placements: list[dict[str, Any]] = []
    placed: dict[tuple[str, str, str], str] = {}   # panel -> the name that placed it
    y = 0
    for row in layout_rows(settings["layout"], label):
        if "row" in row:
            placements.append({"row": row["row"], "y": y})
            y += 1
            continue
        items = []
        for ref, latest, width in row["panels"]:
            target = resolve(ref, row["where"])
            if target is None:
                continue
            reader, group = target
            kind = "latest" if latest else "graph"
            key = (reader["name"], group["title"], kind)
            shown = f"{ref} latest" if latest else ref
            if key in placed:
                note = "" if placed[key] == shown else (
                    f" as '{placed[key]}' (sensors with the same title, '{group['title']}', "
                    "share one graph)"
                )
                raise ValueError(f"{row['where']}: '{shown}' is already placed{note}")
            placed[key] = shown
            items.append({"kind": kind, "reader": reader, "group": group, "w": width})
        if not items:
            continue
        fixed = sum(item["w"] for item in items if item["w"] is not None)
        free = [item for item in items if item["w"] is None]
        if fixed + len(free) > GRID_WIDTH:
            raise ValueError(f"{row['where']}: the panels are wider than {GRID_WIDTH} columns "
                             f"(widths given: {fixed}, panels without a width: {len(free)})")
        if free:
            base, extra = divmod(GRID_WIDTH - fixed, len(free))
            for index, item in enumerate(free):
                item["w"] = base + (1 if index < extra else 0)
        height = row["height"] or (
            LATEST_ROW_HEIGHT if all(item["kind"] == "latest" for item in items) else GRAPH_HEIGHT
        )
        x = 0
        for item in items:
            placements.append({**item, "x": x, "y": y, "h": height})
            x += item["w"]
        y += height

    if settings["others"] == "show":
        for reader in readers:
            missing = [
                (group, kind) for group in reader["groups"] for kind in ("graph", "latest")
                if (reader["name"], group["title"], kind) not in placed
            ]
            if not missing:
                continue
            placements.append({"row": reader_section_title(reader), "y": y})
            y += 1
            for group in reader["groups"]:
                kinds = [kind for g, kind in missing if g is group]
                if not kinds:
                    continue
                for kind in kinds:
                    x, w = (0, GRAPH_WIDTH) if kind == "graph" else (GRAPH_WIDTH, GRID_WIDTH - GRAPH_WIDTH)
                    placements.append({"kind": kind, "reader": reader, "group": group,
                                       "x": x, "y": y, "w": w, "h": GRAPH_HEIGHT})
                y += GRAPH_HEIGHT
    return placements


def guard_annotations(readers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Markers for guard events (trip, back to normal, ...) of this dashboard's readers."""
    setups = sorted({reader["setup"] for reader in readers if reader.get("guards")})
    if not setups:
        return []
    setup_test = " or ".join(f"r.setup == {flux_string(setup)}" for setup in setups)
    query = "\n".join([
        "from(bucket: v.defaultBucket)",
        "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)",
        f'  |> filter(fn: (r) => r._measurement == "guard_events" and r._field == "text" and ({setup_test}))',
        '  |> keep(columns: ["_time", "_value", "event"])',
        "  |> group()",
    ])
    return [{
        "name": "Guard events",
        "datasource": DATASOURCE,
        "enable": True,
        "iconColor": "red",
        "target": {"refId": "Anno", "query": query},
        "mappings": {"text": {"source": "field", "value": "_value"}},
    }]


def build_dashboard(
    title: str,
    readers: list[dict[str, Any]],
    settings: dict[str, Any] | None = None,
    states: dict[tuple[str, str], str] | None = None,
) -> dict[str, Any]:
    """Build one Grafana dashboard. Without a layout: a section per reader, and per
    graph group a time-series graph with a latest-values panel beside it."""
    if settings and settings.get("layout") is not None:
        placements = layout_placements(title, readers, settings, states or {})
    else:
        placements = default_placements(readers)

    # Ids in placement order; sections are counted by row headers.
    graphs: dict[tuple[str, str], tuple[int, int]] = {}
    section = 0
    for number, placement in enumerate(placements, 1):
        placement["id"] = number
        if "row" in placement:
            section += 1
        placement["section"] = section
        if placement.get("kind") == "graph":
            graphs[(placement["reader"]["name"], placement["group"]["title"])] = (number, section)

    display_name = "${__field.labels.sensor}/${__field.labels.channel}"
    panels: list[dict[str, Any]] = []
    for placement in placements:
        if "row" in placement:
            panels.append({"type": "row", "id": placement["id"], "title": placement["row"],
                           "collapsed": False,
                           "gridPos": {"h": 1, "w": GRID_WIDTH, "x": 0, "y": placement["y"]},
                           "panels": []})
            continue
        reader, group = placement["reader"], placement["group"]
        grid = {"h": placement["h"], "w": placement["w"], "x": placement["x"], "y": placement["y"]}
        unit = grafana_unit(group["units"])
        overrides = [color_override(*item) for item in group.get("colors", [])]
        defaults: dict[str, Any] = {"displayName": display_name}
        if unit:
            defaults["unit"] = unit
        if placement["kind"] == "graph":
            panels.append(
                {
                    "type": "timeseries",
                    "id": placement["id"],
                    "title": group["title"],
                    "datasource": DATASOURCE,
                    "gridPos": grid,
                    "fieldConfig": {
                        "defaults": {
                            **defaults,
                            "custom": {"drawStyle": "line", "lineInterpolation": "linear",
                                       "lineWidth": 1, "showPoints": "auto"},
                        },
                        "overrides": overrides,
                    },
                    "options": {
                        "legend": {"calcs": [], "displayMode": "list", "placement": "bottom",
                                   "showLegend": True},
                        "tooltip": {"mode": "multi", "sort": "none"},
                    },
                    "targets": [{"datasource": DATASOURCE, "refId": "A",
                                 "query": group_query(reader, group)}],
                }
            )
            continue
        graph = graphs.get((reader["name"], group["title"]))
        if graph is not None and graph[1] == placement["section"]:
            # No query of its own: the last value of the graph (same section, so
            # collapsing a section never leaves it without its source).
            source = DASHBOARD_SOURCE
            targets = [{"datasource": DASHBOARD_SOURCE, "refId": "A", "panelId": graph[0]}]
        else:
            source = DATASOURCE
            targets = [{"datasource": DATASOURCE, "refId": "A",
                        "query": group_query(reader, group, latest=True)}]
        panels.append(
            {
                "type": "stat",
                "id": placement["id"],
                "title": f"{group['title']} - latest",
                "datasource": source,
                "gridPos": grid,
                "fieldConfig": {
                    "defaults": {**defaults, "color": {"mode": "fixed", "fixedColor": "text"}},
                    "overrides": overrides,
                },
                "options": {
                    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "orientation": "horizontal",
                    "textMode": "value_and_name",
                    "colorMode": "value" if overrides else "none",   # value: numbers in their color
                    "graphMode": "none",
                    "justifyMode": "auto",
                    "wideLayout": True,
                    "showPercentChange": False,
                },
                "targets": targets,
            }
        )

    return {
        "annotations": {"list": guard_annotations(readers)},
        "description": f"{GENERATED_MARKER} by the launcher on start, startservices, and "
                       "resetscripts. Edits saved in Grafana are replaced on the next change; "
                       "use Save as for a custom copy.",
        "editable": True,
        "fiscalYearStartMonth": 0,
        "graphTooltip": 1,
        "id": None,
        "links": [],
        "panels": panels,
        "refresh": "5s",
        "schemaVersion": 41,
        "tags": ["serial", "influxdb", "generated"],
        "templating": {"list": []},
        "time": {"from": "now-30m", "to": "now"},
        "timepicker": {},
        "timezone": "browser",
        "title": title,
        "uid": dashboard_uid(title),
        "version": 1,
    }


def build_dashboards(path: Path) -> dict[str, dict[str, Any]]:
    """Return {uid: dashboard}, one dashboard per reader `dashboard` name, in YAML order,
    arranged by the optional `dashboards: <name>: layout:` section."""
    data = read_yaml(path)
    settings = dashboard_settings(data)
    states = dashboard_sensor_states(data)
    for name in settings:
        if name not in states:
            used = ", ".join(sorted(states)) or "none"
            raise ValueError(f"dashboards: '{name}' is not the dashboard of any reader "
                             f"(names must match dashboard: exactly; in use: {used})")
    by_name: dict[str, list[dict[str, Any]]] = {}
    for reader in dashboard_groups(path):
        by_name.setdefault(reader["dashboard"], []).append(reader)
    return {
        dashboard_uid(name): build_dashboard(name, readers, settings.get(name), states.get(name, {}))
        for name, readers in by_name.items()
    }


def is_generated_dashboard(path: Path) -> bool:
    """True for dashboard files this generator owns (never for hand-made JSON files)."""
    try:
        board = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(board, dict):
        return False
    if str(board.get("description", "")).startswith(GENERATED_MARKER):
        return True
    # The shipped starter dashboard of earlier versions had no marker.
    return path.name == DEFAULT_DASHBOARD_FILE and board.get("uid") == DEFAULT_DASHBOARD_UID


def write_dashboards(config_path: Path, directory: Path) -> dict[str, list[str]]:
    """Write every generated dashboard into `directory`, only when changed, and
    delete generated dashboard files that no reader uses any more."""
    boards = build_dashboards(config_path)
    directory.mkdir(parents=True, exist_ok=True)
    result: dict[str, list[str]] = {"updated": [], "unchanged": [], "removed": []}
    wanted: set[Path] = set()
    for uid, board in boards.items():
        target = directory / dashboard_file_name(uid)
        wanted.add(target)
        label = f"{board['title']} ({target.name})"
        content = json.dumps(board, indent=2, ensure_ascii=False) + "\n"
        if target.is_file() and target.read_text(encoding="utf-8") == content:
            result["unchanged"].append(label)
            continue
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(target)
        result["updated"].append(label)
    for path in sorted(directory.glob("*.json")):
        if path not in wanted and is_generated_dashboard(path):
            path.unlink()
            result["removed"].append(path.name)
    return result


def run_self_tests(
    specs: list[ReaderSpec], project_root: Path, config_path: Path | None = None
) -> int:
    with tempfile.TemporaryDirectory(prefix="lab-dashboard-self-test-") as temporary:
        for spec in specs:
            print(f"Self-testing {spec.name}...")
            command = [
                *reader_program(project_root), "--self-test",
                "--config", str((config_path or project_root / "config" / "readers.yaml").resolve()),
                "--reader", spec.name,
                "--data-dir", temporary,
                "--outputs", ",".join(spec.outputs),
                "--csv-times", ",".join(spec.csv_times),
            ]
            result = subprocess.run(command, check=False)
            if result.returncode:
                return result.returncode
    print("All enabled reader self-tests passed; temporary test files were removed.")
    if not test_actions(config_path or project_root / "config" / "readers.yaml", project_root):
        return 1
    return 0


STALE_STATUS_SECONDS = 60   # a running reader refreshes its guard status every 10 s


def _status_age(text: str) -> float | None:
    try:
        moment = datetime.strptime(text, "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return (datetime.now(timezone.utc) - moment).total_seconds()


def _number_text(value: Any) -> str:
    return f"{value:.6g}" if isinstance(value, (int, float)) else "?"


def _watched(entry: dict[str, Any]) -> tuple[str, str]:
    """(sensor, field) of a status entry, from its keys or from its label "Sensor.field above 4"."""
    if entry.get("sensor") and entry.get("field"):
        return str(entry["sensor"]), str(entry["field"])
    match = re.match(r"^(.+?)\.(.+) (?:above|below) ", str(entry.get("guard", "")))
    return (match.group(1), match.group(2)) if match else ("", "")


def show_guards(config_path: Path, project_root: Path) -> int:
    """./dashboard.sh guards: the outlet states, read now from the devices (nothing is
    switched), and each guard's state from data/logs/<reader>_guards.json."""
    actions_module = load_actions()
    data = read_yaml(config_path)
    actions = actions_module.parse_actions(data.get("actions"), workdir=project_root)
    defaults = data.get("defaults", {}) or {}
    readers: list[tuple[str, list[Any]]] = []
    for name, raw in data["readers"].items():
        if isinstance(raw, dict) and raw.get("enabled", False):
            guards = actions_module.reader_guards(reader_config(defaults, raw), actions)
            if guards:
                readers.append((str(name), guards))
    if not readers:
        print("No guards are configured: add guards: under a sensor and an actions: section "
              "(see examples/guards-and-actions.yaml).")
        return 0

    used = {a.name: a for _, guards in readers for g in guards for a in g.actions}
    secrets = actions_module.Secrets(project_root / ".env")
    print("Actions (read now; nothing is switched):")
    for name, action in used.items():
        if action.reads_state:
            try:
                state = action.state(secrets)
                shown = f"outlet {getattr(action, 'outlet', '?')}: {state.upper() if state else 'unknown'}"
            except Exception as error:
                shown = f"cannot read the state: {error}"
            where = f"netBooter {action.host}" if action.type_name == "netbooter" else action.type_name
            print(f"  {name:<20} {where:<28} {shown}")
        else:
            print(f"  {name:<20} {action.type_name} (cannot report a device state)")

    print("Guards:")
    logs = project_root / "data" / "logs"
    width = max(len(name) for name, _ in readers)
    for name, guards in readers:
        path = logs / f"{re.sub(r'[^A-Za-z0-9_.-]+', '_', name).strip('._') or 'reader'}_guards.json"
        try:
            status = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            status = None
        entries = list(status.get("guards", [])) if isinstance(status, dict) else []
        note = ""
        if status is None:
            note = "no status yet: the reader has not started with guards (start or resetscripts)"
        elif status.get("stopped"):
            note = f"reader stopped at {status.get('updated', '?')}; last known state shown"
        else:
            epoch = status.get("updated_epoch")
            age = (time.time() - epoch) if isinstance(epoch, (int, float)) else _status_age(status.get("updated", ""))
            if age is not None and age > STALE_STATUS_SECONDS:
                note = f"no update for {age / 60:.0f} min: is the reader running? (./dashboard.sh status)"
        if note:
            print(f"  {name:<{width}}  ({note})")
        for guard in guards:
            unit = ""
            entry = next((e for e in entries if e.get("guard") == guard.label), None)
            changed = None
            if entry is None:
                # The same field watched with other settings: readers.yaml changed after the
                # reader started (it reads readers.yaml only when it starts).
                entry = next((e for e in entries if _watched(e) == (guard.sensor, guard.field)), None)
                if entry is not None:
                    changed = entry.get("guard", "?")
            if entry is not None:
                entries.remove(entry)
                unit = f" {entry.get('unit')}" if entry.get("unit") else ""
            title = f"{guard.label}{unit}"
            flags = "  [dry run]" if guard.dry_run else ""
            if entry is None:
                why = ("not in the running reader: readers.yaml changed after it started; "
                       "run ./dashboard.sh resetscripts") if status is not None else "state unknown"
                print(f"  {name:<{width}}  {title:<32} {why}{flags}")
                continue
            state = "TRIPPED" if entry.get("state") == "tripped" else "armed"
            print(f"  {name:<{width}}  {title:<32} {state} since {entry.get('since', '?')}, "
                  f"now {_number_text(entry.get('value'))}{unit}{flags}")
            if changed:
                print(f"  {'':<{width}}  {'':<32} the running reader still uses \"{changed}\" "
                      "(readers.yaml changed after it started): run ./dashboard.sh resetscripts")
            last = (f"last event: {entry['last_event']} at {entry['last_event_time']}"
                    if entry.get("last_event") else "no event yet")
            print(f"  {'':<{width}}  {'':<32} {last}; does {', '.join(guard_action.name for guard_action in guard.actions)}")
    return 0


def test_actions(config_path: Path, project_root: Path) -> bool:
    """Check every action a guard of an enabled reader uses, without switching anything
    or sending a message: a netbooter reads its outlet states, http/notify check that
    the host answers, command checks that the program exists."""
    actions_module = load_actions()
    data = read_yaml(config_path)
    actions = actions_module.parse_actions(data.get("actions"), workdir=project_root)
    if not actions:
        return True
    defaults = data.get("defaults", {}) or {}
    used: dict[str, Any] = {}
    for raw in data["readers"].values():
        if isinstance(raw, dict) and raw.get("enabled", False):
            for guard in actions_module.reader_guards(reader_config(defaults, raw), actions):
                for action in guard.actions:
                    used[action.name] = action
    secrets = actions_module.Secrets(project_root / ".env")
    ok = True
    print("Testing actions (nothing is switched and no message is sent)...")
    for name, action in actions.items():
        if name not in used:
            print(f"  -- {name}: not used by any guard of an enabled reader")
            continue
        checks = [("", action.selftest)]
        if action.notifier is not None and action.type_name != "notify":
            checks.append(("message: ", action.notifier.selftest))
        for prefix, check in checks:
            try:
                print(f"  OK {name}: {prefix}{check(secrets)}")
            except Exception as error:
                ok = False
                print(f"  FAILED {name}: {prefix}{error}")
    if not ok:
        print("Some actions failed: check host, user, and the .env entries (./dashboard.sh secret NAME).")
    return ok


def run_manager(
    specs: list[ReaderSpec],
    project_root: Path,
    manager_stop_file: Path | None = None,
    config_path: Path | None = None,
) -> int:
    stop_dir = project_root / "app" / "runtime" / "stop-files"
    stop_dir.mkdir(parents=True, exist_ok=True)
    processes: dict[str, subprocess.Popen[Any]] = {}
    stop_files: dict[str, Path] = {}

    def start(spec: ReaderSpec) -> subprocess.Popen[Any]:
        stop_file = stop_dir / f"{spec.slug}.stop"
        stop_file.unlink(missing_ok=True)
        stop_files[spec.name] = stop_file
        command = [
            *reader_program(project_root),
            *reader_arguments(spec, project_root, stop_file, config_path),
        ]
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
    parser.add_argument("--print-meters", action="store_true", help="Ports of power-meter readers")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--guards", action="store_true",
                        help="Show outlet states (read-only) and the state of every guard")
    parser.add_argument("--run", action="store_true")
    parser.add_argument(
        "--write-dashboards",
        type=Path,
        default=None,
        help="Write the Grafana dashboards generated from readers.yaml into this directory",
    )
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
        specs = load_specs(config_path, project_root, allow_none_enabled=bool(args.write_dashboards))
        validate_specs(specs, args.check_ports)
        if args.validate:
            for spec in specs:
                where = (
                    f"power meter {spec.port}" if spec.kind == "pm1xx"
                    else f"{spec.port} @ {spec.baudrate}"
                )
                print(f"OK {spec.name}: {where}, outputs={','.join(spec.outputs)}")
                for line in slot_previews(spec):
                    print(line)
            # Builds every dashboard, so layout mistakes show up here, not at start.
            boards = build_dashboards(config_path)
            settings = dashboard_settings(read_yaml(config_path))
            for board in boards.values():
                if (settings.get(board["title"]) or {}).get("layout") is not None:
                    shown = sum(1 for panel in board["panels"] if panel["type"] != "row")
                    print(f"OK dashboard {board['title']}: layout, {shown} panels")
            return 0
        if args.write_dashboards:
            result = write_dashboards(config_path, args.write_dashboards.resolve())
            if not specs:
                print("No reader is enabled: no Grafana dashboards are generated.")
            for state in ("updated", "unchanged", "removed"):
                for label in result[state]:
                    print(f"Dashboard {state}: {label}")
            return 0
        if args.print_compose:
            print(compose_overlay(specs), end="")
            return 0
        if args.print_ports:
            for spec in specs:
                if spec.kind == "serial":
                    print(spec.port)
            return 0
        if args.print_meters:
            for spec in specs:
                if spec.kind == "pm1xx":
                    print(spec.port)
            return 0
        if args.guards:
            return show_guards(config_path, project_root)
        if args.self_test:
            return run_self_tests(specs, project_root, config_path)
        if args.run:
            return run_manager(specs, project_root, args.manager_stop_file, config_path)
        raise ValueError(
            "Select --validate, --configure, --print-compose, --print-ports, --self-test, "
            "--write-dashboards, or --run"
        )
    except Exception as error:
        print(f"FATAL: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
