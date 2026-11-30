"""The capture counts behind ``canair ecu`` (:mod:`canair.analysis.ecu_summary`)."""

from __future__ import annotations

from collections import Counter

import pytest

from canair.analysis import ecu_summary
from canair.cli.profile_context import active

COUNTS = Counter({("BMS", "2101"): 7, ("BMS", "2105"): 2, ("VCU", "2101"): 4, ("", "2101"): 1})


@pytest.fixture
def counted(monkeypatch):
    monkeypatch.setattr(ecu_summary, "count_captures", lambda *, profile: COUNTS)


def test_totals_per_ecu(counted):
    assert ecu_summary.all_captures_by_ecu(profile=active()) == {"BMS": 9, "VCU": 4, "": 1}


def test_counts_per_pid_of_one_ecu_in_any_case(counted):
    per_pid, total = ecu_summary.captures_by_pid("bms", profile=active())
    assert (per_pid, total) == ({"2101": 7, "2105": 2}, 9)


def test_an_ecu_without_captures(counted):
    assert ecu_summary.captures_by_pid("MCU", profile=active()) == (Counter(), 0)


def test_the_counts_never_build_the_rows(counted, monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("the summary loaded every row to count them")

    monkeypatch.setattr(ecu_summary, "load_all_captures", refuse)
    assert ecu_summary.all_captures_by_ecu(profile=active())["BMS"] == 9
    assert ecu_summary.captures_by_pid("BMS", profile=active())[1] == 9


def test_an_unreadable_store_counts_nothing(monkeypatch):
    def broken(*, profile):
        raise ValueError("2026-01-01.json: not a readable capture file")

    monkeypatch.setattr(ecu_summary, "count_captures", broken)
    assert ecu_summary.all_captures_by_ecu(profile=active()) == Counter()
    assert ecu_summary.captures_by_pid("BMS", profile=active()) == (Counter(), 0)
