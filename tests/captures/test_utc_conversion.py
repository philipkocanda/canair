"""Converting legacy sessions to the UTC clock: the decision, the conversion and the store."""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from canair.captures import io as capture_io
from canair.captures.clock import parse_start, utc_clock
from canair.captures.utc_assess import Passes, assess_session
from canair.captures.utc_session import check_session, convert_session
from canair.captures.utc_store import ConversionStale, apply_conversion, plan_conversion
from tests.support.profiles import bundled_profile

ZONE = ZoneInfo("Europe/Amsterdam")
FALL_BACK = "2026-10-25"  # 02:00-03:00 repeats
SPRING_FORWARD = "2026-03-29"  # 02:00-03:00 never happens


def cap(time: str | None, pid: str = "2101", **extra) -> dict:
    row = {"rx": "0x7EC", "pid": pid, "payload": "6101AA"}
    if time is not None:
        row["time"] = time
    return {**row, **extra}


def legacy(day: str, times: list[str | None], **extra) -> dict:
    return {
        "date": day,
        "label": "t",
        **extra,
        "captures": [cap(t, pid=str(2101 + i)) for i, t in enumerate(times)],
    }


def instants(session: dict) -> list[int]:
    """The epoch milliseconds of each timed capture of a converted session."""
    start = parse_start(session["start"])
    return [start + c["t_ms"] for c in session["captures"] if "t_ms" in c]


def utc_ms(text: str) -> int:
    return parse_start(text if text.endswith("Z") else text + "Z")


def convert(session: dict) -> dict:
    found = assess_session(session, ZONE)
    assert found.kind == "convert", found.reason
    assert found.passes is not None
    new = convert_session(session, found.passes, ZONE)
    assert check_session(session, new, found.passes, ZONE) == []
    return new


class TestOneSession:
    def test_a_winter_day_reads_one_hour_ahead(self):
        new = convert(legacy("2026-01-15", ["10:00:00.250", "10:00:01.500"]))
        assert new["start"] == "2026-01-15T09:00:00.250Z"
        assert [c["t_ms"] for c in new["captures"]] == [0, 1250]
        assert all("time" not in c for c in new["captures"])

    def test_a_summer_day_reads_two_hours_ahead(self):
        assert convert(legacy("2026-07-10", ["10:00:00.000"]))["start"] == (
            "2026-07-10T08:00:00.000Z"
        )

    def test_a_session_after_local_midnight_takes_the_utc_date_of_its_start(self):
        new = convert(legacy("2026-07-10", ["00:30:00.000", "00:31:00.000"]))
        assert (new["date"], new["start"]) == ("2026-07-09", "2026-07-09T22:30:00.000Z")

    def test_key_order_is_kept_and_start_follows_date(self):
        new = convert(legacy("2026-01-15", ["10:00:00.000"], notes="n", transport="slcan-tcp"))
        assert list(new) == ["date", "start", "label", "notes", "transport", "captures"]
        assert list(new["captures"][0]) == ["rx", "pid", "payload", "t_ms"]

    def test_an_untimed_row_in_a_timed_session_stays_untimed(self):
        session = legacy("2026-01-15", ["10:00:00.000", None])
        new = convert(session)
        assert "t_ms" not in new["captures"][1] and "time" not in new["captures"][1]

    def test_a_whole_second_time_stays_a_whole_second(self):
        assert convert(legacy("2026-01-15", ["10:00:00", "10:00:03"]))["captures"][1]["t_ms"] == (
            3000
        )

    def test_spans_link_events_and_actuations_become_offsets_of_the_same_start(self):
        session = legacy(
            "2026-01-15",
            ["10:00:10.000", "10:00:20.000"],
            state_spans={
                "source": "live",
                "spans": [
                    {"at": "10:00:05.000", "states": ["A"]},
                    {"at": "10:00:15", "states": []},
                ],
            },
            link_events=[
                {"kind": "disconnect", "at": "10:00:12.000", "until": "10:00:14.500"},
                {"kind": "resync", "at": "10:00:16.000"},
            ],
            actuations=[
                {
                    "at": "10:00:11.000",
                    "rx": "0x7E2",
                    "kind": "iocontrol",
                    "id": "BC10",
                    "action": "on",
                }
            ],
        )
        new = convert(session)
        assert new["start"] == "2026-01-15T09:00:05.000Z"
        assert [s["at_ms"] for s in new["state_spans"]["spans"]] == [0, 10000]
        assert new["state_spans"]["source"] == "live"
        assert [(e["at_ms"], e.get("until_ms")) for e in new["link_events"]] == [
            (7000, 9500),
            (11000, None),
        ]
        assert new["actuations"][0]["at_ms"] == 6000
        assert not any(k in json.dumps(new) for k in ('"time"', '"at"', '"until"'))

    def test_the_converted_session_validates_as_a_utc_session(self):
        new = convert(legacy("2026-01-15", ["10:00:00.000"]))
        assert utc_clock(parse_start(new["start"])).day == date(2026, 1, 15)


class TestRepeatedHour:
    def times(self, *wall: str) -> dict:
        return legacy(FALL_BACK, list(wall))

    def test_the_backward_step_in_the_repeated_hour_is_the_clock_change(self):
        new = convert(
            self.times(
                "01:59:00.000",
                "02:30:00.000",
                "02:59:55.000",
                "02:00:03.000",
                "02:30:00.000",
                "03:05:00.000",
            )
        )
        assert [i - utc_ms("2026-10-24T23:59:00.000") for i in instants(new)] == [
            0,
            31 * 60_000,
            3_655_000,
            3_663_000,
            91 * 60_000,
            126 * 60_000,
        ]
        assert new["start"] == "2026-10-24T23:59:00.000Z"

    def test_jitter_steps_outside_the_change_are_not_the_clock_change(self):
        found = assess_session(self.times("00:44:22.000", "00:43:57.000", "05:00:00.000"), ZONE)
        assert (found.kind, found.passes) == ("convert", Passes())

    def test_a_session_grouped_by_pid_outside_the_repeated_hour_converts(self):
        # 12:21 back to 10:49 is a layout, not a clock change (session 2 of the real file).
        convert(self.times("10:49:00.000", "12:21:37.000", "10:49:32.000", "12:00:00.000"))

    def test_a_session_grouped_by_pid_that_overlaps_the_hour_stays_legacy(self):
        found = assess_session(
            self.times("00:10:00.000", "09:00:00.000", "02:10:00.000", "08:00:00.000"), ZONE
        )
        assert found.kind == "legacy" and "grouped by PID" in found.reason

    def test_a_session_in_one_pass_with_no_neighbour_stays_legacy(self):
        found = assess_session(self.times("02:10:00.000", "02:40:00.000"), ZONE)
        assert found.kind == "order"

    def test_a_straggler_after_the_change_is_caught_and_leaves_the_session_legacy(self):
        found = assess_session(
            self.times("02:59:00.000", "02:00:03.000", "02:59:58.000", "02:00:05.000"), ZONE
        )
        assert found.kind == "legacy"

    def test_a_span_in_the_repeated_hour_of_a_session_with_a_change_stays_legacy(self):
        session = self.times("02:59:55.000", "02:00:03.000")
        session["state_spans"] = {"spans": [{"at": "02:30:00.000", "states": ["A"]}]}
        found = assess_session(session, ZONE)
        assert found.kind == "legacy" and "state span" in found.reason

    def test_a_time_in_the_skipped_hour_stays_legacy(self):
        found = assess_session(legacy(SPRING_FORWARD, ["02:30:00.000"]), ZONE)
        assert found.kind == "legacy" and "skipped" in found.reason

    @pytest.mark.parametrize("bad", ["10:00:00.0005", "25:00:00", "soon"])
    def test_a_time_that_cannot_convert_exactly_stays_legacy(self, bad):
        assert assess_session(legacy("2026-01-15", ["10:00:00.000", bad]), ZONE).kind == "legacy"

    def test_the_change_day_in_another_zone_has_no_repeated_hour_in_amsterdam(self):
        assert assess_session(legacy("2026-11-01", ["01:30:00.000"]), ZONE).kind == "convert"


def write(directory: Path, name: str, *sessions: dict) -> Path:
    path = directory / f"{name}.json"
    capture_io.dump_capture_file(path, {"sessions": list(sessions)})
    return path


class TestStore:
    def test_a_session_moves_to_the_file_of_its_utc_date_with_the_untimed_one_after_it(
        self, tmp_path
    ):
        moving = legacy("2026-07-10", ["00:30:00.000", "00:40:00.000"])
        scan = {"date": "2026-07-10", "label": "scan", "captures": [cap(None)]}
        staying = legacy("2026-07-09", ["12:00:00.000"])
        write(tmp_path, "2026-07-09", staying)
        write(tmp_path, "2026-07-10", moving, scan)

        conv = plan_conversion(tmp_path, ZONE)

        assert conv.problems == []
        assert (conv.sessions_before, conv.sessions_after) == (3, 3)
        assert (conv.rows_before, conv.rows_after) == (4, 4)
        assert [(o.file, o.kind, o.moves_to) for o in conv.outcomes] == [
            ("2026-07-09.json", "converted", ""),
            ("2026-07-10.json", "converted", "2026-07-09"),
            ("2026-07-10.json", "followed", "2026-07-09"),
        ]
        assert conv.removed == [tmp_path / "2026-07-10.json"]
        apply_conversion(tmp_path, conv)
        assert not (tmp_path / "2026-07-10.json").exists()
        sessions = capture_io.load_capture_file(tmp_path / "2026-07-09.json")["sessions"]
        assert [(s["date"], "start" in s) for s in sessions] == [
            ("2026-07-09", True),
            ("2026-07-09", True),
            ("2026-07-09", False),
        ]
        assert sessions[0]["start"] < sessions[1]["start"]

    def test_a_leading_untimed_session_stays_where_it_is(self, tmp_path):
        scan = {"date": "2026-07-10", "label": "scan", "captures": [cap(None)]}
        write(tmp_path, "2026-07-10", scan, legacy("2026-07-10", ["00:30:00.000"]))
        conv = plan_conversion(tmp_path, ZONE)
        assert [o.moves_to for o in conv.outcomes] == ["", "2026-07-09"]
        apply_conversion(tmp_path, conv)
        assert [
            s["label"]
            for s in capture_io.load_capture_file(tmp_path / "2026-07-10.json")["sessions"]
        ] == ["scan"]

    def test_a_session_that_cannot_be_decided_stays_in_its_file_unchanged(self, tmp_path):
        stuck = legacy(FALL_BACK, ["02:10:00.000", "02:40:00.000"])
        write(tmp_path, FALL_BACK, stuck, legacy(FALL_BACK, ["10:00:00.000"]))
        conv = plan_conversion(tmp_path, ZONE)
        assert [o.kind for o in conv.outcomes] == ["legacy", "converted"]
        assert "order cannot decide" in conv.outcomes[0].reason
        apply_conversion(tmp_path, conv)
        kept = capture_io.load_capture_file(tmp_path / f"{FALL_BACK}.json")["sessions"]
        assert kept[0] == stuck and "start" in kept[1]

    def test_neighbours_decide_which_pass_a_session_in_the_hour_is_on(self, tmp_path):
        before = legacy(FALL_BACK, ["02:59:55.000", "02:00:03.000", "02:10:00.000"])
        inside = legacy(FALL_BACK, ["02:20:00.000", "02:40:00.000"])
        write(tmp_path, FALL_BACK, before, inside)
        conv = plan_conversion(tmp_path, ZONE)
        assert [o.kind for o in conv.outcomes] == ["converted", "converted"]
        apply_conversion(tmp_path, conv)
        first, second = capture_io.load_capture_file(tmp_path / f"{FALL_BACK}.json")["sessions"]
        # 02:20 on the second pass (CET) is 01:20 UTC, an hour after the first pass.
        assert instants(second)[0] == utc_ms("2026-10-25T01:20:00.000")
        assert instants(first)[-1] < instants(second)[0]

    def test_a_second_run_finds_nothing_to_convert_and_the_zone_is_never_stored(self, tmp_path):
        write(tmp_path, "2026-07-10", legacy("2026-07-10", ["10:00:00.000"]))
        apply_conversion(tmp_path, plan_conversion(tmp_path, ZONE))
        again = plan_conversion(tmp_path, ZONE)
        assert not again.writes and again.count("utc") == 1
        assert "Europe" not in (tmp_path / "2026-07-10.json").read_text()

    def test_a_file_changed_after_planning_is_refused(self, tmp_path):
        path = write(tmp_path, "2026-07-10", legacy("2026-07-10", ["10:00:00.000"]))
        conv = plan_conversion(tmp_path, ZONE)
        path.write_text(path.read_text() + "\n")
        with pytest.raises(ConversionStale):
            apply_conversion(tmp_path, conv)

    def test_a_plan_with_a_failed_check_is_never_written(self, tmp_path):
        write(tmp_path, "2026-07-10", legacy("2026-07-10", ["10:00:00.000"]))
        conv = plan_conversion(tmp_path, ZONE)
        conv.problems.append("forced")
        with pytest.raises(ValueError, match="failed its own checks"):
            apply_conversion(tmp_path, conv)

    def test_check_session_catches_a_wrong_offset(self):
        session = legacy("2026-01-15", ["10:00:00.000", "10:00:01.000"])
        new = convert(session)
        new["captures"][1]["t_ms"] += 1
        assert check_session(session, new, Passes(), ZONE)


class TestBundledCorpus:
    """The day with the repeated hour, copied to a throwaway directory."""

    @pytest.fixture
    def copy(self, tmp_path):
        source = bundled_profile().captures_dir
        for name in ("2026-10-24", "2026-10-25"):
            shutil.copy(source / f"{name}.json", tmp_path)
        return tmp_path

    def test_session_0_resolves_its_repeated_hour_and_session_2_is_not_a_clock_change(self, copy):
        before = capture_io.load_capture_file(copy / "2026-10-25.json")["sessions"]
        conv = plan_conversion(copy, ZONE)
        assert conv.problems == []
        by_index = {o.index: o for o in conv.outcomes if o.file == "2026-10-25.json"}
        assert by_index[0].moves_to == "2026-10-24" and by_index[0].kind == "converted"
        assert by_index[2].kind == "converted" and not by_index[2].moves_to
        assert conv.rows_before == conv.rows_after

        apply_conversion(copy, conv)
        night = capture_io.load_capture_file(copy / "2026-10-24.json")["sessions"][-1]
        assert (night["date"], night["start"]) == ("2026-10-24", "2026-10-24T22:00:09.017Z")
        assert len(night["captures"]) == len(before[0]["captures"])
        # The row after the clock change is on the second pass: 02:00:00.271 CET, six seconds
        # after 02:59:53.910 CEST.
        step = next(
            k
            for k, (a, b) in enumerate(
                zip(before[0]["captures"], before[0]["captures"][1:], strict=False)
            )
            if a["time"] == "02:59:53.910" and b["time"] == "02:00:00.271"
        )
        gap = night["captures"][step + 1]["t_ms"] - night["captures"][step]["t_ms"]
        assert gap == 6361
        offsets = [c["t_ms"] for c in night["captures"] if "t_ms" in c]
        assert min(offsets) == 0

    def test_the_converted_files_read_back_to_the_rows_that_were_planned(self, copy):
        conv = plan_conversion(copy, ZONE)
        apply_conversion(copy, conv)
        assert plan_conversion(copy, ZONE).count("converted") == 0
        for path in copy.glob("*.json"):
            assert json.loads(path.read_text())["sessions"]
