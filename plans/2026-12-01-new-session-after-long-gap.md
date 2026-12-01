# Monitor: start a new capture session after a long disconnect

Status: **DONE** (2026-12-01). Paths are relative to `src/canair/`.

## Problem

`canair monitor --save` re-homes a dropped link and keeps writing to the same journal
(`plans/2026-08-03-monitor-reconnect-and-wait.md`: "continue the *same* journal/session … No new
segment"). That is right for a cell handover of a few seconds. It is wrong when the gap is long.
With `--wait` a run can sit through hours of a sleeping car or a parked WiCAN, then reconnect and
append a drive to the old session. One session then holds two unrelated recordings:

- One label, one state set and one `quality` cover both halves. The state back-fill is the union
  of both (`PARKED` + `DRIVING` on one session).
- Every analysis that works per session (alignment, detrending, state scoping) sees one long
  span with a hole in it.

## Behaviour

When the monitor reconnects and the data gap is at least `transport.new_session_after` seconds,
the recorder closes the current session and opens a new one, exactly as the `n` key does. A
shorter gap keeps today's behaviour: the same session, with the gap in `link_events`.

- **The gap** runs from the last coherent answer before the drop to the moment the reconnect
  succeeds. This is the span that `LinkEventTracker.disconnected` already opens the `disconnect`
  event at, so the stale cycles before a liveness trip count.
- **Default 300 s**, the same as `analysis/align.py::DEFAULT_SESSION_GAP_S`, the gap at which the
  analysis already treats data as a separate session. `0` disables the split.
- **Only while recording.** Without a journal (no `--save`, no `n`) there is nothing to split.
- **No empty sessions.** A session with no captures reconciles to nothing today
  (`journal.py::reconcile_file`), so a split right after a split writes no file.
- **The new session keeps the label and notes.** Vehicle states follow `--state`/the save dialog
  when the user set them explicitly. Otherwise the new session back-fills from what it observes,
  as after `n`.
- **The user sees it.** The TUI shows a flash and the non-interactive loop prints a notice:
  `gap of 7m12s — saved the previous session to 2026-12-01.json, recording a new one`. The file
  banner is deferred as for `n` (`MonitorRecorder.deferred_saves`).

Note: without `--wait`, the reconnect window (`reconnect_max_wait`, 60 s) is shorter than the
default threshold. A split then happens only when stale cycles before the trip push the gap over.
The main case is `--wait`.

## Design

1. **Config** — `config/transport.py::new_session_after()`, read like `reconnect_max_wait`
   (non-negative, non-finite falls back to the default). Document it in `config.example.yaml`.
2. **Gap measurement** — `LinkEventTracker.gap_seconds()` is the age of the open disconnect,
   on the tracker's own clock, so tests can drive it.
3. **Link events across the split** — `LinkEventTracker.end_gap()` closes the open
   `disconnect` in the old journal at the split. The rotation that follows has no disconnect to
   restate, so the new session starts after the gap. Every other open event (`unpolled`,
   `paused`, `ecu_silent`) is restated as `segment_rotated` does.
4. **The split** — `live/monitor/run.py::split_if_long_gap` ends the gap and calls
   `MonitorRecorder.new_segment` with the current label, notes and explicit states. It returns
   the notice text, or None when the session continues. It lives next to the poll loops, not in
   the recorder, because `record.py` is at the 500-line limit.
5. **One reconnect path** — `run.py::_attempt_reconnect` and
   `tui/apps/monitor/polling.py::_attempt_reconnect` were two copies of the same logic. Both
   runners now call `live/monitor/run.py::resume_after_drop` (Boy Scout). After a successful
   reconnect it calls `split_if_long_gap`, before the next
   poll, so no new payload lands in the old journal. `MonitorReconnector` stays
   transport-only: `canair memory image` uses it and has no capture session.

## Out of scope

- `canair memory image` and the other commands that use the reconnector: they record no monitor
  session.
- Splitting on a long `pause` or on a state change. Different triggers, separate decision.
- A CLI flag. The threshold is a property of the user's link and car, like `reconnect_max_wait`.

## Tests

- `tests/config/test_config.py`: the reader's default, `0`, and invalid values.
- `tests/captures/test_link_events.py`: `gap_seconds`, and after `end_gap` the old journal
  closes the `disconnect` while the rotation restates only the other open events.
- `tests/live/monitor/test_monitor_resume.py`: with a scripted reconnector and a fake clock, a
  short gap keeps one journal, a long gap gives two with the label, notes and explicit states
  carried over, and no split happens without a journal, with the threshold at `0`, or when the
  reconnect fails.

## Docs

- `docs/development/link-health.md` and `docs/concepts/remote-and-cellular.md`: the reconnect
  section says when a recording continues and when it starts a new session.
- `docs/concepts/remote-and-cellular.md` config table: the new key.
- Mark the "No new segment" line in `plans/2026-08-03-monitor-reconnect-and-wait.md` as
  superseded by this plan.
