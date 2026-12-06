"""Fixed file slots and the safe merge of ROOT pieces.

Slots are fixed on the calendar, so a restart never starts a new file:

* every month starts a new slot at 00:00 on the 1st (local time of the reader's
  `timezone`, else UTC);
* inside the month, slots are `hours` long, counted on the local wall clock
  (daylight-saving changes do not shift them); the last slot of a month ends at
  the end of the month and may be shorter;
* `hours = 0` means one slot per month.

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
    r"^(?P<base>.+)_slot(?P<label>\d{4}-\d{2}-\d{2}(?:T\d{4})?)"
    r"\+(?P<span>\d+(?:\.\d+)?h|month)_(?P<stamp>[0-9]{8}T[0-9]{6}_[0-9]{6}[A-Za-z0-9+-]*)\.root$"
)
MERGE_STEP_ENTRIES = 100_000   # entries copied per chunk while merging (bounded memory)


# ----------------------------------------------------------------------------
# Slot calculation
# ----------------------------------------------------------------------------

@dataclass(frozen=True)
class Slot:
    label: str               # 2026-12-05 (whole-day slots) or 2026-12-05T1200
    span: str                # "96h" or "month": the slot length when it was written
    start_wall: datetime     # naive local wall-clock time
    end_wall: datetime       # exclusive; at most the end of the month
    start_utc: datetime
    end_utc: datetime

    def contains(self, moment: datetime) -> bool:
        return self.start_utc <= moment < self.end_utc


def span_text(hours: float) -> str:
    return "month" if hours <= 0 else f"{hours:g}h"


def _month_bounds(wall: datetime) -> tuple[datetime, datetime]:
    start = datetime(wall.year, wall.month, 1)
    following = (start + timedelta(days=32)).replace(day=1)
    return start, following


def _whole_days(hours: float) -> bool:
    return hours <= 0 or float(hours) % 24 == 0


def _label(start_wall: datetime, hours: float) -> str:
    return start_wall.strftime("%Y-%m-%d") if _whole_days(hours) else start_wall.strftime("%Y-%m-%dT%H%M")


def wall_to_utc(wall: datetime, tz: Any) -> datetime:
    return wall.replace(tzinfo=tz or timezone.utc).astimezone(timezone.utc)


def wall_time(moment: datetime, tz: Any) -> datetime:
    """`moment` as naive wall-clock time in `tz` (UTC when None)."""
    return moment.astimezone(tz or timezone.utc).replace(tzinfo=None)


def slot_for(moment: datetime, hours: float, tz: Any) -> Slot:
    """The slot that `moment` (timezone-aware) belongs to."""
    wall = wall_time(moment, tz)
    month_start, month_end = _month_bounds(wall)
    if hours <= 0:
        start, end = month_start, month_end
    else:
        step = timedelta(hours=float(hours))
        start = month_start + ((wall - month_start) // step) * step
        end = min(start + step, month_end)
    return Slot(_label(start, hours), span_text(hours), start, end,
                wall_to_utc(start, tz), wall_to_utc(end, tz))


def slot_end_wall(label: str, span: str) -> datetime:
    """End (wall clock) of a slot written as `label` + `span`, e.g. from a piece name."""
    start = datetime.strptime(label, "%Y-%m-%dT%H%M" if "T" in label else "%Y-%m-%d")
    _, month_end = _month_bounds(start)
    if span == "month":
        return month_end
    return min(start + timedelta(hours=float(span[:-1])), month_end)


def fits_evenly(hours: float) -> bool:
    """True for lengths whose boundaries fall at the same clock times every day."""
    if hours <= 0 or float(hours) % 24 == 0:
        return True
    return 24 % float(hours) == 0 if float(hours) < 24 else False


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
                 open_pieces: Iterable[Path] = ()) -> dict[tuple[str, str], list[Piece]]:
    """Pieces of slots that have ended, grouped by (label, span); open pieces are never included."""
    excluded = {Path(p).resolve() for p in open_pieces}
    groups: dict[tuple[str, str], list[Piece]] = {}
    for piece in find_pieces(root_dir, basename):
        if piece.path.resolve() in excluded:
            continue
        if now_wall >= slot_end_wall(piece.label, piece.span):
            groups.setdefault((piece.label, piece.span), []).append(piece)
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
    for (label, span), pieces in sorted(closed_slots(root_dir, basename, now_wall, open_pieces).items()):
        if stop is not None and stop.is_set():
            break
        result = merge_slot(root_dir, basename, label, span, pieces, stop, log)
        for path in result.files:
            log(f"[FILES] merged {result.merged_pieces} ROOT piece(s) of slot {label} into {path} "
                f"({result.entries} entries)")
        for path, why in result.kept:
            log(f"[FILES] kept {path} ({why}); it stays in its day folder")
        for warning in result.warnings:
            log(f"[FILES] slot {label}: {warning}")
        results.append(result)
    return results
