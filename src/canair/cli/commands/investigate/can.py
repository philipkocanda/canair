"""``investigate can`` — the domain-B kind, over one arbitration ID in a frame log.

The same per-byte ranking against a reference frame byte in the same raw
broadcast-CAN log. Labels are raw-CAN ``rN`` — no WiCAN indices, no PCI — and
there is no ``--promote`` (broadcast signals are defined in ``signals/``).
"""

from __future__ import annotations

import json as _json
import sys

from canair.analysis import frame_series as frame_series
from canair.analysis.align import prepare_series
from canair.analysis.stats import tie_value
from canair.captures.can_logs import CanLogError
from canair.render import ansi, messages

from .report import best_anchors

NAME = "investigate"


def _run_can(args) -> int:
    """Explain one arbitration ID in a frame log — per-byte best cross-ID anchor.

    Domain-B analogue of ``run``: build the target ID's byte (and, with --bits,
    bit) series and every OTHER ID's series as anchors, then rank each target
    byte by its strongest cross-ID correlation (r + linear fit + unit guess).
    """
    from pathlib import Path

    path = Path(args.file)
    if not path.is_file():
        messages.error(f"no such file: {path}")
        return 1
    try:
        target_ids = frame_series.parse_id_filter(args.id)
        if target_ids is None or len(target_ids) != 1:
            messages.error(f"--id must be a single arbitration ID, got {args.id!r}")
            return 1
        # Build ALL varying series once (target + anchors share the single read).
        if args.bits:
            all_series = frame_series.build_frame_bit_series(path, args.can_format)
        else:
            all_series = frame_series.build_frame_series(path, args.can_format, min_distinct=4)
    except (ValueError, CanLogError) as e:
        messages.error(str(e))
        return 1

    target_label = frame_series._id_label(next(iter(target_ids)))
    target = {n: s for n, s in all_series.items() if n.split(":", 1)[0] == target_label}
    anchors = {n: s for n, s in all_series.items() if n.split(":", 1)[0] != target_label}
    if not target:
        messages.error(
            f"{target_label} has no varying {'bits' if args.bits else 'bytes'} in {path.name}"
        )
        return 1

    anchors_prepared = {label: prepare_series(s) for label, s in anchors.items()}
    best_by_name = best_anchors(
        {name: prepare_series(s) for name, s in sorted(target.items())},
        anchors_prepared,
        args.join_tol,
        args.min_n,
    )
    rows = [(name, hits[0] if hits else None) for name, hits in best_by_name.items()]
    # Rank strongest anchor first; unanchored bytes last.
    rows.sort(key=lambda t: -tie_value(t[1].score if t[1] else 0.0))

    if args.json:
        _json.dump(
            {
                "can_log": path.name,
                "id": target_label,
                "join_tol_s": args.join_tol,
                "bytes": [
                    {
                        "signal": name,
                        "anchor": best.label if best else None,
                        "r": best.r if best else None,
                        "n": best.n if best else 0,
                        "slope": best.slope if best else None,
                        "intercept": best.intercept if best else None,
                        "unit_guess": best.unit_guess if best else None,
                    }
                    for name, best in rows
                ],
            },
            sys.stdout,
            indent=2,
            default=str,
        )
        print()
        return 0

    print(
        f"\n  {ansi.BOLD}Investigate {target_label}{ansi.RESET} "
        f"{ansi.DIM}({path.name}, {len(target)} varying "
        f"{'bits' if args.bits else 'bytes'}, ≤{args.join_tol:g}s join){ansi.RESET}"
    )
    shown = False
    for name, best in rows:
        if best and best.r is not None and abs(best.r) >= args.min_r:
            r, n, m, c, unit = best.r, best.n, best.slope, best.intercept, best.unit_guess
            rc = ansi.GREEN if abs(r) >= 0.7 else ansi.YELLOW
            fit = f" fit y={m:.4f}·x{c:+.2f}" if m is not None else ""
            unit_s = f" {ansi.DIM}{unit}{ansi.RESET}" if unit else ""
            print(
                f"    {ansi.BOLD}{name}{ansi.RESET}  {rc}r={r:+.3f}{ansi.RESET} vs {best.label} "
                f"{ansi.DIM}n={n}{fit}{ansi.RESET}{unit_s}"
            )
            shown = True
        else:
            print(
                f"    {ansi.BOLD}{name}{ansi.RESET}  {ansi.DIM}no cross-ID anchor ≥ {args.min_r}{ansi.RESET}"
            )
    if not shown:
        print(
            f"    {ansi.DIM}no byte cleared |r| ≥ {args.min_r} — lower --min-r, or the ID may "
            f"carry only counters/constants.{ansi.RESET}"
        )
    print()
    return 0
