"""Shared harness for the golden-output gates.

Two modules pin committed stdout snapshots, for different reasons:

* :mod:`tests.integration.test_analysis_golden` — the analysis verbs' **byte labels**
  (``Bnn``/``iN``/Torque/bix), because a silent off-by-PCI is invisible to
  free-running assertions and those labels are what ``--promote`` persists.
* :mod:`tests.integration.test_captures_golden` — the ``captures`` **views' human text**
  (spacing, footers, per-view layout), which unit tests on the ``--json`` shapes
  cannot see.

Both need the same four things — a golden directory, the regen switch, an
ANSI/newline normalizer, and a "run one canair command against one profile"
helper — so they live here rather than being copy-pasted.

Regenerate after an *intended* change, then **read the diff**::

    CANAIR_REGEN_GOLDEN=1 uv run pytest tests/integration/test_captures_golden.py -q
    git diff tests/fixtures/golden/
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from canair import cli

GOLDEN_DIR = Path(__file__).parents[1] / "fixtures" / "golden"
FIXTURE_PROFILES_DIR = Path(__file__).parents[1] / "fixtures" / "profiles"
REGEN = os.environ.get("CANAIR_REGEN_GOLDEN") == "1"

# Flags that pin a case to a closed date range. ``captures/`` is append-only and
# grows with every ``--save``, so a golden over an unscoped query against a real
# profile pins a moving target — each golden module asserts its cases are stable
# by one of these, a frozen fixture profile, or a volume-independent verb.
SCOPE_FLAGS = frozenset({"--until", "--date", "--since"})

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# Said once per process, and only while a store holds legacy sessions: not what a golden pins.
_LEGACY_NOTE_RE = re.compile(r"^.*\d+ legacy capture session\(s\) in scope.*\n", re.MULTILINE)


def norm(text: str) -> str:
    """Strip ANSI and normalise line endings.

    ``decode --dump-bytes`` writes CSV through :mod:`csv`, which emits ``\\r\\n``,
    while ``Path.read_text`` universal-newlines it back to ``\\n`` — so an
    unnormalised comparison fails on a byte-identical run. Normalising also makes
    the goldens immune to git's autocrlf, and keeps them reviewable in a diff (a
    colour change is out of scope here — the screenshot check covers that).
    """
    return _LEGACY_NOTE_RE.sub("", _ANSI_RE.sub("", text).replace("\r\n", "\n"))


# The zone the legacy captures of the bundled and fixture profiles were recorded in. A legacy
# capture stores local time with no zone and reads in this machine's zone, and ``--json`` and
# CSV print UTC, so a golden pins the zone too (plans/2026-11-30-utc-capture-clock.md).
RECORDED_ZONE = "Europe/Amsterdam"


@contextmanager
def recorded_zone() -> Iterator[None]:
    """Run with the system zone set to :data:`RECORDED_ZONE`."""
    before = os.environ.get("TZ")
    os.environ["TZ"] = RECORDED_ZONE
    time.tzset()
    try:
        yield
    finally:
        if before is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = before
        time.tzset()


def run_cli(profile: str, argv: list[str], capsys) -> str:
    """Run one canair command against ``profile`` in :data:`RECORDED_ZONE`, normalised."""
    with recorded_zone():
        try:
            cli.main(["--profile", profile, *argv])
        except SystemExit:
            pass  # argparse/verb exit codes are not what we're pinning
    cap = capsys.readouterr()
    return norm(cap.out + cap.err)


def check_golden(name: str, got: str, *, hint: str) -> None:
    """Compare ``got`` against the committed golden ``name``, or regenerate it.

    ``hint`` is appended to the mismatch message to say *why* this particular
    golden matters, so the failure tells the reader what to look for in the diff.
    """
    path = GOLDEN_DIR / f"{name}.txt"

    if REGEN:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(got)
        pytest.skip(f"regenerated {path.name}")

    assert got.strip(), f"{name} produced no output — it would pin nothing"
    assert path.exists(), (
        f"missing golden {path.name} — regenerate with CANAIR_REGEN_GOLDEN=1 and review the diff"
    )
    want = norm(path.read_text())
    assert got == want, (
        f"{name}: output drifted from its golden.\n"
        f"If the change is intended, regenerate with CANAIR_REGEN_GOLDEN=1 and READ the diff — {hint}"
    )
