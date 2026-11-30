# Analysis commands: checking a record signal against a time window

Status: **proposed** (2026-11-30). Items 8 and 9 are built, see "Built". Written from the
validation of BMS `21F2` in `profiles/hyundai-ioniq-ae-ev/` (commits `0541d8f7` and `97b27224`).
`21F2` is a record of the previous drive or charge cycle. To validate it, each record is
compared with live `BMS:2101` samples from inside that cycle: the extremes, the first and last
value, the counter rises, the time spent in each state-of-charge (SOC) band and the integrated
energy.

**Result.** The pass did this work in a Python script over `decode --json` output, against the
repository rule to prefer the built-in commands. A second run with the built-in commands
reproduced every verified value, so the commands can do most of the job. The gaps below are what
that second run could not do, or could do only with `awk`. One gap (W5) let a wrong count into a
signal note.

## Scope of the pass

- Corpus: 64 captures of `BMS:21F2` (22 distinct records) and the `BMS:2101` samples inside six
  cycles, 2026-07-22 to 2026-11-30.
- Commands used in the second run: `decode --stats`, `decode --first 1` and `--last 1`,
  `decode --compact --changes-only`, `decode --try`, `decode --corr`, `align --csv`.
- The working tree held unfinished changes to `src/canair/analysis` and `correlate` from another
  session. They are committed since (see "Review of 2026-11-30"), and every finding was
  measured again on that tree.
- **Not covered:** `signal`, `hunt`, `correlate`, `decode --plot`, and every live command.
  Nothing was sent to the car. `investigate --events --field` and `--dwell` were tried afterwards
  (see W8).

## Relation to earlier plans

- `plans/2026-11-30-analysis-confounds-and-missed-signals.md` (proposed) judges the open-ended
  discovery commands. Its A4 says that `decode --corr` printed `r` only, and the fit and the
  error were added since. W5 is the case that the addition does not reach.
- `plans/2026-11-20-analysis-tooling-friction.md` (proposed) covers `investigate`, the journal
  and the research editors. Nothing here repeats it.
- `plans/2026-08-01-align-and-discriminate-axis.md` (done) built `align`. W2 and W7 use it as
  the export step, which is the use that plan names.

## Review of 2026-11-30

The plan was checked against the day's commits (tree at `576ef62a`, 66 reads of `BMS:21F2`).
Every finding was run again. No commit closes a finding. Four commits change how a proposal is
built or checked.

| Commit | Effect on this plan |
|---|---|
| `c60ce363` (decode `--corr` shows the fit and the error) | Already assumed by W5. The cross-reference path still passes `None` for both units (`print_correlations`, `scale_check(xs, ys, None, None, method)`), and `--corr --json` still holds only `r` and `n`. Item 8 stands. |
| `3f117372` (`--stats` marks range violations) | `--stats` rows carry the same range warning as the default view. Items 1 and 3 add their figures to that row and keep the warning. |
| `3f1fced8` (each join reports its time offset and held rows) | Covers `correlate --against`, `hunt` and `investigate`. `decode --corr` and `align` do not print them. Item 9 prints the offset of an outlier pair as well. |
| `91eaf742`, `b6d8964a`, `fa6bea8e` (display zone, scope by instant, `timestamp` key) | W8 changes, see below. `--since` and `--until` are read in the display zone. `align --csv` and every `--json` row carry one `timestamp` with a `Z`. Items 9, 10 and 11 use that key and the helper in `render/clock.py`. |

Changes to findings:

- **W8, dates.** Closed. `investigate --events` prints a `date` heading per day. The remaining
  gap is the episode list, and `--dwell` still prints one median per signal.
- **W8, the wall clock.** `--events` and `--dwell` still measure a duration on the display
  zone's wall clock. Stage 3 of `plans/2026-11-30-utc-capture-clock.md` removes that. A new
  episode function must read instants (`epoch_s`) and not the wall clock, so it needs no change
  then.
- **W11, evidence.** `LAST_CYCLE_REMAINING_ENERGY_START` no longer exists in the profile. The
  gap remains. Only `scripts/gen/gen_autopid.py` (through `interop/autopid/v6.py`) checks the
  length, and nothing in `validate` imports that limit.
- **W5, W6, W7, W9, W10.** Unchanged. `align --csv` has the same shape, with a `timestamp`
  column in place of `time`.
- **Corpus.** The store holds 66 reads of `BMS:21F2` and 43 `--corr` pairs, where the
  measurements above say 64 and 41. The verification figures at the end may differ by that
  growth.

Items 8 and 9 are built. The other 12 are not started. Conflict risk with the open stage 3 of
the clock plan: item 10 only (`cli/args/scope.py`, the `investigate` episode code). Build it
after stage 3, or on top of the instants.

## Built

### Items 8 and 9: the error and the outliers of `decode --corr`

- **Item 8.** `print_correlations` takes the unit of a cross-signal reference (`ref_unit`, from
  `ref_unit_for`), so a signal in the same unit gets `|y-x| mean … max …`. `--corr --json`
  carries `fit` (`slope`, `intercept`) and `abs_error` (`mean`, `max`) beside `r` and `n`. The
  text view and `--json` read the same rows (`corr_rows` in `cli/commands/decode/calc.py`), so
  they cannot differ. `--json` now also applies `--corr-transform`, which it ignored before.
- **Item 9.** `--outliers [N]` (default 5) lists, for each signal, the N runs of pairs with the
  largest error: `|y-x|` in one unit, else the distance from the fitted line. A run is consecutive
  reads of one pair, so a frozen record counts once, with `×k reads`. A row has the time of the
  read in the display zone, both values, the error and `Δt`. `--json` has `outliers` per signal
  (`basis`, `runs`, `worst`) with `timestamp` in UTC.
- **The join of `--outliers` runs the other way.** `r` and `n` come from the reference's rows. A
  stale reference never forms a row there: VCU `21F2` shows 95.2 until it catches up, and its next
  row (40.5, 26 s after the BMS wrote it) pairs with the BMS record. `--outliers` therefore pairs
  each read of the PID with the reference as it stood then, a carried-forward value included, as
  `align` does with the first selector. `Δt` is the age of that value (1957 s in the case that
  motivated W6). The pairs behind `r` are unchanged, so no existing output moves.
- **Where the code is.** The pure pieces (`JoinedPair`, `Outlier`, `outlier_runs`,
  `largest_outliers`) sit in `analysis/fill.py`, beside `JoinTiming`, which is the other
  per-row diagnostic of a join. The joins and the rows are in `decode/calc.py`. A new module
  would have raised the parser-build module count (`parser_build_modules`).
- **Checked on the corpus of 2026-11-30.** `decode BMS:21F2 --corr VCU:21F2:VCU_21F2_SOC --param
  LAST_CYCLE_SOC_END --outliers 4` prints `|y-x| mean 0.062 max 0.5`, 19 runs of equal reads, and
  lists 2026-08-08 11:41:08 (95.2 against 40.5, error 54.7, Δt 1957 s), then 2026-11-28, 11-27 and
  11-26. The `|y-x|` figure of the row is from the reference's rows, so it does not include the
  54.7. That is the case for reading `--outliers` as well.
- **Limits.** The stale-reference pair shows only when `--fill` carries the reference forward
  (the default `auto` does for a `keep:changes` session). With `--fill none` the 2026-08-08 pair
  has no reference sample within `--join-tol` and is not listed. A `--corr-transform` other than
  `raw` takes the reference out of its unit, so the row then has no `|y-x|` and `--outliers`
  measures the distance from the fit. Without a shared unit and without a fit (a categorical
  `--method`), `--outliers` lists nothing.

## What worked

| Check | Command |
|---|---|
| Minimum and maximum of a signal inside a cycle | `decode BMS:2101 --stats --since … --until …` |
| Value at the start and at the end of a cycle | the same scope with `--first 1`, then `--last 1` |
| The distinct records of a frozen PID, with the time each first appears | `decode BMS:21F2 --compact --changes-only` |
| Agreement of two signals on different ECUs | `decode BMS:21F2 --corr VCU:21F2:VCU_21F2_SOC` |
| A table for anything else | `align A B --csv` |

## Findings (measured 2026-11-30)

| # | What | Evidence | Impact |
|---|---|---|---|
| W1 | An expression has no comparison operator, and `--stats` hides the parse error. | `decode BMS:2101 --last 3 --try "X=B09>80"` prints `Invalid character '>' at position 3`. The same candidate under `--stats` prints `» IN_40_50 (try): no value`. | A condition such as "SOC between 40 and 50 %" cannot be a candidate. Under `--stats` it reads like a signal with no data. |
| W2 | No command reports the time a signal spends in a band or at a value. `--stats` counts samples, and under `keep:changes` a sample count measures volatility. | The SOC bins of `21F2` are minutes per 10 % band. The check needed `align BMS:2101:SOC_BMS BMS:2101:BMS_MAIN_RELAY --csv` and an `awk` program (17.4, 13.3, 12.9, 13.6, 14.9, 26.8 min against the record's 17, 13, 12, 13, 14, 27). | The temperature bands and the SOC bins of this PID are all histogram signals of this kind. |
| W3 | `--stats` has no first value, last value or rise. The mean is a sample mean, not a time-weighted one. | A counter rise (`CUMULATIVE_ENERGY_DISCHARGED` 12392.9 to 12410.1 kWh) is read as max minus min, which is right only for a counter that never steps down. The start and end SOC need two more runs. Module temperature: sample mean 18.98 °C, time-weighted 19.02 °C. | Three runs per cycle where one would do. The mean drifts further when the poll rate changes inside the scope. |
| W4 | No integral over time, of a signal or of a product of two signals. | Energy charged: the record reads 1402 Wh. The integral of voltage × current gave 1408 Wh in Python. The built-in estimate is mean `BATTERY_POWER` × the `OPERATING_TIME` span, about 1.40 kWh. | The Ah counts (`LAST_CYCLE_AH_*`) fit an integral of the current truncated to whole amps. No command can test that, so they stay unverified. |
| W5 | `decode --corr` never prints the absolute error against a reference on another PID or ECU, and `--json` carries neither the fit nor the error. | `cli/commands/decode/analysis.py::print_correlations` calls `scale_check(xs, ys, None, None, method)` on the cross-reference path, so the unit test for `\|y-x\|` cannot pass. Both signals here are in %. Output: `r=+1.000 n=41 fit y=0.9993·x+0.11`. | Three record pairs differ by 0.2 to 0.5 %, and one pair by 54.7 % (W6). Nothing in the line shows it. The note of `LAST_CYCLE_SOC_END` first said "15 of 16" where 16 of 19 agree. |
| W6 | No view lists the joined pairs that disagree. | `align BMS:21F2:LAST_CYCLE_SOC_END VCU:21F2:VCU_21F2_SOC --csv` with an `awk` filter on the difference. It showed 40.5 against 95.2 at 2026-08-08 11:41:08: the BMS had written its new record and the VCU had not. | The outliers carry the finding. A person reads them from a CSV file. |
| W7 | A frozen record inflates `n`. `--changes-only` works only with `--compact`. | `decode BMS:21F2 --stats` reports `n=64` for 22 records, and `--corr` reports `n=41` for 19 distinct pairs. `decode BMS:21F2 --stats --changes-only` answers `--changes-only requires --compact`. `align` has no `--changes-only` at all. | Statistics and correlations weight a record by how often it was read. |
| W8 | No command turns "while signal X was 1" into a scope. `investigate --events --field` finds the edges, but it does not list episodes. | `investigate uds BMS 2101 --events --field BMS_MAIN_RELAY --date 2026-08-08` prints `11:41:07 1 → 0`, the relay opening that wrote the record, in 3 s. The rows now sit under a `date` heading per day, so the list over `--since 2026-08-08 --until 2026-08-11` is readable. A start edge is still a separate row from its end edge, and the 2026-08-10 charge shows `13:13:02 1 → 0` at a session start. `--dwell` gives one row per bit: `B14:0 sustained, 1 episode, median-on 3760.6 s` for 2026-08-10 (62.7 min, the record's 62), but `2 episodes, 11120 s` for 2026-08-08 (a median over a day, not a window). | The edge times give the window ends, so the six windows no longer need a table read. A person still types them into `--since` and `--until`, and a window that starts before the scope has no start edge. |
| W9 | `align` refuses one selector, and `signal` has no `--csv`. | `align BMS:2101:SOC_BMS --csv` answers `need at least two signals to align`. The run above added `BMS_MAIN_RELAY` as a second column only to get a table. | One signal over time cannot go to `awk` without a filler column or a JSON parser. |
| W10 | `captures uds --sessions` takes no query. | `captures uds BMS 21F2 --sessions` answers `--summary/--sessions/… do not take a QUERY argument`. | "Which sessions hold this PID" has no direct answer. |
| W11 | A signal name over the 31 bytes that WiCAN firmware v6 keeps passes `pids upsert-param` and `validate pids`. | A 33-byte name (`LAST_CYCLE_REMAINING_ENERGY_START`, since renamed) passed both. Only `scripts/gen/gen_autopid.py` refused it (`interop/autopid/v6.py`), and only for the file that includes unverified signals. Today only `wican/generate.py` imports that module. | The name is rejected at release time, or when someone verifies the signal. |
| W12 | No command tabulates one signal against the bands or values of another. `decode --discriminate` ranks which signal separates the groups; it does not print the counts. | HVAC pass of 2026-11-30: `HVAC:220100` B14 by bands of `BCM_AMBIENT_LIGHT` (0 in 1646 of 1650 dark rows), and `HVAC:2201A1` B37 by "DC link above 100 V" and "power above 0.05 kW". Both needed `align --csv` and `awk`. | A state code or a saturating sensor is judged by its table, not by `r`. |

## Why the pass used a script

No skill was loaded, and `docs/concepts/analysis-commands.md` was not read. After the first
`decode --json` export, a script was faster than reading the help of `align`, `signal` and
`investigate`. Three things made that easy:

- `AGENTS.md` said "not ad-hoc scripts" in one clause, in a section whose bullets are all about
  saving captures.
- The description of the `reverse-engineer-signal` skill spoke of discovering and decoding. A
  task worded "analyze and validate the signals of a PID" did not match it.
- No skill had a recipe for a check over a time window, so W1 to W4 looked like "no command
  fits" before any command was tried.

The documentation changes below address these three points. The findings above are the part
that needs code.

## Proposals

### 1. Statistics over a window (W2, W3, W4, W7)

1. **Add first, last and rise to `--stats`.** Print `first`, `last` and `last − first` next to
   `min` and `max`, and add them to `--json`.
2. **Add a time-weighted mode.** With `--time-weighted`, each sample counts for the time until
   the next one, capped at `--max-hold`. The mean becomes time-weighted, and a signal with few
   distinct values prints minutes per value where it prints `values: 17(n=159)` today.
3. **Add band occupancy.** `--bands 40,50,60` prints the minutes a signal spent in each band,
   with the same weighting. This is the direct check of a histogram signal.
4. **Add an integral.** `--integrate` prints the time integral of each selected signal over the
   scope, in unit·h. Together with a `--try` product (`P=V*I`) it gives Wh and Ah.
5. **Accept `--changes-only` with `--stats` and `--corr`**, and on `align`. Collapse successive
   equal payloads before the statistic, and print both counts (`n=22 of 64 reads`).

### 2. Expressions (W1)

6. **Show the parse error of a `--try` candidate under `--stats`**, as the table view does.
7. **Decide on comparisons.** A WiCAN expression has none, and a candidate must stay promotable.
   Item 3 covers the band case without them. If comparisons are added, restrict them to `--try`
   and refuse them in `--promote` and `pids upsert-param`.

### 3. Agreement of two signals (W5, W6)

8. **Pass the units on the cross-reference path** of `print_correlations`, so `|y-x| mean … max
   …` prints when both signals share a unit. Add the fit and the error to `--corr --json`.
   *Built.*
9. **Add `--outliers [N]` to `decode --corr`.** *Built.* List the N pairs with the largest
   `|y-x|` (or the largest residual from the fit when the units differ). Each line has the
   `timestamp` of the pair (through `render/clock.py` in the table, as `--json` key `timestamp`),
   both values and the time offset of the join, as `3f1fced8` does for `correlate --against`.

### 4. Scope and export (W8, W9, W10)

10. **Add `--while ECU:PID:SIGNAL=VALUE` to the scope flags** (`cli/args/scope.py`). It keeps
    the samples inside the episodes where the signal holds the value. With `--episodes` the
    command prints one row or one statistics block per episode. Reuse the episode code of
    `investigate --dwell`, which already pairs the edges, and read instants (`epoch_s`), not the
    display zone's wall clock. Build it after stage 3 of the capture-clock plan, which also
    edits `cli/args/scope.py`. Until then, give `--dwell` a per-episode list (start, end,
    duration) in the table and in `--json`, as it pairs the edges today and prints only their
    median. The dates on `--events` rows are built (`91eaf742`).
11. **Let `align` take one selector**, or give `signal` a `--csv` flag. Pick one.
12. **Let `captures uds --sessions` take a query** and list only the sessions that hold it.

### 5. Authoring (W11)

13. **Warn in `validate pids` and at `pids upsert-param`/`rename-param`** when a signal name is
    over the v6 limit, for every signal that can ship (verified or not). Reuse the limit in
    `interop/autopid/v6.py`.

### 6. Cross-tabulation (W12)

14. **Add a count table of one signal against another.** `decode ECU PID --param A --crosstab
    ECU:PID:B` prints the joined row count per pair of values. `--bands 60,120,200` (item 3)
    cuts a continuous signal into bands first.

## Documentation

Done with this plan:

- `AGENTS.md` → Prefer canair's built-in tooling: the rule now names offline analysis and the
  skill to load. A script over `--json` output is allowed only when no command can do the job.
  The Tools map lists `signal` and points at `docs/concepts/analysis-commands.md`.
- `reverse-engineer-signal` skill: the description names validating and auditing signals
  against captures. `verify-integrate.md` has the window recipe from "What worked", and
  `tool-cheatsheet.md` has its rows.
- `pid-cleanup` skill: points at that recipe.

To do with the code: each item above changes `--help`, so regenerate `docs/reference/cli/`.
Items 1 to 5 and 8 to 10 need a row in `docs/concepts/analysis-commands.md`, and the recipe in
`verify-integrate.md` shrinks to the new flags.

## Priorities

| Order | Items | Why |
|---|---|---|
| 1 | 8, 9 | Built (2026-11-30). A two-line fix and one flag. The gap already produced a wrong note. |
| 2 | 1, 5, 6 | Small, and they remove two of three runs per cycle and a misleading `n` |
| 3 | 2, 3, 4 | They make histogram and integral signals checkable with no export |
| 4 | 10 | The largest change, and the largest time saving per cycle. Its per-episode list is the small first step. It waits for stage 3 of the capture-clock plan |
| 5 | 11, 12, 13 | Convenience and an earlier warning |

## Non-goals

- No numerical dependency (`plans/2026-08-04-join-and-correlation-performance.md`).
- No change to the join defaults or to the forward-fill rule.
- No general scripting or query language in `--try`.
- Not the BMS `21F2` open bytes. They are in the research lead in `ecus/bms.yaml`.

## Verification

Each check uses the bundled profile and the corpus as of 2026-11-30 (66 reads of `BMS:21F2`).
A `--since` or `--until` without `Z` is read in the display zone (`display.timezone`, default
the system zone), as when the figures were measured. Counts that depend on the store may have
grown since.

- Items 1 and 2: `canair decode BMS:2101 --stats --since "2026-08-08 10:02:00" --until
  "2026-08-08 11:41:07.5" --param SOC_BMS CUMULATIVE_ENERGY_DISCHARGED` prints first 95, last
  40.5 and a rise of 17.2 kWh in one run.
- Item 3: the same scope with `--param SOC_BMS --bands 40,50,60,70,80,90` prints 17.4, 13.3,
  12.9, 13.6, 14.9 and 26.8 min.
- Item 4: `canair decode BMS:2101 --stats --integrate --since "2026-08-10 13:13:06" --until
  "2026-08-10 14:15:47" --param BATTERY_POWER` prints about −1.4 kWh.
- Item 5: `canair decode BMS:21F2 --stats --changes-only --param LAST_CYCLE_DURATION` reports 22
  records of 66 reads, the row count of `--compact --changes-only`.
- Items 8 and 9 (done 2026-11-30): `canair decode BMS:21F2 --corr VCU:21F2:VCU_21F2_SOC --param
  LAST_CYCLE_SOC_END --outliers 4` prints a `|y-x|` figure and lists 2026-08-08 11:41:08 (40.5
  against 95.2) and the three pairs of 2026-11-26 to 2026-11-28.
- Item 13: `canair validate pids` warns about a signal name of 32 bytes or more. Test it on a
  fixture profile, as the 33-byte name of the finding is gone from the bundled one.
