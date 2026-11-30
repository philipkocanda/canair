"""Capture instants for a reader: one conversion from UTC into the display zone.

A capture instant is a UTC datetime (:func:`canair.captures.dates.entry_datetime`). Every view
that prints one converts it here, so the display zone is decided in one place. The zone is the
system zone unless the CLI set another (the ``display.timezone`` config key,
:func:`set_display_zone`). A naive datetime is taken to be display wall time already and is
shown unchanged.

Two rules every view gets from here: a time inside an hour that the display zone repeats (the
autumn clock change) carries its UTC offset, so the two passes can be told apart
(:func:`format_time`), and a timeline over more than one day says each new date
(:class:`DayMarker`).
"""

from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import overload
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = [
    "DayMarker",
    "display_wall",
    "display_zone",
    "format_bound",
    "format_epoch",
    "format_iso",
    "format_time",
    "format_wall",
    "in_display_zone",
    "iso_utc",
    "set_display_zone",
    "system_zone_name",
    "wall_epoch",
]

# None is the system zone, read at each conversion (a test may change TZ).
_zone: tzinfo | None = None


def set_display_zone(name: str | None) -> None:
    """Show times in ``name``: ``utc``, ``local`` (the system zone, also None) or a zone name.

    Raises ``ValueError`` for a name the zone database does not know.
    """
    global _zone
    text = (name or "").strip()
    if not text or text.lower() == "local":
        _zone = None
    elif text.lower() == "utc":
        _zone = UTC
    else:
        try:
            _zone = ZoneInfo(text)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError(f"unknown time zone {text!r}") from e


def system_zone_name() -> str | None:
    """The zone name of this machine (``Europe/Amsterdam``), or None when it cannot be told.

    Read from ``TZ`` and then from where ``/etc/localtime`` points. A name the zone database
    does not know is skipped.
    """
    candidates = [os.environ.get("TZ", "").lstrip(":")]
    _, _, linked = os.path.realpath("/etc/localtime").partition("zoneinfo/")
    candidates.append(linked)
    for name in candidates:
        try:
            if name:
                ZoneInfo(name)
                return name
        except (ZoneInfoNotFoundError, ValueError):
            continue
    return None


def display_zone() -> tzinfo | None:
    """The zone set with :func:`set_display_zone`, or None for the system zone."""
    return _zone


def in_display_zone(moment: datetime) -> datetime:
    """``moment`` in the display zone."""
    return moment.astimezone(_zone) if moment.tzinfo is not None else moment


@overload
def display_wall(moment: datetime) -> datetime: ...
@overload
def display_wall(moment: datetime | None) -> datetime | None: ...
def display_wall(moment: datetime | None) -> datetime | None:
    """``moment`` as the display zone's wall clock reads it, with no zone attached.

    A view that steps through captures or measures durations between them reads this clock,
    as it did before captures carried an instant. None stays None.
    """
    if moment is None:
        return None
    local = in_display_zone(moment)
    wall = local.replace(tzinfo=None)
    if _zone is None and moment.tzinfo is not None and _repeated(local):
        # The system zone's astimezone() gives a fixed offset, which drops the pass: keep it.
        second = wall.replace(fold=1)
        if second.astimezone().utcoffset() == local.utcoffset():
            return second
    return wall


def wall_epoch(wall: datetime) -> float:
    """The epoch second a naive display-zone wall time (from :func:`display_wall`) reads as.

    In a repeated hour it reads as the first pass.
    """
    if _zone is None:
        return wall.timestamp()
    return wall.replace(tzinfo=_zone).timestamp()


def _repeated(local: datetime) -> bool:
    """Whether the display-zone time ``local`` falls in an hour the zone repeats."""
    wall = local.replace(tzinfo=None)
    if _zone is None:
        first, second = wall.replace(fold=0).astimezone(), wall.replace(fold=1).astimezone()
    else:
        first, second = wall.replace(tzinfo=_zone, fold=0), wall.replace(tzinfo=_zone, fold=1)
    return first.utcoffset() != second.utcoffset()


def _offset_text(local: datetime) -> str:
    offset = local.utcoffset() or timedelta()
    sign = "-" if offset < timedelta() else "+"
    minutes = abs(int(offset.total_seconds())) // 60
    return f"UTC{sign}{minutes // 60:02d}:{minutes % 60:02d}"


def format_time(moment: datetime, fmt: str) -> str:
    """``moment`` formatted with ``strftime`` in the display zone.

    Inside an hour the display zone repeats, a format with the hour gets the UTC offset
    (``02:30:00 UTC+02:00``), so the two passes read apart.
    """
    if moment.tzinfo is None:
        return moment.strftime(fmt)
    local = in_display_zone(moment)
    text = local.strftime(fmt)
    if "%H" in fmt and _repeated(local):
        text = f"{text} {_offset_text(local)}"
    return text


def format_wall(wall: datetime, fmt: str) -> str:
    """A naive display-zone wall time (from :func:`display_wall`) formatted with ``strftime``.

    Like :func:`format_time`, a time in a repeated hour gets its UTC offset; the wall time's
    ``fold`` says which pass it is.
    """
    text = wall.strftime(fmt)
    if "%H" in fmt and wall.tzinfo is None:
        local = wall.astimezone() if _zone is None else wall.replace(tzinfo=_zone)
        if _repeated(local):
            text = f"{text} {_offset_text(local)}"
    return text


def format_epoch(epoch_s: float | None, fmt: str, missing: str = "", *, ms: bool = False) -> str:
    """An instant in epoch seconds formatted in the display zone, or ``missing`` for None.

    ``ms`` appends the milliseconds (``.123``), as the recorders stamp a capture.
    """
    if epoch_s is None:
        return missing
    if not ms:
        return format_time(datetime.fromtimestamp(epoch_s, UTC), fmt)
    whole_ms = round(epoch_s * 1000)
    text = format_time(datetime.fromtimestamp(whole_ms // 1000, UTC), fmt)
    head, sep, tail = text.partition(" UTC")
    return f"{head}.{whole_ms % 1000:03d}{sep}{tail}"


def iso_utc(moment: datetime | float | None) -> str | None:
    """An instant as machine-readable output carries it: ISO 8601 UTC, milliseconds, ``Z``.

    Takes a datetime (a naive one is display wall time) or epoch seconds; None stays None.
    """
    if moment is None:
        return None
    if isinstance(moment, datetime):
        epoch = wall_epoch(moment) if moment.tzinfo is None else moment.timestamp()
    else:
        epoch = moment
    ms = round(epoch * 1000)
    whole = datetime.fromtimestamp(ms // 1000, UTC)
    return f"{whole:%Y-%m-%dT%H:%M:%S}.{ms % 1000:03d}Z"


def format_iso(text: str | None, fmt: str, missing: str = "") -> str:
    """An :func:`iso_utc` timestamp formatted in the display zone, or ``missing``."""
    if not text:
        return missing
    return format_time(datetime.fromisoformat(text), fmt)


def format_bound(bound: date | datetime) -> str:
    """A scope bound (``--since``, a ``--last-session`` start) as ISO text in the display zone."""
    return display_wall(bound).isoformat() if isinstance(bound, datetime) else bound.isoformat()


class DayMarker:
    """Says the date when a timeline moves to a new day of the display zone.

    Call it with each row's instant before printing the row. It returns the date line to print
    first (``""`` when the day did not change). The first row's date is said only when the
    timeline covers more than one day, which ``multi_day`` tells it.
    """

    def __init__(self, multi_day: bool) -> None:
        self.multi_day = multi_day
        self._day: date | None = None

    def __call__(self, moment: datetime | None) -> str:
        if moment is None or not self.multi_day:
            return ""
        day = display_wall(moment).date() if moment.tzinfo is not None else moment.date()
        if day == self._day:
            return ""
        self._day = day
        return day.isoformat()
