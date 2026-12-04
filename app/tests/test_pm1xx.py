from __future__ import annotations

import importlib.util
import math
import sys
import unittest
from pathlib import Path


# Tests live in app/tests/: ROOT is the project folder, APP its app/ folder.
ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"
SPEC = importlib.util.spec_from_file_location("pm1xx", APP / "reader" / "pm1xx.py")
assert SPEC and SPEC.loader
pm1xx = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = pm1xx
SPEC.loader.exec_module(pm1xx)


def meter(port: str = "auto", serials: tuple[str, ...] = ("P0044739",), temperature: bool = True,
          **settings: object) -> "pm1xx.Pm1xxMeter":
    return pm1xx.Pm1xxMeter(
        port,
        pm1xx.parse_settings(settings),
        lambda backend: pm1xx.SimulatedResourceManager(serials, temperature),
    )


class SettingsTests(unittest.TestCase):
    def test_defaults_and_values(self) -> None:
        default = pm1xx.parse_settings(None)
        self.assertEqual((default.sample_rate_hz, default.wavelength_nm, default.bandwidth), (10.0, None, None))
        self.assertEqual(default.visa_backend, "@py")
        chosen = pm1xx.parse_settings({"sample_rate_hz": 20, "wavelength_nm": 1470, "bandwidth": "LOW"})
        self.assertEqual((chosen.sample_rate_hz, chosen.wavelength_nm, chosen.bandwidth), (20.0, 1470.0, "low"))

    def test_rejected_settings(self) -> None:
        for block, message in (
            ({"sample_rate_hz": 0}, "sample_rate_hz"),
            ({"sample_rate_hz": "fast"}, "sample_rate_hz"),
            ({"wavelength_nm": -5}, "wavelength_nm"),
            ({"bandwidth": "medium"}, "bandwidth must be high or low"),
            ({"rate_hz": 10}, "unknown setting"),
            ("10 Hz", "must be a mapping"),
        ):
            with self.subTest(block=block), self.assertRaisesRegex(ValueError, message):
                pm1xx.parse_settings(block, "laser")


class SelectionTests(unittest.TestCase):
    def test_idn_parsing(self) -> None:
        pm103 = pm1xx.parse_idn("Thorlabs,PM103,P0044739,1.2.3", "USB0::0x1313::0x80B6::P0044739::INSTR")
        self.assertEqual((pm103.model, pm103.serial, pm103.firmware), ("PM103", "P0044739", "1.2.3"))
        self.assertEqual(pm1xx.parse_idn("Thorlabs,PM400,P1,2.0", "USB0::0x1313::0x8075::P1::INSTR").model, "PM400")
        fallback = pm1xx.parse_idn("", "USB0::0x1313::0x8078::P7::INSTR")
        self.assertEqual((fallback.model, fallback.serial), ("PM-UNKNOWN", "P7"))
        self.assertIsNone(pm1xx.parse_idn("Keysight,34465A,MY1,1", "USB0::0x2A8D::0x0101::MY1::INSTR"))

    def test_auto_serial_and_resource(self) -> None:
        self.assertEqual(meter().connect()["meter_serial"], "P0044739")
        self.assertEqual(meter("p2", ("P1", "P2")).connect()["meter_serial"], "P2")
        self.assertEqual(meter("USB0::0x1313::0x8078::P1::INSTR", ("P1", "P2")).connect()["meter_serial"], "P1")
        with self.assertRaisesRegex(LookupError, "2 power meters are connected .*set port:"):
            meter("auto", ("P1", "P2")).connect()
        with self.assertRaisesRegex(LookupError, "No Thorlabs power meter"):
            meter("auto", ()).connect()
        with self.assertRaisesRegex(LookupError, "P9 was not found"):
            meter("P9", ("P1",)).connect()


class MeterTests(unittest.TestCase):
    def test_connect_applies_and_reports_settings(self) -> None:
        device = meter(sample_rate_hz=20, wavelength_nm=1470, bandwidth="low")
        info = device.connect()
        self.assertEqual(info["meter_model"], "PM103")
        self.assertEqual(info["wavelength_nm_requested"], "1470")
        self.assertEqual(info["wavelength_nm_set"], "1470")
        self.assertEqual((info["bandwidth_requested"], info["bandwidth_set"]), ("low", "LOW"))
        self.assertEqual(info["range_mode"], "AUTO")
        self.assertEqual(info["sample_rate_hz"], "20")
        self.assertEqual(info["temperature_supported"], "yes")
        self.assertTrue(info["meter_connected_utc"].endswith("+00:00"))
        self.assertGreater(device.read("power"), 0)
        self.assertTrue(math.isfinite(device.read("temperature")))

    def test_unchanged_settings_are_not_sent(self) -> None:
        device = meter()
        info = device.connect()
        self.assertEqual((info["wavelength_nm_requested"], info["bandwidth_set"]), ("unchanged", "unchanged"))
        sent = device._rm.state.commands
        self.assertFalse(any(c.upper().startswith("SENSE:CORR:WAV ") for c in sent))
        self.assertFalse(any("BAND" in c.upper() and not c.endswith("?") for c in sent))

    def test_head_without_temperature_sensor(self) -> None:
        device = meter(temperature=False)
        self.assertEqual(device.connect()["temperature_supported"], "no")
        self.assertTrue(math.isnan(device.read("temperature")))
        self.assertNotIn("MEAS:TEMP?", device._rm.state.commands)

    def test_temperature_flag_parsing(self) -> None:
        self.assertTrue(pm1xx.sensor_has_temperature("S120C,1,date,1,18,257"))
        self.assertFalse(pm1xx.sensor_has_temperature("S120C,1,date,1,18,1"))
        self.assertFalse(pm1xx.sensor_has_temperature("S120C"))

    def test_field_names_choose_the_quantity(self) -> None:
        for name in ("power", "Power", "POWER2", "power_laser1", "PowerLaser"):
            self.assertEqual(pm1xx.quantity_of(name), "power", name)
        for name in ("temp", "TEMP2", "Temperature", "temperature_head", "Temp-1"):
            self.assertEqual(pm1xx.quantity_of(name), "temperature", name)
        for name in ("voltage", "laser_power", "PM103", "", None):
            self.assertIsNone(pm1xx.quantity_of(name), name)

    def test_power_units(self) -> None:
        self.assertEqual(pm1xx.power_unit(""), ("W", 1.0))
        self.assertEqual(pm1xx.power_unit("mW"), ("mW", 1e3))
        for unit in ("uW", "µW", "\u03bcW"):
            self.assertEqual(pm1xx.power_unit(unit), ("µW", 1e6))
        self.assertEqual(pm1xx.power_unit("pW"), ("pW", 1e12))
        for unit in ("kW", "MW", "dBm", "A"):
            with self.assertRaisesRegex(ValueError, "power unit must be one of"):
                pm1xx.power_unit(unit)

    def test_read_with_custom_field_names(self) -> None:
        device = meter()
        device.connect()
        self.assertGreater(device.read("Power_laser1"), 0)
        self.assertTrue(math.isfinite(device.read("TEMP_head")))
        with self.assertRaisesRegex(ValueError, "Unknown power-meter quantity"):
            device.read("voltage")

    def test_close_returns_meter_to_local(self) -> None:
        device = meter()
        device.connect()
        commands = device._rm.state.commands
        # discovery opened the meter for *IDN? and gave it back before the real session
        self.assertIn("<REN deassert_gtl>", commands[: commands.index("*IDN?") + 2])
        self.assertTrue(device.close())
        self.assertEqual(commands[-1], "<REN deassert_gtl>")
        self.assertFalse(device.close())  # nothing open any more

    def test_failed_local_handoff_still_closes(self) -> None:
        warnings: list[str] = []
        device = pm1xx.Pm1xxMeter("auto", pm1xx.Pm1xxSettings(10.0, None, None, "@py"),
                                  lambda backend: pm1xx.SimulatedResourceManager(),
                                  on_warning=warnings.append)
        device.connect()
        closed: list[bool] = []
        device._inst.control_ren = lambda mode: (_ for _ in ()).throw(OSError("unplugged"))
        device._inst.close = lambda: closed.append(True)
        self.assertFalse(device.close())
        self.assertEqual(closed, [True])
        self.assertIn("Could not return USB0::0x1313::0x8078::P0000001::INSTR to Local: unplugged", warnings[0])
        with self.assertRaisesRegex(ConnectionError, "not connected"):
            device.read("power")

    def test_read_requires_connection(self) -> None:
        with self.assertRaisesRegex(ConnectionError, "not connected"):
            meter().read("power")


if __name__ == "__main__":
    unittest.main()
