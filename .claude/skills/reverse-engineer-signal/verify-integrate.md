# Steps 9–10: Verify and integrate

Scope: confirming a decode against reality, marking off worked research leads, and
integrating/shipping the result.

### 9. Verify — confirm against reality

```bash
canair decode MCU 2102 --param MCU_MOTOR_RPM   # ranges for the one signal you're verifying
canair decode MCU 2102 --stats --unverified    # distribution; validation focus
canair coverage MCU 2102                       # any bytes still unmapped?
canair validate pids                           # schema + PCI-boundary checks

canair pids upsert-param MCU 2102 MCU_MOTOR_RPM "[S10:S11]" --verified  # promote
canair pids set-status MCU 2102 done --type decode                      # close the lead
```

Promote to `--verified` only under the `verified` rule in `SKILL.md` (real data from this
vehicle as proof).

### Verify against a time window (record and histogram signals)

Some signals describe a span of time: a record of the previous drive or charge cycle, a
histogram, a peak, a counter. The vehicle state at read time does not describe that span.
Compare the signal with live samples from inside the span, here with BMS `21F2` (the record)
and BMS `2101` (the live data):

```bash
# 1. The distinct records and the time each first appears (a frozen PID repeats its payload)
canair decode BMS:21F2 --compact --changes-only --param LAST_CYCLE_DURATION LAST_CYCLE_SOC_END

# 2. The window: when the gating signal (here the main relay) closed and opened. Scope one
#    day: the times print without a date. --dwell gives the median on-time per bit.
canair investigate uds BMS 2101 --events --field BMS_MAIN_RELAY --date 2026-08-08

# 3. Extremes inside the window; a counter's rise is max minus min
canair decode BMS:2101 --stats --since "2026-08-08 10:02:00" --until "2026-08-08 11:41:07.5" \
    --param MIN_CELL_VOLTAGE MAX_CELL_VOLTAGE BATTERY_POWER CUMULATIVE_ENERGY_DISCHARGED

# 4. The value at the start and at the end: the same scope with --first 1, then --last 1
canair decode BMS:2101 --first 1 --since … --until … --param SOC_BMS OPERATING_TIME

# 5. Agreement with the same quantity on another ECU: r, the fit, |y-x|, then the worst pairs
canair decode BMS:21F2 --corr VCU:21F2:VCU_21F2_SOC --param LAST_CYCLE_SOC_END --outliers 4

# 6. Time spent in a band: no command does it; export and sum the gaps between rows
canair align BMS:2101:SOC_BMS BMS:2101:BMS_MAIN_RELAY --since … --until … --csv | awk …
```

Limits to keep in mind (`plans/2026-11-30-analysis-window-checks.md`):

- `r` near 1 does not prove agreement. Read the `|y-x|` figure and `--outliers` before you write
  a count into a note. `--outliers` pairs each read of the PID with the reference value that
  `--fill` carries forward, so a reference that has not caught up shows as a pair with a large
  `Δt`. Keep the default `--fill auto`: `--fill none` hides that pair.
- A frozen record is read many times: `n` counts reads, not records. Count the records from
  step 1.
- `--stats` means are sample means, not time-weighted, and a `keep:changes` row count measures
  volatility.
- `--try` has no comparison operators, and there is no integral. State a claim that needs
  either as unverified.

### Always mark off a worked lead (do not leave it open)

**Every time you touch a `research:` lead you MUST update its status before moving on**
— one left `pending`/`captured` is re-surfaced by `canair research` and re-worked from
scratch, wasting effort and risking re-probing the car.

```bash
canair pids set-status <ECU> "<target>" done     --type decode  # decoded, a signal exists
canair pids set-status <ECU> "<target>" captured --type verify  # candidate awaiting live check
canair pids set-status <ECU> "<target>" nrc      --type scan    # probed, ECU said no / silent
```

Every outcome counts, not just success:

- **Decoded / verified → `done`** (a real `parameters:` entry exists, promoted to
  `verified` where the rule allows).
- **Candidate still needs a live check → keep it `captured`** (a `verify`-type item)
  with the shipping, unverified signal in place, noting exactly what to test. The live check
  itself is a proposal to the user, never something to run on your own.
- **"Nothing new to decode here" is also a result → `done`.** If analysis proves the
  unmapped bytes are constants/padding, counters, checksums or exact mirrors of a mapped
  signal, record that finding *with its evidence* in the lead's notes and close it — the
  negative result is the deliverable (e.g. MCU 2102 B52/B53 = counter/checksum, HVAC
  220100 FF-padding tail). A likely but unconfirmed mirror can still be mapped as a separate,
  unverified `ship: false` signal, with the candidate match and evidence in its notes. This
  records the hypothesis for coverage and future investigations without streaming a likely
  duplicate; keep the lead open with a verification follow-up if uncertainty remains. Do NOT
  silently drop the finding.
- **Only part done → keep it open with a follow-up**: update `notes`/`what_to_test` so
  the next pass starts where you stopped instead of re-deriving it.

The free-text fields have their own editors, so a lead never needs hand-editing:
`pids set-research-result`, `set-research-notes` and `set-research-capture-protocol`
(omit the text to clear the field). Correct a stale capture recipe the moment the
tooling it names changes.

Rule of thumb: after any analysis or capture session, run `canair research --ecu <ECU>`
and confirm no lead you touched still shows its old status.

### 10. Integrate

```bash
canair wican autopid write   # regenerate out/[<variant>/]autopid-v{4,6}.json
canair wican autopid diff    # compare to device (optional; talks to the device: approval first)
uv run pytest -q             # keep the suite green (always `uv run` from the repo root)
```

Then consider contributing the profile upstream with **`canair contribute`** (alias
`share`) — it opens the PR via `gh` and runs a PII pre-flight first. Load the
**`contributing-profiles`** skill first: it covers the scrubbing that gates the PR and
the quality bar a shared profile must clear. For the bundled car, also consider an
upstream wican-fw PR (repo link: `ioniq-reverse-engineering/part-numbers-and-references.md`).
