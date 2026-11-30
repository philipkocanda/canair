"""Converting one legacy session to the UTC clock, and checking the result.

:func:`convert_session` writes a session that :func:`~canair.captures.utc_assess.assess_session`
found convertible: a ``start``, and for every stored time its offset from ``start``. Every other
field is carried over in place, and the session is never split. :func:`check_session`
recomputes each instant a second way before anything is written: from the legacy field, with
the zone's own conversion (``datetime.timestamp()`` of an aware time), where the conversion
uses offset arithmetic.

Belongs: one session's conversion and its self-check. Not here: the decision (``utc_assess``)
and files (``utc_store``).
Imports: ``captures.clock`` and ``captures.utc_assess``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime, tzinfo
from typing import Any

from canair.captures.clock import day_shape, format_start, parse_day, parse_offset_ms, parse_start
from canair.captures.utc_assess import MS_PER_MINUTE, Local, Passes, bounds, items, read_times

__all__ = ["check_session", "convert_session"]


def _renamed(item: Mapping[str, Any], at: Mapping[str, tuple[str, int]]) -> dict[str, Any]:
    """``item`` with each key of ``at`` replaced by its new name and offset, in place."""
    return {
        (at[key][0] if key in at else key): (at[key][1] if key in at else value)
        for key, value in item.items()
    }


def _convert_row(cap: Mapping[str, Any], ms: int | None, at, index: int) -> Mapping[str, Any]:
    """``cap`` with its ``time`` replaced by ``t_ms`` in place; an untimed one is unchanged."""
    return cap if ms is None else _renamed(cap, {"time": ("t_ms", at(ms, index))})


def convert_session(session: Mapping[str, Any], passes: Passes, zone: tzinfo) -> dict[str, Any]:
    """``session`` on the UTC clock: a ``start``, and an offset from it for every stored time.

    The session must have been assessed as ``convert`` with these ``passes``. Every other
    field is carried over unchanged, in place, and the session is not split.
    """
    day = parse_day(session.get("date"))
    if day is None:
        raise ValueError("a session to convert needs a plain date")
    times = read_times(session)
    shape = day_shape(day, zone)
    local = Local(day, zone)
    start = bounds(times, local, shape, passes)[0]
    repeated = shape.repeated

    def at(ms: int, index: int | None = None) -> int:
        fold = passes.fold(index) if ms // MS_PER_MINUTE in repeated else 0
        return local.instant(ms, fold) - start

    out: dict[str, Any] = {}
    for key, value in session.items():
        if key == "date":
            out["date"] = datetime.fromtimestamp(start // 1000, UTC).date().isoformat()
            out["start"] = format_start(start)
        elif key == "captures":
            out[key] = [
                _convert_row(cap, ms, at, k)
                for k, (cap, ms) in enumerate(zip(value, times.rows, strict=True))
            ]
        elif key == "state_spans" and isinstance(value, Mapping) and "spans" in value:
            spans = [
                _renamed(s, {"at": ("at_ms", at(ms))})
                for s, ms in zip(items(session, "state_spans", "spans"), times.spans, strict=True)
            ]
            out[key] = {**value, "spans": spans}
        elif key == "link_events" and isinstance(value, list):
            out[key] = [
                _renamed(
                    e,
                    {"at": ("at_ms", at(a))}
                    | ({"until": ("until_ms", at(u))} if u is not None else {}),
                )
                for e, (a, u) in zip(items(session, key), times.events, strict=True)
            ]
        elif key == "actuations" and isinstance(value, list):
            out[key] = [
                _renamed(e, {"at": ("at_ms", at(ms))})
                for e, ms in zip(items(session, key), times.acts, strict=True)
            ]
        else:
            out[key] = value
    return out


_CARRIED = frozenset({"date", "captures", "state_spans", "link_events", "actuations"})


def check_session(
    old: Mapping[str, Any], new: Mapping[str, Any], passes: Passes, zone: tzinfo
) -> list[str]:
    """What is wrong with ``new`` as the conversion of ``old``; an empty list when nothing.

    Every instant is recomputed here from the legacy fields with the zone's own conversion
    (``datetime.timestamp()`` of an aware time), not with the offset arithmetic that
    :func:`convert_session` uses, and compared with ``start`` plus the stored offset.
    """
    problems: list[str] = []
    day = parse_day(old.get("date"))
    start = parse_start(new.get("start"))
    if day is None or start is None:
        return ["the converted session has no readable start"]
    shape = day_shape(day, zone)

    if new.get("date") != datetime.fromtimestamp(start // 1000, UTC).date().isoformat():
        problems.append("date is not the UTC date of start")
    if {k: v for k, v in old.items() if k not in _CARRIED} != {
        k: v for k, v in new.items() if k not in _CARRIED | {"start"}
    }:
        problems.append("a field other than the times changed")

    def expected(ms: int, index: int | None = None) -> int:
        fold = passes.fold(index) if ms // MS_PER_MINUTE in shape.repeated else 0
        h, rest = divmod(ms, 3_600_000)
        m, rest = divmod(rest, MS_PER_MINUTE)
        s, milli = divmod(rest, 1000)
        wall = datetime(day.year, day.month, day.day, h, m, s, milli * 1000, tzinfo=zone, fold=fold)
        return round(wall.timestamp() * 1000)

    old_caps, new_caps = old.get("captures") or [], new.get("captures") or []
    if len(old_caps) != len(new_caps):
        return [*problems, f"{len(old_caps)} captures became {len(new_caps)}"]
    for k, (before, after) in enumerate(zip(old_caps, new_caps, strict=True)):
        if before.get("time") is None:
            if before != after:
                problems.append(f"untimed capture {k} changed")
            continue
        offset = after.get("t_ms")
        want = expected(int(parse_offset_ms(before["time"]) or 0), k)
        if type(offset) is not int or offset < 0 or start + offset != want:
            problems.append(f"capture {k}: {before['time']} is not the instant {start}+{offset}")
        elif list(_without(before, "time")) != list(_without(after, "t_ms")):
            problems.append(f"capture {k}: a field other than its time changed")
    for name, field in (
        ("state span", "at"),
        ("link event", "at"),
        ("link event", "until"),
        ("actuation", "at"),
    ):
        problems += _check_marks(old, new, name, field, expected, start)
    return problems


def _without(row: Mapping[str, Any], key: str) -> Iterator[tuple[str, Any]]:
    """The fields of ``row`` but ``key``, with their order."""
    return ((k, v) for k, v in row.items() if k != key)


def _check_marks(
    old: Mapping[str, Any],
    new: Mapping[str, Any],
    name: str,
    field: str,
    expected: Callable[..., int],
    start: int,
) -> list[str]:
    """The span, link-event or actuation times of ``new`` against ``old``'s, by position."""
    path = {
        "state span": ("state_spans", "spans"),
        "link event": ("link_events",),
        "actuation": ("actuations",),
    }[name]
    before, after = items(old, *path), items(new, *path)
    if len(before) != len(after):
        return [f"{len(before)} {name}s became {len(after)}"]
    found = []
    for k, (b, a) in enumerate(zip(before, after, strict=True)):
        if field not in b:
            continue
        got = a.get(f"{field}_ms")
        if (
            type(got) is not int
            or got < 0
            or start + got != expected(int(parse_offset_ms(b[field]) or 0))
        ):
            found.append(f"{name} {k}: {field} {b[field]} is not the instant {start}+{got}")
        elif field in a:
            found.append(f"{name} {k}: a legacy {field} is left")
    return found
