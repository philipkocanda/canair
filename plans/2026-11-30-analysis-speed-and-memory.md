# Analysis commands: processor time and memory

Status: **in progress** (2026-12-01): groups 1 to 5, items 7, 9, 15, 16 and 17 are built, see
"Built". Item 12 (columnar series) is built for `investigate uds` and the `correlate uds` matrix
and mirrors, as steps 1 and 2 of its design note, `plans/2026-11-30-columnar-series.md`. Its
steps 3 and 4 are open and wait for a need.
Written from a profiling pass over the offline analysis commands on
`profiles/hyundai-ioniq-ae-ev/`. Read-only. No profile data changed and nothing was sent to the
car. The reason for the pass: the commands run slowly on less powerful hardware.

**Result.** The cost sits in three places, and none of them needs a new dependency.

1. **The loader.** Every command that reads captures builds one 27-key dict per poll for the
   whole store: 498,822 dicts, 3 to 4 s and about 880 MB, before the command does its own work.
2. **The numeric loops.** The correlation sums run through Python generator expressions, and one
   function is quadratic by accident.
3. **The series.** Each sample of each series is its own object, and each series converts the
   same capture timestamps again.

Items 1 to 5 below keep every report byte-identical and cut the processor time of the heaviest
commands by 30 to 55%. The later items cut the memory. The order to build them in is in
"Recommended order and grouping".

## Built

Groups 1 to 3 (items 1 to 6, 8 and 14) are committed as one commit, `ca982dfc`. The `--json`
reports of `investigate BMS 2101`, `investigate BMS 2101 --bits`, `investigate BMS` and
`correlate`, and the text of `captures uds --summary` and `decode BMS 2101`, are byte-identical to
the unchanged tree with `--until 2026-11-29`. `load_all_captures()` returns 499,903 equal rows in
the same key order.

| Command | Before | After groups 1 to 3 |
|---|---|---|
| `decode BMS 2101` | 4.8 s, 921 MB | 3.0 s, 386 MB |
| `captures uds --summary` | 4.6 s, 932 MB | 3.6 s, 725 MB |
| `investigate uds BMS` (sweep) | 18.0 s, 1,020 MB | 9.6 s, 819 MB |

The suite has 3 failing AutoPID build checks (`tests/integration/test_variant_consumers.py` and
`tests/cli/commands/wican/test_autopid_show.py`). They fail on the parent commit `0541d8f7` too, so
this work does not cause them.

Group 4 (items 10, 11 and the `slots=True` step of 12) is committed as `db315787`. The six
reports above are byte-identical to the recording of the tree before it, with `--until
2026-11-29`, and the full suite passes.

Item 9 is built inside stage 1 of the capture-clock plan: each row carries its epoch second,
`LoadedPid.epochs` is the PID's one clock, and `TimePoint` holds epoch seconds, so no series
converts a timestamp. That plan's "Built" section has the checks and the cost. Stages 1 to 3 of
that plan are built and the bundled profiles are converted, so item 7 and group 5 followed. The
order of the two plans is in "Order against the capture-clock plan".

### Item 7: files outside the date scope (`4b8728d0`)

A caller that filters its rows by `--since`, `--until` or `--date` passes the window it keeps
(`captures/dates.py::scope_window`, epoch seconds) to the loader. `load_all_captures`,
`load_pid_captures`, `load_with_session_ends` and both signal loaders take `window=`. The loader
asks `captures/io.py::files_in_window` which files can hold a row in it, and the caller filters
the rest as before, so the filtered rows are the same by construction. Passed by `decode`,
`captures uds`, `search`, `investigate`, `correlate`, `hunt`, `align` and the scope step of
`--last-session`.

The rule, checked on the converted Ioniq store before it was relied on (438 sessions: 252 UTC,
186 untimed legacy): every UTC session starts on the UTC date of its file name, equal to its
`date`, and no row lies before its session's `start`. One session runs past the date of its file,
by 8.2 hours (`2026-10-24.json`, session 1). So the name bounds a file from below only:

- **After the window,** a file is skipped on its name and is never opened. It cannot hold a row
  before its date minus one day (a UTC session starts on its date, a legacy session's local date
  is at most 14 hours earlier in UTC).
- **Before the window,** a file is skipped on its content, never on its name: the file is parsed
  without expanding its repeats (`folding.last_offset_ms` adds up the gap lists), and it is
  skipped when no session in it reaches the window. A legacy session reaches two days past its
  date. The bound adds a second and a microsecond per session, because an untimed legacy session
  is placed just after the sessions before it in the same file (`session_anchors`).
- **Whole files only.** That anchor rule is why a session is never skipped on its own: a skipped
  session would move the anchor of a legacy untimed session after it in the same file.
- **Layers.** A name held by several layers is read in all of them or none, because an edited
  copy supersedes the original it shares a date with.
- **Unknown reads as in scope.** A file that does not parse, a malformed gap list, a bad `start`
  or `date` keeps the file, so the normal path raises the normal error.

The reference reports before it (with `--until 2026-11-29`: the four `--json` reports, `captures
uds --summary`, `decode BMS 2101`; with `--date 2026-11-22`: nine more commands, stdout and
stderr; 16 edge scopes, among them `--date 2026-10-25` across the overnight session, a sub-day
`--since`/`--until` in local time and in `Z`, `--last-session`, an empty range and a PID with
no captures) are byte-identical after it.

| Scope `--date 2026-11-22` | Before | After |
|---|---|---|
| `load_all_captures` + filter (3 runs) | 2.44 s, 740 MB | 0.68 s, 144 MB |
| `decode BMS 2101` | 1.65 s, 271 MB | 0.75 s, 100 MB |
| `captures uds --summary` | 2.75 s, 713 MB | 0.85 s, 140 MB |
| `investigate uds BMS 2101 --json` | 3.85 s, 712 MB | 1.63 s, 197 MB |
| `correlate uds --json` | 4.48 s, 712 MB | 2.18 s, 189 MB |

The loader reads two files (the day and the day after, by the one-day margin) and 55,121 of the
502,287 rows. The prototype's 0.36 s and 167 MB was a load alone, on a name-only rule. Of the
0.68 s, about 0.4 s is parsing the ECU definitions (finding E1, item 15) and 0.11 s is
`files_in_window`. A full-store scope (`--until 2026-11-29`) gains nothing it can: `decode BMS 2101`
2.77 s to 2.61 s.

Choices made while building item 7:

- **`captures uds`** reloads without a window when the windowed load is empty, so an empty range
  says "no captures in date range" and not "no capture files found".
- **Notes about untagged and sensitive captures** count the sessions read, so with a window they
  count the files the window reaches. The reports I recorded print none of them.
- **A caller that passes no window** reads everything, as before.
- **Not plumbed:** `coverage` (`load_coverage_captures`, `audit_health`), the `decode --plot`
  `load_all_captures` call, `research` and the captures stepper. They read the whole store as
  before.
- **Ceilings.** `captures/store.py` went from 532 to 514 lines: `superseded_by_a_later_layer`
  moved to `captures/merge.py`, which holds the anchors it reads. `analysis/align.py` stays at
  931 lines. No baseline changed.

### Group 5: item 13, `math.sumprod` (`f5fbb9b1`)

`stats.pearson`, `_sub_stats` (the sum of squares and the lag-1 sum) and both covariance passes
use `math.sumprod`. It does not raise on overflow, so an infinite or undefined sum is tested with
`isfinite`. The pair-at-a-time path and the bucketed sweep still give the same bits.
`stats.tie_value` (`|x|` rounded to 12 digits) ranks `correlate_matrix`, `best_partners`,
`investigate uds` (anchor score) and `investigate can` (score), each before the pair position or
the anchor order.

The reference was recorded from a copy of the tree after item 7 (`4b8728d0`):

- **`correlate` with every hit** (`--top 10000000`), `--until 2026-11-29` and `--date
  2026-11-22`: the same 16,741 and 10,404 hits, `n` unchanged, `r` moves by at most 4.4e-16, and
  all the pairs of hits that changed place (11,960 and 216,970) tie at 12 digits. The default
  `--json` lists the top 40, and all 40 sit at `|r| = 1.000`, so which 40 of the tied hits show
  changes; their `r` is `-1.0` in place of `-1.0000000000000002` for some.
- **`investigate BMS 2101 --bits`:** the same 301 rows, `anchor_r` moves by at most 3.3e-16, three
  pairs of rows change place and all tie on anchor score, and one alternate partner swaps with a
  tied one. `n_eff` moves by at most 1.6e-12 (absolute, on values in the thousands). `investigate
  BMS 2101`: `r` by at most 3.3e-16. `hunt`: `r` by 2.2e-16.
- **Identical:** `decode BMS 2101`, `captures uds --summary`, `investigate BMS` (sweep), `search`.
- **Tests with new expected values:** the naive oracle in `tests/analysis/test_corrmatrix.py`
  (it sorted on raw `|r|`) and the goldens `correlate-bytes.txt` and `correlate-bits.txt` (only
  rows of equal `|r|` change places). New tests pin the rule on three exact linear relations
  whose `r` come out as 1.0, 0.9999999999999999 and 1.0.
- **Docs:** `docs/concepts/analysis-commands.md` says that `r` can differ in its last digits
  between versions. The release note is in the commit body.

User time, three runs of each where two numbers are given, machine load 4 to 9:

| Command | Before | After |
|---|---|---|
| `correlate uds --until 2026-11-29` | 26.8 s, 1.38 GB | 18.8 s, 1.38 GB |
| `investigate uds BMS 2101 --bits` | 49.2 s, 2.93 GB | 33.0 s, 2.99 GB |
| `investigate uds BMS 2101` (one run, noisy) | 20.5 s | 16.6 s |

The suite has the same 3 failing AutoPID build checks as before (they fail on a clean copy of
`f6b97898` too).

What is not verified: `hunt`, `align` and `decode --corr` over the full store (only the scoped
`hunt` was compared); the other bundled profiles; a layered profile with a window (a unit test
covers `files_in_window`, not a real overlay); hardware weaker than this machine; and the
`investigate can` and `correlate can` paths (domain B), which `tie_value` also touches.

What is next: item 12 is built, see `plans/2026-11-30-columnar-series.md`; plumb `window` into
`coverage` if a scoped run of it matters.

### Item 15: the YAML loader in `canair --version` (`4edd8a75`)

Decision 4 was answered: a line in the build information, and the install page. `canair --version`
prints a second line, `yaml: libyaml (C loader)` or `yaml: pure Python, no libyaml (slower
reads; see docs/getting-started/install.md)`. The first line is unchanged.
`core/yaml_io.py::loader_summary` reads the loader that `safe_load` uses, so the line cannot say
something else than what runs.
`docs/getting-started/install.md` has a section "Check which YAML loader you have". The
loader is imported at parser-build time like the other `cli/` imports: no deferred import was
added, and no baseline changed.

What I found about the cause, which the install page does not claim more than: PyYAML 6.0.3 here is
a `cp315-cp315-macosx_27_0_arm64` wheel that was built locally (there is no prebuilt wheel for
Python 3.15), and it has no `yaml._yaml`. Homebrew's `yaml.h` is in `/opt/homebrew/include`, so the
build did not find libyaml although it is installed. I did not rebuild PyYAML, so I did not verify
which flag makes the build find it. That stays open.

### Items 16 and 17: counts without rows, content compared on a shared anchor (`7c62c053`)

`canair ecu` took 1.9 s to print 30 counts. A measurement of `load_all_captures` on the store of
2026-11-30 (54 files, 438 sessions, 187,626 stored rows that expand to 450,667) gave: building
the rows 820 ms, the content digest of every session 535 ms (each session hashed twice, once
for the duplicate check and once to find untagged copies), fold expansion 436 ms, the JSON
parse 140 ms and the sensitive-PID check 100 ms. Findings L7 and L8, items 16 and 17.

- **Item 16, `captures/store.py::count_captures`.** It returns the number of rows that
  `load_all_captures` returns per `(ECU, PID)`, and builds none. It reads the sessions as stored
  (`captures/io.py::load_sessions(folded=True)`), and a stored row counts for itself and each
  repeat folded into it (`captures/folding.py::stored_polls`). `analysis/ecu_summary.py` takes
  the counts of `canair ecu` and `canair ecu <name>` from it.
- **One walk of the store.** `captures/store.py::select_sessions` holds the walk that
  `load_all_captures` did inline: the layers, the window, the variant and revision scope
  (`captures/tags.py::read_scope`) and each recording once
  (`captures/merge.py::distinct_sessions`). The rows and the counts both take their sessions
  from it, so they cannot disagree about which sessions exist. A session read folded is
  compared by the content of its expanded form, so the same sessions are kept either way.
- **Item 17, `distinct_sessions`.** It computes a content digest only for sessions that share a
  `session_anchor`. Equal sessions have equal anchors. A tagged session and its untagged copy
  have equal anchors too, because an anchor reads no tag field. In this store 4 of 438 sessions
  share an anchor.

Checks:

- `count_captures` equals the rows of `load_all_captures`, counted, for all 509 `(ECU, PID)`
  pairs of the Ioniq store. `tests/captures/test_count_captures.py` holds the same comparison
  on stores with folded runs, duplicates, a folded and an unfolded copy, an overlay, variant
  scopes and a sensitive PID.
- `load_all_captures` returns the same 450,667 rows as the tree before it, in the same order and
  key order (one digest over every row but `_path`).
- `tests/captures/test_captures_merge.py` compares `distinct_sessions` with a version that
  hashes every session, on 40 random stores of up to three layers. That version gives the same
  result as the code before this change on 3,000 random stores.
- Byte-identical output, stdout and stderr: `ecu`, `ecu --json`, `ecu bms`, `ecu bms --json`,
  `ecu bms pids`, `captures uds --summary`, `coverage` and `decode BMS 2101`.

Wall time on this machine with libyaml, machine load 4 to 5:

| What | Before | After |
|---|---|---|
| `canair ecu` | 1.94 s | 0.39 s |
| `canair ecu bms` | 1.94 s | 0.43 s |
| `load_all_captures` (3 runs) | 1.64 s | 1.26 s |
| `count_captures` (3 runs) | – | 0.16 s |
| `captures uds --summary` | 2.71 s | 2.32 s |
| `coverage` | 2.42 s | 2.01 s |
| `decode BMS 2101` | 2.18 s | 1.81 s |

Choices made while building:

- **A gap list is counted, not checked.** `stored_polls` raises on a gap list of the wrong
  shape. A gap that only expansion can refuse (a float, a time past midnight) still counts.
  `canair validate captures` reports it.
- **No new module.** Building the parser loads 659 modules, which is the ceiling, so the new
  code went into modules that load already. The read scope moved from `captures/store.py` to
  `captures/tags.py`, and the untagged-copy search to `captures/merge.py`, next to the anchors
  it reads.
- **Ceilings.** `captures/store.py` went from 517 to 520 lines, and its baseline from 532 to
  520. `captures/merge.py` is at 500 lines, the limit. It now holds the merge driver, the
  contribute overlay and the read identity. The next addition there needs a split, and a
  module of its own for the read identity needs the parser-build ceiling raised by one.

What is not verified: hardware weaker than this machine; a layered profile with a real overlay
(tests cover synthetic ones); the other bundled profiles.

What is next: `canair ecu <name> pids` still loads every row to find the latest capture of each
PID (1.5 s). It can pass `pairs=` for the ECU's defined PIDs.

### Item 12: what the series hold (measured; built in `plans/2026-11-30-columnar-series.md`)

`investigate uds BMS 2101 --bits --until 2026-11-29`, counted when `best_partners` starts:

| What | Value |
|---|---|
| Target series, with their samples | 373, 6,726,682 |
| Anchor series, with their samples | 628, 4,554,684 |
| Live `TimePoint` objects | 11,297,504 (the two sums, so every sample is alive at once) |
| Peak memory when `best_partners` starts / at the end | 2.39 GB / 3.0 GB |

A micro-benchmark of one million samples on this Python (3.15.2, arm64): a `TimePoint` with its
value float costs about 104 bytes, and the two lists of `prepare_series` about 16 bytes more per
sample, plus a temporary sorted list while it builds. One `array('d')` value column would cost 8
bytes per sample, and a `bytes` column of bit values 1. Applied to 11.3 million samples that is
roughly 1.3 GB of the 3.0 GB peak. This is an estimate from the benchmark, not a measured run.

The design note is `plans/2026-11-30-columnar-series.md`. It replaces the estimate with measured
runs: dropping the points alone gives 3.01 to 2.21 GB and 5% more user time, and one `array('d')`
per signal gives 1.69 GB and 14% less user time, with a byte-identical `--json` report in both.

What the design note had to settle, in this order:

1. **A cheaper first try.** `prepare_series` already copies the clock and the values into lists.
   If a series' points can be dropped once it is prepared, the 56-byte `TimePoint` and its list
   slot go (about 0.7 GB of the estimate) with no change to the type the functions exchange. I did
   not check which callers read the points after preparing.
2. **The column type.** One clock and one hold vector per PID (the clock exists as
   `LoadedPid.epochs`), and one column per signal: `array('d')`, or `bytes` for a bit.
3. **The gate.** The same six reports of "Verification", byte-identical, plus a test that the
   column form returns the same joins as the point form.

Choices made while building group 4:

- **Item 10, no cache.** `payload_to_wican_bytes` builds the frame by slicing and keeps no memo.
  A cache of the 150,088 distinct payloads added 80 MB to `decode BMS 2101` (421 to 497 MB), and
  `investigate BMS 2101` and `correlate` ran no faster with it. A payload that is not plain hex
  pairs (odd length, a sign) takes the old lenient parse. `payload_to_wican_frame` is shorter and
  returns the same list. The unused `_payload_to_wican_frame` alias is gone.
- **Item 11, counted from the index lists.** The plan says to count inside `join_indices`. That
  needed a second function in `analysis/align.py`, which is at its line ceiling, and a new module
  would have raised the parser-build module ceiling. `_rank_bucket_pair` instead counts the rows
  whose candidate lies more than `tol_s` from the reference. A filled row has no candidate within
  `tol_s`, and a direct row does, so the count equals the old strict-join difference. `join_timing`
  counts held rows the same way. The pass over the pairs is cheap against the second join it
  replaces.
- **Item 12, `TimePoint`.** `slots=True` only. The columnar form still waits for group 7.
- **Ceilings.** `analysis/align.py` stays at 931 lines and `uds/byteindex.py` at 541. No baseline
  changed.

`investigate BMS 2101` went from 25.3 s and 2.30 GB to 23.4 s and 2.07 GB on this group. The
memory gain is mostly the slots.

Choices made while building:

- **Item 5, shared values.** The rows of one session share lists and dicts (decision 2: shared
  lists, not tuples, so rows stay equal to the old ones). The rows of one state span share one
  state list (`states/spans.py::state_resolver`, which holds the ladder that
  `resolve_capture_states` had in `captures/store.py`).
  `tests/contracts/test_shared_row_values.py` fails on a call that changes one in place.
- **Item 14, the cache key.** `load_states` keys its cache on the file path and the file's
  modification time, size and inode, so any writer drops a stale entry. The states editor also
  clears it, because two writes in one timestamp tick can share a stamp.
- **Item 4, `load_ref`.** It takes `entries=`, so `--against`, `--control`, `--gate` and
  `investigate --independent-of` reuse the rows of the run. Moving it to a module of its own
  would have raised the parser-build module ceiling, so it stays in `analysis/cross_signal.py`.
- **Item 6, session ends.** `load_all_captures(pairs=..., on_session=...)` skips the rows of other
  PIDs. `analysis/fill.py::load_with_session_ends` reports each session's last instant over all
  its PIDs from the same read. The end is now the end of the whole session, not of the rows left
  after `--since`, `--state` or `--label`. A run can then close later than before, but never
  inside the scope, so no join changes. Two other effects: the note on hidden sensitive captures
  counts the rows asked for, and `require_one_revision` sees only sessions that hold a wanted PID.

## Measured (2026-11-30)

- Tree: commit `5027f1f6`. Every item below was checked again against `16a8d2d4`: the code it
  names is unchanged there.
- Corpus as of 2026-11-29: 53 capture files, 436 sessions, 190,911 stored rows that expand to
  498,822 rows in memory, 28 MB on disk.
- Machine: Apple M4 Pro, macOS 27.2.1, Python 3.15.2. Other work ran on the machine at the same
  time (load average about 5), so the table gives processor time in user mode, not wall time.
  Repeated runs differ by about 15%.
- Method: `/usr/bin/time -l` for time and peak memory (maximum resident set size), `cProfile` for
  the shares. `cProfile` inflates code that makes many small calls, so a share is a guide to
  where the time goes, not a wall-time fraction.
- Prototypes of items 1 to 5 and 13 were applied in memory to a copy of the tree, and the
  `--json` output of each command was compared with the unchanged run. The prototypes are not in
  the tree.

| Command | Time | Peak memory | With items 1 to 5 | With item 13 too |
|---|---|---|---|---|
| `captures uds --summary` | 4.5 s | 906 MB | 3.8 s, 750 MB | – |
| `investigate uds BMS` (sweep of 13 PIDs) | 18 s | 993 MB | 10 s, 829 MB | 10 s |
| `investigate uds BMS 2101` | 47 s | 2.4 GB | 33 s, 2.2 GB | 23 s |
| `correlate uds` | 56 s | 1.8 GB | 33 s, 1.9 GB | 24 s |
| `investigate uds BMS 2101 --bits` | 128 s | 4.2 GB | 57 s, 4.0 GB | 52 s |

- Output with items 1 to 5: byte-identical for all five commands.
- Output with item 13: `r` differs by up to 2.2e-15, and hits with an equal score change places.
- `correlate uds` gains 150 MB with items 1 to 5, because the rows now stay alive for the whole
  run instead of being read three times. Items 6 and 12 remove more than that.
- `decode BMS 2101` and `search` take 4.6 s and about 900 MB. Almost all of it is the loader.

Where the profiled time goes:

| Command | Largest shares |
|---|---|
| `investigate uds BMS 2101` | `best_partners` 37%, building the 619 anchor series 16%, the loader 9%, `discriminability` 7%, `physical_scan` 5% |
| `investigate uds BMS 2101 --bits` | `best_partners` 50%, `discriminability` 24%, `sniff_unit` 4%, `_bucket` 2% |
| `correlate uds` | `correlate_matrix` 63%, three store reads 16%, building the series 13% |
| `investigate uds BMS` (sweep) | the loader 24%, `discriminability` 23%, `physical_scan` 22%, YAML parsing 7% |

## Findings

### L. The loader

| # | What | Evidence |
|---|---|---|
| L1 | `captures/store.py::flatten_session` builds a 27-key dict per poll, and 15 of the keys repeat the session. | A row dict is 832 bytes. 498,822 rows are 415 MB of dicts alone. Peak memory is 174 MB after the JSON parse, 278 MB after fold expansion and 895 MB after flattening. |
| L2 | The same function repeats session-level work for every row. | Per row it calls `session_revisions(session)` (a new dict), `list(vehicle_states)`, `str(session.get("variant"))`, the ECU name lookup, and builds a new state list from the span. Of the 3.2 s load, the file read is 0.01 s, `json.loads` 0.09 s and fold expansion 0.58 s. |
| L3 | A view of one PID loads every PID. | `load_pid_captures("BMS", "2101")` builds 498,822 rows to keep 18,050: 3.24 s and 872 MB. |
| L4 | A date scope is applied after the whole store is loaded. | `--today`, `--date`, `--since` and `--last-session` filter the flattened rows. All 436 sessions carry the date of the file they are in. |
| L5 | `correlate uds` reads the store three times. | `discover_signal_specs`, `_scope_keep_flags` and `_gather_series` each call `load_all_captures`: 1,308 `flatten_session` calls for 436 sessions. `investigate` already passes `entries=`. |
| L6 | The duplicate check keeps the JSON text of every session. | `captures/merge.py::session_key` returns the full text, and `load_all_captures` holds all of it in a set: 60 MB and 0.17 s per load. |
| L7 | A command that needs only capture counts loads every row. | `canair ecu` builds 450,667 rows to print 30 counts: 1.9 s, of which the load is 1.6 s. |
| L8 | Every session's content is hashed, twice. | The duplicate check and the search for untagged copies each call `session_digest` per session: 876 calls and 535 ms for 438 sessions. Only 4 of them share an anchor with another session. |

### N. The numeric loops

| # | What | Evidence |
|---|---|---|
| N1 | `analysis/cross_signal.py::discriminability` is quadratic. | The `within` sum recomputes the group mean for every value. One call on 18,000 values in three groups takes 228 ms, and 1.0 ms with the mean computed once per group. The result is identical. |
| N2 | `analysis/corrmatrix.py::best_partners` buckets the targets again for every anchor bucket. | `_bucket(targets)` runs 54 times in one `--bits` call. Each run builds and hashes a tuple of every target clock. |
| N3 | The covariance pass and `_sub_stats` feed `math.fsum` from generator expressions. | A pass over 4,000 values takes 126 µs. `math.fsum(map(operator.mul, a, b))` takes 82 µs and returns the same bits. `math.sumprod(a, b)` takes 13 µs and does not. One `correlate uds` calls `math.fsum` 155,806 times, and the covariance pass alone multiplies 485 million pairs. |
| N4 | `_rank_bucket_pair` joins twice when forward fill is on. | The second, strict `join_indices` call only counts the filled rows. `correlate uds` makes 2,594 joins, and `join_indices` is the largest single cost in the profile of the `math.sumprod` prototype. |

### S. The series

| # | What | Evidence |
|---|---|---|
| S1 | A capture's instant is derived again in every pass. | `captures/dates.py::entry_datetime` runs 2.5 million times in one `investigate` and 3.0 million times in one `correlate`, for 498,822 rows. |
| S2 | Every series converts the same instants to epoch seconds. | `analysis/align.py::prepare_series` calls `datetime.timestamp()` per sample per series: 11.8 million calls in `investigate`, 10.7 million in `correlate`, 277 ns each. All series of one PID share one clock. |
| S3 | `uds/byteindex.py::payload_to_wican_bytes` builds the frame through a list of tuples. | 6.2 µs for a 62-byte payload. A version with `bytes.fromhex` and slices takes 0.91 µs and returns the same bytes. Only 150,088 of the 498,476 payloads are distinct. |
| S4 | `analysis/align.py::TimePoint` is a dataclass without slots, one per sample per series. | 128 bytes per sample with its value, 88 with `slots=True`. `prepare_series` adds 32 bytes per sample for the epoch list, and again for the hold list. `investigate --bits` on BMS 2101 holds about 11 million samples (an estimate from the series counts). |

### E. The environment

| # | What | Evidence |
|---|---|---|
| E1 | PyYAML runs without libyaml in this environment, and nothing says so. | `yaml.__with_libyaml__` is `False` under Python 3.15.2. `core/yaml_io.py` falls back to the pure-Python loader. `load_pids` takes 0.41 s per process. The cause was not checked. |
| E2 | `states/vocabulary.py::load_states` is not memoised. | One sweep parses `vehicle_states.yaml` 133 times, 3 ms each. |

## Proposals

The items are sorted by the kind of change. "Recommended order and grouping" below sorts them
into the changes to make.

### Identical output

Each item keeps every report byte-identical.

1. **Compute each group mean once in `discriminability`** (N1).
2. **Bucket the targets once in `best_partners`** (N2).
3. **Replace the generator expressions in `analysis/corrmatrix.py`** (N3) with `map` over
   `operator.mul`, `math.isfinite` and `pow`. Keep `pow(d, 2)`: a multiply is not bit-identical
   (see the notes in `plans/2026-08-04-join-and-correlation-performance.md`).
4. **Read the store once in `correlate uds`** (L5). Load in `run`, and pass `entries=` to
   `discover_signal_specs`, `_scope_keep_flags` and `_gather_series`, as `investigate` does.
   `investigate --independent-of` still reads the store a second time: pass the rows there too.
5. **Hoist the session-level values out of the row loop in `flatten_session`** (L2). Build them
   once per session, build the state list once per span, and look each rx address up once per
   session. Prototype: 2.87 s to 1.78 s and 874 MB to 714 MB, with equal rows in the same key
   order. The rows of one session then share their list and dict values. A text search found no
   code that changes those values in place. Make them tuples, or add a test that fails on a
   change in place.

### Load less

6. **Filter by ECU and PID while flattening** (L3). `load_all_captures` takes an optional set of
   `(ECU, PID)` pairs and builds no row for a capture outside it. `load_pid_captures` and
   `load_signal_captures` pass theirs. Prototype for one PID: 3.24 s to 1.23 s and 872 MB to
   310 MB, with the same 18,050 rows.
   - Filter after fold expansion, not before. A session with rows out of time order expands in an
     order that depends on every stored row, and `_capture_idx` must keep naming the same row.
   - `session_end_times` needs the last instant of each session over every PID. Compute it from
     the session, not from the filtered rows.
7. **Skip capture files outside the date scope before parsing them** (L4). **Built**, see "Item 7:
   files outside the date scope". The file name bounds a file from below only.
8. **Keep a digest in the duplicate check, not the text** (L6). `session_key` stays as it is for
   its other callers. The loader stores `hashlib.blake2b` of the key.
16. **Count the stored rows for a caller that needs only counts** (L7). **Built**, see "Items 16
    and 17".
17. **Hash a session only when another session shares its anchor** (L8). **Built**, see "Items 16
    and 17".

### One instant and one frame per capture

9. **Derive a capture's instant once** (S1, S2). `flatten_session` puts the instant on the row.
   `LoadedPid` keeps one list of epoch seconds per PID, and each series of that PID refers to it
   instead of converting its own copy. `_bucket` can then compare clocks by identity before it
   hashes them.
10. **Build the frame from `bytes.fromhex` and slices, and memoise it by payload string** (S3).
    `payload_to_wican_frame` stays for the callers that need the payload index of each byte.
11. **Count the filled rows inside `join_indices`** (N4), so that `_rank_bucket_pair` joins once.

### Columnar series

12. **Hold a PID's series as columns** (S4): one clock, one hold vector, and one `bytes` or
    `array('d')` column per signal. That is 1 to 8 bytes per sample instead of 128 or more. This
    changes the type that `extract_series`, the `build_*_series` functions, `prepare_series` and
    their callers exchange, so it needs its own design note before code.
    - First step, on its own: `@dataclass(slots=True)` on `TimePoint`, 128 to 88 bytes.

### A faster sum (decided: accept the output change)

13. **Use `math.sumprod` for the covariance, the sum of squares and the lag-1 sum** (N3). It is
    in the standard library from Python 3.12, which is the minimum version already.
    - It is 9.7 times faster on the covariance pass.
    - It is more exact than `fsum` over rounded products, so it is not bit-identical. In the
      prototype, `r` moved by up to 2.2e-15. That is enough to reorder hits that tie, such as
      several pairs at `|r| = 1.000`.
    - `analysis/stats.py::pearson` must change in the same commit, or the bucketed sweep and the
      pair-at-a-time path disagree.
    - The tie-break needs a rule that survives the last bit, such as a sort on `r` rounded to 12
      digits before the pair position. The tests that pin tie order need new expected values.
    - **Decided (2026-11-30): accept.** Reports lose bit-identity with older versions, and tied
      hits may come out in another order. Both orders were arbitrary before. It lands after
      stage 3 of the capture-clock plan, not before. The hybrid that screens with `sumprod` and
      recomputes the printed `r` with `fsum` was not built. Revisit it only if someone compares
      saved `--json` output across versions.
    - Mention the change in the release notes: `r` in `--json` can move in its last digits.

### Environment

14. **Memoise `load_states`** (E2) per profile cache key, cleared by the editor that writes
    `vehicle_states.yaml`, in the way `ecus/pids.py` clears its cache.
15. **Make the slow YAML loader visible** (E1). **Built**, see "Item 15". Show the loader in the
    build information that `canair --version` prints, and name libyaml in the install page. A
    cache of the parsed ECU definitions is a later option if the loader stays slow on the target
    hardware.

## Recommended order and grouping

Build the items as the groups below. A group is one commit, or one pull request with one commit
per item. The groups run in the order of the table, except where "Order against the
capture-clock plan" says otherwise.

| Group | Items | State | Why these belong together | Needs first |
|---|---|---|---|---|
| 1 | 1, 2, 3 | **done**, `ca982dfc` | The numeric loops in `analysis/`. One gate covers all three: byte-identical reports. | – |
| 2 | 4, 5, 8, 14 | **done**, `ca982dfc` | The loader and its helpers do the same work fewer times. The rows it returns stay equal. | – |
| 3 | 6 | **done**, `ca982dfc` | It changes what the loader builds for a caller, so it has its own tests for `_capture_idx` and the session ends. | Group 2 |
| 4 | 10, 11, and the `slots=True` step of 12 | **done**, `db315787` | Small, identical output, and independent of the capture-clock plan. | Group 1 |
| 5 | 13 | **done**, `f5fbb9b1` | The only item that changes report values. | Group 1, and stage 3 of the capture-clock plan |
| 6 | 9, then 7 | **done** (9 in clock stage 1, 7 in `4b8728d0`) | Both rest on the session clock of `plans/2026-11-30-utc-capture-clock.md`. | That plan, stage 1 for item 9 and stage 3 for item 7 |
| 7 | 12 | **done**, steps 1 and 2 of `plans/2026-11-30-columnar-series.md` | It changes the type that the series functions exchange. | Group 6, decision 3, a design note |
| Any time | 15 | **done**, `4edd8a75` | It touches only the version output and the docs. | – |
| Any time | 16, 17 | **done**, `7c62c053` | The loader keeps its rows, and a count path beside it shares its walk of the store. | Group 6 |

The reasons for the grouping:

- **A commit that must keep output identical holds nothing that changes output.** The comparison
  of the reports is then the whole review. That is why item 13 is alone in group 5: the
  difference between two reports then shows the new sum and nothing else.
- **The numeric items and the loader items are separate.** They touch different packages
  (`analysis/` and `captures/`) and need different tests. Work on
  `plans/2026-11-30-analysis-confounds-and-missed-signals.md` edits `analysis/` and
  `cli/commands/investigate/` at the same time, and a small commit conflicts with it less.
- **Item 6 is not in the same commit as items 4 and 5.** Items 4 and 5 return the same rows as
  before. Item 6 returns fewer, and it moves where the session end times come from. A fault
  there shows as a wrong join, not as a crash.
- **Items 9 and 7 wait.** Built on their own, item 9 would cache an instant that the capture-clock
  plan replaces, and item 7 would use a file rule that the plan changes.
- **Item 12 is last.** Groups 1 to 6 remove work without a change to the series type. Measure
  `investigate --bits` again after group 6, and write the design note from those numbers.

Profile again after each group, because the shares in Measured move when a large cost goes.

## Order against the capture-clock plan

`plans/2026-11-30-utc-capture-clock.md` and this plan edit the same functions:
`captures/store.py::flatten_session`, `captures/dates.py::entry_datetime` and
`analysis/align.py`. Groups 1 to 3 are built, so the clock plan starts from the rewritten loader.
The sequence from here:

| Step | Work | Why here |
|---|---|---|
| 1 | Group 4 of this plan (**done**) | Small, identical output, and it ends the edits to `analysis/align.py` and `analysis/corrmatrix.py` that this plan needs before the clock work starts. |
| 2 | Clock plan, stage 1, **with item 9 inside it** (**done**) | Stage 1 puts the instant on each row and keeps legacy output identical. Item 9 is the same change seen from the cost side: build one instant per capture and one list of epoch seconds per PID, and add no second cache. |
| 3 | Clock plan, stages 2 and 3 (**done**) | The new format, then the migration of the bundled profiles. |
| 4 | Item 7, and group 5 (item 13) (**done**) | Item 7 skips files by date, so it needs the file rule that stage 3 settles. Item 13 changes report values, so it goes after the clock work that needs identical reports. Build it as its own commit. |
| 5 | Clock plan, stage 4 | It is independent of this plan. Build it at any point after stage 3. |
| 6 | Measure `investigate --bits` again, then decide on group 7 (**done**) | By then the clock holds one instant per capture, which is the first half of item 12. |

Rules that keep the two plans from disturbing each other:

- **Group 5 (item 13) lands after clock stage 3.** Clock stage 1 requires the reports to stay
  identical before and after, and stage 3 compares reports under two `TZ` settings. Item 13
  changes the last digits of `r`, so it must not land while either check is open. Do not build it
  earlier, even though it needs only group 1.
- **Record one reference output for both plans.** The four `--json` reports and the text of
  `captures uds --summary` and `decode BMS 2101` of Verification, each with `--until 2026-11-29`,
  so that a new recording does not change them. Clock stage 1 compares against it.
- **Do not add a cache of the instant outside the session clock.** If item 9 is built before the
  clock plan, stop and build it as stage 1 of that plan.
- **Row values that a session shares stay shared.** The instant is per row and is not one of
  them. `tests/contracts/test_shared_row_values.py` keeps guarding the others.

## Relation to other plans

- `plans/2026-08-04-join-and-correlation-performance.md` (done) introduced the bucketed join and
  the hoisted statistics, with a byte-identical gate. It ruled numpy out and recorded why
  `d ** 2` must stay. Items 2, 3 and 11 continue that work inside the same gate. Item 13 leaves
  the gate on purpose.
- `plans/2026-11-30-analysis-confounds-and-missed-signals.md` (in progress) holds the speed
  findings P1 to P3. Its items 34 and 35 are done: the numbers in this plan were measured after
  them. Finding L5 is the `correlate` counterpart of its P2. Its item 36 (`--find-mirrors
  --bits`) is not covered here.
- `plans/2026-11-30-utc-capture-clock.md` (proposed) has `flatten_session` put a UTC instant on
  each row. Item 9 is the same change seen from the cost side. Build it once, in that plan's
  stage 1, and do not add a second cache of the instant. That plan also names a file after
  the UTC date of the session start and stops cutting a session at midnight. After it, a session
  can run past the date of its file, so item 7 may skip a file only on a bound that the start of
  a session decides. "Order against the capture-clock plan" above gives the sequence, and that
  plan has the matching section.
- `plans/2026-10-30-folded-captures-and-keep-all-default.md` (done) made keep-all the default.
  The store grows with every recording, so the loader cost in L1 to L4 grows with it.
- `plans/2026-08-04-expression-evaluator-performance.md` (done) compiled and cached expressions.
  `evaluate_expression` is not a large cost today: 4.6 million calls take 2% of `investigate`.

## Non-goals

- No numerical dependency. numpy stays out, as the 2026-08-04 plan decided. `math.sumprod` is in
  the standard library.
- No change to a coefficient's meaning, or to the `min_r`, `min_n` and `--join-tol` defaults.
- No change to the capture file format. Folding already keeps the files small, and the JSON
  parse is 0.09 s.
- No cache of flattened rows on disk. It would not reduce memory, and items 6 and 7 remove most
  of the load time.
- No parallel processing. The work is bound by one core and by memory, and a second process
  would hold a second copy of the rows.
- Not the `param` to `signal` identifier rename (`plans/2026-08-06-signal-naming-convention.md`).

## Not measured

- Hardware weaker than the test machine. The ratios should hold. The absolute times will not.
- `hunt`, `align`, `decode --corr`, `correlate --bytes`, `correlate --find-mirrors`,
  `investigate --counters` in a profiler, and every broadcast-frame command.
- Other profiles. The other bundled stores are 1 MB or less.
- The test suite against the prototypes. Only the `--json` output of the five commands in the
  table was compared.

## Verification

Each check uses the bundled profile and the corpus as of 2026-11-29.

- Items 1 to 5: the `--json` output of `canair investigate BMS 2101`, `canair investigate BMS
  2101 --bits`, `canair investigate BMS` and `canair correlate` is byte-identical before and
  after, and so is the text of `canair captures uds --summary`.
- Item 1: a test compares `discriminability` with the current formula on random groups, and a
  call with 20,000 values finishes inside a bound loose enough for a slow runner.
- Items 4 and 6: a test counts the calls that parse a capture file. `correlate`, `investigate`
  and `decode` parse each file once per run.
- Item 5: `load_all_captures` returns rows equal to those of the current function, in the same
  key order.
- Item 6: `load_pid_captures` returns the same rows with the same `_capture_idx` as today, also
  for a session whose rows are out of time order.
- Item 13: the tests that pin tie order pass with their new expected values, and no `r` in the
  four `--json` reports above moves by more than 1e-12. Record the reports from the tree before
  item 13 and compare after it, so that the difference shows this change and nothing else.
- Memory: `/usr/bin/time -l` on `canair decode BMS 2101` reports under 400 MB after item 6. This
  is a target: the prototype measured the loader alone, at 310 MB.
- Groups 1 to 4, 6 and 7 change no flag and no output. Confirm that when each lands, so that
  `docs/` and `docs/reference/cli/` need no change. Item 13 changes the last digits of `--json`
  values, and item 15 changes what `canair --version` prints: both update the docs.

## Decisions to confirm before building

1. ~~Item 13: accept output that is not bit-identical, in exchange for the faster sum?~~
   Decided 2026-11-30: accept. It lands after stage 3 of the capture-clock plan.
2. ~~Item 5: tuples for the shared session values, or shared lists with a test?~~ Decided in
   `ca982dfc`: shared lists, guarded by `tests/contracts/test_shared_row_values.py`.
3. Item 12: is the columnar refactor wanted, or is `slots=True` enough for now? **Answered
   2026-11-30: measure first.** The numbers are in "Item 12: what the series hold", and the
   measured prototype and the recommendation are in `plans/2026-11-30-columnar-series.md`.
   Decided 2026-12-01 (the person delegated it): build its steps 1 and 2 as one change, not step
   1 alone. Built, see that note's "Built". Its new module raised the parser-build ceiling from
   659 to 660, which still needs the person's approval.
4. ~~Item 15: a line in the build information, a note on stderr, or the docs only?~~ Decided
   2026-11-30: a line in `canair --version` plus the install page. Built in `4edd8a75`.
