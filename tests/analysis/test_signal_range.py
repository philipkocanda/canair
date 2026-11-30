"""The decoded range of a signal over a PID's saved captures, and the health checks."""

from __future__ import annotations

from datetime import datetime, timedelta

from canair.analysis import signal_range
from canair.analysis.align import TimePoint
from canair.analysis.signal_range import (
    constant_finding,
    duplicate_groups,
    is_bare_byte,
    monotonic_finding,
    range_finding,
    reads_narrower_signed,
    session_level_finding,
    signed_reading,
)
from canair.cli.profile_context import active


def _captures(monkeypatch, payloads):
    monkeypatch.setattr(
        signal_range, "load_pid_captures", lambda ecu, pid, **__: [{"payload": p} for p in payloads]
    )


def test_no_captures(monkeypatch):
    _captures(monkeypatch, [])
    found = signal_range.capture_range("BMS", "2101", "X", {"expression": "B4"}, profile=active())
    assert found == signal_range.CaptureRange(0, [], [], None)


def test_values_across_captures(monkeypatch):
    _captures(monkeypatch, ["6101" + "0A", "6101" + "14"])
    found = signal_range.capture_range("BMS", "2101", "X", {"expression": "B3"}, profile=active())
    assert found.captures == 2
    assert found.values == [10.0, 20.0] and found.error is None


BASE = datetime(2026, 7, 22, 9, 0, 0)


def _points(values, start=0.0, step=1.0):
    return [
        TimePoint.at(BASE + timedelta(seconds=start + i * step), float(v))
        for i, v in enumerate(values)
    ]


def test_range_names_the_values_outside_the_bounds():
    found = range_finding([0, 80, 255], {"min": "0", "max": "160"})
    assert found is not None
    assert found.data["outside"] == 1 and found.data["observed_max"] == 255
    assert range_finding([0, 80, 160], {"min": "0", "max": "160"}) is None
    assert range_finding([5, 900], {}) is None


def test_range_accepts_one_sided_bounds():
    assert range_finding([-4.8, 10], {"min": 0}) is not None
    assert range_finding([-4.8, 10], {"max": 100}) is None


def test_constant_needs_enough_rows():
    assert constant_finding([100.0] * 30) is not None
    assert constant_finding([100.0] * 5) is None
    assert constant_finding([1.0, 2.0] * 20) is None


def test_session_level_holds_inside_a_recording_and_moves_between():
    recordings = [_points([level] * 8, start=i * 10_000) for i, level in enumerate([5, 7, 9, 12])]
    points = [tp for rec in recordings for tp in rec]
    found = session_level_finding(points)
    assert found is not None and found.data == {"flat_sessions": 4, "sessions": 4}


def test_session_level_ignores_a_flag_and_a_moving_signal():
    flag = [tp for i, v in enumerate([0, 1, 0]) for tp in _points([v] * 8, start=i * 10_000)]
    assert session_level_finding(flag) is None
    moving = [tp for i in range(4) for tp in _points(range(8), start=i * 10_000)]
    assert session_level_finding(moving) is None


def test_monotonic_skips_a_signal_named_a_counter():
    rising = [float(i) for i in range(100)]
    assert monotonic_finding("COOLANT_TEMP", {}, rising) is not None
    assert monotonic_finding("EVENT_COUNTER", {}, rising) is None
    assert monotonic_finding("X", {"unit": "km"}, rising) is not None
    assert monotonic_finding("X", {"unit": "hours"}, rising) is None
    assert monotonic_finding("COOLANT_TEMP", {}, [float(i % 5) for i in range(100)]) is None


def test_duplicates_are_grouped_and_constants_are_not():
    moving = [float(i % 7) for i in range(30)]
    series = {
        "A": _points(moving),
        "B": _points(moving),
        "C": _points([v + 1 for v in moving]),
        "D": _points([1.0] * 30),
        "E": _points([1.0] * 30),
    }
    assert duplicate_groups(series) == [["A", "B"]]


def test_signed_reading_wraps_only_the_high_half():
    assert [tp.value for tp in signed_reading(_points([0, 5, 127, 128, 255]))] == [
        0,
        5,
        127,
        -128,
        -1,
    ]
    assert signed_reading(_points([0, 5, 127])) is None


def test_a_wrapping_byte_reads_narrower_signed():
    assert reads_narrower_signed(_points([0, 40, 77, 254, 255, 3])) is not None
    assert reads_narrower_signed(_points(range(0, 256, 5))) is None
    assert reads_narrower_signed(_points([1, 2, 3])) is None


def test_only_a_bare_byte_is_a_signed_candidate():
    assert is_bare_byte({"expression": "B12"})
    assert not is_bare_byte({"expression": "B12-100"})
    assert not is_bare_byte({"expression": "[B11:B12]"})
