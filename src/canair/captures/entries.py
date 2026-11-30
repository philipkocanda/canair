"""Helpers over flat capture entries: JSON shaping, keying, dedup, and grouping into sessions.

The data layer the ``captures`` command's views and the capture stepper
(:mod:`canair.tui.apps.captures_step.app`) share. An entry is a row of
:func:`canair.captures.store.load_all_captures`; nothing here reads files or prints.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, TypedDict

from canair.captures.actuations import Actuation
from canair.captures.clock import SessionClock
from canair.captures.dates import entry_epoch, entry_offset
from canair.captures.keepmode import EntryKeepMode
from canair.captures.link_events import LinkEvent, event_ms
from canair.captures.store import decoded_preview, entry_path
from canair.captures.types import CaptureEntry, Quality
from canair.profile.model import Profile
from canair.render.clock import format_epoch, iso_utc


def entry_to_dict(e: Mapping[str, Any], *, decoded: bool = True, profile: Profile) -> dict:
    """Serialize a capture entry to a clean, JSON-ready dict.

    Includes the regenerated ``decoded`` preview (param -> formatted value) when
    ``decoded`` is set and a PID definition exists. ``timestamp`` is the capture's instant
    in ISO 8601 UTC (``null`` when untimed); ``file`` names the capture file it is in.
    """
    d = {
        "ecu": e.get("ecu"),
        "ecu_addr": e.get("ecu_addr"),
        "pid": str(e["pid"]) if e.get("pid") is not None else None,
        "timestamp": iso_utc(entry_epoch(e)),
        "file": e.get("file") or None,
        "vehicle_states": e.get("vehicle_states") or None,
        "label": e.get("label") or e.get("session_label") or None,
        "notes": (str(e["notes"]).strip() or None) if e.get("notes") else None,
        "payload": e.get("payload") or None,
        "response": e.get("response") or None,
        "scan_results": e.get("scan_results") or None,
    }
    if decoded:
        d["decoded"] = decoded_preview(e, profile=profile)
    return d


_TIME_FIELDS = frozenset({"at", "until", "at_ms", "until_ms", "at_s", "until_s"})


def timed_json(item: Mapping[str, Any], clock: SessionClock) -> dict:
    """A loaded link event, actuation or gap as ``--json`` carries it.

    Its own fields, with its times as ``timestamp`` and (for an interval) ``until_timestamp``:
    ISO 8601 UTC, whatever form the session stores.
    """
    out = {k: v for k, v in item.items() if k not in _TIME_FIELDS}
    out["timestamp"] = iso_utc(clock.epoch_s(event_ms(item)))
    until = event_ms(item, "until")
    if until is not None:
        out["until_timestamp"] = iso_utc(clock.epoch_s(until))
    return out


def is_hex_payload(payload) -> bool:
    """True if ``payload`` is a byte-diffable hex string.

    The byte-level views (``--diff``/``--step``) render payloads as hex. Some
    legacy captures store a human outcome (e.g. ``"NO DATA"``) under ``payload``
    instead of ``response``; those aren't hex and must be excluded here so the
    hex renderer never chokes on them. Spaces are tolerated (payloads are
    normally stored space-free, uppercase).
    """
    if not payload:
        return False
    s = str(payload).replace(" ", "")
    if not s or len(s) % 2 != 0:
        return False
    try:
        bytes.fromhex(s)
    except ValueError:
        return False
    return True


def capture_key(e: Mapping[str, Any]) -> tuple[str, str]:
    """The (ECU, PID) grouping/diff key for a capture (upper-cased)."""
    return e["ecu"].upper(), str(e["pid"]).upper()


def dedupe_payloads[R: Mapping[str, Any]](payloads: Sequence[R]) -> list[R]:
    """Drop duplicate payloads per (ECU, PID), keeping first-seen order.

    Deduping is scoped to each ECU+PID so identical hex under different PIDs is
    never collapsed together.
    """
    seen: set[tuple[str, str, str]] = set()
    unique: list[R] = []
    for e in payloads:
        ecu, pid = capture_key(e)
        norm = e["payload"].upper().replace(" ", "")
        key = (ecu, pid, norm)
        if key not in seen:
            seen.add(key)
            unique.append(e)
    return unique


def prev_same_index(captures: Sequence[Mapping[str, Any]]) -> list[int | None]:
    """Per position, the nearest earlier index sharing the same (ECU, PID).

    Used by the interleaved step view so byte-diffing compares a capture against
    the previous capture *of the same PID*, not merely the adjacent frame.
    """
    last: dict[tuple[str, str], int] = {}
    out: list[int | None] = []
    for idx, e in enumerate(captures):
        key = capture_key(e)
        out.append(last.get(key))
        last[key] = idx
    return out


def key_ordinals(captures: Sequence[Mapping[str, Any]]) -> list[tuple[int, int]]:
    """Per position, its 1-based ordinal within its (ECU, PID) and that group's total."""
    totals: dict[tuple[str, str], int] = {}
    for e in captures:
        totals[capture_key(e)] = totals.get(capture_key(e), 0) + 1
    seen: dict[tuple[str, str], int] = {}
    out: list[tuple[int, int]] = []
    for e in captures:
        key = capture_key(e)
        seen[key] = seen.get(key, 0) + 1
        out.append((seen[key], totals[key]))
    return out


def group_by_key(captures: list[dict]) -> dict[tuple[str, str], list[dict]]:
    """Group captures by (ECU, PID), preserving first-appearance order of keys."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for e in captures:
        groups.setdefault(capture_key(e), []).append(e)
    return groups


def key_index[R: Mapping[str, Any]](entries: Sequence[R]) -> dict[tuple[str, str], list[R]]:
    """Group payload-bearing ``entries`` by (ECU, PID), for repeated re-selection.

    The step TUI lets the user add/remove PIDs live, which re-selects captures on
    every change. Grouping the whole scoped set once up front makes each rebuild
    proportional to the *selected* keys instead of rescanning every loaded
    capture. Non-hex payloads are excluded, matching :func:`_gather_query`.
    """
    index: dict[tuple[str, str], list[R]] = {}
    for e in entries:
        if not is_hex_payload(e.get("payload")):
            continue
        index.setdefault(capture_key(e), []).append(e)
    return index


def unresolved_state_summary(entries: Sequence[CaptureEntry]) -> tuple[int, int]:
    """``(captures, sessions)`` whose states could not be resolved to an instant.

    Feeds the one-line provenance note a state-grouping or state-filtering view
    prints, in the spirit of :mod:`canair.analysis.fill`'s reported forward fills: a
    span-less multi-state session degrades *loudly*.
    """
    # Keyed by the file's full path: both layers of a layered profile hold the
    # same ``<date>.json`` names, so a bare name would merge unrelated sessions.
    sessions: set[tuple[str, int]] = set()
    n = 0
    for e in entries:
        if e.get("states_resolved", True):
            continue
        n += 1
        sessions.add((e.get("_path") or e.get("file", ""), e.get("_session_idx", 0)))
    return n, len(sessions)


# ---------------------------------------------------------------------------
# Session grouping
# ---------------------------------------------------------------------------


class SessionGroup(TypedDict):
    """Rolled-up per-session accumulator built by :func:`group_sessions`."""

    file: str  # display name
    path: str  # the file a mutation reopens (see capture_store.entry_path)
    session_idx: int
    date: str
    label: str
    version: str
    vehicle_states: list  # the session-level union, not a per-capture resolution
    notes: str
    keep_mode: EntryKeepMode
    transport: str
    quality: Quality | None
    link_events: list[LinkEvent]
    actuations: list[Actuation]
    variant: str  # "" when untagged
    start: str  # the session's ``start``, "" on a legacy session
    n: int
    ecus: dict  # ordered set (dict) of ECU names
    offsets: list[float]  # each timed capture's place on the session clock, in ms
    epochs: list[float]  # each timed capture's instant, epoch seconds
    cap_notes: list  # distinct capture-level notes, first-seen order
    noted: list  # every capture entry carrying a note, in file order


def group_sessions(entries: Sequence[CaptureEntry], *, profile: Profile) -> list[SessionGroup]:
    """Reconstruct per-session metadata from flat capture entries.

    Groups by ``(_path, _session_idx)`` — the true session identity — and rolls
    up each session's date, label, state, session-level notes, capture count,
    the distinct ECUs touched, the time span, any distinct capture-level notes,
    and the noted capture entries themselves (which carry the locators a jump
    target needs). Sessions are returned in chronological order (date, then
    first time).
    """
    groups: dict[tuple[str, int], SessionGroup] = {}
    for e in entries:
        path = str(entry_path(e, profile=profile))
        key = (path, e.get("_session_idx", 0))
        g: SessionGroup | None = groups.get(key)
        if g is None:
            g = {
                "file": e["file"],
                "path": path,
                "session_idx": e.get("_session_idx", 0),
                "date": e.get("date", ""),
                "label": e.get("session_label", ""),
                "version": e.get("session_version", ""),
                # The session's union, never a row's resolved states: a session
                # view answers "what did this recording cover?". Falls back to the
                # row's own states for a hand-built entry (tests, external
                # callers) that predates the per-capture resolution.
                "vehicle_states": e.get("session_states") or e.get("vehicle_states") or [],
                "notes": e.get("session_notes", ""),
                "keep_mode": e.get("keep_mode", ""),
                "transport": e.get("transport", ""),
                "quality": e.get("quality") or None,
                "link_events": list(e.get("session_link_events") or []),
                "actuations": list(e.get("session_actuations") or []),
                "variant": e.get("session_variant", ""),
                "start": e.get("session_start", ""),
                "n": 0,
                "ecus": {},  # ordered set (dict) of ECU names
                "offsets": [],
                "epochs": [],
                "cap_notes": [],  # distinct capture-level notes, first-seen order
                "noted": [],
            }
            groups[key] = g
        g["n"] += 1
        ecu = e.get("ecu") or e.get("ecu_addr") or ""
        if ecu:
            g["ecus"].setdefault(ecu, None)
        offset, epoch = entry_offset(e), entry_epoch(e)
        if offset is not None and epoch is not None:
            g["offsets"].append(offset)
            g["epochs"].append(epoch)
        cn = str(e.get("notes", "")).strip()
        if cn:
            g["noted"].append(e)
            if cn not in g["cap_notes"]:
                g["cap_notes"].append(cn)

    sessions = list(groups.values())
    sessions.sort(key=lambda g: (str(g["date"]), min(g["epochs"]) if g["epochs"] else -math.inf))
    return sessions


def session_span(group: SessionGroup) -> str:
    """When a session's timed captures ran, ``HH:MM:SS-HH:MM:SS`` in the display zone, or ''."""
    if not group["epochs"]:
        return ""
    lo = format_epoch(min(group["epochs"]), "%H:%M:%S")
    hi = format_epoch(max(group["epochs"]), "%H:%M:%S")
    return lo if lo == hi else f"{lo}-{hi}"
