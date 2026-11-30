"""The rows :func:`canair.captures.store.flatten_session` builds, and what they share.

A session's own values (its state union, revisions, link events) are built once and
shared by every row of the session, and the rows of one state span share one state list.
Nothing may change those values in place: ``tests/contracts/test_shared_row_values.py``
holds that line.
"""

from __future__ import annotations

import json
from pathlib import Path

from canair.captures import merge
from canair.captures.store import flatten_session, load_all_captures
from canair.cli.profile_context import active

ROW_KEYS = [
    "file",
    "date",
    "session_start",
    "session_label",
    "session_version",
    "vehicle_states",
    "session_states",
    "states_resolved",
    "session_notes",
    "session_variant",
    "session_revisions",
    "keep_mode",
    "transport",
    "quality",
    "session_link_events",
    "session_actuations",
    "ecu",
    "ecu_addr",
    "pid",
    "payload",
    "response",
    "scan_results",
    "notes",
    "time",
    "t_ms",
    "epoch_s",
    "label",
    "_path",
    "_session_idx",
    "_capture_idx",
]

UNION = ["READY", "DRIVING", "CHARGING"]

SESSION = {
    "date": "2026-01-01",
    "label": "drive charge drive",
    "version": "1.2.3",
    "vehicle_states": UNION,
    "revisions": {"BMS": "r2"},
    "notes": "a note",
    "keep_mode": "changes",
    "transport": "slcan-tcp",
    "quality": {"exchanges": 9},
    "state_spans": {
        "source": "backfill",
        "version": "1.17.0",
        "spans": [
            {"at": "10:00:00", "states": ["READY", "DRIVING"]},
            {"at": "11:00:00", "states": ["CHARGING"]},
        ],
    },
    "captures": [
        {"rx": "0x7EC", "pid": "2101", "payload": "610101", "time": "10:00:00"},
        {"rx": "0x7EC", "pid": "2102", "payload": "610202", "time": "10:30:00", "notes": "n"},
        {"rx": "0x7EC", "pid": "2101", "payload": "610103", "time": "11:30:00"},
        {"rx": "0x7EC", "pid": "2101", "payload": "610104"},
        {"rx": "0x7EC", "pid": "2101", "payload": "610105", "time": "09:00:00"},
        {"rx": "0x123", "pid": "2101", "payload": "610106", "time": "12:00:00"},
    ],
}


def _rows():
    return flatten_session(Path("2026-01-01.json"), 3, SESSION, profile=active())


class TestRowShape:
    def test_every_row_has_the_keys_in_order(self):
        for row in _rows():
            assert list(row) == ROW_KEYS

    def test_values_come_from_the_session_and_the_capture(self):
        rows = _rows()
        first, second = rows[0], rows[1]
        assert first["file"] == "2026-01-01.json"
        assert first["_path"] == "2026-01-01.json"
        assert (first["_session_idx"], first["_capture_idx"]) == (3, 0)
        assert (second["_session_idx"], second["_capture_idx"]) == (3, 1)
        assert first["session_states"] == UNION
        assert first["session_revisions"] == {"BMS": "r2"}
        assert first["session_variant"] == ""
        assert second["notes"] == "n"
        assert [r["ecu"] for r in rows] == ["BMS", "BMS", "BMS", "BMS", "BMS", "0x123"]

    def test_each_capture_has_the_states_of_its_span(self):
        by_payload = {r["payload"]: (r["vehicle_states"], r["states_resolved"]) for r in _rows()}
        assert by_payload["610101"] == (["READY", "DRIVING"], True)
        assert by_payload["610202"] == (["READY", "DRIVING"], True)
        assert by_payload["610103"] == (["CHARGING"], True)
        assert by_payload["610106"] == (["CHARGING"], True)
        # Untimed, and before the first span: the session union, flagged unresolved.
        assert by_payload["610104"] == (UNION, False)
        assert by_payload["610105"] == (UNION, False)


class TestSharedValues:
    def test_session_values_are_built_once(self):
        rows = _rows()
        for key in ("session_states", "session_revisions", "session_link_events", "quality"):
            assert len({id(r[key]) for r in rows}) == 1, key

    def test_rows_of_one_span_share_a_state_list(self):
        rows = {r["payload"]: r for r in _rows()}
        assert rows["610101"]["vehicle_states"] is rows["610202"]["vehicle_states"]
        assert rows["610101"]["vehicle_states"] is not rows["610103"]["vehicle_states"]

    def test_the_session_union_is_not_the_span_list(self):
        for row in _rows():
            assert row["vehicle_states"] is not row["session_states"]

    def test_two_sessions_share_nothing(self):
        assert _rows()[0]["session_states"] is not _rows()[0]["session_states"]


class TestDigest:
    def test_key_order_does_not_change_the_digest(self):
        reordered = dict(reversed(list(SESSION.items())))
        assert merge.session_key(SESSION) == merge.session_key(reordered)
        assert merge.session_digest(SESSION) == merge.session_digest(reordered)

    def test_different_content_gives_a_different_digest(self):
        assert merge.session_digest(SESSION) != merge.session_digest({**SESSION, "label": "other"})

    def test_the_digest_is_small(self):
        assert len(merge.session_digest(SESSION)) == 16

    def test_a_session_present_twice_loads_once(self, tmp_path):
        for name in ("2026-01-01.json", "2026-01-02.json"):
            (tmp_path / name).write_text(json.dumps({"sessions": [SESSION]}))
        assert len(load_all_captures(tmp_path, profile=active())) == len(SESSION["captures"])
