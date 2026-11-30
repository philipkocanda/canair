"""The ``--delete`` mode: remove the captures a QUERY selects.

A QUERY-driven mutating mode, like :mod:`backfill` and :mod:`set_state`: operate
on the scope-filtered entries, report first, confirm on a TTY unless ``--yes``,
write nothing on ``--dry-run``. Deletes are addressed by each entry's
``_session_idx``/``_capture_idx`` locators, and each file is rewritten once however many
captures leave it (``session_edit.delete_captures``). The report is one line per session; the
rows themselves are listed only when few are selected.
"""

import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from canair.captures import layers
from canair.captures.dates import entry_epoch, entry_stamp_text
from canair.captures.session_edit import Deletion, delete_captures
from canair.captures.store import entry_path
from canair.captures.types import CaptureEntry
from canair.cli.args.query import parse_canonical_query
from canair.cli.profile_context import active, dir_profile
from canair.core.prompt import confirm
from canair.query import QueryError
from canair.render import ansi, messages
from canair.render.clock import iso_utc
from canair.render.paint import Painter

from .echo import echo_write

LIST_ROWS_UP_TO = 20
"""Selecting more captures than this reports sessions only, not every row."""


def cmd_delete(
    entries: Sequence[CaptureEntry],
    query: str,
    *,
    captures_dir: Path | None = None,
    dry_run: bool = False,
    assume_yes: bool = False,
    as_json: bool = False,
) -> int:
    """Delete the captures matching QUERY (already scoped by date/state/label).

    ``entries`` is the scope-filtered capture list from ``run`` (so --since/--state
    already applied); the QUERY narrows it to specific ECU/PID selectors. Each file is
    rewritten once. Requires confirmation unless ``assume_yes``; ``dry_run`` deletes nothing.
    """
    import json as _json

    q = parse_canonical_query(query)
    try:
        matched, _empty = q.filter(
            entries, ecu_of=lambda e: e["ecu"], pid_of=lambda e: str(e["pid"])
        )
    except QueryError as ex:
        messages.error(f"invalid query: {ex}")
        return 2

    if not matched:
        if as_json:
            print("[]")
            return 0
        messages.error(f"no captures match {query!r} in scope; nothing to delete")
        return 1

    def _row(e: dict) -> dict:
        return {
            "file": e.get("file"),
            "timestamp": iso_utc(entry_epoch(e)),
            "ecu": e.get("ecu"),
            "ecu_addr": e.get("ecu_addr"),
            "pid": e.get("pid"),
            "payload": e.get("payload"),
        }

    if as_json and dry_run:
        print(_json.dumps([_row(e) for e in matched], indent=2))
        return 0

    out = sys.stderr if as_json else sys.stdout
    paint = Painter(out)
    verb = "Would delete" if dry_run else "Deleting"
    print(f"  {verb} {len(matched)} capture(s) matching {query!r}:", file=out)
    _print_sessions(matched, out, paint)
    if len(matched) <= LIST_ROWS_UP_TO:
        for e in matched:
            print(
                f"    {paint(str(e.get('file', '?')), ansi.raw.DIM)} "
                f"{e.get('ecu', '?')} {e.get('pid', '?')} @ "
                f"{entry_stamp_text(e, missing='(no time)')}  "
                f"{paint(str(e.get('payload', '') or ''), ansi.raw.DIM)}",
                file=out,
            )

    if dry_run:
        print("  (--dry-run: nothing deleted)", file=out)
        return 0

    targets = [entry_path(e, captures_dir, profile=dir_profile(captures_dir)) for e in matched]
    if blocked := layers.refusal(targets, "deleted", profile=active()):
        print(blocked, file=sys.stderr)
        return 1

    if not confirm(f"Delete these {len(matched)} capture(s)?", yes=assume_yes):
        return 1

    locators: dict[Path, list[tuple[int, int]]] = defaultdict(list)
    for e, target in zip(matched, targets, strict=True):
        locators[target].append((e["_session_idx"], e["_capture_idx"]))
    total = Deletion(0, 0, 0)
    failed = 0
    for target, found in locators.items():
        try:
            done = delete_captures(target, found)
        except Exception as ex:  # keep going; report the failure
            failed += len(found)
            messages.error(f"{target.name}: {ex}")
            continue
        total = Deletion(
            total.deleted + done.deleted,
            total.removed_sessions + done.removed_sessions,
            total.pruned + done.pruned,
        )

    echo_write(_outcome(total), locators, out)
    if as_json:
        print(_json.dumps([_row(e) for e in matched], indent=2))
    return 0 if not failed else 1


def _outcome(total: Deletion) -> str:
    """The confirmation line: what went, and what went with it."""
    line = f"Deleted {total.deleted} capture(s)"
    extras = []
    if total.removed_sessions:
        extras.append(f"{total.removed_sessions} emptied session(s)")
    if total.pruned:
        extras.append(f"{total.pruned} state span(s) and link event(s) past the new end")
    return f"{line} and removed {', '.join(extras)}" if extras else line


def _print_sessions(matched: Sequence[CaptureEntry], out: TextIO, paint: Painter) -> None:
    """One line per session: the file, how many captures, over what time, from which ECUs."""
    groups: dict[tuple[str, int], list[CaptureEntry]] = defaultdict(list)
    for e in matched:
        groups[(str(e.get("_path", "")), e["_session_idx"])].append(e)
    for (_path, session_idx), rows in groups.items():
        timed = sorted(
            ((at, e) for e in rows if (at := entry_epoch(e)) is not None), key=lambda p: p[0]
        )
        span = (
            f"{entry_stamp_text(timed[0][1])} to {entry_stamp_text(timed[-1][1])}"
            if timed
            else "(no time)"
        )
        ecus = ", ".join(f"{n} {ecu}" for ecu, n in Counter(e["ecu"] for e in rows).most_common(6))
        print(
            f"    {rows[0].get('file', '?')} #{session_idx}  {len(rows)} capture(s)  {span}  "
            f"{paint(ecus, ansi.raw.DIM)}",
            file=out,
        )
