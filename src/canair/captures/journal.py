"""Capture journaling — a write-ahead log for streaming/one-shot captures.

Problem: ``canair read --save`` (especially ``canair monitor --save``) buffers all payloads
in memory and writes the capture file only on a clean exit, so a crash, ``kill`` or dropped
connection loses the whole session.

Solution: as payloads stream in, append them to an append-only JSONL *journal* sidecar under
``captures/.journal/``, flushed (and fsync'd) per write. On a clean exit the journal is
*reconciled* into one session appended to ``captures/YYYY-MM-DD.json`` (via the same builders
used elsewhere) and deleted. If the process dies uncleanly the journal survives and
``canair captures uds --recover`` reconciles it later.

Journal format, version 2 (one JSON object per line). The ``meta`` record carries the
recording's ``start`` (:mod:`canair.captures.clock`), and every timed record its offset from it:

    {"v": 2, "type": "meta", "start": "2026-07-22T10:00:00.000Z", "label": "...",
     "vehicle_states": [...], "notes": "...", "source": "monitor", "keep_mode": "changes"}
    {"type": "capture", "rx": "0x7EC", "pid": "2101", "payload": "6101...", "t_ms": 1250,
     "elapsed_ms": 47}
    {"type": "response", "rx": "0x7A0", "pid": "24B004", "response": "NRC 0x11 (...)"}
    {"type": "event", "id": 1, "kind": "disconnect", "cause": "stale", "at_ms": 190250}
    {"type": "event_end", "id": 1, "at_ms": 242800}

A journal reconciles into **one** session, whatever days it spans: an offset has no end of
day. A ``response`` row is a request that drew an NRC or no reply; it reconciles into an
untimed capture. ``event`` / ``event_end`` rows are the session's link events
(:mod:`canair.captures.link_events`): an interval's start and end share an ``id``, and a start
whose end never arrived (the process died mid-disconnect) reconciles open-ended. An
``actuation`` row is one actuator-pane request (:mod:`canair.captures.actuations`).

A version 1 journal (left by an older canair) has no ``start``: each record carries a local
``date`` and ``time`` or ``at``. It is recovered as legacy sessions, one per date, as that
version wrote them.

Multiple ``meta`` lines may appear (metadata edited mid-session); reconcile uses the **last**
one. One-shot producers that already build a full session dict (scan/raw/discover) write a
single ``{"type": "session", "session": {...}}`` line instead of ``capture`` lines.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from canair.captures.actuations import actuations_by_date
from canair.captures.build import build_query_session
from canair.captures.clock import SessionClock, open_clock, parse_start, utc_clock
from canair.captures.io import (
    journal_in_use,
    lock_journal,
    mark_reconciled,
    read_records,
    reconciled_dates,
)
from canair.captures.keepmode import (
    JournalRow,
    KeepMode,
    PersistedKeepMode,
    dedup_rows,
    parse_keep_mode,
)
from canair.captures.link_events import (
    JOURNAL_EVENT,
    JOURNAL_EVENT_END,
    LinkEventKind,
    events_by_date,
)
from canair.captures.save import apply_capture_tag, current_capture_tag, save_session
from canair.captures.session_edit import set_session_field
from canair.captures.types import CaptureSession, Quality
from canair.privacy import sensitive
from canair.privacy.sensitive import SensitiveSet
from canair.profile.model import Profile
from canair.states.tokens import state_tokens
from canair.variants.tags import TAG_FIELDS

JOURNAL_VERSION = 2
JOURNAL_DIRNAME = ".journal"
JOURNAL_SUFFIX = ".jsonl"


class JournalInUseError(RuntimeError):
    """The journal is still being written by a running session."""


def _journal_dir(captures_dir: Path) -> Path:
    return captures_dir / JOURNAL_DIRNAME


class CaptureJournal:
    """Append-only write-ahead log for a single capture session.

    Open with :meth:`open`, stream rows with :meth:`append` (or a whole session
    with :meth:`append_session`), then :meth:`reconcile` on clean exit — or use
    it as a context manager, which reconciles on a clean ``__exit__`` and leaves
    the journal in place if the block raised (so it can be recovered).
    """

    def __init__(self, path: Path, captures_dir: Path, profile: Profile):
        self.path = path
        self.captures_dir = captures_dir
        self.profile = profile
        self.clock: SessionClock = open_clock()  # the recording's start: the writer seam
        self._fh = None
        self._closed = False
        self._sensitive: SensitiveSet | None = None

    # -- lifecycle ---------------------------------------------------------

    @classmethod
    def open(
        cls,
        captures_dir: Path,
        *,
        profile: Profile,
        label: str | None = None,
        vehicle_states: list | str | None = None,
        notes: str | None = None,
        source: str = "query",
        keep_mode: PersistedKeepMode | None = None,
        transport: str | None = None,
    ) -> CaptureJournal:
        """Create a fresh journal under ``captures_dir/.journal/`` and write meta."""
        jdir = _journal_dir(captures_dir)
        jdir.mkdir(parents=True, exist_ok=True)
        # Microsecond precision + PID keeps the stem unique across rapid opens —
        # e.g. rotating to a new segment in the same second the previous journal
        # was reconciled away (a second-granularity stem would collide, since the
        # existence guard below can't see an already-deleted file).
        ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        stem = f"{ts}-{os.getpid()}"
        path = jdir / f"{stem}{JOURNAL_SUFFIX}"
        n = 1
        while path.exists():
            path = jdir / f"{stem}-{n}{JOURNAL_SUFFIX}"
            n += 1
        journal = cls(path, captures_dir, profile)
        journal._fh = open(path, "a", encoding="utf-8")
        lock_journal(journal._fh)  # held until the writer exits: marks the journal as live
        meta: dict = {
            "v": JOURNAL_VERSION,
            "type": "meta",
            "start": journal.clock.header()["start"],
            "label": label or "",
            "vehicle_states": state_tokens(vehicle_states),
            "notes": notes or "",
            "source": source,
            "keep_mode": keep_mode,
        }
        if transport:
            meta["transport"] = transport
        # The car being recorded, fixed now: a crash is recovered by a later run,
        # whose own selection says nothing about this recording.
        tag = current_capture_tag(captures_dir, profile=profile)
        if tag:
            meta.update(tag)
        journal._write(meta, durable=True)
        return journal

    def _write(self, record: dict, *, durable: bool = False) -> None:
        assert self._fh is not None
        if not self._admit(record):
            return
        self._fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        if durable:
            self.flush()

    def _admit(self, record: dict) -> bool:
        """Keep a reply to a sensitive PID out of the journal (it is never saved).

        The gate sits here, not only in :func:`~canair.captures.save.save_session`, because
        the journal is on disk from the first append and outlives a crash.
        """
        if self._sensitive is None:
            self._sensitive = sensitive.set_for_captures(self.captures_dir, profile=self.profile)
        if record.get("type") in ("capture", "response"):
            return bool(sensitive.withhold([record], self._sensitive))
        if record.get("type") == "session":
            record["session"] = sensitive.withhold_session(record["session"], self._sensitive)
        return True

    def flush(self) -> None:
        """Flush buffered records durably (flush + ``fsync``).

        :meth:`append` is buffered; the monitor calls this once per poll cycle, so N payloads
        cost one ``fsync``. A hard crash loses at most the last cycle's appends.
        """
        if self._fh is None or self._fh.closed:
            return
        self._fh.flush()
        try:
            os.fsync(self._fh.fileno())
        except OSError:
            pass

    # -- streaming API -----------------------------------------------------

    def append(
        self,
        ecu_ref: str,
        pid: str,
        hex_val: str,
        at: float | None = None,
        elapsed_ms: int | None = None,
    ) -> None:
        """Append one captured payload row (buffered; caller flushes per cycle).

        ``at`` is the epoch second its response arrived (now when omitted), stored as
        ``t_ms`` on the recording's clock. ``elapsed_ms`` (wall-clock UDS round trip) is kept
        when supplied; only single per-DID reads carry it.
        """
        rec: dict = {"type": "capture", "rx": ecu_ref, "pid": pid, "payload": hex_val.upper()}
        rec["t_ms"] = self.clock.stamp(at or None)
        if elapsed_ms is not None:
            rec["elapsed_ms"] = elapsed_ms
        self._write(rec)

    def append_response(self, ecu_ref: str, pid: str, response: str) -> None:
        """Append a request that drew no payload (an NRC or no reply): an untimed capture.

        ``response`` is the text the capture stores
        (:func:`~canair.captures.build.non_answer_text`).
        """
        self._write({"type": "response", "rx": ecu_ref, "pid": pid, "response": response})

    def append_session(self, session: CaptureSession) -> None:
        """Append a fully-built session dict (one-shot scan/raw/discover)."""
        self._write({"type": "session", "session": session}, durable=True)

    def append_event(
        self,
        kind: LinkEventKind,
        at: datetime,
        *,
        event_id: int | None = None,
        **scope: str | int | None,
    ) -> None:
        """Record a link event (durably: a crash mid-disconnect is the likely ending).

        An interval event passes ``event_id``, which its :meth:`append_event_end`
        repeats; an instant event passes none. ``scope`` carries the event's own
        fields (``rx``, ``pid``, ``cause``, ``factor``, ``count``); a None is omitted.
        """
        rec: dict = {"type": JOURNAL_EVENT, "kind": kind}
        if event_id is not None:
            rec["id"] = event_id
        rec.update({k: v for k, v in scope.items() if v is not None})
        rec["at_ms"] = self.clock.stamp(at)
        self._write(rec, durable=True)

    def append_event_end(self, event_id: int, at: datetime) -> None:
        """Close the interval event opened with ``event_id``."""
        rec = {"type": JOURNAL_EVENT_END, "id": event_id, "at_ms": self.clock.stamp(at)}
        self._write(rec, durable=True)

    def append_actuation(self, record: dict, at: datetime | float | None = None) -> None:
        """Record one :func:`~canair.captures.actuations.actuation_record` sent ``at``, durably."""
        self._write({**record, "at_ms": self.clock.stamp(at)}, durable=True)

    def update_meta(
        self,
        label: str | None = None,
        vehicle_states: list | str | None = None,
        notes: str | None = None,
        transport: str | None = None,
        quality: Quality | None = None,
    ) -> None:
        """Append a meta record with the provided fields (last-wins on reconcile).

        Only non-None fields are written, so a partial update (e.g. states only)
        leaves the previously-recorded label/notes intact. ``quality`` (the
        transport exchange/error footprint) is typically written once just before
        reconcile; ``transport`` is normally set at :meth:`open`.
        """
        rec: dict = {"type": "meta"}
        if label is not None:
            rec["label"] = label
        if vehicle_states is not None:
            rec["vehicle_states"] = state_tokens(vehicle_states)
        if notes is not None:
            rec["notes"] = notes
        if transport is not None:
            rec["transport"] = transport
        if quality is not None:
            rec["quality"] = quality.copy()
        self._write(rec, durable=True)

    def _close_fh(self) -> None:
        if self._fh is not None and not self._fh.closed:
            self._fh.close()
        self._closed = True

    # -- reconcile ---------------------------------------------------------

    def reconcile(self, keep_mode: KeepMode | None = None) -> Path | None:
        """Fold the journal into a dated capture file, then delete the journal.

        Returns the capture file path, or None if there was nothing to save.
        """
        self._close_fh()
        return reconcile_file(self.path, keep_mode=keep_mode, profile=self.profile)

    def discard(self) -> None:
        """Close and delete the journal without saving (e.g. user cancelled)."""
        self._close_fh()
        self.path.unlink(missing_ok=True)

    # -- context manager ---------------------------------------------------

    def __enter__(self) -> CaptureJournal:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        # Clean exit → reconcile. Exception → leave the journal for recovery.
        if exc_type is None:
            self.reconcile()
        else:
            self._close_fh()
        return False


# ---------------------------------------------------------------------------
# Reconciliation (shared by live reconcile + recovery)
# ---------------------------------------------------------------------------


def build_session_from_records(
    records: list[dict],
    keep_mode: KeepMode | None = None,
    recovered: bool = False,
    *,
    profile: Profile,
) -> list[CaptureSession]:
    """Build capture session dicts from journal records.

    Uses the last ``meta`` record for label/vehicle_states/notes and its ``keep_mode`` unless
    ``keep_mode`` is passed explicitly. A version 2 journal (its ``meta`` has a ``start``)
    yields one session on the UTC clock. A version 1 journal yields one legacy session per
    per-record ``date`` (rows missing one fall back to the ``meta`` date). ``response`` rows
    (non-answers) are never deduplicated. Returns an empty list when the journal has no
    capture/session payloads.
    """
    meta = {"label": "", "vehicle_states": [], "notes": "", "keep_mode": None, "date": ""}
    session_records: list[dict] = []
    rows: list[JournalRow] = []
    non_answers: list[tuple[str, str, str, str]] = []
    meta_date = ""
    start_ms: int | None = None
    transport: str | None = None
    quality: Quality | None = None
    tag: dict | None = None
    for rec in records:
        rtype = rec.get("type")
        if rtype == "meta":
            if rec.get("variant") or rec.get("revisions"):
                tag = {k: rec[k] for k in TAG_FIELDS if rec.get(k)}
            for k in ("label", "vehicle_states", "notes", "keep_mode", "date"):
                if k in rec:
                    meta[k] = rec[k]
            if rec.get("date"):
                meta_date = str(rec["date"])
            if rec.get("start"):
                start_ms = parse_start(rec["start"])
            if rec.get("transport"):
                transport = str(rec["transport"])
            if rec.get("quality") is not None:
                # Untyped→typed boundary: the journal is JSONL written by (possibly
                # an older) canair, and the footprint's producer
                # (TransportStats.quality()) is itself untyped — see Quality.
                quality = cast(Quality, dict(rec["quality"]))
        elif rtype == "session":
            session_records.append(rec["session"])
        elif rtype == "capture":
            rows.append(
                (
                    rec.get("rx") or rec.get("ecu", ""),
                    rec.get("pid", ""),
                    rec.get("payload", ""),
                    rec["t_ms"] if "t_ms" in rec else rec.get("time", ""),
                    str(rec.get("date") or meta_date),
                    rec.get("elapsed_ms"),
                )
            )
        elif rtype == "response":
            non_answers.append(
                (
                    rec.get("rx", ""),
                    rec.get("pid", ""),
                    str(rec.get("response") or "unknown error"),
                    str(rec.get("date") or meta_date),
                )
            )

    # meta values come from a loosely-typed journal dict: coerce for build_query_session.
    label = str(meta.get("label") or "Recovered session")
    vehicle_states = state_tokens(meta.get("vehicle_states"))
    notes = str(meta.get("notes") or "")
    if recovered:
        notes = f"{notes} [recovered]".strip()
    # The journal is loosely-typed JSONL (maybe hand-edited, or from an older canair): re-narrow.
    effective_keep = keep_mode if keep_mode is not None else parse_keep_mode(meta.get("keep_mode"))

    # A one-shot producer stored a complete session: merge its captures in (not day-split).
    if session_records:
        # The first session dict carries the base; append the others' captures. Narrowed at
        # the *entry* boundary (untyped JSONL) so every field write below is checked, and
        # written through set_session_field so a new field lands above ``captures``.
        base = cast(CaptureSession, dict(session_records[0]))
        base["label"] = label
        set_session_field(base, "vehicle_states", vehicle_states)
        set_session_field(base, "notes", notes)
        # Provenance from meta wins (set at open); keep any already on the session.
        if transport and not base.get("transport"):
            set_session_field(base, "transport", transport)
        if quality and not base.get("quality"):
            set_session_field(base, "quality", quality)
        for extra in session_records[1:]:
            base.setdefault("captures", []).extend(extra.get("captures", []))
        return [apply_capture_tag(base, tag, profile=profile)]

    if not rows and not non_answers:
        return []

    clock = utc_clock(start_ms) if start_ms is not None else None
    if clock is not None:  # version 2: one session, whatever days it spans
        meta_date = clock.header()["date"]
        rows = [(*row[:4], meta_date, row[5]) for row in rows]
        non_answers = [(*na[:3], meta_date) for na in non_answers]
    rows = dedup_rows(rows, effective_keep)

    # Group by capture date: each day becomes its own session, in order of first appearance.
    by_date: dict[str, list[tuple[str, str, str, str | int, int | None]]] = {}
    for ecu, pid, hex_val, ts, rdate, elapsed_ms in rows:
        by_date.setdefault(rdate, []).append((ecu, pid, hex_val, ts, elapsed_ms))
    refused_by_date: dict[str, list[tuple[str, str, str]]] = {}
    for ecu, pid, response, rdate in non_answers:
        by_date.setdefault(rdate, [])
        refused_by_date.setdefault(rdate, []).append((ecu, pid, response))

    sessions: list[CaptureSession] = []
    link_events = events_by_date(records, meta_date)
    actuations = actuations_by_date(records, meta_date)
    for rdate, day_rows in by_date.items():
        session = build_query_session(
            day_rows,
            label,
            vehicle_states,
            notes,
            keep_mode=effective_keep,
            date=rdate or None,
            clock=clock,
            transport=transport,
            quality=quality,
            non_answers=refused_by_date.get(rdate, ()),
            link_events=link_events.get(rdate, ()),
            actuations=actuations.get(rdate, ()),
        )
        sessions.append(session)
    return [apply_capture_tag(s, tag, profile=profile) for s in sessions]


def reconcile_file(
    path: Path, keep_mode: KeepMode | None = None, recovered: bool = False, *, profile: Profile
) -> Path | None:
    """Reconcile a single journal file into its captures dir, then delete it.

    The captures dir is the journal's grandparent (``.../captures/.journal/x`` →
    ``.../captures``). A version 2 journal yields one session, saved to the file of its
    start's UTC date; a version 1 journal one per day. Returns the last capture file
    path written, or None if empty.
    """
    if not path.exists():
        return None
    captures_dir = path.parent.parent
    records = read_records(path)
    sessions = build_session_from_records(
        records, keep_mode=keep_mode, recovered=recovered, profile=profile
    )
    saved = reconciled_dates(records)
    sessions = [s for s in sessions if s.get("captures") and str(s.get("date")) not in saved]
    written: Path | None = None
    for session in sessions:
        written = save_session(session, captures_dir, stamp_variant=False, profile=profile)
        mark_reconciled(path, str(session.get("date")))
    path.unlink(missing_ok=True)
    return written


# ---------------------------------------------------------------------------
# Orphan discovery + recovery
# ---------------------------------------------------------------------------


def list_orphans(captures_dir: Path) -> list[Path]:
    """Return leftover journal files under ``captures_dir/.journal/`` (sorted).

    A journal a running session still writes is not an orphan, and is left out.
    """
    jdir = _journal_dir(captures_dir)
    if not jdir.is_dir():
        return []
    return [p for p in sorted(jdir.glob(f"*{JOURNAL_SUFFIX}")) if not journal_in_use(p)]


def recover(path: Path, discard: bool = False, *, profile: Profile) -> Path | None:
    """Reconcile (or ``discard``) a single orphaned journal.

    On recover, the session notes are tagged ``[recovered]``. On discard, the
    journal is deleted without saving. Returns the capture file path (recover) or
    None (discard / empty).
    """
    if journal_in_use(Path(path)):
        raise JournalInUseError(f"{Path(path).name} belongs to a running session")
    if discard:
        Path(path).unlink(missing_ok=True)
        return None
    return reconcile_file(Path(path), recovered=True, profile=profile)
