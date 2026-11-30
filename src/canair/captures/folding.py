"""Lossless on-disk folding of repeated captures (``repeat_ms`` / ``repeat_inline_ms``).

A keep-all recording stores every poll, and a stationary signal answers with the
same payload poll after poll, so most rows of a long session differ from an earlier
row only in their time (``t_ms``, or a legacy ``time``). On disk such a row is **folded**
into the previous
stored row for the same ``(rx, pid)``: it becomes one entry of that row's gap list,
the milliseconds since the previous poll of the run. Loading **expands** every fold
back into its own row, so folding is purely an encoding: nothing above
:mod:`canair.captures.io` ever sees a gap list.

The stored order of a session's rows has to survive, and sessions come in two
shapes, so a run is folded in one of two ways:

- ``repeat_ms`` — the repeats were interleaved with other PIDs' polls (a journaled
  monitor recording). Expansion walks the stored rows in order and merges these
  repeats back in by ``(time, stored position, repeat number)``: before emitting
  stored row ``j`` it emits every pending repeat that sorts before ``j``. Not a
  plain sort by time, because rows are not always in time order (a reconnect, a
  merged journal).
- ``repeat_inline_ms`` — the repeats directly followed the row (a session stored
  grouped by PID). Expansion emits them right after it.

:func:`fold_captures` simulates the expansion and folds a row only when expansion
is guaranteed to put it back where it was, so ``expand_captures(fold_captures(rows))
== rows`` for every input. A round-trip check backs that guarantee up: a session
that would not survive it is stored unfolded.

What may be folded: a row identical to its run's first row in every field and
field order except its time. On a UTC session the time is ``t_ms``, an offset with no
upper limit. On a legacy session it is ``time``, in the canonical ``HH:MM:SS.mmm`` or
``HH:MM:SS`` form at the same precision as the run's first row, and a repeat must land
inside the day. Anything else (no time, ``elapsed_ms``, a note, a scan) starts a new
stored row.
"""

from __future__ import annotations

import bisect
import heapq
import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

MERGED_FIELD = "repeat_ms"
INLINE_FIELD = "repeat_inline_ms"
REPEAT_FIELDS = (MERGED_FIELD, INLINE_FIELD)

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d):([0-5]\d)(?:\.(\d{3}))?$")

_Key = tuple[float, int, int]

# How a row stores its time: ``t_ms`` (a UTC session), or a legacy ``time`` with or
# without milliseconds.
_OFFSET, _HMS_MS, _HMS = "t_ms", "hms_ms", "hms"


class CaptureFormatError(ValueError):
    """A capture file's repeat encoding is malformed and cannot be expanded."""


def _parse_ms(row: Mapping[str, Any]) -> tuple[int, str] | None:
    """``(milliseconds on the session clock, form)`` of a row's time, else None.

    A row with ``t_ms`` is on the UTC clock. A legacy row's canonical ``time`` reads as the
    milliseconds since midnight.
    """
    offset = row.get("t_ms")
    if offset is not None:
        return (offset, _OFFSET) if type(offset) is int and offset >= 0 else None
    time = row.get("time")
    if not isinstance(time, str):
        return None
    m = _TIME_RE.match(time)
    if m is None:
        return None
    h, mi, s, frac = m.groups()
    ms = ((int(h) * 60 + int(mi)) * 60 + int(s)) * 1000 + (int(frac) if frac else 0)
    return ms, _HMS_MS if frac is not None else _HMS


def _at(row: Mapping[str, Any], ms: int, form: str) -> dict | None:
    """``row`` with its time set to ``ms`` in ``form``, or None when it cannot be written."""
    if form == _OFFSET:
        return {**row, "t_ms": ms} if ms >= 0 else None
    if not 0 <= ms < 86_400_000 or (form == _HMS and ms % 1000):
        return None
    s, frac = divmod(ms, 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    base = f"{h:02d}:{m:02d}:{s:02d}"
    return {**row, "time": f"{base}.{frac:03d}" if form == _HMS_MS else base}


def _sort_time(row: Mapping[str, Any]) -> float:
    """The time a stored row sorts at during expansion; untimed rows sort last."""
    parsed = _parse_ms(row)
    return math.inf if parsed is None else parsed[0]


def _exact(value: Any) -> Any:
    """``value`` as something that compares equal only to a value written the same in JSON.

    Python says ``5 == 5.0`` and ``True == 1``, but the file spells them differently, and a
    fold that merged them would hand back the first row's spelling for the second.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return (type(value), value)
    return json.dumps(value, ensure_ascii=False)


def _shape(row: Mapping[str, Any]) -> tuple:
    """Everything a repeat must share with its run's first row: all fields but its time."""
    return tuple((k, _exact(v)) for k, v in row.items() if k not in _TIME_FIELDS)


_TIME_FIELDS = frozenset({"time", "t_ms"})


def _run_key(row: Mapping[str, Any]) -> tuple:
    return (row.get("rx", row.get("ecu")), row.get("pid"))


def _repeats(j: int, row: dict, field: str, gaps: object) -> list[tuple[int, dict]]:
    """The ``(absolute ms, row)`` repeats a stored row's gap list encodes."""
    parsed = _parse_ms(row)
    if parsed is None or not isinstance(gaps, list):
        raise CaptureFormatError(
            f"capture {j}: {field} needs a list and a t_ms or a canonical HH:MM:SS[.mmm] time"
        )
    at, form = parsed
    out = []
    for k, gap in enumerate(gaps):
        if not isinstance(gap, int) or isinstance(gap, bool):
            raise CaptureFormatError(f"capture {j}: {field}[{k}] is not an integer")
        at += gap
        repeat = _at(row, at, form)
        if repeat is None:
            raise CaptureFormatError(
                f"capture {j}: {field}[{k}] lands outside the day, the time's precision or "
                "before the session's start"
            )
        out.append((at, repeat))
    return out


def expand_captures(stored: Sequence[Any]) -> list:
    """Expand a session's stored captures back to one row per poll.

    Raises :class:`CaptureFormatError` on a malformed gap list.
    """
    if not any(isinstance(c, Mapping) and (c.keys() & REPEAT_FIELDS) for c in stored):
        return list(stored)
    out: list = []
    pending: list[tuple[_Key, dict]] = []
    for j, cap in enumerate(stored):
        if not isinstance(cap, Mapping):
            out.append(cap)
            continue
        key = (_sort_time(cap), j, -1)
        while pending and pending[0][0] < key:
            out.append(heapq.heappop(pending)[1])
        row = dict(cap)
        merged, inline = row.pop(MERGED_FIELD, None), row.pop(INLINE_FIELD, None)
        if merged is not None and inline is not None:
            raise CaptureFormatError(f"capture {j}: both {MERGED_FIELD} and {INLINE_FIELD}")
        out.append(row)
        if inline is not None:
            out.extend(r for _at, r in _repeats(j, row, INLINE_FIELD, inline))
        if merged is not None:
            for k, (at, r) in enumerate(_repeats(j, row, MERGED_FIELD, merged)):
                heapq.heappush(pending, ((at, j, k), r))
    while pending:
        out.append(heapq.heappop(pending)[1])
    return out


def stored_polls(cap: Mapping[str, Any]) -> int:
    """How many rows :func:`expand_captures` makes of one stored row: itself and its repeats.

    For a reader that counts polls and needs none of them. Only the shape of the gap list is
    checked (one list at most): a gap that expansion would refuse still counts.
    """
    merged, inline = cap.get(MERGED_FIELD), cap.get(INLINE_FIELD)
    if merged is None and inline is None:
        return 1
    gaps = merged if inline is None else inline
    if (merged is not None and inline is not None) or not isinstance(gaps, list):
        raise CaptureFormatError(f"{MERGED_FIELD} or {INLINE_FIELD} is not one list of gaps")
    return 1 + len(gaps)


class _Folder:
    """One pass of :func:`fold_captures` over a session's rows, in order."""

    def __init__(self) -> None:
        self.stored: list[Mapping[str, Any]] = []
        self.gaps: list[list[int]] = []  # per stored row, its repeat gaps
        self.inline: list[bool] = []  # per stored row, whether its repeats are inline
        self.last_ms: list[int] = []  # per stored row, absolute time of its run's last poll
        self.open: dict[tuple, int] = {}  # (rx, pid) → the stored row a repeat may fold into
        self.tail: int | None = None  # the stored row whose run the previous row ended
        # Merged repeats folded since the last stored row, in order: (key, stored index, row).
        self.pending: list[tuple[_Key, int, Mapping[str, Any]]] = []
        # Stored-row keys as a monotonic stack (index ascending, key descending), so
        # "the largest key of any stored row after h" is one bisect.
        self.stack_idx: list[int] = []
        self.stack_key: list[_Key] = []

    def _max_key_after(self, h: int) -> _Key | None:
        i = bisect.bisect_right(self.stack_idx, h)
        return self.stack_key[i] if i < len(self.stack_idx) else None

    def _try_fold(self, row: Mapping[str, Any]) -> bool:
        h = self.open.get(_run_key(row))
        if h is None:
            return False
        first = self.stored[h]
        parsed, head = _parse_ms(row), _parse_ms(first)
        if parsed is None or head is None or parsed[1] != head[1]:
            return False
        if _shape(row) != _shape(first):
            return False
        at = parsed[0]
        if not self.gaps[h] and self.tail == h:
            self.inline[h] = True
        if self.inline[h]:
            # Expansion emits inline repeats straight after their row, so only a
            # row directly continuing the run can join it.
            if self.tail != h:
                return False
        else:
            key = (float(at), h, len(self.gaps[h]))
            # Expansion emits merged repeats in key order, and a repeat of h is
            # pending from h onwards, so it must sort after every repeat already
            # pending and after every row stored since h — or it comes out early.
            if self.pending and not self.pending[-1][0] < key:
                return False
            later = self._max_key_after(h)
            if later is not None and not later < key:
                return False
            self.pending.append((key, h, row))
        self.gaps[h].append(at - self.last_ms[h])
        self.last_ms[h] = at
        self.tail = h
        return True

    def _store(self, row: Mapping[str, Any]) -> None:
        key = (_sort_time(row), len(self.stored), -1)
        if self.pending and not self.pending[-1][0] < key:
            # Expansion would emit the pending repeats after this row, so store them
            # as rows of their own instead. They are the tails of their runs.
            unfold, self.pending = self.pending, []
            for _key, h, _row in reversed(unfold):
                self.gaps[h].pop()
            for _key, _h, again in unfold:
                self._store(again)
            key = (key[0], len(self.stored), -1)
        self.pending = []
        idx = len(self.stored)
        self.stored.append(row)
        self.gaps.append([])
        self.inline.append(False)
        parsed = _parse_ms(row)
        self.last_ms.append(parsed[0] if parsed else 0)
        self.open[_run_key(row)] = idx
        self.tail = idx
        while self.stack_key and self.stack_key[-1] <= key:
            self.stack_key.pop()
            self.stack_idx.pop()
        self.stack_idx.append(idx)
        self.stack_key.append(key)

    def add(self, row: Mapping[str, Any]) -> None:
        if not self._try_fold(row):
            self._store(row)

    def result(self) -> list:
        out = []
        for row, gaps, inline in zip(self.stored, self.gaps, self.inline, strict=True):
            out.append({**row, (INLINE_FIELD if inline else MERGED_FIELD): gaps} if gaps else row)
        return out


def fold_captures(rows: Sequence[Any]) -> list:
    """Fold a session's captures for storage; the inverse of :func:`expand_captures`.

    Returns the rows unchanged when nothing folds, or when the fold would not
    round-trip (which the folder is built never to produce).
    """
    if not all(isinstance(r, Mapping) for r in rows):
        return list(rows)
    if any(r.keys() & REPEAT_FIELDS for r in rows):
        raise CaptureFormatError("an in-memory capture already carries a repeat gap list")
    folder = _Folder()
    for row in rows:
        folder.add(row)
    folded = folder.result()
    if len(folded) == len(rows) or _exact(expand_captures(folded)) != _exact(list(rows)):
        return list(rows)
    return folded


def last_offset_ms(stored: Sequence[Any]) -> int | None:
    """The latest ``t_ms`` a UTC session's stored captures reach once expanded, without expanding.

    A bound for a reader that only asks how far a session runs: the largest stored ``t_ms``, and
    each gap list added up. Rows with no usable ``t_ms`` have no instant and add nothing. None
    when a gap list is one that :func:`expand_captures` would refuse, so the caller expands and
    gets its error.
    """
    latest = 0
    for cap in stored:
        if not isinstance(cap, Mapping):
            continue
        at = cap.get("t_ms")
        gap_lists = [g for g in (cap.get(MERGED_FIELD), cap.get(INLINE_FIELD)) if g is not None]
        if type(at) is not int or at < 0:
            if gap_lists:
                return None
            continue
        latest = max(latest, at)
        if len(gap_lists) > 1:
            return None
        for gaps in gap_lists:
            if not isinstance(gaps, list):
                return None
            for gap in gaps:
                if type(gap) is not int:
                    return None
                at += gap
                latest = max(latest, at)
    return latest


def _map_sessions(doc: Any, fn: Callable[[Sequence[Any]], list]) -> Any:
    if not isinstance(doc, Mapping) or not isinstance(doc.get("sessions"), list):
        return doc
    sessions = []
    for s in doc["sessions"]:
        if isinstance(s, Mapping) and isinstance(s.get("captures"), list):
            s = {**s, "captures": fn(s["captures"])}
        sessions.append(s)
    return {**doc, "sessions": sessions}


def fold_file(doc: Any) -> Any:
    """A copy of a capture document with every session's captures folded."""
    return _map_sessions(doc, fold_captures)


def expand_file(doc: Any) -> Any:
    """A capture document with every session's captures expanded to one row per poll."""
    return _map_sessions(doc, expand_captures)
