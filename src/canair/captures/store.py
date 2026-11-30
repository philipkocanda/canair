"""Reading the capture store: load the entries, resolve definitions, decode a value.

The data layer under every capture-consuming surface. It lives in the library, not
beside the ``captures`` command, because non-command modules need it too:
:mod:`canair.analysis.align` and :mod:`canair.captures.dates` load entries, and
:mod:`canair.captures.state_inference` resolves PID definitions.

Three concerns, in dependency order:

* :func:`load_all_captures` — flatten every capture file into one list of rows,
  with the stored RX address resolved to its canonical ECU short name.
* :func:`load_pid_captures` — the same, narrowed to one ECU+PID and reshaped to
  the slim rows the value-centric analysis views consume.
* :func:`load_ecu_index` / :func:`resolve_pid_defs` — look up a PID's parameters
  and its ECU's TX id.
* :func:`decoded_preview` — regenerate a capture's decoded parameter values.

Presentation (colour, JSON shaping, the QUERY mini-language) stays in the command
layer: see :mod:`canair.cli.commands.captures.query`.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from canair.captures import io as capture_io
from canair.captures import merge as captures_merge
from canair.captures.actuations import session_actuations
from canair.captures.clock import session_clock
from canair.captures.decode import _decode_payload
from canair.captures.link_events import session_link_events
from canair.captures.types import CaptureEntry
from canair.ecus.pids import build_ecu_index, load_pids, register_derived_cache
from canair.ecus.registry import build_rx_index, ecu_name_from_ref
from canair.ecus.revisions import determined_revisions
from canair.privacy import sensitive
from canair.profile.model import Profile, ProfileError
from canair.render import messages
from canair.states.spans import state_resolver
from canair.states.tokens import state_tokens
from canair.uds.support_map import map_byte_indices
from canair.variants import VariantsError, load_variants
from canair.variants import tags as variant_tags
from canair.variants.tags import SCOPE_ALL, SCOPE_UNTAGGED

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


def load_all_captures(
    captures_dir: Path | None = None,
    *,
    pairs: Collection[tuple[str, str]] | None = None,
    on_session: Callable[[Path, int, Mapping[str, Any]], None] | None = None,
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

    A **layered** profile is read across every layer (base first, then the user's
    overlay). Layers are not merged into synthetic documents: each session is
    flattened from the file it actually lives in, so the locators stay true to disk
    and a mutation reopens the right file. A session present in both layers (a
    ``git pull`` bringing home what you already had) is kept once, keyed by content
    via :func:`captures_merge.session_digest`, and the base copy wins. A session the
    user *edited* in their layer (same :func:`captures_merge.session_anchor`,
    different content) supersedes the base's original instead: the overlay is the
    only layer an edit can reach, so its copy is the current one. Either way every
    recording is counted once.

    ``pairs`` (``(ECU, PID)``, any case) builds a row only for a capture of one of them: a view
    of one PID needs no more. ``on_session(path, index, session)`` sees every session kept, with
    all its captures, before any row is dropped. The sensitive-PID note counts the rows asked for.
    """
    rx_index = _rx_index(profile)
    wanted = {(e.upper(), p.upper()) for e, p in pairs} if pairs is not None else None
    layers = capture_io.resolve_capture_layers(captures_dir, profile=profile)
    scope, several = _variant_scope(profile) if captures_dir is None else (SCOPE_ALL, False)
    resolved = _revision_scope(profile) if captures_dir is None else {}
    untagged = 0

    stored: list[tuple[int, Path, int, Mapping[str, Any]]] = []
    for li, layer in enumerate(layers):
        if not layer.is_dir():
            continue
        capture_io.ensure_migrated(layer)
        for fpath in capture_io.iter_capture_files(layer):
            for s_idx, session in capture_io.load_sessions(fpath):
                if several and variant_tags.session_variant(session) is None:
                    untagged += 1
                if variant_tags.in_scope(
                    session, scope, several=several
                ) and variant_tags.revisions_in_scope(session, resolved):
                    stored.append((li, fpath, s_idx, session))
    if untagged and scope not in (SCOPE_ALL, SCOPE_UNTAGGED):
        _note_untagged(untagged, scope)
    superseded = _superseded_by_a_later_layer(stored) if len(layers) > 1 else set()
    # An untagged copy of a tagged session (a stale layer, an old copy) is the same
    # recording with less information: keep the tagged one, whichever layer it is in.
    twins = _untagged_twins(stored)
    superseded = (superseded - set(twins.values())) | set(twins)

    entries: list[CaptureEntry] = []
    seen: set[bytes] = set()
    for n, (_li, fpath, s_idx, session) in enumerate(stored):
        if n in superseded:
            continue
        key = captures_merge.session_digest(session)
        if key in seen:
            continue
        seen.add(key)
        if on_session is not None:
            on_session(fpath, s_idx, session)
        entries.extend(
            flatten_session(fpath, s_idx, session, rx_index, pairs=wanted, profile=profile)
        )
    entries = _hide_sensitive(entries, captures_dir, profile)
    if len(layers) > 1:
        # Within one store, file order already is chronological; across layers it
        # is not, and a stable sort leaves the single-layer result untouched.
        entries.sort(key=capture_order)
    return entries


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
    hidden = len(entries) - len(kept)
    if hidden and not _noted_sensitive:
        _noted_sensitive.append(hidden)
        messages.note(
            f"{hidden} capture(s) of sensitive PIDs hidden — remove them with "
            "`canair captures purge-sensitive`."
        )
    return kept


def _variant_scope(profile: Profile) -> tuple[str | None, bool]:
    """``profile``'s variant scope, and whether it declares several variants."""

    try:
        return profile.variant, len(load_variants(profile)) > 1
    except (ProfileError, VariantsError):
        return SCOPE_ALL, False


def _revision_scope(profile: Profile) -> dict[str, str]:
    """``profile``'s determined ECU revisions (ECU -> revision)."""

    try:
        return determined_revisions(profile)
    except ProfileError:
        return {}


_noted_untagged: set[str | None] = set()


def _note_untagged(count: int, scope: str | None) -> None:
    """Say once per process how untagged sessions were treated in this scope."""
    if scope in _noted_untagged:
        return
    _noted_untagged.add(scope)
    how = f"read as {scope}" if scope else "left out, since no car is selected"
    messages.note(
        f"{count} untagged capture session(s) {how} — tag them with "
        "`canair captures migrate-variants` (or scope with --variant all/untagged)."
    )


def _untagged_twins(stored: Sequence[tuple[int, Path, int, Any]]) -> dict[int, int]:
    """``untagged position -> tagged position`` for every untagged copy of a tagged session."""
    tagged: dict[bytes, int] = {}
    for n, (_li, _f, _s, session) in enumerate(stored):
        if variant_tags.session_variant(session):
            tagged.setdefault(captures_merge.session_digest(variant_tags.strip_tag(session)), n)
    if not tagged:
        return {}
    out: dict[int, int] = {}
    for n, (_li, _f, _s, session) in enumerate(stored):
        if variant_tags.session_variant(session) is None:
            twin = tagged.get(captures_merge.session_digest(session))
            if twin is not None:
                out[n] = twin
    return out


def _superseded_by_a_later_layer(stored: Sequence[tuple[int, Path, int, Any]]) -> set[int]:
    """Positions in ``stored`` whose session a more specific layer holds an edited copy of.

    Anchors are compared only where they are unique within their own layer, so an
    ambiguous legacy anchor never hides a session.
    """
    by_layer: dict[int, list[int]] = {}
    for n, (li, _f, _s, _session) in enumerate(stored):
        by_layer.setdefault(li, []).append(n)
    anchors: dict[int, dict[str, bytes]] = {}  # layer -> unique anchor -> content digest
    for li, positions in by_layer.items():
        sessions = [stored[n][3] for n in positions]
        anchors[li] = {
            a: captures_merge.session_digest(sessions[i])
            for a, i in captures_merge.unique_anchors(sessions).items()
        }
    out: set[int] = set()
    for li, positions in by_layer.items():
        later = [anchors[lj] for lj in anchors if lj > li]
        for n in positions:
            anchor = captures_merge.session_anchor(stored[n][3])
            if anchor is None or anchor not in anchors[li]:
                continue
            key = anchors[li][anchor]
            if any(anchor in a and a[anchor] != key for a in later):
                out.add(n)
    return out


def load_pid_captures(ecu: str, pid: str, *, profile: Profile) -> list[dict]:
    """Every payload capture for one ECU+PID, as the slim rows the analysis verbs use.

    Narrows :func:`load_all_captures` to a single ECU+PID (both matched
    case-insensitively, with the stored RX address already resolved to its
    canonical short name) and reshapes each row to the keys the value-centric
    views and the ``capture_dates`` scope filters read: ``file``, ``date``,
    ``label`` (the *session* label), ``vehicle_states`` (resolved per capture),
    ``session_states``, ``states_resolved``, ``payload``, ``notes``, ``time``, ``t_ms``,
    ``epoch_s``, ``session_start``, ``keep_mode``. Captures with no payload are skipped.
    """
    entries: list[dict] = []
    for e in load_all_captures(pairs=[(ecu, pid)], profile=profile):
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
