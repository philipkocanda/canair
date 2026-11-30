#!/usr/bin/env python3
"""``canair align`` — a time-aligned, wide table of several cross-ECU signals.

The other analysis commands (``correlate``/``hunt``/``decode --corr``) *consume* a
nearest-timestamp cross-signal join internally but only emit correlation
summaries; ``captures``/``decode`` show one PID at a time. ``align`` fills the
gap: given several ``ECU:PID:PARAM`` selectors it emits one **row per reference
sample** with a column per signal, nearest-joined within a tolerance — the
"show me A, B, C side by side over this window" tool for eyeballing a regime,
exporting a drive slice, or feeding an external plot/``--against-file``.

The **first** selector sets the row cadence (each of its samples is a row); the
rest are joined onto it by nearest timestamp. Pure analysis over ``captures/`` —
nothing talks to the device. This is the ``uds`` (diagnostic) domain; a ``can``
(raw broadcast frame) counterpart is future work.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys

from canair.analysis.align import (
    JoinStats,
    SignalRef,
    align_many,
    extract_series,
    join_fill_stats,
    load_signal_captures,
    prepare_series,
)
from canair.analysis.fill import forced_hold_warning, format_hold_duration
from canair.captures.keepmode import CHANGES_BANNER, scope_is_keep_changes
from canair.cli.args.join import add_join_args, fill_policy_from_args
from canair.cli.args.scope import add_scope_args, resolve_scope_bounds
from canair.cli.commands._analysis_warning import warn_analysis
from canair.cli.profile_context import active
from canair.ecus.pids import build_ecu_index, load_pids
from canair.render import ansi, messages
from canair.render.clock import DayMarker, format_wall, in_display_zone

NAME = "align"


def add_parser(subparsers) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        NAME,
        help="Time-aligned wide table of several cross-ECU signals (CSV/JSON/table)",
        description=(
            "Emit a time-aligned, wide table of several ECU:PID:PARAM signals — one row "
            "per reference sample, one column per signal, nearest-joined within a tolerance. "
            "The first selector sets the row cadence; the rest join onto it."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  # eyeball the heat-pump state, PTC draw and pack power together\n"
            '  canair align "HVAC:220102:HVAC_HEAT_PUMP_ON HVAC:2201A2:HVAC_PTC_LOAD '
            'BMS:2101:BATTERY_POWER" --state charging\n\n'
            "  # export a drive slice to CSV for an external tool / --against-file\n"
            "  canair align ESC:22C101:REAL_SPEED_KMH MCU:2102:[S10:S11] --state driving --csv > drive.csv\n\n"
            "  # machine-readable rows\n"
            "  canair align BMS:2101:BATTERY_POWER VCU:2102:VCU_AUX_POWER --json\n"
        ),
    )
    parser.add_argument(
        "selectors",
        nargs="+",
        metavar="ECU:PID:PARAM",
        help="Two or more signal selectors (ECU:PID:PARAM or ECU:PID:EXPR). May be "
        "separate args or one quoted whitespace-separated string. The first is the "
        "reference (sets the row cadence).",
    )
    fmt = parser.add_mutually_exclusive_group()
    fmt.add_argument("--csv", action="store_true", help="Output CSV (time + one column per signal)")
    fmt.add_argument("--json", action="store_true", help="Output JSON (list of row objects)")
    add_join_args(parser)
    add_scope_args(parser)
    parser.set_defaults(func=run)
    return parser


def _load_one(spec: str, *, since, until, state, label, fill=None):
    """Load one ``ECU:PID:PARAM|EXPR`` signal → ``(label, series, captures)``.

    Mirrors ``decode.calc.load_cross_ref_series`` but also returns the backing
    captures so the caller can flag ``keep:changes`` scope. Raises ``ValueError``
    with a clean message when the signal can't be built.
    """

    sref = SignalRef.parse(spec)
    loaded = load_signal_captures(
        [(sref.ecu, sref.pid)], since=since, until=until, state=state, label=label, profile=active()
    )
    lp = loaded[(sref.ecu.upper(), sref.pid.upper())]
    if not lp.captures:
        raise ValueError(
            f"no timed captures for {sref.ecu}:{sref.pid} in scope"
            + (f" ({lp.n_no_time} untimed skipped)" if lp.n_no_time else "")
        )
    ecu_pids = (
        build_ecu_index(load_pids(profile=active())).get(sref.ecu.upper(), {}).get("pids", {})
    )
    params = ecu_pids.get(sref.pid.upper(), {}).get("parameters", {})
    series = extract_series(lp, sref.name_or_expr, parameters=params, fill=fill)
    if not series:
        raise ValueError(f"{sref.label} decoded no numeric values in scope")
    return sref.label, series, lp.captures


def run(args) -> int:
    since, until, err = resolve_scope_bounds(args)
    if err:
        messages.error(err)
        return 2

    # Accept both `align A:B:C D:E:F` and `align "A:B:C D:E:F"`.
    tokens: list[str] = []
    for tok in args.selectors:
        tokens.extend(tok.split())
    if len(tokens) < 2:
        messages.error("need at least two signals to align (the first is the reference)")
        return 2

    fill = fill_policy_from_args(args)
    labels: list[str] = []
    series_by_label: dict[str, list] = {}
    any_keep_changes = False
    all_caps: list = []
    for tok in tokens:
        try:
            label, series, caps = _load_one(
                tok, since=since, until=until, state=args.state, label=args.label, fill=fill
            )
        except ValueError as e:
            messages.error(str(e))
            return 1
        if label in series_by_label:
            messages.warning(f"duplicate signal {label!r} ignored")
            continue
        labels.append(label)
        series_by_label[label] = series
        any_keep_changes = any_keep_changes or scope_is_keep_changes(caps)
        all_caps.extend(caps)

    if len(labels) < 2:
        messages.error("need at least two distinct signals")
        return 2

    forced = forced_hold_warning(all_caps, fill)
    if forced:
        warn_analysis(forced)

    ref_label = labels[0]
    ref_series = series_by_label[ref_label]
    others = {lbl: series_by_label[lbl] for lbl in labels[1:]}
    ref_sorted = sorted(ref_series, key=lambda tp: tp.ts)
    _ref_vals, cols = align_many(ref_series, others, tol_s=args.join_tol)

    ref_prepared = prepare_series(ref_series)
    fills = {
        lbl: join_fill_stats(ref_prepared, prepare_series(series_by_label[lbl]), args.join_tol)
        for lbl in labels[1:]
    }
    _warn_thin_joins(cols, labels, len(ref_sorted), args.join_tol)

    rows: list[tuple] = []  # (display time, {label: value|None}, {labels carried forward})
    for i, tp in enumerate(ref_sorted):
        values: dict[str, float | None] = {ref_label: tp.value}
        filled: set[str] = set()
        for lbl in labels[1:]:
            values[lbl] = cols[lbl][i]
            if i in fills[lbl].filled_rows:
                filled.add(lbl)
        rows.append((in_display_zone(tp.dt), values, filled))

    if args.json:
        _emit_json(rows, labels)
    elif args.csv:
        _emit_csv(rows, labels)
        _warn_csv_fills(fills)
    else:
        _emit_table(rows, labels, args.join_tol, any_keep_changes, fills)
    return 0


def _warn_csv_fills(fills: dict[str, JoinStats]) -> None:
    """Tell a ``--csv`` reader that some values were reconstructed, not measured.

    The CSV itself stays a pure numeric table (see :func:`_emit_csv`), so this is
    the only place the fill surfaces on that path — silence would make the
    reconstruction invisible, which is the failure mode filling is meant to end.
    """
    held = {lbl: st for lbl, st in fills.items() if st.n_filled}
    if not held:
        return
    detail = ", ".join(
        f"{lbl} +{st.n_filled} (up to {format_hold_duration(st.max_hold_s)})"
        for lbl, st in held.items()
    )
    messages.note(
        f"some values are forward-filled run-length segments, not samples "
        f"at these instants — {detail}. Use --json for per-row provenance, or "
        f"--fill none to keep only measured rows."
    )


def _warn_thin_joins(cols, labels, n_ref: int, tol: float) -> None:
    """Warn (stderr) when a joined signal landed on few/no reference rows.

    A silent all-empty column reads like a broken tool; the usual cause is a
    ``--join-tol`` too tight for the inter-ECU skew of a round-robin poll. Fires
    for any non-reference signal that joined 0 rows, or fewer than 5%.
    """
    if n_ref == 0:
        return
    floor = max(1, n_ref // 20)  # 5%
    for lbl in labels[1:]:
        n_joined = sum(1 for v in cols[lbl] if v is not None)
        if n_joined == 0:
            messages.warning(
                f"{lbl!r} joined 0 of {n_ref} reference rows "
                f"(within \u2264{tol:g}s) \u2014 widen --join-tol or check the scope overlaps"
            )
        elif n_joined < floor:
            messages.warning(
                f"{lbl!r} joined only {n_joined} of {n_ref} reference rows "
                f"(within \u2264{tol:g}s) \u2014 consider a larger --join-tol"
            )


def _emit_json(rows, labels) -> None:
    """One object per reference row (the documented shape — a plain JSON list).

    A row whose value for some signal was carried forward rather than sampled near
    that instant also carries ``filled``, naming those signals. Only present when
    non-empty, so measured rows stay terse and a consumer can select
    measured-only data (``.filled // [] | length == 0``) — the machine-readable
    counterpart of the table's per-column "+N held" note.
    """
    out = []
    for dt, values, filled in rows:
        row = {
            "date": dt.date().isoformat(),
            "time": dt.strftime("%H:%M:%S.%f"),
            "values": {lbl: values[lbl] for lbl in labels},
        }
        if filled:
            row["filled"] = [lbl for lbl in labels if lbl in filled]
        out.append(row)
    print(json.dumps(out, indent=2))


def _emit_csv(rows, labels) -> None:
    """Numeric interchange: exactly ``time`` + one column per signal, as documented.

    Forward-filled values are deliberately *not* marked here — a trailing
    provenance column would break every positional consumer of a shape whose whole
    point is joining against another CSV. The caller reports the fill count on
    stderr instead, so the data stream stays byte-compatible while the
    reconstruction never goes unmentioned.
    """
    w = csv.writer(sys.stdout)
    w.writerow(["time", *labels])
    for dt, values, _filled in rows:
        cells = ["" if values[lbl] is None else values[lbl] for lbl in labels]
        w.writerow([dt.strftime("%Y-%m-%d %H:%M:%S.%f"), *cells])


def _fmt_val(v: float | None) -> str:
    if v is None:
        return "—"
    if v == int(v):
        return str(int(v))
    return f"{v:.3f}".rstrip("0").rstrip(".")


def _emit_table(
    rows,
    labels,
    tol: float,
    keep_changes: bool = False,
    fills: dict[str, JoinStats] | None = None,
) -> None:
    # Short cN handles keep the table narrow; a legend maps them to full labels.
    handles = [f"c{i + 1}" for i in range(len(labels))]
    print(
        f"\n  {ansi.BOLD}align{ansi.RESET} — {len(labels)} signals, {len(rows)} rows "
        f"{ansi.DIM}(nearest-join ≤{tol}s; c1 is the reference){ansi.RESET}"
    )
    if keep_changes:
        messages.note(CHANGES_BANNER)
    for h, lbl in zip(handles, labels, strict=True):
        st = (fills or {}).get(lbl)
        note = ""
        if st is not None and st.n_filled:
            note = (
                f"  {ansi.DIM}[{st.n_direct} joined + {st.n_filled} held"
                f", up to {format_hold_duration(st.max_hold_s)}]{ansi.RESET}"
            )
        print(f"  {ansi.DIM}{h} = {lbl}{ansi.RESET}{note}")

    str_rows = [
        [format_wall(dt, "%H:%M:%S"), *[_fmt_val(values[lbl]) for lbl in labels]]
        for dt, values, _filled in rows
    ]
    headers = ["time", *handles]
    widths = [
        max(len(headers[c]), *(len(r[c]) for r in str_rows)) if str_rows else len(headers[c])
        for c in range(len(headers))
    ]
    print("  " + "  ".join(h.rjust(widths[i]) for i, h in enumerate(headers)))
    day_line = DayMarker(len({dt.date() for dt, _v, _f in rows}) > 1)
    for (dt, _values, _filled), r in zip(rows, str_rows, strict=True):
        if day := day_line(dt):
            print(f"  {ansi.DIM}date {day}{ansi.RESET}")
        print("  " + "  ".join(cell.rjust(widths[i]) for i, cell in enumerate(r)))
    print()
