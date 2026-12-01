"""Editing a saved session: its notes, transport, variant, states, spans and removal."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from canair.captures import io as capture_io
from canair.captures.clock import SessionClock, session_clock
from canair.captures.keepmode import KeepMode, PersistedKeepMode, persisted_keep_mode
from canair.captures.state_inference import (
    DEFAULT_CYCLE_TOL_S,
    infer_session_states,
    session_state_spans,
)
from canair.captures.store import flatten_session
from canair.captures.types import (
    CaptureFile,
    CaptureSession,
    StateSpans,
    StateSpanSource,
)
from canair.ecus.pids import build_ecu_index, load_pids
from canair.install.build_info import full_version
from canair.profile.model import Profile
from canair.states.spans import StateSpan
from canair.states.tokens import parse_states as _parse_states
from canair.states.vocabulary import load_states


def _write_captures_file(fpath: Path, data: CaptureFile) -> None:
    """Serialize a capture-file dict back to disk (JSON)."""
    capture_io.dump_capture_file(fpath, data)


def set_capture_note(fpath: Path, session_idx: int, capture_idx: int, note: str) -> None:
    """Set (or clear) the ``notes`` field on one capture, addressed by index.

    A non-empty ``note`` is stored verbatim; an empty/blank note removes the
    field entirely. Raises IndexError if the indices don't resolve.
    """
    data = capture_io.load_capture_file(fpath)
    cap = data["sessions"][session_idx]["captures"][capture_idx]
    note = note.strip()
    if note:
        cap["notes"] = note
    else:
        cap.pop("notes", None)
    _write_captures_file(fpath, data)


def set_session_field(session: CaptureSession, key: str, value: object) -> None:
    """Set ``key`` on a session (a falsy ``value`` removes it), keeping ``captures`` last.

    A key added to a session that lacked it would otherwise land *after* the
    (potentially huge) ``captures`` array, burying the metadata the on-disk field
    order keeps at the top (see ``TestSessionFieldOrder``).
    """
    # Dynamic-key access: every caller passes a CaptureSession field name.
    fields = cast(dict, session)
    if value:
        fields[key] = value
    else:
        fields.pop(key, None)
    if "captures" in fields:
        fields["captures"] = fields.pop("captures")


def set_session_transport(fpath: Path, session_idx: int, transport: str) -> None:
    """Set (or clear) the ``transport`` provenance on one session, by index.

    For correcting a session recorded with the wrong label — before every save
    path read it off the live client, the one-shot producers re-resolved the
    configuration and so ignored ``--transport``/``--wican`` and fallback. An
    empty ``transport`` removes the field. Raises IndexError if the index doesn't
    resolve.
    """
    data = capture_io.load_capture_file(fpath)
    session = data["sessions"][session_idx]
    set_session_field(session, "transport", transport.strip())
    _write_captures_file(fpath, data)


def set_session_variant(fpath: Path, session_idx: int, variant: str) -> None:
    """Set (or clear) the ``variant`` tag on one session, by index.

    The tag's ``attribution`` becomes ``asserted``: a person said which car it was,
    after the fact. An empty ``variant`` removes the tag and its attribution. Raises
    IndexError if the index doesn't resolve.
    """
    data = capture_io.load_capture_file(fpath)
    session = data["sessions"][session_idx]
    variant = variant.strip()
    set_session_field(session, "variant", variant)
    attribution = dict(session.get("attribution") or {})
    if variant:
        attribution["variant"] = "asserted"
    else:
        attribution.pop("variant", None)
    set_session_field(session, "attribution", attribution)
    _write_captures_file(fpath, data)


def set_session_note(fpath: Path, session_idx: int, note: str) -> None:
    """Set (or clear) the ``notes`` field on one session, addressed by index.

    A non-empty ``note`` is stored verbatim; an empty/blank note removes the
    field entirely. Raises IndexError if the index doesn't resolve. Use this
    instead of hand-editing a session's ``notes`` in a capture file.
    """
    data = capture_io.load_capture_file(fpath)
    session = data["sessions"][session_idx]
    set_session_field(session, "notes", note.strip())
    _write_captures_file(fpath, data)


def set_session_keep_mode(
    fpath: Path, session_idx: int, keep_mode: KeepMode | PersistedKeepMode | None
) -> None:
    """Set (or clear) the ``keep_mode`` field on one session, addressed by index.

    Only ``"changes"`` (run-length) and ``"unique"`` (legacy global dedup) are
    meaningful — they tell later analysis how the payloads were deduplicated; any
    other value clears the field. Use this to backfill sessions captured before
    ``keep_mode`` was persisted, instead of hand-editing a capture file.
    """
    data = capture_io.load_capture_file(fpath)
    session = data["sessions"][session_idx]
    set_session_field(session, "keep_mode", persisted_keep_mode(keep_mode))
    _write_captures_file(fpath, data)


def set_session_states(fpath: Path, session_idx: int, vehicle_states) -> None:
    """Set (or clear) the ``vehicle_states`` field on one session, by index.

    ``vehicle_states`` is normalized to a token list (a comma-separated string or
    a list are both accepted); a non-empty list is stored, an empty one removes
    the field. Raises IndexError if the index doesn't resolve. Use this instead
    of hand-editing a session's ``vehicle_states`` in a capture file — e.g. to
    back-fill a session that reconciled with an empty state before the monitor's
    span-aware state back-fill existed.
    """
    data = capture_io.load_capture_file(fpath)
    session = data["sessions"][session_idx]
    set_session_field(session, "vehicle_states", _parse_states(vehicle_states))
    _write_captures_file(fpath, data)


def set_session_state_spans(
    fpath: Path,
    session_idx: int,
    spans,
    *,
    source: str = "backfill",
    version: str | None = None,
) -> None:
    """Set (or clear) the ``state_spans`` block on one session, by index.

    An empty ``spans`` removes the block, so a re-run that can no longer
    reconstruct a timeline leaves no stale one behind. ``source`` records who
    produced it (``live`` while recording, ``backfill`` after the fact), which is
    what lets a back-fill refuse to overwrite live-recorded truth. Raises
    IndexError if the index doesn't resolve.
    """
    data = capture_io.load_capture_file(fpath)
    session = data["sessions"][session_idx]
    block: StateSpans | None = None
    if spans:
        block = {"source": cast("StateSpanSource", source), "spans": list(spans)}
        if version:
            block["version"] = version
    set_session_field(session, "state_spans", block)
    _write_captures_file(fpath, data)


def fill_session_states(
    fpath: Path, session_idx: int = -1, *, cycle_tol: float | None = None, profile: Profile
) -> list[str] | None:
    """Give a just-saved session with no ``vehicle_states`` the states its payloads show.

    The offline stand-in for the monitor's live back-fill, for a recording whose writer died
    before it could write one (a recovered journal): the same inference
    ``--backfill-states`` fills an unset session with. Returns the states written, or
    ``None`` when the session already has states or nothing could be inferred. Never
    raises, for the reason :func:`annotate_session_spans` gives.
    """
    try:
        data = capture_io.load_capture_file(fpath)
        sessions = data.get("sessions") or []
        if not sessions:
            return None
        idx = session_idx if session_idx >= 0 else len(sessions) - 1
        session = sessions[idx]
        if _parse_states(session.get("vehicle_states") or []):
            return None
        rules = load_states(profile=profile)
        if not any(r.predicate is not None for r in rules):
            return None
        entries = flatten_session(fpath, idx, session, profile=profile)
        inferred = infer_session_states(
            [e for e in entries if e.get("payload")],
            rules,
            build_ecu_index(load_pids(profile=profile)),
            cycle_tol=cycle_tol if cycle_tol is not None else DEFAULT_CYCLE_TOL_S,
            profile=profile,
        ).inferred
        if not inferred:
            return None
        set_session_field(session, "vehicle_states", list(inferred))
        _write_captures_file(fpath, data)
        return list(inferred)
    except Exception:
        return None


def annotate_session_spans(
    fpath: Path, session_idx: int = -1, *, cycle_tol: float | None = None, profile: Profile
) -> list[StateSpan] | None:
    """Derive and store the ``state_spans`` timeline for a just-saved session.

    Called right after a session lands on disk, so a recording is queryable at
    per-capture state resolution without a manual back-fill. It reconstructs the
    timeline from the *saved payloads* (:func:`canair.captures.state_inference.session_state_spans`)
    rather than from what the monitor happened to suggest per cycle — the same
    single model ``--backfill-state-spans`` uses, on strictly better evidence
    (every decoded signal, not just the ones the live suggester had fresh).

    Returns the spans written, or ``None`` when there was nothing to record (a
    single-state session, no decodable evidence, or a profile with no ``when:``
    predicates). Never raises: a failure here must not lose the captures that were
    just saved, so the session simply keeps its state union.
    """
    try:
        data = capture_io.load_capture_file(fpath)
        sessions = data.get("sessions") or []
        if not sessions:
            return None
        idx = session_idx if session_idx >= 0 else len(sessions) - 1
        session = sessions[idx]
        recorded = _parse_states(session.get("vehicle_states") or [])
        if len(recorded) <= 1:
            return None  # nothing temporal to disambiguate

        rules = load_states(profile=profile)
        if not any(r.predicate is not None for r in rules):
            return None
        entries = flatten_session(fpath, idx, session, profile=profile)
        result = session_state_spans(
            recorded,
            [e for e in entries if e.get("payload")],
            rules,
            build_ecu_index(load_pids(profile=profile)),
            cycle_tol=cycle_tol if cycle_tol is not None else DEFAULT_CYCLE_TOL_S,
            profile=profile,
        )
        if not result.is_timeline:
            return None
        set_session_state_spans(fpath, idx, result.spans, source="record", version=full_version())
        return list(result.spans)
    except Exception:
        return None


@dataclass(frozen=True, slots=True)
class Deletion:
    """What :func:`delete_captures` removed from one file.

    ``pruned`` counts the state spans and link events dropped from the end of a trimmed session.
    """

    deleted: int
    removed_sessions: int
    pruned: int


def delete_captures(fpath: Path, locators: Iterable[tuple[int, int]]) -> Deletion:
    """Delete captures, addressed by ``(session_idx, capture_idx)``, rewriting the file once.

    Every locator is checked before anything changes, so an index that does not resolve raises
    IndexError and leaves the file as it was. A session left with no capture is removed.

    When a deletion removes the end of a session, the state spans and link events that begin
    after its new last capture describe nothing that remains, so they go too
    (:func:`_prune_past_end`). The session's ``vehicle_states`` and ``quality`` keep describing
    the whole recording, and its actuations stay: they record what was sent to the car.
    """
    doomed: dict[int, set[int]] = {}
    for session_idx, capture_idx in locators:
        doomed.setdefault(session_idx, set()).add(capture_idx)
    with capture_io.write_lock(fpath.parent):
        data = capture_io.load_capture_file(fpath)
        sessions = data["sessions"]
        for session_idx, indices in doomed.items():
            if not 0 <= session_idx < len(sessions):
                raise IndexError(f"session index {session_idx} out of range")
            size = len(sessions[session_idx]["captures"])
            if any(not 0 <= i < size for i in indices):
                raise IndexError(f"capture index out of range for session {session_idx}")
        deleted = pruned = 0
        for session_idx, indices in doomed.items():
            session = sessions[session_idx]
            captures = session["captures"]
            old_end = _last_offset(session, captures)
            session["captures"] = [c for i, c in enumerate(captures) if i not in indices]
            deleted += len(indices)
            new_end = _last_offset(session, session["captures"])
            if old_end is not None and new_end is not None and new_end < old_end:
                pruned += _prune_past_end(cast(dict, session), new_end)
        emptied = [i for i in doomed if not sessions[i]["captures"]]
        for session_idx in sorted(emptied, reverse=True):
            del sessions[session_idx]
        _write_captures_file(fpath, data)
    return Deletion(deleted=deleted, removed_sessions=len(emptied), pruned=pruned)


def delete_capture(fpath: Path, session_idx: int, capture_idx: int) -> bool:
    """Delete one capture, addressed by index. Returns True if its (now empty)
    session was removed too. Raises IndexError if the indices don't resolve.
    """
    return delete_captures(fpath, [(session_idx, capture_idx)]).removed_sessions > 0


def _last_offset(session: Mapping[str, Any], captures: Sequence[Mapping[str, Any]]) -> float | None:
    """Where the last timed capture of a session sits on its clock, or None when none is timed."""
    clock = session_clock(session)
    offsets = [offset for cap in captures if (offset := clock.row(cap)[0]) is not None]
    return max(offsets) if offsets else None


def _prune_past_end(session: dict[str, Any], end: float) -> int:
    """Drop the state spans and link events that begin after ``end``; return how many went.

    ``end`` is where the session's last remaining capture sits on its clock. An item whose time
    cannot be read stays.
    """
    clock = session_clock(session)
    dropped = 0
    block = session.get("state_spans")
    if isinstance(block, dict) and isinstance(block.get("spans"), list):
        kept = [s for s in block["spans"] if not _begins_after(clock, s, end)]
        dropped += len(block["spans"]) - len(kept)
        block["spans"] = kept
    events = session.get("link_events")
    if isinstance(events, list):
        kept = [e for e in events if not _begins_after(clock, e, end)]
        dropped += len(events) - len(kept)
        if kept:
            session["link_events"] = kept
        else:
            del session["link_events"]
    return dropped


def _begins_after(clock: SessionClock, item: Any, end: float) -> bool:
    if not isinstance(item, Mapping):
        return False
    at = clock.mark(item)
    return at is not None and at > end
