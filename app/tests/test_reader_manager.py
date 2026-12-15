from __future__ import annotations

import importlib.util
import re
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import yaml


# Tests live in app/tests/: ROOT is the project folder, APP its app/ folder.
ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"
SPEC = importlib.util.spec_from_file_location(
    "reader_manager", APP / "reader" / "reader_manager.py"
)
assert SPEC and SPEC.loader
manager = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = manager
SPEC.loader.exec_module(manager)


def manager_dump(data: dict) -> str:
    import io
    stream = io.StringIO()
    manager.dump_config(data, stream)
    return stream.getvalue()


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
                "csv_rotate": "12h",
                "root_rotate_hours": 48,   # the older form still works
            },
            "readers": {
                "rtd": reader("/dev/ttyACM0"),
                "scale": {**reader("/dev/ttyACM1"), "outputs": ["csv"]},
                "opc4": {**reader("/dev/ttyACM2"), "outputs": ["root"]},
            },
        }
        with tempfile.TemporaryDirectory() as temp:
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
        self.assertEqual(command[command.index("--csv-rotate") + 1], "12h")
        self.assertEqual(command[command.index("--root-rotate") + 1], "48h")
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
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            specs = manager.load_specs(path, ROOT)
        outputs_by_name = {spec.name: spec.outputs for spec in specs}
        self.assertEqual(outputs_by_name["csv_only"], ("csv",))
        self.assertEqual(outputs_by_name["root_only"], ("root",))
        self.assertEqual(outputs_by_name["both"], ("csv", "root"))
        self.assertTrue(all(spec.csv_rotate == "1d" for spec in specs))
        self.assertTrue(all(spec.root_rotate == "1d" for spec in specs))

    def test_legacy_shared_rotation_remains_a_fallback(self) -> None:
        config = {"defaults": {"rotate_hours": 6}, "readers": {"one": reader("COM5")}}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            spec = manager.load_specs(path, ROOT)[0]
        self.assertEqual(spec.csv_rotate, "6h")
        self.assertEqual(spec.root_rotate, "6h")

    def test_duplicate_port_is_rejected(self) -> None:
        config = {"readers": {"one": reader("COM5"), "two": reader("COM5")}}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "assigned to more than one"):
                manager.load_specs(path, ROOT)

    def test_windows_com_port_check_uses_pyserial_port_list(self) -> None:
        specs = manager.load_specs(APP / "tests" / "fixtures" / "readers.yaml", ROOT)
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
        with tempfile.TemporaryDirectory() as temp:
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

    def test_dashboard_has_one_graph_and_latest_panel_per_title(self) -> None:
        config = {
            "readers": {
                "currents": {
                    "enabled": True,
                    "port": "/dev/ttyACM0",
                    "setup": "current_setup",
                    "sensors": {
                        "L2": {"enabled": True, "title": "Line 2",
                               "fields": [{"name": "L2 U1", "unit": "A"}, {"name": "L2 U2", "unit": "A"}]},
                        "L2T": {"enabled": True, "title": "Line 2",
                                "fields": [{"name": "L2 Total", "unit": "A"}]},
                        "Temp": {"enabled": True,
                                 "fields": [{"name": "T \"rack\"", "unit": "C"},
                                            {"name": "hidden", "unit": "C", "plot": False},
                                            {"name": "spare", "skip": True}]},
                        "Off": {"enabled": False, "fields": [{"name": "x"}]},
                    },
                }
            }
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            boards = manager.build_dashboards(path)
            self.assertEqual(list(boards), ["serial-sensor-overview"])
            board = boards["serial-sensor-overview"]
            panels = board["panels"]
            self.assertEqual(
                [(p["type"], p["title"]) for p in panels],
                [("row", "currents (/dev/ttyACM0)"),
                 ("timeseries", "Line 2"), ("stat", "Line 2 - latest"),
                 ("timeseries", "Temp"), ("stat", "Temp - latest")],
            )
            for graph, latest in ((panels[1], panels[2]), (panels[3], panels[4])):
                self.assertEqual(graph["gridPos"]["y"], latest["gridPos"]["y"])
                self.assertEqual(graph["gridPos"]["w"] + latest["gridPos"]["w"], 24)
                self.assertEqual(
                    graph["fieldConfig"]["defaults"]["displayName"],
                    "${__field.labels.sensor}/${__field.labels.channel}",
                )
            self.assertEqual(panels[1]["fieldConfig"]["defaults"]["unit"], "amp")
            line2 = panels[1]["targets"][0]["query"]
            self.assertIn('r.setup == "current_setup"', line2)
            self.assertIn('(r.sensor == "L2T" and r.channel == "L2 Total")', line2)
            self.assertNotIn("contains(", line2)  # contains() would block the storage pushdown
            for graph, latest in ((panels[1], panels[2]), (panels[3], panels[4])):
                # The latest panel has no query of its own: it reuses the graph's result.
                self.assertEqual(latest["datasource"], {"type": "datasource", "uid": "-- Dashboard --"})
                self.assertEqual(latest["targets"], [{"datasource": latest["datasource"],
                                                      "refId": "A", "panelId": graph["id"]}])
            temp_query = panels[3]["targets"][0]["query"]
            self.assertIn('r.channel == "T \\"rack\\""', temp_query)
            self.assertNotIn("hidden", temp_query)
            self.assertNotIn("spare", temp_query)
            self.assertEqual(board["uid"], "serial-sensor-overview")

            out = Path(temp) / "dashboards"
            self.assertEqual(len(manager.write_dashboards(path, out)["updated"]), 1)
            self.assertEqual(manager.write_dashboards(path, out)["updated"], [])

    def test_readers_are_grouped_into_named_dashboards(self) -> None:
        def entry(port: str, setup: str, **extra: object) -> dict:
            return {**reader(port, [{"name": "v", "unit": "g"}]), "setup": setup, **extra}

        config = {
            "readers": {
                "current": entry("/dev/ttyACM0", "current_setup", dashboard="Current monitoring"),
                "power": entry("/dev/ttyACM1", "power_setup", dashboard="Current monitoring"),
                "scale": entry("/dev/ttyACM2", "scale_setup", dashboard="Scale"),
                "other": entry("/dev/ttyACM3", "other_setup"),
            }
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
            manager.load_specs(path, ROOT)
            boards = manager.build_dashboards(path)
            self.assertEqual(list(boards), ["current-monitoring", "scale", "serial-sensor-overview"])
            current = boards["current-monitoring"]
            self.assertEqual(current["title"], "Current monitoring")
            self.assertEqual(
                [p["title"] for p in current["panels"] if p["type"] == "row"][:2],
                ["current (/dev/ttyACM0)", "power (/dev/ttyACM1)"],
            )
            # Only one section (row) per reader; every graph sits under its reader's row.
            rows = [p for p in current["panels"] if p["type"] == "row"]
            self.assertEqual([row["title"] for row in rows],
                             ["current (/dev/ttyACM0)", "power (/dev/ttyACM1)"])
            section = None
            for panel in sorted(current["panels"], key=lambda p: (p["gridPos"]["y"], p["gridPos"]["x"])):
                if panel["type"] == "row":
                    section = panel["title"]
                    self.assertFalse(panel["collapsed"])
                elif panel["type"] == "timeseries":
                    self.assertIsNotNone(section)
                    query = panel["targets"][0]["query"]
                    expected = "current_setup" if section.startswith("current") else "power_setup"
                    self.assertIn(f'r.setup == "{expected}"', query)

            out = Path(temp) / "dashboards"
            out.mkdir()
            own = out / "my-own.json"
            own.write_text('{"uid": "mine", "title": "Mine"}', encoding="utf-8")
            old_starter = out / "serial-overview.json"
            old_starter.write_text('{"uid": "serial-sensor-overview"}', encoding="utf-8")
            result = manager.write_dashboards(path, out)
            self.assertEqual(
                sorted(f.name for f in out.glob("*.json")),
                ["my-own.json", "serial-dashboard-current-monitoring.json",
                 "serial-dashboard-scale.json", "serial-overview.json"],
            )
            self.assertEqual(len(result["updated"]), 3)

            # Move every reader off the default dashboard and drop "Scale".
            config["readers"]["scale"]["dashboard"] = "Current monitoring"
            config["readers"]["other"]["dashboard"] = "Current monitoring"
            path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
            result = manager.write_dashboards(path, out)
            self.assertEqual(
                sorted(result["removed"]), ["serial-dashboard-scale.json", "serial-overview.json"]
            )
            self.assertEqual(
                sorted(f.name for f in out.glob("*.json")),
                ["my-own.json", "serial-dashboard-current-monitoring.json"],
            )

    def test_dashboard_names_are_validated(self) -> None:
        def write(config: dict, temp: str) -> Path:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            return path

        with tempfile.TemporaryDirectory() as temp:
            similar = {"readers": {
                "a": {**reader("COM1"), "dashboard": "Scale"},
                "b": {**reader("COM2"), "output_basename": "b", "dashboard": "scale"},
            }}
            with self.assertRaisesRegex(ValueError, "too similar"):
                manager.load_specs(write(similar, temp), ROOT)
            empty = {"readers": {"a": {**reader("COM1"), "dashboard": "  "}}}
            with self.assertRaisesRegex(ValueError, "dashboard must be non-empty text"):
                manager.load_specs(write(empty, temp), ROOT)
            symbols = {"readers": {"a": {**reader("COM1"), "dashboard": "!!!"}}}
            with self.assertRaisesRegex(ValueError, "must contain letters or numbers"):
                manager.load_specs(write(symbols, temp), ROOT)

    def test_every_example_is_a_valid_readers_yaml(self) -> None:
        examples = sorted((ROOT / "examples").glob("*.yaml"))
        self.assertIn("readers.starter.yaml", [path.name for path in examples])
        for path in examples:
            with self.subTest(example=path.name), tempfile.TemporaryDirectory() as temp:
                # Examples with actions name .env entries; give them placeholder values.
                names = set(re.findall(r"(?:password_env|url_env): *([A-Z_][A-Z0-9_]*)", path.read_text()))
                Path(temp, ".env").write_text("".join(f"{name}=x\n" for name in sorted(names)))
                specs = manager.load_specs(path, Path(temp), allow_none_enabled=True)
                if path.name == "readers.starter.yaml":
                    self.assertEqual(specs, [])
                    self.assertEqual(manager.build_dashboards(path), {})
                else:
                    self.assertTrue(specs)
                    self.assertTrue(manager.build_dashboards(path))

    def configure_with(self, answers: list[str], ports: list[str] | None = None) -> tuple[dict, str]:
        """Run configure on a copy of the starter with scripted answers; return (yaml, output)."""
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config" / "readers.yaml"
            path.parent.mkdir()
            path.write_text((ROOT / "examples" / "readers.starter.yaml").read_text(encoding="utf-8"))
            output = io.StringIO()
            with patch("builtins.input", side_effect=answers), redirect_stdout(output):
                manager.configure(path, ports or [])
            return yaml.safe_load(path.read_text(encoding="utf-8")), output.getvalue()

    def test_configure_no_reader_saves_disabled_and_warns(self) -> None:
        data, output = self.configure_with(["n"])
        self.assertFalse(data["readers"]["device1"]["enabled"])
        self.assertIn("WARNING: no reader is enabled", output)
        self.assertIn("one field per value", output)

    def test_configure_new_separator_rewrites_sample_line(self) -> None:
        # enable, port, baud, separator=tab, keep fields, outputs, csv rot, root rot, basename
        data, output = self.configure_with(["y", "", "", "", "tab", "", "", "", "", ""])
        reader_config = data["readers"]["device1"]
        self.assertEqual(reader_config["delimiter"], "tab")
        self.assertEqual(reader_config["sample_line"], "1.0\t2.0\t3.0\t4.0")
        self.assertIn("Saved and validated", output)

    def test_configure_pasted_line_creates_generic_fields(self) -> None:
        data, output = self.configure_with(
            ["y", "", "2", "9600", "tab", "1.0\t2.5\t3\t4\t5\t6.25", "", "", "", "", ""],
            ports=["/dev/ttyACM0", "/dev/ttyUSB0"],
        )
        reader_config = data["readers"]["device1"]
        self.assertEqual(reader_config["port"], "/dev/ttyUSB0")
        self.assertEqual(reader_config["baudrate"], 9600)
        fields = reader_config["sensors"]["Sensor1"]["fields"]
        self.assertEqual([field["name"] for field in fields], [f"CH{i}" for i in range(1, 7)])
        self.assertEqual(reader_config["sensors"]["Sensor1"]["channels"], 6)
        self.assertIn("Created fields CH1..CH6", output)

    def test_configure_rejects_line_split_by_wrong_separator(self) -> None:
        # comma separator kept; a tab line is refused, then a matching comma line is accepted
        data, output = self.configure_with(["y", "", "", "", "", "1\t2\t3\t4", "5,6,7,8", "", "", "", ""])
        self.assertIn("Not every value is a number", output)
        self.assertEqual(data["readers"]["device1"]["sample_line"], "5,6,7,8")

    def test_validate_without_enabled_reader_explains_what_to_do(self) -> None:
        with self.assertRaisesRegex(ValueError, "No reader is enabled.*configure"):
            manager.load_specs(ROOT / "examples" / "readers.starter.yaml", ROOT)

    def test_power_meter_reader_spec_compose_and_dashboard(self) -> None:
        config = {
            "readers": {
                "current": reader("/dev/ttyACM0"),
                "laser": {"enabled": True, "dashboard": "Laser",
                          "pm1xx": {"sample_rate_hz": 10, "wavelength_nm": 1470, "bandwidth": "high"}},
            }
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
            specs = {spec.name: spec for spec in manager.load_specs(path, ROOT)}
            self.assertEqual((specs["laser"].kind, specs["laser"].port), ("pm1xx", "auto"))
            self.assertEqual(specs["current"].kind, "serial")
            with patch.object(manager.Path, "exists", return_value=False):
                with self.assertRaisesRegex(ValueError, "Serial port\\(s\\) not found: /dev/ttyACM0$"):
                    manager.validate_specs(list(specs.values()), check_ports=True)
            overlay = yaml.safe_load(manager.compose_overlay(list(specs.values())))["services"]
            laser = overlay["serial-reader-laser"]
            self.assertNotIn("devices", laser)
            self.assertEqual(laser["device_cgroup_rules"], ["c 189:* rmw"])
            self.assertIn("/dev/bus/usb:/dev/bus/usb", laser["volumes"])
            self.assertEqual(overlay["serial-reader-current"]["devices"], ["/dev/ttyACM0:/dev/ttyACM0"])
            boards = manager.build_dashboards(path)
            rows = [p["title"] for p in boards["laser"]["panels"] if p["type"] == "row"]
            self.assertEqual(rows, ["laser (power meter auto)"])
            graphs = [p["title"] for p in boards["laser"]["panels"] if p["type"] == "timeseries"]
            self.assertEqual(graphs, ["Optical power"])
            graph = next(p for p in boards["laser"]["panels"] if p["type"] == "timeseries")
            self.assertEqual(graph["fieldConfig"]["defaults"]["unit"], "watt")
            self.assertNotIn("map(", graph["targets"][0]["query"])

    # ---- dashboards: layout --------------------------------------------------

    LAYOUT_READERS = {
        "ch552": {
            "enabled": True, "port": "/dev/ttyACM2", "dashboard": "Rack", "setup": "ch552",
            "sensors": {
                "L2": {"enabled": True, "title": "L2 U1, U2, U3",
                       "fields": [{"name": "U1"}, {"name": "U2"}, {"name": "U3"}]},
                "L2_Total": {"enabled": True, "title": "L2 Total", "fields": [{"name": "Total"}]},
                "Rack": {"enabled": True, "fields": [{"name": "temperature", "unit": "C"}]},
                "Spare": {"enabled": True, "fields": [{"name": "s", "plot": False}]},
            },
        },
        "meter": {
            "enabled": True, "port": "auto", "dashboard": "Rack", "pm1xx": {},
            "sensors": {"L3_Power": {"enabled": True, "title": "L3 power",
                                     "fields": [{"name": "power", "unit": "W"}]}},
        },
    }

    def layout_board(self, layout: object, others: str | None = None,
                     readers: dict | None = None) -> list[dict]:
        board_settings: dict = {"layout": layout}
        if others is not None:
            board_settings["others"] = others
        config = {"dashboards": {"Rack": board_settings},
                  "readers": readers or self.LAYOUT_READERS}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
            return manager.build_dashboards(path)["rack"]["panels"]

    @staticmethod
    def summary(panels: list[dict]) -> list[tuple]:
        return [(p["type"], p["title"], p["gridPos"]["x"], p["gridPos"]["y"],
                 p["gridPos"]["w"], p["gridPos"]["h"]) for p in panels]

    def test_layout_places_panels_in_rows(self) -> None:
        panels = self.layout_board([
            ["L2 latest", "L2_Total latest", "L3_Power latest"],
            ["L2", "L2_Total"],
            ["L3_Power:16", "Rack"],
            {"height": 4, "panels": ["Rack latest"]},
        ])
        self.assertEqual(self.summary(panels), [
            ("stat", "L2 U1, U2, U3 - latest", 0, 0, 8, 6),
            ("stat", "L2 Total - latest", 8, 0, 8, 6),
            ("stat", "L3 power - latest", 16, 0, 8, 6),
            ("timeseries", "L2 U1, U2, U3", 0, 6, 12, 9),
            ("timeseries", "L2 Total", 12, 6, 12, 9),
            ("timeseries", "L3 power", 0, 15, 16, 9),
            ("timeseries", "Rack", 16, 15, 8, 9),
            ("stat", "Rack - latest", 0, 24, 24, 4),
        ])
        ids = {p["title"]: p["id"] for p in panels}
        for latest, graph in (("L2 U1, U2, U3 - latest", "L2 U1, U2, U3"), ("Rack - latest", "Rack")):
            panel = next(p for p in panels if p["title"] == latest)
            self.assertEqual(panel["targets"][0]["panelId"], ids[graph])  # reuses the graph
        self.assertFalse(any(p["type"] == "row" for p in panels))      # everything listed

    def test_layout_pipe_rows_and_uneven_split(self) -> None:
        panels = self.layout_board(["| L2 | L2_Total | Rack | L3_Power | L2 latest |"])
        self.assertEqual([p["gridPos"]["w"] for p in panels[:5]], [5, 5, 5, 5, 4])
        self.assertEqual(sum(p["gridPos"]["w"] for p in panels[:5]), 24)

    def test_layout_sections_and_unlisted_panels(self) -> None:
        panels = self.layout_board([["L2 latest", "Rack latest"], {"row": "Graphs"}, ["L2"]])
        titles = [(p["type"], p["title"]) for p in panels]
        self.assertEqual(titles[:4], [("stat", "L2 U1, U2, U3 - latest"), ("stat", "Rack - latest"),
                                      ("row", "Graphs"), ("timeseries", "L2 U1, U2, U3")])
        # L2's graph is under another section: its latest panel runs its own last() query,
        # so collapsing "Graphs" cannot leave it empty.
        l2_latest = panels[0]
        self.assertEqual(l2_latest["datasource"], manager.DATASOURCE)
        self.assertIn("|> last()", l2_latest["targets"][0]["query"])
        self.assertNotIn("aggregateWindow", l2_latest["targets"][0]["query"])
        # Unlisted panels follow under their reader's section header (others: show).
        self.assertEqual(titles[4:], [
            ("row", "ch552 (/dev/ttyACM2)"),
            ("timeseries", "L2 Total"), ("stat", "L2 Total - latest"),
            ("timeseries", "Rack"),
            ("row", "meter (power meter auto)"),
            ("timeseries", "L3 power"), ("stat", "L3 power - latest"),
        ])
        rack_graph = next(p for p in panels if p["title"] == "Rack")
        self.assertEqual(rack_graph["gridPos"]["w"], 18)
        # The Rack graph now sits in a later section than "Rack - latest": own query.
        self.assertIn("|> last()", panels[1]["targets"][0]["query"])

        hidden = self.layout_board([["L2", "L2 latest"]], others="hide")
        self.assertEqual([(p["type"], p["title"]) for p in hidden],
                         [("timeseries", "L2 U1, U2, U3"), ("stat", "L2 U1, U2, U3 - latest")])
        self.assertEqual(hidden[1]["targets"][0]["panelId"], hidden[0]["id"])

    def test_layout_skips_disabled_readers_and_sensors(self) -> None:
        import copy
        readers = copy.deepcopy(self.LAYOUT_READERS)
        readers["meter"]["enabled"] = False
        readers["ch552"]["sensors"]["L2_Total"]["enabled"] = False
        panels = self.layout_board([["L2", "L2_Total", "L3_Power"], ["Rack"]], readers=readers)
        self.assertEqual(self.summary(panels)[:2], [("timeseries", "L2 U1, U2, U3", 0, 0, 24, 9),
                                                    ("timeseries", "Rack", 0, 9, 24, 9)])

    def test_layout_errors(self) -> None:
        def fails(layout: object, message: str, readers: dict | None = None) -> None:
            with self.assertRaisesRegex(ValueError, message):
                self.layout_board(layout, readers=readers)

        fails([["L2", "L2_Totl"]], r"line 1: unknown panel 'L2_Totl'.*L2, L2_Total, L3_Power, Rack")
        fails([["L2:20", "L2_Total:10"]], "wider than 24 columns")
        fails([["L2:20", "L2_Total", "Rack", "L3_Power", "L2 latest", "Rack latest"]], "wider than 24")
        fails([["L2:30"]], "width of 'L2:30' must be 1 to 24")
        fails([["L2"], ["L2"]], "line 2: 'L2' is already placed$")
        fails([["Spare"]], "sensor 'Spare' has no plotted fields")
        fails([[]], "a row needs at least one panel")
        fails([{"row": ""}], "row needs a title")
        fails([{"height": 0, "panels": ["L2"]}], "height must be a whole number")
        fails([{"panel": ["L2"]}], "use a list of panels")
        fails("L2", "layout must be a list of rows")

        import copy
        readers = copy.deepcopy(self.LAYOUT_READERS)
        readers["ch552"]["sensors"]["Rack"]["title"] = "L2 U1, U2, U3"
        fails([["L2", "Rack"]], r"'Rack' is already placed as 'L2' \(sensors with the same title", readers)
        readers = copy.deepcopy(self.LAYOUT_READERS)
        readers["meter"]["sensors"]["L2"] = readers["meter"]["sensors"].pop("L3_Power")
        fails([["L2"]], "'L2' is a sensor of several readers; write ch552.L2 or meter.L2", readers)
        panels = self.layout_board([["meter.L2", "ch552.L2 latest"]], others="hide", readers=readers)
        self.assertEqual([p["title"] for p in panels], ["L3 power", "L2 U1, U2, U3 - latest"])

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            for dashboards, message in (
                ({"Rak": {"layout": [["L2"]]}}, "dashboards: 'Rak' is not the dashboard of any reader"),
                ({"Rack": {"layout": [["L2"]], "order": 1}}, "unknown setting"),
                ({"Rack": {"others": "maybe"}}, "others must be show or hide"),
                ([1], "dashboards must be a mapping"),
            ):
                path.write_text(yaml.safe_dump({"dashboards": dashboards, "readers": self.LAYOUT_READERS}))
                with self.assertRaisesRegex(ValueError, message):
                    manager.build_dashboards(path)

    def test_validate_reports_layout_errors(self) -> None:
        import io
        from contextlib import redirect_stderr, redirect_stdout

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            config = {"dashboards": {"Rack": {"layout": [["L2 latest", "L2"]], "others": "hide"}},
                      "readers": self.LAYOUT_READERS}
            path.write_text(yaml.safe_dump(config, sort_keys=False))
            argv = ["reader_manager.py", "--validate", "--config", str(path), "--project-root", str(ROOT)]
            out = io.StringIO()
            with patch.object(sys, "argv", argv), redirect_stdout(out):
                self.assertEqual(manager.main(), 0)
            self.assertIn("OK dashboard Rack: layout, 2 panels", out.getvalue())
            config["dashboards"]["Rack"]["layout"] = [["L9"]]
            path.write_text(yaml.safe_dump(config, sort_keys=False))
            err = io.StringIO()
            with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()), redirect_stderr(err):
                self.assertEqual(manager.main(), 1)
            self.assertIn("FATAL: Dashboard 'Rack' layout line 1: unknown panel 'L9'", err.getvalue())

    def test_configure_keeps_layout_rows_on_one_line(self) -> None:
        text = manager_dump({"dashboards": {"Rack": {"layout": [
            ["L2 latest", "L2_Total latest"], {"row": "Graphs"}, {"height": 4, "panels": ["L2"]}]}},
            "readers": {}})
        self.assertIn("      - [L2 latest, L2_Total latest]\n", text)
        self.assertIn("      - {row: Graphs}\n", text)
        self.assertIn("      - {height: 4, panels: [L2]}\n", text)

    # ---- actions and guards -----------------------------------------------

    def guarded_config(self, host: str = "192.168.1.100") -> dict:
        readers = {
            "ch552": {**reader("/dev/ttyACM2", [{"name": "Total", "unit": "A"}]), "setup": "ch552",
                      "dashboard": "Rack"},
            "scale": {**reader("/dev/ttyACM0", [{"name": "weight"}]), "dashboard": "Scale"},
        }
        readers["ch552"]["sensors"]["Sensor"]["guards"] = [
            {"field": "Total", "above": 4.0, "for_seconds": 5, "do": ["rack_outlet5_off", "relay1_off"]}]
        return {
            "actions": {
                "rack_outlet5_off": {"type": "netbooter", "host": host, "user": "admin",
                                     "password_env": "PDU_PASSWORD", "outlet": 5,
                                     "notify": {"url_env": "NOTIFY_URL", "message": "{reason}: {result}"}},
                "relay1_off": {"type": "command", "run": ["python", "scripts/relay_off.py", "1"]},
                "unused": {"type": "notify", "url_env": "OTHER_URL", "message": "x"},
            },
            "readers": readers,
        }

    def test_guards_need_their_secrets_and_get_mounts(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "config" / "readers.yaml"
            path.parent.mkdir()
            path.write_text(yaml.safe_dump(self.guarded_config(), sort_keys=False))
            with self.assertRaisesRegex(ValueError, r"Not set in .env: PDU_PASSWORD \(used by rack_outlet5_off\); "
                                                    r"NOTIFY_URL \(used by rack_outlet5_off\)\. Store each with "
                                                    r"./dashboard.sh secret PDU_PASSWORD, ./dashboard.sh secret NOTIFY_URL"):
                manager.load_specs(path, root)
            (root / ".env").write_text("PDU_PASSWORD=pw\nNOTIFY_URL=http://hook\n")  # OTHER_URL: unused action
            specs = {spec.name: spec for spec in manager.load_specs(path, root)}
            self.assertEqual((specs["ch552"].has_guards, specs["ch552"].uses_commands), (True, True))
            self.assertEqual((specs["scale"].has_guards, specs["scale"].uses_commands), (False, False))
            self.assertEqual(manager.reader_arguments(specs["ch552"], root)[-2:], ["--project-root", str(root.resolve())])
            self.assertNotIn("--project-root", manager.reader_arguments(specs["scale"], root))
            services = yaml.safe_load(manager.compose_overlay(list(specs.values())))["services"]
            ch552 = services["serial-reader-ch552"]
            self.assertIn("../.env:/app/.env:ro", ch552["volumes"])
            self.assertIn("../scripts:/app/scripts:ro", ch552["volumes"])
            self.assertEqual(ch552["command"][-2:], ["--project-root", "/app"])
            scale = services["serial-reader-scale"]
            self.assertFalse(any(".env" in v or "scripts" in v for v in scale["volumes"]))

            # A guard of a disabled sensor needs nothing.
            config = self.guarded_config()
            config["readers"]["ch552"]["sensors"]["Sensor"]["enabled"] = False
            config["readers"]["ch552"]["sensors"]["Other"] = {"enabled": True, "fields": [{"name": "x"}]}
            config["readers"]["ch552"]["sample_line"] = "1,1"
            path.write_text(yaml.safe_dump(config, sort_keys=False))
            (root / ".env").write_text("")
            self.assertFalse(next(s for s in manager.load_specs(path, root) if s.name == "ch552").has_guards)

    def test_guard_errors_name_the_reader(self) -> None:
        config = self.guarded_config()
        config["readers"]["ch552"]["sensors"]["Sensor"]["guards"][0]["do"] = ["rack_outlet5_of"]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config, sort_keys=False))
            with self.assertRaisesRegex(ValueError, "Reader 'ch552' Sensor 'Sensor' guard 1: unknown action "
                                                    "'rack_outlet5_of'"):
                manager.load_specs(path, ROOT)

    def test_dashboards_show_guard_events_only_where_guards_exist(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(self.guarded_config(), sort_keys=False))
            boards = manager.build_dashboards(path)
            notes = boards["rack"]["annotations"]["list"]
            self.assertEqual([n["name"] for n in notes], ["Guard events"])
            self.assertIn('r._measurement == "guard_events"', notes[0]["target"]["query"])
            self.assertIn('(r.setup == "ch552")', notes[0]["target"]["query"])
            self.assertEqual(boards["scale"]["annotations"]["list"], [])

    def test_selftest_checks_actions_without_switching(self) -> None:
        import io
        from contextlib import redirect_stdout

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_actions import FakeDevices

        devices = FakeDevices()
        self.addCleanup(devices.close)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "scripts").mkdir()
            (root / "scripts" / "relay_off.py").write_text("print('off')\n")
            (root / ".env").write_text(f"PDU_PASSWORD=pw\nNOTIFY_URL=http://127.0.0.1:{devices.port}/hook\n")
            path = root / "readers.yaml"
            path.write_text(yaml.safe_dump(self.guarded_config(f"127.0.0.1:{devices.port}"), sort_keys=False))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertTrue(manager.test_actions(path, root))
            text = out.getvalue()
            self.assertIn(f"OK rack_outlet5_off: netBooter 127.0.0.1:{devices.port} answered, login works, "
                          "outlet 5 is ON", text)
            self.assertIn("OK rack_outlet5_off: message: 127.0.0.1 answers (no message sent)", text)
            self.assertIn("OK relay1_off: python found (not run)", text)
            self.assertIn("-- unused: not used by any guard of an enabled reader", text)
            self.assertEqual(devices.bits, "11111")
            self.assertEqual(devices.messages, [])
            (root / ".env").write_text(f"PDU_PASSWORD=wrong\nNOTIFY_URL=http://127.0.0.1:{devices.port}/hook\n")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertFalse(manager.test_actions(path, root))
            self.assertIn("FAILED rack_outlet5_off: login refused (HTTP 401)", out.getvalue())

    def test_guards_command_shows_outlets_and_guard_states(self) -> None:
        import io
        import json
        from contextlib import redirect_stdout

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_actions import FakeDevices

        devices = FakeDevices()
        self.addCleanup(devices.close)
        devices.bits = "01111"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".env").write_text("PDU_PASSWORD=pw\nNOTIFY_URL=http://x\n")
            config = self.guarded_config(f"127.0.0.1:{devices.port}")
            config["readers"]["ch552"]["sensors"]["Sensor"]["guards"][0]["dry_run"] = True
            path = root / "readers.yaml"
            path.write_text(yaml.safe_dump(config, sort_keys=False))

            def run() -> str:
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(manager.show_guards(path, root), 0)
                return out.getvalue()

            text = run()
            self.assertIn(f"rack_outlet5_off     netBooter 127.0.0.1:{devices.port}", text)
            self.assertIn("outlet 5: OFF", text)
            self.assertIn("relay1_off           command (cannot report a device state)", text)
            self.assertIn("no status yet", text)
            self.assertIn("Sensor.Total above 4", text)
            self.assertIn("state unknown  [dry run]", text)

            logs = root / "data" / "logs"
            logs.mkdir(parents=True)
            now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            status = {"reader": "ch552", "updated": now, "stopped": False, "guards": [{
                "guard": "Sensor.Total above 4", "sensor": "Sensor", "field": "Total",
                "unit": "A", "state": "tripped", "since": now,
                "value": 4.21, "last_event": "trip", "last_event_time": now}]}
            (logs / "ch552_guards.json").write_text(json.dumps(status))
            text = run()
            self.assertIn(f"Sensor.Total above 4 A           TRIPPED since {now}, now 4.21 A  [dry run]", text)
            self.assertIn(f"last event: trip at {now}; does rack_outlet5_off, relay1_off", text)
            self.assertNotIn("no status yet", text)
            self.assertEqual(devices.bits, "01111")          # nothing was switched

            # readers.yaml changed (4 -> 4.3) after the reader started
            changed = json.loads(json.dumps(config))
            changed["readers"]["ch552"]["sensors"]["Sensor"]["guards"][0]["above"] = 4.3
            path.write_text(yaml.safe_dump(changed, sort_keys=False))
            text = run()
            self.assertIn("Sensor.Total above 4.3 A         TRIPPED since", text)
            self.assertIn('the running reader still uses "Sensor.Total above 4" (readers.yaml changed '
                          'after it started): run ./dashboard.sh resetscripts', text)
            changed["readers"]["ch552"]["sensors"]["Sensor"]["guards"][0]["field"] = "Total"
            changed["readers"]["ch552"]["sensors"]["Other"] = {"enabled": True, "fields": [{"name": "x"}],
                                                               "guards": [{"above": 1, "do": ["relay1_off"]}]}
            changed["readers"]["ch552"]["sample_line"] = "1,1"
            path.write_text(yaml.safe_dump(changed, sort_keys=False))
            self.assertIn("Other.x above 1                  not in the running reader: readers.yaml "
                          "changed after it started; run ./dashboard.sh resetscripts", run())
            path.write_text(yaml.safe_dump(config, sort_keys=False))

            status["updated"] = "2026-01-01 00:00:00 UTC"
            (logs / "ch552_guards.json").write_text(json.dumps(status))
            self.assertIn("is the reader running?", run())
            status["stopped"] = True
            (logs / "ch552_guards.json").write_text(json.dumps(status))
            self.assertIn("reader stopped at 2026-01-01 00:00:00 UTC; last known state shown", run())

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump({"readers": {"a": reader("/dev/ttyACM0")}}))
            out = io.StringIO()
            with redirect_stdout(out):
                manager.show_guards(path, Path(temp))
            self.assertIn("No guards are configured", out.getvalue())

    def test_configure_keeps_actions_and_guards(self) -> None:
        config = self.guarded_config()
        text = manager_dump(config)
        self.assertEqual(yaml.safe_load(text), config)
        self.assertIn("actions:\n  rack_outlet5_off:\n    type: netbooter\n", text)

    # ---- logs ---------------------------------------------------------------

    def test_field_colors(self) -> None:
        fields = [{"name": "CH0", "color": "green"}, {"name": "CH1"},
                  {"name": "CH2", "color": "#FF8800"}, {"name": "CH3", "color": "dark-blue", "plot": False}]
        config = {"readers": {"a": {**reader("/dev/ttyACM0", fields), "dashboard": "D"},
                              "b": {**reader("/dev/ttyACM1"), "dashboard": "D"}}}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
            manager.load_specs(path, Path(temp))
            panels = manager.build_dashboards(path)["d"]["panels"]
            graphs = [p for p in panels if p["type"] == "timeseries"]
            stats = [p for p in panels if p["type"] == "stat"]
            colored = graphs[0]["fieldConfig"]["overrides"]
            self.assertEqual([o["properties"][0]["value"] for o in colored],
                             [{"mode": "fixed", "fixedColor": "green"}, {"mode": "fixed", "fixedColor": "#ff8800"}])
            self.assertEqual(colored[0]["matcher"],
                             {"id": "byRegexp",
                              "options": '/^Sensor\\/CH0$|[{ ]channel="CH0".*[ ]sensor="Sensor"/'})
            self.assertEqual(stats[0]["fieldConfig"]["overrides"], colored)   # latest values: same colors
            self.assertEqual(stats[0]["options"]["colorMode"], "value")
            # a reader without colors keeps plain latest values
            self.assertEqual(graphs[1]["fieldConfig"]["overrides"], [])
            self.assertEqual(stats[1]["options"]["colorMode"], "none")
            for bad in ("greeen", "#12345", 3, "rgb(1,2,3)"):
                fields[1]["color"] = bad
                path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Sensor 'Sensor' field 'CH1' color .* is not a color"):
                    manager.load_specs(path, Path(temp))
            for good in ("light-green", "super-light-purple", "semi-dark-orange", "RED", "#abc"):
                self.assertTrue(manager.check_color(good, "x"))

    def test_file_slots_setting(self) -> None:
        config = {
            "defaults": {"csv_rotate": "36h", "root_rotate_hours": 0},
            "readers": {
                "a": reader("/dev/ttyACM0"),
                "b": {**reader("/dev/ttyACM1"), "file_slots": False},
            },
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "readers.yaml"
            path.write_text(yaml.safe_dump(config, sort_keys=False))
            specs = {spec.name: spec for spec in manager.load_specs(path, root)}
            self.assertEqual([s.file_slots for s in specs.values()], [True, False])
            self.assertEqual(specs["a"].csv_times, ("ns",))   # default: only timestamp_ns
            args = manager.reader_arguments(specs["a"], root)
            self.assertEqual(args[args.index("--csv-times") + 1], "ns")
            self.assertNotIn("--no-file-slots", manager.reader_arguments(specs["a"], root))
            self.assertIn("--no-file-slots", manager.reader_arguments(specs["b"], root))
            compose = yaml.safe_load(manager.compose_overlay(list(specs.values())))
            commands = [service["command"] for service in compose["services"].values()]
            self.assertEqual(["--no-file-slots" in command for command in commands], [False, True])
            manager.validate_specs(list(specs.values()), check_ports=False)
            self.assertEqual((specs["a"].csv_rotate, specs["a"].root_rotate), ("36h", "month"))
            preview = manager.slot_previews(specs["a"], datetime(2026, 12, 6, tzinfo=timezone.utc))
            self.assertIn("   csv 36h: 21 per month from the 1st 00:00: Tue Dec 1 00:00, Wed Dec 2 12:00", preview[0])
            self.assertIn("last one shorter (24h, ends Fri Jan 1 00:00)", preview[0])
            self.assertIn("   root month: one per month: Tue Dec 1 00:00 to Fri Jan 1 00:00", preview[1])
            self.assertEqual(manager.slot_previews(specs["b"]), [])   # older naming: no slots
            for bad in ({"csv_rotate": "1.5h"}, {"csv_rotate": "0h"}, {"csv_rotate": "2 months"},
                        {"csv_rotate": "1d", "csv_rotate_hours": 24}):
                config["readers"]["a"] = {**reader("/dev/ttyACM0"), **bad}
                path.write_text(yaml.safe_dump(config, sort_keys=False))
                with self.assertRaisesRegex(ValueError, "Reader 'a' csv_rotate"):
                    manager.load_specs(path, root)
            config["readers"]["a"] = {**reader("/dev/ttyACM0"), "csv_rotate": "1W"}   # reader wins over defaults
            path.write_text(yaml.safe_dump(config, sort_keys=False))
            self.assertEqual(manager.load_specs(path, root)[0].csv_rotate, "1w")
            config["readers"]["a"] = reader("/dev/ttyACM0")
            config["readers"]["a"]["csv_times"] = ["local", "ns"]
            path.write_text(yaml.safe_dump(config, sort_keys=False))
            spec = manager.load_specs(path, root)[0]
            self.assertEqual(spec.csv_times, ("ns", "local"))   # always in file order
            compose = yaml.safe_load(manager.compose_overlay([spec]))
            command = next(iter(compose["services"].values()))["command"]
            self.assertEqual(command[command.index("--csv-times") + 1], "ns,local")
            config["readers"]["a"]["csv_times"] = ["local"]   # ns is not required
            path.write_text(yaml.safe_dump(config, sort_keys=False))
            self.assertEqual(manager.load_specs(path, root)[0].csv_times, ("local",))
            for bad, message in (([], "must be a list"), (["ns", "date"], "has unknown column")):
                config["readers"]["a"]["csv_times"] = bad
                path.write_text(yaml.safe_dump(config, sort_keys=False))
                with self.assertRaisesRegex(ValueError, f"Reader 'a' csv_times {message}"):
                    manager.load_specs(path, root)
            del config["readers"]["a"]["csv_times"]
            config["readers"]["a"]["file_slots"] = "yes"
            path.write_text(yaml.safe_dump(config, sort_keys=False))
            with self.assertRaisesRegex(ValueError, "file_slots must be true or false"):
                manager.load_specs(path, root)

    def test_log_settings_reach_the_readers(self) -> None:
        config = {
            "defaults": {"log_days": 14},
            "readers": {
                "a": reader("/dev/ttyACM0"),
                "b": {**reader("/dev/ttyACM1"), "log_days": 0},
                "c": {**reader("/dev/ttyACM2"), "log_max_mb": 5},
            },
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "readers.yaml"
            path.write_text(yaml.safe_dump(config, sort_keys=False))
            specs = {spec.name: spec for spec in manager.load_specs(path, root)}
            self.assertEqual([(s.log_days, s.log_max_mb) for s in specs.values()],
                             [(14, 50.0), (0, 50.0), (14, 5.0)])
            args = manager.reader_arguments(specs["c"], root)
            index = args.index("--log-dir")
            self.assertEqual(args[index:index + 6], ["--log-dir", str((root / "data" / "logs").resolve()),
                                                     "--log-days", "14", "--log-max-mb", "5"])
            self.assertNotIn("--log-dir", manager.reader_arguments(specs["b"], root))
            services = yaml.safe_load(manager.compose_overlay(list(specs.values())))["services"]
            command = services["serial-reader-a"]["command"]
            self.assertEqual(command[command.index("--log-dir") + 1], "/app/data/logs")
            for service in services.values():
                self.assertEqual(service["logging"],
                                 {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}})
            for bad, message in ((-1, "log_days must be a whole number"), (2.5, "log_days must be a whole number")):
                config["readers"]["a"]["log_days"] = bad
                path.write_text(yaml.safe_dump(config, sort_keys=False))
                with self.assertRaisesRegex(ValueError, message):
                    manager.load_specs(path, root)
            config["readers"]["a"]["log_days"] = 3
            config["readers"]["a"]["log_max_mb"] = 0
            path.write_text(yaml.safe_dump(config, sort_keys=False))
            with self.assertRaisesRegex(ValueError, "log_max_mb must be a number above 0"):
                manager.load_specs(path, root)

    def test_timezone_setting_is_checked(self) -> None:
        config = {"defaults": {"timezone": "America/Denver"},
                  "readers": {"a": reader("/dev/ttyACM0"), "b": {**reader("/dev/ttyACM1"), "timezone": "UTC"}}}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config, sort_keys=False))
            specs = {s.name: s for s in manager.load_specs(path, Path(temp))}
            self.assertEqual((specs["a"].timezone, specs["b"].timezone), ("America/Denver", "UTC"))
            config["readers"]["b"]["timezone"] = "MST7MDT-x"
            path.write_text(yaml.safe_dump(config, sort_keys=False))
            with self.assertRaisesRegex(ValueError, "Reader 'b' timezone 'MST7MDT-x' is not a known time zone"):
                manager.load_specs(path, Path(temp))

    def test_database_and_grafana_logs_are_limited(self) -> None:
        compose = yaml.safe_load((ROOT / "app" / "compose.yaml").read_text())
        for name in ("influxdb", "grafana"):
            self.assertEqual(compose["services"][name]["logging"],
                             {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}})

    def test_configure_does_not_write_default_log_settings(self) -> None:
        raw = {"enabled": True, "port": "/dev/ttyACM0", "log_days": 30, "log_max_mb": 50, "sensors": {}}
        manager.drop_default_values(raw, {})
        self.assertNotIn("log_days", raw)
        self.assertNotIn("log_max_mb", raw)

    def test_graph_query_uses_pushdown_filters(self) -> None:
        reader = {"measurement": "arduino_data", "setup": "ch552"}
        one = {"sensors": [("L2", ["U1", "U2", "U3"])]}
        self.assertEqual(
            manager.group_query(reader, one),
            "from(bucket: v.defaultBucket)\n"
            "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
            '  |> filter(fn: (r) => r._measurement == "arduino_data" and r._field == "value"\n'
            '      and r.setup == "ch552"\n'
            '      and r.sensor == "L2" and (r.channel == "U1" or r.channel == "U2" or r.channel == "U3"))\n'
            "  |> aggregateWindow(every: v.windowPeriod, fn: last, createEmpty: false)\n"
            '  |> yield(name: "series")',
        )
        two = {"sensors": [("L2", ["U1"]), ("L2_Total", ["Total"])]}
        self.assertIn('and ((r.sensor == "L2" and r.channel == "U1") or '
                      '(r.sensor == "L2_Total" and r.channel == "Total")))',
                      manager.group_query(reader, two))

    def test_power_meter_unit_converts_in_grafana_only(self) -> None:
        sensors = {"Laser1": {"enabled": True, "title": "Laser 1",
                              "fields": [{"name": "Power_out", "unit": "uW"},
                                         {"name": "temp", "unit": "C", "plot": False}]}}
        config = {"readers": {"laser": {"enabled": True, "pm1xx": {}, "sensors": sensors}}}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
            manager.load_specs(path, ROOT)
            board = next(iter(manager.build_dashboards(path).values()))
            for kind in ("timeseries", "stat"):
                panel = next(p for p in board["panels"] if p["type"] == kind)
                self.assertEqual(panel["fieldConfig"]["defaults"]["unit"], "suffix: µW")
            query = next(p for p in board["panels"] if p["type"] == "timeseries")["targets"][0]["query"]
            self.assertIn('r.sensor == "Laser1" and r.channel == "Power_out" '
                          "then r._value * 1000000.0 else r._value", query)
            self.assertLess(query.index("aggregateWindow("), query.index("map("))
            self.assertLess(query.index("map("), query.index("yield("))
            sensors["Laser1"]["fields"][0]["unit"] = "dBm"
            path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "power unit must be one of"):
                manager.load_specs(path, ROOT)

    def test_power_meter_validation(self) -> None:
        def check(readers: dict, message: str) -> None:
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "readers.yaml"
                path.write_text(yaml.safe_dump({"readers": readers}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, message):
                    manager.load_specs(path, ROOT)

        check({"m": {"enabled": True, "pm1xx": {"bandwidth": "mid"}}}, "bandwidth must be high or low")
        check({"m": {"enabled": True, "pm1xx": {},
                     "sensors": {"S": {"enabled": True, "fields": [{"name": "voltage"}]}}}},
              "must start with power or temp")
        check({"a": {"enabled": True, "pm1xx": {}},
               "b": {"enabled": True, "pm1xx": {}, "output_basename": "b"}},
              "set port: to each meter's serial number")

    def test_configure_power_meter_questions(self) -> None:
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config" / "readers.yaml"
            path.parent.mkdir()
            path.write_text(yaml.safe_dump({"readers": {"laser": {"enabled": False, "pm1xx": {}}}}))
            answers = ["y", "", "P0044739", "20", "1550", "low", "", "", "", "", ""]
            with patch("builtins.input", side_effect=answers), redirect_stdout(io.StringIO()):
                manager.configure(path, [])
            saved = yaml.safe_load(path.read_text())["readers"]["laser"]
        self.assertEqual(saved["port"], "P0044739")
        self.assertEqual(saved["pm1xx"], {"sample_rate_hz": 20, "wavelength_nm": 1550, "bandwidth": "low"})

    def test_configure_keeps_custom_power_meter_names(self) -> None:
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config" / "readers.yaml"
            path.parent.mkdir()
            reader_entry = {"enabled": True, "port": "auto", "pm1xx": {},
                            "sensors": {"Laser1": {"enabled": True, "title": "Laser 1",
                                                   "fields": [{"name": "Power_laser1", "unit": "W"}]}}}
            path.write_text(yaml.safe_dump({"readers": {"laser": reader_entry}}))
            # keep enabled, keep pm, meter, Hz, nm, bandwidth, add temperature, outputs, csv, root, basename
            answers = ["y", "", "", "", "", "", "y", "", "", "", ""]
            with patch("builtins.input", side_effect=answers), redirect_stdout(io.StringIO()):
                manager.configure(path, [])
            sensors = yaml.safe_load(path.read_text())["readers"]["laser"]["sensors"]
            self.assertEqual(list(sensors), ["Laser1"])
            self.assertEqual([f["name"] for f in sensors["Laser1"]["fields"]], ["Power_laser1", "temperature"])

            answers[6] = "n"
            with patch("builtins.input", side_effect=answers), redirect_stdout(io.StringIO()):
                manager.configure(path, [])
            sensors = yaml.safe_load(path.read_text())["readers"]["laser"]["sensors"]
            self.assertEqual([f["name"] for f in sensors["Laser1"]["fields"]], ["Power_laser1"])

    def test_configure_turns_starter_into_power_meter(self) -> None:
        # enable, device type pm, meter, Hz, nm, bandwidth, temperature, outputs, csv h, root h, basename
        data, output = self.configure_with(
            ["y", "pm", "M01286907", "10", "1470", "high", "y", "", "48", "96", "pmsensor_data"]
        )
        saved = data["readers"]["device1"]
        self.assertEqual(saved["port"], "M01286907")
        self.assertEqual(saved["pm1xx"], {"sample_rate_hz": 10, "wavelength_nm": 1470, "bandwidth": "high"})
        for key in ("sample_line", "delimiter", "baudrate", "outputs"):
            self.assertNotIn(key, saved)
        self.assertEqual((saved["csv_rotate"], saved["root_rotate"]), ("48h", "96h"))
        fields = saved["sensors"]["PM103"]["fields"]
        self.assertEqual(fields, [{"name": "power", "unit": "W"},
                                  {"name": "temperature", "unit": "C", "plot": False}])
        self.assertEqual(list(saved)[-1], "sensors")
        self.assertIn("Saved and validated", output)

    def test_configure_asks_again_for_an_unknown_rotation(self) -> None:
        # as above, but CSV "1.5h" (refused, asked again), then 3d; ROOT 1w
        data, output = self.configure_with(
            ["y", "pm", "M01286907", "10", "1470", "high", "y", "", "1.5h", "3d", "1w", "pmsensor_data"]
        )
        saved = data["readers"]["device1"]
        self.assertEqual((saved["csv_rotate"], saved["root_rotate"]), ("3d", "1w"))
        self.assertIn("csv_rotate '1.5h' is not a rotation", output)

    def test_configure_writes_only_changed_settings_in_order(self) -> None:
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config" / "readers.yaml"
            path.parent.mkdir()
            path.write_text((ROOT / "examples" / "readers.starter.yaml").read_text(encoding="utf-8"))
            answers = ["y", "", "", "115200", "tab", "1\t2\t3\t4", "csv,root", "24", "", ""]
            with patch("builtins.input", side_effect=answers), redirect_stdout(io.StringIO()):
                manager.configure(path, [])
            text = path.read_text(encoding="utf-8")
        saved = yaml.safe_load(text)["readers"]["device1"]
        for key in ("baudrate", "outputs", "csv_rotate", "csv_rotate_hours"):
            self.assertNotIn(key, saved)
        keys = list(saved)
        self.assertEqual(keys.index("delimiter"), keys.index("sample_line") + 1)
        self.assertEqual(keys[-1], "sensors")
        self.assertIn("outputs: [csv, root]", text)
        self.assertIn("          - {name: CH1}", text)

    def test_power_meter_serial_number_as_serial_port_is_explained(self) -> None:
        layout = {"readers": {"device1": {**reader("M01286907"), "sample_line": "1"}}}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "readers.yaml"
            path.write_text(yaml.safe_dump(layout), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "not a serial port.*pm1xx.*answer pm"):
                manager.load_specs(path, ROOT)

    def test_sensor_title_must_be_text(self) -> None:
        layout = {**reader("COM9"), "sensors": {"S": {"enabled": True, "title": "", "fields": [{"name": "a"}]}}}
        with self.assertRaisesRegex(ValueError, "title must be non-empty text"):
            manager.validate_sensor_config(layout, "bad")

if __name__ == "__main__":
    unittest.main()
