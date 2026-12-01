"""``canair pids`` kinds that rename or remove a signal, or add, rename or remove a PID."""

from __future__ import annotations

import argparse

from canair.cli.commands._edit import add_edit_args, run_edit
from canair.cli.profile_context import active, target_profile
from canair.ecus.pid_status import PID_STATUSES
from canair.render import messages
from canair.states.refs import states_referencing
from canair.yaml_edit.echo import echo_edit
from canair.yaml_edit.pids import (
    add_pid,
    delete_parameter,
    delete_pid,
    rename_parameter,
    rename_pid,
)

from .common import ECU_HELP, PID_HELP, apply_in_scope, raw_ecu_def


def add_parsers(sub) -> None:
    """Register the kinds of this group under ``canair pids``."""
    rn = sub.add_parser("rename-param", help="Rename a signal (key only; fields preserved)")
    rn.add_argument("ecu", help=ECU_HELP)
    rn.add_argument("pid", help=PID_HELP)
    rn.add_argument("old", help="Current signal name")
    rn.add_argument("new", help="New signal name")
    add_edit_args(rn)
    rn.set_defaults(_pids_func=cmd_rename_param)

    rm = sub.add_parser("rm-param", help="Remove a signal")
    rm.add_argument("ecu", help=ECU_HELP)
    rm.add_argument("pid", help=PID_HELP)
    rm.add_argument("name", help="Signal name to remove")
    add_edit_args(rm)
    rm.set_defaults(_pids_func=cmd_rm_param)

    rnp = sub.add_parser("rename-pid", help="Rename a PID key (e.g. B002 -> 22B002)")
    rnp.add_argument("ecu", help=ECU_HELP)
    rnp.add_argument("old", help="Current PID code")
    rnp.add_argument("new", help="New PID code (hex, e.g. 22B002)")
    add_edit_args(rnp)
    rnp.set_defaults(_pids_func=cmd_rename_pid)

    rmp = sub.add_parser("rm-pid", help="Remove a whole PID (header, status, parameters)")
    rmp.add_argument("ecu", help=ECU_HELP)
    rmp.add_argument("pid", help=PID_HELP)
    add_edit_args(rmp)
    rmp.set_defaults(_pids_func=cmd_rm_pid)

    adp = sub.add_parser(
        "add-pid", help="Create a new parameter-less PID (discovery/identity placeholder)"
    )
    adp.add_argument("ecu", help=ECU_HELP)
    adp.add_argument("pid", help="PID code, hex (e.g. 21F2)")
    adp.add_argument(
        "--status",
        choices=list(PID_STATUSES),
        default="draft",
        help="PID lifecycle (default: draft — swept/queryable but not shipped)",
    )
    adp.add_argument(
        "--prereq",
        "--vehicle-states",
        dest="prereq",
        action="append",
        type=str.upper,
        help="Power state(s) in which this PID responds (repeatable). Validated "
        "against the profile's vehicle-state vocabulary at write time.",
    )
    adp.add_argument("--period", type=int, help="Polling interval in ms")
    adp.add_argument("--notes", help="Freeform notes for the PID")
    add_edit_args(adp)
    adp.set_defaults(_pids_func=cmd_add_pid)


def _warn_state_predicates(ecu: str, param: str, consequence: str, hint: str) -> None:
    """Warn when a vehicle-state ``when:`` predicate reads the signal just edited.

    A predicate references a signal by name, so renaming or removing that signal
    silently stops the state from ever matching — a missing signal is
    indistinguishable from a not-polled one at evaluation time (see
    :mod:`canair.states.refs`). ``canair validate states`` is the gate; this is the
    nudge at the moment the breakage is introduced.
    """
    try:
        states = states_referencing(ecu, param, profile=active())
    except Exception:
        return  # never let an advisory check fail a successful write
    if not states:
        return
    messages.warning(
        f"vehicle_states.yaml predicate(s) {', '.join(states)} read {ecu.upper()}.{param} "
        f"— {consequence}"
    )
    messages.hint(hint.removeprefix("fix: "))


def _warn_status_params(
    ecu: str, param: str, consequence: str, pids_dir, new: str | None = None
) -> None:
    """Warn when an ``iocontrol:`` entry reads the signal just renamed or removed.

    ``status_param`` names a signal of the same ECU, and nothing else checks that it
    still exists: ``canair io`` would silently show no status for the actuator.
    """
    try:
        ecu_def = raw_ecu_def(ecu, pids_dir)
    except Exception:
        return  # never let an advisory check fail a successful write
    pids = ecu_def.get("pids") or {}
    if any(param in ((p or {}).get("parameters") or {}) for p in pids.values()):
        return  # another PID of the ECU still defines the name
    dids = [
        str(did)
        for did, entry in (ecu_def.get("iocontrol") or {}).items()
        if isinstance(entry, dict) and entry.get("status_param") == param
    ]
    if not dids:
        return
    messages.warning(
        f"iocontrol entr{'y' if len(dids) == 1 else 'ies'} {', '.join(dids)} of {ecu.upper()} "
        f"read {param} as status_param — {consequence}"
    )
    target = new or "NAME"
    messages.hint(f"canair pids set-iocontrol {ecu.upper()} {dids[0]} --status-param {target}")


def cmd_rename_param(args: argparse.Namespace) -> int:
    def do():
        rename_parameter(
            args.ecu, args.pid, args.old, args.new, pids_dir=args.dir, profile=target_profile(args)
        )

    fpath = apply_in_scope(args, do)
    echo_edit(f"{args.ecu} {args.pid} {args.old} → {args.new}", fpath)
    _warn_state_predicates(
        args.ecu,
        args.old,
        "the rename leaves them permanently unmatched",
        f"fix: canair states set-predicate NAME EXPR (with {args.old} → {args.new})",
    )
    _warn_status_params(
        args.ecu, args.old, "the rename leaves them without a status", args.dir, new=args.new
    )
    return 0


def cmd_rm_param(args: argparse.Namespace) -> int:
    def do():
        delete_parameter(
            args.ecu, args.pid, args.name, pids_dir=args.dir, profile=target_profile(args)
        )

    fpath = apply_in_scope(args, do)
    echo_edit(f"removed {args.ecu} {args.pid} {args.name}", fpath)
    _warn_state_predicates(
        args.ecu,
        args.name,
        "the removal leaves them permanently unmatched",
        "fix: canair states set-predicate NAME EXPR (or clear it: canair states "
        "set-predicate NAME)",
    )
    _warn_status_params(args.ecu, args.name, "the removal leaves them without a status", args.dir)
    return 0


def cmd_rename_pid(args: argparse.Namespace) -> int:
    return run_edit(
        lambda: rename_pid(
            args.ecu, args.old, args.new, pids_dir=args.dir, profile=target_profile(args)
        ),
        f"{args.ecu} {args.old} → {args.new}",
        args=args,
    )


def cmd_rm_pid(args: argparse.Namespace) -> int:
    return run_edit(
        lambda: delete_pid(args.ecu, args.pid, pids_dir=args.dir, profile=target_profile(args)),
        f"removed {args.ecu} {args.pid}",
        args=args,
    )


def cmd_add_pid(args: argparse.Namespace) -> int:
    return run_edit(
        lambda: add_pid(
            args.ecu,
            args.pid,
            status=args.status,
            vehicle_states=args.prereq or None,
            period=args.period,
            notes=args.notes,
            pids_dir=args.dir,
            profile=target_profile(args),
        ),
        f"{args.ecu} {args.pid} [{args.status}]",
        args=args,
    )
