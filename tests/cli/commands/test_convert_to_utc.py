"""``canair captures uds --convert-to-utc``: the zone, the dry run, the prompt and the write."""

from __future__ import annotations

import json
import time

import pytest

from canair.captures import io as capture_io
from canair.cli import main, profile_context
from canair.ecus.pids import clear_cache


def _session(day: str, times: list[str]) -> dict:
    caps = [{"rx": "0x7EC", "pid": "2101", "payload": "6101AA", "time": t} for t in times]
    return {"date": day, "label": "t", "captures": caps}


@pytest.fixture
def prof(tmp_path):
    root = tmp_path / "prof"
    (root / "ecus").mkdir(parents=True)
    (root / "captures").mkdir()
    (root / "profile.yaml").write_text('car_model: "T"\ninit: "ATSP6;"\n')
    (root / "ecus" / "eng.yaml").write_text(
        "ENG:\n  tx_id: 0x7E4\n  identity:\n    id_protocol: UDS\n"
    )
    capture_io.dump_capture_file(
        root / "captures" / "2026-07-10.json",
        {"sessions": [_session("2026-07-10", ["00:30:00.000", "00:31:00.000"])]},
    )
    saved = profile_context._active
    profile_context.set_active(str(root))
    clear_cache()
    yield root
    profile_context._active = saved
    clear_cache()


def run(root, *args) -> int:
    return main(["--profile", str(root), "captures", "uds", *args])


def stored(root, name: str = "2026-07-10") -> dict:
    return capture_io.load_capture_file(root / "captures" / f"{name}.json")


def test_dry_run_reports_and_writes_nothing(prof, capsys):
    before = (prof / "captures" / "2026-07-10.json").read_text()
    assert run(prof, "--convert-to-utc", "Europe/Amsterdam", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "session(s) convert" in out and "nothing written" in out
    assert "2026-07-10.json → 2026-07-09.json" in out
    assert (prof / "captures" / "2026-07-10.json").read_text() == before


def test_yes_converts_moves_the_session_and_stores_no_zone(prof):
    assert run(prof, "--convert-to-utc", "Europe/Amsterdam", "--yes") == 0
    assert not (prof / "captures" / "2026-07-10.json").exists()
    session = stored(prof, "2026-07-09")["sessions"][0]
    assert session["start"] == "2026-07-09T22:30:00.000Z"
    assert [c["t_ms"] for c in session["captures"]] == [0, 60000]
    assert "Amsterdam" not in (prof / "captures" / "2026-07-09.json").read_text()


def test_json_reports_the_plan_on_stdout(prof, capsys):
    assert run(prof, "--convert-to-utc", "Europe/Amsterdam", "--dry-run", "--json") == 0
    doc = json.loads(capsys.readouterr().out)
    assert (doc["zone"], doc["converted"], doc["dry_run"]) == ("Europe/Amsterdam", 1, True)
    assert doc["moved"][0]["moves_to"] == "2026-07-09"
    assert doc["rows"] == {"before": 2, "after": 2}


def test_an_unknown_zone_is_a_usage_error(prof, capsys):
    assert run(prof, "--convert-to-utc", "Mars/Olympus") == 2
    assert "unknown time zone" in capsys.readouterr().err


def test_without_a_terminal_the_write_needs_yes(prof, capsys):
    assert run(prof, "--convert-to-utc", "Europe/Amsterdam") == 2
    assert "--yes" in capsys.readouterr().err
    assert (prof / "captures" / "2026-07-10.json").exists()


def test_a_bare_flag_asks_whether_this_machines_zone_is_right(prof, monkeypatch, capsys):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        assert run(prof, "--convert-to-utc") == 2
        assert "this machine's zone" in capsys.readouterr().err
        assert run(prof, "--convert-to-utc", "--dry-run") == 0
        assert "recordings read in America/New_York" in capsys.readouterr().out
        assert run(prof, "--convert-to-utc", "--yes") == 0
    finally:
        monkeypatch.undo()
        time.tzset()
    # 00:30 in New York is 04:30 UTC on the same day, so nothing moves.
    assert stored(prof)["sessions"][0]["start"] == "2026-07-10T04:30:00.000Z"


def test_orphaned_journals_must_be_recovered_first(prof, capsys):
    journal = prof / "captures" / ".journal"
    journal.mkdir()
    (journal / "2026-07-10-000000.jsonl").write_text('{"v": 2, "type": "meta"}\n')
    assert run(prof, "--convert-to-utc", "Europe/Amsterdam", "--yes") == 1
    assert "--recover" in capsys.readouterr().err
    assert (prof / "captures" / "2026-07-10.json").exists()
