"""The ``investigate --events`` timeline: each transition with its time and nearest note.

The edges come from :mod:`.render` (``iter_edges``, ``iter_field_edges``); this module prints
them, with what the recording switched among them. A ``monitor --save --actuate`` session
records each request its actuator pane sent (:mod:`canair.captures.actuations`). The edge
timeline prints them in time order among the edges, so a byte that flips right after
``IGPM BC0C on`` is read against the toggle.
"""

from __future__ import annotations

import json as _json
import sys
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from canair.analysis.align import longest_payload_len
from canair.captures.actuations import Actuation, actuations_in, describe
from canair.captures.keepmode import scope_is_keep_changes, scope_is_keep_unique
from canair.cli.args.notation import resolve_notation
from canair.cli.profile_context import active
from canair.ecus.registry import build_rx_index, ecu_name_from_ref
from canair.expression.notation import relabel_signal
from canair.render import ansi, messages
from canair.render.clock import DayMarker, display_wall, format_wall, iso_utc
from canair.uds.layout import subfunction_bytes_for_pid

from .render import cap_note, iter_edges, iter_field_edges, print_keep_banner


def actuation_marks(captures: Sequence[Any]) -> list[tuple[datetime, str, Actuation]]:
    """``(when, ECU name, entry)`` for every actuation of the sessions ``captures`` are from.

    ``when`` is the display zone's wall clock, the clock the edge timeline reads.
    """
    pairs = actuations_in(captures)
    if not pairs:
        return []
    profile = active()
    rx_index = build_rx_index(profile=profile)
    return [
        (display_wall(when), ecu_name_from_ref(a["rx"], rx_index, profile=profile), a)
        for when, a in pairs
    ]


def mark_line(when: datetime, ecu: str, entry: Actuation) -> str:
    """One timeline row: ``14:02:11  switched IGPM iocontrol BC0C on (ok)``."""
    return (
        f"    {ansi.DIM}{format_wall(when, '%H:%M:%S')}{ansi.RESET}  {ansi.BOLD}switched{ansi.RESET} "
        f"{ansi.CYAN}{ecu}{ansi.RESET} {describe(entry)}"
    )


def marks_json(marks: Sequence[tuple[datetime, str, Actuation]]) -> list[dict]:
    """The actuations as ``--json`` carries them, each at its ``timestamp`` (ISO 8601 UTC)."""
    return [
        {
            "timestamp": iso_utc(when),
            "ecu": ecu,
            **{k: v for k, v in entry.items() if k not in ("at", "at_ms")},
        }
        for when, ecu, entry in marks
    ]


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
                        "timestamp": iso_utc(e[0]),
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
    day_line = DayMarker(len({e[0].date() for e in edges}) > 1)
    for dt, before, after, cap in edges:
        if day := day_line(dt):
            print(f"    {ansi.DIM}date {day}{ansi.RESET}")
        note = cap_note(cap)
        note_str = f"  {ansi.DIM}~ note:{ansi.RESET} {note}" if note else ""
        print(
            f"    {ansi.DIM}{format_wall(dt, '%H:%M:%S')}{ansi.RESET}  "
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
                        "timestamp": iso_utc(e[0]),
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
    day_line = DayMarker(len({e[0].date() for e in edges}) > 1)
    for dt, label, before, after, mapped_by, verified, cap, _kind in edges:
        while marks and marks[0][0] <= dt:  # what the recording switched before this edge
            print(mark_line(*marks.pop(0)))
        if day := day_line(dt):
            print(f"    {ansi.DIM}date {day}{ansi.RESET}")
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
            f"    {ansi.DIM}{format_wall(dt, '%H:%M:%S')}{ansi.RESET}  {ansi.BOLD}{shown}{ansi.RESET} {arrow}  {tag}{note_str}"
        )
    for mark in marks:
        print(mark_line(*mark))
    print()
