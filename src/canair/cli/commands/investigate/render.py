#!/usr/bin/env python3
"""Presentation layer for ``canair investigate`` (extracted from investigate.py).

Pure rendering + the edge-timeline data gathering: the per-byte ranked report
(:func:`print_report`) and the ``--events`` edge/field timeline
(:func:`iter_edges`/:func:`iter_field_edges`/:func:`print_field_events`/
:func:`print_events`). Keeping these here leaves ``investigate.py`` as argparse +
the two orchestrators (``run``/``_run_can``) + the scoring math.

Reports are duck-typed ``_ByteReport`` instances (the command owns the
dataclass); these functions only read their attributes.
"""

from __future__ import annotations

import json as _json
import sys
from itertools import pairwise

from canair.analysis.align import longest_payload_len
from canair.captures.dates import entry_datetime
from canair.captures.keepmode import CHANGES_BANNER, scope_is_keep_changes, scope_is_keep_unique
from canair.cli.args.join import timing_note
from canair.cli.args.notation import resolve_notation
from canair.expression.decode_value import decode_typed, render
from canair.expression.notation import relabel_signal
from canair.render import ansi, messages
from canair.render.clock import display_wall
from canair.uds.byteindex import payload_to_wican_bytes, wican_to_isotp
from canair.uds.layout import subfunction_bytes_for_pid

from .actuations import actuation_marks, mark_line, marks_json
from .report import alternate_lines, session_note


def cap_note(cap) -> str:
    """The best free-text note for a capture: its own note, else the session's."""
    return str(cap.get("notes") or cap.get("session_notes") or "").strip()


def print_keep_banner(captures) -> None:
    """Warn when the scope includes ``keep:changes`` (run-length) sessions.

    ``keep:unique`` gets no blanket banner — it fired on nearly every report over
    historical data, so the caveat is left to the places it actually changes a
    reading (the dwell classes, and the ``--transform`` time-gap warnings).
    """
    if scope_is_keep_changes(captures):
        messages.note(CHANGES_BANNER)


def print_report(
    ecu,
    pid,
    reports,
    args,
    lp,
    has_anchors: bool,
    *,
    driver_label=None,
    words=None,
    fill_line: str | None = None,
) -> None:
    notation = resolve_notation(args.notation)
    sub_bytes = subfunction_bytes_for_pid(pid)
    plen = longest_payload_len(getattr(lp, "captures", None))
    print(
        f"\n  {ansi.BOLD}Investigate {ecu} {pid}{ansi.RESET} "
        f"{ansi.DIM}({len(lp.captures)} timed captures, ≤{args.join_tol:g}s join){ansi.RESET}"
    )
    print_keep_banner(lp.captures)
    if fill_line:
        print(f"  {ansi.DIM}{fill_line}{ansi.RESET}")
    if not reports:
        what = "varying " if not args.all else ""
        unit = "bytes/bits" if args.bits else "bytes"
        print(f"    {ansi.DIM}no {what}{unit} to report{ansi.RESET}\n")
        return
    for r in reports:
        if r.mapped_by is None:
            tag = f"{ansi.YELLOW}unmapped{ansi.RESET}"
        elif r.mapped_verified:
            tag = f"{ansi.DIM}[{r.mapped_by}]{ansi.RESET}"
        else:
            tag = f"{ansi.YELLOW}[{r.mapped_by}?]{ansi.RESET}"  # mapped but unverified — still open
        f_str = ""
        if r.state_f is not None:
            fc = ansi.GREEN if r.state_f >= 10 else ansi.YELLOW if r.state_f >= 2 else ansi.DIM
            f_val = "∞" if r.state_f == float("inf") else f"{r.state_f:.1f}"
            f_str = f"  {fc}stateF={f_val}{ansi.RESET}"
        anchor = ""
        if r.anchor and r.anchor_r is not None and abs(r.anchor_r) >= args.min_r:
            rc = ansi.GREEN if abs(r.anchor_r) >= 0.7 else ansi.YELLOW
            fit = f" fit y={r.slope:.4f}·x{r.intercept:+.2f}" if r.slope is not None else ""
            unit = f" {ansi.DIM}{r.unit_guess}{ansi.RESET}" if r.unit_guess else ""
            # NOTE: no payload_len here — the anchor is a signal on a *different*
            # ECU:PID (the co-polled cross-signal reference), so this PID's frame
            # layout does not apply to it. Passing it would be actively wrong; the
            # anchor is normally a named param, which relabel_signal passes through.
            anchor_label = relabel_signal(r.anchor, notation)
            anchor = (
                f"  {rc}r={r.anchor_r:+.3f}{ansi.RESET} vs {anchor_label} "
                f"{ansi.DIM}n={r.anchor_n}{timing_note(r.anchor_n, r.anchor_held, r.anchor_dt_s)}{fit}{ansi.RESET}{session_note(r.anchor_sessions, r.anchor_edges)}{unit}"
            )
        signed = f" {ansi.DIM}signed{ansi.RESET}" if r.signed else ""
        drv = ""
        if driver_label is not None:
            # Low |driver r| = independent of the driver (the signal we want).
            dv = "—" if r.driver_r is None else f"{r.driver_r:+.3f}"
            dc = ansi.GREEN if (r.driver_r is None or abs(r.driver_r) < 0.3) else ansi.DIM
            drv = f"  {dc}drv={dv}{ansi.RESET}"
        phys = f"  {ansi.DIM}{r.physical}{ansi.RESET}" if r.physical else ""
        kind = ""
        if r.kind and r.bit is None and r.kind != "continuous":
            # Flag the non-analog byte classes (constant/counter/checksum/enum);
            # "continuous" is the unremarkable default, left unlabelled.
            kind = f"  {ansi.DIM}{r.kind}{ansi.RESET}"
        print(
            f"    {ansi.BOLD}{relabel_signal(r.label, notation, sub_bytes=sub_bytes, payload_len=plen)}{ansi.RESET} "
            f"{tag}{signed}{f_str}{drv}{anchor}{phys}{kind}"
        )
        for line in alternate_lines(r.alternates, args.min_r, notation):
            print(line)
    if words:
        print(
            f"\n    {ansi.BOLD}probable multi-byte words{ansi.RESET} "
            f"{ansi.DIM}(near-constant hi byte + full-range lo byte){ansi.RESET}"
        )
        for w, expr in words[:6]:
            print(f"      {expr}  {ansi.DIM}score={w.score:.2f}{ansi.RESET}")
    if driver_label is not None:
        print(
            f"    {ansi.DIM}ranked by state separation × independence from {driver_label} "
            f"(drv = |r| vs that driver; low drv + high stateF = the target).{ansi.RESET}"
        )
    if not has_anchors:
        # Body/comfort PIDs have no co-polled partner, so there is no anchor
        # column — that's expected, not "nothing here". Point at the right tool.
        print(
            f"    {ansi.DIM}no co-polled anchor in scope — ranked by state separation. "
            f"For status bits try {ansi.BOLD}--events{ansi.RESET}{ansi.DIM} (edge timeline).{ansi.RESET}"
        )
    print()


def iter_edges(lp, mapped, mapped_bit, *, bits: bool):
    """Yield (dt, label, before, after, mapped_by, verified) for every value change.

    Walks each varying byte (and, with ``bits``, each toggling bit) in time order
    and emits one row per transition — the raw material for the event timeline.
    """
    frames = []
    max_len = 0
    for cap in lp.captures:
        dt = display_wall(entry_datetime(cap))
        if dt is None:
            continue
        try:
            fr = payload_to_wican_bytes(cap["payload"])
        except Exception:
            continue
        frames.append((dt, fr, cap))
        max_len = max(max_len, len(fr))
    frames.sort(key=lambda t: t[0])

    edges = []
    for off in range(max_len):
        if wican_to_isotp(off) is None:
            continue
        prev_byte: int | None = None
        prev_bit: dict[int, int] = {}
        for dt, fr, cap in frames:
            if off >= len(fr):
                continue
            val = fr[off]
            bit_edges_here = []
            if bits:
                for k in range(8):
                    b = (val >> k) & 1
                    pb = prev_bit.get(k)
                    if pb is not None and b != pb:
                        mb = mapped_bit.get((off, k))
                        bit_edges_here.append(
                            (
                                dt,
                                f"B{off}:{k}",
                                pb,
                                b,
                                mb[0] if mb else None,
                                mb[1] if mb else False,
                                cap,
                                "bit",
                            )
                        )
                    prev_bit[k] = b
            if prev_byte is not None and val != prev_byte:
                if bit_edges_here:
                    # The bit rows carry the same information at finer resolution;
                    # keep them and drop the redundant whole-byte edge.
                    edges.extend(bit_edges_here)
                elif bits:
                    # --bits on but no isolated bit mapped/toggling here — show the
                    # byte edge unattributed (a byte may hold many params).
                    edges.append((dt, f"B{off}", prev_byte, val, None, False, cap, "byte"))
                else:
                    # Byte-only mode: attribute to the covering param if any.
                    m = mapped.get(off)
                    edges.append(
                        (
                            dt,
                            f"B{off}",
                            prev_byte,
                            val,
                            m[0] if m else None,
                            m[1] if m else False,
                            cap,
                            "byte",
                        )
                    )
            elif bit_edges_here:
                edges.extend(bit_edges_here)
            prev_byte = val
    edges.sort(key=lambda e: e[0])
    return edges


def iter_field_edges(lp, param: dict):
    """Yield (dt, before_display, after_display, cap) per change of a typed param's
    DECODED value across timed captures — one logical transition per field change.

    This collapses a multi-byte/enum/bitmask/struct field into a single signal,
    so a schedule/mode change reads as ``{Mon 08:00}->{Tue 07:30}`` rather than
    scattered per-byte edges.
    """
    frames = []
    for cap in lp.captures:
        dt = display_wall(entry_datetime(cap))
        if dt is None:
            continue
        try:
            fr = payload_to_wican_bytes(cap["payload"])
        except Exception:
            continue
        frames.append((dt, fr, cap))
    frames.sort(key=lambda t: t[0])

    edges = []
    prev: str | None = None
    for dt, fr, cap in frames:
        disp = render(decode_typed(param, fr), param.get("unit", ""))
        if prev is not None and disp != prev:
            edges.append((dt, prev, disp, cap))
        prev = disp
    return edges


def print_field_events(ecu, pid, lp, args, param: dict) -> None:
    """Logical-transition timeline for one typed field (--events --field NAME)."""
    edges = iter_field_edges(lp, param)
    if args.json:
        _json.dump(
            {
                "target": f"{ecu}:{pid}",
                "field": args.field,
                "keep_unique": scope_is_keep_unique(lp.captures),
                "keep_changes": scope_is_keep_changes(lp.captures),
                "events": [
                    {
                        "time": e[0].strftime("%H:%M:%S"),
                        "before": e[1],
                        "after": e[2],
                        "note": cap_note(e[3]),
                    }
                    for e in edges
                ],
            },
            sys.stdout,
            indent=2,
            default=str,
        )
        print()
        return
    print(
        f"\n  {ansi.BOLD}Events {ecu} {pid} · {args.field}{ansi.RESET} "
        f"{ansi.DIM}({len(lp.captures)} timed captures){ansi.RESET}"
    )
    print_keep_banner(lp.captures)
    if not edges:
        print(f"    {ansi.DIM}no transitions of {args.field} in scope.{ansi.RESET}\n")
        return
    for dt, before, after, cap in edges:
        note = cap_note(cap)
        note_str = f"  {ansi.DIM}~ note:{ansi.RESET} {note}" if note else ""
        print(
            f"    {ansi.DIM}{dt.strftime('%H:%M:%S')}{ansi.RESET}  "
            f"{ansi.BOLD}{before}{ansi.RESET} → {ansi.BOLD}{after}{ansi.RESET}{note_str}"
        )
    print()


def print_events(ecu, pid, lp, mapped, mapped_bit, args, params_def=None) -> None:
    """Edge/event-timeline view: each transition with its time and nearest note."""
    if args.field:
        params_def = params_def or {}
        param = params_def.get(args.field)
        if param is None:
            messages.error(f"no signal {args.field!r} on {ecu} {pid}")
            return
        print_field_events(ecu, pid, lp, args, param)
        return
    edges = iter_edges(lp, mapped, mapped_bit, bits=args.bits)
    marks = actuation_marks(lp.captures)
    if args.json:
        _json.dump(
            {
                "target": f"{ecu}:{pid}",
                "keep_unique": scope_is_keep_unique(lp.captures),
                "keep_changes": scope_is_keep_changes(lp.captures),
                "events": [
                    {
                        "time": e[0].strftime("%H:%M:%S"),
                        "signal": e[1],
                        "before": e[2],
                        "after": e[3],
                        "mapped_by": e[4],
                        "verified": e[5],
                        "note": cap_note(e[6]),
                    }
                    for e in edges
                ],
                "actuations": marks_json(marks),
            },
            sys.stdout,
            indent=2,
            default=str,
        )
        print()
        return
    print(
        f"\n  {ansi.BOLD}Events {ecu} {pid}{ansi.RESET} {ansi.DIM}({len(lp.captures)} timed captures){ansi.RESET}"
    )
    print_keep_banner(lp.captures)
    if not edges:
        print(f"    {ansi.DIM}no transitions in scope.{ansi.RESET}\n")
        return
    notation = resolve_notation(args.notation)
    sub_bytes = subfunction_bytes_for_pid(pid)
    plen = longest_payload_len(getattr(lp, "captures", None))
    for dt, label, before, after, mapped_by, verified, cap, _kind in edges:
        while marks and marks[0][0] <= dt:  # what the recording switched before this edge
            print(mark_line(*marks.pop(0)))
        if mapped_by is None:
            tag = f"{ansi.YELLOW}candidate{ansi.RESET}"
        elif verified:
            tag = f"{ansi.DIM}[{mapped_by}]{ansi.RESET}"
        else:
            tag = f"{ansi.YELLOW}[{mapped_by}?]{ansi.RESET}"
        note = cap_note(cap)
        note_str = f"  {ansi.DIM}~ note:{ansi.RESET} {note}" if note else ""
        arrow = (
            f"{ansi.BOLD}{before:#04x}→{after:#04x}{ansi.RESET}"
            if _kind == "byte"
            else f"{before}→{after}"
        )
        shown = relabel_signal(label, notation, sub_bytes=sub_bytes, payload_len=plen)
        print(
            f"    {ansi.DIM}{dt.strftime('%H:%M:%S')}{ansi.RESET}  {ansi.BOLD}{shown}{ansi.RESET} {arrow}  {tag}{note_str}"
        )
    for mark in marks:
        print(mark_line(*mark))
    print()


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def _poll_interval_s(lp) -> float | None:
    """Median gap (s) between consecutive timed captures — the sampling cadence."""
    dts = sorted(display_wall(dt) for cap in lp.captures if (dt := entry_datetime(cap)))
    gaps = [(b - a).total_seconds() for a, b in pairwise(dts)]
    gaps = [g for g in gaps if g > 0]
    return _median(gaps) if gaps else None


def dwell_summary(lp, mapped, mapped_bit, *, bits: bool) -> list[dict]:
    """Per-signal on-episode dwell stats from the edge timeline.

    Groups :func:`iter_edges` transitions by signal, pairs each rising edge (to a
    non-zero value) with the next falling edge (to zero) into an *on-episode*, and
    summarises: transition count, completed-episode count, median on-duration (s),
    and a ``momentary``/``sustained``/``unknown`` class. Separates a briefly-pulsed
    bit (a door flicked open→closed) from one held on for minutes (a hood left up)
    — the distinction that decodes body/event signals when capture notes are absent.
    """
    edges = list(iter_edges(lp, mapped, mapped_bit, bits=bits))
    by_signal: dict[str, list] = {}
    for e in edges:
        by_signal.setdefault(e[1], []).append(e)  # e[1] = label

    poll = _poll_interval_s(lp)
    # Momentary ≈ an episode no longer than a couple of sampling intervals.
    thresh = max(2.0 * poll, 1.0) if poll else None

    out: list[dict] = []
    for label, evs in by_signal.items():
        evs.sort(key=lambda e: e[0])  # by dt
        durations: list[float] = []
        start = None  # datetime of the current on-episode's rising edge
        for dt, _lbl, _before, after, _mapped_by, _verified, _cap, _kind in evs:
            if after != 0 and start is None:
                start = dt
            elif after == 0 and start is not None:
                durations.append((dt - start).total_seconds())
                start = None
        if durations:
            med = _median(durations)
            cls = "momentary" if (thresh is not None and med <= thresh) else "sustained"
        else:
            med = None
            cls = "unknown"  # only rising edges seen (e.g. still-on at end / keep:unique)
        mb = mapped_bit.get(_parse_bit_label(label)) if ":" in label else mapped.get(label)
        out.append(
            {
                "signal": label,
                "transitions": len(evs),
                "episodes": len(durations),
                "median_on_s": med,
                "class": cls,
                "mapped_by": (mb[0] if mb else None),
            }
        )
    # Sustained first, then by episode count — the "held" signals (hood) surface
    # above the momentary flickers (doors).
    out.sort(key=lambda d: (d["class"] != "sustained", -d["transitions"]))
    return out


def _parse_bit_label(label: str) -> tuple[int, int]:
    """`B11:0` → (11, 0) for a mapped_bit lookup; (-1,-1) if unparseable."""
    try:
        b, k = label.lstrip("B").split(":")
        return int(b), int(k)
    except (ValueError, AttributeError):
        return (-1, -1)


def print_dwell(ecu, pid, lp, mapped, mapped_bit, args) -> None:
    """Per-signal dwell/duration summary (momentary vs sustained event bits)."""
    rows = dwell_summary(lp, mapped, mapped_bit, bits=args.bits)
    if args.json:
        _json.dump(
            {
                "target": f"{ecu}:{pid}",
                "keep_unique": scope_is_keep_unique(lp.captures),
                "keep_changes": scope_is_keep_changes(lp.captures),
                "dwell": rows,
            },
            sys.stdout,
            indent=2,
            default=str,
        )
        print()
        return
    print(
        f"\n  {ansi.BOLD}Dwell {ecu} {pid}{ansi.RESET} {ansi.DIM}({len(lp.captures)} timed captures){ansi.RESET}"
    )
    print_keep_banner(lp.captures)
    if scope_is_keep_unique(lp.captures):
        print(
            f"    {ansi.YELLOW}⚠ keep:unique scope — falling edges were dropped, so on-durations "
            f"are unavailable (classes will read 'unknown'). Re-capture with "
            f"--keep-all/--keep-changes for real dwell.{ansi.RESET}"
        )
    if not rows:
        print(f"    {ansi.DIM}no transitions in scope.{ansi.RESET}\n")
        return
    notation = resolve_notation(args.notation)
    sub_bytes = subfunction_bytes_for_pid(pid)
    plen = longest_payload_len(getattr(lp, "captures", None))
    print(
        f"    {ansi.DIM}{'signal':16} {'class':10} {'episodes':>8} {'trans':>6} "
        f"{'median-on':>10}{ansi.RESET}"
    )
    for r in rows:
        shown = relabel_signal(r["signal"], notation, sub_bytes=sub_bytes, payload_len=plen)
        med = "—" if r["median_on_s"] is None else f"{r['median_on_s']:.1f}s"
        color = (
            ansi.GREEN
            if r["class"] == "sustained"
            else (ansi.YELLOW if r["class"] == "momentary" else ansi.DIM)
        )
        mapped_by = f"  {ansi.DIM}[{r['mapped_by']}]{ansi.RESET}" if r["mapped_by"] else ""
        print(
            f"    {shown:16} {color}{r['class']:10}{ansi.RESET} {r['episodes']:>8} "
            f"{r['transitions']:>6} {med:>10}{mapped_by}"
        )
    print()
