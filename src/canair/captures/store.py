"""Reading the capture store: load the entries, resolve definitions, decode a value.

The data layer under every capture-consuming surface. It lives in the library, not
beside the ``captures`` command, because non-command modules need it too:
:mod:`canair.analysis.align` and :mod:`canair.captures.dates` load entries, and
:mod:`canair.captures.state_inference` resolves PID definitions.

Its concerns, in dependency order:

* :func:`select_sessions` — the stored sessions a read keeps: the walk of the layers that
  every reader below shares.
* :func:`load_all_captures` — flatten every capture file into one list of rows,
  with the stored RX address resolved to its canonical ECU short name.
* :func:`load_pid_captures` — the same, narrowed to one ECU+PID and reshaped to
  the slim rows the value-centric analysis views consume.
* :func:`count_captures` — how many rows each ECU and PID has, without building one.
* :func:`load_ecu_index` / :func:`resolve_pid_defs` — look up a PID's parameters
  and its ECU's TX id.
* :func:`decoded_preview` — regenerate a capture's decoded parameter values.

Presentation (colour, JSON shaping, the QUERY mini-language) stays in the command
layer: see :mod:`canair.cli.commands.captures.query`.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from canair.captures import io as capture_io
from canair.captures import merge as captures_merge
from canair.captures.actuations import session_actuations
from canair.captures.clock import session_clock
from canair.captures.decode import _decode_payload
from canair.captures.folding import CaptureFormatError, expand_captures, stored_polls
from canair.captures.link_events import session_link_events
from canair.captures.tags import EVERY_SESSION, note_untagged, read_scope
from canair.captures.types import CaptureEntry
from canair.ecus.pids import build_ecu_index, load_pids, register_derived_cache
from canair.ecus.registry import build_rx_index, ecu_name_from_ref
from canair.privacy import sensitive
from canair.profile.model import Profile
from canair.render import messages
from canair.states.spans import state_resolver
from canair.states.tokens import state_tokens
from canair.uds.support_map import map_byte_indices
from canair.variants import tags as variant_tags

# Decoded parameter values are NOT stored in capture files (they are derived data): they are
# regenerated on demand from the payload and the PID definitions. The PID index is built once,
# keyed by the profile's cache key so a profile switch never decodes with the previous car's
# definitions; an ECU edit drops it through the clear hook.
_decoders: dict[str, tuple[Any, Any]] = {}


def _clear_decode_index() -> None:
    """Drop the PID indexes (registered with canair.ecus.pids.clear_cache)."""
    _decoders.clear()


def _decoder(profile: Profile) -> tuple[Any, Any] | None:
    """``(decode function, ECU index)`` for ``profile``, or None when unavailable."""
    try:
        key = profile.cache_key
        if key not in _decoders:
            _decoders[key] = (_decode_payload, build_ecu_index(load_pids(profile)))
            register_derived_cache(_clear_decode_index)
        return _decoders[key]
    except Exception:
        return None


def decoded_preview(entry: Mapping[str, Any], *, profile: Profile) -> dict | None:
    """Regenerate decoded parameter values for a capture entry, or None.

    Lazily loads PID definitions on first use. Returns ``param_name -> "value unit"`` strings.
    """
    payload = entry.get("payload")
    ecu = entry.get("ecu")
    pid = entry.get("pid")
    if not payload or not ecu or not pid:
        return None

    decoder = _decoder(profile)
    if decoder is None:
        return None
    decode, ecu_index = decoder
    try:
        return decode(ecu, str(pid), payload, {}, ecu_index=ecu_index)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Per-capture state resolution
# ---------------------------------------------------------------------------


def session_spans(session: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The ``state_spans.spans`` list of a session, or ``[]``.

    A malformed block (hand-edited, or from a future version) yields no spans rather than
    raising: :func:`canair.states.spans.state_resolver` then falls back to the session union
    and flags the row.
    """
    block = session.get("state_spans")
    if not isinstance(block, Mapping):
        return []
    spans = block.get("spans")
    if not isinstance(spans, list):
        return []
    return [s for s in spans if isinstance(s, Mapping)]


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------


def flatten_session(
    path: Path,
    session_idx: int,
    session: Mapping[str, Any],
    rx_index: dict[int, str] | None = None,
    *,
    pairs: Collection[tuple[str, str]] | None = None,
    profile: Profile,
) -> list[CaptureEntry]:
    """Flatten one session into per-capture entries, resolving each row's states.

    The unit of :func:`load_all_captures`, split out so a caller holding a single
    session (a save-time hook annotating what it just wrote) can resolve it
    without paying for the whole store.

    Takes the file's ``path`` so each row carries the display ``file`` and the ``_path``. Each
    row carries its instant as ``epoch_s`` (:mod:`canair.captures.clock`), derived once here.
    ``pairs`` (upper-case ``(ECU, PID)``) builds a row only for a capture of one of them. A
    skipped capture still counts: ``_capture_idx`` is the capture's position in the whole
    session, so a row names the same capture with or without the filter.
    """
    rx_index = rx_index if rx_index is not None else _rx_index(profile=profile)
    date = session.get("date", "")
    label = session.get("label", "")
    version = session.get("version", "")
    vehicle_states = state_tokens(session.get("vehicle_states"))
    spans = session_spans(session)
    clock = session_clock(session)
    start = str(session.get("start") or "") if clock.utc else ""
    span_at = [clock.mark(s) or 0.0 for s in spans]
    resolve_states = state_resolver(vehicle_states, spans, span_at)
    session_notes = session.get("notes", "")
    keep_mode, transport = session.get("keep_mode", ""), session.get("transport", "")
    quality = session.get("quality") or None
    link_events, actuations = session_link_events(session), session_actuations(session)
    # Everything below is the session's, not the capture's: built once, and shared by its rows.
    session_states = list(vehicle_states)
    session_variant = str(session.get("variant") or "")
    session_revs = variant_tags.session_revisions(session)
    ecu_names: dict[str, str] = {}
    pids = {pid for _ecu, pid in pairs} if pairs is not None else None

    captures = capture_io.session_captures(session, path, session_idx)
    path_str = str(path)
    entries: list[CaptureEntry] = []
    for c_idx, cap in enumerate(captures):
        if pids is not None and str(cap.get("pid", "")).upper() not in pids:
            continue
        raw_ecu = capture_io.capture_rx(cap)
        if raw_ecu and raw_ecu not in ecu_names:
            ecu_names[raw_ecu] = ecu_name_from_ref(raw_ecu, rx_index, profile=profile)
        ecu = ecu_names.get(raw_ecu, "")
        if pairs is not None and (ecu.upper(), str(cap.get("pid", "")).upper()) not in pairs:
            continue
        cap_time = cap.get("time", "")
        offset, epoch = clock.row(cap)
        states, resolved = resolve_states(offset)
        entries.append(
            {
                "file": path.name,
                "date": date,
                "session_start": start,
                "session_label": label,
                "session_version": version,
                "vehicle_states": states,
                "session_states": session_states,
                "states_resolved": resolved,
                "session_notes": session_notes,
                "session_variant": session_variant,
                "session_revisions": session_revs,
                "keep_mode": keep_mode,
                "transport": transport,
                "quality": quality,
                "session_link_events": link_events,
                "session_actuations": actuations,
                "ecu": ecu,
                "ecu_addr": raw_ecu,
                "pid": cap.get("pid", ""),
                "payload": cap.get("payload"),
                "response": cap.get("response"),
                "scan_results": cap.get("scan_results"),
                "notes": cap.get("notes", ""),
                "time": cap_time,
                "t_ms": offset,
                "epoch_s": epoch,
                "label": cap.get("label", ""),
                "_path": path_str,
                "_session_idx": session_idx,
                "_capture_idx": c_idx,
            }
        )
    return entries


def _rx_index(profile: Profile) -> dict[int, str]:
    """The rx-address → ECU-name index, tolerating an unreadable registry."""

    try:
        return build_rx_index(profile=profile)
    except Exception:
        return {}


def entry_path(
    entry: Mapping[str, Any], captures_dir: Path | None = None, *, profile: Profile
) -> Path:
    """The capture file a mutation must reopen for ``entry``.

    Rows from :func:`load_all_captures` carry the resolved ``_path``; ``file`` is
    only the display name, so joining it onto a captures dir guesses at the owning
    directory and guesses wrong as soon as reads span more than one (a layered
    profile, or a caller passing an explicit ``captures_dir``). ``captures_dir`` is
    the fallback for a hand-built row that has no locator.
    """
    located = entry.get("_path")
    if located:
        return Path(located)
    return capture_io.resolve_captures_dir(captures_dir, profile=profile) / entry["file"]


def select_sessions(
    captures_dir: Path | None = None,
    *,
    window: capture_io.Window | None = None,
    folded: bool = False,
    profile: Profile,
) -> list[tuple[Path, int, Mapping[str, Any]]]:
    """``(file, index in the file, session)`` for every stored session a read keeps, in order.

    The one walk of the store, so the rows (:func:`load_all_captures`) and the counts
    (:func:`count_captures`) come from the same sessions. A **layered** profile is read across
    every layer (base first, then the user's overlay), and an explicit ``captures_dir`` alone.
    Kept are the sessions of the files ``window`` can reach, in the profile's variant and
    revision scope (:func:`canair.captures.tags.read_scope`; an explicit directory is never
    scoped), each recording once (:func:`canair.captures.merge.distinct_sessions`).

    ``folded`` leaves each session's captures as stored. Content is still compared expanded,
    so the same sessions are kept either way.
    """
    layers = capture_io.resolve_capture_layers(captures_dir, profile=profile)
    scope = read_scope(profile) if captures_dir is None else EVERY_SESSION
    files = [f for layer in layers if layer.is_dir() for f in capture_io.iter_capture_files(layer)]
    read = capture_io.files_in_window(files, window) if window is not None else None
    untagged = 0
    stored: list[tuple[int, Path, int, Mapping[str, Any]]] = []
    for li, layer in enumerate(layers):
        if not layer.is_dir():
            continue
        capture_io.ensure_migrated(layer)
        for fpath in capture_io.iter_capture_files(layer):
            if read is not None and fpath not in read:
                continue
            for s_idx, session in capture_io.load_sessions(fpath, folded=folded):
                if scope.several and variant_tags.session_variant(session) is None:
                    untagged += 1
                if scope.keeps(session):
                    stored.append((li, fpath, s_idx, session))
    note_untagged(untagged, scope)
    digest = _expanded_digest if folded else captures_merge.session_digest
    return [stored[n][1:] for n in captures_merge.distinct_sessions(stored, digest)]


def _expanded_digest(session: Mapping[str, Any]) -> bytes:
    """The content digest of a session read folded: that of its expanded form."""
    captures = session.get("captures")
    if isinstance(captures, list):
        session = {**session, "captures": expand_captures(captures)}
    return captures_merge.session_digest(session)


def load_all_captures(
    captures_dir: Path | None = None,
    *,
    pairs: Collection[tuple[str, str]] | None = None,
    on_session: Callable[[Path, int, Mapping[str, Any]], None] | None = None,
    window: capture_io.Window | None = None,
    profile: Profile,
) -> list[CaptureEntry]:
    """Load all capture files and return a flat list of (session, capture) tuples.

    Each entry is a :class:`~canair.captures.types.CaptureEntry` dict: file, date, session_label,
    session_version, vehicle_states, session_states, states_resolved, session_notes, keep_mode,
    transport, quality, ecu, ecu_addr, pid, payload, response, scan_results, notes, time,
    t_ms, epoch_s, session_start, label. ``t_ms`` is the row's place on its session clock and
    ``epoch_s`` its instant (:mod:`canair.captures.clock`), on either clock. ``time`` is the
    stored legacy time string, empty on a UTC session: read ``t_ms`` or ``epoch_s`` instead.

    ``vehicle_states`` is the capture's states **resolved to its own timestamp**
    through the session's ``state_spans`` (:func:`canair.states.spans.state_resolver`), which
    is what makes ``--state CHARGING`` mean "sampled while charging" rather than
    "from a session that charged at some point". ``session_states`` keeps the
    session-level union for session views, and ``states_resolved`` is False when
    the row fell back to that union.

    On disk the capture stores the ECU CAN *response* address under ``rx``
    (e.g. ``"0x7EC"``; read tolerantly via :func:`capture_io.capture_rx`, which
    also accepts the legacy ``ecu`` key). It is resolved to the canonical short
    name in the entry's ``ecu`` field for display/joins, with the raw address
    preserved in ``ecu_addr``.

    Plus internal locator keys (``_path``, ``_session_idx``, ``_capture_idx``) that
    address the capture within its source file, for in-place edits/deletes.

    Which sessions are read, across the layers of a layered profile and each recording once,
    is :func:`select_sessions`. Layers are not merged into synthetic documents: each session is
    flattened from the file it actually lives in, so the locators stay true to disk and a
    mutation reopens the right file.

    ``pairs`` (``(ECU, PID)``, any case) builds a row only for a capture of one of them: a view
    of one PID needs no more. ``on_session(path, index, session)`` sees every session kept, with
    all its captures, before any row is dropped. The sensitive-PID note counts the rows asked for.

    ``window`` (:func:`canair.captures.dates.scope_window`) lets the loader leave out the files
    that cannot hold a row in it (:func:`canair.captures.io.files_in_window`), and so the sessions
    in them. Only a caller that filters the rows by the same dates may pass it: the rows it gets
    can still lie outside the window, and the notes about untagged and sensitive captures count
    only the sessions read.
    """
    rx_index = _rx_index(profile)
    wanted = {(e.upper(), p.upper()) for e, p in pairs} if pairs is not None else None
    entries: list[CaptureEntry] = []
    for fpath, s_idx, session in select_sessions(captures_dir, window=window, profile=profile):
        if on_session is not None:
            on_session(fpath, s_idx, session)
        entries.extend(
            flatten_session(fpath, s_idx, session, rx_index, pairs=wanted, profile=profile)
        )
    entries = _hide_sensitive(entries, captures_dir, profile)
    if len(capture_io.resolve_capture_layers(captures_dir, profile=profile)) > 1:
        # Within one store, file order already is chronological; across layers it
        # is not, and a stable sort leaves the single-layer result untouched.
        entries.sort(key=capture_order)
    return entries


def count_captures(*, profile: Profile) -> Counter[tuple[str, str]]:
    """How many rows :func:`load_all_captures` returns per ``(ECU, PID)``, both upper-case.

    For a caller that needs the numbers and no row (``canair ecu``). The captures are counted
    as stored, a row and the repeats folded into it at once
    (:func:`canair.captures.folding.stored_polls`), so no repeat is expanded and no entry is
    built. A gap list that only expansion can refuse is counted as it stands.
    """
    rx_index = _rx_index(profile)
    sset = sensitive.set_for_captures(None, profile=profile)
    counts: Counter[tuple[str, str]] = Counter()
    names = {"": ""}
    hidden = 0
    for path, index, session in select_sessions(folded=True, profile=profile):
        captures = capture_io.session_captures(session, path, index)
        polls: Counter[tuple[str, str]] = Counter()
        try:
            for cap in captures:
                polls[(capture_io.capture_rx(cap), str(cap.get("pid", "")))] += stored_polls(cap)
        except CaptureFormatError as e:
            raise CaptureFormatError(f"{path.name}: {e}") from e
        for (rx, pid), n in polls.items():
            if rx not in names:
                names[rx] = ecu_name_from_ref(rx, rx_index, profile=profile)
            if sset and sset.has(names[rx], pid):
                # Only a hand-redacted row of a sensitive PID is ever shown.
                shown = sum(
                    stored_polls(c)
                    for c in captures
                    if sensitive.is_redacted(c)
                    and (capture_io.capture_rx(c), str(c.get("pid", ""))) == (rx, pid)
                )
                hidden, n = hidden + n - shown, shown
            if n:
                counts[(names[rx].upper(), pid.upper())] += n
    _note_hidden(hidden)
    return counts


def capture_order(entry: Mapping[str, Any]) -> tuple[str, float]:
    """A loaded row's chronological sort key: its date, then its instant.

    An untimed row sorts first in its day, as it did when rows sorted by time string.
    """
    epoch = entry["epoch_s"] if "epoch_s" in entry else session_clock(entry).row(entry)[1]
    return (entry.get("date") or "", -math.inf if epoch is None else epoch)


_noted_sensitive: list[int] = []


def _hide_sensitive(
    entries: list[CaptureEntry], captures_dir: Path | None, profile: Profile
) -> list[CaptureEntry]:
    """``entries`` minus every reply to a sensitive PID, said once per process.

    Nothing writes one any more (:mod:`canair.privacy.sensitive`), but a PID marked
    sensitive after it was recorded still has history on disk. Leaving it out here
    keeps it off every analysis and display; ``captures purge-sensitive`` removes it.
    """

    sset = sensitive.set_for_captures(captures_dir, profile=profile)
    if not sset:
        return entries
    kept = [
        e
        for e in entries
        if sensitive.is_redacted(e) or not sset.has(e.get("ecu", ""), e.get("pid", ""))
    ]
    _note_hidden(len(entries) - len(kept))
    return kept


def _note_hidden(hidden: int) -> None:
    """Say once per process that ``hidden`` captures of sensitive PIDs were left out."""
    if hidden and not _noted_sensitive:
        _noted_sensitive.append(hidden)
        messages.note(
            f"{hidden} capture(s) of sensitive PIDs hidden — remove them with "
            "`canair captures purge-sensitive`."
        )


def load_pid_captures(
    ecu: str, pid: str, *, window: capture_io.Window | None = None, profile: Profile
) -> list[dict]:
    """Every payload capture for one ECU+PID, as the slim rows the analysis verbs use.

    Narrows :func:`load_all_captures` to a single ECU+PID (both matched
    case-insensitively, with the stored RX address already resolved to its
    canonical short name) and reshapes each row to the keys the value-centric
    views and the ``capture_dates`` scope filters read: ``file``, ``date``,
    ``label`` (the *session* label), ``vehicle_states`` (resolved per capture),
    ``session_states``, ``states_resolved``, ``payload``, ``notes``, ``time``, ``t_ms``,
    ``epoch_s``, ``session_start``, ``keep_mode``. Captures with no payload are skipped.
    ``window`` is :func:`load_all_captures`'s.
    """
    entries: list[dict] = []
    for e in load_all_captures(pairs=[(ecu, pid)], window=window, profile=profile):
        if not e.get("payload"):
            continue
        entries.append(
            {
                "file": e.get("file", ""),
                "date": str(e.get("date", "")),
                "label": e.get("session_label", ""),
                "vehicle_states": list(e.get("vehicle_states") or []),
                "session_states": list(e.get("session_states") or []),
                "states_resolved": e.get("states_resolved", True),
                "payload": e["payload"],
                "notes": e.get("notes", ""),
                "time": e.get("time", ""),
                "t_ms": e.get("t_ms"),
                "epoch_s": e.get("epoch_s"),
                "session_start": e.get("session_start", ""),
                "keep_mode": e.get("keep_mode", ""),
                "_path": e.get("_path", ""),
                "_session_idx": e.get("_session_idx", 0),
                "session_revisions": e.get("session_revisions") or {},
            }
        )
    return entries


# ---------------------------------------------------------------------------
# PID definition resolution
# ---------------------------------------------------------------------------


class PidDefs(NamedTuple):
    """A resolved PID definition for one (ECU, PID) pair, as the capture views need it."""

    parameters: dict
    tx_id: int | None
    # Payload indices of the PID's declared support-map bytes (canair.uds.support_map).
    map_bytes: tuple[int, ...] = ()


NO_DEFS = PidDefs({}, None)


def load_ecu_index(profile: Profile) -> dict:
    """Load + build the ECU/PID definition index once (empty dict on failure)."""
    try:
        return build_ecu_index(load_pids(profile))
    except Exception:
        return {}


def resolve_pid_defs(ecu_index: dict, ecu: str, pid: str) -> PidDefs:
    """Look up one ECU+PID's :class:`PidDefs` from the index.

    Parameters come from an *exact* PID key match (boundary-matched captures
    with no exact definition render as raw hex, i.e. empty parameters).
    """

    info = ecu_index.get(str(ecu).upper())
    if not info:
        return NO_DEFS
    tx_id = info.get("tx_id")
    pid_info = info.get("pids", {}).get(str(pid).upper())
    parameters = (pid_info or {}).get("parameters", {}) or {}
    return PidDefs(parameters, tx_id, map_byte_indices(pid_info, str(pid)))
