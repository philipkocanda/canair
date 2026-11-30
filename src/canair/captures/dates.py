#!/usr/bin/env python3
"""Shared date/state/label scoping helpers for capture-consuming commands.

Both ``canair captures`` and ``canair decode`` load capture entries and let the
user narrow them by session date (``--since``/``--until``/``--date``) and by a
session ``state`` (matched by token, widened by ``implies:``) or a substring
of its ``label``. The parsing/filtering logic is
identical, so it lives here and is imported by both to keep their scoping surface
consistent.

Entries are plain dicts; the helpers only read ``date``, ``state``, ``label``
and (for captures) ``session_label`` keys, so any capture-shaped dict works.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from canair.captures.clock import as_epoch_s, as_instant, parse_day, session_clock
from canair.captures.io import Window
from canair.captures.store import load_all_captures
from canair.profile.model import Profile
from canair.render import messages
from canair.render.clock import display_zone, format_epoch, system_zone_name, wall_epoch
from canair.states.selectors import state_matcher, unknown_state_tokens
from canair.states.vocabulary import allowed_states

# NOTE on the scope filters below: they are deliberately shape-agnostic. Each
# reads only a handful of keys (date/time/vehicle_states/label) and is applied
# both to full `CaptureEntry` rows and to the slimmer row
# `capture_store.load_pid_captures` reshapes to. The `_Row` type parameter keeps
# them honest *and* preserves the caller's row type through the filter, so a
# precisely-typed input doesn't degrade to `list[dict]` on the way out.

__all__ = [
    "Scope",
    "bound_epoch",
    "entry_date",
    "entry_datetime",
    "entry_day_text",
    "entry_epoch",
    "entry_offset",
    "entry_stamp_text",
    "entry_time_text",
    "filter_by_date_range",
    "filter_by_text",
    "note_legacy_sessions",
    "resolve_date_bounds",
    "resolve_scope_bounds",
    "scope_window",
    "time_text",
]


@dataclass(frozen=True)
class Scope:
    """The scope flags a command was given, as values (the CLI reads them off its parser).

    ``day`` is ``--date`` (a whole day), ``today`` shorthand for ``day=<today>``; ``last_sessions`` keeps
    only the most recent N recorded sessions in the rest of the scope.
    """

    since: date | datetime | None = None
    until: date | datetime | None = None
    day: date | None = None
    today: bool = False
    last_sessions: int | None = None
    state: str | Sequence[str] | None = None
    label: str | None = None


def _as_lower_datetime(x: date | datetime) -> datetime:
    """Normalize a bound to its earliest instant (date -> start of day)."""
    if isinstance(x, datetime):
        return x
    return datetime.combine(x, time.min)


def _as_upper_datetime(x: date | datetime) -> datetime:
    """Normalize a bound to its latest instant (date -> end of day, inclusive)."""
    if isinstance(x, datetime):
        return x
    return datetime.combine(x, time.max)


def entry_date(entry: Mapping[str, Any]) -> date | None:
    """Parse a capture entry's session ``date`` field, or None if absent/invalid.

    Tolerates a trailing suffix on same-day sessions (e.g. ``2026-04-17-b``) by
    falling back to the leading ``YYYY-MM-DD`` portion, so those captures still
    sort into the correct day when a date filter is active.
    """
    return parse_day(entry.get("date"))


def entry_epoch(entry: Mapping[str, Any]) -> float | None:
    """A capture entry's instant as POSIX epoch seconds, or ``None`` when it has no time.

    The loader puts it on each row (``epoch_s``, see :mod:`canair.captures.clock`). A row
    built by hand, with only a ``date`` and a ``time`` (or a ``start`` and a ``t_ms``), is
    read through the session clock.
    """
    if "epoch_s" in entry:
        return entry["epoch_s"]
    return session_clock(entry).row(entry)[1]


def entry_offset(entry: Mapping[str, Any]) -> float | None:
    """A capture entry's place on its session clock in ms, or ``None`` when it has no time.

    The loader puts it on each row (``t_ms``); a row built by hand is read through the clock.
    """
    if "t_ms" in entry:
        return entry["t_ms"]
    return session_clock(entry).row(entry)[0]


def entry_datetime(entry: Mapping[str, Any]) -> datetime | None:
    """A capture entry's instant as a UTC ``datetime``, or ``None`` if it has no usable time.

    This is the join key for time-aligned cross-signal analysis (``canair
    correlate``/``hunt`` and cross-ECU ``--corr``). Captures with no usable
    ``time`` — one-shot scan/probe/identity reads where a timestamp was never
    meaningful — return ``None`` and are dropped from time joins (but retained
    for value/state analysis). A view prints it through :mod:`canair.render.clock`.
    """
    return as_instant(entry_epoch(entry))


def time_text(epoch_s: float | None, *, ms: bool = True, missing: str = "") -> str:
    """A capture instant's time of day in the display zone (``HH:MM:SS.mmm``), or ``missing``."""
    return format_epoch(epoch_s, "%H:%M:%S", missing, ms=ms)


def entry_time_text(entry: Mapping[str, Any], *, ms: bool = True, missing: str = "") -> str:
    """A capture entry's time of day in the display zone (``HH:MM:SS.mmm``), or ``missing``."""
    return time_text(entry_epoch(entry), ms=ms, missing=missing)


def entry_day_text(entry: Mapping[str, Any]) -> str:
    """The display-zone date a capture entry was taken on, or its session date when untimed."""
    at = entry_epoch(entry)
    if at is None:
        return str(entry.get("date", ""))[:10]
    return format_epoch(at, "%Y-%m-%d")


def entry_stamp_text(entry: Mapping[str, Any], *, missing: str = "") -> str:
    """A capture entry's date and time in the display zone (``YYYY-MM-DD HH:MM:SS.mmm``).

    An untimed entry shows its session date, followed by ``missing`` when given.
    """
    at = entry_epoch(entry)
    if at is None:
        return f"{entry.get('date', '')} {missing}".strip()
    return format_epoch(at, "%Y-%m-%d %H:%M:%S", ms=True)


def bound_epoch(bound: date | datetime) -> tuple[float, float]:
    """The first and last epoch second a scope bound covers (a date covers its whole day).

    A date and a naive datetime are read in the display zone (:mod:`canair.render.clock`), as
    a typed ``--since`` is. An aware datetime (``--since ...Z``, a session start) is used as
    it is.
    """
    if isinstance(bound, datetime):
        at = _bound_epoch(bound)
        return at, at
    return _bound_epoch(_as_lower_datetime(bound)), _bound_epoch(_as_upper_datetime(bound))


def _bound_epoch(moment: datetime) -> float:
    """By the formula of :func:`~canair.captures.clock.as_epoch_s`, so a bound equal to a row's
    instant compares equal to it."""
    if moment.tzinfo is not None:
        return as_epoch_s(moment)
    return int(wall_epoch(moment.replace(microsecond=0))) + moment.microsecond / 1e6


def scope_window(since: date | datetime | None, until: date | datetime | None) -> Window | None:
    """The epoch seconds :func:`filter_by_date_range` keeps, to pass to a loader as ``window``.

    ``None`` when neither bound is given. Pass it only to a loader whose rows are then filtered
    by the same ``since`` and ``until``: the loader may leave out whole capture files.
    """
    if since is None and until is None:
        return None
    return (
        bound_epoch(since)[0] if since is not None else None,
        bound_epoch(until)[1] if until is not None else None,
    )


def _session_key(entry: Mapping[str, Any]) -> tuple[str, int]:
    """The recorded session an entry belongs to.

    Keyed by full path: a layered profile's base and overlay share date file names, and a
    bare name would fold their sessions together. A row built by hand with no file is keyed
    by its date.
    """
    where = entry.get("_path") or entry.get("file") or f"date:{entry.get('date', '')}"
    return (where, entry.get("_session_idx", 0))


def session_anchors(entries: Sequence[Mapping[str, Any]]) -> dict[tuple[str, int], datetime]:
    """Where each session sits on the timeline, to place the captures that have no time.

    A session with timed captures starts at its earliest one. A session with none (a scan,
    an identity read, an import) starts at its ``start`` when it has one. Without one (a
    legacy session) it is placed just after everything recorded before it in the same file,
    because a day's sessions are appended in the order they were recorded; the first session
    of a file with no earlier timed one starts at midnight of the display zone. Sessions without a
    usable date have no place and are left out. The anchors are UTC datetimes.
    """
    anchors = _session_anchor_epochs(entries)
    return {key: datetime.fromtimestamp(at, UTC) for key, at in anchors.items()}


_MICROSECOND = timedelta(microseconds=1)


def _session_anchor_epochs(entries: Sequence[Mapping[str, Any]]) -> dict[tuple[str, int], float]:
    """:func:`session_anchors` in epoch seconds."""
    first: dict[tuple[str, int], float] = {}
    last: dict[tuple[str, int], float] = {}
    day: dict[tuple[str, int], date] = {}
    opened: dict[tuple[str, int], float] = {}
    for e in entries:
        key = _session_key(e)
        d = entry_date(e)
        if d is None:
            continue
        if key not in day and e.get("session_start"):
            start = session_clock(e).epoch_s(0.0)
            if start is not None:
                opened[key] = start
        day.setdefault(key, d)
        at = entry_epoch(e)
        if at is not None:
            first[key] = min(first.get(key, at), at)
            last[key] = max(last.get(key, at), at)

    anchors: dict[tuple[str, int], float] = {}
    latest: dict[str, float] = {}
    for key in sorted(day):
        path = key[0]
        if key in first:
            anchors[key] = first[key]
            latest[path] = max(latest.get(path, last[key]), last[key])
        elif key in opened:
            anchors[key] = opened[key]
            latest[path] = max(latest.get(path, opened[key]), opened[key])
        else:
            after = latest.get(path)
            anchors[key] = (
                as_epoch_s(datetime.fromtimestamp(after, UTC) + _MICROSECOND)
                if after is not None
                else bound_epoch(day[key])[0]
            )
            latest[path] = anchors[key]
    return anchors


def filter_by_date_range[Row: Mapping[str, Any]](
    entries: list[Row],
    since: date | datetime | None = None,
    until: date | datetime | None = None,
) -> list[Row]:
    """Keep entries whose instant falls within ``[since, until]`` (inclusive).

    Either bound may be ``None`` (open-ended). A bound may be a ``date`` (a whole day of the
    display zone) or a ``datetime`` (a sub-day instant, down to microseconds); see
    :func:`bound_epoch`.

    A capture is in scope by its own instant, so a session that runs past midnight
    contributes its rows to both days. A capture with no usable timestamp is placed where
    its session starts (:func:`session_anchors`), so a session of scan or import rows is
    kept or dropped as a whole, like a timed one. An entry with no usable date has no place
    and is dropped.
    """
    if since is None and until is None:
        note_legacy_sessions(entries)
        return entries

    lo = bound_epoch(since)[0] if since is not None else None
    hi = bound_epoch(until)[1] if until is not None else None
    out = []
    anchors: dict[tuple[str, int], float] | None = None
    for e in entries:
        at = entry_epoch(e)
        if at is None:
            if anchors is None:
                anchors = _session_anchor_epochs(entries)
            at = anchors.get(_session_key(e))
            if at is None:
                continue
        if lo is not None and at < lo:
            continue
        if hi is not None and at > hi:
            continue
        out.append(e)
    note_legacy_sessions(out)
    return out


_noted_legacy: list[int] = []


def note_legacy_sessions(entries: Sequence[Mapping[str, Any]]) -> None:
    """Say once per process when the scope holds sessions on the legacy clock.

    A legacy session stores a local date and times with no zone, so a join reads them in this
    machine's zone, and an hour that zone repeats reads as its first pass. The UTC sessions
    have no such dependency.
    """
    if _noted_legacy:
        return
    legacy = {
        _session_key(e)
        for e in entries
        if not e.get("session_start") and e.get("epoch_s") is not None
    }
    if not legacy:
        return
    _noted_legacy.append(len(legacy))
    zone = system_zone_name() or "local time"
    messages.note(
        f"{len(legacy)} legacy capture session(s) in scope store local times with no zone: "
        f"joins read them in this machine's zone ({zone}). Convert them with "
        "`canair captures uds --convert-to-utc ZONE`."
    )


def filter_by_text[Row: Mapping[str, Any]](
    entries: list[Row],
    state: str | Sequence[str] | None = None,
    label: str | None = None,
    *,
    profile: Profile,
) -> list[Row]:
    """Keep entries whose ``vehicle_states``/``label`` match the selector.

    ``state`` is matched by *token* against the capture's resolved
    ``vehicle_states``, expanded through the profile's ``implies:`` hierarchy —
    see :func:`canair.states.selectors.state_matcher` for the alternative/conjunctive grammar. It
    reads the per-capture value that ``capture_store`` resolved from the
    session's ``state_spans``, so a session that charged and then drove no longer
    returns its driving captures under ``--state CHARGING``.

    ``label`` stays a case-insensitive substring, matched against both the
    session label (stored as ``session_label`` by ``captures`` and ``label`` by
    ``decode``) and any per-capture ``label``. Both filters are ANDed; ``None``
    means "don't filter on this field".
    """

    if not state and not label:
        return entries
    matches_state = state_matcher(state, profile=profile) if state else None
    l_needle = label.lower() if label else None
    out = []
    for e in entries:
        if matches_state is not None and not matches_state(e.get("vehicle_states")):
            continue
        if l_needle is not None:
            haystack = f"{e.get('session_label', '')} {e.get('label', '')}".lower()
            if l_needle not in haystack:
                continue
        out.append(e)
    return out


def resolve_date_bounds(
    scope: Scope,
) -> tuple[date | datetime | None, date | datetime | None, str | None]:
    """Resolve ``--date``/``--since``/``--until``/``--today`` into ``(since, until, error)``.

    ``--date`` is shorthand for an equal since/until pair (a whole day) and
    ``--today`` for ``--date <today>``; both are mutually exclusive with
    ``--since``/``--until``. ``--since``/``--until`` may each be a ``date`` or a
    ``datetime`` (see ``parse_iso_datetime``). Returns an error message string
    (for the caller to print and exit non-zero) instead of raising, or ``None``
    on success.
    """
    date_ = scope.day
    since = scope.since
    until = scope.until
    today = scope.today
    if today:
        if date_ or since or until:
            return None, None, "--today cannot be combined with --since/--until/--date"
        date_ = datetime.now(UTC).astimezone(display_zone()).date()
    if date_ and (since or until):
        return None, None, "--date cannot be combined with --since/--until"
    since = date_ or since
    until = date_ or until
    if since and until and bound_epoch(since)[0] > bound_epoch(until)[1]:
        return None, None, f"--since ({since}) is after --until ({until})"
    return since, until, None


def _session_starts(
    since: date | datetime | None,
    until: date | datetime | None,
    state: str | Sequence[str] | None,
    label: str | None,
    captures_dir: Path | None = None,
    *,
    profile: Profile,
) -> list[datetime]:
    """Start instant of each recorded session in scope, chronological.

    A session's start is where :func:`session_anchors` places it: its earliest capture
    timestamp, or, for a session of untimed captures only, just after the session recorded
    before it in the same file. Sessions with no usable date are skipped.
    """
    window = scope_window(since, until)
    entries = load_all_captures(captures_dir, window=window, profile=profile)
    entries = filter_by_date_range(entries, since, until)
    entries = filter_by_text(entries, state=state, label=label, profile=profile)
    return sorted(session_anchors(entries).values())


def resolve_scope_bounds(
    scope: Scope, captures_dir: Path | None = None, *, profile: Profile
) -> tuple[date | datetime | None, date | datetime | None, str | None]:
    """Resolve the full scope surface into ``(since, until, error)``.

    Extends :func:`resolve_date_bounds` (``--since``/``--until``/``--date``/
    ``--today``) with ``--last-sessions``/``--last-session``: the requested
    number of most-recent sessions (within any date/state/label scope) is turned
    into an effective ``since`` cutoff — the start of the Nth-from-last session —
    so every capture-consuming command inherits the behavior through its existing
    ``since`` plumbing.     ``--last-sessions`` is applied *after* the date/state/label
    scope, so ``--state driving --last-session`` means "the last driving session".

    Also emits a non-fatal stderr note for a ``--state`` token outside the
    profile's vocabulary. Since matching is by token, a typo can only ever match
    nothing, and silently returning an empty result reads as "no such captures"
    rather than "no such state". Every capture-consuming command routes its scope
    through here, so the note lands once for all of them.
    """
    since, until, err = resolve_date_bounds(scope)
    if err:
        return since, until, err
    state = scope.state
    if state:
        unknown = unknown_state_tokens(state, profile=profile)
        if unknown:
            messages.note(
                f"--state {', '.join(unknown)} not in this profile's state "
                f"vocabulary ({', '.join(sorted(allowed_states(profile=profile)))}) — nothing can match."
            )
    n = scope.last_sessions
    if n is not None and n < 1:
        return since, until, "--last-sessions needs a number of 1 or more"
    if n:
        label = scope.label
        starts = _session_starts(since, until, state, label, captures_dir, profile=profile)
        if starts:
            since = starts[-n] if n <= len(starts) else starts[0]
    return since, until, None
