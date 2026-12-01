# Columnar series: one clock per PID, one array per signal

Status: **steps 1 and 2 built** (2026-12-01), see "Built". Steps 3 and 4 are open and wait for
a need. Design note for item 12 of `plans/2026-11-30-analysis-speed-and-memory.md` (decision 3
of that plan). The prototype that produced the numbers in "Measured" lived outside the tree and
is not committed.

**Answer.** Step (a) alone, dropping the points once a series is prepared, is not enough. It
cuts the peak of `investigate uds BMS 2101 --bits` from 3.01 GB to 2.21 GB and makes the run
5% slower. Step (b), one `array('d')` per signal over the clock the PID already holds, cuts the
peak to 1.69 GB and the user time by 14%. Both steps print the same bytes as the tree today.
Build (b), in the steps of "Path", and build the part of (a) that (b) needs on the way.

## Built

Steps 1 and 2 are one change. Step 1 on its own made every measured run slower, so there is no
commit that holds it alone.

- **`analysis/columns.py`** holds `pid_clock`, `byte_columns`, `bit_columns`, `param_columns` and
  `signed_column`. Each returns what `prepare_series` of its point-form twin in
  `analysis/cross_signal.py` (or `signal_range.signed_reading`) returns. The point builders stay
  unchanged for the callers of step 3.
- **The clock is sorted, not assumed sorted.** `pid_clock` sorts the timed rows with a stable
  sort, as `prepare_series` does, so a PID whose captures are out of time order gives the same
  series in either form.
- **`PreparedSeries.values`** is a `Sequence[float]`: a list from `prepare_series`, an
  `array('d')` from a column builder. `is_trend_only`, `_sub_stats` and `align_many` take a
  sequence.
- **Moved onto columns:** `investigate uds` (the target bytes and bits, the signed readings, the
  anchors, the word candidates, `_driver_r`), the matrix of `correlate uds` (`_gather_series`
  with `columns=True` when no `--against`, `--against-file` or `--per-session` is given;
  `correlate_matrix` accepts either form) and `correlate uds --find-mirrors`
  (`render.py::_print_cross_mirrors`), which the note did not list for step 2: it only prepares
  and joins, so it moved with the matrix.
- **Unchanged:** the `--against` family, `--per-session`, `--lag-scan`, `--control`,
  `--promote`, `hunt`, `align`, `coverage`, `decode` and domain B, which still read points.

### Choices made while building

- **One change of order, on a PID with unsorted captures only.** `investigate` computed the
  triage of a byte (entropy, lag-1) and the multi-byte words from the points in capture order.
  It now reads the column, in time order. The two orders differ only when a PID's captures are
  out of time order, which no PID in the bundled corpus is. Time order is the order the triage
  means.
- **The parser-build ceiling went from 659 to 660 modules.** `analysis/columns.py` is a new
  module, and `investigate` and `correlate` import it at the top, so building the parser loads
  it. Everything it imports loads already, so the cost is the module itself. Each alternative
  broke another gate or the design: a deferred import raises `deferred_internal_imports`, and
  `analysis/align.py` (931 lines) and `analysis/cross_signal.py` (890) are at their line
  ceilings. **This raise needs the person's approval** (`AGENTS.md`, "Gates"). To undo it, move
  the three imports into the functions with a `# deferred:` reason and raise that ceiling
  instead.
- **No `bytes` column.** As the note says, it would save 47 MB of 3 GB.

### Checks

- `tests/analysis/test_columns.py`: every builder equals `prepare_series` of its point twin,
  field by field and in label order, under no fill, auto fill and a 5 s hold cap, on a sorted
  and a shuffled PID that has held and unheld rows, frames of two lengths, a repeated instant,
  an expression that fails on short frames and a signal name spelled twice. `correlate_matrix`
  and `best_partners` return the same hits from either form. A full column shares the clock's
  lists.
- The same bytes on stdout and stderr as the tree before the change (`3aaed07c`), with `--until
  2026-11-29`, for 15 commands: `investigate uds BMS 2101` (`--json`, `--bits --json`,
  `--independent-of BMS:2101:SOC_BMS --json`), `investigate uds BMS --json`, `investigate uds
  VCU 2101 --bits` (text), `correlate uds` (`--json`, `--bytes --json`, `--bits --json`,
  `--find-mirrors --json`, `--find-mirrors --bits --json`, `--against BMS:2101:SOC_BMS --bytes
  --json`, `--per-session --json`), `correlate uds BMS` (text), `captures uds --summary` and
  `decode BMS 2101`.
- The suite: 13,617 passed. 4 fail as on the tree before: the 3 AutoPID build checks the speed
  plan names, and `test_utc_conversion.py::TestBundledCorpus`, whose expected row count
  (48,696) predates the trim of the 2026-10-24 recording in `16bb4d0d` (47,992).

Measured on the same machine as below, one run each, against the tree before the change. A
second run of each, made while another canair process ran, was 1 to 4 s slower in both columns.

| Command | Before | After |
|---|---|---|
| `investigate uds BMS 2101 --bits --json` | 31.2 s, 2.98 GB | 26.8 s, 1.67 GB |
| `correlate uds --json` | 16.4 s, 1.31 GB | 15.3 s, 0.72 GB |
| `correlate uds --bytes --json` | 29.7 s, 1.92 GB | 26.9 s, 0.79 GB |

What is not verified: hardware weaker than this machine; Python versions other than 3.15.2; the
time and memory of `correlate --find-mirrors --bits` (its output matches, but a timed run of the
old tree did not finish within two hours on a loaded machine, so I stopped it); the other
bundled profiles.

What is next: nothing until a person needs steps 3 or 4. The next memory saving is the loader
(0.67 GB) and the deviation lists of `best_partners` (0.64 GB), which are separate items.

## Measured

The prototype was applied to a copy of `src/` in the OS temporary directory, so the tree stayed
clean. All runs use the bundled Ioniq profile and the corpus as of 2026-11-29 (`--until
2026-11-29`), on an Apple M4 Pro with 48 GB, Python 3.15.2, `/usr/bin/time -l`. Each row ran
twice for `investigate` and `correlate`, and the two runs agreed within 0.3 s and 40 MB. The
`--json` output of each variant is compared with `cmp` against the output of the unchanged tree.

| Command | Variant | User time | Peak memory | Output |
|---|---|---|---|---|
| `investigate uds BMS 2101 --bits --json` | tree today | 31.7 s | 3.01 GB | (reference) |
| | (a) drop points | 33.4 s | 2.21 GB | identical |
| | (a) + (b) columns | 27.1 s | 1.69 GB | identical |
| `correlate uds --json` | tree today | 16.7 s | 1.33 GB | (reference) |
| | (a) | 17.9 s | 0.99 GB | identical |
| | (a) + (b) | 15.5 s | 0.74 GB | identical |
| `correlate uds --bytes --json` | tree today | 30.6 s | 1.94 GB | (reference) |
| | (a) | 36.1 s | 1.29 GB | identical |
| | (a) + (b) | 28.1 s | 0.79 GB | identical |

The third command is outside the brief. It was added because it builds a byte series for every
PID, so the variable-length-frame path of the column builder runs (54 of 159 PIDs have frames of
more than one length).

What the numbers say:

- **The estimate held.** The speed plan estimated about 1.3 GB saved for `investigate`. The run
  saved 1.32 GB, which is 117 bytes for each of the 11.3 million samples. Step (a) saves 71 bytes
  per sample (0.80 GB).
- **Step (a) costs time, and the cause is the garbage collector.** With `gc.disable()` the tree
  today takes 27.4 s and (a) takes 27.7 s for `investigate`, and 26.8 s against 26.6 s for
  `correlate --bytes`. A prepared series is two lists of pointers, and every full collection walks
  every pointer in them. An `array('d')` holds no pointers, so (b) has no such cost: with the
  collector off, (b) takes 27.0 s and with it on 27.1 s. The collector costs the tree today
  about 4.3 s of its 31.7 s.
- **Where the memory sits after (a)+(b).** The peak so far, read at five points inside
  `_run_single`: 671 MB once the target PID is loaded, 856 MB before the anchors load, 994 MB
  after they are built, 1,044 MB before `best_anchors`, 1,681 MB after it. The series are no
  longer the large part. The loader (671 MB), the other PIDs' captures that `aloaded` keeps
  alive for the whole run (about 140 MB between the marks), and the 637 MB that `best_partners`
  adds (deviation lists per signal and per join) are. Those are not item 12. They are the next
  candidates once it lands.

### What the prototype changed

Step (a), 70 changed lines in five files:

- `investigate/uds.py` prepares each anchor series as `build_param_series` returns it and pops
  the points, keeps `bool(anchors)` as a flag, and prepares each target series right after it
  computes the triage and the signed reading from the points.
- `investigate/report.py::_driver_r` takes a `PreparedSeries`.
- `correlate/series.py::_gather_series` prepares each PID's series before it builds the next
  PID's, only when no `--against`, `--against-file` or `--per-session` is given.
- `analysis/corrmatrix.py::correlate_matrix` accepts a dict of `PreparedSeries`.
- `correlate/uds.py` passes the flag that makes `_gather_series` prepare.

Step (b), 186 changed lines in six files (this count includes step (a)), adds three builders to
`analysis/cross_signal.py` that return `PreparedSeries` directly, and moves the same call
sites onto them:

- `build_byte_columns` and `build_bit_columns` read the byte with `itemgetter` over the frames
  that `LoadedPid.timed_frames` already holds and store it as `array('d')`.
- `build_param_columns` evaluates the expression per frame as `extract_series` does and keeps
  the index of each row that decoded.
- A series that covers every row shares `loaded.epochs` as its `ts` and one hold list. A series
  that misses rows (a short frame, an expression that raised) gets its own filtered `ts` and
  hold list. The hold list is rebuilt for a subset, because `prepare_series` leaves `hold_ts` as
  `None` when no sample of that series holds, and a subset can have none while the whole PID has
  some.
- The prototype asserts that `epochs` is sorted. It was sorted for all 159 PIDs in scope. The
  design below does not rely on that.

## The type the functions exchange

`PreparedSeries` already is the join type: every join, `best_partners`, `correlate_matrix` and
`find_series_mirrors` read `ts`, `values` and `hold_ts` and nothing else. The change makes it
the type the builders return, and relaxes two fields:

```python
@dataclass
class PreparedSeries:
    ts: Sequence[float]            # sorted ascending; a list, shared by every series of one PID
    values: Sequence[float]        # a list or an array('d'); one per signal
    hold_ts: Sequence[float] | None = None   # shared the same way
```

- `ts` stays a `list[float]`. `bisect` on a list is faster than on an array, because an array
  builds a float on every index. The list costs 8 bytes a sample once per PID, not per signal.
- `values` is an `array('d')` for a series the builders make. A series made from a list
  (a reference file, a test) stays valid. The joins index it and `math.sumprod` iterates it, so
  both work on either.
- `TimePoint` stays. It is the form of data that does not come from a PID's captures: a
  reference file, a gate, a `--control`, a frame log (domain B), a `decode` local series. Those
  are one series each and small. `prepare_series(list[TimePoint])` stays the way in.
- A `bytes` column (1 byte a sample) would fit byte and bit series, which hold 0 to 255. It
  saves 7 bytes of the 8 for 6.7 million samples, which is 47 MB of 3 GB. It is not worth a
  third value type.

A new `LoadedPid.clock` property holds what the prototype built inline: the sorted `epochs`, the
hold list under a fill policy, and `frames`. If `epochs` is not sorted (the loader sorts by
file date, then instant, so an odd legacy row can break it), the clock holds the permutation and
the builders apply it to each column. `prepare_series` does the same sort today, so a joined
pair does not change. A caller that reads values in capture order before preparing (the triage
in `investigate`) then reads them in time order. That differs from today only for an unsorted
PID, and it is the intended order.

## Every caller

"Reads the points after preparing" is the question the speed plan left open. The answer is that
a few callers do, and each has a columnar equivalent.

### Producers of a series

| File and symbol | What it needs from the type | Change |
|---|---|---|
| `analysis/align.py::extract_series` | Builds a sorted `list[TimePoint]` for one named or expression signal | Stays. It serves single references (below). A column twin, `extract_column`, serves the builders |
| `analysis/cross_signal.py::build_param_series` | Same, one series per defined signal | Gets a columnar twin, then replaces it in step 2 |
| `analysis/cross_signal.py::build_byte_series`, `build_bit_series` | A series per varying byte or bit, plus the distinct count | Same. The distinct test runs on the array |
| `analysis/frame_series.py::build_frame_series`, `build_frame_bit_series` | Builds points per arbitration ID from a frame log (domain B) | Out of scope for steps 1 to 3. A frame log has no PID clock to share. Step 4 |
| `analysis/align.py::load_reference_file`, `analysis/cross_signal.py::load_ref` | One reference series as points | Stays points |
| `cli/commands/decode/calc.py::_local_series`, `load_cross_ref_series` | One local or cross series as points | Stays points |

### Callers of the three builders

| File (line) | Symbol | What it does with the series | Reads points after `prepare_series`? | Step |
|---|---|---|---|---|
| `cli/commands/investigate/uds.py` (165) | `build_byte_series` (target) | Triage per byte (`int(tp.value)`), signed reading, prepare, then `_driver_r` per byte | **Yes**: triage, `signed_reading`, `_driver_r`, the `--bits` loop | 2 |
| same (259) | `build_param_series` (anchors) | Prepare, then `bool(anchors)` and `is_trend_only` on `ps.values` | No, once `bool(anchors)` is a flag | 1 |
| same (282) | `build_bit_series` | Prepare; `_driver_r` per bit | **Yes**: `_driver_r` | 2 |
| same (340) | `build_byte_series(min_distinct=1)` | `[int(tp.value) ...]` for `detect_words` | Reads values only | 2 |
| `cli/commands/investigate/sweep.py` (175) | `build_byte_series` | `len(target)` and the keys; never a value | Needs the key set only | 1 |
| `cli/commands/correlate/series.py` (81 to 85) | all three, `_gather_series` | Returns the series to `correlate/uds.py` | See next table | 1, 2 |
| `cli/commands/correlate/render.py` (186 to 189) | all three | Prepares every series for `find_series_mirrors` | No | 1 |
| `cli/commands/coverage/analysis.py` (352), `coverage/payloads.py` (332) | `build_param_series` | `audit_health`: findings, duplicates, signed reading, anchors | **Yes**: see below | 3 |
| `tests/analysis/test_cross_signal.py` (435, 447, 458) | byte and bit builders | Assert on the series | Yes | 2 |

### Readers of the points after the builders return

| File and symbol | What it reads | Step |
|---|---|---|
| `cli/commands/correlate/uds.py` (163, 287, 296, 308, 339) | With `--against`, `--per-session`, `--lag-scan` or `--control`, each `series[name]` goes to `detrend_by_session`, `lag_scan`, `join_nearest_triple`, `prepare_series` and `_row_timing`. The matrix path (`correlate_matrix`) reads none | 3 |
| `cli/commands/correlate/promote.py` (61) | `join_nearest(ref_series, series[sig])` for one hit | 3 |
| `analysis/cross_signal.py::lag_scan` (403 to 443) | Builds shifted `TimePoint`s of the candidate for each lag | 3 |
| `analysis/align.py::detrend_by_session` (146) | Sorts points, splits on gaps, subtracts a segment mean | 3 |
| `analysis/align.py::join_nearest`, `join_nearest_presorted`, `join_nearest_triple`, `align_many` | Prepare their arguments | 3, as thin wrappers that accept either type |
| `analysis/signal_range.py` (140 to 219) | `session_level_finding`, `duplicate_groups`, `signed_reading`, `reads_narrower_signed` read `tp.ts` and `tp.value`, slice by index, and hash `(ts, value)` tuples | 3, over `(ts, values)` |
| `cli/commands/coverage/analysis.py` (368 to 432), `coverage/__init__.py` (347 to 359) | Findings, `_values`, candidates kept across PIDs, then `prepare_series` | 3 |
| `analysis/cross_signal.py::hunt_byte` (479 to 640) | Builds one `TimePoint` list per byte window and joins it with `join_nearest`, which re-prepares the reference each time | Not changed. One candidate is alive at a time |
| `cli/commands/hunt/uds.py` (285) | `TimePoint(dt, 0.0, hold)` per frame to measure a join | Could use `LoadedPid.clock` directly. Optional |
| `cli/commands/correlate/render.py` (74) | `TimePoint(at, 0.0)` per capture for the overlap table | Could use `lp.epochs`. Optional |

### Callers that need nothing

`analysis/corrmatrix.py` (`correlate_matrix` prepares its input; it keeps working when a series
is prepared already), `cli/commands/investigate/can.py`, `correlate/can.py` and `align.py`
(a reference and a few series, or a frame log), `decode/analysis.py` (a type annotation),
`investigate/report.py` (`_driver_r`, one signature change), `analysis/mirrors.py`
(`find_series_mirrors` already takes `PreparedSeries`).

## Path

Each step prints the same bytes as the step before, and each ends with the six reports of the
speed plan's "Verification" compared with `cmp`, plus `correlate uds --bytes --json`. The savings
are measured from the tree today.

| Step | Change | Output | Saves (`investigate --bits` / `correlate` / `correlate --bytes`) |
|---|---|---|---|
| 1 | Prepare as built, and drop the points: `investigate/uds.py` anchors and targets, `correlate_matrix` accepting prepared input, `_gather_series` preparing per PID when no reference flag is given, `sweep.py` reading keys only | identical | 0.80 GB / 0.34 GB / 0.65 GB. Time +5% to +18% |
| 2 | `LoadedPid.clock`, the `*_columns` builders and `PreparedSeries` with sequence fields. Move `investigate/uds.py` and `_gather_series` (matrix path) onto them. `build_*_series` stay for the `--against` family | identical | a further 0.52 GB / 0.25 GB / 0.50 GB. Time −14% / −7% / −8% against the tree today |
| 3 | `detrend_by_session`, `lag_scan`, `join_nearest*`, `signal_range` and `coverage` accept `PreparedSeries`. Delete `build_*_series` and their point lists | identical | Memory of `--against`, `--lag-scan`, `--per-session` and `coverage`. Not measured |
| 4 | Domain B (`frame_series`): one `array('d')` per byte of a frame log | identical | Not measured |

The saving per step is cumulative from the first row: after step 2 the peak is 3.01 → 1.69 GB for
`investigate`, 1.33 → 0.74 GB for `correlate` and 1.94 → 0.79 GB for `correlate --bytes`.

Steps 1 and 2 can be one commit if step 1 alone is not wanted. Step 1 on its own makes the run
slower, so it is a step to build only as the first half of step 2. Steps 3 and 4 do not change
what step 2 saves. They remove the point type from commands that the three measurements do not
cover.

## Tests

- **A column equals a point series.** For fixture PIDs, `build_byte_columns`, `build_bit_columns`
  and `build_param_columns` give the same `ts`, `values` and `hold_ts` as
  `prepare_series(build_*_series(...))`. The fixtures cover: frames of two lengths, an expression
  that raises on some rows, a run-length (`keep:changes`) PID with holds on some rows only, a
  PID whose captures are out of time order, equal timestamps (the stable sort), and an empty
  series.
- **The same joins.** `join_indices` over a column series and over the point series returns the
  same index lists, and so do `correlate_matrix` and `best_partners` on both forms. These go in
  `tests/analysis/test_corrmatrix.py` and `test_investigate_anchors.py`, which build their input
  with `_tp` today.
- **No point objects.** A test builds a small `investigate` run and counts live `TimePoint`
  instances with `gc.get_objects()`. The count is 0 after step 1 for the matrix path, and stays
  0 after step 2. This is the guard that keeps a later change from bringing the list back.
- **Reports.** The six reports of the speed plan, `correlate uds --bytes --json`, and the text of
  `captures uds --summary`, recorded before step 1 and compared after each step.
- **Memory.** The speed plan's `/usr/bin/time -l` checks, with the new bound: `investigate uds
  BMS 2101 --bits` under 2 GB after step 2 on this corpus. It is a target for a person to read,
  not a test, because the figure depends on the corpus and the Python build.
- **Unsorted clock.** A test with two files whose instants overlap, to cover the permutation path.
- The tests that build `TimePoint` and call `prepare_series` (`test_align`, `test_corrmatrix`,
  `test_mirrors`, `test_investigate_anchors`, `test_signal_range`, `test_decode_try`,
  `test_frame_series`, `test_captures`, `test_decode_corr_outliers`) keep passing unchanged
  through step 2, because `prepare_series` and `TimePoint` stay.

## Risks

- **Order of a PID that is not sorted.** Described under "The type". The corpus has none, so the
  six reports cannot show a difference. The unsorted-clock test covers it.
- **Array indexing builds a float.** `array('d')[k]` allocates on each read. The measured run
  was faster, so the joins and the sums are not slower on this corpus. A hot loop that indexes a
  column many times per sample (not seen) would be.
- **Shared lists are shared.** Every series of a PID shares one `ts` and one `hold_ts` list, so
  an in-place change by one consumer changes all of them. `detrend_by_session` and `lag_scan`
  build new lists today, which is why step 3 must keep that. Add the check to
  `tests/contracts/test_shared_row_values.py`, which already guards the shared session values.
- **Bucketing keys.** `_bucket` in `corrmatrix.py` and `mirrors.py` hash `tuple(ps.ts)` for every
  signal. With a shared list the key could be the list's identity, which would be faster. Do not
  do it in this change: two PIDs with equal clocks would split into two buckets. The reports
  would stay the same and the speed would differ, so it is a separate measured step.
- **Two paths for one release.** Between steps 2 and 3 the point builders and the column
  builders both exist. The "a column equals a point series" test is what keeps them equal.
- **Line ceilings.** `analysis/cross_signal.py` and `analysis/align.py` are near their ceilings
  (`analysis/align.py` is at 931 lines). The column builders belong in a new module of the
  `analysis/` package (for example `analysis/series_columns.py`), with the baseline in
  `tests/contracts/baseline.json` untouched. A new module needs the person's approval if it
  raises a module ceiling, as the speed plan found for item 11.
- **The GC finding is general.** Any list of floats that stays alive costs collector time. The
  point lists are the large case now. The prepared `values` of a reference or a test series are
  small.

## Hardware

These are inferences from the peak figures. The prototype ran only on a 48 GB machine.

| Class | Today | After step 1 | After step 2 |
|---|---|---|---|
| 16 GB or more (laptop, desktop) | Fits | Fits | Fits. Faster by 7 to 14% |
| 8 GB | Fits, with 5 GB left for the system | Fits | Fits with more room |
| 4 GB (a Raspberry Pi 4, an old laptop) | 3.0 GB peak plus the system: it swaps | 2.2 GB: borderline, and slower | 1.7 GB: fits |
| 2 GB or less | Does not fit | Does not fit | Does not fit. The loader alone is 0.67 GB and `best_partners` adds 0.64 GB |

For processor time, step 1 alone is a loss on this machine, and step 2 is a gain of 7% to 14%.
The loss and the gain both come from the collector, so a slower processor may show the same
shares. I did not measure that.

## Recommendation for decision 3

Build steps 1 and 2 as two commits in a row, measure after the second, and stop there. Steps 3 and 4
follow only when a person runs `--against`, `--lag-scan`, `--per-session`, `coverage` or a frame log
on a machine that needs them.

Step 2 changes six files in the prototype, and the real change adds a builder module. It keeps every
report byte-identical on the corpus. It is the only step that crosses 2 GB for `investigate --bits`
and the only one that makes the run faster. It leaves 1.7 GB, of which the series are now a small
part: the next memory saving is in the loader and in `best_partners`, and they are separate items.

## Not verified

- Hardware weaker than this machine: no 4 GB device, no Raspberry Pi, no slow processor.
  The hardware table is inference.
- The `--against`, `--control`, `--lag-scan`, `--per-session`, `--promote`, `hunt`, `align`,
  `coverage` and `decode --corr` paths. The prototype did not touch them, so they ran the point
  code, and I did not compare their output.
- `correlate uds --bits`, `investigate BMS` (the sweep) and `investigate can`/`correlate can`
  (domain B).
- The other bundled profiles, and a layered profile with a window.
- A corpus that has an unsorted PID. All 159 PIDs in scope were sorted, so the permutation path
  ran in no test.
- Other Python versions. The numbers are from 3.15.2, and the collector may behave differently
  on older ones.
- The full test suite against the prototype. I compared reports only.
- Why the collector cost grows under step 1 on `correlate --bytes` (+5.5 s) more than on
  `investigate` (+1.7 s). The `gc.disable()` runs show the collector is the cause, not the
  mechanism.
