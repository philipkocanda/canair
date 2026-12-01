"""``canair pids`` kinds that set a PID's own fields."""

from __future__ import annotations

import argparse

from canair.captures.sensitive_purge import purge_dir
from canair.cli.commands._edit import add_edit_args, run_edit
from canair.cli.profile_context import active, target_profile
from canair.core.edit_errors import EditError, translate
from canair.ecus.pid_status import PID_STATUSES
from canair.ecus.pids import INHERITED_PARAM_FIELDS
from canair.ecus.response_frames import FIELD as FRAMES
from canair.privacy.sensitive import profile_set
from canair.render import ansi
from canair.uds.support_map import MapDecl, SupportMapError
from canair.variants.revisions import PID_OVERRIDE_FIELDS
from canair.yaml_edit.echo import echo_edit
from canair.yaml_edit.pids import (
    set_monitor_once,
    set_pid_defaults,
    set_pid_notes,
    set_pid_period,
    set_pid_states,
    set_pid_status,
    set_pid_variable_length,
    set_response_frames,
    set_sensitive,
    set_snapshot_only,
    set_support_map,
)

from .common import (
    ECU_HELP,
    PID_HELP,
    add_revision_arg,
    apply_in_scope,
    int_or_clear,
    set_revision_fields,
    words_verb,
)


def add_parsers(sub) -> None:
    """Register the kinds of this group under ``canair pids``."""
    sps = sub.add_parser("set-pid-status", help="Set a PID's lifecycle status")
    sps.add_argument("ecu", help=ECU_HELP)
    sps.add_argument("pid", help=PID_HELP)
    sps.add_argument("status", choices=list(PID_STATUSES), help="New lifecycle status")
    add_edit_args(sps)
    sps.set_defaults(_pids_func=cmd_set_pid_status)

    spv = sub.add_parser(
        "set-pid-variable-length",
        help="Flag a PID as returning legitimately variable-length responses",
    )
    spv.add_argument("ecu", help=ECU_HELP)
    spv.add_argument("pid", help=PID_HELP)
    spv.add_argument(
        "value",
        choices=["true", "false"],
        help="true = variable-length (a short payload is not truncation, and no frame "
        "count is ever requested or recorded; drops any response_frames count); "
        "false = clear the flag (fixed-length, the default)",
    )
    add_edit_args(spv)
    spv.set_defaults(_pids_func=cmd_set_pid_variable_length)

    smo = sub.add_parser(
        "set-monitor-once",
        help="Read a PID once successfully per monitor segment",
        description=(
            "After the first positive response, monitor retains the value without polling it "
            "again, even on a fixed schedule. Until then it retries every --interval. It is "
            "read once more when a saved segment starts, after a reconnect and when its "
            "definition changes. This does not affect read or the WiCAN AutoPID cadence."
        ),
    )
    smo.add_argument("ecu", help=ECU_HELP)
    smo.add_argument("pid", help=PID_HELP)
    smo.add_argument("value", choices=["true", "false"], help="true = once; false = clear")
    add_edit_args(smo)
    smo.set_defaults(_pids_func=cmd_set_monitor_once)

    sso = sub.add_parser(
        "set-snapshot-only",
        help="Mark a DID as served only inside a DTC snapshot (decoded by canair dtc)",
        description=(
            "Record that the ECU serves this service-22 DID only inside a DTC snapshot: a live "
            "read draws an NRC, but the snapshot data `canair dtc` reads decodes with the PID's "
            "signals. A snapshot-only PID is never polled in a bare-ECU sweep and never "
            "shipped to the device. --length gives the DID's data length in a snapshot record, "
            "which a record holding several DIDs needs (a one-DID record is self-describing). "
            "--clear removes the mark and the length."
        ),
    )
    sso.add_argument("ecu", help=ECU_HELP)
    sso.add_argument("pid", help="The DID's read PID, e.g. 224710")
    sso.add_argument("--length", type=int, help="Data length in a snapshot record, in bytes")
    sso.add_argument("--clear", action="store_true", help="Remove snapshot_only and the length")
    add_edit_args(sso)
    sso.set_defaults(_pids_func=cmd_set_snapshot_only)

    sse = sub.add_parser(
        "set-sensitive",
        help="Mark a PID or signal as sensitive: masked on screen, never saved or shared",
        description=(
            "Mark a PID (or, with --param, one of its signals) whose value identifies the "
            "car or its owner like a VIN does — e.g. the CCM's EVCCID, which Autocharge "
            "chargers bill against. Its reply is shown as ***** (`canair read --reveal` "
            "shows it), never written to captures/, and left out of contribute, the blind "
            "strip, the docs explorer and the WiCAN AutoPID export. A sensitive signal "
            "masks only the reply bytes it reads (shown as **), and the whole reply is still "
            "never saved."
        ),
    )
    sse.add_argument("ecu", help=ECU_HELP)
    sse.add_argument("pid", help=PID_HELP)
    sse.add_argument("value", choices=["true", "false"], help="true = sensitive; false = clear")
    sse.add_argument("--param", metavar="NAME", help="Flag this signal instead of the whole PID")
    add_edit_args(sse)
    sse.set_defaults(_pids_func=cmd_set_sensitive)

    ssm = sub.add_parser(
        "set-support-map",
        help="Declare where a PID's support map sits (which following bits/bytes are signals)",
        description=(
            "Record that the PID's data starts with a constant support map: LENGTH bytes at "
            "data offset AT (counted after the SID and DID echo) marking which of the data that "
            "follows are real signals: one map bit per data bit (--unit bit), per data byte "
            "(--unit byte), or per parameter of the record whatever its width (--unit field, "
            "the service-21 pages), most significant bit first. A field map may count from the "
            "least significant bit (--order lsb) and, in a record of more than 32 parameters, "
            "carry further bitmaps (--also-at). `canair investigate ECU --support-map` finds "
            "and scores candidates and prints the exact command; `canair coverage` then stops "
            "reporting bytes and bits the map says carry no signal. --clear removes the "
            "declaration."
        ),
    )
    ssm.add_argument("ecu", help=ECU_HELP)
    ssm.add_argument("pid", help=PID_HELP)
    ssm.add_argument("--at", type=int, help="Data offset of the first map byte (usually 0)")
    ssm.add_argument("--length", type=int, help="Map length in bytes (1-4)")
    ssm.add_argument("--unit", choices=["bit", "byte", "field"], help="What one map bit marks")
    ssm.add_argument(
        "--order",
        choices=["msb", "lsb"],
        default="msb",
        help="Which map bit is the first (default msb; lsb only with --unit field)",
    )
    ssm.add_argument(
        "--also-at",
        metavar="OFFSETS",
        help="Comma-separated data offsets of further bitmaps (--unit field only)",
    )
    ssm.add_argument("--clear", action="store_true", help="Remove the declaration")
    add_edit_args(ssm)
    ssm.set_defaults(_pids_func=cmd_set_support_map)

    spp = sub.add_parser(
        "set-pid-period",
        help="Set how often the WiCAN AutoPID re-polls a PID (ms)",
        description=(
            "Set the PID's AutoPID polling interval in milliseconds. It applies only to "
            "the profile shipped to the device (`wican autopid write`) and dynamic `monitor` "
            "uses half this interval. `read` ignores it. 0 is refused because "
            "the firmware treats it as unset and substitutes a default."
        ),
    )
    spp.add_argument("ecu", help=ECU_HELP)
    spp.add_argument("pid", help=PID_HELP)
    spp.add_argument(
        "value",
        metavar="MS|clear",
        help="interval in milliseconds (int >= 1), or 'clear' to remove it (device default 5000)",
    )
    add_revision_arg(spp, "period")
    add_edit_args(spp)
    spp.set_defaults(_pids_func=cmd_set_pid_period)

    sst = sub.add_parser(
        "set-pid-states",
        help="Set the power states a PID answers in (its vehicle_states)",
        description=(
            "Set the vehicle states (from the profile's vehicle_states.yaml) in which the PID "
            "answers. The states replace the PID's current list. 'clear' removes the field, so "
            "the PID inherits the ECU's states."
        ),
    )
    sst.add_argument("ecu", help=ECU_HELP)
    sst.add_argument("pid", help=PID_HELP)
    sst.add_argument(
        "states",
        nargs="+",
        metavar="STATE|clear",
        help="one or more states, e.g. IG3 or READY CHARGING; or 'clear' alone",
    )
    add_edit_args(sst)
    sst.set_defaults(_pids_func=cmd_set_pid_states)

    srf = sub.add_parser(
        "set-response-frames",
        help="Set how many CAN frames a PID's response occupies (skips the adapter's wait)",
    )
    srf.add_argument("ecu", help=ECU_HELP)
    srf.add_argument("pid", help=PID_HELP)
    srf.add_argument(
        "value",
        metavar="N|clear",
        help="frame count (int >= 1), or 'clear' to remove it. Normally maintained "
        "automatically by the live commands once a count is confirmed on the wire",
    )
    add_revision_arg(srf, "count")
    add_edit_args(srf)
    srf.set_defaults(_pids_func=cmd_set_response_frames)

    spn = sub.add_parser(
        "set-pid-notes",
        help="Set (or clear) a PID's free-text notes",
        description=(
            "Set the PID-level notes: — the record of what the page is and what is "
            "known about it. It goes stale as decoding progresses, so keep it "
            "current.\n\n"
            "Omit VALUE to clear the field. Short notes stay inline; longer ones "
            "become a word-wrapped folded block scalar. An existing note keeps its "
            "position; a new one is inserted above parameters:."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    spn.add_argument("ecu", help=ECU_HELP)
    spn.add_argument("pid", help=PID_HELP)
    spn.add_argument(
        "value",
        nargs="?",
        help="New notes text (omit to clear the field)",
    )
    add_revision_arg(spn, "notes")
    add_edit_args(spn)
    spn.set_defaults(_pids_func=cmd_set_pid_notes)

    spd = sub.add_parser(
        "set-pid-defaults",
        help="Set fields every parameter of a PID inherits (unit, min, max, verified, source…)",
        description=(
            "Set PID-level defaults: a field stated on the PID applies to every parameter "
            "that sets none of its own, so a group such as the BMS cell voltages states "
            "`unit: V`, `min`, `max` and `verified` once. A parameter's own value, including "
            "an explicit empty one, still wins. Notes are not shared: a PID's describe the "
            "page, a parameter's the signal. --clear removes a default. "
            "`hoist-defaults` finds repetition you already have."
        ),
    )
    spd.add_argument("ecu", help=ECU_HELP)
    spd.add_argument("pid", help=PID_HELP)
    spd.add_argument("--unit", help="Unit every signal of the PID inherits")
    spd.add_argument("--min", help="Lowest plausible value every signal inherits")
    spd.add_argument("--max", help="Highest plausible value every signal inherits")
    ver = spd.add_mutually_exclusive_group()
    ver.add_argument(
        "--verified",
        dest="verified",
        action="store_true",
        default=None,
        help="Every signal without its own setting counts as checked against the car",
    )
    ver.add_argument(
        "--unverified",
        dest="verified",
        action="store_false",
        help="Every signal without its own setting counts as not yet checked",
    )
    spd.add_argument("--source", help="Where the page's decoding came from")
    spd.add_argument("--source-link", action="append", metavar="URL", help="Repeatable")
    spd.add_argument(
        "--clear",
        action="append",
        choices=list(INHERITED_PARAM_FIELDS),
        metavar="FIELD",
        help="Remove a PID-level default (repeatable): " + ", ".join(INHERITED_PARAM_FIELDS),
    )
    add_revision_arg(spd, "verified, source and source_links")
    add_edit_args(spd)
    spd.set_defaults(_pids_func=cmd_set_pid_defaults)


def cmd_set_pid_status(args: argparse.Namespace) -> int:
    return run_edit(
        lambda: set_pid_status(
            args.ecu, args.pid, args.status, pids_dir=args.dir, profile=target_profile(args)
        ),
        f"{args.ecu} {args.pid} status -> {args.status}",
        args=args,
    )


def cmd_set_pid_variable_length(args: argparse.Namespace) -> int:
    value = args.value == "true"

    state = "true" if value else "false (cleared)"
    return run_edit(
        lambda: set_pid_variable_length(
            args.ecu, args.pid, value, pids_dir=args.dir, profile=target_profile(args)
        ),
        f"{args.ecu} {args.pid} variable_length -> {state}",
        args=args,
    )


def cmd_set_snapshot_only(args: argparse.Namespace) -> int:
    value = not args.clear

    if not value:
        state = "cleared"
    else:
        state = "true" + (f", snapshot_length {args.length}" if args.length is not None else "")
    return run_edit(
        lambda: set_snapshot_only(
            args.ecu,
            args.pid,
            value,
            length=args.length,
            pids_dir=args.dir,
            profile=target_profile(args),
        ),
        f"{args.ecu} {args.pid} snapshot_only -> {state}",
        args=args,
    )


def cmd_set_sensitive(args: argparse.Namespace) -> int:
    value = args.value == "true"

    def do():
        set_sensitive(
            args.ecu,
            args.pid,
            value,
            param=args.param,
            pids_dir=args.dir,
            profile=target_profile(args),
        )

    fpath = apply_in_scope(args, do)
    what = f"{args.ecu} {args.pid}" + (f" {args.param}" if args.param else "")
    state = "true" if value else "false (cleared)"
    echo_edit(f"{what} sensitive -> {state}", fpath)
    if value:
        found = sum(
            r.removed
            for r in purge_dir(active().captures_dir, profile_set(profile=active()), dry_run=True)
        )
        if found:
            print(
                f"  {ansi.YELLOW}{found} stored capture(s) of it — now hidden from every "
                f"command; remove them with `canair captures purge-sensitive`.{ansi.RESET}"
            )
    return 0


def _int_list(text: str) -> list[int]:
    try:
        return [int(v) for v in text.split(",") if v.strip()]
    except ValueError:
        raise EditError("--also-at takes comma-separated integers") from None


def cmd_set_support_map(args: argparse.Namespace) -> int:
    decl = None
    if not args.clear:
        if args.at is None or args.length is None or args.unit is None:
            raise EditError("give --at, --length and --unit, or --clear")
        raw = {"at": args.at, "length": args.length, "unit": args.unit, "order": args.order}
        if args.also_at:
            raw["also_at"] = _int_list(args.also_at)
        with translate(SupportMapError, EditError):
            decl = MapDecl.from_mapping(raw)

    state = decl.flow() if decl else "cleared"
    return run_edit(
        lambda: set_support_map(
            args.ecu, args.pid, decl, pids_dir=args.dir, profile=target_profile(args)
        ),
        f"{args.ecu} {args.pid} support_map -> {state}",
        args=args,
    )


def cmd_set_monitor_once(args: argparse.Namespace) -> int:
    value = args.value == "true"

    state = "true" if value else "false (cleared)"
    return run_edit(
        lambda: set_monitor_once(
            args.ecu, args.pid, value, pids_dir=args.dir, profile=target_profile(args)
        ),
        f"{args.ecu} {args.pid} monitor_once -> {state}",
        args=args,
    )


def cmd_set_pid_period(args: argparse.Namespace) -> int:
    value = int_or_clear(args.value)

    state = "cleared (device default 5000)" if value is None else f"{value} ms"
    if getattr(args, "revision", None):
        if value is not None and value < 1:
            raise EditError(f"period must be >= 1 ms, got {value}")
        fields, clear = ({}, ["period"]) if value is None else ({"period": value}, [])
        return set_revision_fields(args, fields, clear, f"period -> {state}")
    return run_edit(
        lambda: set_pid_period(
            args.ecu, args.pid, value, pids_dir=args.dir, profile=target_profile(args)
        ),
        f"{args.ecu} {args.pid} period -> {state}",
        args=args,
    )


def cmd_set_pid_states(args: argparse.Namespace) -> int:
    if [s.lower() for s in args.states] == ["clear"]:
        states = None
    elif any(s.lower() == "clear" for s in args.states):
        raise EditError("'clear' cannot be combined with states")
    else:
        states = args.states

    shown = "cleared (inherits the ECU's states)" if states is None else ", ".join(states)
    return run_edit(
        lambda: set_pid_states(
            args.ecu, args.pid, states, pids_dir=args.dir, profile=target_profile(args)
        ),
        f"{args.ecu} {args.pid} vehicle_states -> {shown}",
        args=args,
    )


def cmd_set_response_frames(args: argparse.Namespace) -> int:
    value = int_or_clear(args.value)

    state = "cleared" if value is None else str(value)
    if getattr(args, "revision", None):
        if value is not None and value < 1:
            raise EditError(f"response_frames must be >= 1, got {value}")
        fields, clear = ({}, [FRAMES]) if value is None else ({FRAMES: value}, [])
        return set_revision_fields(args, fields, clear, f"response_frames -> {state}")
    return run_edit(
        lambda: set_response_frames(
            args.ecu, args.pid, value, pids_dir=args.dir, profile=target_profile(args)
        ),
        f"{args.ecu} {args.pid} response_frames -> {state}",
        args=args,
    )


def cmd_set_pid_notes(args: argparse.Namespace) -> int:
    notes = args.value

    what = words_verb(notes)
    if getattr(args, "revision", None):
        text = " ".join((notes or "").split())
        fields, clear = ({"notes": text}, []) if text else ({}, ["notes"])
        return set_revision_fields(args, fields, clear, f"notes {what}")
    return run_edit(
        lambda: set_pid_notes(
            args.ecu, args.pid, notes, pids_dir=args.dir, profile=target_profile(args)
        ),
        f"{args.ecu} {args.pid} notes {what}",
        args=args,
    )


def cmd_set_pid_defaults(args: argparse.Namespace) -> int:
    fields = {
        "unit": args.unit,
        "min": args.min,
        "max": args.max,
        "verified": args.verified,
        "source": args.source,
        "source_links": args.source_link or None,
    }
    fields = {k: v for k, v in fields.items() if v is not None}
    clear = args.clear or []

    detail = ", ".join([*fields, *(f"-{c}" for c in clear)])
    if getattr(args, "revision", None):
        shared = [f for f in (*fields, *clear) if f not in PID_OVERRIDE_FIELDS]
        if shared:
            raise EditError(f"{', '.join(shared)} cannot differ by revision")
        if not fields and not clear:
            raise EditError("nothing to set: give a field or --clear")
        return set_revision_fields(args, fields, clear, f"defaults: {detail}")
    return run_edit(
        lambda: set_pid_defaults(
            args.ecu, args.pid, fields, clear=clear, pids_dir=args.dir, profile=target_profile(args)
        ),
        f"{args.ecu} {args.pid} defaults: {detail}",
        args=args,
    )
