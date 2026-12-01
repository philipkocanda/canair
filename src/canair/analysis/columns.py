"""Signal series as columns: one clock per PID, one ``array('d')`` of values per signal.

The builders in :mod:`canair.analysis.cross_signal` return a ``list[TimePoint]`` per signal, which
costs about 117 bytes a sample once it is prepared. ``investigate --bits`` builds 11 million
samples that way. The builders here return the :class:`~canair.analysis.align.PreparedSeries`
that the joins read, straight from the frames a :class:`~canair.analysis.align.LoadedPid` already
holds. Every series of a PID that covers each of its rows shares the PID's one ``ts`` list and
one ``hold_ts`` list, so a signal costs 8 bytes a sample.

Each builder returns what ``prepare_series`` of its point-form twin returns: the same labels, the
same order, the same instants, values and holds. ``tests/analysis/test_columns.py`` holds that
equality, and it is what lets a command move between the two forms with byte-identical output.
The point forms stay for the commands that still read points (a reference, ``--per-session``,
``--lag-scan``, ``coverage``).

A series shares its lists with the other series of its PID, so a consumer must never change
``ts``, ``values`` or ``hold_ts`` in place.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass
from operator import itemgetter

from canair.analysis.align import LoadedPid, PreparedSeries
from canair.analysis.fill import FillPolicy
from canair.expression import evaluate_expression
from canair.uds.byteindex import wican_to_isotp

__all__ = [
    "PidClock",
    "bit_columns",
    "byte_columns",
    "param_columns",
    "pid_clock",
    "signed_column",
]


@dataclass(frozen=True)
class PidClock:
    """A PID's timed rows in time order: the clock every column of the PID is read against.

    ``holds`` is each row's ``hold_until`` (``None`` for a point sample), and ``hold_ts`` its
    prepared form, or ``None`` when no row holds. A column that covers every row uses ``ts`` and
    ``hold_ts`` as they are.
    """

    ts: list[float]
    holds: list[float | None]
    hold_ts: list[float] | None
    frames: list[bytes]

    def series(self, values: array, rows: list[int] | None) -> PreparedSeries:
        """``values`` as a series over every row, or over ``rows`` (positions in ``ts``)."""
        if rows is None:
            return PreparedSeries(self.ts, values, self.hold_ts)
        ts = [self.ts[i] for i in rows]
        return PreparedSeries(ts, values, _hold_ts(ts, [self.holds[i] for i in rows]))


def _hold_ts(ts: list[float], holds: list[float | None]) -> list[float] | None:
    # The rule of prepare_series: no vector when no sample holds, else a held sample's end.
    if all(h is None for h in holds):
        return None
    return [t if h is None else h for t, h in zip(ts, holds, strict=True)]


def pid_clock(loaded: LoadedPid, fill: FillPolicy | None) -> PidClock:
    """The clock of ``loaded`` under ``fill``, sorted the way ``prepare_series`` sorts."""
    timed = loaded.timed_frames()
    holds = loaded.timed_holds(fill)
    order = sorted(range(len(timed)), key=lambda i: timed[i][0])  # stable, as sorted() is
    if order != list(range(len(timed))):
        timed = [timed[i] for i in order]
        holds = [holds[i] for i in order]
    ts = [t for t, _fr in timed]
    return PidClock(ts, holds, _hold_ts(ts, holds), [fr for _t, fr in timed])


def _frame_column(clock: PidClock, offset: int) -> tuple[list[int], list[int] | None]:
    """The byte at ``offset`` of every frame long enough, and the rows they came from.

    The rows are ``None`` when every frame is long enough, so the column shares the clock.
    """
    frames = clock.frames
    if all(offset < len(fr) for fr in frames):
        return list(map(itemgetter(offset), frames)), None
    rows = [i for i, fr in enumerate(frames) if offset < len(fr)]
    return [frames[i][offset] for i in rows], rows


def byte_columns(
    loaded: LoadedPid,
    *,
    min_distinct: int = 4,
    skip_pci: bool = True,
    fill: FillPolicy | None = None,
) -> dict[str, PreparedSeries]:
    """Column form of :func:`canair.analysis.cross_signal.build_byte_series`."""
    clock = pid_clock(loaded, fill)
    max_len = max((len(fr) for fr in clock.frames), default=0)
    out: dict[str, PreparedSeries] = {}
    for bn in range(max_len):
        if skip_pci and wican_to_isotp(bn) is None:
            continue
        col, rows = _frame_column(clock, bn)
        if len(set(col)) < min_distinct:
            continue
        out[f"{loaded.ecu}:{loaded.pid}:B{bn}"] = clock.series(array("d", col), rows)
    return out


def bit_columns(
    loaded: LoadedPid, *, skip_pci: bool = True, fill: FillPolicy | None = None
) -> dict[str, PreparedSeries]:
    """Column form of :func:`canair.analysis.cross_signal.build_bit_series`."""
    clock = pid_clock(loaded, fill)
    max_len = max((len(fr) for fr in clock.frames), default=0)
    out: dict[str, PreparedSeries] = {}
    for off in range(max_len):
        if skip_pci and wican_to_isotp(off) is None:
            continue
        col, rows = _frame_column(clock, off)
        for k in range(8):
            bits = [(b >> k) & 1 for b in col]
            if len(set(bits)) >= 2:
                out[f"{loaded.ecu}:{loaded.pid}:B{off}:{k}"] = clock.series(array("d", bits), rows)
    return out


def param_columns(
    loaded: LoadedPid, parameters: dict, *, fill: FillPolicy | None = None
) -> dict[str, PreparedSeries]:
    """Column form of :func:`canair.analysis.cross_signal.build_param_series`.

    A signal's expression is resolved as :func:`canair.analysis.align.extract_series` resolves
    it, and a row whose expression raises or yields no number is left out of that signal.
    """
    clock = pid_clock(loaded, fill)
    by_upper = {name.upper(): pdef for name, pdef in reversed(parameters.items())}
    out: dict[str, PreparedSeries] = {}
    for name, pdef in parameters.items():
        if not pdef.get("expression"):
            continue
        expr = by_upper[name.upper()].get("expression", "") or name
        values = array("d")
        rows: list[int] = []
        for i, frame in enumerate(clock.frames):
            try:
                val = evaluate_expression(expr, frame)
            except Exception:
                continue
            if isinstance(val, (int, float)):
                values.append(float(val))
                rows.append(i)
        if rows:
            full = len(rows) == len(clock.frames)
            out[f"{loaded.ecu}:{loaded.pid}:{name}"] = clock.series(values, None if full else rows)
    return out


def signed_column(series: PreparedSeries) -> PreparedSeries | None:
    """Column form of :func:`canair.analysis.signal_range.signed_reading`."""
    if not any(v >= 128 for v in series.values):
        return None
    values = array("d", [v - 256 if v >= 128 else v for v in series.values])
    return PreparedSeries(series.ts, values, series.hold_ts)
