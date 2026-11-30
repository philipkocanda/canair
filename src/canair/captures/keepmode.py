#!/usr/bin/env python3
"""The ``keep_mode`` vocabulary, and helpers for reasoning about it.

This module owns the keep-mode types/constants (see :data:`KeepMode` and
:data:`PersistedKeepMode` below) so the monitor's recording path, the capture
writers, and the analysis commands all name the same values — no module compares
against its own bare string literal.

The monitor records every poll by default (``canair monitor --keep-all``); the
capture file stays compact anyway, because repeated payloads are folded on disk
(:mod:`canair.captures.folding`). A session that recorded no dedup policy carries
no ``keep_mode``. Two dedup policies can be recorded:

- ``keep_mode: changes`` (``canair monitor --keep-changes``) — **run-length**:
  only payloads that differ from the *immediately preceding* one are stored.
  Genuine oscillation (``A→B→A→B``) is preserved and each stored row is a real
  value-transition, so dwell durations are recoverable from the timestamps.
  What's lost is the intra-run sampling cadence and the final run's end time.
- ``keep_mode: unique`` (legacy; no longer recordable) — **global**: only
  payloads that differ from *any* seen before were stored. A return to any prior
  value is dropped, so return-to-previous transitions and dwell durations are
  absent, and stored-row time gaps are dedup artifacts, not real intervals.
  Existing sessions keep the tag, so the analysis caveats below still apply.

Analysis tools use the ``scope_is_*`` helpers to caveat results that would
otherwise be misread. Pure inspection over already-loaded capture entries; no I/O
and no canair imports, so any layer can depend on it.
"""

from __future__ import annotations

from typing import Literal, get_args

# Two related-but-distinct vocabularies share the ``keep_mode`` spelling, and
# conflating them is the bug this typing prevents:
#
# - ``KeepMode`` is the monitor's *recording policy* — what the poll loop does
#   with each payload.
# - ``PersistedKeepMode`` is the *provenance* a capture session can carry: the
#   dedup policies. ``all``/``last`` mean "no dedup was applied", so the field's
#   **absence** is the honest record. Writing "all" into a capture file would
#   claim a dedup policy that was never applied. ``unique`` is provenance only:
#   older sessions carry it, but nothing records it any more.
#
# Both are `Literal`s (not `StrEnum`) so the runtime values stay plain `str` and
# serialise into YAML/JSON unchanged; the tuples below are derived from the types
# so `choices=`/membership guards have exactly one source of truth.
KeepMode = Literal["all", "changes", "last"]
PersistedKeepMode = Literal["changes", "unique"]

# The read-side spelling: ``load_all_captures`` denormalises the session's
# ``keep_mode`` onto every capture entry, using "" for a session that recorded
# none (``all``/``last``, or a session predating the field).
EntryKeepMode = Literal["changes", "unique", ""]

KEEP_ALL: KeepMode = "all"
KEEP_CHANGES: KeepMode = "changes"
KEEP_LAST: KeepMode = "last"
KEEP_UNIQUE: PersistedKeepMode = "unique"

KEEP_MODES: tuple[KeepMode, ...] = get_args(KeepMode)
PERSISTED_KEEP_MODES: tuple[PersistedKeepMode, ...] = get_args(PersistedKeepMode)


def parse_keep_mode(value: object) -> KeepMode | None:
    """Narrow an untrusted value (journal meta, loaded capture) to a keep mode.

    Returns None for anything outside :data:`KEEP_MODES` — including the legacy
    ``unique``, which is no longer recorded — so a hand-edited or stale file
    degrades to "no dedup policy known" instead of propagating a bogus mode into
    the dedup logic.
    """
    for mode in KEEP_MODES:
        if value == mode:
            return mode
    return None


def persisted_keep_mode(mode: str | None) -> PersistedKeepMode | None:
    """The value to store for ``mode``, or None when it must not be persisted.

    ``all``/``last`` mean "no dedup was applied", so the field is omitted rather
    than recorded — absence is the honest provenance. The single home for that
    rule, which was previously re-implemented as a bare
    ``in ("changes", "unique")`` guard at four call sites.
    """
    for persisted in PERSISTED_KEEP_MODES:
        if mode == persisted:
            return persisted
    return None


# Provenance note — run-length recording (``keep_mode: changes``).
#
# Deliberately *not* phrased as "this data is degraded". A run-length row is a
# value-transition, which is strictly more informative than a sample: the value is
# known to hold until the next row, which is what lets the time-aligned joins carry
# it forward (see :mod:`canair.analysis.fill` and ``--fill``). The note exists so a reader
# doesn't mistake stored-row counts for a sampling rate — the misreading that once produced a
# wrong "barely polled" conclusion about an ECU that was polled every cycle and simply rarely
# changed. It goes to stderr as a ``note:`` and stays one short line, because nearly every
# report over recent captures prints it.
#
# There is deliberately no blanket ``keep:unique`` counterpart: most historical
# captures were recorded that way, so a scope banner fired on nearly every report
# and became noise. The unique caveat is now raised only where it changes a
# reading — the dwell classes (``investigate --events``), the
# ``--transform``/``--lag-scan`` time-gap warnings in ``decode``/``correlate``, and
# a forced ``--fill hold``.
CHANGES_BANNER = (
    "scope includes keep:changes sessions: each stored row is a value change, so a row "
    "count measures volatility, not the polling rate (joins carry values forward: --fill)"
)


def scope_is_keep_unique(captures) -> bool:
    """True if any capture entry in scope came from a ``keep_mode: unique`` session.

    Accepts the flat capture-entry dicts produced by ``load_all_captures`` (which
    copies the session's ``keep_mode`` onto each entry).
    """
    for c in captures:
        if isinstance(c, dict) and str(c.get("keep_mode") or "") == KEEP_UNIQUE:
            return True
    return False


def scope_is_keep_changes(captures) -> bool:
    """True if any capture entry in scope came from a ``keep_mode: changes`` session."""
    for c in captures:
        if isinstance(c, dict) and str(c.get("keep_mode") or "") == KEEP_CHANGES:
            return True
    return False


def resolve_keep_mode(*, keep: int | None = None, keep_changes: bool = False) -> KeepMode:
    """Resolve the monitor keep-mode from the ``--keep*`` flags.

    The default is ``"all"`` (every poll): a stored row is then a real sample, so
    row counts measure the polling rate and joins need no forward fill, while the
    on-disk folding keeps the capture file about as small as run-length dedup
    would. Explicit overrides: ``--keep-changes`` → ``"changes"`` (run-length
    dedup), ``--keep N`` → ``"last"``. Shared by both the ELM and raw-CAN monitor
    paths so the default can't drift between transports.
    """
    if keep:
        return KEEP_LAST
    if keep_changes:
        return KEEP_CHANGES
    return KEEP_ALL


def wants_save(
    *,
    save: bool = False,
    label: str | None = None,
    state: str | None = None,
    notes: str | None = None,
) -> bool:
    """True when the invocation intends to record captures (``--save`` or metadata flags).

    Passing ``--label``/``--state``/``--notes`` without ``--save`` is treated as
    intent to record, not as a no-op — the metadata has nowhere else to go.

    Lives here beside :func:`resolve_keep_mode` (the other predicate over the
    recording flags) rather than in the CLI layer, because ``live.monitor.raw_run``
    needs it to decide whether a dropped session should point the user at
    ``--recover``, and a mode reaching up into a command helper for that was a
    layering inversion.
    """
    return bool(save or label is not None or state is not None or notes is not None)


#: A journal's payload row: (ecu, pid, hex, time, date, elapsed_ms). ``time`` is the ``t_ms``
#: offset of a version 2 journal, or the legacy time string of a version 1 one.
JournalRow = tuple[str, str, str, str | int, str, int | None]


def dedup_rows(rows: list[JournalRow], keep_mode: KeepMode | None) -> list[JournalRow]:
    """Apply keep-mode dedup to (ecu, pid, hex, time, date, elapsed_ms) rows, preserving order.

    ``changes`` is **run-length**: drop a row only when its payload equals the
    *immediately preceding* kept payload for that PID. A stationary signal
    collapses to one row, but genuine oscillation (``A→B→A→B``) is preserved in
    full, and each stored row is a real transition (so dwell durations are
    recoverable from the timestamps). Every other mode keeps every row — including
    a journal left by an older canair that recorded the retired ``unique`` mode,
    which then reconciles with no dedup claimed, rather than with a dedup nothing
    implements any more.
    """
    if keep_mode != KEEP_CHANGES:
        return rows
    last: dict[tuple[str, str, str], str] = {}
    out: list[JournalRow] = []
    for row in rows:
        key = (row[4], row[0], row[1])  # per day: each day's file starts with a row per PID
        if last.get(key) == row[2]:
            continue  # immediate repeat for this PID — collapse the run
        last[key] = row[2]
        out.append(row)
    return out
