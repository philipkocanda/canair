"""The session clock: where a row sits in its recording, and which instant that is.

Every stored time in a capture file is read through this module. It answers two questions for
any session:

* **Relative** (:meth:`SessionClock.offset_ms`): how many milliseconds into the session's clock
  a row, a state span, a link event or an actuation sits. Work that stays inside one session
  (resolving ``state_spans``, link-event gaps, actuations) compares these.
* **Absolute** (:meth:`SessionClock.epoch_s`, :meth:`SessionClock.instant`): which UTC instant
  that is. Work that joins or scopes across sessions compares these.

A session is on one of two clocks:

* **UTC.** The session stores ``start``, the UTC instant its recording opened. Each row stores
  ``t_ms``, and each state span, link event and actuation ``at_ms`` (and ``until_ms``), the
  milliseconds since ``start``. The relative answer is that number, and the absolute answer is
  ``start`` plus it. No zone is stored, and the answer is the same on every machine.
* **Legacy.** The session has no ``start``: its ``date`` is a local calendar day and each row's
  ``time`` a local time of day, with no zone. Its clock origin is local midnight, so the
  relative answer is the milliseconds since midnight, and the absolute answer reads the date and
  time in this machine's zone. Python's ``datetime.timestamp()`` read a naive datetime the same
  way, so the epoch seconds here equal what the analysis code computed before, to the bit. In
  the hour that a daylight saving change repeats, both passes read as the first one, as before.

A session with neither a ``start`` nor a ``time`` on any row is untimed. A session never mixes
the two forms.

:meth:`SessionClock.row` and :meth:`SessionClock.mark` read the stored fields of either form.
The loader puts the answers on each in-memory row, span, event and actuation under the UTC
clock's names (``t_ms``, ``at_ms``, ``until_ms``), so code above the store reads one vocabulary
whichever form a session is stored in.

The writer seam is :func:`open_clock`: a producer opens a session's clock when its recording
opens, writes :meth:`SessionClock.header` (``date`` and ``start``) on the session, and
:meth:`SessionClock.stamp` (``t_ms``, ``at_ms``) on each row. Only the recovery of a version 1
journal still writes a legacy session.

``plans/2026-11-30-utc-capture-clock.md`` is the design. A pure leaf: no capture-store, profile
or state imports, so every module of ``captures/`` may use it.
"""

from __future__ import annotations

import re
import time as _time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from functools import lru_cache
from typing import Any

__all__ = [
    "DAY_MS",
    "UTC",
    "DayShape",
    "SessionClock",
    "as_epoch_s",
    "as_instant",
    "day_shape",
    "format_start",
    "legacy_clock",
    "microsecond_epoch",
    "open_clock",
    "parse_day",
    "parse_offset_ms",
    "parse_start",
    "seconds_between",
    "session_clock",
    "utc_clock",
    "utc_offset_s",
    "wall_seconds_between",
    "wall_shifted_epoch",
]

DAY_MS = 86_400_000


def parse_day(raw: Any) -> date | None:
    """A session ``date`` (``YYYY-MM-DD``, a trailing suffix such as ``-b`` allowed), or None."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text not in _day_cache:
        _day_cache[text] = _parse_day(text)
    return _day_cache[text]


# Session dates repeat across every row of a file, and the set of them is small.
_day_cache: dict[str, date | None] = {}


def _parse_day(text: str) -> date | None:
    head = text[:10]
    if len(head) == 10 and head[4] == "-" and head[7] == "-":
        y, m, d = head[:4], head[5:7], head[8:10]
        if y.isdigit() and m.isdigit() and d.isdigit():
            try:
                return date(int(y), int(m), int(d))
            except ValueError:
                return None
    for candidate in (text, head):
        try:
            return datetime.strptime(candidate, "%Y-%m-%d").date()
        except ValueError:
            continue
    return None


def parse_offset_ms(raw: Any) -> float | None:
    """Milliseconds since midnight of a legacy ``HH:MM[:SS[.ffffff]]`` time, or None.

    The hour need not be zero-padded. A fraction is kept to the microsecond. A time that is not
    a time of day (an hour of 24 or more, a minute or second of 60 or more) is None.
    """
    parts = _time_parts(raw)
    if parts is None:
        return None
    h, m, s, us = parts
    whole = ((h * 60 + m) * 60 + s) * 1000
    return float(whole + us // 1000) if us % 1000 == 0 else whole + us / 1000


def _time_parts(raw: Any) -> tuple[int, int, int, int] | None:
    if raw is None:
        return None
    text = raw if type(raw) is str else str(raw)
    if len(text) == 12 and text[2] == ":" and text[5] == ":" and text[8] == ".":
        try:  # the canonical HH:MM:SS.mmm that the recorders write
            h, m, s = int(text[0:2]), int(text[3:5]), int(text[6:8])
            us = int(text[9:12]) * 1000
        except ValueError:
            return None
    else:
        fields = text.strip().split(":")
        if not 2 <= len(fields) <= 3:
            return None
        try:
            h, m = int(fields[0]), int(fields[1])
            s, us = 0, 0
            if len(fields) == 3:
                whole, _, frac = fields[2].partition(".")
                s = int(whole)
                if frac:
                    if not frac.isdigit():
                        return None
                    us = int((frac + "000000")[:6])
        except ValueError:
            return None
    if not (0 <= h < 24 and 0 <= m < 60 and 0 <= s < 60):
        return None
    return h, m, s, us


@dataclass(frozen=True, slots=True)
class SessionClock:
    """One session's clock. Build it with :func:`session_clock`, :func:`open_clock` or
    :func:`legacy_clock`.

    ``start_ms`` is the epoch millisecond of a UTC session's ``start``, and None on a legacy
    session. ``day`` is the session date: the UTC date of ``start``, or the legacy local day.
    ``origin_s`` is the epoch second of a legacy day's local midnight when the whole day has
    one UTC offset in this machine's zone, and None on a day with a daylight saving change,
    which then reads each time through the zone rules.
    """

    day: date | None
    origin_s: int | None = None
    start_ms: int | None = None
    # The second of the day each ``HH:MM`` that :meth:`read` has seen starts at.
    _minutes: dict[str, int] = field(default_factory=dict, compare=False, repr=False)

    @property
    def utc(self) -> bool:
        """Whether this is a UTC session clock (the session stores ``start``)."""
        return self.start_ms is not None

    # -- reading ---------------------------------------------------------------------------

    def row(self, cap: Mapping[str, Any]) -> tuple[float | None, float | None]:
        """``(offset_ms, epoch_s)`` of a stored capture row, or ``(None, None)`` when untimed."""
        if self.start_ms is not None:
            offset = _stored_ms(cap.get("t_ms"))
            return offset, self.epoch_s(offset)
        return self.read(cap.get("time"))

    def mark(self, item: Mapping[str, Any], name: str = "at") -> float | None:
        """Where a stored span, link event or actuation's ``name`` (``at``/``until``) sits."""
        if self.start_ms is not None:
            return _stored_ms(item.get(f"{name}_ms"))
        return parse_offset_ms(item.get(name))

    def offset_ms(self, raw: Any) -> float | None:
        """How far into a legacy session ``raw`` (a stored ``time`` or ``at``) sits, in ms."""
        if self.start_ms is not None:
            return _stored_ms(raw)
        return parse_offset_ms(raw)

    def epoch_s(self, offset_ms: float | None) -> float | None:
        """The POSIX epoch second of ``offset_ms``, or None when it has no instant.

        On a legacy clock it is computed as whole seconds plus ``microseconds / 1e6``, the
        formula of ``datetime.timestamp()``, so a value equals the one the naive datetime gave.
        """
        if offset_ms is None:
            return None
        if self.start_ms is not None:
            return (self.start_ms + offset_ms) / 1000
        if self.day is None or not 0 <= offset_ms < DAY_MS:
            return None
        whole, us = divmod(round(offset_ms * 1000), 1_000_000)
        if self.origin_s is not None:
            return (self.origin_s + whole) + us / 1e6
        h, rest = divmod(whole, 3600)
        local = datetime.combine(self.day, time(h, rest // 60, rest % 60))
        return int(local.timestamp()) + us / 1e6

    def offset_of(self, epoch_s: float) -> float | None:
        """Where the instant ``epoch_s`` sits on this clock, in ms: the inverse of
        :meth:`epoch_s`.

        On a legacy clock it is the milliseconds since the session day's local midnight, read
        in this machine's zone (a later day adds whole days).
        """
        if self.start_ms is not None:
            return epoch_s * 1000 - self.start_ms
        if self.day is None:
            return None
        local = datetime.fromtimestamp(epoch_s, UTC).astimezone().replace(tzinfo=None)
        days = (local.date() - self.day).days
        whole = (local.hour * 60 + local.minute) * 60 + local.second
        return days * DAY_MS + whole * 1000 + local.microsecond / 1000

    def instant(self, offset_ms: float | None) -> datetime | None:
        """The UTC instant of ``offset_ms``, or None."""
        return as_instant(self.epoch_s(offset_ms))

    def read(self, raw: Any) -> tuple[float | None, float | None]:
        """``(offset_ms, epoch_s)`` of a stored legacy ``time``: both answers from one parse.

        The loader calls this once per row, so the canonical ``HH:MM:SS.mmm`` takes a path with
        integer arithmetic and a memo of each ``HH:MM`` the session holds. Equal to
        :meth:`offset_ms` and :meth:`epoch_s`.
        """
        if self.origin_s is not None and type(raw) is str and len(raw) == 12 and raw[8] == ".":
            minute = self._minutes.get(raw[:5])
            if minute is None and raw[2] == ":":
                parts = _time_parts(raw[:5])
                if parts is not None:
                    minute = self._minutes[raw[:5]] = (parts[0] * 60 + parts[1]) * 60
            if minute is not None and raw[5] == ":":
                try:
                    s, ms = int(raw[6:8]), int(raw[9:12])
                except ValueError:
                    s = ms = -1
                if 0 <= s < 60 and ms >= 0:
                    whole = minute + s
                    return float(whole * 1000 + ms), (self.origin_s + whole) + ms * 1000 / 1e6
        offset = self.offset_ms(raw)
        return offset, self.epoch_s(offset)

    def epoch_of(self, raw: Any) -> float | None:
        """The epoch second of a stored ``time`` or ``at`` (both questions at once)."""
        return self.epoch_s(self.offset_ms(raw))

    # -- writing ---------------------------------------------------------------------------

    def stamp(self, at: float | datetime | None = None) -> int:
        """The ``t_ms`` (or ``at_ms``) of something acquired ``at`` (epoch seconds, a datetime,
        or now): the whole milliseconds since ``start``.

        A clock correction that moves the system clock back before ``start`` gives 0, the
        smallest offset the format holds. A naive datetime is local wall time.
        """
        if self.start_ms is None:
            raise ValueError("a legacy session clock writes no offsets")
        return max(0, _epoch_ms(at) - self.start_ms)

    def header(self) -> dict[str, str]:
        """The session fields of a UTC clock: ``date`` (UTC, names the file) and ``start``."""
        if self.start_ms is None or self.day is None:
            raise ValueError("a legacy session clock has no start")
        return {"date": self.day.isoformat(), "start": format_start(self.start_ms)}


def _stored_ms(raw: Any) -> float | None:
    """A stored ``t_ms``/``at_ms``/``until_ms`` as a float, or None when absent or invalid."""
    if type(raw) is int and raw >= 0:
        return float(raw)
    return None


def _epoch_ms(at: float | datetime | None) -> int:
    if at is None:
        at = _time.time()
    if isinstance(at, datetime):
        at = at.timestamp()
    return round(at * 1000)


def format_start(epoch_ms: int) -> str:
    """A session ``start``: ISO 8601 UTC with milliseconds and a ``Z``."""
    moment = datetime.fromtimestamp(epoch_ms // 1000, UTC)
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{epoch_ms % 1000:03d}Z"


def utc_text(epoch_s: float | None) -> str | None:
    """An instant as ISO 8601 UTC with milliseconds and a ``Z``, the form ``--json`` carries."""
    return None if epoch_s is None else format_start(_epoch_ms(epoch_s))


def parse_start(raw: Any) -> int | None:
    """The epoch millisecond of a stored ``start``, or None when it is not one."""
    if type(raw) is not str or not _START_RE.match(raw):
        return None
    try:
        moment = datetime.strptime(raw[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return None
    return int(moment.timestamp()) * 1000 + int(raw[20:23])


_START_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


def as_instant(epoch_s: float | None) -> datetime | None:
    """A UTC datetime for an epoch second, or None."""
    return None if epoch_s is None else datetime.fromtimestamp(epoch_s, UTC)


def as_epoch_s(moment: datetime) -> float:
    """The epoch second of ``moment``, by the formula :meth:`SessionClock.epoch_s` uses.

    A naive datetime is read in this machine's zone. ``as_epoch_s(as_instant(x)) == x`` for
    every epoch the clock gives, which ``datetime.timestamp()`` of an aware datetime does not
    promise to the last bit.
    """
    return int(moment.replace(microsecond=0).timestamp()) + moment.microsecond / 1e6


def microsecond_epoch(epoch_s: float) -> float:
    """``epoch_s`` rounded to the microsecond, as an instant read through a datetime is."""
    return as_epoch_s(datetime.fromtimestamp(epoch_s, UTC))


def seconds_between(start: float, end: float) -> float:
    """``end - start`` in seconds, exact to the microsecond as a ``timedelta`` gives it."""
    return round((end - start) * 1_000_000) / 1_000_000


def wall_seconds_between(start: float, end: float) -> float:
    """``end - start`` as this machine's wall clock reads it, exact to the microsecond.

    A legacy reading. A legacy session stores local wall time, and the code before the session
    clock subtracted naive datetimes, so a gap across a daylight saving change was the wall
    clock's gap. In the repeated hour both passes read as the first one, which makes the
    elapsed gap from the second pass to the next hour one hour too long, and the wall gap
    right. Remove it with the legacy sessions (``plans/2026-11-30-utc-capture-clock.md``).
    """
    offsets = _quarter_offsets.setdefault(_time.tzname, {})
    return seconds_between(start + _utc_offset(start, offsets), end + _utc_offset(end, offsets))


# This machine's UTC offset per quarter hour of UTC, per zone setting. Every zone in use
# changes its offset on a quarter hour.
_quarter_offsets: dict[tuple[str, str], dict[int, int]] = {}


def _utc_offset(epoch_s: float, offsets: dict[int, int]) -> int:
    quarter = int(epoch_s // 900)
    offset = offsets.get(quarter)
    if offset is None:
        offset = offsets[quarter] = _time.localtime(quarter * 900).tm_gmtoff
    return offset


def wall_shifted_epoch(epoch_s: float, shift: timedelta) -> float:
    """``epoch_s`` moved by ``shift`` on this machine's wall clock, to the microsecond.

    The legacy reading of :func:`wall_seconds_between`, for a shift.
    """
    wall = datetime.fromtimestamp(epoch_s, UTC).astimezone().replace(tzinfo=None)
    return as_epoch_s(wall + shift)


@dataclass(frozen=True, slots=True)
class DayShape:
    """The minutes of one local day that a clock change repeats or skips, in a zone.

    Each is a set of minutes since local midnight. A local time in ``repeated`` happens twice
    (an autumn change), and one in ``skipped`` never happens (a spring change). Both are empty
    on an ordinary day.
    """

    repeated: frozenset[int] = frozenset()
    skipped: frozenset[int] = frozenset()

    @property
    def changes(self) -> bool:
        """Whether the day holds a clock change."""
        return bool(self.repeated or self.skipped)


_PLAIN_DAY = DayShape()


def utc_offset_s(day: date, minute: int, fold: int = 0, zone: tzinfo | None = None) -> int:
    """Seconds that local ``minute`` of ``day`` is ahead of UTC, in ``zone`` (None: this machine).

    ``fold`` picks the pass of a repeated minute (0 is the first), and is ignored elsewhere. A
    skipped minute reads with the offset in force before the change on pass 0.
    """
    local = datetime.combine(day, time(minute // 60, minute % 60)).replace(fold=fold)
    offset = (
        local.astimezone().utcoffset() if zone is None else local.replace(tzinfo=zone).utcoffset()
    )
    return int(offset.total_seconds()) if offset is not None else 0


def day_shape(day: date, zone: tzinfo | None = None) -> DayShape:
    """The repeated and skipped minutes of ``day`` in ``zone`` (None: this machine's zone)."""
    return _day_shape(day, zone, _time.tzname if zone is None else None)


@lru_cache(maxsize=1024)
def _day_shape(day: date, zone: tzinfo | None, _machine: tuple[str, str] | None) -> DayShape:
    ends = {utc_offset_s(day, m, 0, zone) for m in (0, 12 * 60, 23 * 60 + 59)}
    if len(ends) == 1:
        return _PLAIN_DAY
    repeated, skipped = set(), set()
    for minute in range(24 * 60):
        first, second = utc_offset_s(day, minute, 0, zone), utc_offset_s(day, minute, 1, zone)
        if first > second:
            repeated.add(minute)
        elif first < second:
            skipped.add(minute)
    return DayShape(frozenset(repeated), frozenset(skipped))


def legacy_clock(day: date | None) -> SessionClock:
    """The clock of a legacy session recorded on the local calendar ``day``."""
    if day is None:
        return SessionClock(None)
    midnight = datetime.combine(day, time())
    last = datetime.combine(day, time(23, 59, 59))
    if midnight.astimezone().utcoffset() != last.astimezone().utcoffset():
        return SessionClock(day)
    return SessionClock(day, int(midnight.timestamp()))


def utc_clock(start_ms: int) -> SessionClock:
    """The clock of a UTC session that started at the epoch millisecond ``start_ms``."""
    clock = _utc_clocks.get(start_ms)
    if clock is None:
        day = datetime.fromtimestamp(start_ms // 1000, UTC).date()
        clock = _utc_clocks[start_ms] = SessionClock(day, start_ms=start_ms)
    return clock


_utc_clocks: dict[int, SessionClock] = {}


def open_clock(at: float | datetime | None = None) -> SessionClock:
    """Open the clock of a new recording that starts ``at`` (epoch seconds, a datetime, or now).

    The writer seam: every producer of a session opens its clock here, stores
    :meth:`SessionClock.header` on the session and :meth:`SessionClock.stamp` on each row.
    """
    start_ms = _epoch_ms(at)
    return SessionClock(datetime.fromtimestamp(start_ms // 1000, UTC).date(), start_ms=start_ms)


def session_clock(session: Mapping[str, Any]) -> SessionClock:
    """The clock of a stored session, or of a loaded row (which carries ``session_start``)."""
    raw = session.get("start")
    if raw is None:
        raw = session.get("session_start")
    if raw:
        start_ms = parse_start(raw)
        if start_ms is not None:
            return utc_clock(start_ms)
    return legacy_clock(parse_day(session.get("date")))
