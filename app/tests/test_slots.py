"""File slots: fixed calendar slots, CSV append, ROOT pieces and their merge.

Timestamps are simulated (no waiting for real boundaries). They lie in the past,
so the background merge, which compares with the real clock, sees their slots as ended.
"""
from __future__ import annotations

import importlib.util
import io
import shutil
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

import uproot

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"
if "reader" in sys.modules:
    reader = sys.modules["reader"]
else:
    SPEC = importlib.util.spec_from_file_location("reader", APP / "reader" / "reader.py")
    assert SPEC and SPEC.loader
    reader = importlib.util.module_from_spec(SPEC)
    sys.modules[SPEC.name] = reader
    SPEC.loader.exec_module(reader)
slots = reader.load_slots()

DENVER = "America/Denver"


def utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=timezone.utc)


def denver(*parts: int) -> datetime:
    """Local Denver wall time -> aware UTC datetime."""
    return slots.wall_to_utc(datetime(*parts), reader.load_timezone(DENVER))


def entries(path: Path) -> int:
    with uproot.open(path) as handle:
        return int(handle["sensor_data"].num_entries)


class SlotCalculationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tz = reader.load_timezone(DENVER)

    def slot(self, hours: float, *wall: int):
        return slots.slot_for(denver(*wall), hours, self.tz)

    def test_slots_start_on_the_first_of_the_month(self) -> None:
        slot = self.slot(96, 2026, 12, 6, 12, 0)
        self.assertEqual((slot.label, slot.span), ("2026-12-05", "96h"))
        self.assertEqual((slot.start_wall, slot.end_wall), (datetime(2026, 12, 5), datetime(2026, 12, 9)))
        self.assertEqual(self.slot(96, 2026, 12, 1, 0, 0).label, "2026-12-01")
        self.assertEqual(self.slot(96, 2026, 12, 4, 23, 59).label, "2026-12-01")

    def test_month_end_shortens_the_last_slot(self) -> None:
        last = self.slot(96, 2026, 12, 31, 23, 59)
        self.assertEqual((last.label, last.end_wall), ("2026-12-29", datetime(2027, 1, 1)))
        self.assertEqual(self.slot(96, 2027, 1, 1, 0, 0).label, "2027-01-01")
        self.assertEqual(self.slot(48, 2026, 12, 31, 5, 0).end_wall, datetime(2027, 1, 1))

    def test_february(self) -> None:
        self.assertEqual(self.slot(96, 2027, 2, 27, 0, 0).end_wall, datetime(2027, 3, 1))   # 28 days
        self.assertEqual(self.slot(96, 2027, 2, 27, 0, 0).label, "2027-02-25")
        leap = self.slot(24, 2028, 2, 29, 12, 0)
        self.assertEqual((leap.label, leap.end_wall), ("2028-02-29", datetime(2028, 3, 1)))
        self.assertEqual(self.slot(0, 2028, 2, 29, 12, 0).start_wall, datetime(2028, 2, 1))

    def test_monthly_and_hour_lengths(self) -> None:
        month = self.slot(0, 2026, 12, 6, 12, 0)
        self.assertEqual((month.label, month.span), ("2026-12-01", "month"))
        self.assertEqual(month.end_wall, datetime(2027, 1, 1))
        self.assertEqual(self.slot(12, 2026, 12, 6, 13, 0).label, "2026-12-06T1200")
        self.assertEqual(self.slot(8, 2026, 12, 2, 7, 0).label, "2026-12-02T0000")
        self.assertEqual(self.slot(8, 2026, 12, 2, 16, 0).label, "2026-12-02T1600")
        self.assertEqual(self.slot(72, 2026, 12, 31, 9, 0).label, "2026-12-31")   # 1st, 4th, ..., 31st

    def test_daylight_saving_changes(self) -> None:
        spring = self.slot(24, 2026, 3, 8, 12, 0)   # 23-hour day
        self.assertEqual(spring.end_utc - spring.start_utc, timedelta(hours=23))
        fall = self.slot(24, 2026, 11, 1, 12, 0)    # 25-hour day
        self.assertEqual(fall.end_utc - fall.start_utc, timedelta(hours=25))
        # Both 01:30 of Nov 1 (MDT, then MST) belong to the same 1-hour slot.
        first, second = utc(2026, 11, 1, 7, 30), utc(2026, 11, 1, 8, 30)
        self.assertEqual(slots.slot_for(first, 1, self.tz), slots.slot_for(second, 1, self.tz))
        self.assertTrue(slots.slot_for(first, 1, self.tz).contains(second))

    def test_utc_when_no_timezone(self) -> None:
        slot = slots.slot_for(utc(2026, 12, 6, 3, 0), 24, None)
        self.assertEqual((slot.label, slot.start_utc), ("2026-12-06", utc(2026, 12, 6)))

    def test_rotation_texts(self) -> None:
        cases = {"12h": "12h", "36H": "36h", " 4 d ": "4d", "1w": "1w", "2w": "2w", "month": "month",
                 "Month": "month", 24: "24h", 0: "month", "0": "month", "96": "96h", 36.0: "36h"}
        for value, text in cases.items():
            self.assertEqual(slots.parse_period(value).text, text, value)
        for bad in ("1.5h", "0h", "0d", "90m", "2 months", "1y", "", -1, 1.5, True, None):
            with self.assertRaises(ValueError, msg=bad):
                slots.parse_period(bad, "csv_rotate")
        self.assertEqual(slots.parse_period("96h").key, slots.parse_period("4d").key)
        self.assertNotEqual(slots.parse_period("168h").key, slots.parse_period("1w").key)   # 1w: Mondays
        self.assertEqual(slots.parse_period("2d").hours, 48)
        self.assertEqual(slots.parse_period("1w").hours, 168)
        self.assertEqual(slots.parse_period("month").hours, 0)

    def test_rotation_setting_reader_wins(self) -> None:
        setting = slots.rotation_setting
        self.assertEqual(setting({}, {}, "csv").text, "1d")
        self.assertEqual(setting({"csv_rotate_hours": 48}, {}, "csv").text, "48h")
        self.assertEqual(setting({"csv_rotate": "1w"}, {"csv_rotate_hours": 12}, "csv").text, "12h")
        self.assertEqual(setting({"rotate_hours": 6}, {"root_rotate": "2d"}, "root").text, "2d")
        self.assertEqual(setting({"rotate_hours": 6}, {}, "root").text, "6h")
        with self.assertRaisesRegex(ValueError, "both set"):
            setting({}, {"csv_rotate": "1d", "csv_rotate_hours": 24}, "csv")

    def test_36_hours(self) -> None:
        starts = [self.slot("36h", 2026, 12, day, hour, 0).start_wall for day, hour in
                  ((1, 5), (2, 13), (4, 1), (31, 5))]
        self.assertEqual(starts, [datetime(2026, 12, 1), datetime(2026, 12, 2, 12),
                                  datetime(2026, 12, 4), datetime(2026, 12, 31)])
        self.assertEqual(self.slot("36h", 2026, 12, 2, 13, 0).label, "2026-12-02T1200")
        self.assertEqual(self.slot("36h", 2026, 12, 31, 5, 0).end_wall, datetime(2027, 1, 1))   # 24 h left
        four_days, hours = self.slot("4d", 2026, 12, 6, 12, 0), self.slot(96, 2026, 12, 6, 12, 0)
        self.assertEqual((four_days.label, four_days.start_utc, four_days.end_utc),
                         (hours.label, hours.start_utc, hours.end_utc))

    def test_weeks_start_on_monday_and_cross_month_ends(self) -> None:
        slot = self.slot("1w", 2026, 12, 31, 12, 0)   # a Thursday
        self.assertEqual((slot.label, slot.span), ("2026-W53", "1w"))
        self.assertEqual((slot.start_wall, slot.end_wall), (datetime(2026, 12, 28), datetime(2027, 1, 4)))
        self.assertEqual(self.slot("1w", 2027, 1, 3, 23, 59).label, "2026-W53")   # still the same week
        self.assertEqual(self.slot("1w", 2027, 1, 4, 0, 0).label, "2027-W01")
        two = self.slot("2w", 2026, 12, 9, 12, 0)
        self.assertEqual(two.start_wall.weekday(), 0)
        self.assertEqual(two.end_wall - two.start_wall, timedelta(weeks=2))
        self.assertTrue(two.start_wall <= datetime(2026, 12, 9, 12) < two.end_wall)
        # a week with a daylight-saving change is 167 or 169 real hours
        spring = self.slot("1w", 2026, 3, 8, 12, 0)
        self.assertEqual(spring.end_utc - spring.start_utc, timedelta(hours=167))
        self.assertEqual(slots.slot_end_wall("2026-W53", "1w"), datetime(2027, 1, 4))
        path = slots.piece_path(Path("/r"), "L3", slot, "20261231T120000_000000MST", "2026-12-31")
        piece = slots.parse_piece(path)
        self.assertEqual((piece.label, piece.span), ("2026-W53", "1w"))

    def test_preview(self) -> None:
        now = denver(2026, 12, 6, 12, 0)
        self.assertEqual(slots.preview("1d", now, self.tz),
                         "31 per month from the 1st 00:00: Tue Dec 1 00:00, Wed Dec 2 00:00, "
                         "Thu Dec 3 00:00, ..., Thu Dec 31 00:00")
        self.assertIn("last one shorter (72h, ends Fri Jan 1 00:00)", slots.preview("4d", now, self.tz))
        self.assertEqual(slots.preview("1w", now, self.tz),
                         "from Monday 00:00: Mon Nov 30 00:00, Mon Dec 7 00:00, Mon Dec 14 00:00, ...")
        self.assertEqual(slots.preview("month", now, self.tz),
                         "one per month: Tue Dec 1 00:00 to Fri Jan 1 00:00")

    def test_piece_names(self) -> None:
        slot = self.slot(96, 2026, 12, 6, 12, 0)
        path = slots.piece_path(Path("/data/root"), "L3_power", slot, "20261206T120000_000000MST", "2026-12-06")
        self.assertEqual(str(path), "/data/root/2026-12-06/L3_power_slot2026-12-05+96h_20261206T120000_000000MST.root")
        piece = slots.parse_piece(path)
        self.assertEqual((piece.base, piece.label, piece.span), ("L3_power", "2026-12-05", "96h"))
        self.assertEqual(slots.slot_end_wall("2026-12-29", "96h"), datetime(2027, 1, 1))
        self.assertEqual(slots.slot_end_wall("2026-12-01", "month"), datetime(2027, 1, 1))


class SlotCsvTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.channels = [reader.Channel("S", "v", "", "float")]

    def tearDown(self) -> None:
        self.temp.cleanup()

    def sink(self, channels=None):
        return reader.SlotCsvSink(self.dir, "data", channels or self.channels, "2026-12-05")

    def test_restart_appends_with_one_header(self) -> None:
        first = self.sink()
        first.write(utc(2026, 12, 5, 1), [1.0])
        first.close()
        second = self.sink()
        self.assertTrue(second.appended)
        second.write(utc(2026, 12, 5, 2), [2.0])
        second.close()
        lines = (self.dir / "data_2026-12-05.csv").read_text().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0], "timestamp_ns,S.v")

    def test_incomplete_last_line_is_removed(self) -> None:
        sink = self.sink()
        sink.write(utc(2026, 12, 5, 1), [1.0])
        sink.close()
        path = self.dir / "data_2026-12-05.csv"
        with path.open("a") as stream:
            stream.write("17964696000000")   # power cut in the middle of a row
        again = self.sink()
        self.assertGreater(again.repaired, 0)
        again.write(utc(2026, 12, 5, 3), [3.0])
        again.close()
        lines = path.read_text().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[2], f"{reader.timestamp_ns(utc(2026, 12, 5, 3))},3.0")
        self.assertTrue(all(line.count(",") == 1 for line in lines))

    def test_different_fields_go_to_a_second_file(self) -> None:
        self.sink().close()
        other = self.sink([reader.Channel("S", "v", "", "float"), reader.Channel("S", "w", "", "float")])
        other.close()
        self.assertEqual(other.path.name, "data_2026-12-05_2.csv")
        again = self.sink()   # same fields as the first file: back to it
        again.close()
        self.assertEqual(again.path.name, "data_2026-12-05.csv")

    def test_two_writers_are_refused(self) -> None:
        first = self.sink()
        try:
            with self.assertRaisesRegex(RuntimeError, "already being written"):
                self.sink()
        finally:
            first.close()


class MergeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "root"
        self.channels = [reader.Channel("S", "v", "", "float")]
        self.slot = slots.slot_for(utc(2025, 3, 2, 12), 96, None)   # 2025-03-01 + 96h
        self.count = 0

    def tearDown(self) -> None:
        self.temp.cleanup()

    def piece(self, rows: int, channels=None, day: str = "2025-03-02") -> Path:
        self.count += 1
        path = slots.piece_path(self.root, "data", self.slot, f"20250302T00000{self.count}_000000Z", day)
        sink = reader.RootSink(self.root, "data", channels or self.channels, batch_size=7, path=path)
        start = utc(2025, 3, 2) + timedelta(hours=self.count)
        for index in range(rows):
            sink.write(start + timedelta(seconds=index), [float(index)])
        sink.close()
        return path

    def merge(self, stop=None):
        pieces = slots.find_pieces(self.root, "data")
        output = io.StringIO()
        with redirect_stdout(output):
            results = slots.merge_closed_slots(self.root, "data", datetime(2026, 1, 1), stop=stop)
        return results, output.getvalue()

    def test_merge_checks_and_deletes_pieces(self) -> None:
        self.piece(10)
        self.piece(25, day="2025-03-03")
        results, text = self.merge()
        target = self.root / "data_2025-03-01.root"
        self.assertEqual(results[0].files, [target])
        self.assertEqual(entries(target), 35)
        with uproot.open(target) as handle:
            times = handle["sensor_data"]["timestamp_ns"].array(library="np")
            self.assertTrue((times[1:] >= times[:-1]).all())
            self.assertIn('"entries": 35', str(handle["metadata"]))
        self.assertEqual(slots.find_pieces(self.root, "data"), [])
        self.assertFalse((self.root / "2025-03-02").exists())   # empty day folders removed
        self.assertIn("merged 2 ROOT piece(s) of slot 2025-03-01", text)

    def test_open_and_running_slots_are_not_merged(self) -> None:
        current = slots.slot_for(datetime.now(timezone.utc), 96, None)
        path = slots.piece_path(self.root, "data", current, "20990101T000000_000000Z", "2099-01-01")
        reader.RootSink(self.root, "data", self.channels, path=path).close()
        closed = self.piece(3)
        groups = slots.closed_slots(self.root, "data", slots.wall_time(datetime.now(timezone.utc), None),
                                    open_pieces=[closed])
        self.assertEqual(groups, {})

    def test_unreadable_piece_is_kept(self) -> None:
        self.piece(5)
        bad = self.piece(5)
        bad.write_bytes(b"not a ROOT file")
        results, text = self.merge()
        self.assertEqual(entries(self.root / "data_2025-03-01.root"), 5)
        self.assertTrue(bad.exists())
        self.assertIn("kept", text)

    def test_different_branches_go_to_a_second_file(self) -> None:
        self.piece(4)
        self.piece(6, channels=[reader.Channel("S", "w", "", "float")])
        self.merge()
        self.assertEqual(entries(self.root / "data_2025-03-01.root"), 4)
        self.assertEqual(entries(self.root / "data_2025-03-01_2.root"), 6)

    def test_empty_pieces_are_removed(self) -> None:
        self.piece(0)
        self.piece(3)
        self.merge()
        self.assertEqual(entries(self.root / "data_2025-03-01.root"), 3)
        self.assertEqual(slots.find_pieces(self.root, "data"), [])

    def test_stop_in_the_middle_keeps_the_pieces(self) -> None:
        class StopLater(threading.Event):
            def __init__(self) -> None:
                super().__init__()
                self.calls = 0

            def is_set(self) -> bool:
                self.calls += 1
                return self.calls > 3   # stop after a few chunks

        first, second = self.piece(40), self.piece(40)
        old = slots.MERGE_STEP_ENTRIES
        slots.MERGE_STEP_ENTRIES = 10
        try:
            with self.assertRaises(slots.MergeAborted):
                self.merge(stop=StopLater())
        finally:
            slots.MERGE_STEP_ENTRIES = old
        self.assertTrue(first.exists() and second.exists())
        self.assertEqual(list(self.root.glob("*.root*")), [])   # no merged file, no temporary

    def test_power_cut_during_merge(self) -> None:
        self.piece(8)
        stale = self.root / "data_2025-03-01.root.merging"
        stale.write_bytes(b"half written")
        other = self.root / "data_extra_2025-03-01.root.merging"   # another reader's merge: not ours
        other.write_bytes(b"x")
        removed = slots.remove_stale_temporaries(self.root, "data")
        self.assertEqual(removed, [stale])
        self.assertTrue(other.exists())
        self.merge()
        self.assertEqual(entries(self.root / "data_2025-03-01.root"), 8)

    def test_power_cut_after_rename_does_not_duplicate(self) -> None:
        piece = self.piece(8)
        backup = piece.with_suffix(".bak")
        shutil.copy(piece, backup)
        self.merge()
        backup.rename(piece)   # as if the pieces were not deleted yet
        results, text = self.merge()
        self.assertEqual(entries(self.root / "data_2025-03-01.root"), 8)
        self.assertFalse((self.root / "data_2025-03-01_2.root").exists())
        self.assertFalse(piece.exists())
        self.assertIn("was already in data_2025-03-01.root", text)


class Clock:
    """Simulated clock: the background merge sees this time as "now"."""

    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment


class OutputsSlotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.channels = [reader.Channel("S", "v", "", "float")]
        reader.set_display_timezone(DENVER)

    def tearDown(self) -> None:
        reader.set_display_timezone(None)
        self.temp.cleanup()

    def outputs(self, start: datetime, csv_hours: float = 24, root_hours: float = 48,
                metadata: dict | None = None, outputs=("csv", "root")):
        clock = Clock(start)
        with redirect_stdout(io.StringIO()):
            files = reader.Outputs(
                data_dir=self.dir, basename="L3", channels=self.channels, outputs=set(outputs),
                root_batch_size=4, csv_rotate=csv_hours, root_rotate=root_hours,
                influx_sink=None, metadata=metadata, file_slots=True, now=start, clock=clock,
            )
            files.wait_for_merge(10)   # the merge started at start-up
        files.test_clock = clock
        return files

    def run_rows(self, files, start: datetime, count: int, step: timedelta) -> str:
        """Write rows with simulated timestamps, let merges finish, then stop cleanly."""
        output = io.StringIO()
        with redirect_stdout(output):
            for index in range(count):
                moment = start + index * step
                files.test_clock.moment = moment
                files.write(moment, [float(index)])
            files.wait_for_merge(10)
            files.close()
        return output.getvalue()

    def csv_rows(self, name: str) -> list[str]:
        return (self.dir / "csv" / name).read_text().splitlines()[1:]

    def test_rows_follow_their_own_timestamps_across_the_month_end(self) -> None:
        start = denver(2025, 12, 30, 22, 0)
        files = self.outputs(start)
        # 22:00 Dec 30, then every 4 h up to 06:00 Jan 1 (9 rows).
        text = self.run_rows(files, start, 9, timedelta(hours=4))
        self.assertEqual(len(self.csv_rows("L3_2025-12-30.csv")), 1)
        self.assertEqual(len(self.csv_rows("L3_2025-12-31.csv")), 6)
        self.assertEqual(len(self.csv_rows("L3_2026-01-01.csv")), 2)
        self.assertIn("new CSV slot 2026-01-01", text)
        # ROOT, 48 h: slot Dec 29 (to Dec 31), slot Dec 31 (shortened to 1 day), slot Jan 1.
        root = self.dir / "root"
        self.assertEqual(entries(root / "L3_2025-12-29.root"), 1)
        self.assertEqual(entries(root / "L3_2025-12-31.root"), 6)
        open_piece = slots.find_pieces(root, "L3")
        self.assertEqual([(p.label, entries(p.path)) for p in open_piece], [("2026-01-01", 2)])
        self.assertEqual(open_piece[0].path.parent.name, "2026-01-01")   # day folder of the piece

    def test_restarts_within_a_slot_and_merge_at_the_next_slot(self) -> None:
        start = denver(2025, 12, 5, 8, 0)
        for run in range(3):   # three runs of 5 rows in the same slot
            begin = start + timedelta(hours=run)
            self.run_rows(self.outputs(begin), begin, 5, timedelta(minutes=1))
        self.assertEqual(len(self.csv_rows("L3_2025-12-05.csv")), 15)
        pieces = slots.find_pieces(self.dir / "root", "L3")
        self.assertEqual(len(pieces), 3)
        self.assertEqual({p.label for p in pieces}, {"2025-12-05"})
        later = denver(2025, 12, 8, 0, 0)
        files = self.outputs(later)   # a run in a later slot merges the ended one
        self.run_rows(files, later, 1, timedelta(seconds=1))
        self.assertEqual(entries(self.dir / "root" / "L3_2025-12-05.root"), 15)
        self.assertEqual([p.label for p in slots.find_pieces(self.dir / "root", "L3")], ["2025-12-07"])

    def test_clock_going_back_keeps_the_current_files(self) -> None:
        start = denver(2025, 12, 10, 12, 0)
        files = self.outputs(start)
        output = io.StringIO()
        with redirect_stdout(output):
            files.write(start, [1.0])
            files.write(start - timedelta(days=3), [2.0])   # clock set back
            files.write(start - timedelta(days=3), [3.0])
            files.close()
        self.assertEqual(output.getvalue().count("clock went back"), 1)
        self.assertEqual(len(self.csv_rows("L3_2025-12-10.csv")), 3)
        self.assertFalse((self.dir / "csv" / "L3_2025-12-07.csv").exists())

    def test_monthly_slots(self) -> None:
        start = denver(2025, 11, 28, 0, 0)
        files = self.outputs(start, csv_hours=0, root_hours=0)
        self.run_rows(files, start, 6, timedelta(days=1))   # Nov 28 .. Dec 3
        self.assertEqual(len(self.csv_rows("L3_2025-11-01.csv")), 3)
        self.assertEqual(len(self.csv_rows("L3_2025-12-01.csv")), 3)
        self.assertEqual(entries(self.dir / "root" / "L3_2025-11-01.root"), 3)

    def test_daylight_saving_day(self) -> None:
        start = denver(2025, 11, 2, 0, 30)   # Nov 2 2025: 01:00-02:00 happens twice
        files = self.outputs(start, csv_hours=24, root_hours=24)
        self.run_rows(files, start, 26, timedelta(hours=1))   # one row per real hour
        # Nov 2 lasts 25 real hours: 25 rows (00:30 .. 23:30, 01:30 twice), then one on Nov 3.
        self.assertEqual(len(self.csv_rows("L3_2025-11-02.csv")), 25)
        self.assertEqual(len(self.csv_rows("L3_2025-11-03.csv")), 1)
        self.assertEqual(entries(self.dir / "root" / "L3_2025-11-02.root"), 25)

    def test_metadata_keeps_every_run(self) -> None:
        start = denver(2025, 12, 5, 8, 0)
        for run in range(2):
            files = self.outputs(start + timedelta(hours=run), metadata={"wavelength_nm": str(300 + run)})
            self.run_rows(files, start + timedelta(hours=run), 1, timedelta(seconds=1))
        text = (self.dir / "csv" / "L3_2025-12-05_metadata.csv").read_text()
        self.assertIn("wavelength_nm,300", text)
        self.assertIn("wavelength_nm,301", text)
        self.assertEqual(text.count("run_started_utc"), 1)

    def test_root_only_metadata_is_named_after_the_merged_file(self) -> None:
        start = denver(2025, 12, 5, 8, 0)
        files = self.outputs(start, metadata={"k": "v"}, outputs=("root",))
        self.run_rows(files, start, 1, timedelta(seconds=1))
        self.assertTrue((self.dir / "root" / "L3_2025-12-05_metadata.csv").exists())

    def test_stale_temporary_is_cleaned_at_start(self) -> None:
        (self.dir / "root").mkdir(parents=True)
        stale = self.dir / "root" / "L3_2025-12-05.root.merging"
        stale.write_bytes(b"x")
        files = self.outputs(denver(2025, 12, 9, 0, 0))
        self.run_rows(files, denver(2025, 12, 9, 0, 0), 1, timedelta(seconds=1))
        self.assertFalse(stale.exists())

    def test_close_stops_a_running_merge(self) -> None:
        start = denver(2025, 12, 5, 8, 0)
        self.run_rows(self.outputs(start), start, 50, timedelta(seconds=1))
        original = slots.merge_closed_slots

        def slow(*args, **kwargs):
            args[4].wait(5)   # the stop event: wait here until close() sets it
            return original(*args, **kwargs)

        slots.merge_closed_slots = slow
        try:
            later = denver(2025, 12, 9, 0, 0)
            with redirect_stdout(io.StringIO()):
                files = reader.Outputs(
                    data_dir=self.dir, basename="L3", channels=self.channels, outputs={"csv", "root"},
                    root_batch_size=4, csv_rotate="1d", root_rotate="2d", influx_sink=None,
                    file_slots=True, now=later, clock=Clock(later),
                )
                began = datetime.now()
                files.close()
                took = (datetime.now() - began).total_seconds()
            files.wait_for_merge(5)
        finally:
            slots.merge_closed_slots = original
        self.assertLess(took, 3)
        self.assertEqual(len(slots.find_pieces(self.dir / "root", "L3")), 2)   # nothing merged, nothing lost
        self.assertEqual(list((self.dir / "root").glob("*.merging")), [])

    def test_legacy_switch(self) -> None:
        with redirect_stdout(io.StringIO()):
            files = reader.Outputs(
                data_dir=self.dir, basename="L3", channels=self.channels, outputs={"csv", "root"},
                root_batch_size=4, csv_rotate="1d", root_rotate="1d", influx_sink=None,
                file_slots=False,
            )
            files.write(datetime.now(timezone.utc), [1.0])
            files.close()
        pattern = r"^L3_\d{8}T\d{6}_\d{6}M[SD]T\.(csv|root)$"
        self.assertRegex(files.csv_sink.path.name, pattern)
        self.assertEqual(files.root_sink.path.parent, self.dir / "root")   # no day folder
        self.assertRegex(files.root_sink.path.name, pattern)

    def test_weekly_root_across_the_month_end_and_36h_csv(self) -> None:
        start = denver(2025, 12, 27, 0, 0)   # a Saturday
        files = self.outputs(start, csv_hours="36h", root_hours="1w")
        self.run_rows(files, start, 10, timedelta(hours=12))   # to Dec 31 12:00
        root = self.dir / "root"
        self.assertEqual(entries(root / "L3_2025-W52.root"), 4)   # Sat 27 and Sun 28 (Mon 22 - Mon 29)
        self.assertEqual([(p.label, entries(p.path)) for p in slots.find_pieces(root, "L3")], [("2026-W01", 6)])
        names = sorted(p.name for p in (self.dir / "csv").glob("*.csv"))
        # 36 h from Dec 1 00:00: ..., Dec 26 12:00, Dec 28 00:00, Dec 29 12:00, Dec 31 00:00 (24 h left)
        self.assertEqual(names, ["L3_2025-12-26T1200.csv", "L3_2025-12-28T0000.csv",
                                 "L3_2025-12-29T1200.csv", "L3_2025-12-31T0000.csv"])

    def test_local_only_csv_keeps_ns_in_root(self) -> None:
        start = denver(2025, 12, 5, 8, 0)
        reader.set_csv_times("local")
        try:
            files = self.outputs(start)
            self.run_rows(files, start, 3, timedelta(seconds=1))
        finally:
            reader.set_csv_times("ns")
        lines = (self.dir / "csv" / "L3_2025-12-05.csv").read_text().splitlines()
        self.assertEqual(lines[:2], ["timestamp_local,S.v", "2025-12-05T08:00:00-07:00,0.0"])
        piece = slots.find_pieces(self.dir / "root", "L3")[0].path
        with uproot.open(piece) as handle:
            times = handle["sensor_data"]["timestamp_ns"].array(library="np")
        self.assertEqual(int(times[0]), reader.timestamp_ns(start))

    def test_bad_rotation_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "root_rotate '1.5h' is not a rotation"):
            self.outputs(denver(2025, 12, 5), root_hours="1.5h")

    def test_command_line_switch(self) -> None:
        parser = reader.build_parser()
        self.assertFalse(parser.parse_args(["--self-test"]).no_file_slots)
        self.assertTrue(parser.parse_args(["--self-test", "--no-file-slots"]).no_file_slots)


if __name__ == "__main__":
    unittest.main()
