"""What several groups of ``canair pids`` share."""

from __future__ import annotations

import argparse
from pathlib import Path

from canair.cli.commands._edit import clear_sentinel, edit_scope, run_edit
from canair.cli.profile_context import active, target_profile
from canair.core.edit_errors import EditError
from canair.ecus.files import iter_ecu_files
from canair.ecus.pids import load_pids_dir, load_raw_pids
from canair.yaml_edit.pids import (
    find_ecu_file,
)
from canair.yaml_edit.revisions import set_override

ECU_HELP = "ECU name (a key in ecus/)"
PID_HELP = "PID code, hex (e.g. 2101, 22B002); a memory read is 23/ADDRESS+SIZE"
TARGET_HELP = "The research item's target (the PID or DID it concerns, e.g. 2103)"


def apply_in_scope(args: argparse.Namespace, do, ecu: str | None = None) -> Path:
    """Run ``do`` (the editor calls) in an edit scope; return the ECU's file for the echo."""
    with edit_scope(args):
        do()
    return find_ecu_file(ecu or args.ecu, pids_dir=args.dir, profile=target_profile(args))


def words_verb(text: str | None) -> str:
    """The confirmation for a free-text field: ``cleared`` or ``set (N words)``."""
    words = (text or "").split()
    return f"set ({len(words)} words)" if words else "cleared"


def raw_ecu_def(ecu: str, pids_dir: Path | None) -> dict:
    """The ECU's definition as its file states it (no PID defaults resolved); ``{}`` if absent."""
    data = load_pids_dir(pids_dir) if pids_dir else load_raw_pids(profile=active())
    found = next(
        (d for k, d in (data.get("ecus") or {}).items() if str(k).upper() == ecu.upper()), None
    )
    return found if isinstance(found, dict) else {}


def ecu_names(ecus_dir: Path | None) -> list[str]:
    """Every ECU key defined under ``ecus_dir`` (default: the active profile)."""
    import yaml

    names: list[str] = []
    for path in iter_ecu_files(ecus_dir, profile=None if ecus_dir else active()):
        doc = yaml.safe_load(path.read_text())
        if isinstance(doc, dict):
            names.extend(str(k) for k in doc)
    return names


def int_or_clear(text: str) -> int | None:
    """``period``/``response_frames`` value: an integer, or the word ``clear`` for none."""
    return None if clear_sentinel(text) is None else int(text)


def add_revision_arg(parser: argparse.ArgumentParser, what: str) -> None:
    """``--revision ID``: write the PID's ``per_revision.ID`` instead of its own field."""
    parser.add_argument(
        "--revision",
        metavar="ID",
        help=f"Set the {what} for this ECU revision only (per_revision.ID), not the "
        "reference revision the PID's own fields describe",
    )


def set_revision_fields(
    args: argparse.Namespace, fields: dict, clear: list[str], detail: str
) -> int:
    """Write ``per_revision.<--revision>`` of the PID: set ``fields``, remove ``clear``."""
    if args.dir is not None:
        raise EditError("--revision does not take --dir")
    return run_edit(
        lambda: set_override(
            args.ecu, args.pid, None, args.revision, fields, clear=clear, profile=active()
        ),
        f"{args.ecu} {args.pid} (revision {args.revision}) {detail}",
        args=args,
    )
