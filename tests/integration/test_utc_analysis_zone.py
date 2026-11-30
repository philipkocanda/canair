"""An analysis of sessions on the UTC clock prints the same ``--json`` in every time zone.

A legacy capture stores local time with no zone, so its instants depend on the zone of the
machine that reads it. A session with a ``start`` stores none, so the machine-readable output
of one analysis must not change with ``TZ`` (``plans/2026-11-30-utc-capture-clock.md``).
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import pytest

from canair import cli
from canair.captures import io as capture_io
from canair.cli import profile_context
from tests.support.golden import FIXTURE_PROFILES_DIR, norm

ZONES = ("UTC", "America/New_York")
# 23:55 UTC: the recording runs past midnight in UTC and in New York's evening.
START = "2026-10-24T23:55:00.000Z"


def _session() -> dict:
    captures = []
    for n in range(40):
        t_ms = n * 20_000
        captures.append(
            {"rx": "0x7A8", "pid": "22F001", "payload": f"62F001{n:02X}7F20B0", "t_ms": t_ms}
        )
        captures.append(
            {"rx": "0x7B8", "pid": "22F002", "payload": f"62F002{n:02X}7F0011", "t_ms": t_ms + 150}
        )
    return {
        "date": START[:10],
        "start": START,
        "label": "utc ramp",
        "vehicle_states": ["RUN"],
        "transport": "import",
        "captures": captures,
    }


@pytest.fixture
def profile(tmp_path) -> Path:
    root = tmp_path / "single-frame"
    shutil.copytree(FIXTURE_PROFILES_DIR / "single-frame", root)
    shutil.rmtree(root / "captures")
    (root / "captures").mkdir()
    capture_io.dump_capture_file(
        root / "captures" / f"{START[:10]}.json", {"sessions": [_session()]}
    )
    return root


def _run(profile: Path, argv: list[str], zone: str, capsys) -> str:
    before, saved = os.environ.get("TZ"), profile_context._active
    os.environ["TZ"] = zone
    time.tzset()
    try:
        cli.main(["--profile", str(profile), *argv])
    except SystemExit:
        pass
    finally:
        if before is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = before
        time.tzset()
        profile_context._active = saved
    return norm(capsys.readouterr().out)


@pytest.mark.parametrize(
    "argv",
    [
        ["align", "ALPHA:22F001:ALPHA_RAMP", "BETA:22F002:BETA_RAMP", "--json"],
        ["align", "ALPHA:22F001:ALPHA_RAMP", "BETA:22F002:BETA_RAMP", "--csv"],
        ["correlate", "uds", "--json"],
        ["hunt", "uds", "BETA", "22F002", "--against", "ALPHA:22F001:ALPHA_RAMP", "--json"],
        ["decode", "ALPHA", "22F001", "--json"],
        ["captures", "uds", "--sessions", "--json"],
    ],
    ids=["align-json", "align-csv", "correlate", "hunt", "decode", "sessions"],
)
def test_the_output_is_the_same_in_every_zone(profile, capsys, argv):
    outputs = [_run(profile, argv, zone, capsys) for zone in ZONES]
    assert outputs[0].strip(), f"{argv[0]} printed nothing"
    assert outputs[0] == outputs[1]


def test_align_carries_utc_timestamps(profile, capsys):
    argv = ["align", "ALPHA:22F001:ALPHA_RAMP", "BETA:22F002:BETA_RAMP", "--json"]
    rows = json.loads(_run(profile, argv, "Asia/Tokyo", capsys))
    assert rows[0]["timestamp"] == START
    assert rows[-1]["timestamp"] == "2026-10-25T00:08:00.000Z"
