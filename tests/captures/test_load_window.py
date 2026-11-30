"""``window``: the loader leaves out capture files that cannot hold a row in a date scope.

The rows the caller then filters by the same dates must equal the rows of a load of the whole
store, whatever is skipped. A session can run past the date of its file, so a file is skipped
before the window only on what it holds, and after the window only on its name.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from canair.analysis.align import discover_signal_specs, load_signal_captures
from canair.captures import io as capture_io
from canair.captures.dates import filter_by_date_range, scope_window
from canair.captures.folding import fold_captures, last_offset_ms
from canair.captures.store import load_all_captures
from canair.cli.profile_context import active
from canair.render.clock import set_display_zone
from tests.support.golden import FIXTURE_PROFILES_DIR, run_cli

FIXTURE_PROFILE = str(FIXTURE_PROFILES_DIR / "single-frame")


@pytest.fixture(autouse=True)
def utc_display_zone():
    set_display_zone("utc")
    yield
    set_display_zone(None)


def _utc(day: str, hms: str, *rows) -> dict:
    """A UTC session that starts at ``day`` ``hms`` and holds ``rows`` of ``(t_ms, payload)``."""
    caps = [{"rx": "0x7EC", "pid": "2101", "payload": p, "t_ms": t} for t, p in rows]
    return {"date": day, "start": f"{day}T{hms}.000Z", "keep_mode": "all", "captures": caps}


def _legacy(day: str, *rows) -> dict:
    caps = [{"rx": "0x7EC", "pid": "2101", "payload": p, "time": t} for t, p in rows]
    return {"date": day, "keep_mode": "all", "captures": caps}


def _write(directory: Path, name: str, *sessions: dict) -> Path:
    directory.mkdir(exist_ok=True)
    path = directory / name
    path.write_text(json.dumps({"sessions": list(sessions)}))
    return path


def _seed(tmp_path: Path) -> Path:
    """Five days. The 3rd runs past midnight, and the 4th holds a legacy untimed session."""
    _write(
        tmp_path, "2026-03-01.json", _utc("2026-03-01", "10:00:00", (0, "61AA"), (5_000, "61AB"))
    )
    _write(tmp_path, "2026-03-02.json", _utc("2026-03-02", "09:00:00", (0, "61AC")))
    _write(
        tmp_path, "2026-03-03.json", _utc("2026-03-03", "23:59:00", (0, "61AD"), (120_000, "61AE"))
    )
    scan = {"rx": "0x7EC", "pid": "2101", "response": "NRC 0x31 (requestOutOfRange)"}
    _write(
        tmp_path,
        "2026-03-04.json",
        _utc("2026-03-04", "08:00:00", (0, "61AF")),
        {"date": "2026-03-04", "keep_mode": "all", "label": "scan", "captures": [scan]},
    )
    _write(tmp_path, "2026-03-05.json", _utc("2026-03-05", "07:00:00", (0, "61B0")))
    return tmp_path


WINDOWS = [
    (date(2026, 3, 1), date(2026, 3, 1)),
    (date(2026, 3, 2), date(2026, 3, 2)),
    (date(2026, 3, 3), date(2026, 3, 3)),
    (date(2026, 3, 4), date(2026, 3, 4)),
    (date(2026, 3, 4), None),
    (None, date(2026, 3, 2)),
    (date(2026, 3, 2), date(2026, 3, 4)),
    (date(2026, 1, 1), date(2026, 1, 2)),
    (date(2026, 6, 1), None),
    (datetime(2026, 3, 4, 0, 0, 30, tzinfo=UTC), None),
    (None, datetime(2026, 3, 3, 23, 59, 30, tzinfo=UTC)),
]


class TestLastOffset:
    def test_a_stored_row_is_its_own_reach(self):
        assert last_offset_ms([{"t_ms": 40}, {"t_ms": 10}]) == 40

    def test_gap_lists_are_added_up_as_expansion_does(self):
        rows = [{"rx": "0x7EC", "pid": "2101", "payload": "AA", "t_ms": i * 100} for i in range(5)]
        folded = fold_captures(rows)
        assert len(folded) < len(rows)
        assert last_offset_ms(folded) == 400

    def test_a_gap_that_steps_back_does_not_lower_the_reach(self):
        assert last_offset_ms([{"t_ms": 100, "repeat_inline_ms": [50, -30]}]) == 150

    def test_rows_without_an_offset_add_nothing(self):
        assert last_offset_ms([{"time": "10:00:00"}, {"response": "x"}, 3]) == 0

    @pytest.mark.parametrize(
        "row",
        [
            {"t_ms": 5, "repeat_ms": "x"},
            {"t_ms": 5, "repeat_ms": [1.5]},
            {"t_ms": 5, "repeat_ms": [1], "repeat_inline_ms": [1]},
            {"repeat_ms": [1]},
        ],
    )
    def test_a_gap_list_expansion_would_refuse_gives_no_reach(self, row):
        assert last_offset_ms([row]) is None


class TestFilesInWindow:
    def test_without_a_window_every_file_is_read(self, tmp_path):
        files = capture_io.iter_capture_files(_seed(tmp_path))
        assert capture_io.files_in_window(files, None) == set(files)

    def test_a_file_after_the_window_is_not_even_opened(self, tmp_path):
        _seed(tmp_path)
        late = tmp_path / "2026-09-09.json"
        late.write_text("not json at all")
        files = capture_io.iter_capture_files(tmp_path)
        kept = capture_io.files_in_window(files, scope_window(None, date(2026, 3, 2)))
        assert late not in kept
        assert {p.name for p in kept} == {"2026-03-01.json", "2026-03-02.json", "2026-03-03.json"}

    def test_a_session_that_runs_past_its_files_date_keeps_the_file(self, tmp_path):
        long_ = _utc("2026-03-03", "23:00:00", (0, "AA"), (7_200_000, "AB"))
        _write(tmp_path, "2026-03-03.json", long_)
        _write(tmp_path, "2026-03-02.json", _utc("2026-03-02", "23:00:00", (0, "AA")))
        files = capture_io.iter_capture_files(tmp_path)
        window = scope_window(date(2026, 3, 4), date(2026, 3, 4))
        kept = {p.name for p in capture_io.files_in_window(files, window)}
        assert kept == {"2026-03-03.json"}

    def test_the_overnight_row_is_found_in_the_next_day(self, tmp_path):
        _seed(tmp_path)
        day = date(2026, 3, 4)
        rows = load_all_captures(tmp_path, window=scope_window(day, day), profile=active())
        assert {r["payload"] for r in filter_by_date_range(rows, day, day)} == {
            "61AE",
            "61AF",
            None,
        }

    def test_a_legacy_file_is_kept_for_the_days_its_times_can_reach(self, tmp_path):
        _write(tmp_path, "2026-03-01.json", _legacy("2026-03-01", ("23:30:00", "AA")))
        files = capture_io.iter_capture_files(tmp_path)
        for day, expect in [(1, True), (2, True), (3, True), (4, False)]:
            window = scope_window(date(2026, 3, day), date(2026, 3, day))
            assert bool(capture_io.files_in_window(files, window)) is expect

    def test_a_file_that_cannot_be_read_is_kept_for_the_normal_error(self, tmp_path):
        _write(tmp_path, "2026-03-01.json")
        (tmp_path / "2026-03-02.json").write_text("{")
        files = capture_io.iter_capture_files(tmp_path)
        kept = capture_io.files_in_window(files, scope_window(date(2026, 3, 5), None))
        assert {p.name for p in kept} == {"2026-03-02.json"}

    def test_a_name_in_two_layers_is_read_in_both_or_neither(self, tmp_path):
        base, mine = tmp_path / "base", tmp_path / "mine"
        _write(
            base, "2026-03-01.json", _utc("2026-03-01", "10:00:00", (0, "AA"), (172_800_000, "AB"))
        )
        _write(mine, "2026-03-01.json", _utc("2026-03-01", "10:00:00", (0, "AA")))
        files = [*capture_io.iter_capture_files(base), *capture_io.iter_capture_files(mine)]
        window = scope_window(date(2026, 3, 3), None)
        assert capture_io.files_in_window(files, window) == set(files)


class TestLoadWithWindow:
    @pytest.mark.parametrize(("since", "until"), WINDOWS)
    def test_the_filtered_rows_equal_those_of_the_whole_store(self, tmp_path, since, until):
        _seed(tmp_path)
        whole = filter_by_date_range(load_all_captures(tmp_path, profile=active()), since, until)
        window = scope_window(since, until)
        got = load_all_captures(tmp_path, window=window, profile=active())
        assert filter_by_date_range(got, since, until) == whole

    def test_a_window_reads_fewer_files(self, tmp_path, monkeypatch):
        _seed(tmp_path)
        read: list[str] = []
        real = capture_io.load_sessions
        monkeypatch.setattr(
            capture_io, "load_sessions", lambda path, *a, **k: read.append(path.name) or real(path)
        )
        window = scope_window(date(2026, 3, 2), date(2026, 3, 2))
        load_all_captures(tmp_path, window=window, profile=active())
        assert read == ["2026-03-02.json", "2026-03-03.json"]

    def test_signal_loads_equal_loads_over_the_whole_store(self, tmp_path):
        _seed(tmp_path)
        since, until = date(2026, 3, 3), date(2026, 3, 4)
        everything = load_all_captures(tmp_path, profile=active())
        spec = [("BMS", "2101")]
        scope = {"since": since, "until": until, "profile": active()}
        want = load_signal_captures(spec, entries=everything, **scope)
        got = load_signal_captures(spec, captures_dir=tmp_path, **scope)
        assert [c["payload"] for c in got[spec[0]].captures] == ["61AD", "61AE", "61AF"]
        assert [c["payload"] for c in got[spec[0]].captures] == [
            c["payload"] for c in want[spec[0]].captures
        ]
        assert discover_signal_specs(captures_dir=tmp_path, **scope) == discover_signal_specs(
            entries=everything, **scope
        )


class TestScopeWindow:
    def test_no_bound_is_no_window(self):
        assert scope_window(None, None) is None

    def test_a_date_covers_its_whole_day_in_the_display_zone(self):
        lo, hi = scope_window(date(2026, 3, 2), date(2026, 3, 2))
        assert lo == datetime(2026, 3, 2, tzinfo=UTC).timestamp()
        assert hi == pytest.approx(datetime(2026, 3, 3, tzinfo=UTC).timestamp(), abs=1e-3)

    def test_an_open_end_stays_open(self):
        lo, hi = scope_window(date(2026, 3, 2), None)
        assert lo is not None
        assert hi is None
        lo, hi = scope_window(None, datetime(2026, 3, 2, tzinfo=UTC))
        assert lo is None
        assert hi == datetime(2026, 3, 2, tzinfo=UTC).timestamp()


class TestScopeOutsideTheStore:
    def test_a_window_with_no_file_still_says_the_range_is_empty(self, capsys):
        out = run_cli(
            FIXTURE_PROFILE, ["captures", "uds", "--summary", "--date", "2020-01-01"], capsys
        )
        assert "no captures in date range 2020-01-01 .. 2020-01-01" in out
        assert "no capture files found" not in out
