# Capture clock: a UTC session start plus an offset per row

Status: **stages 1 to 4 built, and the bundled profiles converted** (2026-11-30), see "Built".
Decision 4 (legacy reading) and decision 5 (the other stores) are open. Design note for items 7
and 8 of `plans/2026-11-30-analysis-confounds-and-missed-signals.md` (its finding C3). It
changes the capture format and what several commands print, so it is user-facing.

Related: `plans/2026-11-30-analysis-speed-and-memory.md`. Its groups 1 to 4 are built and
rewrote the loader this plan builds on. Its item 9 is built inside stage 1. See "Order against
the analysis speed plan".

**Proposal.** A session stores the instant it started, in Coordinated Universal Time (UTC). Each
capture, state span, link event and actuation stores its distance from that instant in
milliseconds. Local time exists only where a person reads or types a time. No time zone and no
UTC offset is stored, so a capture file carries no location data.

## Built

### Stage 1: seams, no format change

The capture files are unchanged. The reference output was recorded on the tree before stage 1
(`3e437968`), with `--until 2026-11-29` where a report covers the whole store. Stage 1 prints
the same bytes for all 26 recorded outputs:

- the `--json` reports of `investigate BMS 2101`, `investigate BMS 2101 --bits`, `investigate
  BMS` and `correlate`, and the text of `captures uds --summary`, `decode BMS 2101` and `decode
  BMS` (the set the speed plan uses);
- `captures uds --sessions` (text and `--json`), `hunt VCU 2101 --against BMS:2101:SOC_BMS`, the
  same with `--per-session`, `align` as CSV and as `--json`, and with a sub-day `--since` and
  `--until`;
- on 2026-10-25, the day with the repeated hour: `investigate --counters`, `--events`, `--dwell`,
  `investigate BMS 2101`, `decode --dump-bytes` and `decode --corr`;
- `decode BMS 2101 --last-session`;
- four of the above again under `TZ=UTC`.

What is in the tree:

- **The session clock** is `captures/clock.py`. It reads legacy sessions only: the relative
  answer is the milliseconds since local midnight, the absolute answer the epoch second, by the
  formula of `datetime.timestamp()`, so a value equals the old one to the bit. A day with a
  daylight saving change reads each time through the zone rules. `tests/captures/test_clock.py`
  checks the equality for every minute of a normal day and both transition days, in three zones.
- **The instant on each entry.** `flatten_session` puts `epoch_s` on each row, parsed once
  together with the offset that resolves the row's state span. `dates.entry_epoch` reads it, and
  `dates.entry_datetime` returns it as a UTC datetime. The scope filters and `session_anchors`
  compare epochs. A `--last-session` start is a UTC datetime.
- **Speed item 9.** `TimePoint` holds `ts` and `hold_ts` in epoch seconds (`dt` is a property
  for views). `LoadedPid.epochs` is the PID's one list of epoch seconds, and every series built
  from the PID holds those float objects. The fill vectors, the session ends and
  `payload_matrix` are in epoch seconds. `prepare_series` converts nothing.
- **The display helper** is `render/clock.py`. `align`, `decode --dump-bytes`, the `investigate`
  timelines and counters, the scope banners and the captures stepper print through it.
- **The writer seam** is `clock.stamp`. The capture builders, the journal, the save path, the
  actuation record, the read and monitor recorders and `import uds` take their time fields from
  it, and it still writes the legacy fields.
- **The ratchets** are `capture_time_reads` (45) and `zoneless_clock_calls` (27) in
  `tests/contracts/baseline.json`, counted by `scripts/check/capture_clock.py`. The scan skips
  `device`, `uds` and the memory packages, whose `at` keys are not capture times. The two clock
  modules load when the parser is built, so `parser_build_modules` went from 657 to 659, with
  the user's approval.

Choices made while building:

- **The wall clock stays where the old code subtracted naive datetimes.** Before stage 1, a
  difference of two capture times was the local wall clock's difference, while the joins used epoch
  seconds. At the end of the repeated hour the two differ by an hour. With elapsed time in the
  session split, `hunt --per-session` cut the overnight recording of 2026-10-24 to 25 in another
  place, and its `r` values moved in the eighth digit. To keep output identical,
  `clock.wall_seconds_between` and `clock.wall_shifted_epoch` give the wall-clock reading for the
  session split, the lag step, the fill summary and the `--max-hold` cap. The views that step
  through captures or measure durations (`investigate --events` and `--dwell`, the counter span, the
  stepper) read the display zone's wall clock. Stage 3 removes these with the legacy sessions.
- **Not yet through the clock:** `parse_time_key` still serves `link_events`, `actuations`,
  `inferred_gaps`, the stepper's gap list, `captures --sessions` and the explorer export, which
  all read `at` and `time` strings inside one session. `live/monitor/link_events.py` and the
  monitor's actuation pane still take naive local datetimes, which the seam writes unchanged.
  These are in the two counts.
- **Cost.** Three runs each, medians, on the tree before and after stage 1:

  | Command | Before | After |
  |---|---|---|
  | `decode BMS 2101` | 2.63 s, 365 MB | 2.69 s, 367 MB |
  | `captures uds --summary` | 3.60 s, 692 MB | 3.65 s, 710 MB |
  | `investigate uds BMS` (sweep) | 9.11 s, 728 MB | 8.77 s, 744 MB |
  | `investigate uds BMS 2101` | 24.7 s, 2.08 GB | 20.2 s, 1.74 GB |
  | `correlate uds` | 30.1 s, 1.79 GB | 25.9 s, 1.46 GB |
  | `investigate uds BMS 2101 --bits` | 57.4 s, 3.83 GB | 48.8 s, 3.15 GB |

  The last three are one run each. The loader parses the time of every row now, which costs
  about 200 ns per row. A memo of each `HH:MM` per session cut the parse by about a third.

### Stage 2: the new format for new recordings

Every new session is on the UTC clock. The commits, in order: `e18dc79b` (the key name of
section 7), `8f945a81` (schema and reading), `2fccd210` (folding), `91eaf742` (display and
`display.timezone`), `b6d8964a` (scope flags), `fa6bea8e` (`feat!`, machine-readable output),
`d46529f2` (session identity), `732d4424` (`feat!`, the writer and journal version 2).

What is in the tree:

- **Schema.** `start`, `t_ms`, `at_ms`, `until_ms` as in section 1. The schema forbids the
  legacy fields of spans, link events and actuations in a session with a `start`, and the reverse.
  `validate captures` checks that capture rows do not mix the two forms and that `date` is the UTC
  date of `start`. The row check stays in Python, so the per-row schema cache still works: the
  cache keys a `t_ms` by its sign, not its value.
- **Reading.** `SessionClock` has a UTC form (`utc_clock`, `start_ms`); `row()` and `mark()` read
  either form. A loaded row carries `t_ms` (its place on the session clock, ms since midnight on a
  legacy session), `epoch_s` and `session_start`. Loaded spans, link events and actuations carry
  `at_ms`/`until_ms` (`link_events.event_ms` reads a stored item of either form). Gaps, inferred
  gaps, state inference, the sessions view, the stepper and the explorer export work on offsets.
- **Writer seam.** `clock.open_clock`, `SessionClock.header` and `SessionClock.stamp`. The legacy
  `clock.stamp` is removed. Only a version 1 journal's recovery (and a builder given legacy time
  strings, which tests use) still writes a legacy session.
- **Journal version 2** (section 4): `meta.start` and offsets; one session per recording. A
  version 1 journal recovers as before, one legacy session per date.
- **Display.** `render/clock.py` holds the display zone (`set_display_zone`, read from
  `display.timezone` by `cli/args/notation.py`), marks a repeated hour with the UTC offset, and has
  `DayMarker` for multi-day timelines (`investigate --events`, the `align` and `decode` tables).
- **Scope flags** (section 6) read in the display zone, `Z` is UTC, and a row is in scope by its
  instant. On the bundled Ioniq store, all 54 days select the same rows by `--date` as by the
  session date, and `--until 2026-11-29` selects 498,822 entries either way.
- **Output** (section 7): `timestamp`, `until_timestamp`, `first_timestamp`, `last_timestamp`,
  `timestamps`.
- **Identity** (section 9): the anchor's time slot is `start+t_ms`; the merge orders UTC sessions
  by the ISO instant of their first capture.
- **Ratchets.** `capture_time_reads` went from 45 to 2 (`decode/calc.py` reads a scope dict's
  `until`, not a capture time; the explorer's legacy midnight rule reads `time`).
  `zoneless_clock_calls` went from 27 to 19. No ceiling went up.
- **Tests.** `tests/captures/test_utc_sessions.py` records with a fake clock across midnight, the
  repeated hour and the skipped hour, and gets one session with strictly increasing offsets.
  `tests/integration/test_utc_analysis_zone.py` runs `align` (JSON and CSV), `correlate`, `hunt`,
  `decode` and `--sessions` over a UTC session under `TZ=UTC` and `TZ=America/New_York` and
  compares the output byte for byte.
- **Loopback emulator.** `read --save` of three Mode-01 PIDs into a throwaway copy of the
  `elm327-emulator` fixture profile wrote a session with `start` and `t_ms` (10, 13, 13), `validate
  captures` passed, and `captures uds --sessions` showed the local start time.

Differences from the design:

- **The golden tests pin the zone.** A legacy capture reads in this machine's zone and the
  machine-readable output is UTC, so the golden harness (`tests/support/golden.py`) runs in
  `Europe/Amsterdam`, the zone the fixtures were recorded in.
- **An untimed new session has a `start` too** (a scan, a discover, a non-answer). Section 1 lets
  a session have neither field; giving it a `start` places it on the timeline exactly, so
  `session_anchors` uses it.
- **The wall-clock readings of stage 1 stay** (`wall_seconds_between`, `wall_shifted_epoch`) and
  apply to UTC sessions too. They differ from elapsed time only across a clock change. Stage 3
  removes them with the legacy sessions.
- **Two commits are `feat!`**: the output change (`fa6bea8e`) breaks `--json` and CSV consumers
  on its own, so it carries its own `BREAKING CHANGE` footer beside the writer's.
- **Text views print milliseconds** (`10:03:34.000`) where they printed the stored string, since
  they read the instant now.
- **`import uds --from-log`** no longer refuses a log that runs past midnight; it imports one
  session. A wall-clock log supplies its UTC start itself.
- The live monitor's own clocks (`live/monitor/link_events.py`, the actuation pane) still use
  naive local datetimes, which `SessionClock.stamp` reads as local wall time. The live view's
  history labels are display strings.

Not verified: a `monitor --save` recording (the TUI) on the emulator, a recording that crosses
a real clock change on a real machine, and an older canair reading a new session (Compatibility).

What is next: stage 4, and decisions 4 and 5, which stay open.

### Stage 3: the migration mode

The code is built, and the bundled profiles are converted: see "The run on the bundled
profiles". Before that run, every run on a bundled profile was `--dry-run`, and the mode ran for
real only on throwaway copies in the temporary directory.

What is in the tree:

- **The mode** is `canair captures uds --convert-to-utc [ZONE]`, in `cli/commands/captures/
  convert_to_utc.py` (command) and `convert_to_utc_render.py` (report, `--json`). A bare flag
  means this machine's zone, which the user confirms (`--yes` answers; a dry run does not ask).
  It takes no scope filter, refuses while orphaned journals exist (`--recover` first), refuses a
  read-only layer, and takes the write lock to apply. A file that changed after the plan is
  refused. `--json` carries the plan: counts, `left_legacy`, `moved`, the files, rows, bytes,
  warnings and problems.
- **The library** is three modules in `captures/`: `utc_assess` (decide), `utc_session`
  (convert one session, and recompute every instant a second way), `utc_store` (plan a
  directory, place sessions, check, write). `clock.day_shape` and `clock.utc_offset_s` give the
  repeated and skipped minutes of a day in a zone. `io.write_capture_text` and
  `io.remove_capture_file` are the write seam.
- **`validate captures`** warns once per profile with the count of legacy timed sessions and
  the command, and names each one that spans a repeated hour in this machine's zone. It prints
  nothing on a converted profile. The warning is not in the footer count of per-file warnings.
- **The legacy note** is `dates.note_legacy_sessions`, called by `filter_by_date_range`. It
  prints once per process, on stderr, when the scope holds legacy sessions. The golden harness
  strips that line, so the goldens do not change when a profile is converted.
- **Tests:** `tests/captures/test_utc_conversion.py` (one session, the repeated hour, the store,
  and the real `2026-10-25.json` sessions 0 and 2 on a copy), `tests/cli/commands/
  test_convert_to_utc.py`, `tests/validation/test_legacy_clock_report.py`,
  `tests/captures/test_legacy_note.py`, and a converted session across the repeated hour in
  `tests/integration/test_utc_analysis_zone.py` (`align`, `correlate` and `hunt` byte-identical
  under two `TZ` values).

Rules beyond the Migration section, for cases it leaves open:

- **A backward step is the clock change only if** the day is the zone's change day, both rows
  lie in the repeated hour, and the step is larger than 300 s. Smaller steps are the jitter of a
  merged recording (session 0 has five, up to 48 s). Exactly one such step decides the passes.
  The rows must then stay in time order within 300 s, or the session stays legacy (a straggler of
  the first pass stored after the step).
- **A session in one pass of the repeated hour with no step** converts only when the converted
  sessions before and after it in its file leave one pass possible. That covers "wholly inside
  one with no timed neighbour" and also a session that starts or ends inside the hour.
- **A span, link event or actuation in the repeated hour of a session with a clock change**
  leaves the session legacy: spans are stored sorted by local time, so their order says nothing.
  No bundled session has one.
- **A time finer than a millisecond, a time that is not a time of day and a time in a skipped
  hour** leave the session legacy. None exists in the bundled corpus.
- **An untimed session that moves with the session before it takes the new file's date**, because
  `validate captures` requires a session's date to equal its file's name. The Migration section
  says it "keeps its date". No bundled profile has one.
- **Placement:** a moved session goes into the destination file after the last session that
  starts no later than it, so the file stays in recording order.

Choices made while building:

- **Structure ceiling, approved:** `deferred_internal_imports` went from 86 to 87. The mode's
  modules load inside `run` (one `# deferred:` import in `uds.py`), so `parser_build_modules`
  stays 659. Hoisting an existing deferred import as an offset broke `hatch_build.py`'s
  standard-library-only load of `install/build_info.py`, so I reverted it.
- The recorded zone is a plain `str` in the command and a `ZoneInfo` in the library. It appears
  in the report only.

#### Dry-run report (2026-11-30, zone `Europe/Amsterdam`, all `--dry-run`)

Run on the tree of this commit. `Europe/Amsterdam` is the zone the plan names for the Ioniq. It
is an assumption for the other profiles: the corpus has one recorder, but I did not check who
recorded the Kona, Leaf, Ioniq 5 or XPeng files.

| Profile | Sessions converted | Left legacy | Untimed (kept) | Files rewritten / created / removed | Rows before and after | Size |
|---|---|---|---|---|---|---|
| `hyundai-ioniq-ae-ev` | 252 | 0 | 186 | 51 / 0 / 0 | 502,287 and 502,287 | 29.8 MB to 28.4 MB (-4.8%) |
| `hyundai-kona-os-ev` | 8 | 0 | 0 | 1 / 3 / 3 | 5,844 and 5,844 | 0.6 MB to 0.6 MB (-4.8%) |
| `nissan-leaf-ze1-ev` | 3 | 0 | 2 | 1 / 0 / 0 | 114 and 114 | 19,888 to 18,891 bytes (-5.0%) |
| `xpeng-g6-f30-ev` | 3 | 0 | 0 | 1 / 0 / 0 | 12 and 12 | 3,559 to 3,552 bytes (-0.2%) |
| `hyundai-ioniq-5-ne-ev` | 1 | 0 | 0 | 1 / 0 / 0 | 1 and 1 | 378 to 412 bytes (+9.0%) |
| `kia-niro-de-ev` | none | none | none | no capture files | none | none |

- **Ioniq, sessions that move (11):** `2026-10-25.json` session 0 (48,696 rows) to
  `2026-10-24.json`, and `2026-11-08.json` sessions 0 to 9 (2 rows each) to `2026-11-07.json`.
  Session 0 starts at `2026-10-24T22:00:09.017Z`. Its one clock-change step (02:59:53.910 to
  02:00:00.271) becomes a gap of 6.361 s. Session 2 of `2026-10-25.json` (the layout grouped by
  PID, with a step from 12:21:37 back to 10:49:32) converts with no repeated hour involved.
- **Kona:** five sessions move to the previous day (`2022-12-07`, `2022-12-10` and
  `2023-01-12` files), which empties three files and creates three. Sessions that start between
  00:00 and 02:00 local move, so the zone matters: confirm it before a real run.
- **Warnings:** the Ioniq has 5,246 rows stored to the second, which keep whole seconds. The
  Ioniq 5 profile has 1. No other warning, and every check passed in every run. The corpus has
  grown since the plan's numbers: 438 sessions (252 timed, 186 untimed) and 502,287 rows, against
  436, 250 and 498,822 on 2026-11-29. The 5% estimate holds: -4.8%.
- **Checks, on a throwaway copy of the Ioniq profile after a real conversion** (never on
  `profiles/`): `validate captures` reports all 54 files valid and no legacy warning;
  `captures uds --summary` prints the same text as before (438 sessions); `decode BMS 2101 --param
  OPERATING_TIME` has 90 down-steps in time order before and none after; `investigate uds BMS
  2101 --counters` lists 4 accumulator lines instead of 3; `--counters --date 2026-10-25` reports
  5 sessions under `TZ=UTC` and `TZ=America/New_York`; `investigate --counters`, `correlate`,
  `hunt` and `align` with `--since`/`--until` in UTC print byte-identical `--json` under those two
  settings.
- **Not verified by the dry runs:** a layered profile's overlay; a crash between two file writes
  (it would leave a legacy and a converted copy of one moved session, and a second run would
  convert the legacy copy again); the Kona, Leaf, Ioniq 5 and XPeng zones.

#### The run on the bundled profiles (2026-11-30, zone `Europe/Amsterdam`)

The person who owns the corpus approved the run and confirmed the zone, that no other clone
holds unmerged captures, and that no recording or journal was waiting. `captures uds --recover`
found no orphaned journal in any of the six profiles. The tree had no uncommitted capture file.
Each profile was converted with `--profile NAME` and `--yes`, and committed alone. The zone is
the recorder's for the Ioniq. For the Kona, Leaf, Ioniq 5 and XPeng it is the person's
confirmation, not something I checked.

| Profile | Commit | Converted | Untimed | Sessions moved | Rows before and after | Bytes before and after |
|---|---|---|---|---|---|---|
| `hyundai-ioniq-ae-ev` | `d0199afd` | 252 | 186 | 11 | 502,287 and 502,287 | 29,807,689 to 28,374,329 (-4.8%) |
| `hyundai-kona-os-ev` | `69accecc` | 8 | 0 | 5 | 5,844 and 5,844 | 595,075 to 566,381 (-4.8%) |
| `nissan-leaf-ze1-ev` | `c414165a` | 3 | 2 | 0 | 114 and 114 | 19,888 to 18,891 (-5.0%) |
| `xpeng-g6-f30-ev` | `65f1c95a` | 3 | 0 | 0 | 12 and 12 | 3,559 to 3,552 (-0.2%) |
| `hyundai-ioniq-5-ne-ev` | `f6b97898` | 1 | 0 | 0 | 1 and 1 | 378 to 412 (+9.0%) |
| `kia-niro-de-ev` | none | none | none | none | no capture files | none |

Every run matches its dry run. The Ioniq store is 54 files, 438 sessions and 502,287 rows before
and after, and `du` reports 29,212 KB before and 27,828 KB after. The 5% estimate holds. The
Ioniq 5 profile grows because its one row is tiny and gains a `start`.

Checks of the Verification section on the converted Ioniq profile. The reference output is the
tree before the run, with `--until 2026-11-29`:

- **`OPERATING_TIME` has no down-step.** In timestamp order, the 18,141 timed rows had 90
  down-steps before and have none after.
- **All five accumulators are listed** by `investigate BMS 2101 --counters`:
  `OPERATING_TIME`, `CUMULATIVE_CURRENT_CHARGED`, `CUMULATIVE_CURRENT_DISCHARGED`,
  `CUMULATIVE_ENERGY_CHARGED` and `CUMULATIVE_ENERGY_DISCHARGED`. Before, it listed three, and
  showed `OPERATING_TIME` as a flat cycle counter (324 to 357). The gate did not change.
- **`--counters --date 2026-10-25` reports 5 sessions** under `TZ=UTC` and under
  `TZ=America/New_York`. The capture count differs (520 and 964), because `--date` now reads a
  day in the display zone. Before the run both settings read 1,185 captures.
- **`--json` is byte-identical under the two `TZ` values** for `hunt` and `correlate` over the
  whole store with `--until 2026-11-29`, and for `align` over `2026-10-24T00:00Z` to
  `2026-10-26T00:00Z`. A test pins it on the bundled store:
  `test_the_bundled_repeated_hour_reads_the_same_in_every_zone` in
  `tests/integration/test_utc_analysis_zone.py` (`align`, `correlate`, `hunt`, window
  `2026-10-24T22:00Z` to `2026-10-25T04:00Z`). The converted-session test beside it stays.
- **`validate captures`** reports "All 54 files valid" and 47 per-file warnings, the same 47 as
  before. The two legacy-clock warnings (252 timed sessions, and the session that spans the
  repeated hour) are gone. One warning names `sessions[1]` where it named `sessions[2]`, because a
  session left the file.
- **`captures uds --summary --until 2026-11-29`** shows 53 files, 436 sessions and 498,822
  entries, as before. The by-ECU counts are identical. The by-date counts of four days move,
  because the sessions moved files: `2026-10-24` 4,202 to 52,898, `2026-10-25` 50,736 to 2,040,
  `2026-11-07` 43,552 to 43,572 and `2026-11-08` 99 to 79. The unscoped summary is 54 files, 438
  sessions and 502,287 entries.
- **Reports that changed, and why.** `investigate BMS` and `decode BMS 2101` are byte-identical.
  `investigate BMS 2101`, `investigate BMS 2101 --bits` and `correlate` changed in the last digits
  of `r`, `slope` and `n` for the pairs that read the repeated hour. With `--until 2026-10-23`,
  and with `--since 2026-10-26 --until 2026-11-29`, the `--json` of `correlate` and of
  `investigate BMS 2101` is byte-identical between the legacy store (commit `ee9d0612`) and the
  converted store. So the change comes only from 2026-10-24 and 2026-10-25. In the 40-pair
  `correlate` report, 23 pairs were replaced and 14 of the other 17 changed in `n` or in the last
  digits of `r`. All of them sit at `|r|` of 1.0, so the report is a tie list.
- **Time cost.** The ten reference commands took 134.7 s before and 129.2 s after.

Found, not fixed: `investigate --counters --json` reports `span_days` 227.06 under `TZ=UTC` and
227.02 under `TZ=America/New_York`, and the text view's span has the same cause. Both subtract
two display-zone wall-clock datetimes (`cli/commands/investigate/counters.py`), so a span over a
clock change differs by an hour. It is a leftover of the wall-clock readings that "Choices made
while building" (stage 1) says stage 3 removes. They are still in the code. The fix is to
subtract epochs.

Tests, full suite after the run: 13,455 passed, 3 failed, 12 skipped. Two tests read the corpus
as legacy and were changed: `test_explorer_series.py` finds a timed capture by `time` or `t_ms`,
and `TestBundledCorpus` in `test_utc_conversion.py` now checks the converted corpus (the start
`2026-10-24T22:00:09.017Z`, 48,696 rows, offsets from 0, and the 6.361 s gap at 00:59:54Z) in
place of converting a copy. The 3 failures are
`test_the_28kwh_ioniq_build_is_the_committed_one[4]` and `[6]`, and
`test_without_a_query_it_is_the_committed_build`. They compare the generated AutoPID build with
`profiles/hyundai-ioniq-ae-ev/out/28kwh/`, which does not include the HVAC door signals added by
the commits after `473f74e4`. They do not read captures, and no file under `ecus/` or `out/`
changed in this run. The builds need a regeneration (not done here).

Not verified: a layered profile's overlay (no bundled overlay exists), and the Kona, Leaf, Ioniq 5
and XPeng zones. Decision 4 (fail fast on an unconverted profile) is now open to decide.

### Stage 4: edges (commit `35bbd70b`)

External reference files:

- `analysis/align.py::_parse_reference_timestamp` returns an epoch and a zoned timestamp as the
  instant they name. A timestamp with no zone is read in the display zone
  (`render.clock.wall_epoch`), not in the machine's zone. This covers `--against-file`,
  `--control-file` and `--independent-of-file`, which share `load_reference_file`.
- The help text of the three flags says so (and of `hunt` and `correlate` `--control-file`).
  The "same absolute clock as the captures" caveat is gone. A zero-based log still joins to
  nothing, and the warning for it now reads the UTC year, not the local one.
- The docs say the same: `06-analyze.md`, `captures-and-states.md`, `broadcast-frames.md`, the
  case study. `docs/reference/cli/` is regenerated.

Frame logs:

- `analysis/frame_series.py` already kept UTC. Stage 1 routed every frame epoch through
  `microsecond_epoch`, which is a UTC instant, so no code changed there. The plan text in
  section 8 described the state before stage 1.
- `captures/can_logs.py::_epoch_to_date` used `date.fromtimestamp`, the local date. It now gives
  the UTC date, as a UTC session's `date` is. An index entry of `import can` can change its
  `date` by a day for a log near midnight. Existing index entries are not rewritten.

Tests: `TestFrameLogClock` in `tests/analysis/test_frame_series.py` builds a candump log with
epoch timestamps (the bundled profile has no frame log) and runs it under
`TZ=Europe/Amsterdam`, `UTC` and `America/New_York`. It checks the series keep the epoch, and
that a zoned reference joins all 40 frames across the repeated hour of 2026-10-25. A naive
reference joins in a display zone (`Asia/Tokyo`) that is not the machine's.
`test_naive_timestamps_read_in_the_display_zone` is the unit test of the parser.
`test_absolute_epoch_gives_the_utc_date` checks the index date in four zones. The date test
fails on the old code in Amsterdam and Tokyo.

I kept `load_reference_file` in `align.py`. A split into its own module would be the better
shape (`align.py` is 931 lines, at its ceiling), but one more module in the parser build raises
`test_parser_build_does_not_load_more_modules` past its baseline, and that needs the user's
approval. Open: split it, or defer the three imports.

Full suite: 13,512 passed, 4 failed, 12 skipped. `make structure` passes. The 4 failures are
not from this stage: the three AutoPID build tests listed under stage 3, and
`TestBundledCorpus::test_the_bundled_profile_is_converted_and_resolves_its_repeated_hour`.
The last one expects 48,696 rows in the 2026-10-24 night session and finds 47,992, because
`16bb4d0d` trimmed the idle tails of that recording. Its row count needs to follow the new
size.

Not verified: a reference file from a real meter or GPS logger; a naive timestamp inside the
repeated hour (it reads as the first pass, as `wall_epoch` does); `correlate can` and `hunt can`
with a real absolute-epoch log, as the fixtures are generated in the test; the stage 4 change
on a machine whose zone differs from the display zone, other than by the tests above.

## Problem (measured 2026-11-30)

A capture stores a `date` on its session and a `time` of day on each row. Both are the local
wall-clock time of the recording machine, with no zone. `captures/dates.py::entry_datetime`
combines them into a datetime with no zone. The analysis code then calls `.timestamp()` on it
(`analysis/align.py::prepare_series` and three other modules), and Python reads such a datetime
in the time zone of the machine that runs the analysis.

| # | What | Evidence |
|---|---|---|
| T1 | The hour that daylight saving time repeats is stored twice with the same times. | Session 0 of `2026-10-25.json`: 48,696 rows from 00:00:09 to 09:11:47, with one backward step in stored order, from 02:59:54 to 02:00:00. 9,640 rows carry a time in hour 02, from two different hours. |
| T2 | Every join in that hour pairs samples that are one hour apart, and monotonic signals step back. | BMS 2101 has 228 rows in that hour. `OPERATING_TIME` has 90 down-steps of 0.985 to 0.999 h, all there. `investigate BMS 2101 --counters` misses three verified accumulators for this reason. |
| T3 | The same capture file gives different results on machines in different zones. | `canair investigate BMS 2101 --counters --date 2026-10-25` reports 6 sessions on a machine in the recorder's zone, and 5 sessions with `TZ=UTC` or `TZ=America/New_York`. In the recorder's zone, Python maps 02:59 → 03:00 on that date to a step of 3660 s, which is longer than the 300 s session gap. |
| T4 | A profile that someone else recorded is read with the reader's daylight saving rules. | Follows from T3. On the reader's own transition dates, a foreign recording gains a false one-hour gap, or two of its hours collapse into one. Not measured: the corpus has one recorder. |
| T5 | An external reference log cannot be aligned without knowing the zone of each session. | `analysis/align.py` turns an epoch or a zoned timestamp from `--against-file` into local time with no zone, so the reference inherits T1 and T3. The help text asks for "the same absolute clock as the captures", which the captures do not have. |
| T6 | A time of day cannot pass midnight, so a recording is cut there. | The journal carries a date per record and yields one session per day. The overnight charge of 2026-10-24 is two sessions: 4,202 rows up to 23:59:56 and 48,696 rows from 00:00:09. `states/spans.py`, `captures/inferred_gaps.py` and the schema each declare a session across midnight out of scope, and `interop/explorer/series.py` carries its own rollover rule. |
| T7 | The store already disagrees with itself. | `core/eventlog.py` and `transport/ecu_log.py` write UTC with a `Z`. Captures, the journal, link events, actuations, the DTC log and memory dumps write local time with no zone. `contribute/logs.py` converts between the two with the machine's zone. |

Size of the change, counted in the tree:

- `entry_datetime` has 23 call sites in 13 files.
- A `time` or `at` field is read at 61 places in 34 files. This is an upper bound, because some
  are not capture times. Eleven of the files are in `captures/` and ten in `cli/`.
- `parse_time_key` (seconds since midnight) has 23 call sites in 8 files.
- `captures/`, `live/`, `analysis/`, `interop/`, `cli/`, `dtc/` and `memory/` hold 44 calls of
  `datetime.now()`, `date.today()` or `datetime.fromtimestamp(x)` with no zone.
- `cli/`, `tui/` and `render/` hold 14 `strftime` calls that print a capture time.

## Decision: a UTC start and offsets

| Option | What it stores | Why not |
|---|---|---|
| **UTC start plus offsets (chosen)** | A `start` instant on the session and milliseconds since `start` on each row | – |
| UTC time of day | `date` and `time` as today, in UTC | The string shape stays, so fewer readers change. But T6 stays, with the cut moved to UTC midnight, and it rewrites every capture file just the same. Two format changes cost more than one. |
| Zone offset per session | Local time as today, plus `utc_offset`. A new session starts when the offset changes. | It is the smallest change. But local time plus an offset is the time zone, which is coarse location data. `.claude/skills/contributing-code/safety-pii-keys.md` keeps location data out of the tree and says to reason about the class, not a list. |
| Shift per session | Local time, plus the session's shift against an undisclosed base clock | It reveals only that a clock change happened. It gives a consistent timeline but no absolute time, so T5 stays. |
| No format change | Read the stored local time as if it were UTC | It removes T3 and T4. It keeps T1 and T2, and it adds a false one-hour gap at every spring transition, also for the recorder. |

What the chosen format costs:

- Every capture file with a timed session is rewritten once (the bundled Ioniq store is 29.7 MB).
- Every reader of a time-of-day string changes, not only the readers of an absolute time.
- A capture file is named after the UTC date of the session start. A session near local midnight
  sits in the file of the neighbouring day.
- Displays and scope flags convert at the edge, so a person in another zone sees other times than
  the recorder wrote in free-text notes.

What it does for storage is small. The `time` fields of the 190,313 stored rows take 4.2 MB, or
14% of the store. An integer offset under the key `t_ms` saves about 8 bytes per row, which is
about 1.5 MB or 5%. This is an estimate from field lengths, before git compression. The folding
already stores about 308,000 repeated rows as millisecond gaps.

## Design

### 1. The fields

| Where | Field | Meaning |
|---|---|---|
| session | `start` | The origin of the session clock: an ISO 8601 UTC instant with milliseconds and a `Z` |
| session | `date` | Stays. For a session with a `start` it is the UTC date of `start`, and it names the file |
| capture | `t_ms` | Milliseconds since `start`, an integer of 0 or more. Absent on an untimed capture |
| `state_spans.spans[]` | `at_ms` | Milliseconds since `start` |
| `link_events[]` | `at_ms`, `until_ms` | Milliseconds since `start` |
| `actuations[]` | `at_ms` | Milliseconds since `start` |

- A session with a `start` is on the new clock. A session with none is either a legacy session
  (it has `time` strings) or an untimed session (it has neither). No separate marker is needed.
- A session never mixes the two forms. The schema and `canair validate captures` enforce that.
- `start` is at or before the earliest row. The recorder uses the moment the recording opened.
- The fields go into `schema/captures_schema.json` first. The schema sets
  `additionalProperties: false`, so an older canair rejects a new session in `validate` instead
  of misreading it.
- The offset comes from the wall-clock epoch that `acquired_at` already holds. See Limits for why
  it does not come from a monotonic clock.

### 2. One session clock in `captures/`

One object answers two questions for any session, legacy or new:

- **Relative:** how many milliseconds into the session is this row, span or event? For a new
  session that is the stored offset. For a legacy session it is the milliseconds since midnight.
- **Absolute:** which UTC instant is that? For a new session it is `start` plus the offset. For a
  legacy session it is the session date plus the time of day, read in the machine's zone, which
  is what happens implicitly today.

Everything that works inside one session uses the relative answer: resolving a capture through
`state_spans`, link-event gaps, actuations, the folding order, state inference and the explorer
export. `parse_time_key` and the rollover rule in `interop/explorer/series.py` go away.

Everything that joins or scopes across sessions uses the absolute answer. `entry_datetime`
returns a datetime that carries UTC, which has two effects:

- `.timestamp()` no longer depends on the machine.
- Any code that still mixes a zoned and an unzoned datetime raises, so a missed site fails loudly.

`store.flatten_session` puts the instant on each entry. It now builds a session's own values once
and shares them across the rows (`tests/contracts/test_shared_row_values.py`), so the session
`start` is shared and the instant is per row. The state ladder lives in
`states/spans.py::state_resolver`, and resolving a capture through `state_spans` by offset goes
through it. Code outside `captures/` and `states/`
stops reading `time` and `at` strings. A contract test in `tests/contracts/` counts such reads,
and the zone-less clock calls in the packages listed above, and ratchets both to zero in the
style of the existing baselines.

### 3. One writer seam

One function in `captures/` turns an acquisition epoch into an offset for the open session, and
opens a session with its `start`. Every producer of a capture, a journal record, a link event or
an actuation calls it. Find the sites when you implement this: the counts above are a size, not
a list.

### 4. No day split

- The journal yields one session per recording. Its records carry `t_ms`, its `meta` record
  carries `start`, and its version goes from 1 to 2. A version 1 journal is recovered as a legacy
  session.
- The folding (`captures/folding.py`) keeps its gap lists. The rule that a gap must land inside
  the day and at the precision of the run's first time goes away, because an offset has neither
  limit.
- The "session across midnight is out of scope" notes in T6 are removed with the code they
  describe.

### 5. Display

One helper in `render/` turns a UTC instant into the display zone, and every view that prints a
capture time uses it. The display zone is the system zone by default. A new config key
`display.timezone` accepts `utc` or a zone name.

- A viewer in the recorder's zone sees the times the recorder saw, also for old dates, because
  the zone database applies the rule that held on that date.
- Inside a repeated hour, the view prints the UTC offset beside the time, so the two passes can
  be told apart.
- A view over more than one day prints the date at each change of day. This covers
  `investigate --events` and `align` (item 28 of the findings plan), and now also a single
  session that runs past midnight.

### 6. Scope flags and typed times

`--since`, `--until`, `--date` and `--today` are read in the display zone and converted to UTC
bounds in `captures/dates.py::resolve_scope_bounds`. A value with a `Z` suffix is read as UTC.
A row is in scope by its own instant, so a session that runs past midnight contributes its rows
to both days. `canair import uds --time` and `--date` follow the same rule and produce a `start`.

### 7. Machine-readable output

`--json` and CSV output carry UTC and say so. Each row has one ISO 8601 timestamp with a `Z`, in
place of the separate `date` and `time` keys. `align --csv` and `decode --dump-bytes` emit the
same form, which a meter or GPS log can be joined to directly. A consumer that still reads the
old keys gets an error, not UTC read as local time. This changes the output of several commands
and belongs in the release notes.

- Before stage 2 changes any output, list the commands whose `--json` or CSV carries `date` or
  `time` keys. Use one key name for all of them, and record the name and the list here.

**The key is `timestamp`** (recorded 2026-11-30, before the output change). Its value is ISO
8601 UTC with milliseconds and a `Z`, for example `2026-10-25T01:59:54.123Z`. It replaces the
`date` and `time` keys of a row, and a CSV's `time` column. Two derived names follow the same
rule:

- `until_timestamp` is the end of an interval (a link event, an inferred gap).
- `first_timestamp` and `last_timestamp` are the first and last capture of a session, and
  `timestamps` is a list of instants.

A session's own `date` stays where an output names a session or a file and carries no time of
day (`--sessions`, `coverage`, `search` first and last, `--summary` `by_date`, `captures can`,
`import can`, `import uds --from-log`). For a UTC session it is the UTC date of `start`.

The commands and modes whose output carries a capture time today, and the keys that change:

| Command or mode | Keys today |
|---|---|
| `captures uds QUERY --json`, `--latest --json` | `date`, `time` |
| `captures uds --delete --json` | `date`, `time` |
| `captures uds --sessions --json` | `time_start`, `time_end`, `inferred_gaps[].at`/`until`, `link_events[].at`/`until`, `actuations[].at` |
| `captures uds --set-state`, `--set-notes`, `--set-transport`, `--set-variant`, `--backfill-states`, `--backfill-state-spans` with `--json` | `times[]` |
| `captures uds --step --json` | frame `time`, `blocks[].date`/`time`, `gaps_before[].at`/`until`, `actuations_before[].at` |
| `captures split-batched --json` | `time` |
| `align --json` | `date`, `time` |
| `align --csv` | column `time` |
| `decode --json` (and `signal --json`) | `date`, `time` |
| `decode --dump-bytes --json` | `rows[].date`, `rows[].time` |
| `decode --dump-bytes` CSV | column `time` |
| `investigate --events --json` (also with `--field`) | `events[].time`, `actuations[].time`/`at` |
| `contribute --json` | `replaced_sessions[].date`, `time` |
| `import uds --json` | `session.captures[].time` |
| `ecu show ECU pids --json` | `pids[].date`, `time` |
| `discover --functional --json` (live) | `rounds[].time` |
| `dtc --json` (live) | `dtcs[].snapshots[].time` |

`investigate --counters --json` keeps `start_t` (epoch seconds, already zone-free). The other
stores (the DTC log, memory dumps, `logs`, `lock`) are decision 5 and do not change here.

### 8. External references and frame logs

- `--against-file`, `--control-file` and `--independent-of-file`: an epoch or a zoned timestamp
  is used as it is. A timestamp with no zone is read in the display zone, and the help text says
  so. The "same absolute clock" caveat goes away for the first two kinds.
- Frame logs carry epochs. `analysis/frame_series.py` and `captures/can_logs.py` turn them into
  local time with no zone today. They keep UTC instead. This path was not exercised in the
  findings pass (the profile has no frame log), so test it with a fixture.

### 9. Session identity

`captures/merge.py::session_anchor` names a recording by its `date`, label, version and the
`time` of its first capture. For a new session it uses `start` and the first capture's `t_ms`.
The migration changes both, so a legacy copy and a migrated copy of one session do not pair. See
the rules under Migration.

### 10. Legacy sessions

Until a profile is migrated, its legacy sessions are read through the session clock of section 2
and behave as they do today.

- `canair validate captures` warns once per profile with the count of legacy timed sessions and
  the command that converts them. It names each legacy session that spans a repeated hour in the
  machine's zone.
- An analysis command prints one note when its scope holds legacy sessions: joins for those use
  this machine's zone.

`captures/io.py::ensure_migrated` already makes a profile with YAML captures fail fast and name
the command to run. Whether legacy time strings get the same treatment later is a decision (see
the end).

## Migration

A mutating mode of `canair captures uds` converts the legacy sessions of one profile. Its name
should match the existing modes (`--backfill-state-spans`, `--set-transport`). It takes the zone
the recordings were made in as an argument (default: the system zone, with a confirmation that
`--yes` answers) and it never stores that zone. It supports `--dry-run`. It reads and writes
through `captures/io.py`.

For each legacy session that has timed captures:

1. Compute the UTC instant of every row, span, link event and actuation with the zone's rule for
   the session date.
2. Resolve a repeated hour from stored order. Rows before the backward step are the first pass,
   and rows after it are the second. Session 0 of `2026-10-25.json` has exactly one such step.
3. Treat a backward step as the clock change only when it falls on the zone's transition date and
   lands in the repeated hour. Session 2 of the same file steps from 12:21:37 back to 10:49:32,
   which is a layout grouped by PID and not a clock change.
4. Leave a session legacy, and report it, when order cannot decide: a session stored grouped by
   PID that overlaps a repeated hour, or a session wholly inside one with no timed neighbour in
   its file.
5. Set `start` to the earliest instant, write the offsets, and set `date` to the UTC date of
   `start`. Move the session to the file of that date.

Notes on the conversion:

- No session is split. A session that crosses UTC midnight stays whole in the file of its start.
- An untimed session (a scan, an identity read, an import with no time) has no clock to convert.
  It keeps its `date`. If the timed session before it moves to another file, it moves with it,
  because `captures/dates.py::session_anchors` places an untimed session after its file
  neighbours.
- 4,123 of the 190,313 stored rows have a time to the second, not the millisecond. They convert
  to whole seconds, and the format no longer records that they were coarse. The folding uses that
  precision only to rebuild the string.

Sizing for the bundled Ioniq profile, in the zone it was recorded in: 436 sessions, of which 250
are timed and 186 untimed. Eleven timed sessions move to the previous day's file.

The mode checks its own work before it writes: the row count per session is unchanged, each
row's UTC instant equals the value computed from the legacy fields, and the folded file expands
to the same rows.

Rules for running it:

- Recover orphaned journals first (`canair captures uds --recover`).
- Run it when no other clone holds captures that are not merged yet. A legacy copy and a migrated
  copy of one session would both be kept (section 9).
- In a layered profile, convert the user's overlay with the same zone as the base, for the same
  reason.
- Commit the result as one commit per profile. The diff touches every file with a timed session.

## Limits

- **A clock correction during a recording.** The offset is the difference of two wall-clock
  epochs. If the system clock is corrected while a recording runs, the rows after the correction
  shift by that amount. A monotonic clock would avoid this, but `time.monotonic()` on this
  platform is `mach_absolute_time()`, which by Apple's documentation stops while the system
  sleeps. A laptop that sleeps during a recording would then lose the sleep time, which is a
  larger and more likely error. The sleep behaviour was not tested here.
- **Recordings made before the migration stay cut at local midnight.** See Non-goals.

## Compatibility

- A new canair reads legacy and new sessions.
- An old canair fails `validate` on a new session (section 1). Outside `validate` it would find
  no `time` on the rows and treat them as untimed. This was not tried. **Decided (2026-11-30):**
  stage 2 is a breaking change. Its commit is `feat!`, and `RELEASING.md` counts an incompatible
  capture-schema change as a major version.
- `canair contribute` needs no new scrubbing: a new session holds no zone.

## Stages

Each stage leaves the tree working and is one reviewable change.

1. **Seams, no format change.** The session clock of section 2 over legacy sessions, the instant
   on each entry, the display helper, the writer seam (still writing legacy fields), and the
   contract ratchets. Every command prints what it printed before on the bundled corpus. This
   stage also holds item 9 of the speed plan: the instant is derived once per capture, and
   `LoadedPid` keeps one list of epoch seconds per PID that every series of the PID refers to.
   Do not add a second cache of the instant.
2. **The new format for new recordings.** The schema, the writer seam switched over, journal
   version 2, no day split, the folding on offsets, scope flags, display conversion, `--json` and
   CSV, `display.timezone`, session identity, and docs.
3. **Migration.** The mutating mode, the `validate` rules, and the legacy note in analysis. Then
   migrate the bundled profiles.
4. **Edges.** External reference parsing and the frame-log time base.

## Order against the analysis speed plan

`plans/2026-11-30-analysis-speed-and-memory.md` edits the same functions as this plan:
`captures/store.py::flatten_session`, `captures/dates.py::entry_datetime` and
`analysis/align.py`. Its groups 1 to 4 are built. The sequence from here:

1. **Speed group 4** (items 10 and 11, and `slots=True` on `TimePoint`). **Done**, `db315787`.
2. **Stage 1 of this plan, with speed item 9 inside it.** **Done**, see "Built".
3. **Stages 2 and 3.** Both are **done**, and the bundled profiles are converted, see "Built".
4. **Speed item 7**, which skips capture files by date. **Done**, `4b8728d0`. The rule: a file
   is named after the UTC date of its sessions' start, a session can run past it (one does, by
   8.2 hours), so the name bounds a file from below only.
5. **Speed item 13** (`math.sumprod`), as its own commit. **Done**, `f5fbb9b1`.
6. **Stage 4**, at any point after stage 3. **Done**, `35bbd70b`.

Rules that keep the two plans from disturbing each other:

- **Speed item 13 lands after stage 3.** It is decided, and it changes the last digits of `r`.
  The stage 1 gate needs identical output, and the stage 3 checks compare reports under two `TZ`
  settings. Do not build it earlier.
- **Record the reference output once, before stage 1.** The speed plan lists it: the four
  `--json` reports of `investigate` and `correlate`, and the text of `captures uds --summary` and
  `decode BMS 2101`, each with `--until 2026-11-29`. Stage 1 compares against it.
- **Measure the cost of stage 1.** It adds an instant to every row. Run `decode BMS 2101` and
  `captures uds --summary` with `/usr/bin/time -l` before and after. After speed groups 1 to 3
  they take 3.0 s and 386 MB, and 3.6 s and 725 MB. A stage 1 that adds more than a few percent
  is a regression.

## Non-goals

- No stored time zone or zone offset, in any form.
- No rejoining of recordings that were cut at local midnight before the migration. The pieces
  are separate sessions with their own metadata.
- The DTC log (`dtc/log.py`), memory dumps (`live/memory/`) and DTC snapshots also write local
  time with no zone. They are separate stores with full ISO timestamps, so adding a `Z` there is
  a small follow-up, not part of this change.
- No change to join tolerance, fill, or any coefficient.

## Verification

- Stage 1: the outputs of `hunt`, `correlate`, `investigate`, `align` and `captures uds
  --sessions` on the bundled profile are identical before and after.
- Stage 2:
  - A recording made on the loopback emulator (`docs/development/offline-testing.md`) carries a
    `start` and `t_ms` values, and `captures uds --sessions` shows its local start time.
  - A test with a fake clock records across midnight and across each kind of transition (a
    repeated hour and a skipped hour). Each gives one session with strictly increasing offsets.
- Stage 3, on the migrated Ioniq profile:
  - `canair decode BMS 2101 --param OPERATING_TIME --json` has no down-step.
  - `canair investigate BMS 2101 --counters` lists all five accumulators with the gate unchanged.
  - `canair investigate BMS 2101 --counters --date 2026-10-25` reports the same session count
    with `TZ=UTC` and with `TZ=America/New_York`.
  - `--json` from `hunt`, `correlate` and `align` is byte-identical under those two settings. Add
    this as a test that runs one analysis under two `TZ` values.
  - `canair validate captures` reports no legacy timed session and no new warning.
  - `canair captures uds --summary` shows the same counts as before the migration. On the
    2026-11-29 corpus that is 436 sessions and 498,822 entries. A later recording changes the
    entry count, so record it first.
  - Report the size of the store before and after, against the 5% estimate.
- `docs/concepts/captures-and-states.md`, the `captures/` charter, `config.example.yaml` and the
  generated `docs/reference/cli/` describe the clock.

## Decisions to confirm before building

1. ~~**Field names.**~~ Decided 2026-11-30: `t_ms`, `at_ms` and `until_ms`. The unit is in the
   name, and the folding already uses `repeat_ms`. A one-letter row key would save about 2% of
   the store.
2. ~~**Breaking-change marker** for stage 2.~~ Decided 2026-11-30: `feat!`, a major version
   (Compatibility).
3. ~~**`--json` keys** (section 7).~~ Decided 2026-11-30: one ISO 8601 timestamp with a `Z` per
   row, in place of `date` and `time`. The alternative, UTC values under the old keys, would
   fail silently in a consumer.

4. **Legacy reading** (section 10): keep it, or make an unmigrated profile fail fast after the
   bundled profiles are converted, as `ensure_migrated` does for YAML. Failing fast removes the
   second code path.
5. **The other stores** (Non-goals): follow-up, or stage 4 of this plan. **Still open.** Stage 4
   did not touch the DTC log, memory dumps, `logs` or `lock`.

Decisions 4 and 5 do not block stages 1 and 2. Decide 4 after stage 3 and 5 when stage 4 starts.
