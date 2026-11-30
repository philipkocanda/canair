# Architecture: where code belongs

canair is one command-line interface (CLI) over a stack of layers. A layer may import from the
layers below it and never from the layers above. This page says what each package is for and where
new code goes. The rules behind it are in
[`plans/2026-11-04-package-layout-and-layering.md`](https://github.com/philipkocanda/canair/blob/main/plans/2026-11-04-package-layout-and-layering.md).
The same plan describes the migration that moves the tree to this layout.

!!! note "Migration state"
    The code lives in `src/canair/`. The plan counted 52 loose modules at the root of the old
    `canlib/` package. They now live in packages, and the Textual apps are in `tui/apps/`. Library
    code takes the profile as an argument. Only the CLI holds the active profile
    (`cli/profile_context.py`). The plans list the remaining work.

## Layers

<!-- BEGIN GENERATED: layers -->

Top to bottom. A package imports only from the layers below its own.

| Layer | Packages | May import |
|---|---|---|
| 1 | `cli/` | the layers below |
| 2 | `tui/` | the layers below |
| 3 | `contribute/` | the layers below |
| 4 | `live/` | the layers below |
| 5 | `yaml_edit/` | the layers below |
| 6 | `validation/` | the layers below |
| 7 | `interop/`, `migrations/`, `analysis/`, `dtc/`, `memory/` | the layers below, not each other |
| 8 | `transport/`, `captures/`, `actions/` | the layers below, not each other |
| 9 | `states/`, `query/`, `render/` | the layers below, not each other |
| 10 | `privacy/` | the layers below |
| 11 | `ecus/` | the layers below |
| 12 | `variants/` | the layers below |
| 13 | `broadcast/`, `install/` | the layers below, not each other |
| 14 | `profile/` | the layers below |
| 15 | `device/` | the layers below |
| 16 | `safety/` | the layers below |
| 17 | `expression/` | the layers below |
| 18 | `uds/` | the layers below |
| 19 | `config/` | the layers below |
| 20 | `core/` | the layers below |

<!-- END GENERATED: layers -->

The first four layers are the interface (`cli/`, `tui/`), the upstream contribution flow
(`contribute/`) and the live operations (`live/`). The profile editors (`yaml_edit/`) sit below
them. The validators that the editors run after each write (`validation/`) sit below the editors.
Both sit above everything that they read. Below these come, in order:

- the packages that compute over the store and the definitions (layer 7)
- the store and the transport (layer 8)
- the packages for states, queries and rendering (layer 9), then `privacy/` (layer 10)
- the definitions themselves

The definitions are three layers: `ecus/` (the loaded definitions) above `variants/` (which car
the profile describes) above `profile/` (the bundle on disk). `profile/` does not know what a
variant is. The CLI therefore applies the variant and holds the active profile
(`cli/profile_context.py`). The layers have a strict order. A layer with several packages lets them
import from the layers below and never from each other. `lint-imports` fails on a wrong-way import.

`render/` sits below `live/` and not beside the CLI, because live operations print through it.

## Packages

<!-- BEGIN GENERATED: packages -->

| Package | What it is | Belongs | Not here | Imports |
|---|---|---|---|---|
| `actions/` | Profile-defined actions: named, guarded requests a profile declares in ``actions.yaml``. | parsing a profile's ``actions.yaml`` into guarded actions and planning their requests. | running one against the car (``live/actuate/action.py``) and the ``canair action`` command. | ``safety``, ``uds``, ``ecus`` and ``core``. |
| `analysis/` | Offline analysis over captures and definitions: alignment, correlation, counters, mirrors, stats. | pure computation over loaded captures and profile definitions, with no device, no flags and no output: time alignment and fill, correlation, mirrors, counters, support maps, triage, the checks of a defined signal's values against its definition (``signal_range``), the blind-rediscovery strip (``blind``), physical-plausibility bands (``physical``), and the per-ID statistics the sniffer keeps of the frames it sees (``sniff_stats``). | reading the store (``captures/``), rendering (the command's ``render.py``) and anything that talks to the car (``live/``). | the store (``captures``), the definitions it computes over (``ecus``, ``states``, ``variants``, ``profile``, ``query``, ``privacy``), ``expression``, ``uds`` and ``core``. Nothing in those imports it back. |
| `broadcast/` | Reading a profile's broadcast signal maps (``signals/<bus>.yaml``). | loading the broadcast signal maps of a profile. | the checks (``validation/signals.py``), edits (``yaml_edit/signals.py``) and DBC import/export (the ``import``/``export`` commands). | ``profile``. The structural check (``validation/signals.py``) imports this package's readers, never the other way round. |
| `captures/` | The capture store: the file format, saving, reading back, the journal and the merge driver. | capture files and entries: building (``build``), saving (``save``, ``oneshot``), editing (``session_edit``), format, store, layers, journal, merge, grouping, timelines, the session clock (``clock``), converting legacy sessions (``utc_assess``, ``utc_session``, ``utc_store``). | other computing over captures (``analysis/``), the DTC log (``dtc/``), flag parsing. | the definitions (``states``, ``ecus``, ``variants``, ``profile``, ``privacy``) and below. |
| `cli/` | ``canair`` — unified CAN/UDS/KWP2000 diagnostic reverse-engineering CLI. | the interface: the argument parser, the subcommand modules under ``cli/commands/`` (flags, output and glue only) and the live runtime that connects a device and runs a command's operation. | anything a test could call without the CLI (it goes to the package that owns it) and Textual apps (``tui/``). | every package below it. It is the only code that imports ``argparse``. |
| `config/` | User/host configuration (XDG-aware) for canair. | reading and writing the user config file (``file``, which also reads the ``safety.allow_unsafe``, ``safety.allow_reset`` and ``safety.allow_frame_injection`` gates), the device registry in it (``devices``) and the ``transport:`` block readers (``transport``). | the config directory path (``core.paths``) and what a key means to a feature. | ``core`` only. |
| `contribute/` | Orchestration for ``canair contribute`` — one-command profile pull requests. | the git/gh orchestration (``git``, ``workspace``, ``github``), the profile copy (``copy``), the checks before a contribution (``checks``), the source-checkout clean-up (``source``), the log scrub (``logs``), the personal-data scan the PII gate runs (``pii``) and the PR summary (``summary``). | user interaction and the pre-flight gates (``cli/commands/contribute/``, helpers). | ``profile``, ``privacy``, ``captures``, ``ecus``, ``config``, ``install`` and ``core``. |
| `core/` | Generic helpers that need nothing else from canair. | code with no knowledge of vehicles, profiles, captures or transports that several packages share: the path roots and config directory (``paths``), how YAML is read and round-tripped (``yaml_io``, ``yaml_rt``), how a document is checked against one of canair's JSON Schemas (``json_schema``), the error a rejected edit raises (``edit_errors``, shared by the editors and by the loaders whose errors they report), hex id ranges, text scanning, stop signals, the terminal's size (``terminal``), the yes/no confirmation every command asks through (``prompt``), the key that skips a long step (``skip_key``), whether a TCP port answers (``tcp``), the central diagnostics event log (``eventlog``), and lazy imports on Python 3.15 and later (``lazy_imports``). | anything that imports another canair package, which belongs in the package it serves. The per-ECU response log reads the ECU registry, so it is ``transport/ecu_log.py``. | the standard library and third-party packages only, never another canair package. |
| `device/` | The adapter as a managed device, not a byte pipe. | the WiCAN's HTTP API, firmware generation and protocol mode (``wican``), and the connection mutex that keeps two sessions off its one connection (``lock``, ``lock_watchdog``). | moving CAN bytes (``transport/``) or building the AutoPID profile (``interop/``). | ``config`` and ``core``. It never imports ``transport``, which imports it. |
| `dtc/` | DTC (diagnostic trouble code) reading, history, and interpretation. | the DTC log and the upgrade that brings an older one up to date on first use (``log_upgrade``), meanings, history, scope and snapshot decoding (data about codes). | reading or clearing codes on the car (``live/dtc/``) and the ``canair dtc`` command. | ``captures``, the definitions (``ecus``, ``variants``, ``profile``, ``privacy``), ``render``, ``uds`` and ``core``. |
| `ecus/` | The ECU registry and the per-ECU PID definitions. | the ECU registry, its response addresses and names (``registry``, ``names``, ``protocol``), and ECU, PID, ``dtcs:`` and ``wake:`` definitions, CAN buses, DID families, categories. | the bundle (``profile``), checks (``validation``), edits (``yaml_edit``), scans (``dtc``). | ``profile``, ``variants``, ``safety``, ``uds``, ``core``. |
| `expression/` | WiCAN expression evaluator — the public entry point. | evaluating a WiCAN expression over response bytes, decoding typed values, and building expressions from byte positions (``notation``: the typed byte reference and the ``--notation`` views; ``inspect_bytes``: the byte sweeps that propose candidate expressions; ``byte_rows``: the byte-by-byte annotation of a response payload). | where a response comes from (``transport/``) or which signals a profile defines (``ecus/``). | ``uds`` and ``core`` only. |
| `install/` | The install: which copy is running, its version and build, and whether a newer one exists. | the running copy's origin (checkout, tool snapshot), version and build info, the once-a-day update check behind ``canair update``, and the Python a reinstall uses (``python_choice``). | the update command itself (``cli/commands/update.py``) and user config (``config/``). | ``config``, ``core`` and ``profile`` (to tell which profiles a reinstall would delete). |
| `interop/` | Formats canair does not own: DBC files, foreign frame logs, WiCAN AutoPID JSON, the docs explorer. | reading or writing an external format (``dbc``, ``frame_log``, ``autopid``, ``explorer``) so the rest of canair never learns a foreign shape. | canair's own file formats (``captures/``, ``ecus/``) and the commands that call these (``cli/commands/import_*``, ``cli/commands/export.py``, ``cli/commands/wican/``). | any package below it. Decoding code does not import it back: an import contract pins that ``expression`` and ``captures`` stay free of it. |
| `live/` | Live operations against the car: one coroutine per job, over a connected ``Terminal``. | device orchestration over the ``Terminal`` protocol, in one sub-package per family: ``read`` (the step executor, ``raw``), ``monitor`` (the controller, recorder, poller and picker logic), ``scan`` (the sweeps), ``discover``, ``identity``, ``actuate`` (IOControl, routines and profile actions), ``dtc``, ``memory`` (ReadMemoryByAddress reads) and ``elm`` (the ELM327-only tools). ``session``, ``hold`` (a single-ECU command's diagnostic session), ``status`` and ``revision_probe`` serve all of them. | flags (``cli/commands/``), choosing a transport (``transport/``), what may be sent (``safety/``) and the selector and step grammar (``query/``). | ``transport`` (the protocol only), ``safety``, ``captures``, ``ecus``, ``query``, ``analysis``, ``uds`` and below. It does not import ``cli``. |
| `memory/` | Memory dumps: the local store ``canair memory`` writes, and what is computed over it. | the dump store, its manifest and incremental writer (``store``), comparing two dumps (``diff``), writing one in a format other tools open (``export``), and the pure decisions of a memory image job: its plan and resume state (``job``), the planner (``plan``), the rate controller (``rate``) and the stability and end checks (``verify``). | reading the car (``live/memory/``), an ECU's ``memory:`` definitions (``ecus/memory.py``) and the ``canair memory`` command. | ``profile``, ``install``, ``transport`` (the ELM327 frame-count ceiling only), ``uds`` and ``core``. |
| `migrations/` | One-shot data/config migration shims (captures, device config, discover rows). | one-time rewrites of stored data and config (captures, devices, discover rows). | anything a normal run needs; a migration runs once, from a ``canair`` command. The DTC log upgrades itself on first use, so its upgrade is ``dtc/log_upgrade.py``. | the stores it rewrites (``captures``, ``config``) and the definitions they name. |
| `privacy/` | What must never leave the machine, and what to mask on screen. | the ``sensitive: true`` rule (``sensitive``: mask on screen, never journal, save or export). | the contribute-time scan for personal data in a profile (``contribute/pii.py``), reading the flag off a definition (``ecus/sensitivity.py``) and where a profile lives (``profile``). | the loaded definitions (``ecus``, ``profile``), ``uds`` and ``core``. |
| `profile/` | Vehicle profile resolution. | the bundle's members (``bundle``), the resolved profile (``model``), finding, resolving and layering profiles (``discovery``), the refusal to edit a read-only base (``writable``), creating one (``scaffold``) and what cars call a profile (``names``). | parsing a bundle's definitions (``ecus/``, ``states/``, ``variants/``, ``broadcast/``), checking them (``validation/``) or editing them (``yaml_edit/``). | ``config`` and ``core``. |
| `query/` | ECU / PID selection mini-language. | the selector grammar and matching (this module) and the ``read``/``monitor`` step grammar built on it (``steps``). | running a step against the car (``live/read/``) or ``@group`` definitions (``ecus/``). | ``ecus`` (to resolve names), ``uds`` (the memory token) and ``core``. |
| `render/` | Text for the terminal: the colour palette and the shared result formatters. | the ANSI palette and its colour gating (``ansi``), the painter that colours and aligns text for one stream (``paint``), the one Rich console factory (``console``), the four message levels (``messages``), the glyphs (``glyphs``), the sweep row markers (``discover``), the one-line progress status and the speed behind it (``progress``), a capture instant in the display zone (``clock``) and the formatters several packages print through: hex lines, byte rulers, UDS response blocks, sizes, speeds and durations (``formatting``), the signal tables and a read's printed results (``signal_table``), and the sniffer's per-ID table (``sniff``), which the CLI and the Textual view both print. | a command's own output (its ``render.py``), Textual apps (``tui/``) and decoding itself (``expression/``, ``uds/``). | ``expression``, ``privacy``, ``uds`` and ``core``. It sits below ``live`` because live operations print through it. |
| `safety/` | What may be sent to the car. | the command blocklist and session rules (``blocklist``), guarded service subfunctions (``guarded``), the routine ids it refuses (``routines``), the make-specific quirks that widen them for one protocol or grant an action one exact request (``quirks``), the ECU resets ``canair reset`` may send (``reset``), and the read/release/actuate classifier (``actuation``). | moving bytes (``transport/``), the actions themselves (``actions/``) or their live run (``live/action.py``). | ``uds`` and ``core``. The blocklist is the one place a refusal is decided, so transports and live operations depend on it and it depends on neither. |
| `states/` | Vehicle operating-state definitions + auto-suggestion. | the state tokens (``tokens``), ``when:`` predicates with Kleene logic (``predicates``), the ``implies:`` and ``excludes:`` relations (``implies``), the loaded vocabulary (``vocabulary``), suggestion (``suggest``) and ECU and ``--state`` selectors (``selectors``). | edits (``yaml_edit/``) and inference from captures (``captures/state_inference.py``). | ``expression`` and ``core``; ``refs`` also reads ``ecus``, ``variants`` and ``profile``. |
| `transport/` | The transports that reach the car: raw SLCAN over TCP and the ELM327 engine. | moving bytes to and from the car, ISO-TP framing, the ELM327 and raw SLCAN engines, the per-exchange policies (keepalive, link latency, timeouts, frame counts), running a wake ritual (defined in ``ecus/wake.py``), the transport choice and fallback, the session manager and the per-ECU response log. | what a live operation does with a terminal (``live/``), what may be sent (``safety/``) and the adapter's HTTP API (``device/``). | ``safety``, ``uds``, ``ecus``, ``device``, ``config`` and ``core``. Operations see only the ``Terminal`` protocol, never a concrete terminal. |
| `tui/` | The Textual kit, and the arrow-key list picker of the ``canair profile`` command. | the shared Textual kit (key roles, help, modals, scrolling, status and widgets), the list picker (``picker``), the live row views (``row_view``) and, in ``apps/``, the Textual apps the commands open. | the state an app shows (``live/`` and the package that owns the data), the commands (``cli/``) and terminal helpers with no Textual in them (``core/terminal.py``). | every package below the CLI, and Textual. Only this package imports ``textual``. |
| `uds/` | The diagnostic request/response protocol layer (domain A), I/O-free. | protocol facts and decoding of request/response bytes, with no I/O. | reading or writing recordings or definitions (``captures/``, ``ecus/``), user config (``config.py``), moving bytes (``transport/``), and deciding what may be sent (``safety``). | the standard library and ``core`` only. ``tests/contracts`` pins that it reads no data store, config or transport. |
| `validation/` | Profile validators: files and parsed data in, errors and warnings out. | the checks behind ``canair validate`` (pids/ecus, captures, states, signals, variants, CAN buses, groups, actions) and the post-write guard the profile editors call. | the ``canair validate`` parser and its dispatch (``cli/commands/validate/``), and the edits themselves (``yaml_edit/``). | the layers below it: the definition packages, ``captures`` and ``analysis`` (the capture checks), ``interop`` and ``transport`` (rules they own), ``uds``, ``expression`` and ``safety``. Never ``yaml_edit``, which imports this package, nor ``live`` or ``cli``. |
| `variants/` | The variants of one car: ``variants.yaml``. | loading ``variants.yaml``, ECU revisions, fingerprints and the variant selection. | editing them (``yaml_edit/``) and probing the car (``live/revision_probe.py``). | ``profile``, ``config`` and ``core``. |
| `yaml_edit/` | Everything that writes a profile's YAML: the editors, their shared write path and helpers. | every write to a profile's definition YAML: the editors and their commit path. | reading definitions (``ecus/``, ``states/`` ...) and the ``canair pids``/``signals`` commands. | the layers below it: ``validation``, the definition packages, ``captures`` (a rename rewrites recorded history), ``render``, ``install`` and ``core``. Never ``live`` or ``cli``. |

<!-- END GENERATED: packages -->

## Where does my code go?

| If the code … | It goes in |
|---|---|
| defines flags, reads `args`, prints a command's output | `cli/commands/<cmd>.py`, or `cli/commands/<cmd>/` when it has several modules |
| is a Textual app, screen or widget | `tui/apps/<app>/` (shared Textual code stays in `tui/`) |
| turns results into text for both CLI and TUI | `render/` (a command-only renderer stays in its `render.py`) |
| talks to the car over a `Terminal` | `live/<family>/`: `read`, `monitor`, `scan`, `discover`, `identity`, `actuate`, `dtc`, `elm` |
| moves bytes, frames ISO-TP, drives an ELM327 | `transport/` |
| calls the adapter's HTTP API, or guards the connection | `device/` |
| decides whether a request may go on the bus | `safety/` |
| describes protocol bytes with no I/O | `uds/` |
| evaluates a WiCAN expression | `expression/` |
| parses a profile's definition YAML | `ecus/`, `states/`, `variants/`, `broadcast/`, `actions/` |
| finds, creates or layers a profile bundle | `profile/` |
| checks a profile | `validation/` |
| edits a profile's YAML | `yaml_edit/` |
| reads or writes recordings | `captures/` (DTC log: `dtc/`) |
| computes over captures or definitions, with no device | `analysis/` |
| parses a selector or a query step | `query/` |
| reads or writes a format canair does not own | `interop/` |
| opens or updates the upstream PR | `contribute/` |
| masks, withholds or scrubs data | `privacy/` |
| reads or writes user config or the device registry | `config/` |
| reports the install, version or updates | `install/` |
| rewrites stored data once | `migrations/` |
| is generic and needs nothing from the package | `core/` |
| is developer tooling that does not ship | `scripts/` |

`live/` and `tui/apps/` hold sub-packages, one per family or app. A module in a sub-package needs
no leading underscore, because the sub-package is the unit of privacy. Its charter says what other
packages may import. The `__init__.py` of a sub-package holds only the charter and imports nothing
(`tests/contracts/test_cheap_imports.py` pins why).

If two rows fit, choose the lower layer. If no row fits, stop and ask. A new top-level package
needs a plan that names its layer.

## Rules

1. **No new module at the `src/canair/` root.** Use the table above.
2. **Put code in the lowest layer that can hold it.**
    - If the code needs no device, it is not a live operation.
    - If the code needs no flags, it is not in `cli/`.
    - If the code does no input or output (I/O), it may be protocol or leaf code.
3. **Only the CLI imports `argparse`. Only the text user interface (TUI) imports `textual`.** Code
   below them takes typed options and returns data.
4. **Never add an `ignore_imports` entry to make a contract pass.** Move the function down, pass
   the value in, or split the module. If that is impossible, ask the user. An accepted entry
   carries a one-line reason and a plan reference.
5. **The `__init__.py` docstring of a package is its charter** (see below).
6. **Tests go in the directory that mirrors the code they test.**
    - Tests with several subjects go in `tests/integration/`.
    - Repo-wide invariants go in `tests/contracts/`.
    - Shared helpers go in `tests/support/`.
    - A test module never imports another test module.
7. **A new module stays under 500 lines.** When a module grows, split it by concern in the same
   change. The one exception is a file that is long because it holds many items of one kind (see
   "Long files that are fine" below).
8. **A deferred (function-level) import needs a reason.** The reason is a measured start-up cost
   or an optional dependency. Write it in a `# deferred: <reason>` comment on the line or just
   above it.
    - A deferral that only hides a cycle is a layering bug. While that plan is open, write it as
      `# deferred: cycle with <package>, see plans/<plan>.md`.
    - `import_graph.py --deferred` classifies the deferrals.
    - `scripts/dev/hoist_deferred.py` hoists the deferrals that cost no start-up time.
    - On Python 3.15 and later, the `canair` command makes the top-level imports of canair
      modules lazy (`src/canair/core/lazy_imports.py`). There, a deferral saves no start-up time.
    - A test patches a name in the module that uses it, never in the module that defines it.
9. **A move is mechanical and stands alone.** Use `git mv` plus a codemod, one package per commit,
   with no compatibility aliases and no logic change.

## Long files that are fine

A module may pass 500 lines when it is long because it holds many items of one kind, not because
it does many things. Splitting such a file separates no concern. It scatters one list across
several files and makes the list harder to read and review. Use this test: "can I name two
concerns in this file that change for different reasons?" If yes, split it.

These cases qualify:

- **Lookup tables and registries.** Examples: NRC (negative response code) names, service IDs,
  DID (data identifier) families, the `TRANSPORTS` specs.
- **Definition lists.** Examples: constant sets, schemas, the role registry in `tui/keys.py`.
- **Generated files.** Their source is the real artifact. Change the generator, not the output.
- **Allow-lists and block-lists that a reviewer must read whole.** A split would let an entry
  hide between files.

These cases do not qualify:

- **"It is one command."** Putting code in one command does not exempt it from the limit.
- **Many unrelated helpers in one file.** Split by concern.
- **A file that is long because of comments or docstrings.** Move the prose to a page in
  `docs/development/`.
- **Logic that has grown.** A parser or protocol engine counts as logic, even if its steps share
  state. Split it first. Ask the user for an exception only if a real attempt to split it failed.

An exception goes in `long_modules` in `tests/contracts/baseline.json`. This entry is an
illustration, not a real one:

```json
"long_modules": {
  "canair.uds.nrc": {"ceiling": 640, "reason": "NRC name table, one row per code"}
}
```

- **`ceiling`** is the line count when the entry is added. `test_modules_stay_small` fails when
  the file grows past it. A table that grows with its data needs the user to approve a higher
  ceiling in a reviewed diff.
- **`reason`** is one line that says which kind of item the file lists. The test rejects an
  empty reason.
- **Only the user adds an entry or raises a ceiling.** Do not add one to get a build green. State
  the case and ask.
- **`oversized_modules` is a different list.** It is debt. You should split a module that is
  there, and its ceiling only falls. `long_modules` is not debt, so it has no "split me" pressure.
  An entry leaves `oversized_modules` only when the file drops to 500 lines or fewer.

## Package charters

The `__init__.py` docstring of every package says what the package is. It uses this form:

```python
"""One-line summary.

Belongs: what code lives here.
Not here: what looks similar but lives elsewhere, and where.
Imports: the layers this package may import from.
"""
```

`tests/contracts/test_structure.py` requires a charter on every package that is not in its
baseline list. The baseline starts with every existing package. It shrinks as packages gain a
charter or move.

## How the rules are enforced

| Gate | Catches | Runs |
|---|---|---|
| `uv run lint-imports` (`[tool.importlinter]` in `pyproject.toml`) | a wrong-way import, `argparse` or `textual` outside the interface, the protocol layer reaching a data store | pre-commit, CI |
| `tests/contracts/test_structure.py` | a new root module, a module over the size limit, more deferred imports, more deferred imports without a `# deferred:` reason, more `ignore_imports` entries, a package without a charter, a test importing a test, a protocol byte written as a literal | `pytest`, CI |
| `scripts/check/import_graph.py` | trend numbers: import cycles between packages, deferred imports, root modules, oversized modules | on request |
| `scripts/check/protocol_literals.py` | each protocol byte (service ID, NRC, response marker, sub-function, canned request) written as a literal outside `uds/services.py`, `uds/nrc.py` and `uds/subfunctions.py` | on request, and through `test_structure.py` |

`make structure` runs the first two in a few seconds.

The baselines come in two kinds, and both work as ratchets.

- A list baseline (root modules, packages without a charter, test-to-test imports) fails when the
  tree gains an entry. It also fails when an entry stops applying. A fix therefore has to remove
  the entry from the list.
- A ceiling baseline (module sizes, deferred imports, `ignore_imports`) fails when the number
  grows.

Lower a ceiling with `uv run python -m tests.contracts.test_structure --write`. That command never
raises a baseline. Raising one is a decision for the user and shows in the diff. The
protocol-literal check has no baseline. The tree has no match left, so any match fails.
