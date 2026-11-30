"""Deciding which UTC instant each stored time of a legacy session is.

A legacy session stores a local ``date`` and local times of day with no zone. Given the zone the
recording was made in, each time is one UTC instant, except in the hour that a daylight saving
change repeats: there the stored time is two instants, and only the stored order of the rows
says which. :func:`assess_session` decides that for one session, and :func:`resolve_by_order`
settles what a session's own order cannot, from the sessions recorded around it.

How a repeated hour is resolved, from the design (``plans/2026-11-30-utc-capture-clock.md``):

* A backward step in the stored rows is the clock change only when the day is the zone's change
  day, the step is larger than the jitter of an interleaved recording (:data:`JITTER_MS`), and
  both rows lie in the repeated hour. Rows before it are the first pass, rows after it the second.
* A backward step that is not that one means the rows are stored grouped by PID, not in time
  order. Such a session that touches the repeated hour stays legacy: order cannot decide.
* A session that touches the repeated hour with no backward step is one pass. The sessions
  recorded before and after it in the same file bound it, and it converts only when they leave
  one pass possible. With no such neighbour it stays legacy.
* A span, link event or actuation in the repeated hour of a session with a clock change has no
  order of its own to tell the passes apart, so that session stays legacy too.

A time in an hour the clock skipped, a time that is not a time of day and a time finer than a
millisecond also leave a session legacy: converting them would invent or lose information. No
zone is stored: the zone only decides which instants the offsets stand for.

Belongs: the decision, per session and per file. Not here: writing a converted session
(``utc_session``) and files and placement (``utc_store``).
Imports: ``captures.clock`` only.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, tzinfo
from itertools import pairwise
from typing import Any, Literal

from canair.captures.clock import (
    DayShape,
    day_shape,
    parse_day,
    parse_offset_ms,
    parse_start,
    utc_offset_s,
)

__all__ = [
    "JITTER_MS",
    "MS_PER_MINUTE",
    "Assessment",
    "Local",
    "Passes",
    "Times",
    "assess_session",
    "bounds",
    "items",
    "read_times",
    "resolve_by_order",
    "session_place",
]

# Rows of a recording that interleaves several PIDs arrive up to about a minute out of order.
JITTER_MS = 300_000

MS_PER_MINUTE = 60_000
UNIX_ORDINAL = date(1970, 1, 1).toordinal()
DAY_MS = 86_400_000

Kind = Literal["utc", "untimed", "convert", "order", "legacy"]


@dataclass(frozen=True, slots=True)
class Passes:
    """Which pass of a repeated hour each time that falls in it reads as.

    ``change_at`` is the index of the first capture of the second pass, or None when the session
    holds no clock change: then every time in the repeated hour is on pass ``single``.
    """

    change_at: int | None = None
    single: int = 0

    def fold(self, index: int | None) -> int:
        """The pass (0 first, 1 second) of the capture at ``index`` (None: not a capture)."""
        if self.change_at is None or index is None:
            return self.single
        return 1 if index >= self.change_at else 0


@dataclass(frozen=True, slots=True)
class Assessment:
    """What one session is, and when it converts.

    ``kind``: ``utc`` (already on the UTC clock), ``untimed`` (no timed capture), ``convert``
    (its instants are known), ``order`` (known once its neighbours say which pass of a repeated
    hour it is on) or ``legacy`` (stays legacy, for ``reason``). ``span`` is the earliest and
    latest instant of a ``convert`` session in epoch milliseconds, and ``spans`` those of an
    ``order`` session on each pass.
    """

    kind: Kind
    reason: str = ""
    passes: Passes | None = None
    span: tuple[int, int] | None = None
    spans: tuple[tuple[int, int], tuple[int, int]] | None = None
    rows: int = 0
    coarse_rows: int = 0


class Unreadable(Exception):
    """A stored time that cannot be converted exactly."""


@dataclass(frozen=True, slots=True)
class Times:
    """The stored times of one session in milliseconds since local midnight."""

    rows: list[int | None]
    spans: list[int]
    events: list[tuple[int, int | None]]
    acts: list[int]
    coarse: int


def _ms(raw: Any, what: str) -> int:
    ms = parse_offset_ms(raw)
    if ms is None:
        raise Unreadable(f"a {what} has a time that is not a time of day: {raw!r}")
    if ms != int(ms):
        raise Unreadable(f"a {what} has a time finer than a millisecond: {raw!r}")
    return int(ms)


def items(session: Mapping[str, Any], *path: str) -> list[Mapping[str, Any]]:
    node: Any = session
    for key in path:
        node = node.get(key) if isinstance(node, Mapping) else None
    return [i for i in node if isinstance(i, Mapping)] if isinstance(node, list) else []


def read_times(session: Mapping[str, Any]) -> Times:
    rows: list[int | None] = []
    coarse = 0
    for cap in session.get("captures") or []:
        raw = cap.get("time") if isinstance(cap, Mapping) else None
        if raw is None:
            rows.append(None)
            continue
        rows.append(_ms(raw, "capture"))
        coarse += type(raw) is str and len(raw) == 8
    events = [
        (_ms(e.get("at"), "link event"), _ms(e["until"], "link event") if "until" in e else None)
        for e in items(session, "link_events")
    ]
    return Times(
        rows,
        [_ms(s.get("at"), "state span") for s in items(session, "state_spans", "spans")],
        events,
        [_ms(a.get("at"), "actuation") for a in items(session, "actuations")],
        coarse,
    )


class Local:
    """Instants of one day's local times in a zone: ``instant(ms_of_day, pass)``."""

    def __init__(self, day: date, zone: tzinfo):
        self.day = day
        self.zone = zone
        self.base = (day.toordinal() - UNIX_ORDINAL) * DAY_MS
        self._offsets: dict[tuple[int, int], int] = {}

    def instant(self, ms: int, fold: int) -> int:
        """The epoch millisecond of local ``ms`` since midnight on pass ``fold``."""
        key = (ms // MS_PER_MINUTE, fold)
        offset = self._offsets.get(key)
        if offset is None:
            offset = self._offsets[key] = utc_offset_s(self.day, key[0], fold, self.zone)
        return self.base + ms - offset * 1000


def instants(times: Times, local: Local, shape: DayShape, passes: Passes) -> Iterator[int]:
    repeated = shape.repeated
    for k, ms in enumerate(times.rows):
        if ms is not None:
            yield local.instant(ms, passes.fold(k) if ms // MS_PER_MINUTE in repeated else 0)
    single = passes.single
    for ms in (*times.spans, *times.acts, *(t for e in times.events for t in e if t is not None)):
        yield local.instant(ms, single if ms // MS_PER_MINUTE in repeated else 0)


def _touches(times: Times, repeated: frozenset[int]) -> tuple[bool, bool]:
    """Whether a capture, and whether anything else, falls in a repeated minute."""
    rows = any(ms is not None and ms // MS_PER_MINUTE in repeated for ms in times.rows)
    others = (*times.spans, *times.acts, *(t for e in times.events for t in e if t is not None))
    return rows, any(ms // MS_PER_MINUTE in repeated for ms in others)


def _clock_change(rows: Sequence[int | None], repeated: frozenset[int]) -> tuple[list[int], int]:
    """Indices of the rows that follow a clock-change step, and how many other big steps."""
    previous: int | None = None
    candidates: list[int] = []
    others = 0
    for k, ms in enumerate(rows):
        if ms is None:
            continue
        if previous is not None and previous - ms > JITTER_MS:
            if previous // MS_PER_MINUTE in repeated and ms // MS_PER_MINUTE in repeated:
                candidates.append(k)
            else:
                others += 1
        previous = ms
    return candidates, others


def _in_order(times: Times, local: Local, shape: DayShape, passes: Passes) -> bool:
    """Whether the rows' instants never step back by more than the interleaving jitter."""
    previous: int | None = None
    for k, ms in enumerate(times.rows):
        if ms is None:
            continue
        at = local.instant(ms, passes.fold(k) if ms // MS_PER_MINUTE in shape.repeated else 0)
        if previous is not None and at < previous - JITTER_MS:
            return False
        previous = at
    return True


def assess_session(session: Mapping[str, Any], zone: tzinfo) -> Assessment:
    """What ``session`` is, and whether its instants are known in ``zone``."""
    if session.get("start") is not None:
        return Assessment("utc")
    captures = session.get("captures") or []
    if not any(isinstance(c, Mapping) and c.get("time") is not None for c in captures):
        return Assessment("untimed", rows=len(captures))
    day = parse_day(session.get("date"))
    if day is None or str(session.get("date")) != day.isoformat():
        return Assessment("legacy", f"its date {session.get('date')!r} is not a plain day")
    rows = len(captures)
    try:
        times = read_times(session)
    except Unreadable as e:
        return Assessment("legacy", str(e), rows=rows)

    shape = day_shape(day, zone)
    everything = [ms for ms in (*times.rows, *times.spans, *times.acts) if ms is not None]
    everything += [t for e in times.events for t in e if t is not None]
    if any(ms // MS_PER_MINUTE in shape.skipped for ms in everything):
        return Assessment("legacy", "a time falls in the hour the clock skipped", rows=rows)

    local = Local(day, zone)
    rows_in, others_in = _touches(times, shape.repeated)

    def verdict(
        kind: Kind,
        reason: str = "",
        *,
        passes: Passes | None = None,
        span: tuple[int, int] | None = None,
        spans: tuple[tuple[int, int], tuple[int, int]] | None = None,
    ) -> Assessment:
        return Assessment(kind, reason, passes, span, spans, rows, times.coarse)

    if not (rows_in or others_in):
        passes = Passes()
        return verdict("convert", passes=passes, span=bounds(times, local, shape, passes))

    changes, others = _clock_change(times.rows, shape.repeated)
    if others:
        return verdict(
            "legacy",
            "stored grouped by PID and overlapping the hour the clock repeats: order cannot "
            "say which pass each time is on",
        )
    if len(changes) > 1:
        return verdict("legacy", "more than one backward step inside the repeated hour")
    if changes:
        if others_in:
            return verdict(
                "legacy",
                "a state span, link event or actuation falls in the repeated hour, and its "
                "order does not say which pass it is on",
            )
        passes = Passes(change_at=changes[0])
        if not _in_order(times, local, shape, passes):
            return verdict("legacy", "the rows do not fall in time order around the clock change")
        return verdict("convert", passes=passes, span=bounds(times, local, shape, passes))

    first, second = Passes(single=0), Passes(single=1)
    return verdict(
        "order", spans=(bounds(times, local, shape, first), bounds(times, local, shape, second))
    )


def bounds(times: Times, local: Local, shape: DayShape, passes: Passes) -> tuple[int, int]:
    found = list(instants(times, local, shape, passes))
    return min(found), max(found)


def resolve_by_order(spans: Sequence[Assessment]) -> list[Assessment]:
    """Settle the ``order`` sessions of one file from the sessions recorded around them.

    ``spans`` is the file's sessions in stored order, which is recording order. A session that
    sits in one pass of a repeated hour is decided only when the converted sessions before and
    after it leave one pass possible. Returns the sessions in the same order, each ``order``
    one turned into ``convert`` or ``legacy``.
    """
    settled = list(spans)
    known = [(i, a.span) for i, a in enumerate(settled) if a.kind == "convert" and a.span]
    if any(b[1][0] < a[1][0] for a, b in pairwise(known)):
        reason = "the sessions of its file are not in recording order"
        return [_left(a, reason) if a.kind == "order" else a for a in settled]
    for i, a in enumerate(settled):
        if a.kind != "order" or a.spans is None:
            continue
        before = [s[1] for j, s in known if j < i]
        after = [s[0] for j, s in known if j > i]
        floor, ceiling = max(before, default=None), min(after, default=None)
        fits = [
            n
            for n, (lo, hi) in enumerate(a.spans)
            if (floor is None or lo >= floor - JITTER_MS)
            and (ceiling is None or hi <= ceiling + JITTER_MS)
        ]
        if len(fits) == 1:
            settled[i] = Assessment(
                "convert",
                passes=Passes(single=fits[0]),
                span=a.spans[fits[0]],
                rows=a.rows,
                coarse_rows=a.coarse_rows,
            )
            known.append((i, a.spans[fits[0]]))
            known.sort()
        elif not fits:
            settled[i] = _left(a, "its times fit neither pass of the repeated hour")
        else:
            why = (
                "no timed session in its file fixes the pass"
                if floor is None and ceiling is None
                else "the sessions around it fit both passes"
            )
            settled[i] = _left(
                a, f"it lies in one pass of the repeated hour and {why}: order cannot decide"
            )
    return settled


def _left(a: Assessment, reason: str) -> Assessment:
    return Assessment("legacy", reason, rows=a.rows, coarse_rows=a.coarse_rows)


def session_place(session: Mapping[str, Any], zone: tzinfo) -> int | None:
    """Where a session sits in time, in epoch milliseconds, or None when it is untimed.

    A UTC session sits at its ``start``. A legacy session sits at its first timed capture read
    on the first pass, which only orders sessions inside one file.
    """
    if session.get("start") is not None:
        return parse_start(session["start"])
    day = parse_day(session.get("date"))
    if day is None:
        return None
    local = Local(day, zone)
    found = [
        local.instant(int(ms), 0)
        for cap in session.get("captures") or []
        if isinstance(cap, Mapping)
        and cap.get("time") is not None
        and (ms := parse_offset_ms(cap["time"])) is not None
    ]
    return min(found) if found else None
