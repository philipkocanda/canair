"""Live monitor — capture recording / journaling backend.

:class:`MonitorRecorder` is the collaborator that owns the monitor's *durability*
concern: per-cycle payload recording (frame accounting + display/`--save`
history), the write-ahead capture journal, on-demand (`s`) saves, starting and rotating
a recording (`n`, or a reconnect after a long gap: ``run.py::split_if_long_gap``), and the
current segment's label/state/notes metadata.

Factored out of :class:`canair.live.monitor.controller.MonitorController` (mirrors
:class:`canair.live.monitor.raw_poller.MonitorRawPoller` and
:class:`canair.live.monitor.edit.MonitorEditor`) so the recording/journaling
logic is a self-contained, independently testable unit rather than another arm of
the controller god object. Callers read it as ``controller.recorder``; the controller
holds the poll/display state (``prev_hex``) the recorder reads via its ``self.c`` back-ref.
"""

from __future__ import annotations

import contextlib
import io
import time
from datetime import datetime
from typing import TYPE_CHECKING, cast

from canair.captures.keepmode import KEEP_CHANGES, KEEP_LAST
from canair.captures.types import Quality
from canair.expression.results import EcuFrame
from canair.render.clock import format_epoch

from ...states.tokens import parse_states
from .history import PayloadHistory, extend_runs
from .record_write import merge_history, open_journal, write_merged

if TYPE_CHECKING:
    from .controller import MonitorController

#: Seconds between the quality footprints a journaled segment writes while it records.
QUALITY_CHECKPOINT_S = 60.0


class MonitorRecorder:
    """Owns the monitor's capture recording, journaling, and save/segment logic.

    Constructed with a back-reference to the :class:`MonitorController`
    (``self.c``), which it reads for poll/display state (``prev_hex``,
    ``keep_mode``/``keep_n``, ``captures_dir``, ``view.query_label``,
    ``suggested_state``, ``_ecu_ref``) and updates in place while recording.
    """

    def __init__(self, controller: MonitorController) -> None:
        self.c = controller
        # Frame accounting (surfaced in the status line). total_frames counts every
        # fresh (non-stale) payload received across all cycles — the "captured"
        # figure; unique_frames counts distinct (ecu, pid, payload) values seen.
        self.total_frames = 0
        self.unique_frames = 0
        self._seen_payloads: set[tuple[tuple[str, str], str]] = set()
        # The live view's per-PID runs of identical payloads (display only).
        self.hex_history: PayloadHistory = {}
        # The rows an on-demand save writes when no journal is recording them,
        # kept by the keep-mode (every poll, or only value-transitions).
        self.save_history: dict[tuple[str, str], list[tuple[str, float]]] = {}
        # High-water mark of payloads already written by a non-journal on-demand
        # save (the fallback --save-off path), per PID key. Repeated 's' presses
        # only write rows beyond this, so a payload is never saved twice in one run.
        self._saved_counts: dict[tuple[str, str], int] = {}
        # Current --save segment metadata (label/states/notes), surfaced by the
        # TUI header. Kept in sync as the initial journal is opened and whenever
        # the user edits (`s`) or rotates a segment (`n`); the journal itself only
        # keeps these in its write-ahead log, so we mirror them here for display.
        self.session_label = ""
        self.session_notes = ""
        self.session_states: list[str] = []
        # Write-ahead journal (durability): when --save is on, every polled payload
        # is appended here as it arrives and reconciled into a capture file on exit.
        # Set by mode_monitor, or by `n` on a run that began without --save. A dropped
        # connection or crash leaves the journal on disk for `canair captures uds --recover`.
        self.journal = None
        # True once the user sets a non-empty state via the TUI save dialog, so the
        # end-of-run auto-suggest fallback doesn't clobber their choice.
        self.state_explicit = False
        # Every distinct state auto-suggested from decoded values across the
        # *current segment's* lifetime, insertion-ordered. The end-of-run /
        # segment-rotate back-fill uses this union (not a single point-in-time
        # snapshot) so a segment that charged then went idle is still labelled
        # `charging` — the exit snapshot alone would miss it.
        self.observed_states: dict[str, None] = {}
        # The same accumulator for the non-journal on-demand save, reset after each
        # `s` write: the span that write covers is "since the previous write", which
        # a journal segment boundary does not track.
        self._unsaved_states: dict[str, None] = {}
        # The states the save dialog last pre-filled (see offer_states). Saving
        # them unchanged keeps the segment auto-labelled instead of pinning it.
        self._offered_states: list[str] | None = None
        self._offered_next: list[str] | None = None
        # Transport-diagnostics baseline for the current segment: a snapshot of the
        # active client's .diag counts taken when the segment starts, so each
        # segment's recorded `quality` reflects only its own span (diff at
        # reconcile). None = start-of-run (baseline is zero → whole run so far).
        self._diag_base: dict[str, int] | None = None
        # When the journal last got a quality checkpoint (time.monotonic()); the first
        # cycle writes one.
        self._quality_written_at = float("-inf")
        # Session/segment timing + history, surfaced by the TUI session-info modal.
        # run_started_at is the whole monitor run's start; segment_started_at resets
        # on each 'n' rotate; segment_frames_base is total_frames at the current
        # segment's start (so per-segment frame count = total_frames - base).
        # segments holds a summary dict of each closed segment (oldest first).
        self.run_started_at = datetime.now()
        self.segment_started_at = self.run_started_at
        self.segment_frames_base = 0
        self.segments: list[dict] = []
        # Save banners produced while the TUI owned stdout (an on-demand 's' save
        # or an 'n' segment rotate). Textual redirects stdout for the app's whole
        # lifetime, so those lines would be silently dropped; mode_monitor drains
        # this after the app (and any modal) is gone, so a save always reports the
        # file it landed in.
        self.deferred_saves: list[str] = []

    def segment_quality(self) -> Quality | None:
        """Data-quality footprint for the current segment, or None if unavailable.

        The active client's exchange/error counts since :attr:`_diag_base` (set at
        segment start). Recorded onto the reconciled session so a capture carries
        the transport health it was gathered under.
        """
        diag = self._diag_recorder()
        if diag is None:
            return None
        # Untyped→typed boundary: TransportStats.quality() builds its dict by
        # looping over ERROR_CATEGORIES (plain `str` keys), so it can't return a
        # TypedDict without those categories becoming a Literal too.
        return cast(Quality, diag.diff(self._diag_base or {}).quality())

    def _diag_recorder(self):
        """The controller's active-client diag recorder, or None (older/fake controllers)."""
        fn = getattr(self.c, "diag_recorder", None)
        return fn() if callable(fn) else None

    def _reset_diag_base(self) -> None:
        """Snapshot the active client's diag counts as the new segment's baseline."""
        diag = self._diag_recorder()
        self._diag_base = diag.snapshot() if diag is not None else None

    def observe(self, new_queries: list[EcuFrame]) -> None:
        """Record freshly-polled payloads: update ``prev_hex`` + histories/journal.

        The durability half of the controller's ``_record`` (the controller keeps
        the ``decoded_values``/``prev_snapshot`` display half). Stale re-shown
        values and empty payloads are skipped.
        """
        c = self.c
        for ecu_label, pid_results in new_queries:
            for entry in pid_results:
                if entry.get("stale"):
                    continue  # a re-shown last-good value on timeout — not fresh data
                raw = entry.get("raw_hex", "")
                if not raw:
                    continue
                key = (ecu_label, entry["pid"])
                c.prev_hex[key] = raw
                # Frame accounting: every fresh payload is a captured frame; track
                # distinct (key, payload) so the status line can show captured vs
                # unique.
                self.total_frames += 1
                sig = (key, raw)
                if sig not in self._seen_payloads:
                    self._seen_payloads.add(sig)
                    self.unique_frames += 1
                # Per-PID acquisition time (the moment the response arrived), kept to
                # the millisecond, so sequentially-polled PIDs keep their skew.
                acq = entry.get("acquired_at") or time.time()
                ts = format_epoch(acq, "%H:%M:%S", ms=True)  # the live view's run label
                keep_n = c.keep_n if c.keep_mode == KEEP_LAST else None
                if self.journal is not None:
                    # Journaled: the write-ahead log is the source of truth on exit,
                    # so skip the redundant in-memory save_history growth.
                    with contextlib.suppress(Exception):
                        self.journal.append(c._ecu_ref(ecu_label), entry["pid"], raw, acq)
                else:
                    rows = self.save_history.setdefault(key, [])
                    if c.keep_mode != KEEP_CHANGES or not rows or rows[-1][0] != raw:
                        rows.append((raw, acq))
                        if keep_n and len(rows) > keep_n:
                            del rows[:-keep_n]
                extend_runs(self.hex_history.setdefault(key, []), raw, ts, limit=keep_n)
        # One durable flush per cycle instead of an fsync per payload — keeps the
        # poll loop (and TUI) off N serial fsync syscalls when saving many PIDs.
        if self.journal is not None:
            with contextlib.suppress(Exception):
                self.journal.flush()
        # Accumulate the state auto-suggested from this cycle's decoded values, so
        # the segment's back-fill reflects everything it saw (not just the state
        # active at reconcile time). Cheap; only consulted when no explicit state.
        self._observe_state()
        self._checkpoint_quality()

    def _observe_state(self) -> None:
        """Fold this cycle's auto-suggested state(s) into ``observed_states``.

        When the union grows on a journaled segment with no explicit state, the journal
        gets it at once: a writer that dies never reaches the back-fill on close, and
        recovery then reconciles the states this run saw.
        """
        grew = False
        with contextlib.suppress(Exception):
            for suggested in self.c.state.suggested_states():
                if suggested not in self.observed_states:
                    self.observed_states[suggested] = None
                    grew = True
                self._unsaved_states.setdefault(suggested, None)
        if grew and self.journal is not None and not self.state_explicit:
            with contextlib.suppress(Exception):
                self.journal.update_meta(vehicle_states=list(self.observed_states))

    def _checkpoint_quality(self) -> None:
        """Write the segment's quality footprint into the journal, at most once a minute.

        The close writes the final footprint. This copy is what a recovered session keeps.
        """
        if self.journal is None:
            return
        now = time.monotonic()
        if now - self._quality_written_at < QUALITY_CHECKPOINT_S:
            return
        self._quality_written_at = now
        with contextlib.suppress(Exception):
            quality = self.segment_quality()
            if quality is not None:
                self.journal.update_meta(quality=quality)

    def offer_states(self, *, next_segment: bool = False) -> list[str]:
        """The states the save dialog should pre-fill, remembered as the offer.

        The union observed over the span the save will cover — the current
        segment when journaling, else everything since the last on-demand write —
        not the state active at the keypress, which loses a state the car left
        before ``s`` was pressed (a 12 V top-up that ended a minute earlier saved
        as plain PARKED). Falls back to the instantaneous suggestion when nothing
        has been observed yet. ``next_segment`` is the ``n`` dialog, which labels
        a segment that has not started, so it offers the state active now.
        """
        if next_segment:
            offered: list[str] = []
            with contextlib.suppress(Exception):
                offered = list(self.c.state.suggested_states())
            self._offered_next = offered
            return offered
        observed = self.observed_states if self.journal is not None else self._unsaved_states
        offered = list(observed)
        if self.journal is not None and self.state_explicit:
            offered = list(self.session_states)  # keep showing the user's own choice
        if not offered:
            with contextlib.suppress(Exception):
                offered = list(self.c.state.suggested_states())
        self._offered_states = offered
        return offered

    @staticmethod
    def _is_offer(states: list[str], offered: list[str] | None) -> bool:
        """Whether ``states`` is a dialog's pre-fill, accepted unchanged."""
        return offered is not None and set(states) == set(parse_states(offered))

    def _backfill_states(self) -> list[str] | None:
        """States to back-fill the closing segment with when none was set explicitly.

        The union of everything observed over the segment's span (insertion
        order), falling back to the instantaneous auto-suggest if the accumulator
        is empty (e.g. a segment too short to complete a decode cycle). ``None``
        when nothing can be inferred, leaving the segment unlabelled.
        """
        if self.observed_states:
            return list(self.observed_states)
        with contextlib.suppress(Exception):
            suggested = self.c.state.suggested_states()
            if suggested:
                return suggested
        return None

    def open_journal(self, label: str | None, vehicle_states, notes: str | None):
        """Open (and store) the write-ahead journal for the current run/segment."""
        self.journal = open_journal(self.c, label, vehicle_states, notes)
        return self.journal

    def has_captures(self) -> bool:
        """True when there's at least one payload available to save."""
        return bool(self.save_history) or bool(self.c.prev_hex)

    def set_segment_meta(
        self, label: str | None, states: list[str] | None, notes: str | None
    ) -> None:
        """Mirror the journal's last-wins metadata onto the display fields."""
        if label:
            self.session_label = label
        if states:
            self.session_states = list(states)
        if notes is not None:
            self.session_notes = notes

    def _defer_save_output(self, buf: io.StringIO) -> None:
        """Queue save output captured while the TUI owned stdout, for post-exit printing.

        The capture writer prints its own "Saved N capture(s) to <path>" banner to stderr;
        inside the TUI that is discarded. Collecting it here lets
        :func:`~canair.live.monitor.controller.mode_monitor` replay it once the screen is handed back
        (a multi-day reconcile writes one file per day, so it emits several banners).
        """
        for line in buf.getvalue().splitlines():
            if line.strip():
                self.deferred_saves.append(line.rstrip())

    def drain_deferred_saves(self) -> list[str]:
        """Pop the queued save banners (see :meth:`_defer_save_output`)."""
        lines = list(self.deferred_saves)
        self.deferred_saves.clear()
        return lines

    def save_now(self, label: str, vehicle_states=None, notes: str | None = None) -> str:
        """Save the payloads captured so far (on-demand save from the TUI).

        ``vehicle_states`` may be a comma-separated string (as typed in the TUI
        dialog) or a token list; it is normalized to a list. Writes the rows kept
        since the last save (by the keep-mode), else just the latest per-PID
        snapshot, merged with the current values. Returns a one-line summary for display.
        Never writes to stdout (the TUI owns the screen); the destination banner
        is deferred to :attr:`deferred_saves` and printed after the app exits.
        """
        states = parse_states(vehicle_states)

        # Journal active (--save): payloads are already durably journaled and
        # reconciled on exit. The on-demand save just updates the metadata that
        # the reconciled session will carry (label/states/notes), applied live.
        if self.journal is not None:
            with contextlib.suppress(Exception):
                self.journal.update_meta(label, states, notes)
            self.set_segment_meta(label, states, notes)
            # Accepting the pre-filled union unchanged leaves the segment
            # auto-labelled, so states observed after the keypress still count.
            if states and not self._is_offer(states, self._offered_states):
                self.state_explicit = True
            state_txt = f", state={', '.join(states)}" if states else ""
            return (
                f"Session updated: {label!r}{state_txt} — recording continues "
                "(auto-saved on quit / new session)."
            )

        merged = merge_history(self.save_history, self.c.prev_hex)
        if not merged:
            return "No payloads captured yet — nothing to save."

        # Only write rows that appeared since the last on-demand save. Repeated
        # 's' presses re-merge the full history, so without this a payload would
        # be written once per press. The high-water mark is per PID; advance it
        # by the number of rows written so the next press starts after them.
        new_merged: dict[tuple[str, str], list[tuple[str, float]]] = {}
        for key, entries in merged.items():
            already = self._saved_counts.get(key, 0)
            fresh = entries[already:]
            if fresh:
                new_merged[key] = fresh
        if not new_merged:
            return "Nothing new since last save."

        captures_dir = self.c.captures_dir
        if captures_dir is None:
            captures_dir = self.c.profile.captures_dir

        n_pids = len(new_merged)
        n_payloads = sum(len(v) for v in new_merged.values())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            path = write_merged(
                new_merged,
                label,
                states,
                notes or "",
                captures_dir,
                # save_history applied the keep-mode as it grew (see observe()).
                keep_mode=self.c.keep_mode,
                transport=getattr(self.c, "transport_type", None),
                quality=self.segment_quality(),
                profile=self.c.profile,
            )
        self._defer_save_output(buf)
        for key, entries in merged.items():
            self._saved_counts[key] = len(entries)
        self._unsaved_states = {}
        self._offered_states = None
        return f"Saved {n_payloads} payload(s) across {n_pids} PID(s) → {path.name}"

    def new_segment(self, label: str, vehicle_states=None, notes: str | None = None) -> str:
        """Finish the current recording and start the next; with none running, start one.

        With a journal open (``--save``, or an earlier call), reconciles it into a capture
        file, then opens a new empty journal carrying the provided label/states/notes, so one
        monitor run can produce several independently-labelled sessions. Without one, only
        the open step happens: the recording begins now and holds nothing captured before
        this call. Returns a one-line summary; never writes to stdout (the TUI owns the
        screen) — the destination banner is deferred to :attr:`deferred_saves` and printed
        after the app exits.
        """
        states = parse_states(vehicle_states)
        written = None
        was_recording = self.journal is not None
        if was_recording:
            written = self._close_segment()

        self.journal = open_journal(self.c, label, states, notes)
        # Each segment is its own capture, so it reads the one-shot records again.
        schedule = getattr(self.c, "schedule", None)
        if schedule is not None:
            schedule.rearm()
        # A disconnect still open belongs to both segments: restate it in the new one.
        tracker = getattr(self.c, "link_events", None)
        if tracker is not None:
            tracker.segment_rotated()
        # Likewise an output still on: the new segment says it was driven from its start.
        actuation = getattr(self.c, "actuation", None)
        if actuation is not None:
            actuation.journal_held()
        # As with `s`: the pre-filled current state accepted unchanged is an
        # auto-suggestion, so the new segment still back-fills from what it sees.
        self.state_explicit = bool(states) and not self._is_offer(states, self._offered_next)
        self._offered_next = None
        # Fresh segment: reset the observed-state accumulator so it doesn't carry
        # the previous segment's states into this one's back-fill, and rebase the
        # diag baseline so the new segment's quality counts only its own span.
        self.observed_states = {}
        self._offered_states = None
        self._reset_diag_base()
        self._quality_written_at = float("-inf")
        # Reset per-segment timing/frame baseline for the new segment.
        self.segment_started_at = datetime.now()
        self.segment_frames_base = self.total_frames
        # Reset the display metadata to the new segment's (label always set here).
        self.session_label = label or ""
        self.session_states = list(states or [])
        self.session_notes = notes or ""

        if not was_recording:
            return f"Now recording {label!r} — written to a capture file when you quit."
        if written is not None:
            return f"Session saved → {written.name}. Now recording {label!r}."
        return f"Now recording new session {label!r}."

    def _close_segment(self):
        """Reconcile the open journal into a capture file; return the file written, or None.

        Gives the closing segment its states when none were set explicitly (the union of
        everything auto-suggested across its span, mirroring the end-of-run reconcile in
        ``mode_monitor``, not just the state active now) and its transport data-quality
        footprint, and files its summary under :attr:`segments`.
        """
        assert self.journal is not None
        closing_states = list(self.session_states)
        if not self.state_explicit:
            backfill = self._backfill_states()
            if backfill:
                closing_states = backfill
                with contextlib.suppress(Exception):
                    self.journal.update_meta(vehicle_states=backfill)

        with contextlib.suppress(Exception):
            quality = self.segment_quality()
            if quality is not None:
                self.journal.update_meta(quality=quality)

        written = None
        buf = io.StringIO()
        with contextlib.suppress(Exception), contextlib.redirect_stdout(buf):
            with contextlib.redirect_stderr(buf):
                written = self.journal.reconcile()
        self._defer_save_output(buf)
        self._record_closed_segment(closing_states, written)
        return written

    def _record_closed_segment(self, states: list[str], written) -> None:
        """Append a summary of the segment being closed to :attr:`segments`."""
        self.segments.append(
            {
                "label": self.session_label or self.c.view.query_label() or "Monitor",
                "states": list(states),
                "notes": self.session_notes,
                "started_at": self.segment_started_at,
                "ended_at": datetime.now(),
                "frames": self.total_frames - self.segment_frames_base,
                "written": written.name if written is not None else None,
            }
        )
