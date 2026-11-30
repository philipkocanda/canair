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
from tests.support.profiles import bundled_profile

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


def _legacy_session() -> dict:
    """A ramp that crosses the autumn clock change in Europe/Amsterdam, in local time.

    Rows 0-19 read 02:50:00 to 02:59:30 on the first pass, rows 20-39 02:00:00 to 02:09:30 on
    the second pass, so a reader that reads every 02:xx as the first pass pairs them an hour
    apart.
    """
    captures = []
    for n in range(40):
        wall = (
            f"02:{50 + n // 2:02d}:{(n % 2) * 30:02d}.000"
            if n < 20
            else (f"02:{(n - 20) // 2:02d}:{(n % 2) * 30:02d}.000")
        )
        captures.append(
            {"rx": "0x7A8", "pid": "22F001", "payload": f"62F001{n:02X}7F20B0", "time": wall}
        )
        captures.append(
            {"rx": "0x7B8", "pid": "22F002", "payload": f"62F002{n:02X}7F0011", "time": wall}
        )
    return {
        "date": "2026-10-25",
        "label": "legacy ramp",
        "vehicle_states": ["RUN"],
        "captures": captures,
    }


@pytest.fixture
def converted_profile(tmp_path) -> Path:
    from zoneinfo import ZoneInfo

    from canair.captures.utc_store import apply_conversion, plan_conversion

    root = tmp_path / "single-frame"
    shutil.copytree(FIXTURE_PROFILES_DIR / "single-frame", root)
    shutil.rmtree(root / "captures")
    (root / "captures").mkdir()
    capture_io.dump_capture_file(
        root / "captures" / "2026-10-25.json", {"sessions": [_legacy_session()]}
    )
    conv = plan_conversion(root / "captures", ZoneInfo("Europe/Amsterdam"))
    assert conv.problems == [] and conv.count("converted") == 1
    apply_conversion(root / "captures", conv)
    return root


@pytest.mark.parametrize(
    "argv",
    [
        ["align", "ALPHA:22F001:ALPHA_RAMP", "BETA:22F002:BETA_RAMP", "--json"],
        ["correlate", "uds", "--json"],
        ["hunt", "uds", "BETA", "22F002", "--against", "ALPHA:22F001:ALPHA_RAMP", "--json"],
    ],
    ids=["align-json", "correlate", "hunt"],
)
def test_a_converted_session_across_the_repeated_hour_reads_the_same_in_every_zone(
    converted_profile, capsys, argv
):
    outputs = [_run(converted_profile, argv, zone, capsys) for zone in ZONES]
    assert outputs[0].strip(), f"{argv[0]} printed nothing"
    assert outputs[0] == outputs[1]


def test_a_converted_session_has_no_hour_long_jump_in_the_repeated_hour(converted_profile, capsys):
    argv = ["align", "ALPHA:22F001:ALPHA_RAMP", "BETA:22F002:BETA_RAMP", "--json"]
    rows = json.loads(_run(converted_profile, argv, "UTC", capsys))
    stamps = [r["timestamp"] for r in rows]
    assert stamps == sorted(stamps)
    # 02:59:30 CEST is 00:59:30Z and 02:00:00 CET is 01:00:00Z: the two passes are 30 s apart.
    assert stamps[19] == "2026-10-25T00:59:30.000Z"
    assert stamps[20] == "2026-10-25T01:00:00.000Z"


@pytest.mark.parametrize(
    "argv",
    [
        ["align", "BMS:2101:SOC_BMS", "BMS:2101:OPERATING_TIME", "--json"],
        ["correlate", "uds", "BMS", "--json"],
        ["hunt", "uds", "BMS", "2101", "--against", "BMS:2101:SOC_BMS", "--json"],
    ],
    ids=["align-json", "correlate", "hunt"],
)
def test_the_bundled_repeated_hour_reads_the_same_in_every_zone(capsys, argv):
    """The 2026-10-25 clock change in the converted Ioniq store, read under two ``TZ`` values."""
    window = ["--since", "2026-10-24T22:00Z", "--until", "2026-10-25T04:00Z"]
    outputs = [_run(bundled_profile().root, [*argv, *window], z, capsys) for z in ZONES]
    assert outputs[0].strip(), f"{argv[0]} printed nothing"
    assert outputs[0] == outputs[1]
