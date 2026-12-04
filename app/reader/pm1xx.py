"""Thorlabs PM100/PM103/PM400 power meters over USB (VISA/USBTMC).

The SCPI usage follows pm1xx_datalogger (github.com/jairodre/pm1xx_datalogger):
*IDN? identification, SENSE:CORR:WAV for the wavelength, the same bandwidth
command fallbacks, SYST:SENS:IDN? for the sensor head, MEAS:POW? for power and
MEAS:TEMP? only when the sensor head reports a temperature sensor.

pyvisa is imported only when a real meter is opened, so serial-only readers do
not need it. SimulatedResourceManager stands in for a meter in selftest and
tests, and with --simulate-meter for trying the pipeline without hardware.
"""

from __future__ import annotations

import math
import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

THORLABS_VENDOR_ID = "0x1313"
QUANTITIES = {"power": "W", "temperature": "C"}
FIELD_NAME_RULE = (
    "must start with power or temp, in any letter case "
    "(for example power, Power2, POWER_laser, temperature, Temp_head)"
)


def quantity_of(name: Any) -> str | None:
    """Return the quantity a power-meter field reads, from the start of its name.

    power, Power1, POWER_laser -> power; temp, Temperature, TEMP_head2 -> temperature.
    Anything else -> None.
    """
    key = str(name or "").strip().lower()
    if key.startswith("power"):
        return "power"
    if key.startswith("temp"):
        return "temperature"
    return None
BANDWIDTHS = {"high", "low"}


@dataclass
class MeterChoice:
    resource: str
    model: str
    serial: str
    firmware: str = ""


@dataclass
class Pm1xxSettings:
    sample_rate_hz: float = 10.0
    wavelength_nm: float | None = None
    bandwidth: str | None = None
    visa_backend: str = "@py"


def parse_settings(block: Any, reader_name: str = "") -> Pm1xxSettings:
    """Validate the `pm1xx:` block of a reader."""
    label = f"Reader '{reader_name}' " if reader_name else ""
    if block is None:
        block = {}
    if not isinstance(block, dict):
        raise ValueError(f"{label}pm1xx must be a mapping such as {{sample_rate_hz: 10}}")
    unknown = set(block) - {"sample_rate_hz", "wavelength_nm", "bandwidth", "visa_backend"}
    if unknown:
        raise ValueError(f"{label}pm1xx has unknown setting(s): {', '.join(sorted(unknown))}")
    try:
        rate = float(block.get("sample_rate_hz", 10))
    except (TypeError, ValueError):
        raise ValueError(f"{label}pm1xx sample_rate_hz must be a number") from None
    if not math.isfinite(rate) or rate <= 0 or rate > 1000:
        raise ValueError(f"{label}pm1xx sample_rate_hz must be above 0 and at most 1000")
    wavelength = block.get("wavelength_nm")
    if wavelength is not None:
        try:
            wavelength = float(wavelength)
        except (TypeError, ValueError):
            raise ValueError(f"{label}pm1xx wavelength_nm must be a number") from None
        if not math.isfinite(wavelength) or wavelength <= 0:
            raise ValueError(f"{label}pm1xx wavelength_nm must be a positive number")
    bandwidth = block.get("bandwidth")
    if bandwidth is not None:
        bandwidth = str(bandwidth).strip().lower()
        if bandwidth not in BANDWIDTHS:
            raise ValueError(f"{label}pm1xx bandwidth must be high or low")
    backend = str(block.get("visa_backend", "@py")).strip() or "@py"
    return Pm1xxSettings(rate, wavelength, bandwidth, backend)


def default_sensors() -> dict[str, Any]:
    """Sensors used when a power-meter reader lists none: one `power` field in W,
    drawn in a graph titled "Optical power"."""
    return {"PM": {"enabled": True, "title": "Optical power", "fields": [{"name": "power", "unit": "W"}]}}


def infer_serial_from_resource(resource: str) -> str:
    # Typical USBTMC resource: USB0::0x1313::0x8078::P1234567::INSTR
    match = re.search(r"::([A-Za-z0-9_-]+)::INSTR$", resource, re.IGNORECASE)
    return match.group(1) if match else resource


def parse_idn(idn: str, resource: str) -> MeterChoice | None:
    """Return the meter described by an *IDN? answer, or None if it is not a Thorlabs PM."""
    parts = [part.strip() for part in idn.split(",")]
    upper = idn.upper()
    model = parts[1] if len(parts) > 1 else ""
    if re.fullmatch(r"PM\d+[A-Z]*", model.upper()) and ("THORLABS" in upper or model):
        serial = parts[2] if len(parts) > 2 and parts[2] else infer_serial_from_resource(resource)
        firmware = parts[3] if len(parts) > 3 else ""
        return MeterChoice(resource, model, serial, firmware)
    if THORLABS_VENDOR_ID.upper() in resource.upper():
        # Some stacks do not answer *IDN?; fall back to the USB vendor ID.
        return MeterChoice(resource, "PM-UNKNOWN", infer_serial_from_resource(resource))
    return None


def discover(rm: Any) -> list[MeterChoice]:
    """Find Thorlabs power meters among the VISA resources."""
    meters: list[MeterChoice] = []
    try:
        resources = rm.list_resources("USB?*::INSTR")  # USB only: no slow network scan
    except Exception:
        resources = rm.list_resources()
    for resource in resources:
        upper = resource.upper()
        if "ASRL" in upper or not ("USB" in upper or THORLABS_VENDOR_ID.upper() in upper):
            continue
        inst = None
        try:
            inst = rm.open_resource(resource, timeout=3000, chunk_size=1024)
            inst.write_termination = "\n"
            inst.read_termination = "\n"
            try:
                idn = inst.query("*IDN?").strip()
            except Exception:
                idn = ""
            choice = parse_idn(idn, resource)
            if choice:
                meters.append(choice)
        except Exception:
            continue
        finally:
            if inst is not None:
                try:
                    inst.close()
                except Exception:
                    pass
    return meters


def select(meters: list[MeterChoice], port: str) -> MeterChoice:
    """Pick the meter for `port`: auto, a serial number, or a full VISA resource."""
    wanted = port.strip()
    found = ", ".join(f"{m.model} {m.serial}" for m in meters) or "none"
    if wanted.lower() in {"", "auto"}:
        if len(meters) == 1:
            return meters[0]
        if not meters:
            raise LookupError("No Thorlabs power meter was found on USB")
        raise LookupError(
            f"{len(meters)} power meters are connected ({found}); set port: to the serial "
            "number of the one this reader should use"
        )
    for meter in meters:
        if wanted == meter.resource or wanted.upper() == meter.serial.upper():
            return meter
    raise LookupError(f"Power meter {wanted} was not found (connected: {found})")


def sensor_has_temperature(sensor_id: str) -> bool:
    """Bit 256 in the sixth SYST:SENS:IDN? field means the head has a temperature sensor.

    An unparseable or shorter answer counts as *not supported*, so MEAS:TEMP?
    is never sent blindly (same rule as pm1xx_gui.py).
    """
    fields = [part.strip() for part in sensor_id.split(",")]
    if len(fields) < 6:
        return False
    try:
        return bool(int(fields[5], 0) & 256)
    except ValueError:
        return False


def _query_text(inst: Any, command: str) -> str:
    try:
        return inst.query(command).strip()
    except Exception:
        return ""


def _query_float(inst: Any, command: str) -> float:
    try:
        return float(inst.query(command).strip())
    except Exception:
        return float("nan")


class Pm1xxMeter:
    """One power meter: connect, apply settings, and read power/temperature."""

    def __init__(
        self,
        port: str,
        settings: Pm1xxSettings,
        resource_manager_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self.port = port
        self.settings = settings
        self._factory = resource_manager_factory or _pyvisa_resource_manager
        self._rm: Any = None
        self._inst: Any = None
        self.temperature_supported = False
        self.info: dict[str, str] = {}

    def connect(self) -> dict[str, str]:
        """Open the meter, apply wavelength/bandwidth, and return metadata."""
        self.close()
        self._rm = self._factory(self.settings.visa_backend)
        choice = select(discover(self._rm), self.port)
        inst = self._rm.open_resource(choice.resource, timeout=5000, chunk_size=4096)
        inst.write_termination = "\n"
        inst.read_termination = "\n"
        self._inst = inst
        connected = datetime.now(timezone.utc).isoformat()

        if self.settings.wavelength_nm is not None:
            inst.write(f"SENSE:CORR:WAV {self.settings.wavelength_nm:g}")
        wavelength_set = _query_float(inst, "SENSE:CORR:WAV?")

        bandwidth_set = "unchanged"
        if self.settings.bandwidth is not None:
            bandwidth_set = self._set_bandwidth(self.settings.bandwidth)
        bandwidth_readback = (
            _query_text(inst, "INP:PDI:FILT:LPAS:STAT?") or "not reported by the meter"
        )

        sensor_id = ""
        for command in ("SYST:SENS:IDN?", "SYST:SENS:TYPE?", "SENS:IDN?"):
            sensor_id = _query_text(inst, command)
            if sensor_id:
                break
        self.temperature_supported = sensor_has_temperature(sensor_id)

        self.info = {
            "meter_connected_utc": connected,
            "meter_model": choice.model,
            "meter_serial": choice.serial,
            "meter_firmware": choice.firmware or "unknown",
            "visa_resource": choice.resource,
            "visa_backend": self.settings.visa_backend,
            "sensor_head": sensor_id or "unknown",
            "wavelength_nm_requested": (
                f"{self.settings.wavelength_nm:g}" if self.settings.wavelength_nm is not None
                else "unchanged"
            ),
            "wavelength_nm_set": f"{wavelength_set:g}" if math.isfinite(wavelength_set) else "unknown",
            "bandwidth_requested": self.settings.bandwidth or "unchanged",
            "bandwidth_set": bandwidth_set,
            "bandwidth_readback": bandwidth_readback,
            "range_mode": self._range_mode(),
            "sample_rate_hz": f"{self.settings.sample_rate_hz:g}",
            "temperature_supported": "yes" if self.temperature_supported else "no",
        }
        return dict(self.info)

    def _set_bandwidth(self, mode: str) -> str:
        # PM-family SCPI differs across models/firmware; same fallbacks as pm1xx_logger.py.
        target = "LOW" if mode == "low" else "HIGH"
        for command in (
            f"SENSE:POW:DC:BANDWIDTH {target}",
            f"SENSE:POW:DC:BANDWIDTH {target[0]}",
            f"SENS:POW:DC:BAND {target}",
        ):
            try:
                self._inst.write(command)
                return target
            except Exception:
                continue
        return "UNSET"

    def _range_mode(self) -> str:
        for command in ("SENS:POW:RANG:AUTO?", "SENSE:POW:RANGE:AUTO?"):
            auto = _query_text(self._inst, command).upper()
            if auto in {"1", "ON"}:
                return "AUTO"
            if auto in {"0", "OFF"}:
                manual = _query_float(self._inst, "SENS:POW:RANG?")
                return f"MANUAL {manual:.6g}W" if math.isfinite(manual) else "MANUAL"
        return "unknown"

    def read(self, quantity: str) -> float:
        """Read one quantity; temperature is NaN when the head has no sensor."""
        if self._inst is None:
            raise ConnectionError("The power meter is not connected")
        kind = quantity_of(quantity)
        if kind == "power":
            return float(self._inst.query("MEAS:POW?").strip())
        if kind == "temperature":
            if not self.temperature_supported:
                return float("nan")
            return float(self._inst.query("MEAS:TEMP?").strip())
        raise ValueError(f"Unknown power-meter quantity: {quantity}")

    def close(self) -> None:
        for item in (self._inst, self._rm):
            if item is not None:
                try:
                    item.close()
                except Exception:
                    pass
        self._inst = None
        self._rm = None


def _pyvisa_resource_manager(backend: str) -> Any:
    import warnings

    import pyvisa

    # pyvisa-py warns about optional network-discovery packages; only USB is used here.
    warnings.filterwarnings("ignore", category=UserWarning, module="pyvisa_py")
    return pyvisa.ResourceManager(backend)


# ----------------------------------------------------------------------------
# Simulated meter for selftest, tests, and --simulate-meter
# ----------------------------------------------------------------------------

@dataclass
class _SimulatedState:
    wavelength_nm: float = 1550.0
    bandwidth_low: bool = False
    commands: list[str] = field(default_factory=list)


class SimulatedInstrument:
    """Answers the SCPI commands Pm1xxMeter uses, like a PM103 with an S120C head."""

    def __init__(self, serial: str, state: _SimulatedState, temperature: bool) -> None:
        self.serial = serial
        self.state = state
        self.temperature = temperature
        self.write_termination = "\n"
        self.read_termination = "\n"

    def write(self, command: str) -> None:
        self.state.commands.append(command)
        upper = command.upper()
        if upper.startswith("SENSE:CORR:WAV "):
            self.state.wavelength_nm = float(command.split()[-1])
        elif "BAND" in upper:
            self.state.bandwidth_low = command.split()[-1].upper().startswith("L")

    def query(self, command: str) -> str:
        self.state.commands.append(command)
        upper = command.upper()
        if upper == "*IDN?":
            return f"Thorlabs,PM103,{self.serial},1.0.0\n"
        if upper == "SENSE:CORR:WAV?":
            return f"{self.state.wavelength_nm:.1f}\n"
        if upper == "INP:PDI:FILT:LPAS:STAT?":
            return "1\n" if self.state.bandwidth_low else "0\n"
        if upper == "SYST:SENS:IDN?":
            flags = 256 | 1 if self.temperature else 1
            return f"S120C,{self.serial}S,01-Jan-2026,1,18,{flags}\n"
        if upper in {"SENS:POW:RANG:AUTO?", "SENSE:POW:RANGE:AUTO?"}:
            return "1\n"
        if upper == "MEAS:POW?":
            return f"{0.5 + random.uniform(-0.01, 0.01):.6E}\n"
        if upper == "MEAS:TEMP?":
            return f"{21.0 + random.uniform(-0.1, 0.1):.2f}\n"
        raise RuntimeError(f"Simulated meter does not know {command!r}")

    def close(self) -> None:
        pass


class SimulatedResourceManager:
    """A VISA resource manager with one simulated PM103 (or several, for tests)."""

    def __init__(self, serials: tuple[str, ...] = ("P0000001",), temperature: bool = True) -> None:
        self.serials = serials
        self.temperature = temperature
        self.state = _SimulatedState()

    def list_resources(self, query: str = "?*::INSTR") -> tuple[str, ...]:
        return tuple(f"USB0::0x1313::0x8078::{serial}::INSTR" for serial in self.serials)

    def open_resource(self, resource: str, **_: Any) -> SimulatedInstrument:
        return SimulatedInstrument(infer_serial_from_resource(resource), self.state, self.temperature)

    def close(self) -> None:
        pass
