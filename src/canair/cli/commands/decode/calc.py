#!/usr/bin/env python3
"""Analysis/series math for ``canair decode`` (extracted from decode.py).

These helpers operate on decode's ``all_results`` shape — a list of
``{capture, decoded, error}`` dicts — turning decoded parameter values into the
plain/time-stamped series the correlation, mirror, and stats views consume. They
are the decode-shaped glue over the generic primitives in ``canair.analysis.align`` /
``canair.analysis.stats`` / ``canair.analysis.cross_signal``; keeping them here leaves decode.py as
argparse + orchestration and lets the renderers (``decode.render``) stay pure
presentation.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

from canair.analysis.align import (
    SignalRef,
    TimePoint,
    extract_series,
    join_indices,
    load_signal_captures,
    prepare_series,
)
from canair.analysis.cross_signal import ref_unit_for
from canair.analysis.fill import (
    FillPolicy,
    JoinedPair,
    Outlier,
    largest_outliers,
    outlier_runs,
)
from canair.analysis.mirrors import (
    DEFAULT_MIRROR_MATCH,
    byte_owns_bit,
    find_column_mirrors,
    frame_columns,
)
from canair.analysis.stats import correlation, linear_fit, mean
from canair.captures.dates import entry_epoch
from canair.cli.profile_context import active
from canair.ecus.pids import build_ecu_index, load_pids
from canair.expression.inspect_bytes import apply_transform
from canair.render.clock import iso_utc
from canair.uds.byteindex import payload_to_wican_bytes


def _series(all_results: list[dict], name: str) -> list[float]:
    """Decoded values for one param across captures (capture order, None dropped)."""
    return [
        r["decoded"][name]["value"]
        for r in all_results
        if name in r["decoded"] and r["decoded"][name].get("value") is not None
    ]


def _paired(all_results: list[dict], ref: str, name: str) -> tuple[list[float], list[float]]:
    """Time-aligned (ref, name) value pairs across captures where both are present."""
    xs: list[float] = []
    ys: list[float] = []
    for r in all_results:
        d = r["decoded"]
        rv = d.get(ref, {}).get("value")
        pv = d.get(name, {}).get("value")
        if rv is not None and pv is not None:
            xs.append(rv)
            ys.append(pv)
    return xs, ys


def _paired_timed(all_results: list[dict], ref: str, name: str) -> tuple[list[float], list[float]]:
    """Like :func:`_paired` but ordered by capture timestamp.

    Needed for order-sensitive reference transforms (``delta``/``cumsum``): the
    capture-list order is not guaranteed to be chronological (recovered journals,
    edits), so a positional pairing would corrupt a rate. Undated captures sort
    last so they never split a dated run.
    """
    triples: list[tuple[float, float, float]] = []
    for r in all_results:
        d = r["decoded"]
        rv = d.get(ref, {}).get("value")
        pv = d.get(name, {}).get("value")
        if rv is None or pv is None:
            continue
        at = entry_epoch(r.get("capture") or {})
        triples.append((math.inf if at is None else at, rv, pv))
    triples.sort(key=lambda t: t[0])
    return [t[1] for t in triples], [t[2] for t in triples]


def _local_series(all_results: list[dict], name: str) -> list:
    """A time-stamped series (list[TimePoint]) for one local param.

    Used to time-align local params against a cross-signal reference on a
    different ECU/PID. Captures with no usable ``datetime`` are dropped.
    """
    out = []
    for r in all_results:
        v = r["decoded"].get(name, {}).get("value")
        if v is None:
            continue
        at = entry_epoch(r["capture"])
        if at is None:
            continue
        out.append(TimePoint(at, float(v)))
    return out


def load_cross_ref_series(ref: str, *, scope: dict, tol_s: float, fill: FillPolicy | None = None):
    """Load an external ``ECU:PID:PARAM|EXPR`` reference as a TimePoint series.

    Returns ``(series, resolved_label)`` or raises ``ValueError`` with a clean
    message. Applies the same date/state/label scope as the local decode so the
    reference is drawn from the same drive/window, and the same ``fill`` policy so a
    run-length reference can be carried onto the local captures' instants.
    """

    sref = SignalRef.parse(ref)
    loaded = load_signal_captures(
        [(sref.ecu, sref.pid)],
        since=scope.get("since"),
        until=scope.get("until"),
        state=scope.get("state"),
        label=scope.get("label"),
        profile=active(),
    )
    lp = loaded[(sref.ecu.upper(), sref.pid.upper())]
    if not lp.captures:
        raise ValueError(
            f"no timed captures for reference {sref.ecu}:{sref.pid} in scope"
            + (f" ({lp.n_no_time} untimed skipped)" if lp.n_no_time else "")
        )
    # Resolve a defined param name to its expression when possible.
    params: dict = {}
    ecu_index = build_ecu_index(load_pids(profile=active()))
    ecu_pids = ecu_index.get(sref.ecu.upper(), {}).get("pids", {})
    if sref.pid.upper() in ecu_pids:
        params = ecu_pids[sref.pid.upper()]["parameters"]
    series = extract_series(lp, sref.name_or_expr, parameters=params, fill=fill)
    if not series:
        raise ValueError(f"reference {sref.label} decoded no numeric values in scope")
    return series, sref.label


def axis_group_keys(
    all_results: list[dict],
    axis_spec: str,
    *,
    scope: dict,
    tol_s: float,
    fill: FillPolicy | None = None,
) -> tuple[dict[int, str | None], str]:
    """Map each result to a group key from a cross-signal ``ECU:PID:PARAM`` axis.

    The generalization of ``--discriminate state`` to an arbitrary signal: load
    the axis series (same scope as the local decode), nearest-join it onto each
    capture within ``tol_s``, and discretize its value into a group label. Returns
    ``(keys_by_id, axis_label)`` where ``keys_by_id[id(result)]`` is the group key
    (or ``None`` when no axis sample lands within tolerance).

    Raises ``ValueError`` when the axis can't be built, aligns to nothing, or is
    too high-cardinality to be a sensible grouping (``--discriminate`` wants an
    enum/flag/mode axis, not a continuous analog).
    """

    series, label = load_cross_ref_series(axis_spec, scope=scope, tol_s=tol_s, fill=fill)
    axis = prepare_series(series)

    # Nearest-join the axis onto the captures' own clock. The captures arrive in
    # file order, so sort a *view* of them for the join and scatter the results back
    # by identity — the shared join primitive requires a sorted reference, and
    # reusing it is what keeps this axis honouring the same tie-breaking (and
    # forward-fill) rule as every other join.
    timed: list[tuple[float, dict]] = []
    for r in all_results:
        at = entry_epoch(r["capture"])
        if at is not None:
            timed.append((at, r))
    timed.sort(key=lambda t: t[0])

    keys: dict[int, str | None] = {id(r): None for r in all_results}
    ref_idx, cand_idx = join_indices([t for t, _ in timed], axis.ts, tol_s, axis.hold_ts)
    for k, j in zip(ref_idx, cand_idx, strict=True):
        v = axis.values[j]
        keys[id(timed[k][1])] = str(int(v)) if float(v).is_integer() else f"{v:.3f}"

    distinct = {k for k in keys.values() if k is not None}
    if not distinct:
        raise ValueError(f"axis {label} aligned to no captures in scope (join ≤{tol_s}s)")
    if len(distinct) > 12:
        raise ValueError(
            f"axis {label} has {len(distinct)} distinct values in scope; --discriminate "
            "expects a low-cardinality enum/flag/mode axis (or use 'state')"
        )
    return keys, label


def find_mirrors(
    all_results: list[dict],
    *,
    bits: bool = False,
    min_fraction: float = DEFAULT_MIRROR_MATCH,
    allow_offset: bool = False,
):
    """Byte/bit positions on this PID that mirror each other — redundant signals.

    Extracts each capture's reconstructed WiCAN frame from decode's
    ``all_results`` and delegates to the generic matcher in
    :mod:`canair.analysis.mirrors`. Rows are aligned by capture index (all the frames come
    from the same captures), so no timestamp join is involved — the intra-PID
    counterpart of ``correlate --find-mirrors``.
    """

    frames: list[bytes] = []
    for r in all_results:
        cap = r["capture"]
        try:
            frames.append(payload_to_wican_bytes(cap["payload"]))
        except Exception:
            continue
    return find_column_mirrors(
        frame_columns(frames, bits=bits),
        min_fraction=min_fraction,
        allow_offset=allow_offset,
        same_source=byte_owns_bit,
    )


def _transform_series(series: list[TimePoint], mode: str) -> list[TimePoint]:
    """Apply a POST_TRANSFORMS mode to a TimePoint series (preserving times)."""
    vals = apply_transform([tp.value for tp in series], mode)
    return [TimePoint(tp.ts, v) for tp, v in zip(series, vals, strict=True)]


# ---------------------------------------------------------------------------
# ``--corr``: each signal's joined pairs, with the fit and the error
# ---------------------------------------------------------------------------
def join_pairs(
    ref: Sequence[TimePoint], cand: Sequence[TimePoint], tol_s: float
) -> list[JoinedPair]:
    """The rows of the nearest-timestamp join of ``cand`` onto ``ref``, in time order.

    The same join as :func:`canair.analysis.align.join_nearest`, keeping the instants.
    """
    if not ref or not cand:
        return []
    ref_s, cand_s = prepare_series(list(ref)), prepare_series(list(cand))
    ref_idx, cand_idx = join_indices(ref_s.ts, cand_s.ts, tol_s, cand_s.hold_ts)
    return [
        JoinedPair(ref_s.ts[k], ref_s.values[k], cand_s.values[j], abs(ref_s.ts[k] - cand_s.ts[j]))
        for k, j in zip(ref_idx, cand_idx, strict=True)
    ]


def join_held_pairs(
    signal: Sequence[TimePoint], reference: Sequence[TimePoint], tol_s: float
) -> list[JoinedPair]:
    """Each row of ``signal`` paired with the reference as it stood then, in time order.

    :func:`join_pairs` takes its rows from the reference. Here the signal's own rows drive the
    join, so a reference that has not caught up (a held value, an older record) shows as a pair
    that disagrees. ``x`` is still the reference value and ``y`` the signal's, and ``ts`` the
    signal's instant.
    """
    return [JoinedPair(p.ts, p.y, p.x, p.dt_s) for p in join_pairs(signal, reference, tol_s)]


# Coefficients with a linear reading: a fit and an error mean something for these only.
_LINEAR_METHODS = ("pearson", "spearman")


@dataclass(frozen=True)
class CorrRow:
    """One signal against the reference: its joined pairs and what they say."""

    name: str
    pairs: list[JoinedPair] = field(repr=False)
    r: float | None
    fit: tuple[float, float] | None
    abs_error: tuple[float, float] | None
    same_unit: bool
    outlier_pairs: list[JoinedPair] | None = field(default=None, repr=False)

    @property
    def n(self) -> int:
        return len(self.pairs)

    def outliers(self) -> list[Outlier]:
        """The runs of equal pairs: error ``|y-x|`` in one unit, else the distance from the fit.

        Against another PID the pairs are the signal's own reads, each with the reference as it
        stood then, where ``pairs`` has the reference's rows (the join that ``r`` is on). Empty
        when there is neither a shared unit nor a fit to measure the distance from.
        """
        if not self.same_unit and self.fit is None:
            return []
        pairs = self.pairs if self.outlier_pairs is None else self.outlier_pairs
        return outlier_runs(pairs, fit=None if self.same_unit else self.fit)


def fit_and_error(
    xs: Sequence[float], ys: Sequence[float], *, same_unit: bool, method: str
) -> tuple[tuple[float, float] | None, tuple[float, float] | None]:
    """``((slope, intercept), (mean |y-x|, max |y-x|))``; either is None when it has no meaning.

    ``r`` does not change with scale or offset, so it cannot tell ``/64`` from ``/60``. Against a
    reference in the same unit a right expression has slope 1, intercept 0 and a small error.
    """
    if method not in _LINEAR_METHODS or len(xs) < 3:
        return None, None
    fit = linear_fit(list(xs), list(ys))
    if fit is None:
        return None, None
    if not same_unit:
        return (fit[0], fit[1]), None
    errors = [abs(y - x) for x, y in zip(xs, ys, strict=True)]
    return (fit[0], fit[1]), (mean(errors), max(errors))


def _local_pairs(
    all_results: list[dict], ref: str, name: str, transform: str | None
) -> list[JoinedPair]:
    """The captures that decode both signals, as pairs.

    A reference transform such as ``delta`` depends on the order, so it pairs in time order and
    leaves an undated capture last. Without one, the pairs keep the capture order.
    """
    rows: list[tuple[float | None, float, float]] = []
    for r in all_results:
        decoded = r["decoded"]
        rv = decoded.get(ref, {}).get("value")
        pv = decoded.get(name, {}).get("value")
        if rv is not None and pv is not None:
            rows.append((entry_epoch(r.get("capture") or {}), rv, pv))
    if transform:
        rows.sort(key=lambda t: math.inf if t[0] is None else t[0])
        xs = apply_transform([t[1] for t in rows], transform)
        rows = [(t[0], x, t[2]) for t, x in zip(rows, xs, strict=True)]
    return [JoinedPair(at, x, y) for at, x, y in rows]


def corr_rows(
    all_results: list[dict],
    param_names: list[str],
    parameters: dict,
    ref: str,
    *,
    ref_unit: str | None,
    cross_ref_series: list[TimePoint] | None = None,
    tol_s: float,
    transform: str | None = None,
    method: str = "pearson",
    with_outliers: bool = False,
) -> list[CorrRow]:
    """Every signal against ``ref``, in ``param_names`` order.

    A ``cross_ref_series`` (from another ECU/PID) is joined by nearest timestamp within
    ``tol_s``. Without one, ``ref`` names a signal of this PID and the pairs share a payload.
    ``ref_unit`` is the unit of the reference: the error is computed for a signal that has it too.
    A ``transform`` other than ``raw`` takes the reference out of its unit, so it has no error.
    ``with_outliers`` joins a cross-signal reference a second time, for :meth:`CorrRow.outliers`.
    """
    cross = cross_ref_series is not None
    transform = None if transform == "raw" else transform
    if cross and transform:
        cross_ref_series = _transform_series(cross_ref_series, transform)
    rows = []
    for name in param_names:
        if cross:
            assert cross_ref_series is not None
            local = _local_series(all_results, name)
            pairs = join_pairs(cross_ref_series, local, tol_s)
            held = join_held_pairs(local, cross_ref_series, tol_s) if with_outliers else None
        elif name == ref:
            continue
        else:
            pairs = _local_pairs(all_results, ref, name, transform)
            held = None
        xs, ys = [p.x for p in pairs], [p.y for p in pairs]
        unit = (parameters.get(name) or {}).get("unit")
        same_unit = bool(ref_unit) and ref_unit == unit and not transform
        fit, abs_error = fit_and_error(xs, ys, same_unit=same_unit, method=method)
        rows.append(
            CorrRow(name, pairs, correlation(xs, ys, method), fit, abs_error, same_unit, held)
        )
    return rows


def corr_ref_unit(
    args, parameters: dict, corr_ref: str | None, cross_ref_series: list[TimePoint] | None
) -> str | None:
    """The declared unit of the ``--corr`` reference, or None when it has none.

    A cross-signal reference (``ECU:PID:SIGNAL``) takes it from its own PID's definitions.
    """
    if cross_ref_series is None:
        return (parameters.get(corr_ref) or {}).get("unit")
    return ref_unit_for(args.corr, profile=active())


def outlier_json(row: CorrRow, limit: int) -> dict:
    """``--json`` for ``--outliers``: the basis, the number of runs and the worst ones."""
    runs = row.outliers()
    return {
        "basis": "abs_diff" if row.same_unit else "fit_residual",
        "runs": len(runs),
        "worst": [
            {
                "timestamp": iso_utc(o.pair.ts),
                "reference_value": o.pair.x,
                "value": o.pair.y,
                "error": o.error,
                "reads": o.reads,
                "dt_s": round(o.pair.dt_s, 3),
            }
            for o in largest_outliers(runs, limit)
        ],
    }


def corr_json(
    args, all_results: list[dict], param_names, parameters: dict, corr_ref: str, cross_ref_series
) -> dict:
    """``--json`` for ``--corr``: the reference, and per signal ``r``, ``n``, the fit and the error.

    A signal also has its worst disagreements under ``--outliers``.
    """
    rows = corr_rows(
        all_results,
        param_names,
        parameters,
        corr_ref,
        ref_unit=corr_ref_unit(args, parameters, corr_ref, cross_ref_series),
        cross_ref_series=cross_ref_series,
        tol_s=args.join_tol,
        transform=args.corr_transform,
        method=args.method,
        with_outliers=bool(args.outliers),
    )
    out: dict = {"reference": corr_ref, "method": args.method}
    if cross_ref_series is not None:
        out["join_tol_s"] = args.join_tol
    out["correlations"] = {}
    for row in rows:
        entry: dict = {"r": row.r, "n": row.n}
        if row.fit is not None:
            entry["fit"] = {"slope": row.fit[0], "intercept": row.fit[1]}
        if row.abs_error is not None:
            entry["abs_error"] = {"mean": row.abs_error[0], "max": row.abs_error[1]}
        if args.outliers:
            entry["outliers"] = outlier_json(row, args.outliers)
        out["correlations"][row.name] = entry
    return out
