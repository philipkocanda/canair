"""The report of ``canair captures uds --convert-to-utc``: the plan, human and JSON."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, TextIO

from canair.captures.utc_store import Conversion, Outcome
from canair.render import ansi, glyphs
from canair.render.paint import Painter


def _size(n: int) -> str:
    return f"{n / 1e6:.1f} MB" if n >= 100_000 else f"{n:,} bytes"


def _change(before: int, after: int) -> str:
    return f"{100 * (after - before) / before:+.1f}%" if before else "n/a"


def _moves(conv: Conversion) -> Counter[tuple[str, str]]:
    return Counter((o.file, o.moves_to) for o in conv.moved)


def _warnings(conv: Conversion) -> list[str]:
    found = []
    if coarse := sum(o.coarse_rows for o in conv.outcomes):
        found.append(
            f"{coarse:,} row(s) were stored to the second and keep whole seconds: the new format "
            "does not record that they were coarse"
        )
    return found


def print_report(
    conv: Conversion, zone: str, captures_dir: Path, *, dry_run: bool, out: TextIO
) -> None:
    """Print what the conversion does, to ``out``."""
    paint = Painter(out)
    dim, yellow = ansi.raw.DIM, ansi.raw.YELLOW
    print(f"  Converting to the UTC clock — recordings read in {zone}", file=out)
    print(paint(f"  {captures_dir}", dim), file=out)
    print(file=out)
    rows = [
        ("convert", conv.count("converted")),
        ("stay legacy", conv.count("legacy")),
        ("untimed, nothing to convert", conv.count("untimed")),
        ("untimed, move with the session before", conv.count("followed")),
        ("already on the UTC clock", conv.count("utc")),
    ]
    for label, n in rows:
        if n:
            print(f"  {n:>5}  session(s) {label}", file=out)

    left = [o for o in conv.outcomes if o.kind == "legacy"]
    if left:
        print(f"\n  Sessions that stay legacy ({len(left)}):", file=out)
        for o in left:
            print(f"    {o.file} [{o.index}] {o.rows:,} rows  {o.label[:40]}", file=out)
            print(f"        {paint(o.reason, yellow)}", file=out)

    moves = _moves(conv)
    if moves:
        n = sum(moves.values())
        print(f"\n  Sessions that move to the file of their UTC date ({n}):", file=out)
        for (file, dest), count in sorted(moves.items()):
            size = sum(o.rows for o in conv.moved if (o.file, o.moves_to) == (file, dest))
            print(
                f"    {file} {glyphs.ARROW} {dest}.json  {count} session(s), {size:,} rows",
                file=out,
            )

    print(file=out)
    print(
        f"  Files: {len(conv.texts) - len(conv.created)} rewritten, {len(conv.created)} created, "
        f"{len(conv.removed)} removed",
        file=out,
    )
    print(
        f"  Sessions: {conv.sessions_before} before, {conv.sessions_after} after.  "
        f"Rows: {conv.rows_before:,} before, {conv.rows_after:,} after.",
        file=out,
    )
    print(
        f"  Size: {_size(conv.bytes_before)} before, {_size(conv.bytes_after)} after "
        f"({_change(conv.bytes_before, conv.bytes_after)})",
        file=out,
    )
    verdict = "failed" if conv.problems else "passed"
    print(
        f"  Checks {verdict}: counts, every instant recomputed from the legacy fields, "
        "folded files expand to the same rows",
        file=out,
    )
    for text in _warnings(conv):
        print(paint(f"  {glyphs.WARN} {text}", yellow), file=out)
    if dry_run:
        print(paint("\n  (--dry-run: nothing written)", dim), file=out)


def _session(o: Outcome) -> dict[str, Any]:
    found: dict[str, Any] = {"file": o.file, "index": o.index, "label": o.label, "rows": o.rows}
    if o.reason:
        found["reason"] = o.reason
    if o.moves_to:
        found["moves_to"] = o.moves_to
    return found


def report_dict(conv: Conversion, zone: str, captures_dir: Path, *, dry_run: bool) -> dict:
    """The plan as ``--json`` carries it."""
    return {
        "zone": zone,
        "captures_dir": str(captures_dir),
        "dry_run": dry_run,
        "converted": conv.count("converted"),
        "untimed": conv.count("untimed"),
        "followed": conv.count("followed"),
        "already_utc": conv.count("utc"),
        "left_legacy": [_session(o) for o in conv.outcomes if o.kind == "legacy"],
        "moved": [_session(o) for o in conv.moved],
        "files": {
            "rewritten": sorted(p.name for p in conv.texts if p not in conv.created),
            "created": sorted(p.name for p in conv.created),
            "removed": sorted(p.name for p in conv.removed),
        },
        "sessions": {"before": conv.sessions_before, "after": conv.sessions_after},
        "rows": {"before": conv.rows_before, "after": conv.rows_after},
        "bytes": {"before": conv.bytes_before, "after": conv.bytes_after},
        "warnings": _warnings(conv),
        "problems": conv.problems,
    }
