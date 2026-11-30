"""Human-readable rendering of ``canair coverage`` results."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import TYPE_CHECKING

from canair.cli.args.notation import resolve_notation
from canair.expression.notation import relabel_signal
from canair.render import ansi
from canair.uds.layout import subfunction_bytes_for_pid

if TYPE_CHECKING:
    from . import CoverageEntry


def _where(o, label) -> str:
    """``B10:5`` for a bit read, ``B10`` for a whole-byte read, in the chosen notation."""
    base = label(o["byte"])
    return base if o["bit"] is None else f"{base}:{o['bit']}"


def _print_fields(fs, label) -> None:
    """The ``FIELDS`` line of a field map: marked parameters against defined ones."""
    if fs["verdict"] == "broken":
        print(f"      {ansi.RED}FIELDS BROKEN{ansi.RESET} {ansi.DIM}— {fs['reason']}{ansi.RESET}")
        return
    lo, hi = fs["parameters"]
    count = str(lo) if lo == hi else f"{lo}-{hi}"
    if fs["verdict"] == "exact":
        print(
            f"      {ansi.DIM}FIELDS {fs['marked']} marked of {count}, "
            f"{fs['defined']} defined{ansi.RESET}"
        )
    else:
        print(
            f"      {ansi.DIM}FIELDS {fs['marked']} marked of {count} "
            f"(the undefined bytes split several ways){ansi.RESET}"
        )
    if fs["open"]:
        spans = ",".join(label(a) if a == b else f"{label(a)}-{label(b)}" for a, b in fs["open"])
        print(f"      {ansi.YELLOW}OPEN FIELDS{ansi.RESET} {spans}")


def render_text(results: Sequence[CoverageEntry], notation_arg: str | None, scoped: bool) -> None:
    """Print the audit; ``scoped`` qualifies every "no data" claim with "in scope"."""
    if not results:
        print("No matching findings.")
        return

    in_scope = " in scope" if scoped else ""
    n_nocap = sum(1 for e in results if e.get("no_capture"))
    n_nrc = sum(1 for e in results if e.get("negative_response_only"))
    n_gaps = len(results) - n_nocap - n_nrc
    nrc_note = f", {n_nrc} negative-response only" if n_nrc else ""
    print(
        f"\n{ansi.BOLD}PID coverage audit{ansi.RESET} — {n_gaps} PID(s) with gaps, "
        f"{n_nocap} without captures{in_scope}{nrc_note}\n"
    )

    notation = resolve_notation(notation_arg)

    for e in results:
        sub_bytes = subfunction_bytes_for_pid(e["pid"])
        # The frame layout depends on the payload's length, so the non-WiCAN
        # notations need it to name the right byte (see ByteRef.from_wican).
        payload_len = e.get("payload_len")

        def label(i: int, sub_bytes=sub_bytes, payload_len=payload_len) -> str:
            return relabel_signal(f"B{i}", notation, sub_bytes=sub_bytes, payload_len=payload_len)

        header = (
            f"  {ansi.BOLD}{ansi.CYAN}{e['ecu']} {e['pid']}{ansi.RESET} "
            f"{ansi.DIM}({e['params']}p, {e['verified']} verified){ansi.RESET}"
        )
        if e.get("no_capture"):
            print(f"{header}  {ansi.YELLOW}NO CAPTURE{ansi.RESET}{in_scope}")
            continue
        nrc = e.get("negative_response")
        if nrc is not None:
            print(
                f"{header}  {ansi.YELLOW}NEGATIVE RESPONSE ONLY{ansi.RESET}{in_scope} "
                f"{ansi.DIM}NRC {nrc['nrc']} {nrc['name']} ({nrc['count']}x, latest "
                f"{nrc['date']}){ansi.RESET}"
            )
            continue
        capture = e.get("capture") or {}
        padding = (
            ", may include trailing frame padding" if capture.get("may_include_padding") else ""
        )
        print(
            f"{header}  {ansi.DIM}{e.get('data_bytes')} data bytes, "
            f"{capture.get('date')}{padding}{ansi.RESET}"
        )
        sm = e.get("support_map")
        if sm:
            hidden = len(sm["not_signal_bytes"])
            extra = f"; {hidden} byte(s) carry no signal" if hidden else ""
            print(
                f"      {ansi.DIM}MAP {sm['mask']} ({sm['unit']}) "
                f"{','.join(map(label, sm['map_bytes']))}{extra}{ansi.RESET}"
            )
            fs = sm.get("fields")
            if fs:
                _print_fields(fs, label)
        if e.get("support_map_past_end"):
            print(
                f"      {ansi.RED}MAP PAST END{ansi.RESET} "
                f"{ansi.DIM}— the declared support map is longer than the payload{ansi.RESET}"
            )
        if e.get("unmapped"):
            print(f"      {ansi.YELLOW}UNMAPPED{ansi.RESET} {','.join(map(label, e['unmapped']))}")
        if e.get("unverified_mapped"):
            byts = ",".join(map(label, e["unverified_mapped"]))
            print(f"      {ansi.YELLOW}UNVERIFIED{ansi.RESET} {byts}")
        for bf in e.get("incomplete_bitfields") or []:
            have = ",".join(map(str, bf["have"]))
            miss = ",".join(map(str, bf["missing"]))
            whole = f" {ansi.DIM}(also read whole){ansi.RESET}" if bf.get("also_whole") else ""
            ns = bf.get("not_signals")
            extra = f" {ansi.DIM}(+{len(ns)} not signals){ansi.RESET}" if ns else ""
            print(
                f"      {ansi.YELLOW}BITS{ansi.RESET} {label(bf['byte'])} "
                f"have{{{have}}} missing{{{miss}}}{whole}{extra}"
            )
        outside = e.get("outside_map") or []
        hard = [o for o in outside if not o["continuation"]]
        if hard:
            reads = ", ".join(f"{o['signal']} ({_where(o, label)})" for o in hard)
            print(f"      {ansi.RED}OUTSIDE MAP{ansi.RESET} {reads}")
        soft = [o for o in outside if o["continuation"]]
        if soft:
            reads = ", ".join(f"{o['signal']} ({_where(o, label)})" for o in soft)
            print(
                f"      {ansi.DIM}FIELD CONTINUATION {reads} — unmarked bit directly above a "
                f"mark{ansi.RESET}"
            )
        if e.get("past_end"):
            reads = ", ".join(
                f"{pe['signal']} ({','.join(map(label, pe['bytes']))})" for pe in e["past_end"]
            )
            last = label(int(e.get("frame_len") or 1) - 1)
            print(
                f"      {ansi.RED}PAST END{ansi.RESET} {reads} "
                f"{ansi.DIM}— payload ends at {last}{ansi.RESET}"
            )
    print()


def render_health(rows, checked: int, scoped: bool) -> None:
    kinds = Counter(f.kind for *_, found in rows for f in found)
    in_scope = " in scope" if scoped else ""
    if not rows:
        print(f"No signal findings among {checked} signal(s) checked{in_scope}.")
        return
    summary = ", ".join(f"{n} {k}" for k, n in sorted(kinds.items()))
    print(
        f"\n{ansi.BOLD}Signal health{ansi.RESET} — {len(rows)} of {checked} signal(s) with "
        f"findings{in_scope} ({summary})\n"
    )
    last = None
    for ecu, pid, name, verified, findings in rows:
        if (ecu, pid) != last:
            print(f"  {ansi.BOLD}{ansi.CYAN}{ecu} {pid}{ansi.RESET}")
            last = (ecu, pid)
        mark = f" {ansi.DIM}(verified){ansi.RESET}" if verified else ""
        print(f"    {ansi.BOLD}{name}{ansi.RESET}{mark}")
        for f in findings:
            color = ansi.RED if f.kind in ("range", "signed") and verified else ansi.YELLOW
            print(f"      {color}{f.kind:<13}{ansi.RESET} {ansi.DIM}{f.detail}{ansi.RESET}")
    print()
