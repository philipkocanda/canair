"""Audit PID definitions for decoding gaps (unmapped bytes, partial bitfields).

For every ECU/PID in ecus/, this cross-references the signal expressions
against the payload length of that PID's newest captured session (its longest
reply for a variable_length: PID) and reports:

  - UNMAPPED  data bytes present in the payload that no expression reads
  - UNVERIFIED data bytes mapped only by an unverified signal (needs confirming)
  - BITS      bytes read bit-wise (Bn:k, or a type: bitmask map) with some bits
              still undecoded. A byte some signal *also* reads whole is still
              reported, flagged "(also read whole)" — a raw-byte read does not
              account for the byte's individual bits.
  - PAST END  signals reading bytes beyond the end of that payload (a short or
              truncated reply, or a wrong offset)
  - OUTSIDE MAP  signals reading a position the PID's declared support map does not
              mark (see `canair investigate --support-map`). With a map, its own bytes
              and the bytes it marks as carrying no signal stop being reported as
              UNMAPPED, and BITS only counts marked bits.
  - NO CAPTURE PIDs that have signals defined but no positive reply captured
              (in scope, when a scope flag is set)
  - NEGATIVE RESPONSE ONLY  PIDs that only ever answered with an NRC

With ``--health`` it audits the values the signals decode, not the bytes they read (see
the ``--health`` code in ``analysis``, ``payloads`` and ``render``): values outside min/max, constant, moving only between recordings, only rising,
duplicated, or a byte that reads better signed.

Byte indices are WiCAN Bnn (the flat CAN-frame index used by expressions,
including PCI bytes). PCI, SID, and subfunction/DID-echo bytes are excluded
from the "mappable data" set, so they never show up as UNMAPPED.

Belongs: the ``canair coverage`` flags, the audit over the definitions and captures, and its
report (``analysis``, ``payloads``, ``render``).
Not here: decoding itself (``expression/``) and the capture store (``captures/``).
Imports: any package below ``cli`` and the shared flag helpers (``cli/args/``).

Examples:
  canair coverage                 # audit every ECU/PID
  canair coverage IGPM            # only the IGPM ECU
  canair coverage IGPM 22BC03     # a single ECU/PID
  canair coverage --bitfields     # only incomplete-bitfield findings
  canair coverage --unmapped      # only unmapped-byte findings
  canair coverage --unverified    # only bytes mapped by an unverified param
  canair coverage --no-capture    # only PIDs missing captures
  canair coverage --health        # audit the values the defined signals decode
  canair coverage --all           # include fully-mapped PIDs too
  canair coverage --json          # machine-readable output
  canair coverage --until 2026-08-01  # lengths as of that date
"""

import argparse
import json
import sys
from typing import NotRequired, TypedDict

from canair.analysis.align import TimePoint
from canair.analysis.signal_range import (
    Finding,
    duplicate_groups,
    is_bare_byte,
    reads_narrower_signed,
)
from canair.captures.store import load_all_captures
from canair.cli.args.notation import add_notation_arg
from canair.cli.args.scope import active_scope_flags, add_scope_args, resolve_scope_bounds
from canair.cli.commands._hints import ecu_completer as _ecu_completer
from canair.cli.commands._hints import pid_completer as _pid_completer
from canair.cli.profile_context import active
from canair.ecus.names import canonical_ecu_name_safe
from canair.ecus.pid_status import is_snapshot_only
from canair.ecus.pids import build_ecu_index, load_pids
from canair.render import messages
from canair.uds.support_map import MapDecl, SupportMapError, declaration

from .analysis import (
    BitfieldGap,
    OutsideMap,
    PastEnd,
    PidAnalysis,
    SignalKey,
    SupportMapFinding,
    analyze_pid,
    declared_bits,
    mappable_data_indices,
    numeric_series,
    references_full_byte,
    signal_findings,
    signed_findings,
    subfunction_bytes,
)
from .payloads import (
    CaptureScope,
    CoverageCaptures,
    NegativeOnly,
    PidKey,
    every_signal,
    is_frame_aligned,
    load_coverage_captures,
    load_representative_payloads,
    may_be_padded,
    representative_payloads,
    select_captures,
    session_length,
)
from .render import render_health, render_text

__all__ = [
    "ALIASES",
    "NAME",
    "BitfieldGap",
    "CoverageCaptures",
    "CoverageEntry",
    "NegativeOnly",
    "OutsideMap",
    "PastEnd",
    "PidAnalysis",
    "SupportMapFinding",
    "add_parser",
    "analyze_pid",
    "audit",
    "declared_bits",
    "is_frame_aligned",
    "keep",
    "load_coverage_captures",
    "load_representative_payloads",
    "mappable_data_indices",
    "may_be_padded",
    "references_full_byte",
    "representative_payloads",
    "run",
    "select_captures",
    "session_length",
    "snapshot_only_pids",
    "subfunction_bytes",
    "variable_length_pids",
]

NAME = "coverage"
ALIASES = ["cov"]


class CoverageEntry(TypedDict):
    """A per-PID coverage audit result (fields depend on capture availability).

    ``scope`` (the active scope flags) is set on a ``no_capture`` or
    ``negative_response_only`` entry, whose absence of data is then relative to
    that scope rather than to the whole capture history.
    """

    ecu: str
    pid: str
    params: int
    verified: int
    no_capture: NotRequired[bool]
    negative_response_only: NotRequired[bool]
    negative_response: NotRequired[NegativeOnly]
    scope: NotRequired[list[str]]
    capture: NotRequired[dict[str, str | bool]]
    data_bytes: NotRequired[int]
    payload_len: NotRequired[int]
    frame_len: NotRequired[int]
    unmapped: NotRequired[list[int]]
    unverified_mapped: NotRequired[list[int]]
    incomplete_bitfields: NotRequired[list[BitfieldGap]]
    past_end: NotRequired[list[PastEnd]]
    support_map: NotRequired[SupportMapFinding]
    outside_map: NotRequired[list[OutsideMap]]
    support_map_past_end: NotRequired[bool]


def add_parser(subparsers):
    parser = subparsers.add_parser(
        NAME,
        aliases=ALIASES,
        help="Audit PID definitions for decoding gaps",
        description="Audit PID definitions for decoding gaps.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("Examples:")[1] if "Examples:" in __doc__ else "",
    )
    parser.add_argument(
        "ecu", nargs="?", help="Filter to one ECU (e.g. IGPM)"
    ).completer = _ecu_completer
    parser.add_argument(
        "pid", nargs="?", help="Filter to one PID (e.g. 22BC03)"
    ).completer = _pid_completer
    parser.add_argument("--all", action="store_true", help="Include fully-mapped PIDs (no gaps)")
    parser.add_argument(
        "--unmapped", action="store_true", help="Only report unmapped-byte findings"
    )
    parser.add_argument(
        "--unverified",
        action="store_true",
        help="Only report bytes mapped by an unverified signal (needs confirming)",
    )
    parser.add_argument(
        "--bitfields",
        action="store_true",
        help="Only report bytes with undecoded bits (partial bitfields). A byte "
        "some signal also reads whole is still reported, flagged '(also read whole)'",
    )
    parser.add_argument(
        "--no-capture", action="store_true", help="Only report PIDs with params but no capture"
    )
    parser.add_argument(
        "--health",
        action="store_true",
        help="Audit the values the defined signals decode instead of the bytes they read: "
        "values outside min/max, constant, moving only between recordings, only rising, "
        "duplicated, or a byte that reads better signed",
    )
    parser.add_argument("--json", action="store_true", help="Output as JSON")
    add_notation_arg(parser)
    add_scope_args(parser)
    parser.set_defaults(func=run)
    return parser


def variable_length_pids(pids_data: dict) -> frozenset[PidKey]:
    """``(ECU, PID)`` keys (upper-cased, like the ECU index) flagged ``variable_length:``."""
    return frozenset(
        (str(ecu).upper(), str(pid).upper())
        for ecu, ecu_def in (pids_data.get("ecus") or {}).items()
        for pid, pid_def in ((ecu_def or {}).get("pids") or {}).items()
        if (pid_def or {}).get("variable_length")
    )


def snapshot_only_pids(pids_data: dict) -> frozenset[PidKey]:
    """``(ECU, PID)`` keys flagged ``snapshot_only:``, whose replies come from DTC snapshots."""

    return frozenset(
        (str(ecu).upper(), str(pid).upper())
        for ecu, ecu_def in (pids_data.get("ecus") or {}).items()
        for pid, pid_def in ((ecu_def or {}).get("pids") or {}).items()
        if is_snapshot_only(pid_def or {})
    )


def _declared_map(pid_entry) -> MapDecl | None:
    """The PID's declared support map; a malformed one is ``validate``'s to report, not ours."""
    try:
        return declaration({"support_map": pid_entry.get("support_map")})
    except SupportMapError:
        return None


def audit(
    ecu_index: dict,
    captures: CoverageCaptures,
    ecu_filter: str | None = None,
    pid_filter: str | None = None,
    scope: list[str] | None = None,
) -> list[CoverageEntry]:
    """One :class:`CoverageEntry` per defined PID with signals, before category filters."""
    results: list[CoverageEntry] = []
    for ecu in sorted(ecu_index):
        if ecu_filter and ecu != ecu_filter:
            continue
        for pid in sorted(ecu_index[ecu]["pids"]):
            if pid_filter and pid != pid_filter:
                continue
            parameters = ecu_index[ecu]["pids"][pid]["parameters"]
            if not parameters:
                continue
            entry: CoverageEntry = {
                "ecu": ecu,
                "pid": pid,
                "params": len(parameters),
                "verified": sum(1 for p in parameters.values() if p.get("verified")),
            }
            cap = captures.payloads.get((ecu, pid))
            if cap is None:
                nrc = captures.negative_only.get((ecu, pid))
                if nrc is None:
                    entry["no_capture"] = True
                else:
                    entry["negative_response_only"] = True
                    entry["negative_response"] = nrc
                if scope:
                    entry["scope"] = list(scope)
            else:
                entry = {
                    **entry,
                    "capture": {
                        "date": cap["date"],
                        "file": cap["file"],
                        "may_include_padding": cap.get("may_include_padding", False),
                    },
                    **analyze_pid(
                        parameters,
                        cap["payload"],
                        subfunction_bytes(pid),
                        _declared_map(ecu_index[ecu]["pids"][pid]),
                    ),
                }
            results.append(entry)
    return results


def keep(e: CoverageEntry, args) -> bool:
    """Whether ``e`` survives the category flags (``--unmapped``/``--bitfields``/…)."""
    if e.get("no_capture") or e.get("negative_response_only"):
        return not (args.unmapped or args.unverified or args.bitfields)
    if args.no_capture:
        return False
    has_unmapped = bool(e.get("unmapped"))
    has_unverified = bool(e.get("unverified_mapped"))
    has_bits = bool(e.get("incomplete_bitfields"))
    if args.unmapped:
        return has_unmapped
    if args.unverified:
        return has_unverified
    if args.bitfields:
        return has_bits
    if args.all:
        return True
    return (
        has_unmapped
        or has_unverified
        or has_bits
        or bool(e.get("past_end"))
        or any(not o["continuation"] for o in e.get("outside_map") or [])
        or bool(e.get("support_map_past_end"))
    )


def audit_health(args, since, until, ecu_filter: str | None, pid_filter: str | None):
    """Findings per signal: ``[(ecu, pid, name, verified, [Finding, ...])]``, plus the count checked."""
    ecu_index = build_ecu_index(load_pids(profile=active()))
    scope = CaptureScope(
        since,
        until,
        getattr(args, "state", None),
        getattr(args, "label", None),
        load_all_captures(profile=active()),
    )
    specs = [
        (ecu, pid)
        for ecu in sorted(ecu_index)
        for pid in sorted(ecu_index[ecu]["pids"])
        if (not ecu_filter or ecu == ecu_filter)
        and (not pid_filter or pid == pid_filter)
        and ecu_index[ecu]["pids"][pid]["parameters"]
    ]
    loaded = scope.load(specs)
    untimed = scope.untimed()
    rows: list[tuple[str, str, str, bool, list[Finding]]] = []
    candidates: dict[SignalKey, list[TimePoint]] = {}
    checked = 0
    for (ecu, pid), lp in loaded.items():
        if not lp.captures:
            continue
        params = ecu_index[ecu]["pids"][pid]["parameters"]
        series = numeric_series(lp, params)
        twins = {n: [m for m in g if m != n] for g in duplicate_groups(series) for n in g}
        for name, points in series.items():
            checked += 1
            param = params[name]
            findings = signal_findings(name, param, points, twins, untimed.get((ecu, pid), []))
            if is_bare_byte(param) and reads_narrower_signed(points) is not None:
                candidates[(ecu, pid, name)] = points
            rows.append((ecu, pid, name, bool(param.get("verified")), findings))
    if candidates:
        anchors = every_signal(ecu_index, scope)
        signed = signed_findings(candidates, anchors)
        rows = [
            (e, p, n, v, [*f, signed[(e, p, n)]] if (e, p, n) in signed else f)
            for e, p, n, v, f in rows
        ]
    return [r for r in rows if r[4]], checked


def run_health(args, since, until, ecu_filter, pid_filter, scoped: bool) -> int:
    rows, checked = audit_health(args, since, until, ecu_filter, pid_filter)
    if args.json:
        json.dump(
            [
                {
                    "ecu": e,
                    "pid": p,
                    "signal": n,
                    "verified": v,
                    "findings": [{"kind": f.kind, "detail": f.detail, **f.data} for f in found],
                }
                for e, p, n, v, found in rows
            ],
            sys.stdout,
            indent=2,
            default=str,
        )
        print()
        return 0
    if not checked:
        messages.note("no timed captures of a defined signal in scope")
    render_health(rows, checked, scoped)
    return 0


def run(args) -> int:
    since, until, err = resolve_scope_bounds(args)
    if err:
        messages.error(f"{err}")
        return 2
    if args.health and (args.unmapped or args.unverified or args.bitfields or args.no_capture):
        messages.error(
            "--health audits values: it cannot combine with --unmapped, --unverified, "
            "--bitfields or --no-capture"
        )
        return 2

    # Accept an ECU-registry alias (e.g. MDPS for EPS) or any case, matching
    # `canair captures`/`decode`. Canonicalises to the ecus/ key before filtering.
    ecu_filter = canonical_ecu_name_safe(args.ecu, profile=active()).upper() if args.ecu else None
    pid_filter = args.pid.upper() if args.pid else None
    scope = active_scope_flags(args)

    if args.health:
        return run_health(args, since, until, ecu_filter, pid_filter, scoped=bool(scope))

    pids_data = load_pids(profile=active())
    ecu_index = build_ecu_index(pids_data)
    captures = load_coverage_captures(
        since,
        until,
        state=getattr(args, "state", None),
        label=getattr(args, "label", None),
        variable_length=variable_length_pids(pids_data),
        snapshot_only=snapshot_only_pids(pids_data),
    )
    results = audit(ecu_index, captures, ecu_filter, pid_filter, scope)
    results = [e for e in results if keep(e, args)]

    if args.json:
        json.dump(results, sys.stdout, indent=2, default=str)
        print()
        return 0
    render_text(results, args.notation, scoped=bool(scope))
    return 0
