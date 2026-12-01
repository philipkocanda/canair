"""``canair pids upsert-param``: add a signal, or change the given fields of one."""

from __future__ import annotations

import argparse

from canair.analysis.signal_range import capture_range
from canair.cli.commands._edit import add_edit_args, edit_scope
from canair.cli.profile_context import active, target_profile
from canair.core.edit_errors import EditError
from canair.ecus.pids import effective_param
from canair.ecus.signal_category import CATEGORIES, QUANTITY_CATEGORIES
from canair.render import ansi
from canair.variants.revisions import SIGNAL_OVERRIDE_FIELDS
from canair.yaml_edit.echo import echo_edit
from canair.yaml_edit.pids import REMOVABLE_PARAM_FIELDS, upsert_parameter
from canair.yaml_edit.revisions import set_gate, set_override

from .common import ECU_HELP, PID_HELP, apply_in_scope, raw_ecu_def


def add_parsers(sub) -> None:
    """Register ``upsert-param`` under ``canair pids``."""
    up = sub.add_parser("upsert-param", help="Add or update a signal")
    up.add_argument("ecu", help=ECU_HELP)
    up.add_argument("pid", help=PID_HELP)
    up.add_argument("name", help="Signal name, e.g. BATTERY_VOLTAGE")
    up.add_argument(
        "expression",
        nargs="?",
        help='WiCAN expression that decodes the signal, e.g. "[B10:B11]/10". Omit it to '
        "change only the given fields of an existing signal",
    )
    up.add_argument("--unit", help="Unit of the decoded value, e.g. V, A, kW, °C, %%")
    up.add_argument(
        "--category",
        choices=[*CATEGORIES, ""],
        metavar="CATEGORY",
        help="What the signal measures or represents, only where the unit does not say it: "
        + ", ".join(c for c in CATEGORIES if c not in QUANTITY_CATEGORIES)
        + " (or a quantity, when there is no unit). A two-state one (door, lock…) also "
        "needs --value 0=LABEL --value 1=LABEL. Pass an empty string to remove it",
    )
    up.add_argument(
        "--mqtt-topic",
        dest="mqtt_topic",
        help="Legacy, inert Home Assistant name for the signal (read by no code); "
        "to stream a signal use --send-to",
    )
    up.add_argument(
        "--send-to",
        dest="send_to",
        metavar="TOPIC",
        help="Full MQTT topic the WiCAN publishes this signal to on every poll, instead of "
        "only in the AutoPID batch (e.g. wican/car/stream/battery_power). Must be unique "
        "across shipped signals. Pass an empty string to stop streaming the signal",
    )
    up.add_argument("--min", help="Lowest plausible decoded value")
    up.add_argument("--max", help="Highest plausible decoded value")
    up.add_argument("--source", help="Where the decoding came from, e.g. a service manual")
    up.add_argument(
        "--source-link",
        action="append",
        metavar="URL",
        help="Reference for --source (repeatable)",
    )
    up.add_argument("--display", help="Text shown beside the decoded value (free text)")
    up.add_argument("--notes", help="Free-text notes for this signal only")
    up.add_argument(
        "--type",
        dest="ptype",
        choices=["numeric", "enum", "bitmask", "ascii", "date", "bcd"],
        help="Typed decoding: enum/bitmask/ascii/date/bcd (default numeric). "
        "See --value / --bit for the enum/bitmask maps.",
    )
    up.add_argument(
        "--value",
        dest="values",
        action="append",
        metavar="RAW=LABEL",
        help="Enum mapping (repeatable), e.g. --value 33=park --value 40=drive. Replaces the "
        "signal's whole values: map, so give every entry",
    )
    up.add_argument(
        "--bit",
        dest="bits",
        action="append",
        metavar="INDEX=LABEL",
        help="Bitmask mapping (repeatable, 0=LSB), e.g. --bit 5=driver --bit 7=trunk. Replaces "
        "the signal's whole bits: map, so give every entry",
    )
    ver = up.add_mutually_exclusive_group()
    ver.add_argument(
        "--verified",
        dest="verified",
        action="store_true",
        default=None,
        help="Mark the decoding as checked against the car",
    )
    ver.add_argument(
        "--unverified",
        dest="verified",
        action="store_false",
        help="Mark the decoding as a guess not yet checked against the car",
    )
    ship = up.add_mutually_exclusive_group()
    ship.add_argument(
        "--ship",
        dest="ship",
        action="store_true",
        default=None,
        help="Ship the signal to the WiCAN device profile (the default)",
    )
    ship.add_argument(
        "--no-ship",
        dest="ship",
        action="store_false",
        help="Keep off the device (still polled, decoded and captured)",
    )
    up.add_argument(
        "--revision",
        metavar="ID",
        help="The ECU revision this was seen on: an existing signal gets the given fields "
        "under per_revision.ID (the rest stay shared); a new one is created gated to "
        "revisions: [ID], never claimed for every revision",
    )
    up.add_argument(
        "--clear",
        action="append",
        choices=list(REMOVABLE_PARAM_FIELDS),
        metavar="FIELD",
        help="Remove a field from the signal (repeatable): "
        + ", ".join(REMOVABLE_PARAM_FIELDS)
        + ". A removed unit, min, max, source, source_links or verified falls back to the "
        "PID's default; a removed type makes the signal numeric. With --revision, removes the "
        "field from that revision's override",
    )
    add_edit_args(up)
    up.set_defaults(_pids_func=cmd_upsert_param)


def _parse_pairs(raw: list[str] | None, kind: str) -> dict | None:
    """Parse repeatable ``KEY=LABEL`` CLI args into an int-keyed dict."""
    if not raw:
        return None
    out: dict[int, str] = {}
    for item in raw:
        if "=" not in item:
            raise EditError(f"--{kind} expects KEY=LABEL, got {item!r}")
        k, _, v = item.partition("=")
        try:
            out[int(k.strip(), 0)] = v.strip()
        except ValueError:
            raise EditError(f"--{kind} key must be an integer, got {k!r}") from None
    return out


def _echo_capture_range(ecu: str, pid: str, name: str, param: dict) -> None:
    """Print the just-written param's decoded value range across existing captures.

    A passive sanity-check echoed after a successful ``upsert-param``: a wrong
    byte offset (e.g. a WiCAN Bnn landing on an ISO-TP PCI framing byte) shows up
    immediately as a nonsensical ``constant`` or an error, instead of being
    silently persisted. Never fails the write — any problem loading/decoding
    captures is swallowed (the edit already succeeded and was validated).
    """
    try:
        found = capture_range(ecu, pid, name, param, profile=active())
        if not found.captures:
            print(
                f"    {ansi.DIM}(no captures for {ecu} {pid} yet — expression unverified)"
                f"{ansi.RESET}"
            )
            return

        displays, values, err = found.displays, found.values, found.error
        unit = param.get("unit") or ""
        if displays:
            shown = "  ".join(displays[:6]) + ("  …" if len(displays) > 6 else "")
            tag = "(constant)" if len(displays) == 1 else f"({len(displays)} values)"
            print(f"    {ansi.DIM}captures:{ansi.RESET} {shown}  {ansi.DIM}{tag}{ansi.RESET}")
        elif values:
            mn, mx = min(values), max(values)
            if mn == mx:
                print(
                    f"    {ansi.YELLOW}captures: constant {mn:g}{unit}{ansi.RESET}"
                    f"  {ansi.DIM}(check the offset if you expected variation){ansi.RESET}"
                )
            else:
                print(f"    {ansi.DIM}captures:{ansi.RESET} {mn:g}{unit} — {mx:g}{unit}")
        elif err:
            print(f"    {ansi.RED}captures: error — {err}{ansi.RESET}")
        else:
            print(f"    {ansi.DIM}(captures present but expression yielded no value){ansi.RESET}")
    except Exception:
        # Never let a sanity-check echo break a successful write.
        pass


def cmd_upsert_param(args: argparse.Namespace) -> int:
    values = _parse_pairs(args.values, "value")
    bits = _parse_pairs(args.bits, "bit")
    ptype = args.ptype
    # Infer type from the map if only --value/--bit was given.
    if ptype is None:
        if values is not None:
            ptype = "enum"
        elif bits is not None:
            ptype = "bitmask"

    revision = getattr(args, "revision", None)
    clear = getattr(args, "clear", None) or []
    if revision and _stored_signal(args.ecu, args.pid, args.name, args.dir) is not None:
        return _upsert_revision_override(args, ptype, values, bits, clear)

    def do():
        upsert_parameter(
            args.ecu,
            args.pid,
            args.name,
            args.expression,
            unit=args.unit,
            category=args.category,
            mqtt_topic=args.mqtt_topic,
            send_to=args.send_to,
            min=args.min,
            max=args.max,
            source=args.source,
            source_links=args.source_link or None,
            verified=args.verified,
            notes=args.notes,
            ship=args.ship,
            display=args.display,
            type=ptype,
            values=values,
            bits=bits,
            clear=clear,
            pids_dir=args.dir,
            profile=target_profile(args),
        )

    fpath = apply_in_scope(args, do)
    if revision:
        # A new signal seen on one revision exists only there until shown otherwise.
        _gate_new_signal(args, revision)
    echo_edit(f"{args.ecu} {args.pid} {args.name}", fpath)

    # Passive sanity-check: decode the stored signal against existing captures so a
    # wrong byte offset surfaces at write time (a PCI byte reads constant, etc.).
    param = _stored_signal(args.ecu, args.pid, args.name, args.dir)
    if param is not None:
        _echo_capture_range(args.ecu, args.pid, args.name, param)
    return 0


def _stored_signal(ecu: str, pid: str, name: str, pids_dir) -> dict | None:
    """The signal as the file now defines it, with its PID's defaults filled in."""
    pid_def = next(
        (
            d
            for k, d in (raw_ecu_def(ecu, pids_dir).get("pids") or {}).items()
            if str(k).upper() == pid.upper()
        ),
        None,
    )
    param = ((pid_def or {}).get("parameters") or {}).get(name)
    return effective_param(pid_def or {}, param) if isinstance(param, dict) else None


def _gate_new_signal(args: argparse.Namespace, revision: str) -> None:
    set_gate(args.ecu, args.pid, args.name, [revision], profile=active())


def _upsert_revision_override(
    args: argparse.Namespace, ptype, values, bits, clear: list[str]
) -> int:
    """``upsert-param --revision R`` on an existing signal: write ``per_revision.R``."""
    if args.dir is not None:
        raise EditError("--revision does not take --dir")
    fields: dict = {}
    for key, value in (
        ("expression", args.expression),
        ("unit", args.unit),
        ("min", args.min),
        ("max", args.max),
        ("source", args.source),
        ("source_links", args.source_link or None),
        ("verified", args.verified),
        ("notes", args.notes),
        ("type", ptype),
        ("values", values),
        ("bits", bits),
    ):
        if value is not None:
            fields[key] = value
    unsupported = [
        flag
        for flag, value in (
            ("--category", args.category),
            ("--mqtt-topic", args.mqtt_topic),
            ("--send-to", args.send_to),
            ("--display", args.display),
            ("--ship/--no-ship", args.ship),
        )
        if value is not None
    ] + [f"--clear {f}" for f in clear if f not in SIGNAL_OVERRIDE_FIELDS]
    if unsupported:
        raise EditError(f"{', '.join(unsupported)} cannot differ by revision")
    if not fields and not clear:
        raise EditError("nothing to set: give an expression, a field or --clear")
    with edit_scope(args):
        fpath = set_override(
            args.ecu, args.pid, args.name, args.revision, fields, clear=clear, profile=active()
        )
    echo_edit(f"{args.ecu} {args.pid} {args.name} (revision {args.revision})", fpath)
    return 0
