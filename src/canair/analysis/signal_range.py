"""What the saved captures say about a signal's values, and what its definition says back.

:func:`capture_range` decodes one signal over every capture of its PID. The checks below read the
values a signal decoded and name the ways a definition can be quietly wrong: a value outside its
own ``min``/``max``, a value that never moves, a value that moves only between recordings, a value
that only rises, two signals that are one, and a byte read unsigned that is signed.

Each check takes plain series and returns :class:`Finding` records, so the command that lists
them (``canair coverage --health``) owns the loading and the printing. A finding states a fact
and a count. It does not say the definition is wrong: a counter that only rises is correct, and
the check only asks that the definition say so.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from canair.analysis.align import DEFAULT_SESSION_GAP_S, TimePoint
from canair.analysis.counters import split_sessions
from canair.analysis.stats import is_trend_only
from canair.captures.store import load_pid_captures
from canair.expression.decoding import decode_payload
from canair.profile.model import Profile
from canair.uds.byteindex import payload_to_wican_bytes


@dataclass(frozen=True)
class CaptureRange:
    """What a signal's expression decodes to across the PID's existing captures."""

    captures: int
    displays: list[str]
    values: list[float]
    error: str | None


def capture_range(ecu: str, pid: str, name: str, param: dict, *, profile: Profile) -> CaptureRange:
    """Decode ``param`` over every saved capture of the PID; no printing."""
    caps = load_pid_captures(ecu, pid, profile=profile)
    displays: list[str] = []
    values: list[float] = []
    err: str | None = None
    for cap in caps:
        try:
            wb = payload_to_wican_bytes(cap["payload"])
        except Exception:
            continue
        decoded = decode_payload(wb, {name: param}).get(name)
        if not decoded:
            continue
        if decoded.get("error"):
            err = decoded["error"]
            continue
        if decoded.get("display") is not None:
            if decoded["display"] not in displays:
                displays.append(decoded["display"])
        elif decoded.get("value") is not None:
            values.append(decoded["value"])
    return CaptureRange(len(caps), displays, values, err)


# Fewer rows than this say nothing about whether a signal moves.
MIN_ROWS = 20
# A session needs this many rows before "it never changed in the session" means something.
MIN_SESSION_ROWS = 5
MIN_SESSIONS = 3
# A signal with fewer pooled values is a flag, and a flag that holds in a recording is normal.
MIN_LEVELS = 4
# The share of sessions that must be flat for a signal to count as moving only between them.
FLAT_SESSION_SHARE = 0.9
# A signed reading is worth testing when it spans under this share of the unsigned span.
SIGNED_SPAN_SHARE = 0.5

# A name or unit that says the signal accumulates, so rising only is the definition at work.
_COUNTER_WORDS = re.compile(
    r"COUNT|ODOMETER|MILEAGE|CUMULATIVE|TOTAL|OPERATING|RUNTIME|HOURS|TRIP|ENERGY|DISTANCE|"
    r"TIME|DATE|SERIAL",
    re.IGNORECASE,
)
_BARE_BYTE = re.compile(r"^\s*B\d+\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class Finding:
    """One thing a signal's values say about its definition."""

    kind: str  # range | constant | session_level | monotonic | duplicate | signed
    detail: str
    data: dict[str, object] = field(default_factory=dict)


def _bound(raw: object) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        return float(str(raw))
    except ValueError:
        return None


def _num(x: float) -> str:
    return str(int(x)) if x == int(x) else f"{x:.4g}"


def range_finding(values: Sequence[float], param: Mapping) -> Finding | None:
    """Values outside the signal's declared ``min`` / ``max``."""
    lo, hi = _bound(param.get("min")), _bound(param.get("max"))
    if not values or (lo is None and hi is None):
        return None
    out = [v for v in values if (lo is not None and v < lo) or (hi is not None and v > hi)]
    if not out:
        return None
    declared = f"{param.get('min', '')}..{param.get('max', '')}"
    return Finding(
        "range",
        f"{len(out)} of {len(values)} value(s) outside {declared}: "
        f"observed {_num(min(values))} to {_num(max(values))}",
        {
            "outside": len(out),
            "n": len(values),
            "declared_min": lo,
            "declared_max": hi,
            "observed_min": min(values),
            "observed_max": max(values),
        },
    )


def constant_finding(values: Sequence[float]) -> Finding | None:
    """One value in every row: a dead signal, or one read from the wrong place."""
    if len(values) < MIN_ROWS or len(set(values)) != 1:
        return None
    return Finding(
        "constant", f"always {_num(values[0])} over {len(values)} rows", {"n": len(values)}
    )


def session_level_finding(points: Sequence[TimePoint]) -> Finding | None:
    """A value that holds still inside a recording and differs between recordings.

    That is a configuration or a calibration, or a signal read from a slow-changing field. Pooled
    over many recordings it passes for a variable one.
    """
    if len({tp.value for tp in points}) < MIN_LEVELS:
        return None
    ts = [tp.dt.timestamp() for tp in points]
    spans = [
        (a, b)
        for a, b in split_sessions(ts, gap_s=DEFAULT_SESSION_GAP_S)
        if b - a >= MIN_SESSION_ROWS
    ]
    if len(spans) < MIN_SESSIONS:
        return None
    flat = sum(1 for a, b in spans if len({tp.value for tp in points[a:b]}) == 1)
    if flat < FLAT_SESSION_SHARE * len(spans):
        return None
    return Finding(
        "session_level",
        f"holds one value inside {flat} of {len(spans)} recordings and changes between them",
        {"flat_sessions": flat, "sessions": len(spans)},
    )


def monotonic_finding(name: str, param: Mapping, values: Sequence[float]) -> Finding | None:
    """A value that only rises or only falls, under a name that does not say it accumulates."""
    if _COUNTER_WORDS.search(name) or _COUNTER_WORDS.search(str(param.get("unit") or "")):
        return None
    if not is_trend_only(list(values)):
        return None
    return Finding(
        "monotonic",
        f"only moves one way ({_num(values[0])} to {_num(values[-1])}); name it a counter or "
        "check the offset",
        {"first": values[0], "last": values[-1]},
    )


def duplicate_groups(series: Mapping[str, Sequence[TimePoint]]) -> list[list[str]]:
    """Signals of one PID that decode the same value in every capture, as groups of names."""
    seen: dict[tuple, list[str]] = {}
    for name, points in series.items():
        if len(points) < MIN_ROWS or len({tp.value for tp in points}) < 2:
            continue
        seen.setdefault(tuple((tp.dt, tp.value) for tp in points), []).append(name)
    return [names for names in seen.values() if len(names) > 1]


def is_bare_byte(param: Mapping) -> bool:
    """True for a signal read as one unsigned byte, ``Bnn``."""
    return bool(_BARE_BYTE.match(str(param.get("expression") or "")))


def signed_reading(series: Sequence[TimePoint]) -> list[TimePoint] | None:
    """The series read as a signed byte, or ``None`` when no sample reaches 128.

    A signed byte (a temperature below zero, a reverse speed) wraps to 255 as an unsigned
    one, which hides its link to anything that moves smoothly through zero.
    """
    if not any(tp.value >= 128 for tp in series):
        return None
    return [
        TimePoint(tp.dt, tp.value - 256 if tp.value >= 128 else tp.value, tp.hold_until)
        for tp in series
    ]


def reads_narrower_signed(series: Sequence[TimePoint]) -> list[TimePoint] | None:
    """The signed reading of a byte, when it is much tighter than the unsigned one.

    An unsigned byte that wraps (255 for -1) spans nearly its whole range with a few values at
    the top. Read signed, the same samples sit in a narrow band around zero.
    """
    signed = signed_reading(series)
    if signed is None:
        return None
    raw = [tp.value for tp in series]
    fixed = [tp.value for tp in signed]
    if max(fixed) - min(fixed) >= SIGNED_SPAN_SHARE * (max(raw) - min(raw)):
        return None
    return signed
