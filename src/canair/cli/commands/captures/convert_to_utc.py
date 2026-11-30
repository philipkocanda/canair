"""``canair captures uds --convert-to-utc [ZONE]`` — move legacy sessions to the UTC clock.

A legacy session stores a local date and local times of day with no zone. This mode converts
the legacy sessions of one profile to the UTC clock (a ``start`` and an offset for every time)
from the zone the recordings were made in. It stores no zone: the zone only decides which
instants the offsets stand for, so a person gives it, or confirms this machine's.

The work is in :mod:`canair.captures.utc_store`, which plans the whole conversion, checks it and
only then writes. This module resolves the zone, reports the plan, asks, and applies it. Like
the other mutating modes it previews with ``--dry-run`` and confirms unless ``--yes``, and it
takes no scope filter: a session's place among the others of its file decides how it converts.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TextIO
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from canair.captures import io as capture_io
from canair.captures.journal import list_orphans
from canair.captures.utc_store import (
    Conversion,
    ConversionStale,
    apply_conversion,
    plan_conversion,
)
from canair.cli.profile_context import dir_profile
from canair.core.prompt import confirm
from canair.render import messages
from canair.render.clock import system_zone_name

from .convert_to_utc_render import print_report, report_dict
from .echo import echo_write
from .mode_select import SYSTEM_ZONE
from .session_gate import refuse_write


def _zone(name: str, *, dry_run: bool, assume_yes: bool) -> tuple[ZoneInfo, str] | int:
    """The zone to read the recordings in, with its name, or the exit code that refuses."""
    if name == SYSTEM_ZONE:
        system = system_zone_name()
        if system is None:
            messages.error(
                "cannot tell this machine's time zone; name the zone the recordings were "
                "made in, e.g. --convert-to-utc Europe/Amsterdam"
            )
            return 2
        if not dry_run and not confirm(
            f"Were these recordings made in this machine's zone, {system}?", yes=assume_yes
        ):
            return 1
        name = system
    try:
        return ZoneInfo(name), name
    except (ZoneInfoNotFoundError, ValueError):
        messages.error(f"unknown time zone {name!r} (e.g. Europe/Amsterdam)")
        return 2


def cmd_convert_to_utc(
    captures_dir: Path | None,
    zone_name: str,
    *,
    dry_run: bool = False,
    assume_yes: bool = False,
    as_json: bool = False,
) -> int:
    """Convert the legacy sessions of the captures directory to the UTC clock."""
    cdir = capture_io.resolve_captures_dir(captures_dir, profile=dir_profile(captures_dir))
    if orphans := list_orphans(cdir):
        messages.error(
            f"{len(orphans)} orphaned capture journal(s) in {cdir}/.journal/: recover them "
            "first with `canair captures uds --recover`"
        )
        return 1
    if not capture_io.iter_capture_files(cdir):
        messages.error(f"no capture files in {cdir}")
        return 1

    resolved = _zone(zone_name, dry_run=dry_run, assume_yes=assume_yes)
    if isinstance(resolved, int):
        return resolved
    zone, name = resolved

    out = sys.stderr if as_json else sys.stdout
    try:
        conv = plan_conversion(cdir, zone)
    except ValueError as ex:
        messages.error(str(ex))
        return 1
    print_report(conv, name, cdir, dry_run=dry_run, out=out)
    code, written = _write(cdir, conv, dry_run=dry_run, assume_yes=assume_yes, out=out)
    if as_json:
        report = report_dict(conv, name, cdir, dry_run=dry_run)
        print(json.dumps({**report, "written": [p.name for p in written]}, indent=2))
    return code


def _write(
    cdir: Path, conv: Conversion, *, dry_run: bool, assume_yes: bool, out: TextIO
) -> tuple[int, list[Path]]:
    """Write the plan after the refusal checks and the confirmation: ``(exit code, files)``."""
    if conv.problems:
        for problem in conv.problems[:10]:
            messages.error(problem)
        messages.error("the conversion failed its own checks; nothing was written")
        return 1, []
    if not conv.writes or dry_run:
        return 0, []
    paths = [*conv.texts, *conv.removed]
    stop = refuse_write(
        paths,
        verb="converted",
        prompt=f"Convert {conv.count('converted')} session(s) in {len(paths)} file(s) to the UTC "
        "clock?",
        assume_yes=assume_yes,
    )
    if stop is not None:
        return stop, []
    try:
        written = apply_conversion(cdir, conv)
    except ConversionStale as ex:
        messages.error(f"{ex}; run it again")
        return 1, []
    except OSError as ex:
        messages.error(f"writing the converted files failed: {ex}")
        return 1, []
    echo_write(f"Converted {conv.count('converted')} session(s) to the UTC clock", written, out)
    return 0, written
