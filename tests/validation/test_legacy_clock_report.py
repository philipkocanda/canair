"""``validate captures``: the legacy-clock finding, once per profile."""

from __future__ import annotations

import time

import pytest

from canair.captures import io as capture_io
from canair.validation.captures import legacy_clock_report


def _legacy(day: str, *times: str) -> dict:
    caps = [{"rx": "0x7EC", "pid": "2101", "payload": "6101AA", "time": t} for t in times]
    return {"date": day, "label": "t", "captures": caps}


@pytest.fixture
def amsterdam(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Amsterdam")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_it_counts_timed_legacy_sessions_and_names_those_across_a_repeated_hour(
    tmp_path, amsterdam
):
    capture_io.dump_capture_file(
        tmp_path / "2026-10-25.json",
        {
            "sessions": [
                _legacy("2026-10-25", "02:10:00.000", "02:20:00.000"),
                _legacy("2026-10-25", "10:00:00.000"),
                {"date": "2026-10-25", "label": "scan", "captures": [{"rx": "0x7EC", "pid": "1"}]},
                {
                    "date": "2026-10-25",
                    "start": "2026-10-25T09:00:00.000Z",
                    "label": "new",
                    "captures": [{"rx": "0x7EC", "pid": "2101", "payload": "6101", "t_ms": 0}],
                },
            ]
        },
    )
    found = legacy_clock_report([tmp_path / "2026-10-25.json"])
    assert found.sessions == 2
    assert found.repeated_hour == ("2026-10-25.json[0]",)


def test_a_converted_store_reports_nothing(tmp_path):
    capture_io.dump_capture_file(
        tmp_path / "2026-07-10.json",
        {
            "sessions": [
                {
                    "date": "2026-07-10",
                    "start": "2026-07-10T09:00:00.000Z",
                    "label": "new",
                    "captures": [{"rx": "0x7EC", "pid": "2101", "payload": "6101", "t_ms": 0}],
                }
            ]
        },
    )
    assert legacy_clock_report([tmp_path / "2026-07-10.json"]).sessions == 0
