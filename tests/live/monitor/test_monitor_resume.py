"""A monitor reconnect after a long gap starts a new capture session; a short one does not.

Drives :func:`canair.live.monitor.run.resume_after_drop` with a scripted reconnector, a
real :class:`~canair.live.monitor.record.MonitorRecorder` over a real journal, and a link-event
tracker on a fake clock, so the gap length is exact.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest

from canair.captures import io as capture_io
from canair.live.monitor import run as resume
from canair.live.monitor.link_events import LinkEventTracker
from canair.live.monitor.record import MonitorRecorder
from tests.support.monitor_recorder import FakeController

T0 = datetime(2026, 12, 1, 14, 0, 0)


class _Clock:
    def __init__(self) -> None:
        self.at = T0

    def __call__(self) -> datetime:
        return self.at


class _Controller(FakeController):
    """The recorder's fake controller, plus what the reconnect path reads."""

    def __init__(self, captures_dir, *, reconnects: bool = True) -> None:
        super().__init__(captures_dir)
        self.clock = _Clock()
        self.recorder = MonitorRecorder(self)
        self.link_events = LinkEventTracker(lambda: self.recorder.journal, clock=self.clock)
        self.disconnected = False
        self.reconnecting = False
        self.session_steps = None
        self._reconnects = reconnects
        self.reconnect = self._reconnect

    async def _reconnect(self, controller, steps, *, stop=None, notice=None) -> bool:
        self.disconnected = not self._reconnects
        return self._reconnects

    def drop(self, after_s: float) -> None:
        """Lose the link at the last answer, and reconnect ``after_s`` seconds later."""
        self.disconnected = True
        self.link_events.disconnected("error")
        self.clock.at += timedelta(seconds=after_s)


def _poll(c: _Controller, raw: str) -> None:
    c.link_events.answered(c.clock.at.timestamp())
    c.recorder.observe([("BMS", [{"pid": "2101", "raw_hex": raw}])])


def _resume(c: _Controller) -> tuple[bool, list[str]]:
    said: list[str] = []
    ok = asyncio.run(
        resume.resume_after_drop(
            c, stop=lambda: False, notice=lambda _m: None, announce=said.append
        )
    )
    return ok, said


def _sessions(captures_dir) -> list[dict]:
    out: list[dict] = []
    for path in sorted(captures_dir.glob("*.json")):
        out.extend(capture_io.load_capture_file(path)["sessions"])
    return out


@pytest.fixture(autouse=True)
def _threshold(monkeypatch):
    monkeypatch.setattr(resume, "new_session_after", lambda: 300.0)


def test_a_short_gap_continues_the_session(tmp_path):
    c = _Controller(tmp_path)
    c.recorder.open_journal("drive", None, None)
    journal = c.recorder.journal
    _poll(c, "6101AA")
    c.drop(after_s=120)
    ok, said = _resume(c)
    assert ok and not said
    assert c.recorder.journal is journal
    assert list(tmp_path.glob("*.json")) == []


def test_a_long_gap_starts_a_new_session(tmp_path):
    c = _Controller(tmp_path)
    c.recorder.open_journal("drive", None, "note")
    c.recorder.set_segment_meta("drive", None, "note")
    old = c.recorder.journal
    _poll(c, "6101AA")
    c.drop(after_s=600)
    ok, said = _resume(c)
    assert ok
    assert said and said[0].startswith("gap of 10 min")
    assert c.recorder.journal is not old
    # The closed session holds the data before the gap, and the gap up to its end.
    [first] = _sessions(tmp_path)
    assert first["label"] == "drive"
    assert first["link_events"][0]["kind"] == "disconnect"
    assert "until_ms" in first["link_events"][0]
    # The new session keeps the label and notes, and starts after the gap.
    rows = [json.loads(x) for x in c.recorder.journal.path.read_text().splitlines()]
    assert [r["type"] for r in rows] == ["meta"]
    assert rows[0]["label"] == "drive" and rows[0]["notes"] == "note"
    assert not c.link_events.gap_open


def test_explicit_states_carry_over(tmp_path):
    c = _Controller(tmp_path)
    c.recorder.open_journal("charge", ["CHARGING"], None)
    c.recorder.set_segment_meta("charge", ["CHARGING"], None)
    c.recorder.state_explicit = True
    _poll(c, "6101AA")
    c.drop(after_s=600)
    _resume(c)
    rows = [json.loads(x) for x in c.recorder.journal.path.read_text().splitlines()]
    assert rows[0]["vehicle_states"] == ["CHARGING"]
    assert c.recorder.state_explicit


def test_auto_states_start_fresh(tmp_path):
    c = _Controller(tmp_path)
    c.recorder.open_journal("drive", None, None)
    c.next_state = "PARKED"
    _poll(c, "6101AA")
    c.drop(after_s=600)
    _resume(c)
    assert _sessions(tmp_path)[0]["vehicle_states"] == ["PARKED"]
    assert c.recorder.observed_states == {}
    assert not c.recorder.state_explicit


def test_no_split_without_a_recording(tmp_path):
    c = _Controller(tmp_path)
    _poll(c, "6101AA")
    c.drop(after_s=600)
    ok, said = _resume(c)
    assert ok and not said
    assert c.recorder.journal is None


def test_zero_threshold_never_splits(tmp_path, monkeypatch):
    monkeypatch.setattr(resume, "new_session_after", lambda: None)
    c = _Controller(tmp_path)
    c.recorder.open_journal("drive", None, None)
    journal = c.recorder.journal
    _poll(c, "6101AA")
    c.drop(after_s=6000)
    ok, said = _resume(c)
    assert ok and not said
    assert c.recorder.journal is journal


def test_a_failed_reconnect_does_not_split(tmp_path):
    c = _Controller(tmp_path, reconnects=False)
    c.recorder.open_journal("drive", None, None)
    journal = c.recorder.journal
    _poll(c, "6101AA")
    c.drop(after_s=600)
    ok, said = _resume(c)
    assert not ok and not said
    assert c.disconnected
    assert c.recorder.journal is journal
