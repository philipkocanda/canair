#!/usr/bin/env python3
"""Validity intervals for run-length (``keep:changes``) capture data.

``canair monitor --save --keep-changes`` (the default until keep-all replaced
it, so much of the history is recorded this way) stores a payload only when it
*differs from the immediately preceding one* for that PID. A stored row is then a
**run-length segment**, not a sample. Its value is known to hold until the next
stored row for that PID.

The time-aligned joins (``align``/``correlate``/``hunt``/``investigate``) treated
every stored row as a point sample, so a signal that legitimately did not change
had nothing to attach to and the reference row was silently dropped. Measured on
the bundled profile: aligning IGPM ``CHARGE_PORT_LOCK`` (known with certainty for
a whole 3 h charge, in which it changed exactly twice) against BMS ``SOC_BMS``
joined 5 of 2016 rows — a 99.75 % loss of a window that was never unknown. See
``plans/2026-08-05-run-length-forward-fill-joins.md``.

This module owns the fix, and deliberately owns *only* the policy half of it: it
turns capture rows into one derived quantity per row — **``hold_until``**, the
instant a stored value stops being known — which the join primitives then consult
as a fallback. Everything that needs provenance (the session's ``keep_mode``, the
session identity, the session's end, its disconnects) is decided here, once, while the
capture rows are still adjacent; :mod:`canair.analysis.align` stays pure mechanism and never
learns what a keep mode is.

It also holds what a report says about a join's rows once they exist: the time offsets
(:class:`JoinTiming`) and the runs of pairs that disagree most (:class:`JoinedPair`,
:func:`outlier_runs`, used by ``decode --corr --outliers``).

Pure inspection over already-loaded capture entries: no I/O, and no canair imports
beyond the capture row helpers, so any layer may depend on it.
"""

from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal, get_args

from canair.captures import io as capture_io
from canair.captures.clock import session_clock, wall_shifted_epoch
from canair.captures.dates import entry_epoch
from canair.captures.keepmode import KEEP_CHANGES, KEEP_UNIQUE, scope_is_keep_unique
from canair.captures.link_events import gap_intervals
from canair.captures.store import load_all_captures
from canair.captures.types import CaptureEntry
from canair.profile.model import Profile

__all__ = [
    "FILL_AUTO",
    "FILL_HOLD",
    "FILL_MODES",
    "FILL_NONE",
    "FORCED_HOLD_WARNING",
    "FillMode",
    "FillPolicy",
    "SessionKey",
    "forced_hold_warning",
    "format_hold_duration",
    "hold_until_vector",
    "load_with_session_ends",
    "next_gap_starts",
    "parse_fill_mode",
    "session_end_times",
    "session_key",
]

# How a run-length value may be carried forward onto a reference instant it has no
# stored sample at.
#
# ``auto`` is the default because dropping the row is a data-loss bug rather than a
# conservative choice, but it fills only what it can defend: a row whose session
# recorded ``keep_mode: changes``, where the *absence* of a later row is itself the
# evidence that the value did not change. ``hold`` is the escape hatch for data
# whose provenance is unrecorded (a legacy session, or ``keep:all``, both of which
# store no keep mode) — the user asserting run-length semantics the file can't
# prove. ``none`` restores strict point semantics, for comparing against a
# pre-fill result.
FillMode = Literal["auto", "hold", "none"]
FILL_MODES: tuple[FillMode, ...] = get_args(FillMode)

FILL_AUTO: FillMode = "auto"
FILL_HOLD: FillMode = "hold"
FILL_NONE: FillMode = "none"

# ``(file, session index)`` — the canonical session identity, same key
# ``capture_dates``/``captures`` use. A value is never carried across it: the ECU
# may have changed unobserved between two recordings.
SessionKey = tuple[str, int]


def parse_fill_mode(value: object) -> FillMode:
    """Narrow an untrusted value to a :data:`FillMode`, defaulting to ``auto``."""
    for mode in FILL_MODES:
        if value == mode:
            return mode
    return FILL_AUTO


@dataclass(frozen=True)
class FillPolicy:
    """Whether and how far a stored value may be carried forward.

    Frozen (and therefore hashable) so a :class:`~canair.analysis.align.LoadedPid` can
    memoise its hold vector per policy — ``investigate --bits`` builds hundreds of
    series over one PID and must not recompute it per series.
    """

    mode: FillMode = FILL_AUTO
    max_hold_s: float | None = None

    @property
    def enabled(self) -> bool:
        return self.mode != FILL_NONE

    def allows(self, entry: CaptureEntry) -> bool:
        """True when ``entry``'s stored value may be held past its own timestamp.

        Under ``auto`` this is a *per-row* test, not a per-scope one: a scope
        spanning a run-length session and a ``keep:unique`` one fills only the rows
        it may, instead of the whole scope degrading to the weakest provenance.
        """
        if self.mode == FILL_NONE:
            return False
        if self.mode == FILL_HOLD:
            return True
        return str(entry.get("keep_mode") or "") == KEEP_CHANGES


def session_key(entry: CaptureEntry) -> SessionKey:
    """``entry``'s owning session identity."""
    return (str(entry.get("file", "")), int(entry.get("_session_idx", -1)))


def session_end_times(entries: Iterable[CaptureEntry]) -> dict[SessionKey, float]:
    """The last instant (epoch seconds) seen in each session, across *every* PID it recorded.

    The closing bound for a session's final run: the value is known to have held
    at least as long as the recording continued, and no longer. Deliberately
    computed over all of a session's captures rather than one PID's — a PID whose
    own last capture is early in the session was still being polled after it (the
    absence of a later row is what proves the value held), so its own last
    timestamp would close the run far too early.
    """
    ends: dict[SessionKey, float] = {}
    for e in entries:
        at = entry_epoch(e)
        if at is None:
            continue
        key = session_key(e)
        prev = ends.get(key)
        if prev is None or at > prev:
            ends[key] = at
    return ends


def load_with_session_ends(
    captures_dir: Path | None,
    pairs: Iterable[tuple[str, str]],
    *,
    window: capture_io.Window | None = None,
    profile: Profile,
) -> tuple[list[CaptureEntry], dict[SessionKey, float]]:
    """The rows of ``pairs`` and, from the same read, where every session ends.

    :func:`session_end_times` over the rows of a few PIDs would close each run at that
    PID's own last capture, which is too early (see there). The loader drops every other
    row, so it reports each session's last timestamp while it still holds them: over the
    whole session, whatever the scope filters later keep. A filtered scope can only close
    a run later than before, and never inside the scope, so no join changes. ``window`` is the
    loader's (:func:`canair.captures.store.load_all_captures`): the caller filters by it.
    """
    ends: dict[SessionKey, float] = {}

    def note_end(path: Path, index: int, session: Mapping[str, Any]) -> None:
        clock = session_clock(session)
        captures = capture_io.session_captures(session, path, index)
        times = (clock.row(c)[1] for c in captures)
        last = max((at for at in times if at is not None), default=None)
        if last is not None:
            ends[(path.name, index)] = last

    rows = load_all_captures(
        captures_dir, pairs=list(pairs), on_session=note_end, window=window, profile=profile
    )
    return rows, ends


def hold_until_vector(
    entries: Sequence[CaptureEntry],
    dts: Sequence[float],
    *,
    session_ends: dict[SessionKey, float],
    policy: FillPolicy,
    respect_gaps: bool = True,
) -> list[float | None]:
    """When each row's value stops being known, aligned with ``entries``/``dts``.

    ``entries`` and ``dts`` (epoch seconds) are parallel: the caller has already decoded and
    dropped untimed rows, so the instants are non-optional and need not be re-derived.
    Returns a same-length list of epoch seconds where ``None`` means "point sample" —
    not eligible for filling, or with nothing to fill into.

    The window is ``min(next capture of this PID in the same session, that
    session's end, the next recorded gap covering its ECU/PID, this row's timestamp +
    max_hold_s)``. A gap (:mod:`canair.captures.link_events`: a disconnect, a pause,
    the ECU falling silent, the PID taken out of the poll set) bounds it because
    nothing was gathered during one: under ``keep:changes`` the absence of a row there
    is no evidence that the value held. ``respect_gaps=False`` leaves gaps out, which
    is how a report counts the carries they stopped. Rows are visited in time
    order to find each one's successor, but the result is returned in **input
    order** so a caller can zip it against an unsorted frame list.
    """
    n = len(entries)
    holds: list[float | None] = [None] * n
    if not policy.enabled or n == 0:
        return holds

    # Close each row at the next row of the *same session*: walking in time order,
    # the row currently open for a session is closed by the next one to arrive.
    open_row: dict[SessionKey, int] = {}
    for i in sorted(range(n), key=lambda i: dts[i]):
        key = session_key(entries[i])
        prev = open_row.get(key)
        if prev is not None:
            holds[prev] = dts[i]
        open_row[key] = i
    for key, i in open_row.items():
        holds[i] = session_ends.get(key)

    cuts = next_gap_starts(entries, dts) if respect_gaps else [None] * n
    cap = timedelta(seconds=policy.max_hold_s) if policy.max_hold_s else None
    for i in range(n):
        if not policy.allows(entries[i]):
            holds[i] = None
            continue
        until = holds[i]
        cut = cuts[i]
        if cut is not None and (until is None or cut < until):
            until = cut
        if cap is not None:
            capped = wall_shifted_epoch(dts[i], cap)
            if until is None or capped < until:
                until = capped
        # A run with no width carries nothing (the session ended on this row).
        holds[i] = until if until is not None and until > dts[i] else None
    return holds


def next_gap_starts(entries: Sequence[CaptureEntry], dts: Sequence[float]) -> list[float | None]:
    """For each row, the start of the first gap covering it at or after its timestamp.

    Parallel to ``entries``/``dts``. A gap covers a row when it is one of the row's own
    session's link events and is unscoped, or scoped to the row's ECU (and PID).
    """
    cache: dict[tuple[SessionKey, str, str], list[float]] = {}
    out: list[float | None] = []
    for entry, dt in zip(entries, dts, strict=True):
        events = entry.get("session_link_events") or []
        if not events:
            out.append(None)
            continue
        rx = str(entry.get("ecu_addr") or "")
        pid = str(entry.get("pid") or "")
        key = (session_key(entry), rx, pid)
        starts = cache.get(key)
        if starts is None:
            clock = session_clock(entry)
            starts = []
            for start, _end in gap_intervals(events, rx or None, pid or None):
                at = clock.epoch_s(start)
                if at is not None:
                    starts.append(at)
            cache[key] = starts
        idx = bisect_left(starts, dt)
        out.append(starts[idx] if idx < len(starts) else None)
    return out


@dataclass(frozen=True)
class JoinTiming:
    """How far apart in time the two samples of each joined row sit.

    ``--join-tol`` bounds a strict nearest join, so a row beyond it can only be a held one:
    forward fill takes the last stored value when nothing lies within the tolerance. The
    median says how skewed the typical row is, the held count how many rows are reconstructed.
    """

    n: int
    n_held: int
    median_dt_s: float
    max_dt_s: float

    def as_json(self) -> dict[str, float | int]:
        return {
            "n": self.n,
            "n_held": self.n_held,
            "median_dt_s": round(self.median_dt_s, 3),
            "max_dt_s": round(self.max_dt_s, 3),
        }


def join_timing(
    ref_ts: Sequence[float],
    cand_ts: Sequence[float],
    ref_idx: Sequence[int],
    cand_idx: Sequence[int],
    tol_s: float,
) -> JoinTiming:
    """Time offsets of a join given as the index lists of :func:`canair.analysis.align.join_indices`."""
    gaps = sorted(abs(ref_ts[k] - cand_ts[j]) for k, j in zip(ref_idx, cand_idx, strict=True))
    if not gaps:
        return JoinTiming(0, 0, 0.0, 0.0)
    mid = len(gaps) // 2
    median = gaps[mid] if len(gaps) % 2 else (gaps[mid - 1] + gaps[mid]) / 2
    return JoinTiming(len(gaps), sum(1 for g in gaps if g > tol_s), median, gaps[-1])


@dataclass(frozen=True)
class JoinedPair:
    """One joined row: the reference value ``x`` and the signal's value ``y``.

    ``ts`` is the row's instant in epoch seconds (None for an untimed capture). ``dt_s`` is the
    distance in time between the two samples, 0 when both come from one payload.
    """

    ts: float | None
    x: float
    y: float
    dt_s: float = 0.0


@dataclass(frozen=True)
class Outlier:
    """A run of reads that hold one pair, ranked by how far ``y`` is from where ``x`` puts it.

    A frozen record is read many times, so one pair repeats in a run of reads. The run counts
    as one disagreement, with the number of reads it spans.
    """

    pair: JoinedPair
    error: float
    reads: int


def outlier_runs(
    pairs: Sequence[JoinedPair], *, fit: tuple[float, float] | None = None
) -> list[Outlier]:
    """The runs of equal pairs, in time order, each with its error.

    The error is ``|y-x|``, or with ``fit=(slope, intercept)`` the distance of ``y`` from
    ``slope*x + intercept``. A run is consecutive pairs, in time order, with equal ``x`` and ``y``.
    """
    ordered = sorted(pairs, key=lambda p: math.inf if p.ts is None else p.ts)
    runs: list[Outlier] = []
    for pair in ordered:
        if runs and (runs[-1].pair.x, runs[-1].pair.y) == (pair.x, pair.y):
            last = runs[-1]
            runs[-1] = Outlier(last.pair, last.error, last.reads + 1)
            continue
        expected = pair.x if fit is None else fit[0] * pair.x + fit[1]
        runs.append(Outlier(pair, abs(pair.y - expected), 1))
    return runs


def largest_outliers(runs: Sequence[Outlier], limit: int) -> list[Outlier]:
    """The ``limit`` runs with the largest error, largest first (the earlier run on a tie)."""
    return sorted(runs, key=lambda o: -o.error)[: max(limit, 0)]


def format_hold_duration(seconds: float) -> str:
    """A carry length a reader can judge at a glance (``12s`` / ``4m`` / ``2h58m``).

    How *far* a value was held is what separates a defensible fill from a
    suspicious one, so every command that reports a fill count reports this too —
    from one shared spelling, so the units can't differ between reports.
    """
    total = round(seconds)
    if total < 60:
        return f"{total}s"
    if total < 3600:
        return f"{total // 60}m"
    return f"{total // 3600}h{(total % 3600) // 60:02d}m"


# Raised when ``--fill hold`` is forced onto ``keep:unique`` data.
#
# ``keep:unique`` dedup is *global*, so a return to any previously-seen value was
# never stored: the run structure is genuinely lost and a stored row's value is not
# known to have held until the next one. ``auto`` therefore never fills such a row;
# ``--fill hold`` overrides that, which is the user's call to make — but loudly,
# since the reconstructed segments may be fiction.
FORCED_HOLD_WARNING = (
    f"warning: --fill hold is carrying values forward across keep:{KEEP_UNIQUE} "
    "sessions — global dedup discarded return-to-previous transitions, so a stored "
    "row's value is not known to have held until the next one. The filled segments "
    "may be fiction; prefer --fill auto (or re-record: the default keep-all keeps every poll)."
)


def forced_hold_warning(entries: Iterable[CaptureEntry], policy: FillPolicy) -> str | None:
    """:data:`FORCED_HOLD_WARNING` when ``policy`` forces a hold over unfillable data.

    For a caller that already knows its scope's keep modes, compare against
    :data:`FILL_HOLD` and use the constant directly.
    """
    if policy.mode != FILL_HOLD or not scope_is_keep_unique(entries):
        return None
    return FORCED_HOLD_WARNING
