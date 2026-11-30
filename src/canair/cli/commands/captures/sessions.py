"""Aggregate views over capture *metadata*: ``--summary`` and ``--sessions``.

Neither view decodes a payload — they answer "what is in the captures?" from the
session envelopes alone (counts per ECU/date, and the session table of contents
with each session's span, state, label, notes, transport and quality). The
payload-level views live in :mod:`listing` and :mod:`diff`.
"""

import re
import sys
from collections import defaultdict
from collections.abc import Mapping, Sequence

from canair.analysis.fill import format_hold_duration
from canair.captures.clock import SessionClock, session_clock
from canair.captures.entries import SessionGroup, group_sessions, session_span
from canair.captures.inferred_gaps import infer_gaps
from canair.captures.link_events import (
    BACKOFF,
    DISCONNECT,
    ECU_SILENT,
    PAUSED,
    RESYNC,
    UNPOLLED,
    LinkEvent,
    summarize,
)
from canair.captures.types import CaptureEntry, Quality
from canair.cli.profile_context import active
from canair.core.terminal import terminal_columns, truncate_text
from canair.profile.model import ProfileError
from canair.render import ansi, glyphs, messages
from canair.render.clock import format_epoch, format_time
from canair.states.tokens import join_states as _join_states
from canair.variants import VariantsError, load_variants

from .query import _dump_json


def cmd_summary(entries: Sequence[CaptureEntry], as_json: bool = False) -> None:
    """Print overview statistics."""
    by_ecu = defaultdict(int)
    by_date = defaultdict(int)
    payloads = 0
    scans = 0
    responses = 0

    for e in entries:
        by_ecu[e["ecu"]] += 1
        by_date[e["date"]] += 1
        if e["payload"]:
            payloads += 1
        elif e["scan_results"]:
            scans += 1
        elif e["response"]:
            responses += 1

    # Count sessions through the same grouping --sessions lists, so the two views
    # can't disagree. Counting distinct (file, label) pairs here used to collapse
    # every same-label session into one — a monitor run that writes many sessions
    # under one label reported a handful instead of hundreds.
    n_sessions = len(group_sessions(entries, profile=active()))

    if as_json:
        _dump_json(
            {
                "files": len({e["file"] for e in entries}),
                "sessions": n_sessions,
                "entries": len(entries),
                "payloads": payloads,
                "scans": scans,
                "responses": responses,
                "by_ecu": dict(sorted(by_ecu.items(), key=lambda x: -x[1])),
                "by_date": dict(sorted(by_date.items())),
            }
        )
        return

    print(f"\n  {ansi.BOLD}Capture Summary{ansi.RESET}")
    print(f"  Files:    {len({e['file'] for e in entries})}")
    print(f"  Sessions: {n_sessions}")
    print(f"  Entries:  {len(entries)} ({payloads} payloads, {scans} scans, {responses} responses)")

    print(f"\n  {ansi.BOLD}By ECU:{ansi.RESET}")
    for ecu, count in sorted(by_ecu.items(), key=lambda x: -x[1]):
        print(f"    {ecu:<12} {count:>4}")

    print(f"\n  {ansi.BOLD}By Date:{ansi.RESET}")
    for day, count in sorted(by_date.items()):
        print(f"    {day}  {count:>4}")
    print()


# ---------------------------------------------------------------------------
# Sessions mode (metadata table of contents)
# ---------------------------------------------------------------------------

_CTRL_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f]")


def _clean(text) -> str:
    """Sanitize a metadata string for terminal display (drop control sequences).

    Also collapses any whitespace run (incl. newlines from YAML block scalars)
    into single spaces so each field renders on one tidy line.
    """
    return " ".join(_CTRL_RE.sub("", str(text)).split())


def _quality_tag(quality: Quality | None) -> str:
    """A colored one-liner flagging a session's recorded drops/errors, or ''.

    Clean sessions (no drops/errors) return an empty string so the TOC stays
    uncluttered; only a session that recorded transport trouble gets a line, in
    yellow, with the exchange total for context.
    """
    if not quality:
        return ""
    drops = (quality.get("drop", 0) or 0) + (quality.get("stale", 0) or 0)
    errs = sum(quality.get(k, 0) or 0 for k in ("no_data", "bus", "decode", "other"))
    parts: list[str] = []
    if drops:
        parts.append(f"drops {drops}")
    if errs:
        parts.append(f"errors {errs}")
    if not parts:
        return ""
    ex = quality.get("exchanges")
    ex_txt = f" {ansi.DIM}/ {ex} exchanges{ansi.RESET}" if ex else ""
    return f"{ansi.YELLOW}{glyphs.WARN} quality: {' '.join(parts)}{ansi.RESET}" + ex_txt


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def _ecu_names(rxs: Sequence[str], names: Mapping[str, str]) -> str:
    return ", ".join(names.get(rx.upper(), rx) for rx in rxs)


def _gaps_tag(
    events: Sequence[LinkEvent], offsets: Sequence[float], names: Mapping[str, str] | None = None
) -> str:
    """A one-liner saying when the recording could not see the car, or ''.

    An open interval (the recording ended inside it) is measured to the session's last
    capture. ``names`` maps a response address (upper-case) to its ECU name.
    """
    if not events:
        return ""
    names = names or {}
    summary = summarize(events, max(offsets) if offsets else None)

    def length(kind: str) -> str:
        return format_hold_duration(summary[kind].seconds)

    parts: list[str] = []
    if s := summary.get(DISCONNECT):
        parts.append(
            f"{ansi.YELLOW}{_plural(s.count, 'disconnect')} ({length(DISCONNECT)}){ansi.RESET}"
        )
    if s := summary.get(PAUSED):
        parts.append(f"paused {s.count}× ({length(PAUSED)})")
    if s := summary.get(ECU_SILENT):
        parts.append(
            f"{ansi.YELLOW}silent: {_ecu_names(s.rxs, names)} ({length(ECU_SILENT)}){ansi.RESET}"
        )
    if s := summary.get(UNPOLLED):
        parts.append(f"unpolled: {_ecu_names(s.rxs, names)} ({length(UNPOLLED)})")
    if s := summary.get(BACKOFF):
        parts.append(f"slowed: {_ecu_names(s.rxs, names)} (up to ×{s.factor})")
    if s := summary.get(RESYNC):
        parts.append(_plural(s.count, "resync"))
    if not parts:
        return ""
    return f"{ansi.YELLOW}{glyphs.WARN} gaps:{ansi.RESET} " + f"{ansi.DIM} · {ansi.RESET}".join(
        parts
    )


def _actuations_tag(entries: Sequence[Mapping], names: Mapping[str, str]) -> str:
    """``actuated: 3 requests · IGPM BC0C, BCM 12A1`` for a session that switched outputs."""
    sent = [e for e in entries if e.get("action") != "held"]
    if not entries:
        return ""
    targets = dict.fromkeys(
        f"{names.get(str(e.get('rx', '')).upper(), e.get('rx', ''))} {e.get('id', '')}"
        for e in entries
    )
    return (
        f"{ansi.BOLD}actuated:{ansi.RESET} {_plural(len(sent), 'request')} "
        f"{ansi.DIM}·{ansi.RESET} {ansi.CYAN}{', '.join(targets)}{ansi.RESET}"
    )


def _inferred(session: SessionGroup) -> list[tuple[float, float]]:
    return infer_gaps(session["offsets"], session["link_events"], session["keep_mode"])


def _clock(session: SessionGroup) -> SessionClock:
    return session_clock({"date": session["date"], "start": session["start"]})


def _clock_text(clock: SessionClock, offset_ms: float, fmt: str = "%H:%M:%S") -> str:
    """A place on the session clock as the display zone's wall clock reads it."""
    moment = clock.instant(offset_ms)
    return format_time(moment, fmt) if moment is not None else "?"


def _inferred_tag(gaps: Sequence[tuple[float, float]], clock: SessionClock) -> str:
    """A dim one-liner for holes the timestamps imply but no link event records, or ''."""
    if not gaps:
        return ""
    total = format_hold_duration(sum(b - a for a, b in gaps) / 1000)
    longest = max(gaps, key=lambda g: g[1] - g[0])
    return (
        f"{ansi.YELLOW}{glyphs.WARN} inferred gaps:{ansi.RESET} "
        f"{ansi.DIM}{len(gaps)} ({total}), longest "
        f"{_clock_text(clock, longest[0])}-{_clock_text(clock, longest[1])} — nothing stored, "
        f"not recorded as a link event{ansi.RESET}"
    )


def _declared_variants() -> dict:
    """The active profile's variants (empty when it declares none or can't be read)."""

    try:
        return load_variants(active())
    except (ProfileError, VariantsError):
        return {}


def cmd_sessions(
    entries: Sequence[CaptureEntry],
    as_json: bool = False,
    max_notes: int = 6,
    limit: int = 0,
) -> None:
    """List capture *sessions* with their metadata — a searchable table of contents.

    Answers "what's in the captures?" without dumping payloads: one block per
    session showing date, time span, state, label, session notes, capture count,
    the ECUs touched, and distinct capture-level notes. Honors the shared scope
    filters (``--since``/``--until``/``--date``/``--state``/``--label``), so e.g.
    ``--sessions --state driving`` is a quick index of every drive.

    ``limit`` keeps the most recent ``limit`` sessions (0 = no cap). A truncated
    view says so: a footer in text, a stderr warning under ``--json`` (whose
    document stays a bare list).
    """
    sessions = group_sessions(entries, profile=active())
    total = len(sessions)
    if limit > 0 and total > limit:
        sessions = sessions[-limit:]
    hidden = total - len(sessions)
    names = {str(e.get("ecu_addr") or "").upper(): e["ecu"] for e in entries if e.get("ecu")}

    if as_json:
        import json

        out = [
            {
                "file": s["file"],
                "date": s["date"],
                "label": s["label"],
                "version": s["version"],
                "vehicle_states": s["vehicle_states"],
                "notes": s["notes"],
                "keep_mode": s["keep_mode"],
                "transport": s["transport"],
                "quality": s["quality"],
                "link_events": s["link_events"],
                "actuations": s["actuations"],
                "inferred_gaps": [
                    {"at": _clock_text(_clock(s), a), "until": _clock_text(_clock(s), b)}
                    for a, b in _inferred(s)
                ],
                "variant": s["variant"] or None,
                "captures": s["n"],
                "ecus": list(s["ecus"]),
                "time_start": format_epoch(min(s["epochs"]), "%H:%M:%S", ms=True)
                if s["epochs"]
                else None,
                "time_end": format_epoch(max(s["epochs"]), "%H:%M:%S", ms=True)
                if s["epochs"]
                else None,
                "capture_notes": s["cap_notes"],
            }
            for s in sessions
        ]
        json.dump(out, sys.stdout, indent=2, default=str)
        print()
        if hidden:
            messages.warning(
                f"showing the latest {len(sessions)} of {total} sessions: "
                "pass --limit 0 for all, or narrow with --since/--last-sessions/--state"
            )
        return

    if not sessions:
        print("  No sessions found.")
        return

    header = f"latest {len(sessions)} of {total}" if hidden else f"{total} total"
    print(f"\n  {ansi.BOLD}Sessions{ansi.RESET} — {header}\n")
    # Only a profile with several variants needs every untagged session called out.
    flag_untagged = len(_declared_variants()) > 1
    for s in sessions:
        clock = _clock(s)
        span = session_span(s)
        state_str = _join_states(s["vehicle_states"])
        state = f"  {ansi.CYAN}{_clean(state_str)}{ansi.RESET}" if state_str else ""
        print(
            f"  {ansi.BOLD}{s['date']}{ansi.RESET}{('  ' + ansi.DIM + span + ansi.RESET) if span else ''}{state}"
        )
        if s["label"]:
            print(f"    {_clean(s['label'])}")
        if s["notes"]:
            print(f"    {ansi.DIM}{_clean(s['notes'])}{ansi.RESET}")
        ecus = ", ".join(s["ecus"]) or "—"
        keep = s.get("keep_mode")
        keep_tag = f" · keep:{keep}" if keep else ""
        transport = s.get("transport")
        transport_tag = f" · {transport}" if transport else ""
        version = s.get("version")
        version_tag = f" · v{version}" if version else ""
        variant = s.get("variant")
        if variant:
            variant_tag = f" · {ansi.CYAN}{variant}{ansi.RESET}{ansi.DIM}"
        elif flag_untagged:
            variant_tag = f" · {ansi.YELLOW}untagged{ansi.RESET}{ansi.DIM}"
        else:
            variant_tag = ""
        print(
            f"    {ansi.DIM}{s['n']} captures · {ecus}{variant_tag}{keep_tag}{transport_tag}"
            f"{version_tag} · {s['file']}{ansi.RESET}"
        )
        # Data-quality footprint: flag any drops/errors recorded for the session
        # (the transport-health provenance) so a suspect capture stands out.
        qtag = _quality_tag(s.get("quality"))
        if qtag:
            print(f"    {qtag}")
        gtag = _gaps_tag(s["link_events"], s["offsets"], names)
        if gtag:
            print(f"    {gtag}")
        itag = _inferred_tag(_inferred(s), clock)
        if itag:
            print(f"    {itag}")
        atag = _actuations_tag(s["actuations"], names)
        if atag:
            print(f"    {atag}")
        # Distinct capture-level notes (RE annotations) — the other place notes live.
        for cn in s["cap_notes"][:max_notes]:
            clean = _clean(cn)
            trunc = truncate_text(clean, max(40, terminal_columns() - len("      note: ")))
            print(f"      {ansi.DIM}note: {trunc}{ansi.RESET}")
        if len(s["cap_notes"]) > max_notes:
            print(
                f"      {ansi.DIM}… +{len(s['cap_notes']) - max_notes} more capture-notes{ansi.RESET}"
            )
        print()
    if hidden:
        # Loud, always-printed (not TTY-gated) so an agent sees hidden sessions.
        print(
            f"  {ansi.YELLOW}… {hidden} more sessions not shown{ansi.RESET} "
            f"(showing latest {len(sessions)} of {total}). "
            f"Use {ansi.BOLD}--limit 0{ansi.RESET} for all, or narrow with "
            f"--since/--last-sessions/--state.\n"
        )
