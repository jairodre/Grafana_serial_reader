from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import uproot


# Tests live in app/tests/: ROOT is the project folder, APP its app/ folder.
ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"
SPEC = importlib.util.spec_from_file_location("reader", APP / "reader" / "reader.py")
assert SPEC and SPEC.loader
reader = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = reader
SPEC.loader.exec_module(reader)


class ReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = APP / "tests" / "fixtures" / "readers.yaml"
        self.channels = reader.load_channels(self.config, "rtd")

    def test_output_selection(self) -> None:
        self.assertEqual(reader.parse_outputs("csv"), {"csv"})
        self.assertEqual(reader.parse_outputs("root"), {"root"})
        self.assertEqual(reader.parse_outputs("csv, root"), {"csv", "root"})
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            reader.parse_outputs("json")

    def test_independent_rotation_defaults_and_legacy_fallback(self) -> None:
        parser = reader.build_parser()
        def texts(*argv: str) -> tuple[str, str]:
            csv_rotate, root_rotate = reader.resolve_rotation(parser.parse_args(["--self-test", *argv]))
            return csv_rotate.text, root_rotate.text

        self.assertEqual(texts(), ("1d", "1d"))
        self.assertEqual(texts("--csv-rotate", "36h", "--root-rotate", "1w"), ("36h", "1w"))
        self.assertEqual(texts("--csv-rotate-hours", "6", "--root-rotate-hours", "0"), ("6h", "month"))
        self.assertEqual(texts("--rotate-hours", "8"), ("8h", "8h"))
        self.assertEqual(texts("--rotate-hours", "8", "--csv-rotate", "month"), ("month", "8h"))
        with self.assertRaisesRegex(ValueError, "not a rotation"):
            texts("--csv-rotate", "1.5h")

    def test_current_rtd_sample(self) -> None:
        values = reader.parse_csv_line(
            "8281,0.2527161,109.2492,33.939,33.958,20.673,20.692,0",
            self.channels,
        )
        self.assertEqual(len(values), 8)
        self.assertEqual(values[0], 8281)
        self.assertAlmostEqual(values[5], 20.673)
        self.assertEqual(values[7], 0)
        self.assertEqual(self.channels[1].dtype, "float")

    def test_wrong_column_count_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "expected 8 values"):
            reader.parse_csv_line("1,2,3", self.channels)

    def test_scientific_notation_is_numeric(self) -> None:
        values = reader.parse_csv_line(
            "8281,2.5e-1,1.092492e2,33.939,33.958,20.673,20.692,0",
            self.channels,
        )
        self.assertAlmostEqual(values[1], 0.25)

    def test_non_finite_value_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "not finite"):
            reader.parse_csv_line(
                "8281,nan,109.2,33.9,33.9,20.6,20.6,0", self.channels
            )

    def test_reader_entry_supplies_its_self_test_sample(self) -> None:
        sample = reader.configured_sample_line(self.config, self.channels, "rtd")
        delimiter = reader.resolve_delimiter(
            reader.load_selected_config(self.config, "rtd").get("delimiter", ",")
        )
        values = reader.parse_csv_line(sample, self.channels, delimiter=delimiter)
        self.assertEqual(values[0], 8281)
        self.assertAlmostEqual(values[5], 20.673)

    def test_tab_auto_and_space_delimiters(self) -> None:
        line = "8281\t0.25\t109.2\t33.9\t33.9\t20.6\t20.6\t0"
        for name in ("tab", "auto", "space"):
            delimiter = reader.resolve_delimiter(name)
            values = reader.parse_csv_line(line, self.channels, delimiter=delimiter)
            self.assertEqual(values[0], 8281)
        with self.assertRaisesRegex(ValueError, "not supported"):
            reader.resolve_delimiter("x")

    def test_one_file_selects_different_reader_layouts(self) -> None:
        scale = reader.load_channels(self.config, "scale")
        opc4 = reader.load_channels(self.config, "opc4")
        self.assertEqual([channel.name for channel in scale], ["raw", "weight"])
        self.assertEqual(len(opc4), 4)

    def test_output_basename_cannot_escape_data_directory(self) -> None:
        self.assertEqual(reader.validate_basename("rtd-data_1"), "rtd-data_1")
        with self.assertRaisesRegex(ValueError, "may not be a path"):
            reader.validate_basename("../outside")

    def test_non_integer_fault_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "expected an integer"):
            reader.parse_csv_line(
                "8281,0.25,109.2,33.9,33.9,20.6,20.6,0.5", self.channels
            )

    def test_csv_and_root_outputs_are_parallel(self) -> None:
        values = reader.parse_csv_line(
            "8281,0.2527161,109.2492,33.939,33.958,20.673,20.692,0",
            self.channels,
        )
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            csv_sink = reader.CsvSink(base / "csv", "sample", self.channels)
            root_sink = reader.RootSink(base / "root", "sample", self.channels, batch_size=2)
            timestamp = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
            csv_sink.write(timestamp, values)
            root_sink.write(timestamp, values)
            csv_path = csv_sink.path
            root_path = root_sink.path
            csv_sink.close()
            root_sink.close()

            rows = csv_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(rows), 2)
            with uproot.open(root_path) as root_file:
                tree = root_file["sensor_data"]
                self.assertEqual(tree.num_entries, 1)
                arrays = tree.arrays(library="np")
                self.assertEqual(int(arrays["RTD1_raw"][0]), 8281)
                self.assertAlmostEqual(float(arrays["RTD1_T_cal_C"][0]), 20.673)

    def test_self_test_creates_only_selected_file_formats(self) -> None:
        parser = reader.build_parser()
        for output, expected_csv, expected_root in (
            ("csv", True, False),
            ("root", False, True),
            ("csv,root", True, True),
        ):
            with self.subTest(output=output), tempfile.TemporaryDirectory() as temp:
                args = parser.parse_args(
                    [
                        "--self-test",
                        "--config",
                        str(self.config),
                        "--reader",
                        "rtd",
                        "--data-dir",
                        temp,
                        "--outputs",
                        output,
                    ]
                )
                self.assertEqual(reader.self_test(args), 0)
                target = Path(temp) / "self-test"
                self.assertEqual(bool(list((target / "csv").glob("*.csv"))), expected_csv)
                self.assertEqual(bool(list((target / "root").glob("*.root"))), expected_root)


LAYOUT_YAML = """
readers:
  mixed:
    delimiter: tab
    sensors:
      A:
        enabled: true
        channels: 3
        fields:
          - {name: a, type: int}
          - {name: spare, skip: true}
          - {name: c, unit: V, plot: false}
      Off:
        enabled: false
        channels: 2
        fields:
          - {name: x}
          - {name: y}
      B:
        enabled: true
        channels: 1
        fields:
          - {name: d, unit: C}
    sample_line: "1\\tnot-a-number\\t3.5\\t9\\t9\\t6.25"
"""


class PlotSkipTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.config = Path(self.temp.name) / "readers.yaml"
        self.config.write_text(LAYOUT_YAML, encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_layout_counts_skipped_and_disabled_columns(self) -> None:
        channels, columns = reader.load_layout(self.config, "mixed")
        self.assertEqual(columns, 6)
        self.assertEqual([c.display_name for c in channels], ["A.a", "A.c", "B.d"])
        self.assertEqual([c.column for c in channels], [0, 2, 5])
        self.assertEqual([c.plot for c in channels], [True, False, True])

    def test_skipped_columns_are_not_parsed_or_saved(self) -> None:
        channels, columns = reader.load_layout(self.config, "mixed")
        values = reader.parse_csv_line(
            "1\tnot-a-number\t3.5\t9\t9\t6.25", channels, delimiter="\t", columns=columns
        )
        self.assertEqual(values, [1, 3.5, 6.25])
        with self.assertRaisesRegex(ValueError, r"expected 6 values \(3 saved \+ 3 skipped\)"):
            reader.parse_csv_line("1\t2\t3", channels, delimiter="\t", columns=columns)

    def test_plot_false_is_not_sent_to_influxdb(self) -> None:
        from unittest.mock import Mock

        from influxdb_client import Point

        channels, _ = reader.load_layout(self.config, "mixed")
        sink = reader.InfluxSink.__new__(reader.InfluxSink)
        sink._Point = Point
        sink._write_api = Mock()
        sink.channels = channels
        sink.measurement, sink.setup, sink.bucket, sink.org = "m", "s", "b", "o"
        sink._write_now(datetime.now(timezone.utc), [1, 3.5, 6.25])
        points = sink._write_api.write.call_args.kwargs["record"]
        self.assertEqual(
            sorted(point.to_line_protocol().split(",channel=")[1].split(",")[0] for point in points),
            ["a", "d"],
        )

    def test_self_test_saves_only_kept_columns(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            args = reader.build_parser().parse_args(
                ["--self-test", "--config", str(self.config), "--reader", "mixed",
                 "--data-dir", temp, "--outputs", "csv,root"]
            )
            self.assertEqual(reader.self_test(args), 0)
            csv_file = next((Path(temp) / "self-test" / "csv").glob("*.csv"))
            header, row = csv_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(header.split(",")[1:], ["A.a", "A.c", "B.d"])   # after timestamp_ns
            self.assertEqual(row.split(",")[1:], ["1", "3.5", "6.25"])
            root_file = next((Path(temp) / "self-test" / "root").glob("*.root"))
            with uproot.open(root_file) as handle:
                self.assertEqual(
                    set(handle["sensor_data"].keys()), {"timestamp_ns", "A_a", "A_c", "B_d"}
                )

    def test_skip_must_be_true_or_false(self) -> None:
        self.config.write_text(
            LAYOUT_YAML.replace("skip: true", 'skip: "maybe"'), encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "must be true or false"):
            reader.load_layout(self.config, "mixed")


METER_YAML = """
readers:
  laser:
    enabled: true
    port: auto
    setup: laser_setup
    pm1xx: {sample_rate_hz: 50, wavelength_nm: 1470, bandwidth: high}
    sensors:
      PM103:
        enabled: true
        fields:
          - {name: power, unit: W}
          - {name: temperature, unit: C, plot: false}
"""


class FakeInflux:
    def __init__(self, **_: object) -> None:
        self.rows: list[tuple] = []

    def write(self, timestamp: datetime, values: object) -> None:
        self.rows.append((timestamp, tuple(values)))

    def write_event(self, timestamp: datetime, guard: str, event: str, text: str, value: float) -> None:
        self.events = getattr(self, "events", []) + [(guard, event, text)]

    def close(self) -> None:
        pass


class LogFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name) / "logs"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def at(self, text: str) -> object:
        from unittest.mock import patch

        moment = datetime.fromisoformat(text).replace(tzinfo=timezone.utc)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):  # type: ignore[override]
                return moment

        return patch.object(reader, "datetime", Clock)

    def test_daily_files_timestamps_and_cleanup(self) -> None:
        self.dir.mkdir()
        for day in ("2026-11-01", "2026-11-04", "2026-11-05"):
            (self.dir / f"ch552_{day}.log").write_text("old\n")
        (self.dir / "other_2026-11-01.log").write_text("another reader\n")
        log = reader.DailyLog(self.dir, "ch552", keep_days=30, max_bytes=10_000)
        with self.at("2026-12-04T23:59:58.123"):
            log.write_line("first")
        with self.at("2026-12-05T00:00:01"):
            log.write_line("second")
        log.close()
        log.write_line("after close is ignored")
        names = sorted(p.name for p in self.dir.iterdir())
        # kept: the last 30 days (2026-11-06 .. 2026-12-05) and other readers' files
        self.assertEqual(names, ["ch552_2026-12-04.log", "ch552_2026-12-05.log", "other_2026-11-01.log"])
        self.assertEqual((self.dir / "ch552_2026-12-04.log").read_text(),
                         "2026-12-04T23:59:58.123Z first\n")
        self.assertEqual((self.dir / "ch552_2026-12-05.log").read_text(),
                         "2026-12-05T00:00:01.000Z second\n")

    def test_daily_size_cap(self) -> None:
        log = reader.DailyLog(self.dir, "noisy", keep_days=2, max_bytes=120)
        with self.at("2026-12-04T10:00:00"):
            for number in range(10):
                log.write_line(f"[IGNORED] line {number}")
        text = (self.dir / "noisy_2026-12-04.log").read_text()
        self.assertIn("[LOG] daily limit of 0.00012 MB reached", text)
        self.assertNotIn("line 9", text)
        with self.at("2026-12-05T00:00:00"):
            log.write_line("next day")
        self.assertIn("next day", (self.dir / "noisy_2026-12-05.log").read_text())
        log.close()

    def test_tee_splits_lines(self) -> None:
        import io

        console = io.StringIO()
        log = reader.DailyLog(self.dir, "r", keep_days=1, max_bytes=10_000)
        tee = reader.TeeStream(console, log)
        with self.at("2026-12-04T10:00:00"):
            tee.write("one\ntw")
            tee.write("o\r\nthree")
            tee.flush()
        log.close()
        self.assertEqual(console.getvalue(), "one\ntwo\r\nthree")
        self.assertEqual((self.dir / "r_2026-12-04.log").read_text().splitlines(),
                         ["2026-12-04T10:00:00.000Z one", "2026-12-04T10:00:00.000Z two"])

    def test_main_logs_to_file_including_fatal_errors(self) -> None:
        import io
        from contextlib import redirect_stderr, redirect_stdout

        config = Path(self.temp.name) / "readers.yaml"
        config.write_text("readers:\n  laser:\n    enabled: true\n    pm1xx: {}\n")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = reader.main(["--config", str(config), "--reader", "laser", "--serial", "auto",
                                "--data-dir", self.temp.name, "--log-dir", str(self.dir), "--log-days", "7"])
            self.assertIs(sys.stdout, out)          # console streams are restored
            self.assertIs(sys.stderr, err)
        self.assertEqual(code, 1)                    # no InfluxDB settings in this test
        files = list(self.dir.glob("laser_*.log"))
        self.assertEqual(len(files), 1)
        text = files[0].read_text()
        self.assertIn("Log files:", text)
        self.assertIn("FATAL: ", text)
        self.assertIn("FATAL: ", err.getvalue())

    def test_no_log_files_when_disabled(self) -> None:
        args = reader.build_parser().parse_args(["--serial", "x", "--log-dir", str(self.dir), "--log-days", "0"])
        self.assertIsNone(reader.start_log_files(args))
        self.assertFalse(self.dir.exists())


class TimezoneTests(unittest.TestCase):
    WINTER = datetime(2026, 12, 5, 3, 50, 1, tzinfo=timezone.utc)    # 20:50:01 MST on Dec 4
    SUMMER = datetime(2026, 7, 5, 3, 50, 1, tzinfo=timezone.utc)     # 21:50:01 MDT on Jul 4

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        reader.set_display_timezone("America/Denver")

    def tearDown(self) -> None:
        reader.set_display_timezone(None)
        self.temp.cleanup()

    def test_local_times_with_daylight_saving(self) -> None:
        self.assertEqual(reader.local_time(self.WINTER).isoformat(), "2026-12-04T20:50:01-07:00")
        self.assertEqual(reader.local_time(self.SUMMER).isoformat(), "2026-07-04T21:50:01-06:00")
        self.assertEqual(reader.file_stamp(self.WINTER), "20261204T205001_000000MST")
        self.assertEqual(reader.file_stamp(self.SUMMER), "20260704T215001_000000MDT")
        reader.set_display_timezone(None)
        self.assertEqual(reader.file_stamp(self.WINTER), "20261205T035001_000000Z")
        with self.assertRaisesRegex(ValueError, "Unknown timezone 'Mountain'"):
            reader.set_display_timezone("Mountain")

    def test_csv_time_columns(self) -> None:
        channel = reader.Channel("S", "v", "", "float")
        moment = self.WINTER.replace(microsecond=123456)
        cases = {
            "ns": ["timestamp_ns,S.v", "1796442601123456000,1.5"],   # default: exact, no rounding
            "local,ns,utc": ["timestamp_utc,timestamp_ns,timestamp_local,S.v",
                             "2026-12-05T03:50:01.123456+00:00,1796442601123456000,"
                             "2026-12-04T20:50:01.123456-07:00,1.5"],
        }
        try:
            for index, (setting, expected) in enumerate(cases.items()):
                reader.set_csv_times(setting)
                sink = reader.CsvSink(self.dir, "data", [channel], session_stamp=str(index))
                sink.write(moment, [1.5])
                sink.close()
                self.assertEqual((self.dir / f"data_{index}.csv").read_text().splitlines(), expected)
            reader.set_csv_times("local")
            sink = reader.CsvSink(self.dir, "data", [channel], session_stamp="local")
            sink.write(moment, [1.5])
            sink.close()
            self.assertEqual((self.dir / "data_local.csv").read_text().splitlines(),
                             ["timestamp_local,S.v", "2026-12-04T20:50:01.123456-07:00,1.5"])
            for bad in ("", "ns,seconds", []):
                with self.assertRaises(ValueError, msg=bad):
                    reader.set_csv_times(bad)
        finally:
            reader.set_csv_times("ns")
        self.assertEqual(reader.build_parser().parse_args(["--self-test"]).csv_times, "ns")

    def test_metadata_and_log_files_use_local_dates(self) -> None:
        from unittest.mock import patch

        data = self.dir / "data.csv"
        data.write_text("")
        meta = reader.write_metadata_file(data, {"k": "v"}).read_text()
        self.assertIn("file_started_local,", meta)
        self.assertIn("timezone,America/Denver", meta)

        log = reader.DailyLog(self.dir / "logs", "ch552", keep_days=5, max_bytes=10_000)
        for moment, line in ((datetime(2026, 12, 5, 6, 59, 59, tzinfo=timezone.utc), "before local midnight"),
                             (datetime(2026, 12, 5, 7, 0, 0, tzinfo=timezone.utc), "after local midnight")):
            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):  # type: ignore[override]
                    return moment

            with patch.object(reader, "datetime", Clock):
                log.write_line(line)
        log.close()
        self.assertEqual((self.dir / "logs" / "ch552_2026-12-04.log").read_text(),
                         "2026-12-04T23:59:59.000-07:00 before local midnight\n")
        self.assertEqual((self.dir / "logs" / "ch552_2026-12-05.log").read_text(),
                         "2026-12-05T00:00:00.000-07:00 after local midnight\n")

    def test_guard_events_get_local_time_and_keep_old_columns(self) -> None:
        import io
        import time
        from contextlib import redirect_stdout

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_actions import FakeDevices

        devices = FakeDevices()
        self.addCleanup(devices.close)
        config = self.dir / "readers.yaml"
        config.write_text(
            "actions:\n"
            f"  warn: {{type: notify, url: 'http://127.0.0.1:{devices.port}/hook', message: '{{time}} {{value}}'}}\n"
            "readers:\n  a:\n    enabled: true\n    port: /dev/x\n    sensors:\n"
            "      S:\n        enabled: true\n        fields: [{name: v}]\n"
            "        guards: [{above: 1, do: [warn]}]\n")
        args = reader.build_parser().parse_args(["--config", str(config), "--reader", "a", "--file", "a",
                                                 "--data-dir", str(self.dir / "data"),
                                                 "--project-root", str(self.dir)])
        channels = [reader.Channel("S", "v", "", "float")]
        events = self.dir / "data" / "csv" / "a_guard_events.csv"

        def trip_once() -> None:
            with redirect_stdout(io.StringIO()):
                runner = reader.start_guards(args, channels, None)
                runner.update([2.0])
                deadline = time.monotonic() + 5
                while (not runner._jobs.empty() or runner.states[0].busy) and time.monotonic() < deadline:
                    time.sleep(0.01)
                runner.close()

        trip_once()
        header, row = events.read_text().splitlines()[:2]
        self.assertEqual(header, "time_utc,time_local,guard,event,value,unit,text")
        self.assertRegex(row.split(",")[1], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+-0[67]:00$")
        self.assertRegex(devices.texts()[0], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} M[SD]T 2$")
        status = (self.dir / "data" / "logs" / "a_guards.json").read_text()
        self.assertRegex(status, r'"since": "\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} M[SD]T"')

        events.write_text("time_utc,guard,event,value,unit,text\n")     # a file from before timezone:
        trip_once()
        self.assertEqual(len(events.read_text().splitlines()[1].split(",")), 6)

    def test_timezone_comes_from_the_reader_configuration(self) -> None:
        import io
        from contextlib import redirect_stderr, redirect_stdout

        config = self.dir / "readers.yaml"
        config.write_text("defaults:\n  timezone: America/Denver\nreaders:\n  a:\n    enabled: true\n"
                          "    port: /dev/x\n    sensors:\n      S: {enabled: true, fields: [{name: v}]}\n"
                          "  b:\n    enabled: true\n    timezone: UTC\n    port: /dev/y\n"
                          "    sensors:\n      S: {enabled: true, fields: [{name: v}]}\n")
        reader.set_display_timezone(None)
        out = io.StringIO()
        with redirect_stdout(out):
            reader.apply_timezone(reader.build_parser().parse_args(["--config", str(config), "--reader", "a"]))
        self.assertEqual(reader.DISPLAY_TZ_NAME, "America/Denver")
        self.assertIn("Time zone:   America/Denver", out.getvalue())
        with redirect_stdout(io.StringIO()):
            reader.apply_timezone(reader.build_parser().parse_args(["--config", str(config), "--reader", "b"]))
        self.assertEqual(reader.DISPLAY_TZ_NAME, "UTC")
        config.write_text(config.read_text().replace("America/Denver", "Mountain"))
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            self.assertEqual(reader.main(["--config", str(config), "--reader", "a", "--serial", "/dev/x"]), 1)
        self.assertIn("FATAL: Unknown timezone 'Mountain'", err.getvalue())


class PowerMeterReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.config = self.dir / "readers.yaml"
        self.config.write_text(METER_YAML, encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def args(self, *extra: str) -> object:
        return reader.build_parser().parse_args(
            ["--config", str(self.config), "--reader", "laser", "--serial", "auto", "--setup", "laser_setup",
             "--file", "laser", "--data-dir", str(self.dir / "data"), "--outputs", "csv,root",
             "--stop-file", str(self.dir / "stop"), "--reconnect-seconds", "0.05", *extra]
        )

    def test_default_sensor_is_power_in_watts(self) -> None:
        self.config.write_text("readers:\n  laser:\n    enabled: true\n    pm1xx: {}\n", encoding="utf-8")
        channels, _ = reader.load_layout(self.config, "laser")
        self.assertEqual([(c.display_name, c.unit) for c in channels], [("PM.power", "W")])

    def test_only_power_and_temperature_fields(self) -> None:
        self.config.write_text(METER_YAML.replace("name: temperature", "name: voltage"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "must start with power or temp"):
            reader.load_layout(self.config, "laser")

    def test_custom_field_names_after_power_or_temp(self) -> None:
        text = (METER_YAML.replace("name: power", "name: Power_laser1")
                .replace("name: temperature", "name: TEMP2"))
        self.config.write_text(text, encoding="utf-8")
        channels, _ = reader.load_layout(self.config, "laser")
        self.assertEqual([c.display_name for c in channels], ["PM103.Power_laser1", "PM103.TEMP2"])

    def test_power_unit_is_for_grafana_only(self) -> None:
        self.config.write_text(METER_YAML.replace("unit: W", "unit: uW"), encoding="utf-8")
        channels, _ = reader.load_layout(self.config, "laser")
        power = channels[0]
        self.assertEqual((power.unit, power.grafana_unit), ("W", "µW"))
        args = reader.build_parser().parse_args(
            ["--self-test", "--config", str(self.config), "--reader", "laser",
             "--data-dir", str(self.dir), "--outputs", "csv"]
        )
        self.assertEqual(reader.self_test(args), 0)
        metadata = next((self.dir / "self-test" / "csv").glob("*_metadata.csv")).read_text(encoding="utf-8")
        self.assertIn("PM103.power [W]", metadata)
        self.assertIn("grafana_display_units,PM103.power [µW]", metadata)

        self.config.write_text(METER_YAML.replace("unit: W", "unit: kW"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "power unit must be one of W, mW, uW, nW, pW"):
            reader.load_layout(self.config, "laser")

    def test_guard_switches_outlet_and_records_events(self) -> None:
        import io
        import threading
        from contextlib import redirect_stdout
        from unittest.mock import patch

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_actions import FakeDevices, actions

        actions.SWITCH_SETTLE_SECONDS = 0
        devices = FakeDevices()
        self.addCleanup(devices.close)
        (self.dir / ".env").write_text(f"PDU_PASSWORD=pw\nNOTIFY_URL=http://127.0.0.1:{devices.port}/hook\n")
        config = METER_YAML.replace("unit: W", "unit: mW").replace(
            "          - {name: temperature, unit: C, plot: false}\n",
            "          - {name: temperature, unit: C, plot: false}\n"
            "        guards:\n"
            "          - {field: power, above: 400, for_seconds: 0, do: [rack]}\n")
        config = (
            "actions:\n"
            "  rack:\n"
            f"    type: netbooter\n    host: 127.0.0.1:{devices.port}\n    user: admin\n"
            "    password_env: PDU_PASSWORD\n    outlet: 5\n"
            "    notify: {url_env: NOTIFY_URL, message: \"{reason}: {result}\"}\n" + config
        )
        self.config.write_text(config, encoding="utf-8")
        influx = FakeInflux()
        stopper = threading.Timer(1.0, lambda: (self.dir / "stop").touch())
        output = io.StringIO()
        with patch.dict("os.environ", {"INFLUX_TOKEN": "t", "INFLUX_ORG": "o", "INFLUX_BUCKET": "b"}), \
                patch.object(reader, "InfluxSink", lambda **kw: influx), redirect_stdout(output):
            stopper.start()
            self.assertEqual(reader.run_reader(self.args("--simulate-meter", "--project-root", str(self.dir))), 0)
        log = output.getvalue()
        self.assertIn("Guard:       PM103.power above 400 mW for 0 s -> rack", log)
        self.assertEqual(devices.bits, "01111")
        # The simulated meter reads about 0.5 W = 500 mW, so the limit in mW is crossed.
        self.assertRegex(devices.texts()[0], r"^PM103.power above 400 mW for 0 s \(now 4\d\d|5\d\d")
        self.assertIn("rack: outlet 5 OFF (confirmed)", devices.texts()[0])
        events = (self.dir / "data" / "csv" / "laser_guard_events.csv").read_text().splitlines()
        self.assertEqual(events[0], "time_utc,guard,event,value,unit,text")    # no timezone: UTC only
        self.assertIn(",PM103.power above 400,trip,", events[1])
        self.assertEqual(influx.events[0][:2], ("PM103.power above 400", "trip"))
        self.assertIn("[GUARD] PM103.power above 400 mW", log)

    def test_self_test_writes_metadata_file(self) -> None:
        args = reader.build_parser().parse_args(
            ["--self-test", "--config", str(self.config), "--reader", "laser",
             "--data-dir", str(self.dir), "--outputs", "csv,root"]
        )
        self.assertEqual(reader.self_test(args), 0)
        metadata = next((self.dir / "self-test" / "csv").glob("*_metadata.csv"))
        text = metadata.read_text(encoding="utf-8")
        self.assertIn("meter_model,PM103", text)
        self.assertIn("wavelength_nm_set,1470", text)

    def test_run_writes_data_metadata_and_reconnect_line(self) -> None:
        import io
        import threading
        from contextlib import redirect_stdout
        from unittest.mock import patch

        pm1xx = reader.load_pm1xx()
        calls = {"n": 0}

        class FlakyManager(pm1xx.SimulatedResourceManager):
            """A meter that drops out once after 5 power readings."""
            def open_resource(self, resource: str, **kw: object):
                inst = super().open_resource(resource, **kw)
                original = inst.query
                def query(command: str) -> str:
                    if command == "MEAS:POW?":
                        calls["n"] += 1
                        if calls["n"] == 6:
                            raise OSError("USB device disconnected")
                    return original(command)
                inst.query = query
                return inst

        args = self.args()
        meter = pm1xx.Pm1xxMeter("auto", pm1xx.parse_settings({"sample_rate_hz": 50}), lambda b: FlakyManager())
        influx = FakeInflux()
        stopper = threading.Timer(0.6, lambda: (self.dir / "stop").touch())
        with patch.dict("os.environ", {"INFLUX_TOKEN": "t", "INFLUX_ORG": "o", "INFLUX_BUCKET": "b"}), \
                patch.object(reader, "InfluxSink", lambda **kw: influx), \
                patch.object(reader, "power_meter", lambda a, c: meter):
            stopper.start()
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(reader.run_reader(args), 0)
        self.assertIn("Power meter returned to Local", output.getvalue())
        self.assertEqual(meter._rm, None)
        data_file = next(p for p in (self.dir / "data" / "csv").glob("*.csv") if not p.name.endswith("_metadata.csv"))
        rows = data_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(rows[0].split(","), ["timestamp_ns", "PM103.power", "PM103.temperature"])
        self.assertGreater(len(rows) - 1, 10)
        metadata = data_file.with_name(data_file.stem + "_metadata.csv").read_text(encoding="utf-8")
        self.assertIn(f"data_file,{data_file.name}", metadata)
        self.assertIn("meter_connected_utc,", metadata)
        self.assertEqual(metadata.count("reconnected_utc,"), 1)
        self.assertEqual(len(influx.rows), len(rows) - 1)
        root_file = next((self.dir / "data" / "root").glob("*/*.root"))   # a piece in its day folder
        with uproot.open(root_file) as handle:
            self.assertIn("instrument", str(handle["metadata"]))

    def test_root_only_puts_metadata_beside_root_file(self) -> None:
        channels, _ = reader.load_layout(self.config, "laser")
        files = reader.Outputs(
            data_dir=self.dir, basename="x", channels=channels, outputs={"root"}, root_batch_size=1,
            csv_rotate="month", root_rotate="month", influx_sink=None, metadata={"meter_serial": "P1"},
        )
        files.write(datetime.now(timezone.utc), [0.5, 21.0])
        files.note("reconnected_utc", "later")
        files.close()
        self.assertEqual(files.metadata_path.parent, self.dir / "root")
        self.assertTrue(files.metadata_path.read_text(encoding="utf-8").rstrip().endswith("reconnected_utc,later"))

    def test_influx_skips_values_that_are_not_numbers(self) -> None:
        from unittest.mock import Mock

        from influxdb_client import Point

        channels, _ = reader.load_layout(self.config, "laser")
        sink = reader.InfluxSink.__new__(reader.InfluxSink)
        sink._Point, sink._write_api, sink.channels = Point, Mock(), [
            reader.Channel("PM103", "power", "W", "float", 0, True),
            reader.Channel("PM103", "temperature", "C", "float", 1, True),
        ]
        sink.measurement, sink.setup, sink.bucket, sink.org = "m", "s", "b", "o"
        sink._write_now(datetime.now(timezone.utc), [0.5, float("nan")])
        points = sink._write_api.write.call_args.kwargs["record"]
        self.assertEqual(len(points), 1)


if __name__ == "__main__":
    unittest.main()
