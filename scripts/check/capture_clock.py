#!/usr/bin/env python3
"""Find code that reads a capture's time of day, or reads the clock with no zone.

Two counts that ``plans/2026-11-30-utc-capture-clock.md`` ratchets to zero:

* **time reads** — a ``time``, ``at`` or ``until`` key read off a mapping (``row["time"]``,
  ``row.get("at")``) outside ``canair.captures`` and ``canair.states``. Those two packages own
  the stored time fields and the session clock (``captures/clock.py``); everything else asks
  the clock for an offset or an instant.
* **zone-less clock calls** — ``datetime.now()``, ``date.today()`` or ``datetime.fromtimestamp(x)``
  with no zone, in the packages that produce or read capture times.

tests/contracts/test_structure.py fails when either count grows.

Usage:
    uv run python scripts/check/capture_clock.py           # every finding
    uv run python scripts/check/capture_clock.py --json    # the two counts
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE = "canair"
TIME_KEYS = frozenset({"time", "at", "until"})
# The packages that own the stored time fields and may read them.
TIME_OWNERS = ("canair.captures", "canair.states")
# Packages whose ``at`` and ``time`` keys are not capture times (a lock request, a support-map
# offset, a memory dump's pause).
NOT_CAPTURE_TIMES = ("canair.device", "canair.uds", "canair.memory", "canair.cli.commands.memory")
# The packages whose clock reads must carry a zone.
CLOCK_PACKAGES = (
    "canair.captures",
    "canair.live",
    "canair.analysis",
    "canair.interop",
    "canair.cli",
    "canair.dtc",
    "canair.memory",
)


@dataclass(frozen=True)
class Finding:
    module: str
    line: int
    what: str

    def __str__(self) -> str:
        return f"{self.module}:{self.line}: {self.what}"


def module_name(path: Path, root: Path) -> str:
    parts = list(path.relative_to(root.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _within(module: str, packages: tuple[str, ...]) -> bool:
    return any(module == p or module.startswith(p + ".") for p in packages)


def _time_key_read(node: ast.AST) -> str | None:
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
        key = node.slice
        if isinstance(key, ast.Constant) and key.value in TIME_KEYS:
            return f'["{key.value}"]'
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr == "get" and node.args:
            key = node.args[0]
            if isinstance(key, ast.Constant) and key.value in TIME_KEYS:
                return f'.get("{key.value}")'
    return None


def _zoneless_call(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return None
    owner = node.func.value
    owner_name = owner.id if isinstance(owner, ast.Name) else None
    attr = node.func.attr
    if owner_name == "datetime" and attr == "now" and not node.args and not node.keywords:
        return "datetime.now()"
    if owner_name in ("date", "datetime") and attr == "today":
        return f"{owner_name}.today()"
    if owner_name == "datetime" and attr == "fromtimestamp":
        if len(node.args) < 2 and not any(k.arg == "tz" for k in node.keywords):
            return "datetime.fromtimestamp(x)"
    return None


def scan(root: Path | None = None) -> tuple[list[Finding], list[Finding]]:
    """``(time reads, zone-less clock calls)``, each in file and line order."""
    root = root or REPO_ROOT / "src" / PACKAGE
    reads: list[Finding] = []
    calls: list[Finding] = []
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        module = module_name(path, root)
        owner = _within(module, TIME_OWNERS + NOT_CAPTURE_TIMES)
        clocked = _within(module, CLOCK_PACKAGES)
        if owner and not clocked:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf8"))):
            if not owner and (what := _time_key_read(node)):
                reads.append(Finding(module, node.lineno, what))
            if clocked and (what := _zoneless_call(node)):
                calls.append(Finding(module, node.lineno, what))
    key = lambda f: (f.module, f.line)  # noqa: E731
    return sorted(reads, key=key), sorted(calls, key=key)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="print the two counts")
    args = parser.parse_args(argv)
    reads, calls = scan()
    if args.json:
        print(json.dumps({"capture_time_reads": len(reads), "zoneless_clock_calls": len(calls)}))
        return 0
    for title, found in (("time reads", reads), ("zone-less clock calls", calls)):
        print(f"{title}: {len(found)}")
        for f in found:
            print(f"    {f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
