---
# Paths are relative to the repository root. The manuals are local-only (references/ is a separate
# private repository): they hold the manufacturer's text. See "Provenance".
title: "HVAC (DATC) findings: sensors, actuators, heat pump, and what the captures add"
subject: >-
  The 2017 Ioniq Electric's heater and A/C control unit (DATC, UDS 0x7B3, part 97250-G7060): what
  Hyundai's US service manual and wiring manual say about its sensors, actuators, heat pump, PTC
  heater and electric compressor, which 220100, 220102 and 2201A0-2201A3 bytes each item maps to,
  and what the 2026-04 to 2026-11 captures, outdoor weather and the 12 V power draw add
created: 2026-11-30
updated: 2026-11-30
status: active
verification: >-
  Manual facts are quoted or tabulated from the offline shop manual and wiring manual, and from
  the mirrored EV diagnosis pages. Data findings come from the stored captures (5,057 HVAC 220100
  rows, 2026-04-17 to 2026-11-30) through canair's analysis commands, plus outdoor weather
  (open-meteo archive, a point near De Bilt, whose temperature tracks the car's ambient sensor at
  r=0.978). The mode-door, passenger-door and intake-door mappings are confirmed against a narrated
  mode cycle. Everything marked "candidate" or "hypothesis" is not verified on the car. Nothing
  here was sent to the car.
sections:
  - section: "1"
    status: open
    note: Source, market and how far to trust the manuals (US wiring and R-134a text; the EU car).
  - section: "2"
    status: integrated
    date: 2026-11-30
    note: >-
      The CAN layout (DATC on P-CAN, compressor and PTC on a separate Climate CAN) is in the ECU
      notes of hvac.yaml, which already carried it as unconfirmed.
    target: profiles/hyundai-ioniq-ae-ev/ecus/hvac.yaml
  - section: "3-4"
    status: integrated
    date: 2026-11-30
    note: >-
      The door feedbacks of 220100 (B15, B17, B20, B22, B35) are signals in volts, three of them
      verified. HVAC_HUMIDITY (B34) and HVAC_PHOTO_SENSOR (B14) are candidates. Which duct sensor
      is vent and which is floor, and which refrigerant-line sensor is RTS 1, stay open.
    target: profiles/hyundai-ioniq-ae-ev/ecus/hvac.yaml
  - section: "5"
    status: integrated
    date: 2026-11-30
    note: >-
      The compressor signals of 2201A1 (speed command, speed, state, temperature, DC-link voltage)
      and the live 0.1 degC temperatures of 2201A3 are signals, all unverified.
    target: profiles/hyundai-ioniq-ae-ev/ecus/hvac.yaml
  - section: "6"
    status: open
    note: >-
      The humidity evidence, and the breath test that would verify it. The capture recipe is in
      the research entry of hvac.yaml.
  - section: "8"
    status: open
    note: >-
      Hypothesis: the 14 IOControl DIDs F011-F018 and F022-F027 are the actuators of the manual's
      actuation-test list. Untested, and any test actuates the car.
  - section: "9"
    status: open
    note: Open questions, each with the capture or check that would settle it.
relations:
  related:
    - path: profiles/hyundai-ioniq-ae-ev/ecus/hvac.yaml
    - path: profiles/hyundai-ioniq-ae-ev/ecus/aaf.yaml
    - path: profiles/hyundai-ioniq-ae-ev/research/VCU_FIRMWARE_FINDINGS.md
    - path: profiles/hyundai-ioniq-ae-ev/research/DTC_MEANINGS_FINDINGS.md
    - path: docs/profiles/hyundai-ioniq-ae-ev.md
sources:
  - name: >-
      Hyundai 2017 Ioniq Electric (AE EV, 88 kW) service manual, Heating, Ventilation and Air
      Conditioning chapter
    kind: factory service manual, local offline copy; copyright Hyundai
    url: references/manuals/Ioniq_2017_US/shop_manual
  - name: Hyundai 2017 Ioniq Electric wiring manual, sheet SD971 (heater and A/C control)
    kind: factory electrical troubleshooting manual, local offline copy; copyright Hyundai
    url: references/manuals/Ioniq_2017_US/etm
  - name: Hyundai 2017 Ioniq Electric, Air Conditioning System Diagnosis (EV) DTC pages
    kind: factory service manual, mirrored by a third party, local copy
    url: references/manuals/lemon-manuals
  - name: Ioniq Electric owner's manual text (driver only, auto defog)
    kind: owner's manual, local copy
    url: references/igpm-research/service/ioniq_ev_om.txt
  - name: open-meteo historical weather archive
    kind: public weather reanalysis, hourly, 2 m temperature and relative humidity
    url: https://archive-api.open-meteo.com/v1/archive
---

# HVAC (DATC) findings

## 1. Source and trust

- The manuals are the **US-market** 2017 Ioniq Electric. The unit and its parts are the same
  family as the EU car's, but the text has US leftovers. The manual names the refrigerant
  **R-134a** (specification table and the pressure-transducer page). **The owner reads R1234yf on
  the label under the bonnet of this car**, and the pressure data agrees (section 6.4). Read every
  refrigerant remark of the manual as R1234yf here.
- The manual has copy-paste leftovers from combustion cars (an "Engine ECU", a "Magnetic Clutch"
  and an "Engine Coolant Amount" in some pages), and typos. Section 10 lists them.
- The dealer-tool "Sensor Data" screenshot is one generic image reused on eight pages. It lists
  items this car does not have (a passenger air-mix door, an engine coolant sensor). Treat the
  list in section 7 as the shape of the tool, not as this unit's list.
- Fail-safe values and voltages are the manual's. None was seen on the car (section 3).

## 2. System layout

| Item | Fact | Source |
|---|---|---|
| Unit | "Heater & A/C Control Unit (DATC)", also "FATC". Connectors M03-A (40 pins) and M03-B (32 pins) | wiring sheet SD971, shop manual |
| Buses | P-CAN High and Low on connector pins 33 and 34, **Climate CAN** High and Low on 35 and 36 | shop manual, DATC connector page |
| Climate CAN | Joins the DATC, the electric compressor and the PTC heater. 120 ohm termination measured across compressor pins 2 and 5 | shop manual, compressor pages |
| P-CAN inputs | Vehicle speed, and messages from the MCU, VCU, BMS and OBC (self-diagnosis codes 96-99) | shop manual, self-diagnosis table |
| Power | Battery, ignition 2 (the ON line) and IG3. No ACC feed (the unit does not answer in ACC) | wiring sheet, scan log |
| VCU role | "A/C Load Control: sends final FATC allowed power by using the battery information and FATC requested power data" | shop manual, VCU pages |
| OBC role | "Control cooperation with another system controller for scheduled/charging A/C" | shop manual, OBC pages |

The compressor and PTC are not reachable by UDS from canair. Everything they report reaches
canair through the DATC pages 2201A1 to 2201A3.

## 3. Sensors and the bytes that carry them

| Sensor | Where and what | DATC pin | Profile byte | State |
|---|---|---|---|---|
| In-car | Aspirated NTC, built into the unit. kohm: 285 at -20 C, 97 at 0, 37 at 20, 15.9 at 40 | internal | 220100 B11 `HVAC_INTERIOR_TEMP` | verified |
| Ambient | NTC on the front of the condenser. kohm: 480 at -30 C, 95.1 at 0, 37.3 at 20, 10.95 at 50 | A9 | 220100 B12 `HVAC_AAT` | verified |
| Evaporator | NTC in the evaporator core, for freeze protection. 2.40 V at 0 C, 1.44 V at 20, 0.81 V at 40 | A8 | 220100 B13 `HVAC_EVAPORATOR_TEMP` | verified |
| Duct, vent and floor | Two NTCs in the heater unit, driver side. 3.28 V at 0 C, 1.61 V at 30, 0.87 V at 50 | B21, B22 | 220100 B36, B37 (`HVAC_DUCT_TEMP_1`, `_2`) | which is which is open |
| Photo (sun load) | Photodiode in the middle of the defrost nozzle, shared with auto light. No table | A24 | 220100 B14 `HVAC_PHOTO_SENSOR` | candidate |
| Auto defogging (ADS) | Humidity sensor on the windscreen. 1.59 V at 30 % RH, 2.45 V at 50, 3.32 V at 70, 4.19 V at 90; the duty rate in % equals the humidity | B12 | 220100 B34 `HVAC_HUMIDITY` | candidate, strong |
| A/C pressure (APT) | High-side line. V = 0.00878835 x psig + 0.37081 | A30 | 220102 B19 `HVAC_REFRIGERANT_PRESSURE` | verified |
| Refrigerant temperature (RTS) 1 and 2 | Heat pump only, in the engine-room refrigerant lines. Same NTC curve for both: 30 kohm at 0 C, 13.0 at 20, 4.4 at 50, 1.0 at 100 | B13, B14 | 220102 B10, B11 (`HVAC_HEAT_EXCHANGER_TEMP`, `_2`) | probable, unproven |

Notes:

- The profile's refrigerant pressure is in 0.2 kgf/cm2 counts. The AAF carries the same value in
  2 psi counts (B19 = 1.42 x AAF B17). The manual specifies the APT in psig, which fits.
- `HVAC_HEAT_EXCHANGER_TEMP` (220102 B10) equals the saturation temperature of the refrigerant at
  `HVAC_REFRIGERANT_PRESSURE` in heat-pump mode (median difference 0.3 C). That is a line
  temperature behind the compressor, the position the manual gives for an RTS on the high side.
  The identity of RTS 1 and RTS 2 stays unproven. 2201A3 carries both in 0.1 C.
- **Fail-safe substitutes** (manual): in-car 25 C, ambient 20 C, evaporator -2 C, humidity 0 %,
  RTS 1 80 C, RTS 2 10 C. Every analog input faults at 0.1 V or less, or 4.9 V or more, for
  0.3 s. The data holds no run of these exact values together with a fault, so none was seen. The
  humidity byte reads 0 for another reason (section 6.1), which is a coincidence with the
  substitute value, not proof of a fault.
- The manual calls the photo sensor a "daylight sensor" that combines the photo sensor and auto
  light functions in one photovoltaic diode. The BCM's `BCM_AMBIENT_LIGHT` may read the same part.
  That signal reads 0 in daylight in some sessions.

## 4. Actuators and their feedback voltages

All five potentiometers share the 5 V sensor reference. The page 220100 carries the feedback as
one byte, 5 V over 255 counts (0.0196 V per count), in the same order as the dealer tool's list.

| Actuator | Manual, position to voltage | Seen on the car | Byte |
|---|---|---|---|
| Temperature (air mix), one for the whole car | maximum cooling 0.3 V, maximum heating 4.7 V | 0.31 V in A/C cooling and at a 15 C set point, 4.6-4.7 V at 24-30 C set points | B15 |
| Driver mode | vent 0.3, bi-level 1.4, floor 2.5, mix 3.6, defrost 4.7 V | 0.31 face, 1.43 face and legs, 2.49 legs, 3.59 legs and windshield (narrated 2026-07-26) | B17 |
| Passenger mode | the same five values in dual mode; **4.7 V in every mode with DRIVER ONLY** | 1.43 to 4.70 V at driver-only on, back at off, with the driver door steady at 1.37 V | B20 |
| Intake | fresh 0.3 V, recirculation 4.7 V | 0.31 to 4.70 V at recirculation on (narrated) | B22 |
| Auto defogging (defrost door) | **inverted**: closed (vent, bi-level) 4.7, floor 4.1, mix 3.7, open (defrost) 1.7 V | 4.6 at face and legs, 4.1 legs, 3.7 legs and windshield (2026-07-26); 1.72 V open in preconditioning runs | B35 |

- The mode, passenger-mode and intake doors are verified. The temperature and defrost doors are
  not fully verified. The 2026-07-30 capture narrates the front button, but does not isolate the
  defrost door's end positions or the ADS on/off setting. `2201A0` B35 is a mode/defrost-state
  candidate (section 9).
- Error detection on all five: under 0.1 V or over 4.9 V. A door that does not reach its target in
  10 s is a motor-lock fault. End-stop bands: temperature and mode doors 0.1-0.5 V and 4.5-4.9 V,
  the defrost door open at 0.1-1.9 V and closed at 4.5-4.9 V.
- **Blower:** a motor with a built-in PWM module, eight levels in AUTO ("Level 8"), control signal
  180 Hz and 10-90 % duty on the bench test. The manual has **no table of level against voltage**.
  `HVAC_BLOWER_FAN_SPEED` (2201A0 B18) has eight plateaus (40 to 121) that match the eight levels.
- **A/C cut-out by evaporator temperature:** the A/C output turns off and on at an evaporator
  temperature that depends on the blower level: 1.5 and 3.0 C for levels 1-4, 1.0 and 2.5 C for
  5-6, 0.8 and 2.3 C for 7-8 (all plus or minus 0.5). This can be checked against the evaporator
  byte at each compressor stop. It was not.
- The page also carries door **targets** (2201A0 B5, B9, B11 and their copies). They follow
  `HVAC_HEAT_DEMAND` and move with the vent mode. What they are is open (section 9).

## 5. Heat pump, PTC heater and electric compressor

### 5.1 Heat pump

Components: outdoor condenser, inner condenser, evaporator, chiller (takes motor waste heat),
accumulator, two 2-way and two 3-way solenoid valves, a block thermal expansion valve (**no
electronic expansion valve**), two refrigerant temperature sensors and the pressure transducer.
A coolant 3-way valve joins the loop. Charge: 550 g for the A/C only variant, 1100 g with the
heat pump.

Valve state per mode (manual, "Power ON" shown as ON):

| Valve | A/C on | Maximum heating | Maximum heating and dehumidification | Heating | Heating and dehumidification |
|---|---|---|---|---|---|
| 2-way #1 | off | on | on | on | on |
| 2-way #2 | off | off | on | off | on |
| 3-way #1 | off | off | off | on | on |
| 3-way #2 | off | on | on | on | on |

The valve states are not in any readable page. `HVAC_HEAT_PUMP_ON` (220102 B17) is 1 while the
compressor runs for heat-pump heating and 0 during A/C cooling, so it separates the first column
from the rest. Valve open-circuit current is 0.3 A or less, short-circuit 2.14 A or more. A valve
fault sets "all valves off, operate in a mode other than heat pump".

### 5.2 PTC heater

- Air heating type, 240-420 V DC, 9-16 V low-voltage supply, controlled by "the operation duty
  output from the A/C controller" over the Climate CAN. The duty chart has three bands: 0-10 %,
  11-95 %, 95-100 %. No rated power is given.
- Fail-safe signal names show **three heating circuits**, each with an over-current flag and a
  current sensor, two PCB temperature sensors, and left and right core temperature sensors.
  Limits in the DTC pages: HV below 230 V or above 450 V, current above 29.5 A, temperature above
  145 C. HV fuse 40 A.
- Profile mapping: `HVAC_PTC_POWER_REQUEST` (2201A2 B42, 0.1 kW), `HVAC_PTC_LOAD` (B17). Whether
  `HVAC_PTC_LOAD` counts the three circuits is a guess the manual makes likely (0-12 observed).

### 5.3 Electric compressor

- HES33 scroll, brushless DC motor, integrated inverter, **CAN controlled** over the Climate CAN.
  Rated 360 V, operating range 240-412 V. POE oil, 180 cc. Maker Hanon Systems.
- Protection limits in the DTC pages: HV input under 150 V or over 423 V, inverter temperature
  above 115 C, motor phase current above 35 A, low temperature under -40 C. HV fuse 30 A.
- The DATC sets the compressor's speed, voltage, current and power. The manual gives **no speed
  range in rpm**. The profile's unit for `HVAC_COMPRESSOR_RPM` is assumed (section 6.3).
- Observed on the car: the DC-link word (2201A1 B35:B36) reads 316-391 V, inside the operating
  range, and 0 with the HV bus down. Power up to 1.47 kW, current up to 3.7 A.

### 5.4 Auto defog and driver only (owner's manual, DTC pages)

- ADS: if the humidity is above a threshold the unit sets the intake to fresh air, switches the
  A/C on, blows to the windscreen, and raises the blower. It may not work below -10 C outside.
  Cancel: hold the defrost button for 3 s ("ADS OFF"). Whether a high `HVAC_HUMIDITY` opens the
  defrost door (`HVAC_DEFOG_DOOR_V` to 1.7 V) is untested (section 9).
- DRIVER ONLY closes the passenger side vent, which the passenger mode door follows (section 4).
  It switches off with the defrost on.
- Scheduled and remote climate: the VCU brokers the allowed power for the A/C, and the timer or
  smartphone request comes through the telematics unit. Nothing in the DATC pages is documented
  for pre-conditioning state.

## 6. What the captures add

### 6.1 `220100` B34 is the cabin relative humidity, and it reads 0 while the blower is off

The byte (0-94, integer) is `HVAC_HUMIDITY`, 1 % per count. It is not verified against an in-cabin
hygrometer. Five lines of evidence agree:

1. **Blower gating.** The 12 V draw (`VCU_AUX_POWER`) has a median of 54 W while B34 and 2201A0 B50
   are both 0 (1,946 time-joined rows) and 276 W while both are above 0 (2,789 rows). Only 13 of
   4,748 rows disagree. On 2026-10-25 at 07:30:51 B34 and B50 fell to 0 together as the draw fell
   from about 150 W to 54 W. The same minute the PTC request ended, which is why an earlier note
   fitted B34 to the PTC ramp.
2. **Outdoor weather at cold-soaked starts.** The first row of a session with the cabin close to
   the outdoor temperature:

   | Start | Cabin and ambient | B34 | Outdoor humidity |
   |---|---|---|---|
   | 2026-11-22 08:55 | 2.5 and 1.5 C | 93 % | 93 % |
   | 2026-11-07 16:37 | 9.5 and 5.5 C | 86 % | 86 % |
   | 2026-10-22 09:30 | 8.0 and 8.0 C | 83 % | 93 % |

   Over the 350 rows with cabin and ambient within 3 C of the outdoor temperature the fit is
   B34 = 1.01 x outdoor humidity - 27 (r=0.84). The slope shows the scale of 1 % per count. The
   offset comes from the summer A/C days, where the compressor dries the air.
3. **Clausius-Clapeyron slope.** During the 2026-11-22 warm-up (cabin 2.5 to 25 C, 674 rows),
   ln(B34) falls 0.058 per C of cabin temperature (r=-0.85). Constant moisture predicts 0.06. The
   moisture content rises from 5.3 to 8.5 g/m3 as the occupant breathes and surfaces dry.
4. **Dehumidification.** On 2026-07-30 at 10:19 the compressor started (0.9 kW) and B34 fell from
   21 to 17 % while the cabin cooled from 31 to 29 C. Cooling alone would raise the humidity. It
   recovered to 27 % after the compressor stopped.
5. **Hot, sun-heated cabins read 8-15 %** (2026-07-28 at 34.5 C: 11 %; 2026-08-09 under A/C at
   30 C: 8 %). The sensor sits on the windscreen, probably hotter than the cabin air in the sun.

The zero is the unit's value for "no airflow", not a fault code. Ignore it when you read the
signal.

**Verifying it.** The capture recipe is in the `220100 B14/B34/B35` research entry of
`hvac.yaml`: a breath at the sensor, a damp cloth, A/C on and off, and an optional logged
hygrometer ranked with `canair correlate --against-file`. That would justify `verified: true`.

### 6.2 `220100` B14 is a photo-sensor candidate with a sun-heating confound

B14 follows `BCM_AMBIENT_LIGHT` (Spearman 0.87, n=4,620): 0 in 1,646 of 1,650 rows with the BCM
value at 1-29, never 0 with it at 120-199. The manual's daylight sensor combines both functions,
so the two may be one part. B14 also tracks the cabin temperature (r=0.64) and the ambient
temperature (r=0.62), as sun load would. With the cabin temperature controlled, the correlation
with the BCM value falls to 0.55. Its twin 2201A0 B33 has about twice the resolution.
Covering the dash sensor would settle it.

### 6.3 `2201A1` compressor signals (all unverified)

| Signal | Expression | What the data shows |
|---|---|---|
| `HVAC_COMPRESSOR_RPM_TARGET` | `[B05:B06]` | 0-3200. `HVAC_COMPRESSOR_RPM` follows it within a few counts (r=0.999, slope 1.000, n=5,546). 2201A3 `[B28:B29]` copies it |
| `HVAC_COMPRESSOR_RPM` | `B7*256+B9` (across a PCI byte) | 0-3199, jitters around the target on a plateau and trails it on a ramp (2026-11-28 drive). r=0.945 against power |
| `HVAC_COMPRESSOR_STATE` | `B37` | 0 with the HV bus down; 2 with HV up and the compressor idle (2,972 of 2,974 rows have no power); 4 running (2,135 of 2,153 rows have power above 0.05 kW); 8 rare (30 rows, 2026-08-02 and 2026-08-08) |
| `HVAC_COMPRESSOR_TEMP` | `B38-40` | raw 0 with the HV bus down. Idle: 2-11 C above ambient across 0-31 C ambient. Running: 11-20 C on the winter drive, 55-57 C under A/C at 28-31 C |
| `HVAC_COMPRESSOR_DC_LINK_VOLTAGE` | `[B35:B36]/10` | 0.989 x `MCU_HV_VOLTAGE` (r=1.000, n=1,259 on 2026-11-29); 390.5 V against 396.2 V at the BMS |

- The unit "rpm" is assumed: there is no tachometer reference. 2201A3's `HVAC_COMPRESSOR_SPEED`
  (`[B42:B43]`) takes only 0, 1350, 1500, 2490, 2500 and 3300. It held 2500 through the
  2026-11-07 heat-pump run while the speed moved 1000-2970. It is a per-mode preset, renamed
  `HVAC_COMPRESSOR_SPEED_PRESET`.
- **Corrected decodes.** 2201A1 B5 and B7 and 2201A3 B28 had been read as a coarse compressor power
  in 0.1 kW. They are the high bytes of the speed words. The match with the parked pack residual
  came from speed and power rising together.
- `[B28:B29]` of 2201A1 is a separate word: 0 with the compressor off, and linear in the ambient
  temperature in READY (4720 + 59.7 per C, r=0.999, n=2,269). Its meaning is open.

### 6.4 The refrigerant is R1234yf

The manual says R-134a. The owner reads R1234yf under the bonnet. The data agrees. With the
circuit at ambient (ambient, evaporator and refrigerant-line temperatures within 1.5 C of each
other, compressor power under 0.05 kW, 537 rows on three days), the saturation temperature at the
reported pressure differs from the ambient temperature by:

| Date | Ambient | R1234yf | R-134a |
|---|---|---|---|
| 2026-10-22 | 8.0 C | +0.3 C | +2.0 C |
| 2026-11-15 | 0.7 C | -0.9 C | +1.2 C |
| 2026-11-30 | 4.2 C | -0.6 C | +1.4 C |
| all rows | | **-0.6 C** | **+1.4 C** |

Both fluids sit within about 2 C, so the data alone is not decisive. With the label it settles the
question. The saturation temperatures in the notes of the profile (CoolProp, gauge pressure plus
1.01325 bar) assume R1234yf, which is right.

### 6.5 Pages hold their last value with the climate off

With the HVAC idle in IG3 (charging with the climate off), most of 2201A0 to 2201A2 stops
updating. The fine duct temperature words of 2201A0 and 2201A1 held 40.5 C through the whole
2026-11-29 charge while the coarse duct byte fell from 22.5 to 11 C, and the blower feedback held
100. **2201A3's fine temperatures stay live** (duct 1 and 2, both refrigerant-line sensors, in
0.1 C, r=1.000 against the coarse bytes), so they are the temperatures to read with the climate
off. Only B13-B15, B33 and B66-B68 of 2201A0 keep changing.

### 6.6 Method notes

- **Weather as a reference.** `open-meteo` hourly temperature and relative humidity at the car's
  location is a free external reference for any sensor of the cold-soaked cabin. The ambient
  sensor against it: r=0.978, slope 1.01, offset +1.1 C over 5,049 rows. Captures use local
  wall-clock time with no offset, and open-meteo returns local hours with `timezone=`, so the two
  join, except in the repeated hour of 2026-10-25.
- **12 V draw as a blower flag.** `VCU_AUX_POWER` drops about 90 W when the blower stops.
- **A two-state axis from a continuous byte.** `canair decode ... --discriminate
  "HVAC:220100:B34/(B34+0.001)"` gives a 0 and about 1 axis. An expression with a comparison does
  not work (`plans/2026-11-30-analysis-window-checks.md`, W1).
- **Beware a time trend.** Both the PTC fit of B34 (Spearman 0.998) and the photo-sensor
  anticorrelation with humidity (r=-0.72) came from one shared slow variable (the cabin warming,
  the sun). Control for temperature and the blower state before you read a single `r`.

## 7. The dealer tool's current data (generic image)

Items the manual's screenshot lists, with units: in-car, ambient and evaporator temperature (F),
driver photo sensor (V), air-mix potentiometer (%), direction (mode) potentiometer (%), intake
potentiometer (%), vehicle speed (mph), compressor operating status (on/off). The EV diagnosis
pages add: auto defog direction potentiometer, humidity sensor, auto defog sensor, A/C pressure
transducer, refrigerant temperature sensor. The potentiometer percentages follow the voltages
(about voltage over 5 V). Examples from the pages: intake fresh 10 % and recirculation 90 %; mode
vent below 10 %, floor 50 %, defrost 90 %; defrost door closed 20 %, open 90 %.

The percentages of the defrost door do not fit voltage over 5 V against its inverted table, so
expect an inverted or rescaled value there.

## 8. IOControl hypothesis

`hvac.yaml` lists 14 IOControl DIDs (F011-F018, F022-F027). F011, F013-F018 and F022-F027 answer
ReturnControlToECU only, and F012 accepts only ShortTermAdjustment. The manual's actuation tests
name: driver air-mix door (0, 50, 100 %), driver mode door (vent, floor, defrost), air inlet (fresh,
recirculation), defrost door (close, open), 2-way valves #1 and #2, 3-way valves #1 and #2, and the
coolant 3-way valve. That is 9 of the 14. The blower, the compressor, the PTC and two more are the
likely rest.

This is a hypothesis from the count and the names only. **Any test actuates the car and needs the
owner's explicit approval, one DID at a time**, with the door feedbacks of 220100 as the read-back
(they now decode in volts, so a door move is visible). A valve test is visible in the compressor
and refrigerant-line temperatures. Do not drive the compressor or the PTC from a DID test.

## 9. Open questions

| Question | What would settle it |
|---|---|
| Is B34 humidity? | Breath test and a logged hygrometer (the research entry's capture recipe) |
| Does a high humidity open the defrost door in AUTO? | The same session in AUTO on a cold day, noting `HVAC_DEFOG_DOOR_V` |
| Which duct sensor is vent and which is floor? | A mode cycle at fixed temperature door and blower; the vent sensor should see the conditioned air first in vent mode |
| Which refrigerant sensor is RTS 1? | B10 reaches 79 C in heat-pump runs and B11 only 45.5 C, which fits RTS 1 on the hot side; the manual's heat-pump layout image (shop manual page 0639) shows the positions |
| What are 2201A0 B5, B9 and B11 (the "door targets")? | They move with `HVAC_HEAT_DEMAND` and the vent mode at session-dependent offsets; hold each vent direction 30 s at a fixed set point |
| What is 2201A0 B35? | `0xFF` coincides with windshield-defrost outputs; `0xFD` with vent while driving. Narrate a 3 s front-defroster hold and ADS indicator change with 220100/2201A0 and IGPM:22BC03 co-polled to separate the mode state from button/ADS and rear-defogger state |
| What is 2201A0 B50? | It is 0 with the blower off and 0-255 otherwise; log it at each fan level with the blower on |
| What are 2201A1 B45:B46 and B49? | B45:B46 reads 300 in heating and 200-280 under A/C; B49 0-16 in heating and up to 50 under A/C |
| What is `[B28:B29]` of 2201A1? | It is linear in ambient temperature in READY; compare it with the compressor's own protection state |
| Is `HVAC_COMPRESSOR_RPM` in rpm? | A second reference: the OBDb 2020 Ioniq Electric signalset puts a compressor speed on BMS 220106, which this profile does not have |
| What does state 8 of `HVAC_COMPRESSOR_STATE` mean? | Seen 30 times on two days; compare with the compressor and PTC faults of those days |
| What is the thermal node `2201A2` B43? | It correlates with the refrigerant-line temperature (r=0.92, slope 1.49) and cools with memory |
| Does the panel self-diagnosis show faults? | No tool needed: hold OFF and press MODE four times within 2 s; the codes (19/20 temperature door, 51-54 duct sensors, 61-70 compressor, 71-86 PTC, 87-94 valves, 101-104 RTS, 105-106 APT) show on the temperature display |

## 10. Manual inconsistencies

- The mode-door voltage table is headed "Voltage (4-5)", but pin 4 is the 5 V reference and the
  procedure measures between pins 5 and 6.
- The intake actuator connector swaps the reference and ground pins against the other actuators.
- The EV diagnosis pages mislabel one mode-door row as "MIX" twice, and give "12.5 V" for a floor
  position that should read 2.5 V. The ambient table prints "1050" for "10/50".
- Valve coil resistance is printed under a "kohm" heading with values near 9-13, probably ohm.
- Several pages carry combustion-car text (engine ECU, magnetic clutch, engine coolant).
- The pressure-transducer page and the specification table name R-134a (section 1).

## Provenance

The manuals are third-party or copyrighted and stay in the private `references/` repository. This
document quotes values and short phrases, not pages. The weather values come from open-meteo's
public archive for a point near De Bilt, an approximation of the car's usual location. Every data
figure above can be reproduced with `canair decode`, `align`, `correlate` and `hunt` on the stored
captures.
