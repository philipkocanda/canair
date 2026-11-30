"""The session clock: legacy times read as before, to the bit, in any zone."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta

import pytest

from canair.captures.clock import (
    as_epoch_s,
    as_instant,
    format_start,
    legacy_clock,
    microsecond_epoch,
    open_clock,
    parse_day,
    parse_offset_ms,
    parse_start,
    seconds_between,
    session_clock,
    stamp,
    utc_clock,
    wall_seconds_between,
    wall_shifted_epoch,
)

# 2026-10-25 repeats 02:00-03:00 in Europe/Amsterdam; 2026-03-29 skips it.
FALL_BACK = date(2026, 10, 25)
SPRING_FORWARD = date(2026, 3, 29)


@pytest.fixture(params=["Europe/Amsterdam", "UTC", "America/New_York"])
def zone(request, monkeypatch):
    monkeypatch.setenv("TZ", request.param)
    time.tzset()
    yield request.param
    monkeypatch.undo()
    time.tzset()


def _times():
    """Times of day across a whole day, with a fraction, including the transition hours."""
    for h in range(24):
        for m in (0, 1, 29, 59):
            for s, ms in ((0, 0), (59, 999), (30, 123)):
                yield f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


class TestParseOffset:
    @pytest.mark.parametrize(
        ("raw", "ms"),
        [
            ("00:00:00.000", 0.0),
            ("12:34:56.789", 45_296_789.0),
            ("12:34:56", 45_296_000.0),
            ("9:05:00", 32_700_000.0),
            ("09:05", 32_700_000.0),
            (" 09:05:01.5 ", 32_701_500.0),
            ("09:05:01.000250", 32_701_000.25),
        ],
    )
    def test_reads_a_time_of_day(self, raw, ms):
        assert parse_offset_ms(raw) == ms

    @pytest.mark.parametrize("raw", [None, "", "NO DATA", "24:00:00", "10:60:00", "1:2:3:4", "1.5"])
    def test_refuses_what_is_not_a_time_of_day(self, raw):
        assert parse_offset_ms(raw) is None


class TestLegacyEpoch:
    @pytest.mark.parametrize("day", [date(2026, 7, 22), FALL_BACK, SPRING_FORWARD])
    def test_equals_the_naive_timestamp_to_the_bit(self, zone, day):
        clock = legacy_clock(day)
        for raw in _times():
            naive = datetime.combine(day, datetime.strptime(raw, "%H:%M:%S.%f").time())
            assert clock.epoch_of(raw) == naive.timestamp(), raw

    @pytest.mark.parametrize("day", [date(2026, 7, 22), FALL_BACK, SPRING_FORWARD])
    def test_read_gives_both_answers_of_one_parse(self, zone, day):
        clock = legacy_clock(day)
        for raw in [*_times(), "9:05:00", "12:00", "24:00:00.000", "ab:cd:ef.ghi", ""]:
            assert clock.read(raw) == (clock.offset_ms(raw), clock.epoch_of(raw)), raw

    def test_a_transition_day_reads_through_the_zone_rules(self, zone):
        clock = legacy_clock(FALL_BACK)
        assert (clock.origin_s is None) == (zone == "Europe/Amsterdam")

    def test_both_passes_of_a_repeated_hour_read_as_the_first(self, zone):
        if zone != "Europe/Amsterdam":
            pytest.skip("the repeated hour is Amsterdam's")
        clock = legacy_clock(FALL_BACK)
        assert clock.instant(parse_offset_ms("02:30:00")) == datetime(
            2026, 10, 25, 0, 30, tzinfo=UTC
        )

    def test_no_day_or_no_time_is_no_instant(self):
        assert legacy_clock(None).epoch_of("10:00:00") is None
        assert legacy_clock(FALL_BACK).epoch_of("") is None

    def test_session_clock_reads_the_session_date(self):
        assert session_clock({"date": "2026-04-17-b"}).day == date(2026, 4, 17)
        assert parse_day("not a date") is None


class TestEpochHelpers:
    def test_an_instant_round_trips(self):
        at = legacy_clock(date(2026, 7, 22)).epoch_of("09:02:19.432")
        assert as_epoch_s(as_instant(at)) == at
        assert microsecond_epoch(at) == at

    def test_seconds_between_is_exact_to_the_microsecond(self):
        a = as_epoch_s(datetime(2026, 7, 22, 9, 0, 0))
        b = as_epoch_s(datetime(2026, 7, 22, 9, 5, 0))
        assert seconds_between(a, b) == 300.0

    def test_wall_gap_across_a_clock_change_is_the_wall_clock_gap(self, zone):
        clock = legacy_clock(FALL_BACK)
        a, b = clock.epoch_of("02:59:59.000"), clock.epoch_of("03:00:00.000")
        naive = datetime(2026, 10, 25, 3) - datetime(2026, 10, 25, 2, 59, 59)
        assert wall_seconds_between(a, b) == naive.total_seconds()

    def test_wall_shift_matches_naive_arithmetic(self, zone):
        at = legacy_clock(FALL_BACK).epoch_of("02:30:00.250")
        shift = timedelta(seconds=3600.5)
        naive = datetime(2026, 10, 25, 2, 30, 0, 250000) + shift
        assert wall_shifted_epoch(at, shift) == naive.timestamp()


class TestStamp:
    def test_writes_the_local_date_and_time(self, zone):
        at = 1_792_876_716.17
        local = datetime.fromtimestamp(at)
        assert stamp(at) == (local.strftime("%Y-%m-%d"), local.strftime("%H:%M:%S.%f")[:-3])
        assert stamp(at, ms=False).time == local.strftime("%H:%M:%S")

    def test_takes_a_datetime(self):
        naive = datetime(2026, 7, 22, 9, 0, 0, 123000)
        assert stamp(naive) == ("2026-07-22", "09:00:00.123")
        assert stamp(naive.astimezone(UTC)) == ("2026-07-22", "09:00:00.123")


# 2026-11-30T14:02:11.250Z
START = "2026-11-30T14:02:11.250Z"
START_MS = 1_796_047_331_250


class TestUtcClock:
    def test_start_round_trips(self):
        assert parse_start(START) == START_MS
        assert format_start(START_MS) == START
        for bad in (
            None,
            "",
            "2026-11-30T14:02:11Z",
            "2026-11-30 14:02:11.250",
            "2026-13-01T00:00:00.000Z",
        ):
            assert parse_start(bad) is None

    def test_a_session_with_a_start_is_on_the_utc_clock(self):
        clock = session_clock({"date": "2026-11-30", "start": START})
        assert clock.utc and clock.start_ms == START_MS
        assert clock.day == date(2026, 11, 30)
        assert not session_clock({"date": "2026-11-30"}).utc

    def test_a_loaded_row_names_its_clock_by_session_start(self):
        assert session_clock({"date": "2026-11-30", "session_start": START}).utc

    def test_reads_rows_and_marks_in_milliseconds_since_start(self, zone):
        clock = utc_clock(START_MS)
        assert clock.row({"t_ms": 0}) == (0.0, START_MS / 1000)
        assert clock.row({"t_ms": 90_000_000}) == (90_000_000.0, (START_MS + 90_000_000) / 1000)
        assert clock.row({"time": "14:02:11.250"}) == (None, None)
        assert clock.row({"t_ms": -1}) == (None, None)
        assert clock.mark({"at_ms": 5, "until_ms": 9}) == 5.0
        assert clock.mark({"at_ms": 5, "until_ms": 9}, "until") == 9.0
        assert clock.mark({"at": "14:00:00"}) is None

    def test_the_answer_does_not_depend_on_the_zone(self, zone):
        clock = session_clock({"date": "2026-10-25", "start": "2026-10-25T00:30:00.000Z"})
        assert clock.instant(3_600_000) == datetime(2026, 10, 25, 1, 30, tzinfo=UTC)

    def test_offset_of_inverts_epoch_s(self, zone):
        clock = utc_clock(START_MS)
        assert clock.offset_of(clock.epoch_s(12_345.0)) == pytest.approx(12_345.0)
        legacy = legacy_clock(date(2026, 7, 22))
        at = legacy.epoch_of("09:02:19.432")
        assert legacy.offset_of(at) == pytest.approx(parse_offset_ms("09:02:19.432"))

    def test_open_clock_stamps_whole_milliseconds_since_start(self):
        clock = open_clock(START_MS / 1000)
        assert clock.header() == {"date": "2026-11-30", "start": START}
        assert clock.stamp(START_MS / 1000 + 1.2346) == 1235
        assert clock.stamp(START_MS / 1000 - 5) == 0
        assert clock.stamp(datetime.fromtimestamp(START_MS / 1000 + 2, UTC)) == 2000

    def test_a_legacy_clock_writes_nothing(self):
        with pytest.raises(ValueError):
            legacy_clock(date(2026, 7, 22)).stamp(0.0)
        with pytest.raises(ValueError):
            legacy_clock(date(2026, 7, 22)).header()
