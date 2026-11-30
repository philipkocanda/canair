"""Capture instants shown in the display zone."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime

import pytest

from canair.render.clock import (
    DayMarker,
    display_wall,
    display_zone,
    format_bound,
    format_epoch,
    format_time,
    format_wall,
    in_display_zone,
    iso_utc,
    set_display_zone,
    wall_epoch,
)


def test_an_instant_shows_as_the_local_wall_clock():
    local = datetime(2026, 7, 22, 9, 0, 0, 123000)
    instant = local.astimezone(UTC)
    assert display_wall(instant) == local
    assert format_time(instant, "%H:%M:%S") == "09:00:00"
    assert in_display_zone(instant).utcoffset() == local.astimezone().utcoffset()


def test_a_naive_time_is_already_wall_time():
    naive = datetime(2026, 7, 22, 9, 0)
    assert display_wall(naive) == naive
    assert display_wall(None) is None


def test_a_bound_prints_as_before():
    assert format_bound(date(2026, 11, 29)) == "2026-11-29"
    local = datetime(2026, 11, 30, 12, 26, 18, 387000)
    assert format_bound(local.astimezone(UTC)) == "2026-11-30T12:26:18.387000"


@pytest.fixture
def zone(request, monkeypatch):
    """The system zone set to ``request.param``, and the display zone reset after."""
    monkeypatch.setenv("TZ", getattr(request, "param", "Europe/Amsterdam"))
    time.tzset()
    yield
    set_display_zone(None)
    monkeypatch.undo()
    time.tzset()


# 2026-10-25: Amsterdam repeats 02:00-03:00 (UTC+02:00, then UTC+01:00).
FIRST_PASS = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
SECOND_PASS = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)


class TestDisplayZone:
    def test_utc_and_a_zone_name_override_the_system_zone(self, zone):
        set_display_zone("utc")
        assert format_time(FIRST_PASS, "%H:%M") == "00:30"
        set_display_zone("America/New_York")
        assert format_time(FIRST_PASS, "%H:%M") == "20:30"
        set_display_zone("local")
        assert display_zone() is None

    def test_an_unknown_zone_is_refused(self, zone):
        with pytest.raises(ValueError):
            set_display_zone("Mars/Olympus_Mons")

    @pytest.mark.parametrize("name", [None, "Europe/Amsterdam"])
    def test_a_repeated_hour_carries_its_offset(self, zone, name):
        set_display_zone(name)
        assert format_time(FIRST_PASS, "%H:%M:%S") == "02:30:00 UTC+02:00"
        assert format_time(SECOND_PASS, "%H:%M:%S") == "02:30:00 UTC+01:00"
        assert format_time(datetime(2026, 10, 25, 3, 0, tzinfo=UTC), "%H:%M") == "04:00"
        assert format_time(FIRST_PASS, "%Y-%m-%d") == "2026-10-25"
        assert format_wall(display_wall(SECOND_PASS), "%H:%M") == "02:30 UTC+01:00"
        assert format_epoch(SECOND_PASS.timestamp(), "%H:%M:%S", ms=True) == (
            "02:30:00.000 UTC+01:00"
        )

    @pytest.mark.parametrize("name", [None, "utc", "Asia/Tokyo"])
    def test_wall_epoch_inverts_display_wall(self, zone, name):
        set_display_zone(name)
        at = datetime(2026, 7, 22, 9, 0, 0, 250000, tzinfo=UTC)
        assert wall_epoch(display_wall(at)) == at.timestamp()

    def test_machine_output_is_utc_whatever_the_zone(self, zone):
        set_display_zone("Asia/Tokyo")
        assert iso_utc(SECOND_PASS) == "2026-10-25T01:30:00.000Z"
        assert iso_utc(SECOND_PASS.timestamp() + 0.0126) == "2026-10-25T01:30:00.013Z"
        assert iso_utc(display_wall(SECOND_PASS)) == "2026-10-25T01:30:00.000Z"
        assert iso_utc(None) is None


class TestDayMarker:
    def test_a_multi_day_timeline_says_each_new_date(self, zone):
        mark = DayMarker(True)
        days = [
            datetime(2026, 10, 24, 21, 0, tzinfo=UTC),
            datetime(2026, 10, 24, 23, 0, tzinfo=UTC),
        ]
        assert mark(days[0]) == "2026-10-24"
        assert mark(days[0]) == ""
        assert mark(days[1]) == "2026-10-25"  # 01:00 in Amsterdam

    def test_a_single_day_says_nothing(self, zone):
        assert DayMarker(False)(FIRST_PASS) == ""
