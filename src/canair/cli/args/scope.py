"""The shared scope flags (``--since``/``--until``/``--date``/``--state``/``--label`` ...).

The flags and their parsing are CLI; the filtering they select is
:mod:`canair.captures.dates`, which takes a :class:`~canair.captures.dates.Scope` of plain values.
Every capture-consuming command declares the flags through :func:`add_scope_args` and turns the
parsed namespace into bounds through :func:`resolve_scope_bounds`.
"""

import argparse
import time as _time
from datetime import UTC, date, datetime, time
from pathlib import Path

from canair.captures import dates
from canair.captures.dates import Scope
from canair.cli.profile_context import dir_profile
from canair.render.clock import display_wall, wall_epoch

__all__ = [
    "active_scope_flags",
    "add_scope_args",
    "parse_iso_date",
    "parse_iso_datetime",
    "resolve_date_bounds",
    "resolve_scope_bounds",
    "scope_of",
    "typed_instant",
]

# Accepted time-of-day precisions for --since/--until, most-precise first. The
# date-with-space form and the ISO ``T``-separated form are both accepted.
_DATETIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
)


def parse_iso_date(s: str) -> date:
    """Parse an ``YYYY-MM-DD`` string into a ``date`` (for argparse ``type=``).

    Raises ``argparse.ArgumentTypeError`` on a malformed value so argparse emits
    a clean usage error.
    """
    try:
        return datetime.strptime(s.strip(), "%Y-%m-%d").date()
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid date {s!r} (expected YYYY-MM-DD)") from None


def parse_iso_datetime(s: str) -> date | datetime:
    """Parse ``YYYY-MM-DD`` **or** ``YYYY-MM-DD[ T]HH:MM[:SS[.ffffff]]``.

    Returns a bare ``date`` when no time-of-day is given (a whole day of the display zone)
    and a ``datetime`` when a time is present (so ``--since``/``--until`` can narrow to a
    sub-day instant, down to microseconds). A time is display-zone wall time, so the
    datetime is naive, unless it ends in ``Z``: then it is UTC, and the datetime carries
    UTC. For argparse ``type=``; raises ``ArgumentTypeError`` on a malformed value.
    """
    raw = s.strip()
    utc = raw.endswith(("Z", "z"))
    text = raw[:-1] if utc else raw
    for fmt in _DATETIME_FORMATS:
        for f in (fmt, fmt.replace(" ", "T")):
            try:
                moment = datetime.strptime(text, f)
            except ValueError:
                continue
            return moment.replace(tzinfo=UTC) if utc else moment
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid date/time {s!r} (expected YYYY-MM-DD[ HH:MM[:SS[.ffffff]]][Z])"
        ) from None


def typed_instant(day: date | None, at: time | None, fallback: float | None = None) -> float:
    """The epoch second a typed ``--date``/``--time`` pair names, read in the display zone.

    A missing part comes from ``fallback`` (an epoch second, read in the display zone), or
    from now. ``canair import uds`` turns its flags into a session ``start`` this way.
    """
    base = datetime.fromtimestamp(fallback if fallback is not None else _time.time(), UTC)
    wall = display_wall(base)
    return wall_epoch(datetime.combine(day or wall.date(), at or wall.time()))


def scope_of(args: argparse.Namespace) -> Scope:
    """The scope flags on ``args`` (each optional: a parser may expose only some)."""
    return Scope(
        since=getattr(args, "since", None),
        until=getattr(args, "until", None),
        day=getattr(args, "date", None),
        today=getattr(args, "today", False),
        last_sessions=getattr(args, "last_sessions", None),
        state=getattr(args, "state", None),
        label=getattr(args, "label", None),
    )


def resolve_date_bounds(
    args: argparse.Namespace,
) -> tuple[date | datetime | None, date | datetime | None, str | None]:
    """:func:`canair.captures.dates.resolve_date_bounds` over the parsed flags."""
    return dates.resolve_date_bounds(scope_of(args))


def resolve_scope_bounds(
    args: argparse.Namespace, captures_dir: Path | None = None
) -> tuple[date | datetime | None, date | datetime | None, str | None]:
    """:func:`canair.captures.dates.resolve_scope_bounds` over the parsed flags."""
    return dates.resolve_scope_bounds(
        scope_of(args), captures_dir, profile=dir_profile(captures_dir)
    )


def active_scope_flags(args: argparse.Namespace) -> list[str]:
    """Names of the scope flags actually set on ``args``.

    The user-facing spelling of every scoping flag that is set (empty when the
    invocation is unscoped), for a command that needs to warn when a scope was
    applied — e.g. ``investigate --counters``, which wants the whole history.
    Checks the raw flags rather than a resolved ``since``/``until`` so
    ``--last-session`` (which resolves *into* a ``since`` cutoff) is still named.
    """
    out: list[str] = []
    if getattr(args, "since", None) is not None:
        out.append("--since")
    if getattr(args, "until", None) is not None:
        out.append("--until")
    if getattr(args, "date", None) is not None:
        out.append("--date")
    if getattr(args, "today", False):
        out.append("--today")
    if getattr(args, "last_sessions", None):
        out.append("--last-session")
    if getattr(args, "state", None) is not None:
        out.append("--state")
    if getattr(args, "label", None) is not None:
        out.append("--label")
    return out


def add_scope_args(parser: argparse.ArgumentParser) -> None:
    """Add the shared ``--since/--until/--date`` and ``--state/--label`` scoping flags.

    Kept in one place so ``captures`` and ``decode`` expose an identical scoping
    surface (same flag names, metavars, and help text).
    """
    date_group = parser.add_argument_group(
        "scoping",
        "Restrict to captures within a date/time range (inclusive) and/or by "
        "session state (token-matched) or label substring. --since/--until accept a date "
        "(YYYY-MM-DD) or a timestamp (YYYY-MM-DD HH:MM[:SS[.ffffff]]). Dates and times are "
        "read in the display zone (display.timezone, the system zone by default); a "
        "timestamp ending in Z is UTC. A capture is in scope by its own instant, so a "
        "session that runs past midnight counts towards both days",
    )
    date_group.add_argument(
        "--since",
        type=parse_iso_datetime,
        metavar="WHEN",
        help="Only captures on or after this date/time (YYYY-MM-DD[ HH:MM:SS])",
    )
    date_group.add_argument(
        "--until",
        type=parse_iso_datetime,
        metavar="WHEN",
        help="Only captures on or before this date/time (YYYY-MM-DD[ HH:MM:SS])",
    )
    date_group.add_argument(
        "--date",
        type=parse_iso_date,
        metavar="YYYY-MM-DD",
        help="Only captures on this exact date of the display zone (shorthand for "
        "--since X --until X)",
    )
    date_group.add_argument(
        "--today",
        action="store_true",
        help="Only captures recorded today (shorthand for --date <today>)",
    )
    date_group.add_argument(
        "--last-sessions",
        nargs="?",
        type=int,
        const=1,
        default=None,
        metavar="N",
        dest="last_sessions",
        help="Only the most recent N recorded sessions in scope (N defaults to 1)",
    )
    date_group.add_argument(
        "--last-session",
        action="store_const",
        const=1,
        dest="last_sessions",
        help="Only the most recent recorded session in scope (alias for --last-sessions 1)",
    )
    date_group.add_argument(
        "--state",
        action="append",
        metavar="STATE",
        help="Only captures recorded in STATE, matched by token and widened by the "
        "profile's implies: hierarchy (--state ready also matches DRIVING). "
        "Comma-separate alternatives (--state ready,driving); repeat the flag to "
        "require several at once (--state charging --state parked)",
    )
    date_group.add_argument(
        "--label",
        metavar="SUBSTR",
        help="Only captures whose session/capture label contains SUBSTR (case-insensitive)",
    )
