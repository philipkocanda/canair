"""``load_all_captures(pairs=...)``: rows for some PIDs only, with the same rows and locators.

A view of one PID loads that PID, not the whole store. The rows it gets must be the rows the
whole load gives for it, ``_capture_idx`` included, and the session ends a fill needs must
still cover every PID the session recorded.
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from canair.analysis.align import load_signal_captures
from canair.analysis.fill import load_with_session_ends, session_end_times
from canair.captures import io as capture_io
from canair.captures.folding import fold_captures
from canair.captures.store import load_all_captures, load_pid_captures
from canair.cli.profile_context import active


def _cap(rx, pid, time, payload):
    return {"rx": rx, "pid": pid, "payload": payload, "time": time}


def _session(date, captures, **extra):
    return {"date": date, "vehicle_states": ["READY"], "keep_mode": "changes", **extra} | {
        "captures": captures
    }


def _seed(tmp_path):
    """Two files. The first session folds its repeats and has rows out of time order."""
    first = [
        _cap("0x7EC", "2101", "10:00:05", "610101"),
        _cap("0x7EC", "2101", "10:00:06", "610101"),
        _cap("0x7EC", "2102", "10:00:07", "610201"),
        _cap("0x7EC", "2101", "10:00:01", "610102"),
        _cap("0x7EC", "2101", "10:00:02", "610102"),
        _cap("0x7EA", "2101", "10:00:03", "610103"),
        _cap("0x7EC", "2101", "10:00:09", "610104"),
        _cap("0x7EC", "2102", "10:20:00", "610202"),
    ]
    second = [
        _cap("0x7EC", "2101", "09:00:00", "610105"),
        _cap("0x7EC", "2102", "09:00:01", "610203"),
    ]
    docs = {
        "2026-01-01.json": [
            _session("2026-01-01", fold_captures(first)),
            _session("2026-01-01", second),
        ],
        "2026-01-02.json": [_session("2026-01-02", [_cap("0x7EC", "2101", "08:00:00", "610106")])],
    }
    for name, sessions in docs.items():
        (tmp_path / name).write_text(json.dumps({"sessions": sessions}))


def _key(row):
    return (str(row["ecu"]).upper(), str(row["pid"]).upper())


class TestPairs:
    def test_rows_equal_the_whole_loads_rows_for_those_pairs(self, tmp_path):
        _seed(tmp_path)
        whole = load_all_captures(tmp_path, profile=active())
        pairs = {("BMS", "2101")}
        got = load_all_captures(tmp_path, pairs=pairs, profile=active())
        assert got == [r for r in whole if _key(r) in pairs]
        assert len(got) == 7

    def test_a_capture_keeps_its_index_in_a_session_with_folds_out_of_order(self, tmp_path):
        _seed(tmp_path)
        whole = load_all_captures(tmp_path, profile=active())
        got = load_all_captures(tmp_path, pairs=[("BMS", "2102")], profile=active())
        assert [r["_capture_idx"] for r in got] == [
            r["_capture_idx"] for r in whole if _key(r) == ("BMS", "2102")
        ]
        assert [r["payload"] for r in got] == ["610201", "610202", "610203"]
        assert [r["_capture_idx"] for r in got][:2] == [2, 7]

    def test_names_and_pids_match_in_any_case(self, tmp_path):
        _seed(tmp_path)
        got = load_all_captures(tmp_path, pairs=[("bms", "2101")], profile=active())
        assert {r["ecu"] for r in got} == {"BMS"}

    def test_an_unknown_pair_loads_nothing(self, tmp_path):
        _seed(tmp_path)
        assert load_all_captures(tmp_path, pairs=[("BMS", "FFFF")], profile=active()) == []

    def test_no_pairs_is_the_whole_store(self, tmp_path):
        _seed(tmp_path)
        assert len(load_all_captures(tmp_path, profile=active())) == 11

    def test_a_pid_view_is_the_whole_loads_rows_for_that_pid(self, tmp_path, monkeypatch):
        _seed(tmp_path)
        monkeypatch.setattr(
            "canair.captures.store.capture_io.resolve_capture_layers",
            lambda *a, **k: [tmp_path],
        )
        rows = load_pid_captures("BMS", "2101", profile=active())
        assert [r["payload"] for r in rows] == [
            "610101",
            "610101",
            "610102",
            "610102",
            "610104",
            "610105",
            "610106",
        ]


class TestSessionEnds:
    def test_ends_cover_every_pid_the_session_recorded(self, tmp_path):
        _seed(tmp_path)
        whole = session_end_times(load_all_captures(tmp_path, profile=active()))
        rows, ends = load_with_session_ends(tmp_path, [("BMS", "2101")], profile=active())
        assert ends == whole
        assert ends[("2026-01-01.json", 0)] == datetime(2026, 1, 1, 10, 20, 0).timestamp()
        assert all(r["pid"] == "2101" for r in rows)

    def test_a_session_with_no_timed_capture_has_no_end(self, tmp_path):
        doc = {
            "sessions": [_session("2026-01-01", [{"rx": "0x7EC", "pid": "2101", "payload": "61"}])]
        }
        (tmp_path / "2026-01-01.json").write_text(json.dumps(doc))
        _rows, ends = load_with_session_ends(tmp_path, [("BMS", "2101")], profile=active())
        assert ends == {}


class TestLoadSignalCaptures:
    def test_the_default_load_matches_a_load_from_the_whole_store(self, tmp_path):
        _seed(tmp_path)
        specs = [("BMS", "2101"), ("BMS", "2102")]
        narrow = load_signal_captures(specs, captures_dir=tmp_path, profile=active())
        whole = load_signal_captures(
            specs, entries=load_all_captures(tmp_path, profile=active()), profile=active()
        )
        assert narrow.keys() == whole.keys()
        for key in narrow:
            assert narrow[key].captures == whole[key].captures
            assert narrow[key].session_ends == whole[key].session_ends
            assert narrow[key].n_no_time == whole[key].n_no_time

    @pytest.mark.parametrize("state", [None, "READY"])
    def test_a_filtered_scope_closes_no_run_early(self, tmp_path, state):
        _seed(tmp_path)
        narrow = load_signal_captures(
            [("BMS", "2101")], captures_dir=tmp_path, state=state, profile=active()
        )
        whole = load_signal_captures(
            [("BMS", "2101")],
            entries=load_all_captures(tmp_path, profile=active()),
            state=state,
            profile=active(),
        )
        assert narrow[("BMS", "2101")].session_ends == whole[("BMS", "2101")].session_ends

    def test_each_file_is_parsed_once(self, tmp_path, monkeypatch):
        _seed(tmp_path)
        parsed = []
        real = capture_io.load_sessions
        monkeypatch.setattr(
            capture_io, "load_sessions", lambda path, *a, **k: parsed.append(path) or real(path)
        )
        load_signal_captures(
            [("BMS", "2101"), ("BMS", "2102")], captures_dir=tmp_path, profile=active()
        )
        assert sorted(p.name for p in parsed) == ["2026-01-01.json", "2026-01-02.json"]
