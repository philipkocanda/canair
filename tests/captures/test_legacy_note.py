"""An analysis command says once that legacy sessions in its scope read in this machine's zone."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from canair.captures import dates


@pytest.fixture(autouse=True)
def _fresh_note():
    saved = list(dates._noted_legacy)
    dates._noted_legacy.clear()
    yield
    dates._noted_legacy[:] = saved


def row(session: int, *, start: str = "", epoch: float | None = 1.0) -> dict:
    return {"_path": "f.json", "_session_idx": session, "session_start": start, "epoch_s": epoch}


def test_legacy_sessions_in_scope_are_noted_once(capsys):
    rows = [row(0), row(0), row(1)]
    dates.filter_by_date_range(rows)
    dates.filter_by_date_range(rows)
    err = capsys.readouterr().err
    assert err.count("legacy capture session(s) in scope") == 1
    assert "2 legacy capture session(s)" in err
    assert "--convert-to-utc" in err


def test_utc_and_untimed_sessions_are_not_legacy(capsys):
    dates.filter_by_date_range([row(0, start="2026-07-10T09:00:00.000Z"), row(1, epoch=None)])
    assert capsys.readouterr().err == ""


def test_only_sessions_left_in_scope_count(capsys):
    old, new = row(0, epoch=100.0), row(1, epoch=10**9)
    kept = dates.filter_by_date_range([old, new], since=None, until=None)
    assert len(kept) == 2
    capsys.readouterr()
    dates._noted_legacy.clear()
    dates.filter_by_date_range([old, new], since=datetime(2001, 1, 1, tzinfo=UTC))
    assert "1 legacy capture session(s)" in capsys.readouterr().err
