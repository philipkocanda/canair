"""Converting a captures directory to the UTC clock: decide, place, check, write.

:func:`plan_conversion` reads the directory to decide every session
(:mod:`canair.captures.utc_assess`), then builds the new content of each file that changes and
checks it. Nothing is written until :func:`apply_conversion`, so a dry run is the same call
without the write. What it never does:

* **Split a session.** A session that crosses UTC midnight stays whole, in the file of the UTC
  date of its ``start``.
* **Store the zone.** The zone decides which instants the offsets stand for and appears only in
  the report.
* **Convert what it cannot decide.** A session that stays legacy keeps its file and its fields.

A converted session whose UTC date differs from its file's moves to the file of its UTC date,
among that file's sessions in time order. A legacy untimed session (a scan, an identity read)
has no clock, and a file's untimed sessions are placed after the session recorded before them
(``captures/dates.py::session_anchors``), so one that follows a session that moves goes with it
and takes the new file's date. One with no timed session before it stays.

The checks run on the planned content, before a write: the sessions and rows of all files
together are unchanged, each converted session passes
:func:`~canair.captures.utc_session.check_session` (every instant recomputed from the legacy
fields), each file's date matches its sessions, and each file's text expands to the rows it was
built from.

Belongs: converting a whole store. Not here: one session (``utc_assess``, ``utc_session``), the
file format (``io``) and the command (``cli/commands/captures/convert_to_utc``).
Imports: ``captures.io`` and the two session modules.
"""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any

from canair.captures import io as capture_io
from canair.captures.utc_assess import Assessment, assess_session, resolve_by_order, session_place
from canair.captures.utc_session import check_session, convert_session

__all__ = [
    "Conversion",
    "ConversionStale",
    "Outcome",
    "apply_conversion",
    "plan_conversion",
]

Block = tuple[int | None, list[Mapping[str, Any]]]


class ConversionStale(Exception):
    """A capture file changed between planning a conversion and writing it."""


@dataclass(frozen=True, slots=True)
class Outcome:
    """What the conversion does with one session.

    ``kind``: ``converted``, ``legacy`` (stays, for ``reason``), ``untimed`` (no clock to
    convert), ``followed`` (untimed, and moves with the timed session before it) or ``utc``
    (already on the UTC clock). ``moves_to`` is the date of the file it lands in when that is
    not the file it came from.
    """

    file: str
    index: int
    label: str
    kind: str
    rows: int
    reason: str = ""
    moves_to: str = ""
    coarse_rows: int = 0


@dataclass
class Conversion:
    """The planned result of converting one captures directory."""

    outcomes: list[Outcome] = field(default_factory=list)
    texts: dict[Path, str] = field(default_factory=dict)
    removed: list[Path] = field(default_factory=list)
    created: list[Path] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    stamps: dict[Path, tuple[int, int]] = field(default_factory=dict)
    sessions_before: int = 0
    sessions_after: int = 0
    rows_before: int = 0
    rows_after: int = 0
    bytes_before: int = 0
    bytes_after: int = 0

    def count(self, kind: str) -> int:
        return sum(1 for o in self.outcomes if o.kind == kind)

    @property
    def moved(self) -> list[Outcome]:
        return [o for o in self.outcomes if o.moves_to]

    @property
    def writes(self) -> bool:
        """Whether applying the conversion changes any file."""
        return bool(self.texts or self.removed)


@dataclass(frozen=True, slots=True)
class _Plan:
    """Where one stored session ends up, and how."""

    index: int
    assessment: Assessment
    dest: str
    follows: bool = False

    @property
    def converts(self) -> bool:
        return self.assessment.kind == "convert" and self.assessment.passes is not None


def _utc_day(epoch_ms: int) -> str:
    return datetime.fromtimestamp(epoch_ms // 1000, UTC).date().isoformat()


def _stamp(path: Path) -> tuple[int, int]:
    info = path.stat()
    return info.st_size, info.st_mtime_ns


def _plan_file(path: Path, zone: tzinfo) -> tuple[list[_Plan], list[Mapping[str, Any]]]:
    """Decide every session of one file: where it goes and whether it converts."""
    sessions = [s for _i, s in capture_io.load_sessions(path)]
    assessments = resolve_by_order([assess_session(s, zone) for s in sessions])
    plans: list[_Plan] = []
    moved_to: str | None = None
    for index, assessment in enumerate(assessments):
        if assessment.kind == "convert" and assessment.span:
            dest = _utc_day(assessment.span[0])
            moved_to = dest if dest != path.stem else None
            plans.append(_Plan(index, assessment, dest))
        elif assessment.kind == "untimed" and moved_to is not None:
            plans.append(_Plan(index, assessment, moved_to, follows=True))
        else:
            if assessment.kind != "untimed":
                moved_to = None
            plans.append(_Plan(index, assessment, path.stem))
    return plans, sessions


def _outcome(path: Path, session: Mapping[str, Any], plan: _Plan) -> Outcome:
    a = plan.assessment
    kind = "followed" if plan.follows else {"convert": "converted", "order": "legacy"}.get(a.kind)
    return Outcome(
        path.name,
        plan.index,
        str(session.get("label") or ""),
        kind or a.kind,
        a.rows or len(session.get("captures") or []),
        a.reason,
        plan.dest if plan.dest != path.stem else "",
        a.coarse_rows,
    )


class _Loader:
    """Capture files by path, keeping the few most recently read."""

    def __init__(self, keep: int = 3):
        self._keep = keep
        self._docs: OrderedDict[Path, Mapping[str, Any]] = OrderedDict()

    def __call__(self, path: Path) -> Mapping[str, Any]:
        if path in self._docs:
            self._docs.move_to_end(path)
        else:
            self._docs[path] = capture_io.load_capture_file(path)
            while len(self._docs) > self._keep:
                self._docs.popitem(last=False)
        return self._docs[path]


def _blocks(sessions: Sequence[Mapping[str, Any]], zone: tzinfo) -> list[Block]:
    """A file's sessions as ``(time, [session, ...])`` blocks.

    A legacy untimed session joins the block of the session before it, because that is where
    ``session_anchors`` places it.
    """
    blocks: list[Block] = []
    for session in sessions:
        place = session_place(session, zone)
        if place is None and blocks:
            blocks[-1][1].append(session)
        else:
            blocks.append((place, [session]))
    return blocks


def _insert(existing: list[Block], incoming: list[Block]) -> None:
    """Put each incoming block after the last block that starts no later than it does."""
    for block in sorted(incoming, key=lambda b: b[0] if b[0] is not None else -1):
        at = 0
        for position, (place, _sessions) in enumerate(existing):
            if place is None or block[0] is None or place <= block[0]:
                at = position + 1
        existing.insert(at, block)


def _same_rows(a: Any, b: Any) -> bool:
    """Whether two capture documents are the same, field order and number spelling included."""
    return json.dumps(a, ensure_ascii=False) == json.dumps(b, ensure_ascii=False)


def _carry(
    source: Path,
    plans: Sequence[_Plan],
    sessions: Sequence[Mapping[str, Any]],
    name: str,
    zone: tzinfo,
    conv: Conversion,
) -> list[Mapping[str, Any]]:
    """The sessions of ``source`` that belong in the file dated ``name``, converted."""
    out: list[Mapping[str, Any]] = []
    for plan, session in zip(plans, sessions, strict=True):
        if plan.dest != name:
            continue
        passes = plan.assessment.passes
        if plan.converts and passes is not None:
            new = convert_session(session, passes, zone)
            conv.problems += [
                f"{source.name}[{plan.index}]: {p}"
                for p in check_session(session, new, passes, zone)
            ]
            out.append(new)
        elif plan.follows:
            out.append({**session, "date": name})
        else:
            out.append(session)
    return out


def _check_file(name: str, doc: Mapping[str, Any], text: str, conv: Conversion) -> None:
    """The checks on one planned file: its sessions' dates, and its text against its rows."""
    for index, session in enumerate(doc["sessions"]):
        if session.get("date") != name:
            conv.problems.append(f"{name}.json[{index}]: dated {session.get('date')!r}")
    if not _same_rows(doc, capture_io.parse_capture_text(text)):
        conv.problems.append(f"{name}.json: the folded file does not expand to the same rows")


def plan_conversion(captures_dir: Path, zone: tzinfo) -> Conversion:
    """Plan the conversion of every legacy timed session in ``captures_dir`` from ``zone``.

    Reads the files and writes nothing. ``Conversion.problems`` lists every check that failed;
    :func:`apply_conversion` refuses a conversion that has any.
    """
    conv = Conversion()
    files = capture_io.iter_capture_files(captures_dir)
    plans: dict[Path, list[_Plan]] = {}
    counts: dict[Path, tuple[int, int]] = {}
    for path in files:
        conv.stamps[path] = _stamp(path)
        file_plans, sessions = _plan_file(path, zone)
        plans[path] = file_plans
        counts[path] = (len(sessions), sum(len(s.get("captures") or []) for s in sessions))
        conv.outcomes += [_outcome(path, s, p) for s, p in zip(sessions, file_plans, strict=True)]
    conv.sessions_before = sum(n for n, _ in counts.values())
    conv.rows_before = sum(r for _, r in counts.values())
    conv.bytes_before = sum(size for size, _ in conv.stamps.values())

    touched = {
        name
        for path, file_plans in plans.items()
        for plan in file_plans
        if plan.converts or plan.follows
        for name in (path.stem, plan.dest)
    }
    load = _Loader()
    sessions_after = rows_after = 0
    for name in sorted(touched):
        path = captures_dir / f"{name}{capture_io.CAPTURE_SUFFIX}"
        base: Mapping[str, Any] = {"sessions": []}
        staying: list[Mapping[str, Any]] = []
        if path in plans:
            base = load(path)
            staying = _carry(path, plans[path], base["sessions"], name, zone, conv)
        incoming: list[Mapping[str, Any]] = []
        for source in files:
            if source != path and any(p.dest == name for p in plans[source]):
                sessions = load(source)["sessions"]
                incoming += _carry(source, plans[source], sessions, name, zone, conv)
        blocks = _blocks(staying, zone)
        _insert(blocks, _blocks(incoming, zone))
        placed = [s for _place, group in blocks for s in group]
        if not placed:
            conv.removed.append(path)
            continue
        doc = {**base, "sessions": placed}
        text = capture_io.capture_text(doc)
        _check_file(name, doc, text, conv)
        conv.texts[path] = text
        if path not in plans:
            conv.created.append(path)
        sessions_after += len(placed)
        rows_after += sum(len(s.get("captures") or []) for s in placed)

    for path, (n, r) in counts.items():
        if path.stem not in touched:
            sessions_after += n
            rows_after += r
    conv.sessions_after, conv.rows_after = sessions_after, rows_after
    if (conv.sessions_before, conv.rows_before) != (sessions_after, rows_after):
        conv.problems.append(
            f"{conv.sessions_before} sessions and {conv.rows_before} rows became "
            f"{sessions_after} sessions and {rows_after} rows"
        )
    replaced = sum(conv.stamps[p][0] for p in (*conv.texts, *conv.removed) if p in conv.stamps)
    conv.bytes_after = (
        conv.bytes_before - replaced + sum(len(t.encode()) for t in conv.texts.values())
    )
    return conv


def apply_conversion(captures_dir: Path, conv: Conversion) -> list[Path]:
    """Write a planned conversion; the files written, in order.

    Raises :class:`ConversionStale` when a capture file changed since it was planned, and
    ``ValueError`` when the plan has problems.
    """
    if conv.problems:
        raise ValueError("the conversion failed its own checks: " + "; ".join(conv.problems[:3]))
    written: list[Path] = []
    with capture_io.write_lock(captures_dir):
        now = {p: _stamp(p) for p in capture_io.iter_capture_files(captures_dir)}
        if now != conv.stamps:
            raise ConversionStale("capture files changed since the conversion was planned")
        for path, text in sorted(conv.texts.items()):
            capture_io.write_capture_text(path, text)
            written.append(path)
        for path in conv.removed:
            capture_io.remove_capture_file(path)
    return written
