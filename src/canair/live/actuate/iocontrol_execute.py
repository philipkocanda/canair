"""One IOControl request outside the view: ``canair io ECU --did DID``, and the pipeline step.

* :func:`mode_iocontrol_execute` — ``canair io ECU --did DID``: send one ON or OFF request, hold
  it, then hand the output back.
* :func:`run_iocontrol_step` — the ``read`` pipeline's ``iocontrol`` step, through one
  :class:`~.iocontrol_actuate.IoBank` per ECU, and :func:`release_pipeline_actuators`, which
  the pipeline runs when it ends.
"""

from __future__ import annotations

import asyncio
import json
import sys

from canair.core.prompt import confirm
from canair.ecus.names import ecu_index_key
from canair.ecus.pids import build_iocontrol_index
from canair.live.actuate.iocontrol_actuate import ACTUATOR_ERROR, IoBank, send_iocontrol
from canair.live.actuate.not_found import report_not_found
from canair.live.actuate.ports import SharedSessions, StatusLevel
from canair.live.status import format_status_value, query_param_status
from canair.profile.model import Profile
from canair.render import ansi, glyphs, messages
from canair.render.paint import Painter
from canair.safety.actuation import on_refusal
from canair.transport.protocol import Terminal
from canair.transport.session_manager import SessionManager


async def mode_iocontrol_execute(
    terminal: Terminal,
    pids_data: dict,
    ecu_name: str,
    did: str,
    off: bool = False,
    verbose: bool = False,
    as_json: bool = False,
    yes: bool = False,
):
    """Execute an IOControl ON or OFF command, after asking (``yes`` answers for the user).

    A lookup that finds nothing is ``error:`` on stderr and exit 1. With ``as_json`` stdout holds
    only the JSON document: the report of what was sent goes to stderr.
    """
    stream = sys.stderr if as_json else sys.stdout
    paint = Painter(stream)

    def say(text: str = "") -> None:
        print(text, file=stream)

    ioctrl_index = build_iocontrol_index(pids_data)
    ecu_key = ecu_name.upper()
    did_key = did.upper()

    if ecu_key not in ioctrl_index:
        report_not_found(
            f"no IOControl DIDs for ECU: {ecu_name}", ioctrl_index.keys(), "ECUs with IOControl"
        )
        raise SystemExit(1)

    ecu_info = ioctrl_index[ecu_key]
    cmds = ecu_info["cmds"]

    if did_key not in cmds:
        report_not_found(f"unknown DID {did_key} for {ecu_key}", cmds.keys(), "available DIDs")
        raise SystemExit(1)

    cmd_def = cmds[did_key]
    tx_id = ecu_info["tx_id"]
    action = "OFF" if off else "ON"
    hex_cmd = cmd_def["off"] if off else cmd_def["on"]
    label = cmd_def["label"]
    needs_session = cmd_def["session"]
    needs_hold = cmd_def["hold"] and not off  # don't hold on OFF
    status_param = cmd_def.get("status_param")

    if not hex_cmd:
        messages.fail(f"no {action} command defined for {ecu_key} {did_key} ({label})")
    release_cmd = cmd_def["release"] or cmd_def["off"]
    if not off:
        refusal = on_refusal(hex_cmd, cmd_def["release"], ecu_info["protocol"])
        if refusal:
            # Nothing has been sent yet, so there is nothing to release.
            messages.fail(f"{ecu_key} {did_key} ON refused — {refusal}", code=2)

    painted_ecu = paint(ecu_key, ansi.raw.BOLD + ansi.raw.CYAN)
    say(f"\n  {painted_ecu} 0x{tx_id:03X} — {label} — {action}")
    say(f"  Command: {hex_cmd}")
    if status_param:
        say(f"  Readback PID: {paint(status_param, ansi.raw.CYAN)}")

    if not confirm(
        f"Send {action} to {ecu_key} {did_key} ({label})? This drives an output.",
        yes=yes,
        danger=True,
    ):
        raise SystemExit(1)

    await terminal.set_header(tx_id)

    sm = SessionManager(terminal, verbose=verbose)
    if needs_session:
        mode = cmd_def["session_mode"]
        if verbose:
            say(f"  Entering diagnostic session (10 {mode}){glyphs.ELLIPSIS}")
        await sm.open_session(tx_id, mode=mode)
        sm.start_background_keepalive()

    # Query the mapped readback PID before executing. This is a best-effort hint
    # only: IOControl overrides may drive an output without changing the ECU
    # status bit or register that the readback PID exposes.
    if status_param:
        before = await query_param_status(terminal, pids_data, status_param, verbose=verbose)
        await terminal.set_header(tx_id)  # restore header after status query may have changed it
        if before["error"]:
            say(f"  Readback before: {paint(glyphs.FAIL, ansi.raw.RED)} {before['error']}")
        else:
            say(f"  Readback before: {status_param} = {format_status_value(before)}")

    try:
        response = await send_iocontrol(terminal, hex_cmd)

        fail_mark = paint(glyphs.FAIL, ansi.raw.RED)
        if response["ok"]:
            say(f"  {paint(glyphs.OK, ansi.raw.GREEN)} Positive response: {response['hex']}")
        elif response.get("nrc") is not None:
            nrc = response["nrc"]
            desc = response["nrc_desc"]
            say(f"  {fail_mark} {paint(f'NRC 0x{nrc:02X}', ansi.raw.YELLOW)}: {desc}")
        else:
            say(f"  {fail_mark} {response.get('error', 'unknown error')}")

        if as_json:
            out = {
                "ecu": ecu_key,
                "did": did_key,
                "label": label,
                "action": action.lower(),
                "command": hex_cmd,
                "ok": response["ok"],
                "response": response["hex"] if response["ok"] else None,
                "nrc": f"0x{response['nrc']:02X}" if response.get("nrc") is not None else None,
            }
            print(json.dumps(out, indent=2))

        # Hold session if needed (keep TesterPresent alive until Ctrl+C)
        if needs_hold and response["ok"] and sm.has_session(tx_id):
            say(f"\n  Holding session (Ctrl+C to release){glyphs.ELLIPSIS}")
            try:
                await asyncio.Future()  # block forever
            except asyncio.CancelledError:
                pass

    except KeyboardInterrupt:
        say(f"\n  Releasing{glyphs.ELLIPSIS}")
    finally:
        await sm.stop_background_keepalive()

        # Hand the output back if we were holding it ON: the entry's release
        # (returnControlToECU on UDS, the declared request on KWP2000), else OFF.
        if needs_hold and not off and release_cmd:
            say(f"  Releasing: {release_cmd}")
            await terminal.set_header(tx_id)
            release_resp = await send_iocontrol(terminal, release_cmd)
            if release_resp["ok"]:
                say(f"  {paint(glyphs.OK, ansi.raw.GREEN)} Released: {release_resp['hex']}")
            else:
                error = release_resp.get("error") or f"NRC 0x{release_resp.get('nrc', 0):02X}"
                say(f"  {paint(glyphs.FAIL, ansi.raw.RED)} Release failed: {error}")

        # Query the mapped readback PID after command/release. Same caveat as
        # above: it may reflect normal ECU logic rather than the temporary
        # IOControl override.
        if status_param:
            await terminal.set_header(tx_id)
            after = await query_param_status(terminal, pids_data, status_param, verbose=verbose)
            if after["error"]:
                say(f"  Readback after: {paint(glyphs.FAIL, ansi.raw.RED)} {after['error']}")
            else:
                say(f"  Readback after: {status_param} = {format_status_value(after)}")

    say()


#: The pipeline's IOControl banks, one per ECU, so it can release what it switched on.
IoBanks = dict[str, IoBank]


async def run_iocontrol_step(
    sm: SessionManager,
    ecu_name: str,
    did: str,
    off: bool,
    pids_data: dict,
    ecu_index: dict,
    verbose: bool,
    *,
    profile: Profile,
    banks: IoBanks | None = None,
    yes: bool = False,
):
    """Run the ``read`` pipeline's ``iocontrol ECU DID [--off]`` step.

    The request goes through the ECU's :class:`IoBank` in ``banks`` (made on first use), so
    the pipeline knows what it switched on and :func:`release_pipeline_actuators` can hand
    it back when the pipeline ends.
    """
    ioctrl_index = build_iocontrol_index(pids_data)
    ecu_key = ecu_index_key(ecu_name, ioctrl_index, profile=profile)
    did_key = did.upper()

    if ecu_key is None:
        messages.error(f"no IOControl DIDs for ECU: {ecu_name}")
        if ioctrl_index:
            messages.hint(f"ECUs with IOControl: {', '.join(sorted(ioctrl_index))}")
        return

    ecu_info = ioctrl_index[ecu_key]
    cmds = ecu_info["cmds"]

    if did_key not in cmds:
        available = sorted(cmds.keys())
        messages.error(f"unknown DID {did_key} for {ecu_key}")
        if available:
            messages.hint(f"available: {', '.join(available)}")
        return

    cmd_def = cmds[did_key]
    action = "OFF" if off else "ON"
    hex_cmd = cmd_def["off"] if off else cmd_def["on"]
    label = cmd_def["label"]

    if not hex_cmd:
        messages.error(f"no {action} command defined for {ecu_key} {did_key} ({label})")
        return
    if not off:
        refusal = on_refusal(hex_cmd, cmd_def["release"], ecu_info["protocol"])
        if refusal:
            messages.error(f"{ecu_key} {did_key} ON refused — {refusal}")
            return
    if not confirm(
        f"Send {action} to {ecu_key} {did_key} ({label})? This drives an output.",
        yes=yes,
        danger=True,
    ):
        raise SystemExit(1)

    banks = {} if banks is None else banks
    bank = banks.get(ecu_key)
    if bank is None:
        bank = IoBank(
            lambda: sm.terminal,
            ecu_info["tx_id"],
            ecu_info["protocol"],
            cmds,
            SharedSessions(lambda: sm),
            _report_problem,
        )
        banks[ecu_key] = bank

    await sm.keepalive_stale()
    print(f"  {ecu_key} {did_key} ({label}) {glyphs.ARROW} {action}: {hex_cmd}")
    await (bank.send_off(did_key) if off else bank.send_on(did_key))

    if bank.state.get(did_key) == ACTUATOR_ERROR:
        print(f"  {glyphs.FAIL} {bank.last_response.get(did_key, 'unknown error')}")
    else:
        print(f"  {glyphs.OK} Positive response: {bank.last_response.get(did_key, '')}")


def _report_problem(text: str, level: StatusLevel) -> None:
    if text and level in ("error", "warning"):
        (messages.error if level == "error" else messages.warning)(text)


async def release_pipeline_actuators(banks: IoBanks) -> None:
    """Release every actuator the pipeline switched on (on exit, Ctrl-C included)."""
    for ecu, bank in banks.items():
        active = bank.active_dids()
        if active:
            messages.note(f"releasing {ecu} {', '.join(active)}")
            await bank.release_all()
