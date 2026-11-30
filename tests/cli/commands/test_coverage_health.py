"""``canair coverage --health``: the flag, its JSON and its refusals."""

from __future__ import annotations

import json

from canair import cli
from tests.support.golden import FIXTURE_PROFILES_DIR

PROFILE = str(FIXTURE_PROFILES_DIR / "single-frame")


def _run(capsys, *argv):
    rc = cli.main(["--profile", PROFILE, "coverage", *argv])
    return rc, capsys.readouterr()


def test_json_lists_each_signal_with_findings(capsys):
    rc, cap = _run(capsys, "--health", "--json")
    assert rc == 0
    rows = json.loads(cap.out)
    assert {r["signal"] for r in rows} == {"ALPHA_RAMP", "BETA_RAMP"}
    assert all(f["kind"] == "monotonic" for r in rows for f in r["findings"])


def test_a_pid_filter_narrows_the_audit(capsys):
    rc, cap = _run(capsys, "--health", "--json", "ALPHA", "22F001")
    assert rc == 0
    assert [r["signal"] for r in json.loads(cap.out)] == ["ALPHA_RAMP"]


def test_a_byte_gap_flag_is_refused(capsys):
    rc, cap = _run(capsys, "--health", "--unmapped")
    assert rc == 2
    assert "--health" in cap.err
