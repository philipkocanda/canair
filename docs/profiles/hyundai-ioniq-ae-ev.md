# The bundled Hyundai Ioniq Electric (AE) profile

The repo's most developed profile, `hyundai-ioniq-ae-ev`, is the **worked reference example** for
the [bring-your-own-car](../bring-your-own-car/overview.md) journey. See
[Bundled profiles](index.md) for the full list of profiles that ship. The profile makes canair a
ready-to-use diagnostics toolkit for the **2017 Hyundai Ioniq Electric (28 kWh, `AE` platform)**.
You can read live battery, motor, charging, climate and body data over WiFi with no dealer tools.

Explore its electronic control units (ECUs), parameter identifiers (PIDs) and signals in the
[profile explorer](explorer.md). You can also browse it on GitHub:
[`profiles/hyundai-ioniq-ae-ev/`](https://github.com/philipkocanda/canair/tree/main/profiles/hyundai-ioniq-ae-ev).

Set it as your default profile once. Then every `canair` command below works without `--profile`:

```bash
canair profile use hyundai-ioniq-ae-ev --variant 28kwh   # or 38kwh — see below
```

## Two variants: the 28 kWh car and the 38 kWh facelift

| Variant | Built | State |
|---|---|---|
| `28kwh` | 2016 – 2019-05 | **Verified** on the author's 2017 car: everything below |
| `38kwh` | 2019-06 – 2022 | **Seed**: nothing verified on a real car yet |

The battery management of the facelift follows the Kona/e-Niro family. So its battery management
system (BMS) is a different [revision](../concepts/variants.md#ecu-revisions) of the ECU, named
`UDS`. This revision answers the Unified Diagnostic Services (UDS) pages `220101`/`220105`. The
`KWP` BMS of the 28 kWh car uses Keyword Protocol 2000 (KWP2000) and answers `2101`–`2105`.

The `UDS` pages come from the
[Kona profile](https://github.com/philipkocanda/canair/tree/main/profiles/hyundai-kona-os-ev).
They are all **unverified**. So the default (verified-only) AutoPID build ships none of them.
Every other ECU (the body, chassis and climate modules) is shared. canair assumes that these ECUs
behave the same on a facelift, but this is also unverified. With `--variant 38kwh`, canair reads
only the `uds` BMS pages.

**Own a 38 kWh Ioniq?** One recorded session confirms or refutes most of this:

```bash
canair profile use hyundai-ioniq-ae-ev --variant 38kwh
canair discover --save --label "38 kWh discovery"
canair identity BMS                       # names the BMS revision it matches
canair monitor BMS --save --label "38 kWh BMS"
```

Then [share it](../bring-your-own-car/08-share.md). The facelift becomes a profile of its own if
the discovery shows any of these:

- other ECU addresses
- a gateway in front of the on-board diagnostics (OBD-II) port
- body ECUs that do not answer the 28 kWh PIDs

This profile is also the best one to *study*. It shows what a mature profile looks like: verified
signals with sources, `research:` backlogs, IOControl actuators and scan logs. That is the shape
you are building toward for your own car.

!!! warning "Your car may differ"
    This profile was built and verified against **one vehicle**: a 2017 28 kWh Ioniq Electric from
    the Netherlands (NL) market. PIDs, byte layouts and available signals can differ across
    **model years and markets**. They can even differ between two cars of the same year that run
    different ECU firmware. Treat the profile as a strong starting point, not a guarantee. If a
    value looks wrong on your car, verify it again against your own captures (see
    [Define & verify](../bring-your-own-car/07-define-and-verify.md)).
    Check the part number and firmware of an ECU with `canair identity <ECU>`.

## At a glance

| | |
|---|---|
| Vehicle | 2017 Hyundai Ioniq Electric, 28 kWh, `AE` platform (NL market) |
{{ profile_stats_rows("hyundai-ioniq-ae-ev") }}

> The build computes these numbers from the `ecus/` files of the profile whenever it builds this
> site. It counts them the same way as `canair validate pids --stats` and `canair research`.

## What it decodes

- **Battery (BMS)** — state of charge, pack voltage, current and power, **all 96 individual cell
  voltages**, module temperatures and state of health.
- **Motor & drive (MCU / VCU)** — gear, motor RPM and torque, high-voltage (HV) and 12 V voltages,
  coolant temperature and vehicle speed.
- **Chassis (ESC / EPS)** — vehicle speed, **individual wheel speeds** (front left, front right,
  rear left and rear right: FL/FR/RL/RR, from the ESC) and the steering angle. canair reads the
  steering angle independently on both the ESC and the EPS.
- **Charging (BMS / OBC / IGPM)** — alternating current (AC) and direct current (DC) charging state
  (Combined Charging System (CCS) for DC), AC input and pilot values, and the charge-port lock. The
  charge control module (CCM) handles power line communication (PLC) for DC fast charging. canair
  identifies the CCM on the bus, but it exposes no live data.
- **Climate & body (HVAC / BCM / IGPM)** — climate state (heating, ventilation and air
  conditioning (HVAC)), tyre pressures and temperatures (tire pressure monitoring system (TPMS)),
  and body controls (locks, trunk, lights, indicators).

The HVAC UDS pages expose cabin, ambient and duct temperatures, setpoint and heat demand, blower
feedback, and separate PTC and heat-pump/compressor signals. `220100` also carries the feedback
voltages of the door actuators (5 V over 255 counts). The driver and passenger mode doors and the
intake door are verified against a narrated mode cycle and the shop manual's voltage table. The
temperature door, the defrost door and a photo-sensor candidate (`220100` B14) are unverified.
`220100` B34 is the cabin relative humidity in %, read from the auto defogging sensor; it reads 0
while the blower is off. Its evidence is outdoor weather at cold-soak starts, the A/C start and
the blower power draw, and it awaits a breath test or an in-cabin hygrometer. `2201A0` B21/B23 and
the thermal node at `2201A2` B43 stay undecoded; none is a verified preconditioning-on signal. The
VCU departure schedule is broadcast on P-CAN `0x57A`, not copied into an HVAC UDS PID.

`2201A0` B55 is a candidate driver-only state: it changed from 0 to 0x0B during the narrated
2026-07-26 driver-only toggle while the passenger door moved to its driver-only position, then
returned to 0 on exit. It appears in one episode only, so it remains unverified and off-device;
no button or LED meaning is confirmed.

`2201A0` B53 is a coarse airflow-mode code candidate (10/20), strongly associated with the
`220100` mode-door feedback but not a one-to-one code for every outlet combination. B49 and B35,
along with B25 and B58:B59, are unverified control-state leads. B35=0xFF repeatedly coincides with
the windshield-defrost actuator positions, while 0xFD appeared with the vent position during a
drive. The low B35 codes are not mapped one-to-one, and 0xFF appears in both manual-front and
preconditioning/heating contexts; it is not yet a confirmed button or ADS indicator.

`2201A1` carries unverified compressor candidates: commanded and measured speed, a state code (no
HV, standby, running) and a temperature. `220100` B42 tracks compressor-power presence during both
A/C cooling and heat-pump heating, but stays off during a PTC-only interval. `2201A3` carries the
duct and refrigerant-line temperatures in 0.1 °C, and these stay live with the climate off, where
most of `2201A0` to `2201A2` holds its last value. Companion-page status, temperature and power
mirrors are retained as unverified, non-shipping entries to close byte gaps without duplicating
live signals.

The VCU's previous-cycle `21F2` record includes mean-power and integrated-energy signals for the
compressor (`0x5F5`) and PTC heater (`0x5F6`). The component mapping comes from the reverse-engineered
Kona DBC; the Ioniq's `0x5F5` mean closely matches HVAC compressor power in a 2026-11-28 cycle.
The `0x5F6` PTC attribution has no same-cycle Ioniq PTC-only `21F2` or raw CAN check, so both
definitions remain unverified. Firmware multiplies each 10-bit input by 10 before averaging and
integrating, so the stored means are already watts and sums convert to Wh as `sum * 11 / 360000`.
Earlier profile expressions applied that factor twice.

The BMS previous-cycle `21F2` record is written when the main relay opens. Its duration, start and
end SOC, SOC bins from 40 %, cell and pack voltage extremes, peak powers and energy in and out are
verified cycle by cycle against live `2101` data. The Ah counts (B119, B122), the energy-left
pair, the average inlet temperature, the temperature bands and the B117 cycle class stay
unverified.

The P-CAN AAF11 frame (`0x584`) now has unverified flap, mode, warning and request signals from
the MIT-licensed Hyundai CAN DBC. No P-CAN capture from this car has confirmed them.

The AAF thermal-mode candidate's value `7` is not a charging indicator: it also appears with the
car unplugged. Its meaning remains unknown.

## IG3 baseline capture

For the 28 kWh car, `@ig3` combines the body, battery and charger pages with VCU, MCU and AAF
temperature pages, the HVAC temperature pages (`220100`, `220102`) and the BMS, VCU and MCU
previous-session `21F2` pages. It is useful for a parked, ignition-off baseline while IG3 is
already powered:

```bash
canair monitor @ig3 --save --label "IG3 baseline" --state IG3
```

The group does not itself turn on IG3. The three large `21F2` pages are retried every
`--interval` until each has one positive reply, then retained without another read. The retry
continues while the ECU is still asleep, so you can start the monitor before IG3 is on. This
also applies when monitoring those PIDs outside `@ig3`. Each new saved segment and each reconnect
reads them once more, so every capture holds its own copy and a record that changed while the
car slept is picked up. The broad IGPM and BCM selectors lengthen the poll cycle (about 5 s per
poll). When timing a transition matters, use a small group instead:

| Group | Members | Use it for |
|---|---|---|
| `@power` | VCU `2101`, IGPM `22BC03`, `22BC07` | Power-mode and IG3 edges |
| `@gear` | VCU `2101`, ESC `22C101` | Gear-selector shifts |
| `@steering` | EPS `220101`, ESC `22C101` | Steering torque, assist and yaw |
| `@charge-control` | OBC `2101`, `2102`, VCU `2101`, BMS `2101`, IGPM `22BC07` | AC charge start, stop and current setting |

IG3 with the HV main relay open runs every IG3 ECU from the 12 V battery, because the LDC (the
DC-DC converter that charges it) does not run. At -3 °C on 2026-11-27 the 12 V fell from 11.69 V
to 11.17 V over about 20 minutes of IG3 wakes. Keep these sessions short when the 12 V is low.

## IOControl actuators

Never send `0x30` to the OBC. On the OBC, `0x30` is the factory sensor calibration, and it drives
the power stage. See the OBC research entries in `canair research`.

The profile defines IOControl data identifiers (DIDs) (UDS `0x2F`) for hardware that you can
toggle from the CLI: lights, horn, locks, charge-cable lock, mirrors, wipers and seat motors. The
[At a glance](#at-a-glance) table gives the count.
The IGPM actuators release when the diagnostic session ends. They work from deep sleep with
`--wake`. Other actuators differ. For example, the power-seat motors run until told to stop. Read
the notes of an actuator before you drive it.

The KWP2000 ECUs (BMS, VCU, MCU, OBC, AAF, EWP) have no actuators defined yet. Nobody knows which
`0x30` request hands each output back. `canair io` refuses to switch a `0x30` actuator on without
such a request.

```bash
canair io IGPM          # interactive actuator TUI
canair io IGPM --did BC01  # e.g. low beam (held until Ctrl+C)
canair monitor IGPM:BC03 --actuate IGPM   # switch outputs while you watch IGPM 22BC03
```

> Actuation asks you to confirm first, and you can reverse it. It *does* drive real hardware.
> See [Safety](../concepts/safety.md).

## ECUs on the bus

The [At a glance](#at-a-glance) table gives the number of registered ECUs. The most decoded are:

| ECU | TX | Role |
|-----|----|------|
| BMS | 0x7E4 | Battery Management System |
| MCU | 0x7E3 | Motor Control Unit (inverter) |
| VCU | 0x7E2 | Vehicle Control Unit |
| OBC | 0x7E5 | On-Board Charger |
| ESC | 0x7D1 | Electronic Stability Control (wheel speeds) |
| EPS | 0x7D4 | Electric Power Steering |
| IGPM | 0x770 | Integrated Gateway & Power Module (body, IOControl) |
| BCM | 0x7A0 | Body Control Module / TPMS |
| HVAC | 0x7B3 | Climate control |
| CLU | 0x7C6 | Cluster / instrument panel (odometer) |

The MCU and VCU also share private **H-CAN**, probably the EPCU bench link called CCP-CAN. It is
not connected to the IGPM or OBD-II port. The 2017 US EV diagrams show the BMS on P-CAN, not H-CAN,
and bring H-CAN out to the E01 multipurpose check connector. EU wiring is unconfirmed. Its
500 kbit/s speed is inferred from the MCU firmware's identical H-CAN and P-CAN timing, not measured.

The profile also registers AAF, ADM, AMP, AVN, BSD-L/R, CCM, DDM, EDR, EPB, EWP, GSA, MFC, PSM,
RCAM, SCC, SKM, SRS, VESS and WPC. EDR (0x7F1) is probably the airbag unit's second diagnostic
address. List all ECUs with:

```bash
canair ecu               # every ECU + PID, verified-signal and capture counts
canair ecu BMS           # one ECU's identity + per-PID breakdown
```

## Exploring the profile

canair can query everything that the profile knows. You do not need to read the YAML by hand:

```bash
canair read BMS:2101         # read + decode the battery PID (live car)
canair decode BMS 2101 --stats  # value ranges from captures (offline)
canair coverage               # what's still undecoded
canair research --summary     # the open RE backlog
```

The source of truth is
[`profiles/hyundai-ioniq-ae-ev/ecus/`](https://github.com/philipkocanda/canair/tree/main/profiles/hyundai-ioniq-ae-ev/ecus).
It holds one file per ECU. Each file carries the identity, scan log, diagnostic trouble code (DTC)
meanings, PIDs, signals and research leads of that ECU. See [Profiles](../concepts/profiles.md) for
the bundle layout.

## A note on the hardware quirks

Ioniq ECUs drop to a low-power state when idle. So the **first** diagnostic request after a pause
is slow and can even time out. Retry once before you conclude that a PID or ECU is dead.

The OBD-II port is also gateway-isolated. ECUs answer request/response, but there is almost no
unsolicited broadcast traffic to sniff passively. `profiles/hyundai-ioniq-ae-ev/profile.yaml`
records these quirks.

## Sources & attribution

This profile builds on the work of the wider Hyundai/Kia EV reverse-engineering community. We
seeded, cross-checked or corrected many signals against the public sources below. Thank you to
their authors. Cross-vehicle sheets often differ by a byte or two, so we validated everything
again against the actual car (see [Define & verify](../bring-your-own-car/07-define-and-verify.md)).

- [uhi22/Ioniq28Investigations](https://github.com/uhi22/Ioniq28Investigations)
  — detailed investigations of the same 28 kWh Ioniq Electric.
- [Hyundai Ioniq EV PID spreadsheet](https://docs.google.com/spreadsheets/d/1eT2R8hmsD1hC__9LtnkZ3eDjLcdib9JR-3Myc97jy8M)
  — community PID reference.
- [Hyundai Ioniq EV PID spreadsheet (2)](https://docs.google.com/spreadsheets/d/1YYlZ-IcTQlz-LzaYkHO-7a4SFM8QYs2BGNXiSU5_EwI/edit)
  — another community PID reference.
- [JejuSoul/OBD-PIDs-for-HKMC-EVs — Ioniq EV 28 kWh VMCU CSV](https://github.com/JejuSoul/OBD-PIDs-for-HKMC-EVs/blob/master/Ioniq%20EV%20-%2028kWh/extendedpids/Hyundai_Ioniq_EV_VMCU_data.csv)
  — VMCU/VCU extended-PID definitions for this exact car.
- [JejuSoul/OBD-PIDs-for-HKMC-EVs — Kia Soul EV 27 kWh](https://github.com/JejuSoul/OBD-PIDs-for-HKMC-EVs/tree/master/Soul%20EV%20-%2027kWh/extendedpids)
  — a close cousin. Note the ~1-byte offset against the Ioniq.
- [projectgus/kona-ev-dbc — Diagnostics.md](https://raw.githubusercontent.com/projectgus/kona-ev-dbc/main/Diagnostics.md)
  — Kona EV diagnostics. It is a useful cross-reference for shared HKMC modules.
- [abstractionnl/wican-esphome — wican-ioniq.yaml](https://github.com/abstractionnl/wican-esphome/blob/main/wican-ioniq.yaml)
  — an ESPHome/WiCAN Ioniq PID config.

If your work is referenced here and you want different attribution, or you see a decode that
traces back to a source that is not listed, please
[open a pull request or issue](https://github.com/philipkocanda/canair). See
[Contributing](../contributing/index.md).
