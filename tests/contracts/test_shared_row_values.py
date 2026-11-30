"""Nothing changes a capture row's shared values in place.

``canair.captures.store.flatten_session`` builds a session's own values once (its state
union, revisions, link events, quality) and one state list per span, then hands the same
object to every row it covers. A caller that appends to, or sorts, one row's list would
change it for every other row of that session. This walks the source for a mutating call on
such a value, read straight from a row or through a name bound to it, and fails on the first.
Copy the value first (``list(row["vehicle_states"])``), or assign a new one to the key.
"""

from __future__ import annotations

import ast
from pathlib import Path

import canair

SHARED_KEYS = frozenset(
    {
        "vehicle_states",
        "session_states",
        "session_revisions",
        "session_link_events",
        "session_actuations",
        "quality",
    }
)
MUTATORS = frozenset(
    {"append", "extend", "insert", "remove", "pop", "clear", "sort", "reverse", "update"}
    | {"setdefault", "popitem", "add", "discard"}
)


def _reads_shared_key(node: ast.AST) -> bool:
    """``row["key"]`` or ``row.get("key"[, default])`` for a shared key."""
    if isinstance(node, ast.Subscript):
        return isinstance(node.slice, ast.Constant) and node.slice.value in SHARED_KEYS
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        args = node.args
        return (
            node.func.attr == "get"
            and bool(args)
            and isinstance(args[0], ast.Constant)
            and args[0].value in SHARED_KEYS
        )
    return False


def _shared_names(scope: ast.AST) -> set[str]:
    """Names bound directly to a shared value (``x = row["vehicle_states"]``)."""
    names: set[str] = set()
    for node in ast.walk(scope):
        if isinstance(node, ast.Assign) and _reads_shared_key(node.value):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return names


def _mutations(tree: ast.AST) -> list[int]:
    lines: list[int] = []
    scopes = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    for scope in scopes or [tree]:
        names = _shared_names(scope)
        for node in ast.walk(scope):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr not in MUTATORS:
                continue
            target = node.func.value
            if _reads_shared_key(target) or (isinstance(target, ast.Name) and target.id in names):
                lines.append(node.lineno)
    return sorted(set(lines))


def test_no_source_file_mutates_a_shared_row_value():
    root = Path(canair.__file__).parent
    found = []
    for path in sorted(root.rglob("*.py")):
        for line in _mutations(ast.parse(path.read_text(), filename=str(path))):
            found.append(f"{path.relative_to(root.parent)}:{line}")
    assert not found, "a shared row value is changed in place; copy it first:\n" + "\n".join(found)


def test_the_check_sees_a_mutation():
    source = (
        "def f(row):\n"
        "    states = row['vehicle_states']\n"
        "    states.append('X')\n"
        "    row.get('quality', {}).update(a=1)\n"
        "    row['session_states'].sort()\n"
        "    ok = list(row['vehicle_states'])\n"
        "    ok.append('Y')\n"
    )
    assert _mutations(ast.parse(source)) == [3, 4, 5]
