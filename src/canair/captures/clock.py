"""The session clock: where a row sits in its recording, and which instant that is.

Every stored time in a capture file is read through this module. It answers two questions for
any session:

* **Relative** (:meth:`SessionClock.offset_ms`): how many milliseconds into the session's clock
  a row, a state span, a link event or an actuation sits. Work that stays inside one session
  (resolving ``state_spans``, link-event gaps, actuations) compares these.
* **Absolute** (:meth:`SessionClock.epoch_s`, :meth:`SessionClock.instant`): which UTC instant
  that is. Work that joins or scopes across sessions compares these.

A session today is **legacy**: its ``date`` is a local calendar day and each row's ``time`` is a
local time of day, with no zone. Its clock origin is local midnight, so the relative answer is
the milliseconds since midnight, and the absolute answer reads the date and time in this
machine's zone. Python's ``datetime.timestamp()`` read a naive datetime the same way, so the
epoch seconds here equal what the analysis code computed before, to the bit. In the hour that a
daylight saving change repeats, both passes read as the first one, as before.

The writer seam (:func:`stamp`) is the one place a producer turns an acquisition time into the
fields it stores. It still writes the legacy fields.

``plans/2026-11-30-utc-capture-clock.md`` is the design. A pure leaf: no capture-store, profile
or state imports, so every module of ``captures/`` may use it.
"""

from __future__ import annotations

import time as _time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, NamedTuple

__all__ = [
    "DAY_MS",
    "UTC",
    "SessionClock",
    "Stamp",
    "as_epoch_s",
    "as_instant",
    "legacy_clock",
    "microsecond_epoch",
    "parse_day",
    "parse_offset_ms",
    "seconds_between",
    "session_clock",
    "stamp",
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
    """One session's clock. Build it with :func:`session_clock` or :func:`legacy_clock`.

    ``day`` is the legacy session date. ``origin_s`` is the epoch second of its local midnight
    when the whole day has one UTC offset in this machine's zone, and None on a day with a
    daylight saving change, which then reads each time through the zone rules.
    """

    day: date | None
    origin_s: int | None = None
    # The second of the day each ``HH:MM`` that :meth:`read` has seen starts at.
    _minutes: dict[str, int] = field(default_factory=dict, compare=False, repr=False)

    def offset_ms(self, raw: Any) -> float | None:
        """How far into the session ``raw`` (a stored ``time`` or ``at``) sits, in ms."""
        return parse_offset_ms(raw)

    def epoch_s(self, offset_ms: float | None) -> float | None:
        """The POSIX epoch second of ``offset_ms``, or None when it has no instant.

        Computed as whole seconds plus ``microseconds / 1e6``, the formula of
        ``datetime.timestamp()``, so a value equals the one the naive datetime gave.
        """
        if offset_ms is None or self.day is None or not 0 <= offset_ms < DAY_MS:
            return None
        whole, us = divmod(round(offset_ms * 1000), 1_000_000)
        if self.origin_s is not None:
            return (self.origin_s + whole) + us / 1e6
        h, rest = divmod(whole, 3600)
        local = datetime.combine(self.day, time(h, rest // 60, rest % 60))
        return int(local.timestamp()) + us / 1e6

    def instant(self, offset_ms: float | None) -> datetime | None:
        """The UTC instant of ``offset_ms``, or None."""
        return as_instant(self.epoch_s(offset_ms))

    def read(self, raw: Any) -> tuple[float | None, float | None]:
        """``(offset_ms, epoch_s)`` of a stored ``time``: both answers from one parse.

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
        offset = parse_offset_ms(raw)
        return offset, self.epoch_s(offset)

    def epoch_of(self, raw: Any) -> float | None:
        """The epoch second of a stored ``time`` or ``at`` (both questions at once)."""
        return self.epoch_s(parse_offset_ms(raw))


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


def legacy_clock(day: date | None) -> SessionClock:
    """The clock of a legacy session recorded on the local calendar ``day``."""
    if day is None:
        return SessionClock(None)
    midnight = datetime.combine(day, time())
    last = datetime.combine(day, time(23, 59, 59))
    if midnight.astimezone().utcoffset() != last.astimezone().utcoffset():
        return SessionClock(day)
    return SessionClock(day, int(midnight.timestamp()))


def session_clock(session: Mapping[str, Any]) -> SessionClock:
    """The clock of a stored session (or of any row that carries its session's ``date``)."""
    return legacy_clock(parse_day(session.get("date")))


class Stamp(NamedTuple):
    """The time fields a producer stores for one row: the session ``date`` and the ``time``."""

    date: str
    time: str


def stamp(at: float | datetime | None = None, *, ms: bool = True) -> Stamp:
    """The stored fields for something acquired ``at`` (epoch seconds, a datetime, or now).

    The one writer seam: every producer of a capture, a journal record, a link event or an
    actuation takes its time fields from here. It writes the legacy fields, the local date and
    time of day; ``ms=False`` drops the milliseconds. A naive ``at`` is local wall time.
    """
    if at is None:
        at = _time.time()
    if isinstance(at, datetime):
        local = at.astimezone() if at.tzinfo is not None else at
    else:
        local = datetime.fromtimestamp(at, UTC).astimezone()
    clock = local.strftime("%H:%M:%S.%f")[:-3] if ms else local.strftime("%H:%M:%S")
    return Stamp(local.strftime("%Y-%m-%d"), clock)
