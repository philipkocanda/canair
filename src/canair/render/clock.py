"""Capture instants for a reader: one conversion from UTC into the display zone.

A capture instant is a UTC datetime (:func:`canair.captures.dates.entry_datetime`). Every view
that prints one converts it here, so the display zone is decided in one place. The zone is the
system zone. A naive datetime is taken to be local wall time already and is shown unchanged.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import overload

__all__ = ["display_wall", "format_bound", "format_epoch", "format_time", "in_display_zone"]


def in_display_zone(moment: datetime) -> datetime:
    """``moment`` in the display zone."""
    return moment.astimezone() if moment.tzinfo is not None else moment


@overload
def display_wall(moment: datetime) -> datetime: ...
@overload
def display_wall(moment: datetime | None) -> datetime | None: ...
def display_wall(moment: datetime | None) -> datetime | None:
    """``moment`` as the display zone's wall clock reads it, with no zone attached.

    A view that steps through captures or measures durations between them reads this clock,
    as it did before captures carried an instant. None stays None.
    """
    return None if moment is None else in_display_zone(moment).replace(tzinfo=None)


def wall_epoch(wall: datetime) -> float:
    """The epoch second a naive display-zone wall time (from :func:`display_wall`) reads as.

    In a repeated hour it reads as the first pass.
    """
    return wall.timestamp()


def format_time(moment: datetime, fmt: str) -> str:
    """``moment`` formatted with ``strftime`` in the display zone."""
    return in_display_zone(moment).strftime(fmt)


def format_epoch(epoch_s: float | None, fmt: str, missing: str = "", *, ms: bool = False) -> str:
    """An instant in epoch seconds formatted in the display zone, or ``missing`` for None.

    ``ms`` appends the milliseconds (``.123``), as the recorders stamp a capture.
    """
    if epoch_s is None:
        return missing
    moment = datetime.fromtimestamp(epoch_s, UTC)
    text = format_time(moment, fmt)
    return f"{text}.{moment.microsecond // 1000:03d}" if ms else text


def format_bound(bound: date | datetime) -> str:
    """A scope bound (``--since``, a ``--last-session`` start) as ISO text in the display zone."""
    return display_wall(bound).isoformat() if isinstance(bound, datetime) else bound.isoformat()
