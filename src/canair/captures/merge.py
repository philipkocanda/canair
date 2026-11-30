"""Session-set merges of capture files (git merge-driver core + contribute overlay).

A dated capture file (``captures/YYYY-MM-DD.json``) is an **append-only** log:
``{"sessions": [ … ]}`` where each session is a self-contained block. New sessions are only ever
appended (via :func:`canair.captures.save.save_session`); the metadata editors and repairs
rewrite a session in place but never its anchor (see Session identity). Two machines that each
record on the same day therefore append *different* sessions to the tail of the same file — a
change git's line-based merge cannot reconcile, because every session ends with identical
boilerplate (``}``/``]``/``}``) so the diff misaligns and splits the conflict *inside*
individual capture records.

The data model, however, is trivially mergeable: disjoint additions to a list. This module
implements that as pure functions so they can be driven by the git merge-driver command, by
``canair contribute``, and by tests. Two flavours, with deliberately different ordering
contracts:

* :func:`merge_documents` — the **3-way merge driver**. Honours deletions and re-sorts
  canonically so ``merge(A, B) == merge(B, A)`` (order-independent, and therefore
  re-mergeable).
* :func:`overlay_documents` — the **contribute overlay**. Never deletes, keeps the
  destination's existing order and appends, so contributing a profile does not rewrite capture
  logs it adds nothing to. A source session that is an edited copy of an upstream one
  *replaces* it in place, and every replacement is reported (:func:`overlay`) so the caller
  can show it before anything is shared.

A read of the store applies the same identity without writing anything:
:func:`distinct_sessions` says which of the stored sessions, across the layers of a layered
profile, a reader keeps.

Session identity
----------------
A session has no id. Two notions of "the same session" are used together:

* **Content** (:func:`session_key`) — byte-identical JSON. A real duplicate (the shared history
  both sides inherited) is identical, so content is what collapses it to one copy.
* **Anchor** (:func:`session_anchor`) — the fields no editor ever rewrites: the session's
  ``date``, ``label`` and recording ``version``, plus its first capture's time, ``rx`` and
  ``pid``. The time is the session's ``start`` and the first capture's ``t_ms`` on a session on
  the UTC clock, and the first capture's ``time`` on a legacy one, so a legacy copy and a
  migrated copy of one recording do not pair. The metadata editors (``--set-notes``,
  ``--set-transport``, ``--set-state``, the state back-fills) and the repairs
  (``migrate-discover``, ``migrate-rx``, ``split-batched``, which keeps the first row's DID and
  time) all change a session's content but not its anchor. So a session that differs in content
  but shares an anchor is the **same recording, edited** — a replacement, not an addition.
  Deleting a session's first capture does change the anchor, so the trimmed session reads as a
  different recording.

An anchor is only trusted when it is **unique within each document** compared
(:func:`unique_anchors`); legacy untimed sessions can share one, and those fall back to content
identity rather than being paired by guesswork.

When both sides of a merge edit the same base session *differently*, or one edits it while the
other deletes it, we refuse to guess and signal a conflict so git falls back to normal markers
and a human decides. Both sides making the *identical* edit (a deterministic repair run on two
clones) is not a conflict.
"""

from __future__ import annotations

import functools
import hashlib
import json
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from canair.captures.clock import format_start, parse_start, session_clock
from canair.captures.io import capture_rx
from canair.variants import tags as variant_tags


class MergeConflict(Exception):
    """A genuine conflict the union cannot safely resolve.

    Raised when both sides modified (or one modified, one deleted) the *same*
    base session in incompatible ways. The driver turns this into a non-zero
    exit so git writes the normal 3-way conflict markers instead.
    """


def session_key(session: Any) -> str:
    """Stable content key for a session (order-insensitive JSON).

    Content identity: what collapses a session present in two places (the shared
    history of a merge, both layers of a layered profile) to one copy. An *edited*
    copy differs here but shares its :func:`session_anchor`.
    """
    return json.dumps(session, sort_keys=True, ensure_ascii=False)


def session_digest(session: Any) -> bytes:
    """A fixed-size stand-in for :func:`session_key`, for a set or dict that outlives it.

    Two sessions share a digest exactly when they share a key (the 16-byte BLAKE2b
    collision odds are negligible), but a collection of digests holds 16 bytes per session
    where a collection of keys holds the session's whole JSON text.
    """
    return hashlib.blake2b(session_key(session).encode(), digest_size=16).digest()


def session_anchor(session: Any) -> str | None:
    """The recording a session *is*, independent of any later edit — or None.

    Built from the fields no editor or repair rewrites (see the module docstring),
    so an edited copy keeps the anchor of the original. ``None`` for a session
    with no first capture to anchor on. Compare anchors only through
    :func:`unique_anchors`: one alone does not prove two sessions are the same.
    """
    if not isinstance(session, dict):
        return None
    caps = session.get("captures")
    if not (isinstance(caps, list) and caps and isinstance(caps[0], dict)):
        return None
    first = caps[0]
    return json.dumps(
        [
            str(session.get("date") or ""),
            str(session.get("label") or ""),
            str(session.get("version") or ""),
            _anchor_time(session, first),
            capture_rx(first),
            str(first.get("pid") or ""),
        ],
        ensure_ascii=False,
    )


def _anchor_time(session: dict, first: dict) -> str:
    """The time slot of an anchor: ``start+t_ms`` (a UTC session) or the legacy ``time``."""
    if session.get("start") is not None:
        return f"{session.get('start')}+{first.get('t_ms', '')}"
    return str(first.get("time") or "")


def unique_anchors(sessions: list[Any]) -> dict[str, int]:
    """``anchor -> index`` for every anchor held by exactly one of ``sessions``.

    An anchor two sessions share (legacy untimed sessions with the same label, or
    an edited copy recorded *next to* its original) cannot say which one a third
    session corresponds to, so it is left out and those sessions fall back to
    content identity.
    """
    anchors = [session_anchor(s) for s in sessions]
    counts = Counter(a for a in anchors if a is not None)
    return {a: i for i, a in enumerate(anchors) if a is not None and counts[a] == 1}


Stored = Sequence[tuple[int, Any, int, Any]]  # (layer, file, index in the file, session)


def distinct_sessions(stored: Stored, digest: Callable[[Any], bytes] = session_digest) -> list[int]:
    """Positions in ``stored`` that a read keeps, in order: each recording once.

    A session present twice (both layers of a layered profile, after a ``git pull`` brings home
    what you already had) is kept once, and the first copy wins: the base's. A session the user
    *edited* in their layer supersedes the base's original instead: the overlay is the only
    layer an edit can reach, so its copy is the current one. An untagged copy of a tagged
    session is the same recording with less information, so the tagged one stays.

    Content is compared by ``digest``, and only between sessions that share an anchor. Equal
    sessions have equal anchors, and so have a tagged session and its untagged copy, since an
    anchor reads no tag field. Hashing the whole JSON of every session is a quarter of a load.
    """

    @functools.cache
    def content(n: int) -> bytes:
        return digest(stored[n][3])

    twins = _untagged_twins(stored, digest)
    dropped = (_superseded_by_a_later_layer(stored, content) - set(twins.values())) | set(twins)
    kept = [n for n in range(len(stored)) if n not in dropped]
    anchors = {n: session_anchor(stored[n][3]) for n in kept}
    shared = {a for a, count in Counter(anchors.values()).items() if count > 1}
    out: list[int] = []
    seen: set[bytes] = set()
    for n in kept:
        if anchors[n] in shared:
            if content(n) in seen:
                continue
            seen.add(content(n))
        out.append(n)
    return out


def _superseded_by_a_later_layer(stored: Stored, content: Callable[[int], bytes]) -> set[int]:
    """Positions in ``stored`` whose session a more specific layer holds an edited copy of.

    Anchors are compared only where they are unique within their own layer, so an
    ambiguous legacy anchor never hides a session.
    """
    by_layer: dict[int, list[int]] = {}
    for n, (li, _f, _s, _session) in enumerate(stored):
        by_layer.setdefault(li, []).append(n)
    anchors: dict[int, dict[str, int]] = {}  # layer -> unique anchor -> position in ``stored``
    for li, positions in by_layer.items():
        unique = unique_anchors([stored[n][3] for n in positions])
        anchors[li] = {a: positions[i] for a, i in unique.items()}
    out: set[int] = set()
    for li, held in anchors.items():
        for anchor, n in held.items():
            copies = [anchors[lj][anchor] for lj in anchors if lj > li and anchor in anchors[lj]]
            if any(content(m) != content(n) for m in copies):
                out.add(n)
    return out


def _untagged_twins(stored: Stored, digest: Callable[[Any], bytes]) -> dict[int, int]:
    """``untagged position -> tagged position`` for every untagged copy of a tagged session."""
    anchors = [session_anchor(session) for _li, _f, _s, session in stored]
    is_tagged = [bool(variant_tags.session_variant(session)) for _li, _f, _s, session in stored]
    with_copy = {a for a, t in zip(anchors, is_tagged, strict=True) if t} & {
        a for a, t in zip(anchors, is_tagged, strict=True) if not t
    }
    tagged: dict[bytes, int] = {}
    for n, (_li, _f, _s, session) in enumerate(stored):
        if is_tagged[n] and anchors[n] in with_copy:
            tagged.setdefault(digest(variant_tags.strip_tag(session)), n)
    out: dict[int, int] = {}
    for n, (_li, _f, _s, session) in enumerate(stored):
        if not is_tagged[n] and anchors[n] in with_copy:
            twin = tagged.get(digest(session))
            if twin is not None:
                out[n] = twin
    return out


def changed_fields(old: Any, new: Any) -> list[str]:
    """Top-level session fields whose values differ between two copies, sorted."""
    old = old if isinstance(old, dict) else {}
    new = new if isinstance(new, dict) else {}
    return sorted(k for k in {*old, *new} if old.get(k) != new.get(k))


def _sessions(doc: Any) -> list[dict]:
    """Extract the session list from a parsed capture doc, tolerating shapes."""
    if isinstance(doc, dict):
        sessions = doc.get("sessions")
        if isinstance(sessions, list):
            return [s for s in sessions if isinstance(s, dict)]
    return []


def _first_time(session: dict) -> str:
    """First capture timestamp of a session, for chronological ordering.

    A UTC session's is the ISO 8601 instant of its first capture, so two of them sort by
    time. A legacy one's is its stored time of day. Both are plain strings, so the order
    never depends on the machine's zone.
    """
    caps = session.get("captures")
    if isinstance(caps, list) and caps and isinstance(caps[0], dict):
        first = caps[0]
        if session.get("start") is not None:
            start_ms, offset = parse_start(session.get("start")), first.get("t_ms")
            if start_ms is None or type(offset) is not int:
                return str(session.get("start") or "")
            return format_start(start_ms + offset)
        return str(first.get("time") or "")
    return ""


def _first_instant(session: dict) -> float | None:
    """The instant of a session's first capture, read through its session clock."""
    caps = session.get("captures")
    if isinstance(caps, list) and caps and isinstance(caps[0], dict):
        return session_clock(session).row(caps[0])[1]
    return None


def _sort_key(session: dict) -> tuple[str, str, str, str]:
    """Deterministic order: date, then first-capture time, then label, then content.

    Keeps the merged file chronological (matching the append order) and, crucially,
    makes the merge **order-independent** — ``merge(A, B)`` and ``merge(B, A)``
    produce byte-identical output, so the result is stable and re-mergeable.
    """
    return (
        str(session.get("date") or ""),
        _first_time(session),
        str(session.get("label") or ""),
        session_key(session),
    )


def _replacement(
    session: dict, base_anchors: dict[str, int], base_keys: set[str], side: list[dict]
) -> dict | None:
    """The session that replaces base ``session`` on ``side`` — its edited copy — or None.

    Paired by anchor, unique on both sides of the comparison, and only with a
    session that is not itself part of the base (an untouched base session is not
    anyone's edit).
    """
    anchor = session_anchor(session)
    if anchor is None or anchor not in base_anchors:
        return None
    idx = unique_anchors(side).get(anchor)
    if idx is None:
        return None
    candidate = side[idx]
    return None if session_key(candidate) in base_keys else candidate


def merge_sessions(base: Any, ours: Any, theirs: Any) -> list[dict]:
    """Three-way union of the ``sessions`` lists of base/ours/theirs.

    Returns the merged session list, deterministically ordered. Raises
    :class:`MergeConflict` when both sides changed the *same* base session in
    incompatible ways, rather than silently picking a side.

    Algorithm (keyed by exact session content, with anchors to tell an edit from
    a deletion):

    * A session present in base and still on **both** sides is kept once (this is
      how the shared history collapses to a single copy).
    * A session added on **exactly one** side (absent from base) is included —
      including an edited copy of a base session the other side left alone, so
      the edit wins.
    * A session in base that is **removed** on one side while **unchanged** on the
      other is honoured as a deletion — dropped.
    * A base session that is gone from **both** sides is a conflict, unless both
      sides replaced it with the **identical** edited copy (the same deterministic
      repair run on two clones), which is kept once.
    """
    base_s = _sessions(base)
    ours_s = _sessions(ours)
    theirs_s = _sessions(theirs)

    base_keys = {session_key(s) for s in base_s}
    ours_keys = {session_key(s) for s in ours_s}
    theirs_keys = {session_key(s) for s in theirs_s}
    base_anchors = unique_anchors(base_s)

    # Conflict guard: a base session that survives on neither side means both
    # sides changed/removed the very same recording. Only the same edit on both
    # sides is safe to accept; anything else — two different edits, an edit
    # against a deletion, an unpaired change — is left to a human.
    for b in base_s:
        k = session_key(b)
        if k in ours_keys or k in theirs_keys:
            continue
        ours_x = _replacement(b, base_anchors, base_keys, ours_s)
        theirs_x = _replacement(b, base_anchors, base_keys, theirs_s)
        if ours_x is None and theirs_x is None:
            continue  # both sides dropped it: an agreed deletion, not a conflict
        if ours_x is not None and theirs_x is not None:
            if session_key(ours_x) == session_key(theirs_x):
                continue
        raise MergeConflict(
            "a session present in the merge base was modified or removed on "
            "both sides; refusing to auto-resolve"
        )

    # Standard 3-way union, keyed by exact session content:
    #   • in base and still on both sides            → keep (unchanged)
    #   • in base, gone from exactly one side        → deletion → drop
    #   • NOT in base, present on a side             → addition → keep
    # Deletions are honoured (a base session absent from one side, unchanged on
    # the other, is dropped) while genuine same-day appends are added.
    merged: dict[str, dict] = {}
    for s in ours_s:
        k = session_key(s)
        if k in base_keys and k not in theirs_keys:
            continue  # deleted on theirs, unchanged on ours → honour deletion
        merged.setdefault(k, s)
    for s in theirs_s:
        k = session_key(s)
        if k in base_keys and k not in ours_keys:
            continue  # deleted on ours, unchanged on theirs → honour deletion
        merged.setdefault(k, s)

    return sorted(_drop_untagged_twins(list(merged.values())), key=_sort_key)


def _drop_untagged_twins(sessions: list[dict]) -> list[dict]:
    """``sessions`` minus every untagged copy of a session also present tagged.

    One side stamping a variant tag onto history (``captures migrate-variants``) while
    the other appended or kept the untagged copy must not leave both; the tag is added
    information, never a conflicting edit.
    """
    tagged = {
        session_key(variant_tags.strip_tag(s)) for s in sessions if variant_tags.session_variant(s)
    }
    if not tagged:
        return sessions
    return [
        s
        for s in sessions
        if variant_tags.session_variant(s) is not None or session_key(s) not in tagged
    ]


def merge_documents(base: Any, ours: Any, theirs: Any) -> dict:
    """Merge three parsed capture documents into one ``{"sessions": [...]}`` dict."""
    return {"sessions": merge_sessions(base, ours, theirs)}


@dataclass(frozen=True)
class SessionReplacement:
    """An upstream session the overlay replaced with the source's edited copy.

    ``index`` is its position in the upstream (and result) session list; ``fields``
    names the top-level session fields that differ, e.g. ``["notes"]``.
    """

    index: int
    date: str
    label: str
    first_at: float | None  # the instant of its first capture, epoch seconds
    fields: list[str]


@dataclass
class Overlay:
    """What :func:`overlay` did: the resulting document (None if unchanged) and why."""

    doc: dict | None
    added: int = 0
    replaced: list[SessionReplacement] = field(default_factory=list)


def overlay(upstream: Any, source: Any) -> Overlay:
    """Lay ``source``'s sessions onto ``upstream``: append the new, replace the edited.

    The **overlay** counterpart to :func:`merge_documents`, for combining two
    copies where no merge base is available — ``canair contribute`` laying a
    contributor's local captures on top of the upstream copy. It **never drops** a
    session (a local file that is merely *behind* upstream must not propose
    deleting what it lacks) and its ``doc`` is ``None`` when ``source`` changes
    nothing, so the caller can leave the file's bytes alone entirely.

    A source session sharing an anchor with an upstream session but differing in
    content is the same recording edited on one side (``--set-notes``,
    ``migrate-discover``, ``split-batched`` …). With no base to say *which* side
    edited it, the **source wins** — contributing your edit is the point — and the
    upstream copy is replaced in place rather than duplicated next to it. Every
    replacement is returned in ``replaced``, because the same shape is also what a
    *stale* source looks like (upstream edited it later); the caller must surface
    them so that revert can't happen unnoticed.

    Deliberately **order-preserving and asymmetric**, unlike the merge-driver:
    upstream's session list is kept verbatim (replacements in place) and new
    sessions are appended after it. The driver's canonical re-sort would otherwise
    rewrite an untouched file end-to-end — many sessions carry no first-capture
    ``time``, so :func:`_sort_key` falls back to sorting them by *label*, which
    bears no relation to the append order the file was written in. That turned
    every contribution into a whole-history diff (see
    ``plans/2026-08-05-contribute-workspace-self-collision.md``).
    """
    up_raw = upstream.get("sessions") if isinstance(upstream, dict) else None
    up_sessions = list(up_raw) if isinstance(up_raw, list) else []
    seen = {session_key(s) for s in up_sessions}
    # An untagged copy of a session upstream has tagged is that session minus
    # information: neither new nor an edit, so it is left out rather than strip the tag.
    seen |= {
        session_key(variant_tags.strip_tag(s))
        for s in up_sessions
        if isinstance(s, dict) and variant_tags.session_variant(s)
    }
    up_anchors = unique_anchors(up_sessions)
    src_sessions = _sessions(source)
    src_anchors = unique_anchors(src_sessions)

    result = Overlay(doc=None)
    added: list[dict] = []
    for i, session in enumerate(src_sessions):
        key = session_key(session)
        if key in seen:
            continue
        seen.add(key)
        anchor = session_anchor(session)
        at = up_anchors.get(anchor) if anchor is not None and src_anchors.get(anchor) == i else None
        if at is None:
            added.append(session)
            continue
        old = up_sessions[at]
        up_sessions[at] = session
        result.replaced.append(
            SessionReplacement(
                index=at,
                date=str(session.get("date") or ""),
                label=str(session.get("label") or ""),
                first_at=_first_instant(session),
                fields=changed_fields(old, session),
            )
        )
    if not added and not result.replaced:
        return result

    base = dict(upstream) if isinstance(upstream, dict) else {}
    result.doc = {**base, "sessions": [*up_sessions, *added]}
    result.added = len(added)
    return result


def overlay_documents(upstream: Any, source: Any) -> dict | None:
    """The document :func:`overlay` produces, or None when ``source`` changes nothing."""
    return overlay(upstream, source).doc
