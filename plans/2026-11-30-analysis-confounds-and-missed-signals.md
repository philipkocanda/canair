# Analysis commands: confounds they create and signals they miss

Status: **proposed** (2026-11-30). Written from a blind rediscovery pass over
`profiles/hyundai-ioniq-ae-ev/`: about 60 offline analysis commands, each pointed at a signal the
profile already decodes, to see whether the command finds it. Read-only. No profile data changed
and nothing was sent to the car.

**Result.** The commands that take a good reference (`hunt --against`, `correlate --against`) find
the signal. The open-ended commands (`investigate`, `investigate --counters`, `hunt --physical`,
`correlate --find-mirrors`) rank confounded results first and miss signals the profile already
has. The pass also found defects in existing signal definitions that no command reports in one
place.

## Scope of the pass

- Corpus: 53 capture files, 436 sessions, 498,822 entries, 2026-04-14 to 2026-11-29.
- Commands: `investigate` (default, `--bits`, `--events`, `--dwell`, `--counters`,
  `--support-map`, sweep), `hunt` (`--against`, `--per-session`, `--physical`), `correlate`
  (bare, `--against`, `--bytes`, `--bits`, `--gate`, `--control`, `--lag-scan`, `--find-mirrors`,
  `--overlap`), `decode` (`--stats`, `--corr`, `--try`, `--discriminate`, `--find-mirrors`),
  `align`, `signal`, `coverage`, `research`.
- Timings were taken with several commands running in parallel. Treat them as upper bounds.
- **Not covered:** the broadcast-frame commands (`captures/can/` is empty in this profile),
  `decode --plot`, `search`, `captures --step`, and every live command. `--support-map` was run
  once and looked plausible, but its output was not checked against known signals.

## Scope and progress

- **Items 7 and 8 (the time base, finding C3) are not part of this plan.** They are handled
  separately. Item 16 and the checks that name the 2026-10-25 repeated hour depend on that work.
- **Done (2026-11-30):**

  | Items | What landed |
  |---|---|
  | 34 | The `investigate` anchor sweep shares one join per pair of clocks (`best_partners` in `analysis/corrmatrix.py`, `best_anchors` in `cli/commands/investigate/report.py`). The report is byte-identical to the old sweep for `MCU 2102` and `IGPM 22BC03` (`--all --bits`). |
  | 35 | `investigate` reads the store once and passes the rows on (`entries=` on `discover_signal_specs` and `load_signal_captures`). `--independent-of` still reads it again. |
  | 15 | `investigate` passes each anchor's unit and the profile's unit candidates to the unit guess. |
  | 1 | Anchors rank by a lower confidence bound on `\|r\|` (`effective_n`, `r_lower_bound` in `analysis/stats.py`). The sample count is cut for autocorrelation and capped by the constant stretches of either series. A pair with no evidence is dropped. |
  | 2 | Each hit shows `sessions a/b`: recordings that repeat the pooled `r` on their own (`session_agreement`). It is yellow below half. It is display only: it does not change the rank. |
  | 3 | Anchors that only rise or fall (`is_trend_only`, 95% of steps one way) are skipped, with a note on stderr. |
  | 4 (part) | A continuous byte is also read as signed. The better-evidenced reading wins and the row says `signed`. |
  | 5 | Two runners-up print under each byte (`also r=…`). |
  | 22 | `decode --stats` marks a range violation like the default view. |
  | 21 | `canair coverage --health` (a flag on `coverage`, with `--json` and the scope flags) lists per signal: `range`, `constant`, `session_level`, `monotonic`, `duplicate` and `signed`. The checks are in `analysis/signal_range.py`. `range` also reads captures that carry no time. `signed` names the partner that fits the signed reading better. |
  | 24 | Ioniq definitions fixed from that view: `AAF_VEHICLE_SPEED_MPH` is `S12` (r vs VCU speed 0.878 to 0.999). `VCU_VEHICLE_SPEED` min is -20, `EPS_SPEED_BAND` max is 4, and `EPS_STEERING_TORQUE` and `_ALT` take the full signed 16-bit and byte range. `ESC` steering angle, yaw and lateral acceleration stay flagged: one invalid frame (about 3276 deg) is documented in the notes. The prior 10× overdecode in VCU 21F2 climate power was corrected; 5F5 is compressor and 5F6 PTC heater by the Kona DBC. |
  | 14 | `sniff_unit` (moved to `analysis/physical/unit_guess.py`) turns the fit into a scale and an offset and compares those with each candidate. It names a round scale or offset when no candidate fits. It prints nothing under `\|r\|` 0.9, for a negative slope or after `--per-session`. `AAF 2181 B25` reads `raw-100`. |
  | 9 | `correlate --against` and `investigate` show `Δt` (median time offset) and `(N held)` per hit. `hunt` prints one `join:` line. `hunt` counts held rows in its thin-join warning (`join_timing` in `analysis/fill.py`). `--json` carries the figures. |
  | 6 | `edge_agreement` (`analysis/stats.py`): `investigate` anchors and `correlate --find-mirrors` print `edges 22/25` for two two-state signals. IGPM `B11:1` against `MCU_SWITCHING_ENABLE` reads 14/42. Real mirrors read 12/12 to 23/24. Display only: the rank and the mirror filter do not use it. |
  | 23 | `decode --corr` prints the fit `y=m·x+c` per row, and `\|y-x\|` mean and largest for two signals of one unit. |
  | 30 | `decode --discriminate` lists the six largest buckets and counts the rest. There is no `--json` for the full list. |
  | 31 | The `investigate` sweep counts every physical hit. |
  | 32 | `correlate` stops with `no ECU/PID matches 'NOPE' in scope` after discovery (10.7 s to 3.7 s). The store is still read once. |
  | 33 | A categorical method prints `V=` or `MI=`, unsigned (`format_coefficient`). |
  | 17 (note only) | The note under a constant-byte counter says the byte is unconfirmed width. |

- **Measured after the change** (run alone, offline): `MCU 2102 --all` 59 s to 20 s. `MCU 2102`
  `B18` anchors on `AAF:2180:AAF_MOTOR_TEMP` (r=0.999, n=4504) and `B10` on vehicle speed. No
  `SKM` n=35 anchor remains. `BMS 2101 --all` has no temperature byte on `CCM_LOG_COUNTER` or an
  odometer. It takes 37 s, down from about 100 s.
- **Not met:** the item 34 target of under 15 s. What is left is building the 641 anchor series
  (`extract_series`) and scope discovery.
- **Open after the change:**
  - Item 4 covers signed single bytes only. The 16-bit words (a signed high byte next to a low
    byte, `detect_words` pairs) are not tried.
  - `CCM_LOG_COUNTER` still anchors two cumulative-energy bytes. It is not strictly monotonic,
    so `is_trend_only` keeps it. Both rows show `sessions 0/1`.
  - `investigate can` ranks by the new score but does not skip trend-only anchors.
  - Item 6 is display only. A rank or a filter on the edge share needs more than the one pair of
    cases above.
  - `coverage --health` flags 105 constant signals, mostly flags that never set. It has no way to
    say that a constant is expected.
  - Item 17: a rule that dropped the extra low byte of `VCU 21F2` (it moves with every step of
    the odometer, and sits in 21 of the 23 rows where the three higher bytes move) also dropped
    the true low byte of the CLU odometer in `test_empty_report_names_the_useful_threshold`. No
    statistic of the bytes alone separates padding from a finer unit. The `VCU 21F2` check
    needs an external anchor (`CLU` odometer).
- **Not started:** items 10–13, 16, 18–20, 25–29 and 36. Items 7 and 8 are in
  `plans/2026-11-30-utc-capture-clock.md`, and item 16 follows them.

## Relation to earlier plans

- `plans/2026-11-20-analysis-tooling-friction.md` (proposed) holds three findings that this pass
  reproduced and widens: its F1 (`investigate` takes more than 100 s), F3 (`investigate` anchors
  at `r=±1.000` on a degenerate reference) and F4 (`--find-mirrors` clusters). Items C1, C7 and P1
  below add the cause and more cases. Implement them together.
- `plans/2026-08-04-join-and-correlation-performance.md` (done) gave `correlate` a join that is
  computed once per pair of clocks. It left the anchor joins of `investigate` alone because they
  were not the bottleneck then. P1 shows that they are now.
- `plans/2026-08-05-run-length-forward-fill-joins.md` (done) added forward fill as a fallback
  when no sample lies inside `--join-tol`. C5 is a reporting gap in that design, not a reversal.
- `plans/2026-08-07-monotonic-counter-detection.md` (done) built `investigate --counters`. M1 and
  M2 are about its acceptance gate and its choice between nested windows.
- `plans/2026-08-02-blind-tooling-stress-test.md` used the same method on eight signals and
  judged mainly `hunt`. This pass judges the commands that need no reference.

## Rediscovery results

| Test | Known answer | Result |
|---|---|---|
| `hunt MCU 2102 --against ESC:22C101:REAL_SPEED_KMH` | `B9 + S10*256` | Rank 1, r=0.999 |
| `hunt BMS 2101 --against BCM:22C011:BCM_12V_BUS_C011` | `B37/10` | Rank 1, r=0.997; rows 2 to 4 are the same byte in wider windows |
| `hunt MCU 2102 --against AAF:2180:AAF_MOTOR_TEMP` | `S18` | Rank 1, r=0.999 |
| `hunt BMS 2101 --against BMS:2105:SOC_DISP` | `B9/2` | Rank 1, r=1.000; rows 2 to 4 are the same byte in wider windows |
| `hunt AAF 2181 --against ESC:22C101:REAL_SPEED_KMH --state driving` | `B13` km/h, `B12` mph | Both found; `S12` fits, which exposed A1 |
| `hunt IGPM 22BC03 --against SKM:22B005:SKM_IGN1_INPUT` | bit `B11:5` | Byte `B11` only; `hunt` does not sweep bits |
| `correlate --against ESC:22C101:REAL_SPEED_KMH --bytes --state driving` | every speed copy | All found, each listed twice (signal and backing byte) |
| `investigate MCU 2102 --all` | temperatures match the AAF temperatures | 10 of 22 rows anchor on an SKM signal with n ≤ 35 |
| `investigate BMS 2101 --all` | – | 16 of 44 rows anchor on a log counter (n=281) or an odometer (n=127) |
| `investigate CLU 22B002 --counters` | odometer `[B12:B14]` | Found |
| `investigate BMS 2101 --counters` | 5 accumulators | 2 found, 3 verified ones missed |
| `hunt OBC 2101 --physical --state charging` | mains voltage `[B14:B15]/100` | Rank 21 of 41, behind 19 rows at "100% in-band" |
| `investigate IGPM 22BC03 --dwell --bits` | doors momentary, hood sustained | 17 of 18 bits "sustained" |

## Findings (measured 2026-11-30)

### C. Confounds the commands create or do not catch

| # | What | Evidence |
|---|---|---|
| C1 | `investigate` picks each byte's anchor by the highest `\|r\|` alone. Sample count, the number of distinct anchor values and a shared time trend play no part (`cli/commands/investigate/report.py`, `_best_anchor`). | MCU 2102 `B18` (motor temperature) gets `SKM:22B006:SKM_IGN2_RELAY_OUTPUT_V`, r=−0.987, n=35. `hunt` matches the same byte to `AAF:2180:AAF_MOTOR_TEMP` at r=0.999, n=4504. BMS 2101: 12 rows anchor on `CCM:22C350:CCM_LOG_COUNTER` (n=281) and 4 on `VCU:21F2:VCU_ODOMETER` (n=127). BMS 21F2 (59 captures): anchors at r=±1.000 with n=20 to 31. With `--min-n 2000` the small-n anchors go, but the cumulative bytes then anchor on `BCM:22C011:BCM_EVENT_COUNTER_C011` and `B36` (fan feedback) on `IGPM:22BC05:PASSENGER_SEAT_OCCUPIED`, r=0.786. |
| C2 | `investigate` reads every byte as one unsigned value (`analysis/cross_signal.py`, `build_byte_series`). A signed byte, or the high byte of a signed word, wraps to 255 and correlates badly. | MCU 2102 `B10` (high byte of the RPM): the best anchor reaches r=0.693, while `hunt` reads it as `S10` at r=0.998 against ESC speed. `B18` in C1 lost its real anchor for the same reason (the motor temperature goes below zero). AAF 2181 `B12`: best anchor `EPS_SPEED_BAND` at r=0.638, while `hunt` gives `S12` r=0.993 against ESC speed. |
| C3 | Capture timestamps are local wall-clock time with no offset (`captures/dates.py`, `entry_datetime`). The hour that daylight saving time repeats exists twice. | On 2026-10-25, 02:00 to 03:00 holds 228 BMS 2101 rows from two different hours. `OPERATING_TIME` alternates between two values 0.985 to 0.999 h apart: 90 down-steps, all in that hour. Every join in that hour pairs samples one hour apart. |
| C4 | Pooled `r` mixes the level difference between sessions with the variation inside a session. Only `--per-session` separates them, and it is opt-in. | `hunt MCU 2102` against motor temperature: the runners-up `S37` (r=−0.865) and `S19` (r=0.835) fall to 0.44 or less with `--per-session`, while the true byte stays at 0.945. |
| C5 | With `--fill auto`, a run-length row is carried to any later reference instant until the next stored row. `--join-tol` then no longer bounds the time offset of a row, and no hit reports the offset or the filled share. The thin-join warning of `hunt` ignores the fill (`cli/commands/hunt/uds.py`, `_warn_thin_reference_join`). | `hunt BMS 2101 --against MCU:2102:MCU_MOTOR_POWER --state driving --join-tol 0.5` returns n=1323. With `--fill none` the same join has 0 rows at 0.3 s, at most 14 at 1 s and 1711 at 5 s. The `--join-tol 1` run printed "joined at most 14 sample(s) … every candidate was dropped" above a table of hits with n=1327. |
| C6 | `stateF` is a raw F ratio. It grows with the sample count, so almost every byte looks significant, and the samples of one session are not independent. | BMS 2101: values from 1.2 to 394,567, and 38 of 44 bytes above 100. `decode HVAC 2201A2 --discriminate HVAC:220102:HVAC_HEAT_PUMP_ON --bytes`: 32 of the first 40 rows have F above 100. `decode IGPM 22BC03 --discriminate state` shows buckets such as `READY, SLEEP, PARKED` and `SLEEP, ACC, PARKED`. Which sessions produce them was not traced. |
| C7 | `correlate --find-mirrors --bits` and the bit anchors of `investigate` accept two signals that merely hold at the same times. | `IGPM:22BC05:LOW_BEAM_SWITCH == BCM:22B00A:BCM_ACC_ON_B00A`, κ=0.82. `IGPM 22BC03 B11:1` (driver seat belt) anchors on `MCU:2101:MCU_SWITCHING_ENABLE`, r=0.966. `DOOR_LOCK_RL` against `SKM_IGN1_INPUT`: 0.966. |
| C8 | The unit guess prints a scaling that its own slope contradicts (`analysis/cross_signal.py`, `sniff_unit`). It accepts a candidate when the mean residual is under 5% of the reference span. Data that is mostly zero, or centred by `--per-session`, passes every candidate. `investigate` also calls it without the reference unit and without the profile's candidates. | `slope≈0.0440 ⇒ raw×1.609 (mph→km/h)`, `slope≈27.5621 ⇒ raw/100`, `slope≈-0.0010 ⇒ raw/100`, `slope≈16.2375 ⇒ raw×0.02 (cell V)` on a current. It is silent on fits that are exact but not in the list: `y=0.9999·x+100.00` (raw−100) and `y=0.4915·x` (raw×2). |
| C9 | `--lag-scan` steps by the median sample gap of the reference and reports the best of 2N+1 lags with no value at lag 0 (`analysis/cross_signal.py`, `lag_scan`). | The step was 8.6 s. Reported lags were +8.6 s, −17.2 s and −25.8 s, too coarse to order a pedal and a speed. |
| C10 | `--per-session` removes the level, and the fitted slope then shrinks towards zero when the reference is noisy. | 12 V hunt: slope 9.75 pooled (the true scale is 10) and 3.73 with `--per-session`. The unit guess still printed `raw/10`. |

### M. Signals the discovery modes miss

| # | What | Evidence |
|---|---|---|
| M1 | The counter sweep accepts a window only when it has no down-step at all (`analysis/counters.py`, `find_counters`: the gate is `n_down == 0`). The evidence score in `mono_bits` already degrades gracefully, but the gate does not use that. | `investigate BMS 2101 --counters` finds 2 of 5 accumulators. It misses `CUMULATIVE_CURRENT_CHARGED`, `CUMULATIVE_ENERGY_CHARGED` and the full `OPERATING_TIME` (`[B57:B60]`; only `[B57:B58]` appears, as a "cycle counter"). Each has hundreds to thousands of up-steps and 90 down-steps, all from C3. |
| M2 | Between nested monotonic windows the sweep prefers the widest. A low byte that does not belong to the counter is kept as long as it never breaks monotonicity. The note "read the varying byte(s) alone for the real count" is wrong when the constant byte is the high byte. | `VCU 21F2`: reported `B14 \| (B15 << 8) \| (B17 << 16) \| (B18 << 24)`, 18,684,532 → 19,473,521. Without `B14` the same bytes read 72,986 → 76,068, which matches the CLU odometer (76,063 at the end). For the CLU odometer the constant byte is real magnitude (70,047 km needs it). |
| M3 | `hunt --physical` ranks by the share of samples in a band. The temperature band accepts most of a byte's range, so the share reaches 100% for unrelated bytes. Overlapping windows of one value fill several rows. | OBC 2101 while charging: 19 rows at 100%, 10 of them in the temperature band. The mains voltage (`/100·[B14:B15]`, median 224.2 V, 99%) is row 21. `[B22:B23]` and `B23` appear four times. |
| M4 | `hunt` with a binary reference sweeps bytes, not bits, and prints a linear fit and a unit guess for a bit-field byte. | `hunt IGPM 22BC03 --against SKM:22B005:SKM_IGN1_INPUT`: `B11 (u8)`, `fit y=95.77·x`, `raw/100`. The answer is `B11:5`. |
| M5 | Word detection (`analysis/triage.py`, `detect_words`) looks only for a near-constant byte beside a full-range byte. It reports pairs that span two signals and misses real signed words. | AAF 2181: `[B11:B12]` at score 1.00, where `B12` is a signal on its own. MCU 2102: `[B17:B18]` spans `MCU_MOTOR_CURRENT` and `MCU_MOTOR_TEMP`, and the RPM and torque words are absent. |

### A. Defects in existing signals, and no command that lists them

| # | What | Evidence |
|---|---|---|
| A1 | `AAF_VEHICLE_SPEED_MPH` is `B12` unsigned with `max: 160`. It reads up to 255. | `decode AAF 2181 --stats --try "S12_SIGNED:mph=S12"`: unsigned 0 to 255, signed −2 to 77. Against ESC speed: r=0.832 unsigned, 0.998 signed. The byte is probably signed for reverse (`VCU_VEHICLE_SPEED` also goes to −4.83 km/h). An "invalid" marker is the other reading. Not confirmed on the car. |
| A2 | Eight signals leave their declared `min`/`max` in the nine ECUs checked (AAF, BMS, MCU, VCU, OBC, HVAC, ESC, EPS, CLU). Two are verified. | `ESC STEERING_ANGLE` (verified): up to 3264 deg, max 600. `VCU_VEHICLE_SPEED` (verified): −4.83 km/h, min 0. Also `ESC LAT_ACCEL_RAW`, `ESC YAW_RATE_RAW` (62,215, max 2047), `EPS_STEERING_TORQUE`, `EPS_STEERING_TORQUE_ALT`, `EPS_SPEED_BAND`, and A1. BCM, IGPM, SKM and CCM were not checked. |
| A3 | Only the default `decode` view marks a range violation, one ECU per call. `decode --stats` prints the same min and max with no mark. No command lists the violations of a profile. | `decode AAF 2181 --param AAF_VEHICLE_SPEED_MPH` prints `⚠ > max(160)`. The `--stats` view of the same signal does not. |
| A4 | `decode --corr` prints `r` only. `r` does not change with scale or offset, so it cannot confirm an expression. | `--try "X=(B9 + S10*256)/64"` and the defined RPM both read r=0.999 against speed. Any divisor would. |

### O. Output that hides the answer

| # | What | Evidence |
|---|---|---|
| O1 | `hunt` repeats the winning byte in wider windows that add only constant neighbours. | 12 V: `B37`, `[B36:B37]`, `[B35:B37]` and a `u32 LE`, all r=0.997. State of charge: `B9`, `S7*256 + B9`, `S6*65536 + B7*256 + B9`, all r=1.000. |
| O2 | `correlate --bytes` lists a signal and its backing byte as two rows. | Against ESC speed, 10 of the first 23 rows are raw bytes that sit beside a named signal with the same `r`. |
| O3 | `--find-mirrors --bits` prints each mirror up to four times (bit and signal name on each side) and does not group signals that are all equal. | `correlate "IGPM BCM" --find-mirrors --bits`: 944 mirror lines, 263 of them naming an `IGN_ON` signal. |
| O4 | `investigate --events` prints a time with no date over a corpus of 225 days. A byte edge is labelled with the first signal mapped to that byte. The session note repeats on every row. | `B10 0x0a→0x00 [DOOR_DRV_OPEN]`: the bits that changed are `B10:1` and `B10:3`, the door locks. `align` has the same time-only column. |
| O5 | `--dwell` classes an episode as momentary only when it is shorter than twice the median poll gap. It pairs a rising edge with the next falling edge across session gaps. It prints "classes will read 'unknown'" above a table of classes. | `DOOR_PAS_OPEN` 13.5 s and `HIGH_BEAM` 4.8 s are "sustained". `HOOD_OPEN` has a median on-time of 271,741 s and `DOOR_LOCK_RR` 71,885 s. |
| O6 | `decode --discriminate state` prints every bucket mean on one line per signal. | Lines run past 500 characters with 15 or more buckets. |
| O7 | The `investigate` sweep prints `phys=12` for every PID, because the count is capped at the default top of the physical scan. | `investigate BMS`: six PIDs, six times `phys=12`. |
| O8 | A query that matches nothing ends in "no time-aligned signals found in scope" after the whole store is loaded. | `correlate uds NOPE`: 10.7 s. |
| O9 | A categorical method prints its value as a signed `r`. | `--method cramers_v` prints `r=+1.000`. |

### P. Speed

| # | What | Evidence |
|---|---|---|
| P1 | `investigate` joins every target byte against every anchor signal on its own. All bytes of the target share one clock, and all signals of one anchor PID share another. | MCU 2102: 22 bytes × 641 anchors = 14,102 joins, where 158 anchor PIDs need 158. Profile: `_best_anchor` is 62% of the run, split between `join_indices` and `pearson`. Wall time: 59 s (MCU 2102), 101 s (BMS 2101), 66 s (IGPM 22BC03 `--bits`), 63 s (BMS 21F2, 59 captures). |
| P2 | One `investigate` call loads the capture store three times. | `load_all_captures`: 3 calls, 14% of the profiled run. |
| P3 | `correlate --find-mirrors --bits` on two ECUs takes 109 s. | Same run as O3. Not profiled. |

## Proposals

### 1. Anchor ranking in `investigate` (C1, C2, C4, C7, C8; 2026-11-20 F3)

1. **Score an anchor by evidence, not by `|r|`.** Use a lower confidence bound on `r` from an
   effective sample count: the number of distinct anchor samples that the join used, reduced for
   autocorrelation. An anchor with 35 rows from two plateaus must lose to one with 4500 rows.
2. **Require the relation inside sessions.** Compute `r` per recording session and report how many
   sessions agree in sign and size. Show the pooled and the within-session value side by side in
   `investigate` and `hunt`, and mark a hit where they disagree. This is the C4 check made default.
3. **Drop anchors that carry only a trend.** An anchor that `analysis/counters.py` classes as a
   counter matches any drifting byte. Skip it, or rank it only on first differences.
4. **Test signed and word readings.** Give each byte the readings `hunt` already sweeps (at least
   `i8`, plus the 16-bit words that a defined signal or `detect_words` proposes) and keep the best.
   Share the candidate generation with `hunt_byte` instead of a second list.
5. **Show the top three anchors per byte**, so a co-occurring signal (seat belt and inverter
   enable) is seen beside the real partner.
6. **For a bit against a bit, score the edges.** Count the transitions of one that coincide,
   within the poll skew and in the same direction, with a transition of the other. Use this in the
   bit anchors and in `analysis/mirrors.py`. A mirror scores near 1. Two states that merely
   overlap score low.

### 2. Time base (C3, C5, C9)

7. **Store capture times on a UTC session clock.** Designed in
   `plans/2026-11-30-utc-capture-clock.md`: a session stores its start in UTC and each row its
   offset from that start. Local time exists only in displays and scope flags, and no time zone
   is stored.
8. **Convert the existing sessions.** The same plan holds the migration. It resolves the repeated
   hour from stored order: session 0 of `2026-10-25.json` has one backward step, from 02:59:54 to
   02:00:00. Until a profile is converted, `validate captures` names each session that spans a
   repeated hour. New recordings are no longer cut at midnight.
9. **Report the realised time offset.** Every hit of `hunt`, `correlate` and `investigate` shows
   the filled-row count (`CorrHit.n_filled` exists but only `--json` of `correlate` carries it)
   and the median time offset of its rows. Fix `_warn_thin_reference_join` in `hunt` so its
   ceiling includes filled rows.
10. **Give `--lag-scan` a time grid.** Step in seconds, print `r` at lag 0 beside the best lag,
    and report a lag only when it beats lag 0 by a stated margin.

### 3. State axis (C6)

11. **Report an effect size.** Replace or accompany `stateF` with the share of variance between
    groups (0 to 1). It does not grow with the sample count and can be compared between PIDs.
12. **Name the buckets that are unions.** Find which sessions yield buckets such as
    `READY, SLEEP, PARKED`. If they lack a `state_spans` timeline, exclude them from a state axis
    and print how many captures were left out.
13. **Add an edge view to `decode --discriminate`.** For each flip of the axis signal, compare
    the byte in a short window before and after. A byte that follows the axis changes at the
    flips. A byte that only differs between winter and summer sessions does not.

### 4. Unit guess (C8, C10)

14. **Derive the scaling from the fit.** Snap `1/slope` and `−intercept/slope` to round values
    (1, 2, 4, 5, 10, 100, 256 and their inverses; offsets 0, 40, 50, 100) and print the result
    only when both snap within a tolerance and `|r|` is high. Keep the profile's
    `unit_guess_candidates` as named labels for a snapped result. Print nothing after
    `--per-session`, where the slope is biased.
15. **Pass the reference unit and the profile candidates from `investigate`**, as `hunt` does.

### 5. Discovery modes (M1 to M5)

16. **Counters: tolerate rare down-steps.** Accept a window when the down-steps are a small
    fraction of the moving steps and `mono_bits` clears the threshold. Print the down-step count
    and the dates, which would have pointed straight at C3.
17. **Counters: choose between nested windows by step regularity**, not width. A window whose
    lowest byte makes the median step jump from about 1 to thousands is over-extended. Reword the
    constant-byte note: a constant high byte is unconfirmed width, not padding.
18. **`hunt --physical`: rank by how unlikely the hit is.** Weight the in-band share by the
    chance that an arbitrary byte lands in the band at that scaling, and by whether the value
    moves. Collapse overlapping windows of one value into one row.
19. **`hunt`: sweep bits for a binary or enum reference** and report agreement and edge
    coincidence (item 6) instead of a linear fit.
20. **Word detection: check the candidate.** Keep a pair only when the combined value is smoother
    than the low byte alone (carries from the low byte line up with steps of the high byte), and
    try the signed reading.

### 6. Signal audit (A1 to A4)

21. **A profile-wide health view of defined signals.** It lists, per signal: values outside
    `min`/`max`, a constant value, a value that only changes between sessions, a monotonic value
    that is not declared a counter, a duplicate of another signal, and a signed reading that fits
    its best partner better than the defined one. A view on `coverage` fits best, because
    `coverage` already audits definitions. A new command is the alternative. Decide before
    building. It must offer `--json`.
22. **Mark range violations in `decode --stats`** the way the default view does.
23. **A scale check beside `decode --corr`.** Against a reference in the same unit, print slope,
    intercept and the mean and maximum absolute error, so `/64` and `/60` can be told apart.
24. **Fix the definitions the pass found**, through `canair pids`, each with a capture as proof:
    `AAF_VEHICLE_SPEED_MPH` (A1) and the bounds or decodes in A2. `ESC STEERING_ANGLE` and
    `VCU_VEHICLE_SPEED` are verified, so check whether the bound or the decode is wrong before
    editing either.

### 7. Output (O1 to O9)

25. `hunt`: drop a wider hit whose extra bytes are constant in scope.
26. `correlate --bytes`: fold a signal and the byte that backs it into one row.
27. `--find-mirrors`: treat a bit and the signal defined on it as one node, and print groups of
    equal signals instead of pairs.
28. `--events` and `align`: print the date at each session change. Label a byte edge with the
    signals of the bits that changed. Print the session note once, as a header.
29. `--dwell`: split episodes at session boundaries, compute only from sessions that keep falling
    edges, print the spread of the durations, and use duration classes that separate seconds,
    minutes and hours.
30. `decode --discriminate`: cap the per-bucket list and move the full list to `--json`.
31. Sweep: print the real physical-hit count, or drop the column.
32. Fail before loading captures when a query matches no ECU or PID, and name the query.
33. Label a categorical coefficient `V=` or `MI=`, unsigned.

### 8. Speed (P1 to P3; 2026-11-20 F1)

34. **Reuse the bucketed join in `investigate`.** Join the target clock against each anchor clock
    once, and hoist the per-signal sums, as `analysis/corrmatrix.py` does for `correlate`. The
    numbers above suggest a factor of ten or more on the anchor step.
35. **Load the capture store once per command.** Pass the loaded captures from scope discovery to
    the series builders.
36. Profile `--find-mirrors --bits` after item 27. Grouping may remove most of the work.

## Priorities

| Order | Items | Why |
|---|---|---|
| 1 | 1 to 5 (anchor ranking), 15 | The ranking decides which byte a person reads next, and today it is often wrong |
| 2 | 7, 8, 16 | A repeated hour corrupts every join in it and hides three verified counters |
| 3 | 21, 22, 24 | Two verified signals break their own bounds and nothing reports it |
| 4 | 9, 14, 6 | Wrong or missing context on each hit: time offset, unit, co-occurrence |
| 5 | 34, 35 | A deep-dive of a minute or more blocks the loop; do it with 2026-11-20 F1 |
| 6 | the rest of sections 3, 5, 7 | Signal-to-noise of the secondary views |

## Non-goals

- No numerical dependency. `plans/2026-08-04-join-and-correlation-performance.md` set that
  boundary, and item 34 stays inside it.
- No change to the forward-fill rule itself. Item 9 reports what the fill did.
- No change to the `min_r`, `min_n` or `--join-tol` defaults.
- Not the `param` → `signal` identifier rename (`plans/2026-08-06-signal-naming-convention.md`).
- The broadcast-frame commands were not tested, so this plan proposes nothing for them. Items 4,
  6, 14 and 20 change shared analysis code that they use too: run their tests.

## Verification

Each check uses the bundled profile and the corpus as of 2026-11-29.

- Items 1 to 5: `canair investigate MCU 2102 --all` shows `AAF:2180:AAF_MOTOR_TEMP` as the anchor
  of `B18`, and no row has an anchor with fewer than 100 effective samples. `canair investigate
  BMS 2101 --all` shows no `CCM_LOG_COUNTER` or odometer anchor on a temperature byte.
- Items 7 and 8: the verification list of `plans/2026-11-30-utc-capture-clock.md`. In short,
  `OPERATING_TIME` has no down-step in `canair decode BMS 2101 --param OPERATING_TIME --json`,
  and an analysis gives the same result under two `TZ` settings.
- Item 9: `canair hunt BMS 2101 --against MCU:2102:MCU_MOTOR_POWER --state driving --join-tol 1`
  prints no "every candidate was dropped" warning above a table of hits, and each hit shows its
  filled share.
- Item 14: none of the four contradictory guesses in C8 is printed. AAF 2181 `B25` reads
  `raw−100`.
- Item 16: `canair investigate BMS 2101 --counters` lists all five accumulators.
- Item 17: `canair investigate VCU 21F2 --counters` reports the three-byte odometer.
- Item 18: `canair hunt OBC 2101 --physical --state charging` lists the mains voltage in the
  first five rows.
- Item 21: the health view lists the nine signals of A2 and flags `AAF_VEHICLE_SPEED_MPH` as
  better read signed.
- Item 29: `canair investigate IGPM 22BC03 --dwell --bits` puts the doors and the hood in
  different classes, and no on-time exceeds its session.
- Item 34: `canair investigate MCU 2102 --all` finishes in under 15 s with the same anchors as
  before the change, apart from those items 1 to 5 change on purpose. Land item 34 first, with an
  identical report, so the ranking changes are judged on their own.
- Every change that alters a command's output or flags updates `docs/` and regenerates
  `docs/reference/cli/`.
