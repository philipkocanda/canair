"""Capture instants shown in the display zone."""

from __future__ import annotations

from datetime import UTC, date, datetime

from canair.render.clock import display_wall, format_bound, format_time, in_display_zone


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
