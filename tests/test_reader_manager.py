from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import yaml


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "reader_manager", ROOT / "reader" / "reader_manager.py"
)
assert SPEC and SPEC.loader
manager = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = manager
SPEC.loader.exec_module(manager)


def reader(port: str, fields: list[dict[str, str]] | None = None) -> dict:
    fields = fields or [{"name": "value"}]
    return {
        "enabled": True,
        "port": port,
        "sample_line": ",".join("1" for _ in fields),
        "sensors": {"Sensor": {"enabled": True, "fields": fields}},
    }


class ReaderManagerTests(unittest.TestCase):
    def test_three_enabled_readers_generate_three_services(self) -> None:
        config = {
            "defaults": {
                "baudrate": 115200,
                "outputs": ["csv", "root"],
                "csv_rotate_hours": 12,
                "root_rotate_hours": 48,
            },
            "readers": {
                "rtd": reader("/dev/ttyACM0"),
                "scale": {**reader("/dev/ttyACM1"), "outputs": ["csv"]},
                "opc4": {**reader("/dev/ttyACM2"), "outputs": ["root"]},
            },
        }
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            specs = manager.load_specs(path, ROOT)
        self.assertEqual(len(specs), 3)
        overlay = yaml.safe_load(manager.compose_overlay(specs))
        self.assertEqual(
            set(overlay["services"]),
            {"serial-reader-rtd", "serial-reader-scale", "serial-reader-opc4"},
        )
        command = overlay["services"]["serial-reader-rtd"]["command"]
        self.assertIn("csv,root", command)
        self.assertIn("csv", overlay["services"]["serial-reader-scale"]["command"])
        self.assertIn("root", overlay["services"]["serial-reader-opc4"]["command"])
        self.assertNotIn("--bucket", command)
        self.assertIn("--csv-rotate-hours", command)
        self.assertIn("--root-rotate-hours", command)
        self.assertIn("12.0", command)
        self.assertIn("48.0", command)
        self.assertIn("--reader", command)
        self.assertIn("/app/readers.yaml", command)

    def test_output_specific_rotation_defaults_do_not_require_both_outputs(self) -> None:
        config = {
            "readers": {
                "csv_only": {**reader("/dev/ttyACM0"), "outputs": ["csv"]},
                "root_only": {**reader("/dev/ttyACM1"), "outputs": ["root"]},
                "both": {**reader("/dev/ttyACM2"), "outputs": ["csv", "root"]},
            }
        }
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            specs = manager.load_specs(path, ROOT)
        outputs_by_name = {spec.name: spec.outputs for spec in specs}
        self.assertEqual(outputs_by_name["csv_only"], ("csv",))
        self.assertEqual(outputs_by_name["root_only"], ("root",))
        self.assertEqual(outputs_by_name["both"], ("csv", "root"))
        self.assertTrue(all(spec.csv_rotate_hours == 24 for spec in specs))
        self.assertTrue(all(spec.root_rotate_hours == 24 for spec in specs))

    def test_legacy_shared_rotation_remains_a_fallback(self) -> None:
        config = {"defaults": {"rotate_hours": 6}, "readers": {"one": reader("COM5")}}
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            spec = manager.load_specs(path, ROOT)[0]
        self.assertEqual(spec.csv_rotate_hours, 6)
        self.assertEqual(spec.root_rotate_hours, 6)

    def test_duplicate_port_is_rejected(self) -> None:
        config = {"readers": {"one": reader("COM5"), "two": reader("COM5")}}
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "assigned to more than one"):
                manager.load_specs(path, ROOT)

    def test_windows_com_port_check_uses_pyserial_port_list(self) -> None:
        specs = manager.load_specs(ROOT / "config" / "readers.yaml", ROOT)
        windows_spec = replace(specs[0], port="COM5")
        with patch.object(manager.platform, "system", return_value="Windows"), patch.object(
            manager, "available_windows_serial_ports", return_value={"COM5"}
        ):
            manager.validate_specs([windows_spec], check_ports=True)

    def test_invalid_sample_line_is_rejected_before_start(self) -> None:
        config = {
            "readers": {
                "bad": {
                    **reader("COM5", [{"name": "a"}, {"name": "b"}]),
                    "sample_line": "1",
                }
            }
        }
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "sample_line has 1 values"):
                manager.load_specs(path, ROOT)

    def test_skipped_and_disabled_columns_count_in_sample_line(self) -> None:
        layout = {
            "enabled": True,
            "port": "COM7",
            "sample_line": "1,2,3,4",
            "sensors": {
                "Main": {
                    "enabled": True,
                    "fields": [{"name": "a"}, {"name": "b", "skip": True}, {"name": "c", "plot": False}],
                },
                "Off": {"enabled": False, "fields": [{"name": "d"}]},
            },
        }
        manager.validate_sensor_config(layout, "ok")
        with self.assertRaisesRegex(ValueError, r"expected 4 = 2 saved \+ 2 skipped"):
            manager.validate_sensor_config({**layout, "sample_line": "1,2"}, "short")
        layout["sensors"]["Main"]["fields"][1]["skip"] = "yes"
        with self.assertRaisesRegex(ValueError, "skip must be true or false"):
            manager.validate_sensor_config(layout, "bad")

    def test_tab_delimiter_sample_line(self) -> None:
        layout = {
            **reader("COM8", [{"name": "a"}, {"name": "b"}]),
            "delimiter": "tab",
            "sample_line": "1\t2",
        }
        manager.validate_sensor_config(layout, "tab")
        with self.assertRaisesRegex(ValueError, "not supported"):
            manager.validate_sensor_config({**layout, "delimiter": "colon"}, "bad")

if __name__ == "__main__":
    unittest.main()
