"""``delete_captures``: one rewrite per file, and the session metadata that follows the cut."""

from __future__ import annotations

import json

import pytest

from canair.captures import io as capture_io
from canair.captures.session_edit import delete_capture, delete_captures
from canair.captures.store import load_all_captures
from canair.cli.commands.captures.delete import LIST_ROWS_UP_TO, cmd_delete
from canair.cli.profile_context import active

POLLS = 12


def _utc_file(tmp_path, *, second_session: bool = False):
    """A UTC session of twelve polls, one a minute, with spans and events across it."""
    session = {
        "date": "2026-11-29",
        "start": "2026-11-29T08:00:00.000Z",
        "label": "charge",
        "vehicle_states": ["CHARGING", "OFF"],
        "quality": {"exchanges": POLLS},
        "state_spans": {
            "source": "record",
            "spans": [
                {"at_ms": 0, "states": ["CHARGING"]},
                {"at_ms": 300_000, "states": ["OFF"]},
                {"at_ms": 540_000, "states": ["OFF", "PARKED"]},
            ],
        },
        "link_events": [
            {"at_ms": 60_000, "kind": "resync"},
            {"at_ms": 500_000, "kind": "resync"},
        ],
        "actuations": [{"at_ms": 580_000, "rx": "0x778", "kind": "iocontrol", "id": "BC44"}],
        "captures": [
            {"t_ms": 60_000 * i, "rx": "0x7EC", "pid": "2101", "payload": f"6101{i:02X}"}
            for i in range(POLLS)
        ],
    }
    sessions = [session]
    if second_session:
        sessions.append({**session, "start": "2026-11-29T12:00:00.000Z"})
    path = tmp_path / "2026-11-29.json"
    capture_io.dump_capture_file(path, {"sessions": sessions})
    return path


def _session(path, index=0):
    return json.loads(path.read_text())["sessions"][index]


class TestDeleteCaptures:
    def test_removes_every_locator_with_one_write(self, tmp_path, monkeypatch):
        path = _utc_file(tmp_path, second_session=True)
        writes = []
        real = capture_io.dump_capture_file

        def counting(target, data):
            writes.append(target)
            real(target, data)

        monkeypatch.setattr(capture_io, "dump_capture_file", counting)

        done = delete_captures(path, [(0, 1), (0, 3), (1, 0), (0, 2)])

        assert (done.deleted, done.removed_sessions) == (4, 0)
        assert len(writes) == 1
        payloads = [c["payload"] for c in _session(path)["captures"]]
        assert payloads[:3] == ["610100", "610104", "610105"]
        assert len(_session(path, 1)["captures"]) == POLLS - 1

    def test_a_bad_index_changes_nothing(self, tmp_path):
        path = _utc_file(tmp_path)
        before = path.read_text()
        with pytest.raises(IndexError):
            delete_captures(path, [(0, 1), (0, 99)])
        with pytest.raises(IndexError):
            delete_captures(path, [(5, 0)])
        assert path.read_text() == before

    def test_an_emptied_session_goes(self, tmp_path):
        path = _utc_file(tmp_path, second_session=True)
        done = delete_captures(path, [(0, i) for i in range(POLLS)])
        assert (done.deleted, done.removed_sessions) == (POLLS, 1)
        assert len(json.loads(path.read_text())["sessions"]) == 1

    def test_the_single_capture_wrapper_still_reports_an_emptied_session(self, tmp_path):
        path = _utc_file(tmp_path)
        assert delete_capture(path, 0, 0) is False
        assert delete_captures(path, [(0, i) for i in range(POLLS - 1)]).removed_sessions == 1


class TestTrimmingTheEnd:
    def test_spans_and_events_after_the_new_end_go(self, tmp_path):
        path = _utc_file(tmp_path)
        # Keep polls 0 to 5, the last at 300 000 ms.
        done = delete_captures(path, [(0, i) for i in range(6, POLLS)])

        session = _session(path)
        assert [s["at_ms"] for s in session["state_spans"]["spans"]] == [0, 300_000]
        assert [e["at_ms"] for e in session["link_events"]] == [60_000]
        assert done.pruned == 2

    def test_the_whole_recording_keeps_its_summary_and_actuations(self, tmp_path):
        path = _utc_file(tmp_path)
        delete_captures(path, [(0, i) for i in range(6, POLLS)])

        session = _session(path)
        assert session["vehicle_states"] == ["CHARGING", "OFF"]
        assert session["quality"] == {"exchanges": POLLS}
        assert len(session["actuations"]) == 1

    def test_an_emptied_event_list_removes_the_key(self, tmp_path):
        path = _utc_file(tmp_path)
        delete_captures(path, [(0, i) for i in range(1, POLLS)])
        assert "link_events" not in _session(path)

    def test_a_deletion_inside_the_session_prunes_nothing(self, tmp_path):
        path = _utc_file(tmp_path)
        done = delete_captures(path, [(0, 2), (0, 3)])
        assert done.pruned == 0
        session = _session(path)
        assert len(session["state_spans"]["spans"]) == 3
        assert len(session["link_events"]) == 2


class TestCmdDeleteReport:
    def test_a_large_selection_reports_one_line_per_session(self, tmp_path, capsys):
        _utc_file(tmp_path, second_session=True)
        entries = load_all_captures(tmp_path, profile=active())
        assert len(entries) > LIST_ROWS_UP_TO

        rc = cmd_delete(entries, "BMS", captures_dir=tmp_path, dry_run=True)
        out = capsys.readouterr().out

        assert rc == 0
        assert f"Would delete {2 * POLLS} capture(s)" in out
        assert out.count("2026-11-29.json #") == 2
        assert f"{POLLS} capture(s)  " in out
        assert "610100" not in out

    def test_deleting_a_tail_reports_what_went_with_it(self, tmp_path, capsys):
        _utc_file(tmp_path)
        entries = [
            e for e in load_all_captures(tmp_path, profile=active()) if e["_capture_idx"] >= 6
        ]
        capsys.readouterr()

        assert cmd_delete(entries, "BMS", captures_dir=tmp_path, assume_yes=True) == 0

        assert (
            f"Deleted {POLLS - 6} capture(s) and removed 2 state span(s) and link event(s)"
            in capsys.readouterr().out
        )
