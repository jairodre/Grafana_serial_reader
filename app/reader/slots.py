"""Fixed file slots and the safe merge of ROOT pieces.

Slots are fixed on the calendar, so a restart never starts a new file:

* hours and days (`12h`, `36h`, `4d`): every month starts a new slot at 00:00 on
  the 1st (local time of the reader's `timezone`, else UTC), then one every
  period; the last slot of a month ends on the next 1st and may be shorter;
* weeks (`1w`, `2w`): from Monday 00:00, running across month ends;
* `month`: the calendar month;
* all counted on the local wall clock, so daylight-saving changes do not shift them.

CSV files are named after their slot and appended to across restarts. ROOT files
cannot be appended to safely, so every run writes its own *piece* into
data/root/<YYYY-MM-DD>/ (local date of the piece start), and the piece name
records its slot. When a slot has ended, its pieces are merged into
data/root/<basename>_<slot>.root: written under a temporary name, read back and
checked, renamed, and only then are the pieces deleted. Any failure, stop, or
power cut leaves the pieces untouched, and the merge is tried again later.
"""
from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

DAY_FOLDER_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PIECE_RE = re.compile(
    r"^(?P<base>.+)_slot(?P<label>\d{4}-\d{2}-\d{2}(?:T\d{4})?|\d{4}-W\d{2})"
    r"\+(?P<span>\d+(?:\.\d+)?h|\d+[dw]|month)_(?P<stamp>[0-9]{8}T[0-9]{6}_[0-9]{6}[A-Za-z0-9+-]*)\.root$"
)
MERGE_STEP_ENTRIES = 100_000   # entries copied per chunk while merging (bounded memory)


# ----------------------------------------------------------------------------
# Rotation periods and slot calculation
# ----------------------------------------------------------------------------

PERIOD_HELP = ("a whole number with a unit: 12h, 36h, 1d, 4d, 1w, 2w, or month "
               "(old style: hours as a number, 0 = month)")
PERIOD_RE = re.compile(r"^\s*(?P<count>\d+)\s*(?P<unit>h|d|w)\s*$", re.IGNORECASE)
WEEK_EPOCH = datetime(2001, 1, 1)   # a Monday: multi-week slots are counted from here
DEFAULT_PERIOD = "1d"


@dataclass(frozen=True)
class Period:
    """A rotation length: `count` hours, days, or weeks, or one calendar month."""
    unit: str      # "h", "d", "w", or "month"
    count: int = 1

    @property
    def text(self) -> str:
        return "month" if self.unit == "month" else f"{self.count}{self.unit}"

    @property
    def hours(self) -> int:
        """Length in hours; 0 for month. Used by `file_slots: false` (elapsed-time rotation)."""
        return {"h": 1, "d": 24, "w": 168}.get(self.unit, 0) * self.count

    @property
    def key(self) -> tuple[str, int]:
        """Equal for periods that give the same slots (24h and 1d, 96h and 4d)."""
        if self.unit in {"h", "d"}:
            return ("hours", self.hours)
        return (self.unit, self.count)

    def __str__(self) -> str:
        return self.text


def parse_period(value: Any, setting: str = "rotation") -> Period:
    """`12h`, `36h`, `2d`, `1w`, `month`; old style numbers are hours (0 = month)."""
    if isinstance(value, Period):
        return value
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{setting} {value!r} is not a rotation; use {PERIOD_HELP}")
    if isinstance(value, (int, float)):
        if value < 0 or not float(value).is_integer():
            raise ValueError(f"{setting} {value:g} is not a rotation; use whole hours or {PERIOD_HELP}")
        return Period("month") if value == 0 else Period("h", int(value))
    text = str(value).strip().lower()
    if text in {"month", "1month", "monthly", "0"}:
        return Period("month")
    if text.isdigit():
        return parse_period(int(text), setting)
    match = PERIOD_RE.match(text)
    if not match or int(match["count"]) < 1:
        raise ValueError(f"{setting} '{value}' is not a rotation; use {PERIOD_HELP}")
    return Period(match["unit"].lower(), int(match["count"]))


def rotation_setting(defaults: dict[str, Any], reader: dict[str, Any], kind: str) -> Period:
    """The CSV or ROOT rotation of a reader: `<kind>_rotate`, or the older
    `<kind>_rotate_hours` / `rotate_hours`; the reader's own setting wins over `defaults:`."""
    for where, layer in (("reader", reader), ("defaults", defaults)):
        new, old = layer.get(f"{kind}_rotate"), layer.get(f"{kind}_rotate_hours")
        if new is not None and old is not None:
            raise ValueError(f"{kind}_rotate and {kind}_rotate_hours are both set ({where}); keep {kind}_rotate")
        if new is not None:
            return parse_period(new, f"{kind}_rotate")
        if old is not None:
            return parse_period(old, f"{kind}_rotate_hours")
        if layer.get("rotate_hours") is not None:
            return parse_period(layer["rotate_hours"], "rotate_hours")
    return parse_period(DEFAULT_PERIOD)


@dataclass(frozen=True)
class Slot:
    label: str               # 2026-12-05, 2026-12-05T1200, or 2026-W49 (weeks)
    span: str                # the period when it was written: "36h", "4d", "1w", "month"
    start_wall: datetime     # naive local wall-clock time
    end_wall: datetime       # exclusive
    start_utc: datetime
    end_utc: datetime

    def contains(self, moment: datetime) -> bool:
        return self.start_utc <= moment < self.end_utc


def span_text(period: Any) -> str:
    return parse_period(period).text


def _month_bounds(wall: datetime) -> tuple[datetime, datetime]:
    start = datetime(wall.year, wall.month, 1)
    following = (start + timedelta(days=32)).replace(day=1)
    return start, following


def _label(start_wall: datetime, period: Period) -> str:
    if period.unit == "w":
        year, week, _ = start_wall.isocalendar()
        return f"{year}-W{week:02d}"
    if period.unit == "h" and period.count % 24 != 0:
        return start_wall.strftime("%Y-%m-%dT%H%M")
    return start_wall.strftime("%Y-%m-%d")


def _label_start(label: str) -> datetime:
    if "-W" in label:
        return datetime.strptime(label + "-1", "%G-W%V-%u")
    return datetime.strptime(label, "%Y-%m-%dT%H%M" if "T" in label else "%Y-%m-%d")


def wall_to_utc(wall: datetime, tz: Any) -> datetime:
    return wall.replace(tzinfo=tz or timezone.utc).astimezone(timezone.utc)


def wall_time(moment: datetime, tz: Any) -> datetime:
    """`moment` as naive wall-clock time in `tz` (UTC when None)."""
    return moment.astimezone(tz or timezone.utc).replace(tzinfo=None)


def _slot_end(start_wall: datetime, period: Period) -> datetime:
    _, month_end = _month_bounds(start_wall)
    if period.unit == "month":
        return month_end
    if period.unit == "w":
        return start_wall + timedelta(weeks=period.count)   # weeks run across month ends
    return min(start_wall + timedelta(hours=period.hours), month_end)


def _slot_start(wall: datetime, period: Period) -> datetime:
    month_start, _ = _month_bounds(wall)
    if period.unit == "month":
        return month_start
    if period.unit == "w":
        step = timedelta(weeks=period.count)
        return WEEK_EPOCH + ((wall - WEEK_EPOCH) // step) * step
    step = timedelta(hours=period.hours)
    return month_start + ((wall - month_start) // step) * step


def slot_for(moment: datetime, period: Any, tz: Any) -> Slot:
    """The slot that `moment` (timezone-aware) belongs to.

    Hours and days: counted from 00:00 on the 1st; the last slot of a month ends on
    the next 1st. Weeks: from Monday 00:00, across month ends. Month: the calendar month.
    All on the local wall clock, so daylight-saving changes do not shift the slots."""
    period = parse_period(period)
    start = _slot_start(wall_time(moment, tz), period)
    end = _slot_end(start, period)
    return Slot(_label(start, period), period.text, start, end,
                wall_to_utc(start, tz), wall_to_utc(end, tz))


def slot_end_wall(label: str, span: str) -> datetime:
    """End (wall clock) of a slot written as `label` + `span`, e.g. from a piece name."""
    return _slot_end(_label_start(label), parse_period(span))


def preview(period: Any, now: datetime, tz: Any) -> str:
    """One line with the slots around now, so people can see where the cuts fall."""
    period = parse_period(period)

    def short(wall: datetime) -> str:
        return f"{wall:%a %b} {wall.day} {wall:%H:%M}"

    if period.unit == "month":
        slot = slot_for(now, period, tz)
        return f"one per month: {short(slot.start_wall)} to {short(slot.end_wall)}"
    if period.unit == "w":
        slot = slot_for(now, period, tz)
        starts = [slot.start_wall + timedelta(weeks=period.count * k) for k in range(3)]
        return "from Monday 00:00: " + ", ".join(short(w) for w in starts) + ", ..."
    month_start, month_end = _month_bounds(wall_time(now, tz))
    starts = []
    wall = month_start
    while wall < month_end:
        starts.append(wall)
        wall = _slot_end(wall, period)
    shown = [short(w) for w in starts[:3]] + (["..."] if len(starts) > 4 else []) + \
            ([short(starts[-1])] if len(starts) > 3 else [])
    last = month_end - starts[-1]
    note = "" if last == timedelta(hours=period.hours) else \
        f", last one shorter ({last.days * 24 + last.seconds // 3600}h, ends {short(month_end)})"
    return f"{len(starts)} per month from the 1st 00:00: " + ", ".join(shown) + note


def fits_evenly(period: Any) -> bool:
    """Slot times that are the same every day (whole days, or hours dividing a day)."""
    period = parse_period(period)
    return period.unit != "h" or period.count % 24 == 0 or 24 % period.count == 0


# ----------------------------------------------------------------------------
# ROOT pieces
# ----------------------------------------------------------------------------

@dataclass(frozen=True)
class Piece:
    path: Path
    base: str
    label: str
    span: str
    stamp: str


def piece_path(root_dir: Path, basename: str, slot: Slot, stamp: str, day: str) -> Path:
    """data/root/<day>/<basename>_slot<label>+<span>_<stamp>.root"""
    return root_dir / day / f"{basename}_slot{slot.label}+{slot.span}_{stamp}.root"


def parse_piece(path: Path) -> Piece | None:
    match = PIECE_RE.match(path.name)
    if not match:
        return None
    return Piece(path, match["base"], match["label"], match["span"], match["stamp"])


def find_pieces(root_dir: Path, basename: str) -> list[Piece]:
    pieces: list[Piece] = []
    if not root_dir.is_dir():
        return pieces
    for day in sorted(root_dir.iterdir()):
        if not (day.is_dir() and DAY_FOLDER_RE.match(day.name)):
            continue
        for path in day.glob(f"{basename}_slot*.root"):
            piece = parse_piece(path)
            if piece is not None and piece.base == basename:
                pieces.append(piece)
    return sorted(pieces, key=lambda p: (p.label, p.stamp))


def closed_slots(root_dir: Path, basename: str, now_wall: datetime,
                 open_pieces: Iterable[Path] = ()) -> dict[tuple[str, datetime], list[Piece]]:
    """Pieces of slots that have ended, grouped by (label, end); open pieces are never included.

    Grouping by the end (not the period text) puts `96h` and `4d` pieces of one slot together."""
    excluded = {Path(p).resolve() for p in open_pieces}
    groups: dict[tuple[str, datetime], list[Piece]] = {}
    for piece in find_pieces(root_dir, basename):
        if piece.path.resolve() in excluded:
            continue
        try:
            end = slot_end_wall(piece.label, piece.span)
        except ValueError:
            continue   # a name this version cannot read: left alone
        if now_wall >= end:
            groups.setdefault((piece.label, end), []).append(piece)
    return groups


def remove_stale_temporaries(root_dir: Path, basename: str) -> list[Path]:
    """Temporary files of a merge that was interrupted (stop, crash, power cut)."""
    removed = []
    pattern = re.compile(re.escape(basename) + r"_\d{4}-\d{2}-\d{2}(?:T\d{4})?(?:_\d+)?\.root\.merging$")
    if not root_dir.is_dir():
        return removed
    for path in root_dir.iterdir():
        if not pattern.match(path.name):
            continue
        try:
            path.unlink()
            removed.append(path)
        except OSError:
            pass
    return removed


# ----------------------------------------------------------------------------
# Merge
# ----------------------------------------------------------------------------

class MergeAborted(Exception):
    pass


@dataclass
class MergeResult:
    label: str
    files: list[Path] = field(default_factory=list)       # merged files written
    entries: int = 0
    merged_pieces: int = 0
    kept: list[tuple[Path, str]] = field(default_factory=list)   # pieces left in place, and why
    warnings: list[str] = field(default_factory=list)


def _read_piece(path: Path) -> tuple[tuple[tuple[str, str], ...], int, Any]:
    """(branch signature, entries, metadata) of a readable piece; raises if unreadable."""
    import uproot

    with uproot.open(path) as handle:
        tree = handle["sensor_data"]
        signature = tuple((name, tree[name].typename) for name in tree.keys())
        entries = int(tree.num_entries)
        try:
            metadata = json.loads(str(handle["metadata"]))
        except Exception:
            metadata = None
    if not signature or signature[0][0] != "timestamp_ns":
        raise ValueError("no sensor_data tree with timestamp_ns")
    return signature, entries, metadata


def merged_files(root_dir: Path, basename: str, label: str) -> list[Path]:
    pattern = re.compile(re.escape(basename) + "_" + re.escape(label) + r"(?:_\d+)?\.root$")
    if not root_dir.is_dir():
        return []
    return sorted(path for path in root_dir.iterdir() if pattern.match(path.name))


def already_merged(root_dir: Path, basename: str, label: str) -> dict[str, Path]:
    """Piece names listed inside readable merged files of this slot (name -> merged file).

    A stop or power cut right after a merged file was renamed into place, but before
    its pieces were deleted, leaves those pieces behind; they must not be merged twice."""
    import uproot

    found: dict[str, Path] = {}
    for path in merged_files(root_dir, basename, label):
        try:
            with uproot.open(path) as handle:
                info = json.loads(str(handle["metadata"]))
                entries = int(handle["sensor_data"].num_entries)
            merged = info.get("merged") or {}
            if int(merged.get("entries", -1)) != entries:
                continue
            for name in merged.get("pieces", []):
                found[str(name)] = path
        except Exception:
            continue
    return found


def _free_target(root_dir: Path, basename: str, label: str, index: int) -> Path:
    number = index
    while True:
        name = f"{basename}_{label}.root" if number == 1 else f"{basename}_{label}_{number}.root"
        target = root_dir / name
        if not target.exists():
            return target
        number += 1


def merge_slot(
    root_dir: Path,
    basename: str,
    label: str,
    span: str,
    pieces: list[Piece],
    stop: threading.Event | None = None,
    log: Callable[[str], None] = print,
) -> MergeResult:
    """Merge the pieces of one ended slot into data/root/<basename>_<label>.root.

    Pieces with different branches go into <basename>_<label>_2.root, and so on.
    Unreadable pieces are kept and reported, never deleted. The pieces of a group
    are deleted only after its merged file was written, read back, and renamed.
    """
    import numpy as np
    import uproot

    stop = stop or threading.Event()
    result = MergeResult(label)
    done = already_merged(root_dir, basename, label)
    remaining = []
    for piece in pieces:
        if piece.path.name in done:
            piece.path.unlink(missing_ok=True)
            result.warnings.append(f"{piece.path.name} was already in {done[piece.path.name].name}; "
                                   "removed the leftover piece")
        else:
            remaining.append(piece)
    pieces_to_merge = remaining
    readable: list[tuple[Piece, tuple[tuple[str, str], ...], int, Any]] = []
    for piece in sorted(pieces_to_merge, key=lambda p: p.stamp):
        try:
            signature, entries, metadata = _read_piece(piece.path)
        except Exception as error:
            result.kept.append((piece.path, f"unreadable: {error}"))
            continue
        readable.append((piece, signature, entries, metadata))

    groups: dict[tuple[tuple[str, str], ...], list[tuple[Piece, int, Any]]] = {}
    for piece, signature, entries, metadata in readable:
        groups.setdefault(signature, []).append((piece, entries, metadata))

    for index, (signature, members) in enumerate(groups.items(), 1):
        total = sum(entries for _, entries, _ in members)
        if total == 0:
            for piece, _, _ in members:   # runs that wrote no rows: nothing to keep
                piece.path.unlink(missing_ok=True)
            result.merged_pieces += len(members)
            continue
        target = _free_target(root_dir, basename, label, index)
        temporary = target.with_name(target.name + ".merging")
        try:
            dtypes = None
            with uproot.recreate(temporary) as out:
                for piece, entries, _ in members:
                    if entries == 0:
                        continue
                    with uproot.open(piece.path) as handle:
                        tree = handle["sensor_data"]
                        for chunk in tree.iterate(library="np", step_size=MERGE_STEP_ENTRIES):
                            if stop.is_set():
                                raise MergeAborted()
                            if len(chunk["timestamp_ns"]) == 0:
                                continue
                            if dtypes is None:
                                dtypes = {name: array.dtype for name, array in chunk.items()}
                                out.mktree("sensor_data", dtypes)
                            out["sensor_data"].extend({name: np.asarray(chunk[name]) for name in dtypes})
                out["metadata"] = json.dumps({
                    "schema_version": 1,
                    "tree": "sensor_data",
                    "merged": {"slot": label, "span": span, "entries": total,
                               "pieces": [piece.path.name for piece, _, _ in members]},
                    "runs": [metadata for _, _, metadata in members],
                }, indent=2)
            # Read the merged file back before anything is deleted.
            check_signature, check_entries, _ = _read_piece(temporary)
            if check_entries != total or [n for n, _ in check_signature] != [n for n, _ in signature]:
                raise ValueError(f"check failed: {check_entries} entries in the merged file, expected {total}")
            last = None
            with uproot.open(temporary) as handle:
                for chunk in handle["sensor_data"].iterate(["timestamp_ns"], library="np",
                                                            step_size=MERGE_STEP_ENTRIES):
                    times = chunk["timestamp_ns"]
                    if (len(times) and last is not None and times[0] < last) or np.any(np.diff(times) < 0):
                        result.warnings.append("timestamps go backwards in places (clock corrected?)")
                        break
                    if len(times):
                        last = times[-1]
            os.replace(temporary, target)
        except MergeAborted:
            temporary.unlink(missing_ok=True)
            raise
        except Exception as error:
            temporary.unlink(missing_ok=True)
            for piece, _, _ in members:
                result.kept.append((piece.path, f"merge failed: {error}"))
            continue
        for piece, _, _ in members:
            piece.path.unlink(missing_ok=True)
        result.files.append(target)
        result.entries += total
        result.merged_pieces += len(members)

    for day in {piece.path.parent for piece in pieces}:
        try:
            day.rmdir()   # only succeeds when the day folder is empty
        except OSError:
            pass
    return result


def merge_closed_slots(
    root_dir: Path,
    basename: str,
    now_wall: datetime,
    open_pieces: Iterable[Path] = (),
    stop: threading.Event | None = None,
    log: Callable[[str], None] = print,
) -> list[MergeResult]:
    results = []
    for (label, _), pieces in sorted(closed_slots(root_dir, basename, now_wall, open_pieces).items()):
        if stop is not None and stop.is_set():
            break
        result = merge_slot(root_dir, basename, label, pieces[0].span, pieces, stop, log)
        for path in result.files:
            log(f"[FILES] merged {result.merged_pieces} ROOT piece(s) of slot {label} into {path} "
                f"({result.entries} entries)")
        for path, why in result.kept:
            log(f"[FILES] kept {path} ({why}); it stays in its day folder")
        for warning in result.warnings:
            log(f"[FILES] slot {label}: {warning}")
        results.append(result)
    return results
