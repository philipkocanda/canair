"""A session on the UTC clock: a ``start`` and millisecond offsets, read on any machine alike."""

from __future__ import annotations

import json
import time
from datetime import UTC, date, datetime
from itertools import pairwise
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from canair.captures.actuations import actuations_in
from canair.captures.dates import entry_datetime, filter_by_date_range, session_anchors
from canair.captures.store import flatten_session
from canair.cli.args.scope import parse_iso_datetime
from canair.cli.profile_context import active
from canair.render.clock import set_display_zone
from canair.validation._common import CAPTURES_SCHEMA_FILE
from canair.validation.captures import validate_captures_file

# 23:59:58.500 UTC: the session runs past UTC midnight.
START = "2026-10-24T23:59:58.500Z"
START_S = datetime(2026, 10, 24, 23, 59, 58, 500000, tzinfo=UTC).timestamp()


def _session() -> dict:
    return {
        "date": "2026-10-24",
        "start": START,
        "label": "overnight",
        "vehicle_states": ["CHARGING", "READY"],
        "state_spans": {
            "source": "record",
            "spans": [
                {"at_ms": 0, "states": ["CHARGING"]},
                {"at_ms": 3_000, "states": ["READY"]},
            ],
        },
        "link_events": [{"at_ms": 1_000, "until_ms": 2_000, "kind": "disconnect"}],
        "actuations": [
            {"at_ms": 2_500, "rx": "0x7EC", "kind": "iocontrol", "id": "BC0C", "action": "on"}
        ],
        "captures": [
            {"rx": "0x7EC", "pid": "2101", "payload": "6101AA", "t_ms": 500},
            {"rx": "0x7EC", "pid": "2101", "payload": "6101AB", "t_ms": 4_000},
            {"rx": "0x7EC", "pid": "2101", "response": "NRC 0x31 (requestOutOfRange)"},
        ],
    }


@pytest.fixture(params=["Europe/Amsterdam", "UTC", "America/New_York"])
def zone(request, monkeypatch):
    monkeypatch.setenv("TZ", request.param)
    time.tzset()
    yield request.param
    monkeypatch.undo()
    time.tzset()


def _rows():
    return flatten_session(Path("2026-10-24.json"), 0, _session(), rx_index={}, profile=active())


class TestLoading:
    def test_rows_carry_their_offset_and_instant(self, zone):
        rows = _rows()
        assert [r["t_ms"] for r in rows] == [500.0, 4_000.0, None]
        assert rows[0]["epoch_s"] == START_S + 0.5
        assert entry_datetime(rows[1]) == datetime(2026, 10, 25, 0, 0, 2, 500000, tzinfo=UTC)
        assert rows[2]["epoch_s"] is None
        assert all(r["time"] == "" and r["session_start"] == START for r in rows)

    def test_states_resolve_through_spans_on_offsets(self):
        rows = _rows()
        assert rows[0]["vehicle_states"] == ["CHARGING"]
        assert rows[1]["vehicle_states"] == ["READY"]

    def test_events_and_actuations_carry_offsets(self):
        row = _rows()[0]
        assert row["session_link_events"][0]["at_ms"] == 1_000
        assert row["session_link_events"][0]["until_ms"] == 2_000
        ((when, act),) = actuations_in([row])
        assert act["at_ms"] == 2_500
        assert when == datetime(2026, 10, 25, 0, 0, 1, tzinfo=UTC)


class TestValidation:
    def _check(self, tmp_path, session, name="2026-10-24.json"):
        path = tmp_path / name
        path.write_text(json.dumps({"sessions": [session]}))
        schema = json.loads(Path(CAPTURES_SCHEMA_FILE).read_text())
        return validate_captures_file(path, Draft202012Validator(schema), {0x7EC})

    def test_a_utc_session_is_valid(self, tmp_path):
        assert self._check(tmp_path, _session()) == []

    def test_its_date_is_the_utc_date_of_its_start(self, tmp_path):
        session = {**_session(), "date": "2026-10-25"}
        errors = self._check(tmp_path, session, "2026-10-25.json")
        assert any("not the UTC date of its start" in e for e in errors)

    def test_a_session_never_mixes_the_two_forms(self, tmp_path):
        mixed = _session()
        mixed["captures"].append({"rx": "0x7EC", "pid": "2101", "payload": "61", "time": "1:00"})
        assert any("never mixes" in e for e in self._check(tmp_path, mixed))
        legacy = {**_session(), "captures": [{"rx": "0x7EC", "pid": "2101", "payload": "61"}]}
        del legacy["start"]
        assert any("link_events" in e or "state_spans" in e for e in self._check(tmp_path, legacy))
        legacy["captures"][0]["t_ms"] = 5
        assert any("never mixes" in e for e in self._check(tmp_path, legacy))

    def test_an_offset_is_a_whole_millisecond_of_zero_or_more(self, tmp_path):
        session = _session()
        session["captures"][0]["t_ms"] = -1
        assert self._check(tmp_path, session)
        session["captures"][0]["t_ms"] = 1.5
        assert self._check(tmp_path, session)


class TestScope:
    """The scope flags read in the display zone; a row is in scope by its own instant."""

    def test_a_session_past_midnight_counts_towards_both_days(self, zone):
        set_display_zone("utc")
        try:
            rows = _rows()
            first = filter_by_date_range(rows, date(2026, 10, 24), date(2026, 10, 24))
            second = filter_by_date_range(rows, date(2026, 10, 25), date(2026, 10, 25))
        finally:
            set_display_zone(None)
        assert [r["t_ms"] for r in first] == [500.0, None]  # the untimed row sits at the start
        assert [r["t_ms"] for r in second] == [4_000.0]

    def test_a_day_is_a_day_of_the_display_zone(self, zone):
        set_display_zone("Asia/Tokyo")  # UTC+9: the whole session is on the 25th there
        try:
            rows = filter_by_date_range(_rows(), date(2026, 10, 25), date(2026, 10, 25))
        finally:
            set_display_zone(None)
        assert len(rows) == 3

    def test_a_z_suffix_is_utc(self, zone):
        since = parse_iso_datetime("2026-10-25T00:00:00Z")
        assert since == datetime(2026, 10, 25, tzinfo=UTC)
        assert [r["t_ms"] for r in filter_by_date_range(_rows(), since=since)] == [4_000.0]
        assert parse_iso_datetime("2026-10-25 00:00") == datetime(2026, 10, 25)

    def test_an_untimed_session_sits_at_its_start(self):
        session = {**_session(), "captures": [{"rx": "0x7EC", "pid": "scan", "response": "x"}]}
        rows = flatten_session(Path("2026-10-24.json"), 0, session, rx_index={}, profile=active())
        ((_key, anchor),) = session_anchors(rows).items()
        assert anchor == datetime(2026, 10, 24, 23, 59, 58, 500000, tzinfo=UTC)


class _FakeClock:
    """``time.time()`` that steps by ``step_s`` from ``start``, one reading per call."""

    def __init__(self, start: datetime, step_s: float) -> None:
        self.now = start.timestamp()
        self.step_s = step_s

    def __call__(self) -> float:
        self.now += self.step_s
        return self.now


# A recording that crosses local midnight, the hour Amsterdam repeats (2026-10-25,
# 02:00-03:00 twice) and the hour it skips (2026-03-29, 02:00-03:00 missing).
SPANS = {
    "midnight": datetime(2026, 7, 22, 21, 40, tzinfo=UTC),  # 23:40 local
    "repeated_hour": datetime(2026, 10, 24, 23, 40, tzinfo=UTC),  # 01:40 local, summer time
    "skipped_hour": datetime(2026, 3, 29, 0, 40, tzinfo=UTC),  # 01:40 local, winter time
}


class TestRecordingAcrossClockChanges:
    @pytest.mark.parametrize("span", sorted(SPANS))
    def test_one_session_with_strictly_increasing_offsets(self, tmp_path, monkeypatch, span):
        from canair.captures import clock as clock_module
        from canair.captures import io as capture_io
        from canair.captures.journal import CaptureJournal
        from canair.captures.store import load_all_captures

        monkeypatch.setenv("TZ", "Europe/Amsterdam")
        time.tzset()
        try:
            fake = _FakeClock(SPANS[span], 30.0)  # a poll every 30 s, for two hours
            monkeypatch.setattr(clock_module._time, "time", fake)
            journal = CaptureJournal.open(tmp_path, label=span, profile=active())
            for n in range(240):
                journal.append("0x7EC", "2101", f"6101{n % 256:02X}")
            journal.reconcile()
            files = sorted(tmp_path.glob("*.json"))
            assert len(files) == 1
            (session,) = capture_io.load_capture_file(files[0])["sessions"]
            offsets = [c["t_ms"] for c in session["captures"]]
            assert len(offsets) == 240
            assert all(b > a for a, b in pairwise(offsets))
            assert all(b - a == 30_000 for a, b in pairwise(offsets))
            rows = load_all_captures(tmp_path, profile=active())
            epochs = [r["epoch_s"] for r in rows]
            assert all(b - a == pytest.approx(30.0) for a, b in pairwise(epochs))
        finally:
            monkeypatch.undo()
            time.tzset()
