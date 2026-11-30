"""``canair captures uds --backfill-states`` — offline state inference back-fill.

Infers each session's ``vehicle_states`` from its decoded captures (see
:mod:`canair.captures.state_inference`) and writes them back into ``captures/`` via the
session-level state writer. By default it only *fills* sessions that have no
recorded state; a session whose recorded state contradicts the decoded evidence
is reported but left untouched unless ``--overwrite`` is given.

Mirrors the ``cmd_delete`` mutating-mode pattern: operate on the already
scope-filtered entries, preview before writing, confirm on a TTY unless
``--yes``, and never write on ``--dry-run``.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from canair.captures import layers
from canair.captures.entries import group_sessions
from canair.captures.session_edit import set_session_states
from canair.captures.state_inference import (
    DEFAULT_CYCLE_TOL_S,
    SessionInference,
    infer_session_states,
)
from canair.captures.store import entry_path
from canair.cli.profile_context import active, dir_profile
from canair.core.prompt import confirm
from canair.ecus.pids import build_ecu_index, load_pids
from canair.render import messages
from canair.render.clock import format_epoch
from canair.states.predicates import StatePredicateError
from canair.states.tokens import join_states, parse_states
from canair.states.vocabulary import load_states, order_states

from .backfill_render import print_report
from .echo import echo_write

if TYPE_CHECKING:
    from collections.abc import Sequence

    from canair.captures.types import CaptureEntry

# Verdict for a session after comparing inferred vs recorded states.
_FILL = "fill"  # recorded empty, inference available → write
_AGREE = "agree"  # inferred ⊆ recorded → nothing to do
_EXTRA = "extra"  # inference adds states not recorded (no contradiction)
_CONFLICT = "conflict"  # a recorded state is provably false given the evidence
_UNDETERMINED = "undetermined"  # nothing inferable


def _classify(recorded: list[str], inf: SessionInference) -> tuple[str, list[str]]:
    """Return ``(verdict, new_states)`` for a session.

    ``new_states`` is what would be written under the relevant policy (fill, or
    overwrite). For a conflict/extra it merges the inferred states with the
    recorded ones that aren't provably false, so human-supplied states the
    inference can't detect (e.g. SLEEP) survive an overwrite while a proven
    contradiction is corrected.
    """
    rec = {s.upper() for s in recorded}
    inferred = set(inf.inferred)
    false = set(inf.definitely_false)

    if not inf.inferred:
        return _UNDETERMINED, list(recorded)
    if not rec:
        return _FILL, inf.inferred
    if rec & false:
        merged = inferred | (rec - false)
        return _CONFLICT, _order(merged)
    if inferred - rec:
        merged = inferred | rec
        return _EXTRA, _order(merged)
    return _AGREE, list(recorded)


def _order(tokens: set[str]) -> list[str]:
    return order_states(list(tokens), profile=active())


def cmd_backfill_states(
    entries: Sequence[CaptureEntry],
    *,
    captures_dir: Path | None = None,
    overwrite: bool = False,
    cycle_tol: float = DEFAULT_CYCLE_TOL_S,
    dry_run: bool = False,
    assume_yes: bool = False,
    as_json: bool = False,
) -> int:
    """Infer and back-fill session vehicle_states over the scope-filtered entries."""
    import json as _json

    try:
        rules = load_states(profile=active())
    except StatePredicateError as ex:
        messages.error(f"invalid vehicle_states.yaml predicate: {ex}")
        return 2
    if not rules or not any(r.predicate is not None for r in rules):
        messages.error(
            "no state predicates defined (vehicle_states.yaml has no `when:` rules); "
            "nothing to infer from"
        )
        return 1

    ecu_index = build_ecu_index(load_pids(profile=active()))

    # Payload captures grouped by session identity for decoding.
    payloads_by_session: dict[tuple[str, int], list[CaptureEntry]] = {}
    for e in entries:
        if not e.get("payload"):
            continue
        key = (
            str(entry_path(e, captures_dir, profile=dir_profile(captures_dir))),
            e.get("_session_idx", 0),
        )
        payloads_by_session.setdefault(key, []).append(e)

    sessions = group_sessions(entries, profile=active())

    rows: list[dict] = []
    for g in sessions:
        key = (g["path"], g["session_idx"])
        caps = payloads_by_session.get(key, [])
        recorded = parse_states(g.get("vehicle_states") or [])
        inf = infer_session_states(caps, rules, ecu_index, cycle_tol=cycle_tol, profile=active())
        verdict, new_states = _classify(recorded, inf)

        writeable = verdict == _FILL or (overwrite and verdict in (_CONFLICT, _EXTRA))
        will_write = writeable and parse_states(new_states) != recorded

        rows.append(
            {
                "file": g["file"],
                "path": g["path"],
                "session_idx": g["session_idx"],
                "date": g["date"],
                "label": g["label"],
                "times": [format_epoch(t, "%H:%M:%S.%f")[:-3] for t in g["epochs"]],
                "recorded": recorded,
                "inferred": inf.inferred,
                "definitely_false": inf.definitely_false,
                "verdict": verdict,
                "new_states": new_states,
                "timed": inf.timed,
                "n_cycles": inf.n_cycles,
                "n_params": inf.n_decoded_params,
                "will_write": will_write,
            }
        )

    to_write = [r for r in rows if r["will_write"]]

    if as_json and dry_run:
        print(_json.dumps(rows, indent=2))
        return 0

    report = sys.stderr if as_json else sys.stdout
    print_report(rows, overwrite=overwrite, dry_run=dry_run, out=report)

    if not to_write:
        if as_json:
            print(_json.dumps(rows, indent=2))
        return 0

    if dry_run:
        print("  (--dry-run: nothing written)", file=report)
        return 0

    if blocked := layers.refusal(
        (Path(r["path"]) for r in to_write), "back-filled", profile=active()
    ):
        print(blocked, file=sys.stderr)
        return 1

    if not confirm(f"Write states to these {len(to_write)} session(s)?", yes=assume_yes):
        return 1

    written = 0
    for r in to_write:
        try:
            set_session_states(Path(r["path"]), r["session_idx"], r["new_states"])
            written += 1
            print(
                f"    \u2192 {r['file']} [{r['session_idx']}] "
                f"{r['date']} = {join_states(r['new_states'])}",
                file=report,
            )
        except Exception as ex:  # keep going; report the failure
            messages.error(f"{r['file']} [{r['session_idx']}]: {ex}")

    echo_write(f"Wrote states to {written} session(s)", (Path(r["path"]) for r in to_write), report)
    if as_json:
        print(_json.dumps(rows, indent=2))
    return 0 if written == len(to_write) else 1
