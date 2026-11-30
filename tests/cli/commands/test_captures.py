"""Tests for capture session builders and metadata resolution."""

import json
import re
from typing import ClassVar

import pytest

from canair.captures.build import build_query_session, build_raw_session
from canair.captures.entries import group_sessions, is_hex_payload
from canair.captures.save import save_session
from canair.cli.commands.captures.diff import cmd_diff
from canair.cli.commands.captures.listing import (
    _hint_full_decode,
    _print_decoded_preview,
    _print_entry,
    cmd_latest,
    cmd_list,
)
from canair.cli.commands.captures.query import _gather_query
from canair.cli.commands.captures.sessions import _clean, _quality_tag, cmd_sessions, cmd_summary
from canair.cli.profile_context import active
from canair.core.prompt import PromptUnavailable
from canair.tui.apps.captures_step.join import _nearest_within, build_join_frames
from tests.support.clock import local_iso

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _strip_ansi(text: str) -> str:
    """Drop colour codes so an assertion can read the words, not the escapes."""
    return _ANSI_RE.sub("", text)


class TestIsHexPayload:
    def test_valid_hex(self):
        assert is_hex_payload("5001")
        assert is_hex_payload("62BC0140000000000002")

    def test_spaces_tolerated(self):
        assert is_hex_payload("50 01")

    def test_non_hex_rejected(self):
        # Legacy captures that stashed an outcome under `payload`.
        assert not is_hex_payload("NO DATA")
        assert not is_hex_payload("NO DATA x3")

    def test_empty_and_none_rejected(self):
        assert not is_hex_payload("")
        assert not is_hex_payload(None)

    def test_odd_length_rejected(self):
        assert not is_hex_payload("500")


class TestGatherQueryFiltersNonHex:
    def test_non_hex_payloads_excluded(self):
        entries = [
            {"ecu": "IGPM", "pid": "1001", "payload": "NO DATA", "date": "2026-04-16"},
            {"ecu": "IGPM", "pid": "1001", "payload": "5001", "date": "2026-04-16"},
        ]
        matched, _ = _gather_query(entries, "IGPM:1001", warn=False)
        assert [e["payload"] for e in matched] == ["5001"]


class TestBuildQuerySession:
    def test_groups_and_uppercases(self):
        # ecu_ref is the ECU CAN response address (RX = request TX + 8).
        results = [
            ("0x7EB", "2102", "6102aabb", None),  # MCU (0x7E3 + 8)
            ("0x7EA", "2101", "6101ccdd", 1_785_000_001.25),  # VCU (0x7E2 + 8)
        ]
        s = build_query_session(results, "lbl", ["ready", "parked"], "notes here")
        assert s["label"] == "lbl"
        assert s["vehicle_states"] == ["ready", "parked"]
        assert s["notes"] == "notes here"
        assert "date" in s and s["start"] == "2026-07-25T17:20:01.250Z"
        # A payload capture always gets a timestamp (Tranche 2.6): the session opens at the
        # earliest acquisition, and a row with none is stamped now.
        cap0 = s["captures"][0]
        assert cap0["rx"] == "0x7EB" and cap0["pid"] == "2102" and cap0["payload"] == "6102AABB"
        assert cap0["t_ms"] > 0  # stamped now, after the session's start
        assert s["captures"][1]["t_ms"] == 0
        assert s["captures"][1]["payload"] == "6101CCDD"

    def test_empty_state_notes_omitted(self):
        s = build_query_session([("0x7EC", "2101", "6101", "")], "l", [], "")  # BMS
        assert "vehicle_states" not in s
        assert "notes" not in s

    def test_keep_mode_unique_persisted(self):
        s = build_query_session([("0x7EC", "2101", "6101", "")], "l", [], "", keep_mode="unique")
        assert s["keep_mode"] == "unique"

    def test_keep_mode_changes_persisted(self):
        s = build_query_session([("0x7EC", "2101", "6101", "")], "l", [], "", keep_mode="changes")
        assert s["keep_mode"] == "changes"

    def test_keep_mode_all_not_persisted(self):
        # Only the dedup modes ("changes"/"unique") change interpretation; don't
        # clutter the session with keep-all/last.
        for mode in ("all", "last", None):
            s = build_query_session([("0x7EC", "2101", "6101", "")], "l", [], "", keep_mode=mode)
            assert "keep_mode" not in s

    def test_roundtrips_and_appends_via_save_session(self, tmp_path):
        results = [("0x7EB", "2102", "6102AABB", "")]  # MCU
        s = build_query_session(results, "Live ref", ["ready", "parked"], "18C")
        save_session(s, tmp_path, profile=active())
        files = list(tmp_path.glob("*.json"))
        assert len(files) == 1
        data = json.loads(files[0].read_text())
        assert data["sessions"][0]["label"] == "Live ref"
        assert data["sessions"][0]["captures"][0]["payload"] == "6102AABB"


class TestSavedBanner:
    """Every save reports its full destination path, not a bare filename."""

    def test_save_session_prints_full_path(self, tmp_path, capsys):
        s = build_query_session([("0x7EB", "2102", "6102AABB", "")], "l", [], "")
        written = save_session(s, tmp_path, profile=active())
        captured = capsys.readouterr()
        assert captured.out == ""  # a status line: stdout stays the command's result
        assert str(written) in captured.err
        assert str(tmp_path) in captured.err  # the directory, so the profile is unambiguous
        assert "1 capture(s)" in captured.err

    def test_banner_formats_count_and_path(self, tmp_path):
        from canair.captures.save import saved_banner

        line = saved_banner(tmp_path / "2026-08-04.json", 3)
        assert line.strip() == f"→ Saved 3 capture(s) to {tmp_path / '2026-08-04.json'}"

    def test_banner_warns_when_the_save_landed_in_an_install_snapshot(self, tmp_path):
        """A write into site-packages "succeeds" and the next reinstall erases it."""
        from canair.captures.save import saved_banner

        snap = (
            tmp_path
            / "uv"
            / "tools"
            / "canair"
            / "lib"
            / "python3.12"
            / "site-packages"
            / "profiles"
            / "hyundai-ioniq-ae-ev"
            / "captures"
        )
        snap.mkdir(parents=True)
        line = saved_banner(snap / "2026-08-04.json", 3)
        assert "Saved 3 capture(s)" in line
        assert "uv tool install snapshot" in line
        assert "A reinstall" in line


def _entry(**kw):
    """A minimal flat capture entry as load_all_captures would produce."""
    base = {
        "file": "2026-07-22.json",
        "date": "2026-07-22",
        "session_label": "",
        "vehicle_states": [],
        "session_notes": "",
        "ecu": "MCU",
        "ecu_addr": "0x7E3",
        "pid": "2102",
        "payload": "6102AA",
        "response": None,
        "scan_results": None,
        "notes": "",
        "time": "",
        "label": "",
        "_session_idx": 0,
        "_capture_idx": 0,
    }
    base.update(kw)
    return base


class TestClean:
    def test_strips_ansi_and_control(self):
        # A note that captured raw arrow-key escapes must not corrupt output.
        assert _clean("hit 100\x1b[D\x1b[Dkm/h") == "hit 100km/h"

    def test_collapses_whitespace_and_newlines(self):
        assert _clean("line one\n  line two\t x") == "line one line two x"

    def test_plain_passthrough(self):
        assert _clean("driving MT->KW") == "driving MT->KW"


class TestGroupSessions:
    def test_groups_by_file_and_session_idx(self):
        entries = [
            _entry(
                _session_idx=0, session_label="drive A", vehicle_states=["driving"], time="16:00:00"
            ),
            _entry(
                _session_idx=0,
                session_label="drive A",
                vehicle_states=["driving"],
                time="16:00:05",
                ecu="VCU",
            ),
            _entry(_session_idx=1, session_label="park", vehicle_states=["ready"], time="17:00:00"),
        ]
        sessions = group_sessions(entries, profile=active())
        assert len(sessions) == 2
        a = sessions[0]
        assert a["label"] == "drive A" and a["n"] == 2
        assert list(a["ecus"]) == ["MCU", "VCU"]
        assert a["offsets"] == [57_600_000.0, 57_605_000.0]

    def test_same_label_distinct_sessions_not_merged(self):
        # Two sessions sharing a label are still distinct by _session_idx.
        entries = [
            _entry(_session_idx=0, session_label="dup", time="10:00:00"),
            _entry(_session_idx=1, session_label="dup", time="11:00:00"),
        ]
        assert len(group_sessions(entries, profile=active())) == 2

    def test_chronological_order(self):
        entries = [
            _entry(_session_idx=0, date="2026-07-22", time="18:00:00"),
            _entry(_session_idx=1, date="2026-07-20", time="09:00:00"),
        ]
        sessions = group_sessions(entries, profile=active())
        assert [s["date"] for s in sessions] == ["2026-07-20", "2026-07-22"]

    def test_distinct_capture_notes_deduped(self):
        entries = [
            _entry(_session_idx=0, notes="note X"),
            _entry(_session_idx=0, notes="note X"),
            _entry(_session_idx=0, notes="note Y"),
        ]
        assert group_sessions(entries, profile=active())[0]["cap_notes"] == ["note X", "note Y"]


class TestCmdSessions:
    def test_text_output_shows_metadata(self, capsys):
        entries = [
            _entry(
                session_label="ESC drive",
                vehicle_states=["driving"],
                session_notes="highway then city",
                time="16:51:52.4",
            ),
        ]
        cmd_sessions(entries)
        out = capsys.readouterr().out
        assert "driving" in out
        assert "ESC drive" in out
        assert "highway then city" in out
        assert "1 captures" in out and "MCU" in out

    def test_json_output(self, capsys):
        entries = [
            _entry(
                session_label="lbl",
                vehicle_states=["driving"],
                session_notes="n",
                time="16:00:00",
                ecu="MCU",
            ),
            _entry(session_label="lbl", vehicle_states=["driving"], time="16:00:09", ecu="VCU"),
        ]
        cmd_sessions(entries, as_json=True)
        import json

        data = json.loads(capsys.readouterr().out)
        assert len(data) == 1
        s = data[0]
        assert s["captures"] == 2
        assert s["ecus"] == ["MCU", "VCU"]
        assert s["first_timestamp"] == local_iso("2026-07-22 16:00:00")
        assert s["last_timestamp"] == local_iso("2026-07-22 16:00:09")
        assert s["vehicle_states"] == ["driving"] and s["notes"] == "n"

    def test_json_empty(self, capsys):
        cmd_sessions([], as_json=True)
        import json

        assert json.loads(capsys.readouterr().out) == []

    def test_keep_mode_shown_in_text(self, capsys):
        entries = [_entry(session_label="unlock events", keep_mode="unique", time="09:36:00")]
        cmd_sessions(entries)
        out = capsys.readouterr().out
        assert "keep:unique" in out

    def test_keep_mode_absent_when_not_unique(self, capsys):
        entries = [_entry(session_label="drive", time="16:00:00")]
        cmd_sessions(entries)
        assert "keep:" not in capsys.readouterr().out

    def test_keep_mode_in_json(self, capsys):
        entries = [_entry(session_label="lbl", keep_mode="unique", time="16:00:00")]
        cmd_sessions(entries, as_json=True)
        import json

        assert json.loads(capsys.readouterr().out)[0]["keep_mode"] == "unique"

    def test_capture_notes_listed_and_truncated(self, capsys):
        # Distinct capture-level notes are listed, capped at max_notes with a
        # "+N more" tail so the cap is never silent.
        entries = [
            _entry(session_label="rich", time=f"10:00:0{i}", notes=f"note {i}") for i in range(5)
        ]
        cmd_sessions(entries, max_notes=2)
        out = capsys.readouterr().out
        assert "note 0" in out and "note 1" in out
        assert "note 2" not in out
        assert "+3 more capture-notes" in out

    def test_long_capture_note_is_shortened(self, capsys, monkeypatch):
        monkeypatch.setattr("canair.cli.commands.captures.sessions.terminal_columns", lambda: 100)
        entries = [_entry(session_label="long", time="10:00:00", notes="x" * 200)]
        cmd_sessions(entries)
        out = capsys.readouterr().out
        assert "x" * 87 + "…" in out
        assert "x" * 89 not in out

    @staticmethod
    def _three_sessions():
        return [_entry(session_label=f"s{i}", _session_idx=i, time=f"10:00:0{i}") for i in range(3)]

    def test_limit_keeps_the_latest_sessions_and_says_so(self, capsys):
        cmd_sessions(self._three_sessions(), limit=2)
        out = capsys.readouterr().out
        assert "latest 2 of 3" in out
        assert "s0" not in out and "s1" in out and "s2" in out
        assert "1 more sessions not shown" in out

    def test_limit_zero_shows_every_session(self, capsys):
        cmd_sessions(self._three_sessions(), limit=0)
        out = capsys.readouterr().out
        assert "3 total" in out and "not shown" not in out

    def test_limit_in_json_keeps_the_list_and_warns_on_stderr(self, capsys):
        import json

        cmd_sessions(self._three_sessions(), as_json=True, limit=2)
        captured = capsys.readouterr()
        assert [s["label"] for s in json.loads(captured.out)] == ["s1", "s2"]
        assert "latest 2 of 3 sessions" in captured.err

    def test_limit_above_the_count_is_silent(self, capsys):
        cmd_sessions(self._three_sessions(), as_json=True, limit=5)
        assert capsys.readouterr().err == ""


class TestQualityTag:
    """The transport-health footprint shown per session in the TOC."""

    def test_clean_session_is_silent(self):
        # Only a session that recorded trouble gets a line; the TOC stays terse.
        assert _quality_tag({"exchanges": 42}) == ""
        assert _quality_tag({}) == ""
        assert _quality_tag(None) == ""

    def test_drops_and_stale_are_summed(self):
        tag = _strip_ansi(_quality_tag({"drop": 2, "stale": 3, "exchanges": 100}))
        assert "drops 5" in tag
        assert "100 exchanges" in tag
        assert "errors" not in tag

    def test_other_categories_reported_as_errors(self):
        # no_data/bus/decode/other are non-answers, not ISO-TP integrity failures.
        tag = _strip_ansi(_quality_tag({"no_data": 1, "bus": 2, "decode": 3, "other": 4}))
        assert "errors 10" in tag
        assert "drops" not in tag

    def test_exchange_total_omitted_when_absent(self):
        assert "exchanges" not in _strip_ansi(_quality_tag({"drop": 1}))

    def test_shown_in_sessions_text(self, capsys):
        entries = [_entry(session_label="flaky", time="10:00:00", quality={"drop": 1})]
        cmd_sessions(entries)
        assert "drops 1" in _strip_ansi(capsys.readouterr().out)


class TestCmdSummaryJson:
    def test_json_shape(self, capsys):
        import json

        entries = [
            _entry(ecu="BMS", payload="6101AA"),
            _entry(ecu="BMS", payload="", scan_results={"responding": []}),
            _entry(ecu="VCU", payload="", response="NO DATA"),
        ]
        cmd_summary(entries, as_json=True)
        data = json.loads(capsys.readouterr().out)
        assert data["entries"] == 3
        assert data["payloads"] == 1 and data["scans"] == 1 and data["responses"] == 1
        assert data["by_ecu"] == {"BMS": 2, "VCU": 1}
        assert data["by_date"] == {"2026-07-22": 3}


class TestSummarySessionCount:
    """--summary and --sessions must never disagree on how many sessions are in scope.

    --summary used to count distinct ``(file, session_label)`` pairs, so every
    session sharing a label collapsed into one: a monitor run that writes many
    sessions under a single label reported a handful instead of all of them (the
    bundled profile read 204 instead of 223). Both views now count through
    ``group_sessions``, whose key is the true session identity.
    """

    @staticmethod
    def _summary_sessions(entries, capsys) -> int:
        cmd_summary(entries, as_json=True)
        return json.loads(capsys.readouterr().out)["sessions"]

    def test_same_label_sessions_are_counted_separately(self, capsys):
        entries = [
            _entry(_session_idx=0, session_label="monitor", time="10:00:00"),
            _entry(_session_idx=1, session_label="monitor", time="10:01:00"),
            _entry(_session_idx=2, session_label="monitor", time="10:02:00"),
        ]
        assert self._summary_sessions(entries, capsys) == 3

    def test_unlabelled_sessions_are_counted_separately(self, capsys):
        entries = [
            _entry(_session_idx=0, session_label="", time="10:00:00"),
            _entry(_session_idx=1, session_label="", time="10:01:00"),
        ]
        assert self._summary_sessions(entries, capsys) == 2

    def test_one_session_spanning_several_captures_counts_once(self, capsys):
        entries = [
            _entry(_session_idx=0, session_label="drive", time="10:00:00", ecu="BMS"),
            _entry(_session_idx=0, session_label="drive", time="10:00:05", ecu="VCU"),
        ]
        assert self._summary_sessions(entries, capsys) == 1

    def test_same_session_idx_in_different_files_counts_twice(self, capsys):
        entries = [
            _entry(file="a.json", _session_idx=0, session_label="drive", time="10:00:00"),
            _entry(file="b.json", _session_idx=0, session_label="drive", time="10:00:00"),
        ]
        assert self._summary_sessions(entries, capsys) == 2

    def test_the_two_views_agree(self, capsys):
        # The invariant, asserted directly against the --sessions grouping.
        entries = [
            _entry(file="a.json", _session_idx=0, session_label="dup", time="10:00:00"),
            _entry(file="a.json", _session_idx=1, session_label="dup", time="11:00:00"),
            _entry(file="a.json", _session_idx=1, session_label="dup", time="11:00:02"),
            _entry(file="b.json", _session_idx=0, session_label="", time="12:00:00"),
        ]
        assert self._summary_sessions(entries, capsys) == len(
            group_sessions(entries, profile=active())
        )

    def test_text_view_reports_the_same_count(self, capsys):
        entries = [
            _entry(_session_idx=0, session_label="monitor", time="10:00:00"),
            _entry(_session_idx=1, session_label="monitor", time="10:01:00"),
        ]
        cmd_summary(entries)
        assert "Sessions: 2" in _strip_ansi(capsys.readouterr().out)


class TestCmdListJson:
    def test_json_lists_matched_and_unmatched(self, capsys):
        import json

        entries = [
            _entry(ecu="BMS", pid="21F2", payload="61F2AABB", vehicle_states=["ready"]),
            _entry(ecu="VCU", pid="2101", payload="6101CC"),
        ]
        cmd_list(entries, "BMS:21F2 IGPM:BC03", as_json=True)
        data = json.loads(capsys.readouterr().out)
        assert data["matched"] == 1
        assert data["captures"][0]["ecu"] == "BMS"
        assert data["captures"][0]["payload"] == "61F2AABB"
        assert data["captures"][0]["vehicle_states"] == ["ready"]
        # IGPM:BC03 matched nothing → reported under unmatched.
        assert any("BC03" in u for u in data["unmatched"])


class TestCmdLatestJson:
    def test_json_latest_per_pid(self, capsys):
        import json

        entries = [
            _entry(ecu="BMS", pid="2101", payload="6101AA", date="2026-07-20"),
            _entry(ecu="BMS", pid="2101", payload="6101BB", date="2026-07-22"),
        ]
        cmd_latest(entries, as_json=True)
        data = json.loads(capsys.readouterr().out)
        assert len(data) == 1  # one ECU+PID, latest kept
        assert data[0]["payload"] == "6101BB"

    def test_json_empty(self, capsys):
        import json

        cmd_latest([], as_json=True)
        assert json.loads(capsys.readouterr().out) == []


class TestPrintEntryBranches:
    """The per-entry render branches the golden fixture cannot reach.

    ``tests/integration/test_captures_golden.py`` pins the *layout* of each view, but its
    synthetic profile only holds timed hex payloads — every capture record there is
    ``{rx, pid, payload, time}``. So the branches for a text response, scan
    results, capture labels/notes and the 80-char truncations have no golden to
    catch them, and are asserted here instead.
    """

    def test_capture_label_is_shown(self, capsys):
        _print_entry(_entry(label="post-charge read"))
        assert "[post-charge read]" in _strip_ansi(capsys.readouterr().out)

    def test_no_label_renders_no_brackets(self, capsys):
        _print_entry(_entry(label=""))
        assert "[" not in _strip_ansi(capsys.readouterr().out)

    def test_state_is_shown(self, capsys):
        _print_entry(_entry(vehicle_states=["CHARGING", "PLUGGED"]))
        assert "(CHARGING, PLUGGED)" in _strip_ansi(capsys.readouterr().out)

    def test_ecu_column_only_when_asked(self, capsys):
        _print_entry(_entry(ecu="BMS"), show_ecu=True)
        assert "BMS" in _strip_ansi(capsys.readouterr().out)
        _print_entry(_entry(ecu="BMS"), show_ecu=False)
        assert "BMS" not in _strip_ansi(capsys.readouterr().out)

    def test_pid_is_on_the_header_line(self, capsys):
        _print_entry(_entry(pid="2101"))
        out = _strip_ansi(capsys.readouterr().out)
        assert out.splitlines()[0].lstrip().startswith("2101")
        assert "PID:" not in out

    def test_long_payload_is_truncated(self, capsys, monkeypatch):
        monkeypatch.setattr("canair.cli.commands.captures.listing.terminal_columns", lambda: 100)
        payload = "AB" * 60  # 120 hex chars
        _print_entry(_entry(payload=payload))
        out = _strip_ansi(capsys.readouterr().out)
        assert f"Payload: {payload[:86]}…" in out
        assert payload not in out

    def test_short_payload_is_intact(self, capsys):
        _print_entry(_entry(payload="6102AA"))
        out = _strip_ansi(capsys.readouterr().out)
        assert "Payload: 6102AA" in out
        assert "..." not in out

    def test_text_response_instead_of_payload(self, capsys):
        # A stored outcome ("NO DATA") is a response, not a payload.
        _print_entry(_entry(payload="", response="NO DATA"))
        out = _strip_ansi(capsys.readouterr().out)
        assert "Response: NO DATA" in out
        assert "Payload:" not in out

    def test_scan_results_report_responder_count(self, capsys):
        _print_entry(
            _entry(payload="", scan_results={"responding": [{"rx": "0x7EC"}, {"rx": "0x7EA"}]})
        )
        assert "Scan: 2 responding" in _strip_ansi(capsys.readouterr().out)

    def test_scan_results_append_the_rejected_summary(self, capsys):
        _print_entry(
            _entry(payload="", scan_results={"responding": [], "rejected": "12 rejected (NRC 31)"})
        )
        assert "Scan: 0 responding, 12 rejected (NRC 31)" in _strip_ansi(capsys.readouterr().out)

    def test_payload_wins_over_response_and_scan(self, capsys):
        # The branch order matters: a payload-bearing capture renders as a payload
        # even if the record also carries the other fields.
        _print_entry(_entry(payload="6102AA", response="NO DATA", scan_results={"responding": []}))
        out = _strip_ansi(capsys.readouterr().out)
        assert "Payload: 6102AA" in out
        assert "Response:" not in out and "Scan:" not in out

    def test_capture_note_is_shown(self, capsys):
        _print_entry(_entry(notes="fan audibly stepped up here"))
        assert "Notes: fan audibly stepped up here" in _strip_ansi(capsys.readouterr().out)

    def test_long_note_is_truncated(self, capsys, monkeypatch):
        monkeypatch.setattr("canair.cli.commands.captures.listing.terminal_columns", lambda: 100)
        _print_entry(_entry(notes="x" * 200))
        out = _strip_ansi(capsys.readouterr().out)
        assert "Notes: " + "x" * 88 + "…" in out
        assert "x" * 90 not in out

    def test_untimed_capture_renders_the_date_alone(self, capsys):
        _print_entry(_entry(date="2026-07-22", time=""))
        out = _strip_ansi(capsys.readouterr().out)
        assert "2026-07-22" in out
        # No trailing separator left behind by the empty time.
        assert "2026-07-22 " not in out.split("\n")[0]


class TestCmdLatestText:
    """``cmd_latest``'s human output — the golden covers only the decoding path."""

    def test_no_payload_captures_is_reported(self, capsys):
        # Scan/response-only entries are not payloads, so there is nothing to show.
        cmd_latest([_entry(payload="", response="NO DATA")])
        assert "No payload captures found." in _strip_ansi(capsys.readouterr().out)

    def test_empty_entries_is_reported(self, capsys):
        cmd_latest([])
        assert "No payload captures found." in _strip_ansi(capsys.readouterr().out)

    def test_long_payload_is_truncated(self, capsys, monkeypatch):
        monkeypatch.setattr("canair.cli.commands.captures.listing.terminal_columns", lambda: 100)
        payload = "CD" * 60
        cmd_latest([_entry(payload=payload)])
        out = _strip_ansi(capsys.readouterr().out)
        assert payload[:97] + "…" in out
        assert payload not in out

    def test_one_row_per_ecu_pid_sorted(self, capsys):
        entries = [
            _entry(ecu="VCU", pid="2101", payload="6101AA"),
            _entry(ecu="BMS", pid="2102", payload="6102BB"),
            _entry(ecu="BMS", pid="2101", payload="6101CC"),
        ]
        cmd_latest(entries)
        out = _strip_ansi(capsys.readouterr().out)
        assert "3 PIDs" in out
        rows = [ln for ln in out.splitlines() if "21" in ln and ("BMS" in ln or "VCU" in ln)]
        assert [r.split()[0] for r in rows] == ["BMS", "BMS", "VCU"]

    def test_state_is_shown_per_row(self, capsys):
        cmd_latest([_entry(payload="6102AA", vehicle_states=["READY"])])
        assert "(READY)" in _strip_ansi(capsys.readouterr().out)


class TestCmdListLimit:
    def _many(self, n):
        # n captures for one PID, chronologically increasing timestamps.
        return [
            _entry(ecu="BMS", pid="2101", payload=f"6101{i:02X}", time=f"12:00:{i:02d}")
            for i in range(n)
        ]

    def test_json_truncates_to_latest_n(self, capsys):
        import json

        cmd_list(self._many(10), "BMS:2101", as_json=True, limit=3)
        data = json.loads(capsys.readouterr().out)
        assert data["matched"] == 10
        assert data["shown"] == 3
        assert data["truncated"] is True
        assert data["limit"] == 3
        # Keeps the most recent 3 (tail of the chronological list).
        assert [c["payload"] for c in data["captures"]] == ["610107", "610108", "610109"]

    def test_json_no_cap_when_limit_zero(self, capsys):
        import json

        cmd_list(self._many(10), "BMS:2101", as_json=True, limit=0)
        data = json.loads(capsys.readouterr().out)
        assert data["matched"] == 10
        assert data["shown"] == 10
        assert data["truncated"] is False

    def test_json_not_truncated_when_under_limit(self, capsys):
        import json

        cmd_list(self._many(3), "BMS:2101", as_json=True, limit=50)
        data = json.loads(capsys.readouterr().out)
        assert data["shown"] == 3 and data["truncated"] is False

    def test_text_footer_reports_hidden_history(self, capsys):
        cmd_list(self._many(10), "BMS:2101", as_json=False, limit=3)
        out = capsys.readouterr().out
        # Loud, always-printed truncation notice (not TTY-gated).
        assert "7 more not shown" in out
        assert "--limit 0" in out
        assert "latest 3 of 10" in out


class TestCmdDiffJson:
    def test_json_groups_unique_payloads(self, capsys):
        import json

        entries = [
            _entry(ecu="BMS", pid="21F2", payload="61F2AA"),
            _entry(ecu="BMS", pid="21F2", payload="61F2AA"),  # dup
            _entry(ecu="BMS", pid="21F2", payload="61F2BB"),
        ]
        cmd_diff(entries, "BMS:21F2", as_json=True)
        data = json.loads(capsys.readouterr().out)
        assert len(data) == 1
        g = data[0]
        assert g["ecu"] == "BMS" and g["pid"] == "21F2"
        assert g["total"] == 3 and g["unique"] == 2
        assert g["payloads"] == ["61F2AA", "61F2BB"]  # unique only by default

    def test_json_show_all_lists_every_payload(self, capsys):
        import json

        entries = [
            _entry(ecu="BMS", pid="21F2", payload="61F2AA"),
            _entry(ecu="BMS", pid="21F2", payload="61F2AA"),
        ]
        cmd_diff(entries, "BMS:21F2", show_all=True, as_json=True)
        data = json.loads(capsys.readouterr().out)
        assert data[0]["payloads"] == ["61F2AA", "61F2AA"]

    def test_json_empty(self, capsys):
        import json

        cmd_diff([], "BMS:21F2", as_json=True)
        assert json.loads(capsys.readouterr().out) == []


class TestTimeEnforcement:
    """Tranche 2.6 — payload captures always timestamped; validator gate.

    The invariant is enforced at every *write* path; the 275 legacy untimed rows in
    the bundled profile stay readable and are only flagged by `validate --strict`.
    An untimed payload capture is silently dropped by every time-aligned analysis,
    and by the long-horizon counter sweep the calendar span is the evidence for.
    """

    def test_payload_capture_backfills_time(self):
        s = build_query_session([("0x7EC", "2101", "6101AA", "")], "l", [], "")
        assert s["captures"][0].get("t_ms") is not None  # never untimed

    def test_raw_session_payload_is_timestamped(self):
        s = build_raw_session("0x7EC", 0x7E4, "2101", {"ok": True, "hex": "6101AA"}, "l", [], "")
        assert s["captures"][0].get("t_ms") == 0, "canair raw --save must stamp a time"
        assert s["start"]

    def test_raw_session_non_answer_stays_untimed(self):
        # An NRC/error is not a time-series sample, so it is deliberately untimed
        # (and the validator exempts it).
        s = build_raw_session(
            "0x7EC",
            0x7E4,
            "2101",
            {"ok": False, "nrc": 0x31, "nrc_desc": "requestOutOfRange"},
            "l",
            [],
            "",
        )
        cap = s["captures"][0]
        assert "payload" not in cap
        assert "time" not in cap

    def test_journal_append_stamps_time(self, tmp_path):
        from canair.captures.journal import CaptureJournal

        j = CaptureJournal.open(tmp_path, label="L", profile=active())
        j.append("0x7EC", "2101", "6101AA")  # no explicit time
        j.flush()
        # read back the journal line
        import json

        lines = [
            json.loads(ln) for f in tmp_path.rglob("*.jsonl") for ln in f.read_text().splitlines()
        ]
        cap = next(r for r in lines if r.get("type") == "capture")
        assert cap.get("t_ms") is not None

    def test_validator_warns_missing_time_on_payload(self, tmp_path):
        from canair.validation.captures import _capture_missing_time_warnings

        doc = {
            "sessions": [
                {
                    "date": "2026-07-22",
                    "captures": [
                        {"rx": "0x7EC", "pid": "2101", "payload": "6101AA"},  # no time
                        {"rx": "0x7EC", "pid": "2101", "payload": "6101BB", "time": "09:00:00"},
                        {"rx": "0x7EC", "pid": "scan 22 0100", "scan_results": {}},  # exempt
                    ],
                }
            ]
        }
        p = tmp_path / "2026-07-22.json"
        p.write_text(json.dumps(doc))
        warns = _capture_missing_time_warnings(p)
        assert len(warns) == 1
        assert "captures[0]" in str(warns[0])


class TestNearestWithin:
    """The join's nearest-within-tolerance rule must match canair.analysis.align's."""

    def test_picks_nearest_and_respects_tolerance(self):
        ts = [0.0, 10.0, 20.0]
        assert _nearest_within(ts, 9.0, 2.0) == 1
        assert _nearest_within(ts, 12.0, 2.0) == 1
        assert _nearest_within(ts, 5.0, 2.0) is None  # 5s from both, tol 2
        assert _nearest_within([], 1.0, 5.0) is None

    def test_exact_tie_prefers_the_earlier_sample(self):
        # 5.0 is equidistant from 0 and 10; align's rule keeps the earlier one.
        assert _nearest_within([0.0, 10.0], 5.0, 10.0) == 0

    def test_parity_with_align_join_prepared(self):
        """Same inputs, same pairing decisions as canair.analysis.align."""
        from datetime import datetime, timedelta

        from canair.analysis.align import TimePoint, join_prepared, prepare_series

        t0 = datetime(2026, 7, 22, 12, 0, 0)
        ref_offsets = [0.0, 3.0, 9.0, 30.0]
        cand_offsets = [0.4, 4.0, 20.0]
        tol = 2.5

        ref = prepare_series([TimePoint.at(t0 + timedelta(seconds=o), o) for o in ref_offsets])
        cand = prepare_series([TimePoint.at(t0 + timedelta(seconds=o), o) for o in cand_offsets])
        _rv, cand_vals, n_dropped = join_prepared(ref, cand, tol_s=tol)

        cand_ts = [t0.timestamp() + o for o in cand_offsets]
        mine = [_nearest_within(cand_ts, t0.timestamp() + o, tol) for o in ref_offsets]

        # align drops unmatched rows; ours yields None in the same places.
        assert n_dropped == sum(1 for m in mine if m is None)
        assert [cand_offsets[m] for m in mine if m is not None] == cand_vals


class TestBuildJoinFrames:
    def test_single_key_yields_one_frame_per_capture(self):
        caps = [
            _entry(ecu="VCU", pid="2101", payload="6101AA", time="12:00:00"),
            _entry(ecu="VCU", pid="2101", payload="6101BB", time="12:00:05"),
        ]
        frames, n_no_time = build_join_frames(caps, [("VCU", "2101")], tol_s=2.5)
        assert n_no_time == 0
        assert [f.indices for f in frames] == [(0,), (1,)]

    def test_two_keys_within_tolerance_collapse_to_one_frame(self):
        caps = [
            _entry(ecu="VCU", pid="2101", payload="6101AA", time="12:00:00"),
            _entry(ecu="BMS", pid="2101", payload="6101BB", time="12:00:01"),
            _entry(ecu="VCU", pid="2101", payload="6101CC", time="12:00:10"),
        ]
        keys = [("VCU", "2101"), ("BMS", "2101")]
        frames, _ = build_join_frames(caps, keys, tol_s=2.5)
        # VCU@00 + BMS@01 join (both anchors give the same pair -> one frame);
        # VCU@10 has no BMS in range.
        assert [f.indices for f in frames] == [(0, 1), (2, None)]

    def test_three_keys_stack_in_key_order(self):
        caps = [
            _entry(ecu="HVAC", pid="220100", payload="6201AA", time="12:00:00"),
            _entry(ecu="HVAC", pid="2201A0", payload="6201BB", time="12:00:01"),
            _entry(ecu="HVAC", pid="2201A2", payload="6201CC", time="12:00:02"),
        ]
        keys = [("HVAC", "220100"), ("HVAC", "2201A0"), ("HVAC", "2201A2")]
        frames, _ = build_join_frames(caps, keys, tol_s=5.0)
        assert [f.indices for f in frames] == [(0, 1, 2)]
        # Reordering the keys reorders the slots, not the pairing.
        frames, _ = build_join_frames(caps, list(reversed(keys)), tol_s=5.0)
        assert [f.indices for f in frames] == [(2, 1, 0)]

    def test_tight_tolerance_hides_nothing(self):
        caps = [
            _entry(ecu="VCU", pid="2101", payload="6101AA", time="12:00:00"),
            _entry(ecu="BMS", pid="2101", payload="6101BB", time="12:00:01"),
        ]
        keys = [("VCU", "2101"), ("BMS", "2101")]
        frames, _ = build_join_frames(caps, keys, tol_s=0.5)
        # Every capture still anchors a frame — just no longer joined.
        assert [f.indices for f in frames] == [(0, None), (None, 1)]

    def test_repeating_set_is_not_collapsed_across_time(self):
        caps = [
            _entry(ecu="VCU", pid="2101", payload="6101AA", time="12:00:00"),
            _entry(ecu="BMS", pid="2101", payload="6101BB", time="12:00:01"),
            _entry(ecu="VCU", pid="2101", payload="6101CC", time="12:01:00"),
            _entry(ecu="BMS", pid="2101", payload="6101DD", time="12:01:01"),
        ]
        keys = [("VCU", "2101"), ("BMS", "2101")]
        frames, _ = build_join_frames(caps, keys, tol_s=2.5)
        assert [f.indices for f in frames] == [(0, 1), (2, 3)]

    def test_untimed_captures_excluded_and_counted(self):
        caps = [
            _entry(ecu="VCU", pid="2101", payload="6101AA", time="12:00:00"),
            _entry(ecu="BMS", pid="2101", payload="6101BB", time=""),  # no time
        ]
        keys = [("VCU", "2101"), ("BMS", "2101")]
        frames, n_no_time = build_join_frames(caps, keys, tol_s=2.5)
        assert n_no_time == 1
        assert [f.indices for f in frames] == [(0, None)]

    def test_key_with_no_captures_is_an_empty_slot(self):
        caps = [_entry(ecu="VCU", pid="2101", payload="6101AA", time="12:00:00")]
        keys = [("VCU", "2101"), ("BMS", "2101")]
        frames, _ = build_join_frames(caps, keys, tol_s=2.5)
        assert [f.indices for f in frames] == [(0, None)]

    def test_anchor_time_is_the_anchoring_capture(self):
        from datetime import datetime

        caps = [_entry(ecu="VCU", pid="2101", payload="6101AA", time="12:00:00")]
        frames, _ = build_join_frames(caps, [("VCU", "2101")], tol_s=2.5)
        assert frames[0].anchor_dt == datetime(2026, 7, 22, 12, 0, 0)


class TestSetSessionNote:
    """set_session_note: canonical way to edit a session's notes (not hand-edit)."""

    def _write(self, tmp_path):
        from canair.captures.save import save_session

        s = build_query_session(
            [("0x7EC", "2101", "6101AA", "12:00:00")], "L", ["ready"], "old note"
        )
        return save_session(s, tmp_path, profile=active())

    def test_set_note(self, tmp_path):
        from canair.captures.session_edit import set_session_note

        f = self._write(tmp_path)
        set_session_note(f, 0, "new note text")
        doc = json.loads(f.read_text())
        assert doc["sessions"][0]["notes"] == "new note text"

    def test_clear_note(self, tmp_path):
        from canair.captures.session_edit import set_session_note

        f = self._write(tmp_path)
        set_session_note(f, 0, "   ")
        doc = json.loads(f.read_text())
        assert "notes" not in doc["sessions"][0]

    def test_bad_index_raises(self, tmp_path):
        from canair.captures.session_edit import set_session_note

        f = self._write(tmp_path)
        with pytest.raises(IndexError):
            set_session_note(f, 5, "x")

    def test_preserves_captures(self, tmp_path):
        from canair.captures.session_edit import set_session_note

        f = self._write(tmp_path)
        set_session_note(f, 0, "edited")
        doc = json.loads(f.read_text())
        assert doc["sessions"][0]["captures"][0]["payload"] == "6101AA"


class TestSetSessionKeepMode:
    """set_session_keep_mode: backfill keep_mode on pre-existing sessions."""

    def _write(self, tmp_path):
        from canair.captures.save import save_session

        s = build_query_session([("0x7EC", "2101", "6101AA", "12:00:00")], "L", ["sleep"], "n")
        return save_session(s, tmp_path, profile=active())

    def test_set_unique(self, tmp_path):
        from canair.captures.session_edit import set_session_keep_mode

        f = self._write(tmp_path)
        set_session_keep_mode(f, 0, "unique")
        doc = json.loads(f.read_text())
        assert doc["sessions"][0]["keep_mode"] == "unique"

    def test_non_unique_clears(self, tmp_path):
        from canair.captures.session_edit import set_session_keep_mode

        f = self._write(tmp_path)
        set_session_keep_mode(f, 0, "unique")
        set_session_keep_mode(f, 0, "all")  # not meaningful → cleared
        doc = json.loads(f.read_text())
        assert "keep_mode" not in doc["sessions"][0]

    def test_bad_index_raises(self, tmp_path):
        from canair.captures.session_edit import set_session_keep_mode

        f = self._write(tmp_path)
        with pytest.raises(IndexError):
            set_session_keep_mode(f, 5, "unique")


class TestSetSessionStates:
    """set_session_states: canonical way to back-fill a session's vehicle_states."""

    def _write(self, tmp_path, states=None):
        from canair.captures.save import save_session

        s = build_query_session([("0x7EC", "2101", "6101AA", "12:00:00")], "L", states or [], "n")
        return save_session(s, tmp_path, profile=active())

    def test_backfill_from_empty(self, tmp_path):
        from canair.captures.session_edit import set_session_states

        f = self._write(tmp_path, states=[])
        set_session_states(f, 0, "charging")
        doc = json.loads(f.read_text())
        assert doc["sessions"][0]["vehicle_states"] == ["CHARGING"]

    def test_accepts_comma_string_and_list(self, tmp_path):
        from canair.captures.session_edit import set_session_states

        f = self._write(tmp_path, states=[])
        set_session_states(f, 0, "charging, ready")
        doc = json.loads(f.read_text())
        assert doc["sessions"][0]["vehicle_states"] == ["CHARGING", "READY"]

    def test_empty_clears(self, tmp_path):
        from canair.captures.session_edit import set_session_states

        f = self._write(tmp_path, states=["charging"])
        set_session_states(f, 0, "")
        doc = json.loads(f.read_text())
        assert "vehicle_states" not in doc["sessions"][0]

    def test_bad_index_raises(self, tmp_path):
        from canair.captures.session_edit import set_session_states

        f = self._write(tmp_path)
        with pytest.raises(IndexError):
            set_session_states(f, 5, "charging")

    def test_preserves_captures(self, tmp_path):
        from canair.captures.session_edit import set_session_states

        f = self._write(tmp_path, states=[])
        set_session_states(f, 0, "charging")
        doc = json.loads(f.read_text())
        assert doc["sessions"][0]["captures"][0]["payload"] == "6101AA"


class TestCmdDelete:
    """`canair captures uds --delete <query>` — targeted capture removal."""

    def _seed(self, cdir):
        # MCU (0x7EB): two 2102 captures + one 2101 capture in one session.
        s = build_query_session(
            [
                ("0x7EB", "2102", "6102AABB", ""),
                ("0x7EB", "2102", "6102CCDD", ""),
                ("0x7EB", "2101", "6101EEFF", ""),
            ],
            "test",
            ["ready"],
            "",
        )
        save_session(s, cdir, profile=active())

    def test_dry_run_deletes_nothing(self, tmp_path, capsys):
        from canair.captures.store import load_all_captures
        from canair.cli.commands.captures.delete import cmd_delete

        self._seed(tmp_path)
        entries = load_all_captures(tmp_path, profile=active())
        rc = cmd_delete(entries, "MCU:2102", captures_dir=tmp_path, dry_run=True)
        out = capsys.readouterr().out
        assert rc == 0
        assert "Would delete 2 capture(s)" in out
        # File untouched: all 3 captures still present.
        assert len(load_all_captures(tmp_path, profile=active())) == 3

    def test_deletes_matching_only(self, tmp_path):
        from canair.captures.store import load_all_captures
        from canair.cli.commands.captures.delete import cmd_delete

        self._seed(tmp_path)
        entries = load_all_captures(tmp_path, profile=active())
        rc = cmd_delete(entries, "MCU:2102", captures_dir=tmp_path, assume_yes=True)
        assert rc == 0
        remaining = load_all_captures(tmp_path, profile=active())
        # The two 2102 captures are gone; the 2101 one survives.
        assert [(e["ecu"], str(e["pid"])) for e in remaining] == [("MCU", "2101")]

    def test_no_match_returns_1(self, tmp_path, capsys):
        from canair.captures.store import load_all_captures
        from canair.cli.commands.captures.delete import cmd_delete

        self._seed(tmp_path)
        entries = load_all_captures(tmp_path, profile=active())
        rc = cmd_delete(entries, "MCU:9999", captures_dir=tmp_path, assume_yes=True)
        assert rc == 1
        assert "nothing to delete" in capsys.readouterr().err
        assert len(load_all_captures(tmp_path, profile=active())) == 3

    def test_json_dry_run_emits_rows(self, tmp_path, capsys):
        from canair.captures.store import load_all_captures
        from canair.cli.commands.captures.delete import cmd_delete

        self._seed(tmp_path)
        entries = load_all_captures(tmp_path, profile=active())
        capsys.readouterr()  # discard save_session's "Saved N capture(s)" banner
        rc = cmd_delete(entries, "MCU:2102", captures_dir=tmp_path, dry_run=True, as_json=True)
        assert rc == 0
        rows = json.loads(capsys.readouterr().out)
        assert len(rows) == 2
        assert all(r["pid"] == "2102" for r in rows)

    def test_deletes_from_the_file_the_row_came_from(self, tmp_path):
        """A row's own locator decides the target, never ``captures_dir / file``.

        Both directories hold a same-named file (dates collide by construction),
        so rebuilding the path from the display name silently mutates the wrong
        store — the bug this locator closes, and the reason a layered profile can
        be read from two directories at once.
        """
        from canair.captures.store import load_all_captures
        from canair.cli.commands.captures.delete import cmd_delete

        mine, theirs = tmp_path / "mine", tmp_path / "theirs"
        self._seed(mine)
        self._seed(theirs)

        entries = load_all_captures(mine, profile=active())
        rc = cmd_delete(entries, "MCU:2102", captures_dir=theirs, assume_yes=True)

        assert rc == 0
        assert [str(e["pid"]) for e in load_all_captures(mine, profile=active())] == ["2101"]
        assert len(load_all_captures(theirs, profile=active())) == 3


class TestCmdBackfillStates:
    """`canair captures uds --backfill-states` — offline state inference back-fill.

    Uses the pinned real ``hyundai-ioniq-ae-ev`` profile (its vehicle_states.yaml carries
    the CHARGING/READY/PARKED/… predicates) with real captured payloads that
    decode to known state signals.
    """

    # VCU:2101, EV_READY=1 & GEAR_PARK=1 → READY, PARKED, plus IG3 (B11 = 0x5A, bit 4 set).
    _VCU_READY_PARK = "6101ffe0000009215a5e064803000000009478340420"
    # VCU:2101, EV_READY=0 & GEAR_PARK=1 → PARKED and IG3 (B11 = 0x10; READY provably false).
    _VCU_PARK_NOT_READY = "6101FFE000000921106A064A03000000008E770007200000000000"
    # BCM:22B004 with B10 = 0 (ignition off) and SKM:22B008 with B13 = 0 (power mode OFF).
    _BCM_B004_OFF = "62B0047402990C00008000"
    _SKM_B008_OFF = "62B0080000000000000000000000000000"

    def _seed(self, cdir, payload, states, *, rx="0x7EA", pid="2101"):
        s = build_query_session([(rx, pid, payload, "")], "test", states, "")
        save_session(s, cdir, profile=active())

    def _states(self, cdir):
        files = list(cdir.glob("*.json"))
        assert len(files) == 1
        return json.loads(files[0].read_text())["sessions"][0].get("vehicle_states")

    def _run(self, cdir, **kw):
        from canair.captures.store import load_all_captures
        from canair.cli.commands.captures.backfill import cmd_backfill_states

        return cmd_backfill_states(
            load_all_captures(cdir, profile=active()), captures_dir=cdir, **kw
        )

    def test_fill_from_empty(self, tmp_path):
        self._seed(tmp_path, self._VCU_READY_PARK, [])
        rc = self._run(tmp_path, assume_yes=True)
        assert rc == 0
        assert self._states(tmp_path) == ["READY", "PARKED", "IG3"]

    def test_conflict_not_written_by_default(self, tmp_path, capsys):
        rows = [
            ("0x7EA", "2101", self._VCU_PARK_NOT_READY, ""),
            ("0x7A8", "22B004", self._BCM_B004_OFF, ""),
            ("0x7AD", "22B008", self._SKM_B008_OFF, ""),
        ]
        save_session(build_query_session(rows, "test", ["ready"], ""), tmp_path, profile=active())
        capsys.readouterr()  # discard the save banner
        rc = self._run(tmp_path, assume_yes=True)
        out = capsys.readouterr().out
        assert rc == 0
        assert "conflict" in out
        # A conflicting recorded state is reported but left untouched.
        assert self._states(tmp_path) == ["ready"]

    def test_overwrite_corrects_conflict(self, tmp_path):
        # READY reads the BCM, the SKM and the VCU (any one can say yes), so it is only
        # provably false when all three answer and say no.
        rows = [
            ("0x7EA", "2101", self._VCU_PARK_NOT_READY, ""),
            ("0x7A8", "22B004", self._BCM_B004_OFF, ""),
            ("0x7AD", "22B008", self._SKM_B008_OFF, ""),
        ]
        save_session(build_query_session(rows, "test", ["ready"], ""), tmp_path, profile=active())
        rc = self._run(tmp_path, overwrite=True, assume_yes=True)
        assert rc == 0
        result = self._states(tmp_path)
        # READY was provably false → dropped; PARKED (matched) written.
        assert "READY" not in result
        assert "PARKED" in result

    def test_vcu_alone_cannot_disprove_ready(self, tmp_path):
        # With the BCM and SKM unread, a VCU "not READY" leaves READY undetermined.
        self._seed(tmp_path, self._VCU_PARK_NOT_READY, ["ready"])
        rc = self._run(tmp_path, overwrite=True, assume_yes=True)
        assert rc == 0
        assert "READY" in self._states(tmp_path)

    def test_dry_run_writes_nothing(self, tmp_path, capsys):
        self._seed(tmp_path, self._VCU_READY_PARK, [])
        rc = self._run(tmp_path, dry_run=True, assume_yes=True)
        assert rc == 0
        assert "--dry-run" in capsys.readouterr().out
        assert self._states(tmp_path) is None  # unchanged (empty → field absent)

    def test_json_dry_run_emits_rows(self, tmp_path, capsys):
        self._seed(tmp_path, self._VCU_READY_PARK, [])
        capsys.readouterr()  # discard save banner
        rc = self._run(tmp_path, dry_run=True, as_json=True)
        assert rc == 0
        rows = json.loads(capsys.readouterr().out)
        assert len(rows) == 1
        assert rows[0]["verdict"] == "fill"
        assert rows[0]["inferred"] == ["READY", "PARKED", "IG3"]

    def test_non_tty_without_yes_refuses(self, tmp_path, capsys):
        self._seed(tmp_path, self._VCU_READY_PARK, [])
        # pytest runs with a non-interactive stdin → the prompt cannot be answered.
        with pytest.raises(PromptUnavailable, match="--yes"):
            self._run(tmp_path, assume_yes=False)
        assert self._states(tmp_path) is None  # nothing written


class TestCmdSetState:
    """`canair captures uds --set-state STATES` — manual session-state tagging."""

    def _seed(self, cdir, states):
        s = build_query_session([("0x7EB", "2101", "6101EEFF", "")], "body read", states, "")
        save_session(s, cdir, profile=active())

    def _states(self, cdir):
        files = list(cdir.glob("*.json"))
        assert len(files) == 1
        return json.loads(files[0].read_text())["sessions"][0].get("vehicle_states")

    def _run(self, cdir, states_arg, **kw):
        from canair.captures.store import load_all_captures
        from canair.cli.commands.captures.set_state import cmd_set_state

        return cmd_set_state(
            load_all_captures(cdir, profile=active()), states_arg, captures_dir=cdir, **kw
        )

    def test_sets_state(self, tmp_path):
        self._seed(tmp_path, [])
        rc = self._run(tmp_path, "ACC", assume_yes=True)
        assert rc == 0
        assert self._states(tmp_path) == ["ACC"]

    def test_multi_token(self, tmp_path):
        self._seed(tmp_path, [])
        rc = self._run(tmp_path, "acc2, parked", assume_yes=True)
        assert rc == 0
        assert self._states(tmp_path) == ["ACC2", "PARKED"]

    def test_dry_run_writes_nothing(self, tmp_path, capsys):
        self._seed(tmp_path, [])
        rc = self._run(tmp_path, "ACC", dry_run=True, assume_yes=True)
        assert rc == 0
        assert "--dry-run" in capsys.readouterr().out
        assert self._states(tmp_path) is None

    def test_empty_states_refused(self, tmp_path, capsys):
        self._seed(tmp_path, [])
        rc = self._run(tmp_path, "", assume_yes=True)
        assert rc == 2
        assert "at least one state" in capsys.readouterr().err
        assert self._states(tmp_path) is None

    def test_already_set_no_write(self, tmp_path, capsys):
        self._seed(tmp_path, ["ACC"])
        rc = self._run(tmp_path, "acc", assume_yes=True)
        assert rc == 0
        assert "0 of 1" in capsys.readouterr().out  # nothing to write
        assert self._states(tmp_path) == ["ACC"]

    def test_out_of_vocab_warns_but_writes(self, tmp_path, capsys):
        self._seed(tmp_path, [])
        rc = self._run(tmp_path, "MADE_UP", assume_yes=True)
        assert rc == 0
        assert "warning: MADE_UP not in the vehicle_states.yaml" in capsys.readouterr().err
        assert self._states(tmp_path) == ["MADE_UP"]

    def test_json_dry_run_emits_rows(self, tmp_path, capsys):
        self._seed(tmp_path, [])
        capsys.readouterr()  # discard save banner
        rc = self._run(tmp_path, "ACC", dry_run=True, as_json=True)
        assert rc == 0
        rows = json.loads(capsys.readouterr().out)
        assert len(rows) == 1
        assert rows[0]["new_states"] == ["ACC"]
        assert rows[0]["will_write"] is True

    def test_non_tty_without_yes_refuses(self, tmp_path, capsys):
        self._seed(tmp_path, [])
        with pytest.raises(PromptUnavailable, match="--yes"):
            self._run(tmp_path, "ACC", assume_yes=False)
        assert self._states(tmp_path) is None

    def test_bare_scope_refused_via_parser(self, tmp_path, capsys):
        # The scope guard lives in resolve_mode(): --set-state with no scope filter
        # refuses. Dispatch through args.func, as the CLI does.
        import argparse

        from canair.cli.commands import captures as cap

        self._seed(tmp_path, [])
        p = cap.add_parser(argparse.ArgumentParser().add_subparsers())
        args = p.parse_args(["uds", "--set-state", "ACC", "--dir", str(tmp_path)])
        rc = args.func(args)
        assert rc == 2
        assert "requires a scope filter" in capsys.readouterr().err
        assert self._states(tmp_path) is None


def _uds_response(**kw):
    """Build a UdsResponse dict with the fields the builders read."""
    base = {"ok": False, "hex": "", "bytes": b"", "nrc": None, "nrc_desc": "", "error": ""}
    base.update(kw)
    return base


class TestBuildRawSession:
    """build_raw_session: one capture from a single raw UDS response."""

    def test_ok_stores_payload(self):
        from canair.captures.build import build_raw_session

        resp = _uds_response(ok=True, hex="62b00412", bytes=b"\x62\xb0\x04\x12")
        s = build_raw_session("0x7EC", 0x7E4, "22B004", resp, "L", ["ready"], "note")
        cap = s["captures"][0]
        # `t_ms` is stamped for every payload capture (see TestTimeEnforcement).
        assert {k: v for k, v in cap.items() if k != "t_ms"} == {
            "rx": "0x7EC",
            "pid": "22B004",
            "payload": "62B00412",
        }
        assert cap["t_ms"] == 0
        assert s["vehicle_states"] == ["ready"]
        assert s["notes"] == "note"

    def test_nrc_recorded_as_response(self):
        from canair.captures.build import build_raw_session

        resp = _uds_response(nrc=0x31, nrc_desc="requestOutOfRange")
        s = build_raw_session("0x7EC", 0x7E4, "22B004", resp, "L", [], "")
        cap = s["captures"][0]
        assert cap["response"] == "NRC 0x31 (requestOutOfRange)"
        assert "payload" not in cap
        # empty states/notes are omitted, not stored empty
        assert "vehicle_states" not in s
        assert "notes" not in s

    def test_error_recorded_as_response(self):
        from canair.captures.build import build_raw_session

        resp = _uds_response(error="NO DATA")
        s = build_raw_session("0x7EC", 0x7E4, "22B004", resp, "L", [], "")
        assert s["captures"][0]["response"] == "NO DATA"


class TestBuildScanSession:
    """build_scan_session: one scan_results capture summarising a range probe."""

    def test_responding_and_rejected(self):
        from canair.captures.build import build_scan_session

        pos = [(0xB004, _uds_response(ok=True, hex="62B004" + "12" * 60, bytes=b"\x00" * 62))]
        neg = [(0xB005, 0x31, "requestOutOfRange")]
        errs = [(0xB006, "timeout")]
        s = build_scan_session(
            "0x7EC", 0x7E4, 0x22, (0xB000, 0xB010), pos, neg, errs, "L", ["ready"], "n"
        )
        cap = s["captures"][0]
        assert cap["pid"] == "scan 22 B000-B010"
        sr = cap["scan_results"]
        assert sr["responding"][0]["did"] == "B004"
        assert sr["responding"][0]["response"] == "62 bytes"
        # Long raw hex is truncated with an ellipsis.
        assert sr["responding"][0]["notes"].endswith("...")
        assert sr["rejected"] == "2 DIDs returned 1 NRC + 1 errors"

    def test_service_21_uses_two_digit_did(self):
        from canair.captures.build import build_scan_session

        s = build_scan_session("0x7EC", 0x7E4, 0x21, (0x01, 0x02), [], [], [], "L", [], "")
        assert s["captures"][0]["pid"] == "scan 21 01-02"

    def test_append_bytes_suffix(self):
        from canair.captures.build import build_scan_session

        s = build_scan_session(
            "0x7EC", 0x7E4, 0x22, (0xB000, 0xB010), [], [], [], "L", [], "", append_bytes="AA"
        )
        assert s["captures"][0]["pid"] == "scan 22 B000-B010 + suffix AA"

    def test_no_rejected_when_all_positive(self):
        from canair.captures.build import build_scan_session

        pos = [(0xB004, _uds_response(ok=True, hex="62B004", bytes=b"\x62\xb0\x04"))]
        s = build_scan_session("0x7EC", 0x7E4, 0x22, (0xB000, 0xB010), pos, [], [], "L", [], "")
        assert "rejected" not in s["captures"][0]["scan_results"]


class TestBuildDiscoverSession:
    """build_discover_session: broadcast-rx capture from a discovery sweep."""

    def test_alive_and_silent(self):
        from canair.captures.build import build_discover_session

        alive = [(0x7E0, 0x7E8, "ECU-A", "50 03"), (0x7E2, 0x7EA, "ECU-B", "")]
        s = build_discover_session(alive, 5, 2, (0x700, 0x7FF), "L", ["ready"], "n")
        cap = s["captures"][0]
        assert cap["rx"] == "broadcast"
        assert cap["pid"] == "discover 700-7FF"
        responding = cap["scan_results"]["responding"]
        assert responding[0]["tx"] == "0x7E0"
        assert responding[0]["rx"] == "0x7E8"
        assert responding[0]["response"] == "ECU-A"
        assert responding[0]["notes"] == "Raw: 50 03"
        assert responding[1]["notes"] == ""
        # silent + error counts fold into one rejected line.
        assert cap["scan_results"]["rejected"] == "7 addresses silent"

    def test_records_the_rx_it_is_given_not_tx_plus_8(self):
        """The caller resolves RX under the profile's addressing; the builder must
        not recompute it as TX + 8 (a +0x20 profile was saved with +8 addresses)."""
        from canair.captures.build import build_discover_session

        alive = [(0x74E, 0x76E, "positive", "")]
        s = build_discover_session(alive, 0, 0, (0x700, 0x7EF), "L", [], "")
        entry = s["captures"][0]["scan_results"]["responding"][0]
        assert (entry["tx"], entry["rx"]) == ("0x74E", "0x76E")

    def test_transport_is_recorded_when_given(self):
        from canair.captures.build import build_discover_session

        s = build_discover_session([], 1, 0, (0x700, 0x710), "L", [], "", transport="wican-ws")
        assert s["transport"] == "wican-ws"
        assert "transport" not in build_discover_session([], 1, 0, (0x700, 0x710), "L", [], "")

    def test_schema_accepts_the_tx_field(self):
        from jsonschema import Draft202012Validator

        from canair.captures.build import build_discover_session
        from canair.validation._common import CAPTURES_SCHEMA_FILE

        alive = [(0x74E, 0x76E, "positive", "")]
        s = build_discover_session(alive, 0, 0, (0x700, 0x7EF), "L", [], "", transport="wican-ws")
        schema = json.loads(CAPTURES_SCHEMA_FILE.read_text())
        Draft202012Validator(schema).validate({"sessions": [s]})

    def test_no_responders(self):
        from canair.captures.build import build_discover_session

        s = build_discover_session([], 3, 0, (0x700, 0x710), "L", [], "")
        sr = s["captures"][0]["scan_results"]
        assert "responding" not in sr
        assert sr["rejected"] == "3 addresses silent"


class TestSessionFieldOrder:
    """On-disk field order is deliberate: metadata first, the big array last.

    All five builders assemble a `CaptureSession` as a typed literal with the
    optional metadata splatted in (`{"date": …, "label": …, **meta, "captures":
    …}`) precisely so every field write is checked *without* moving `captures`
    ahead of the small metadata fields — the readability property that made the
    obvious "type the literal directly" approach unusable. Nothing enforces that
    ordering but this test.
    """

    _EXPECTED: ClassVar[list[str]] = [
        "date",
        "label",
        "vehicle_states",
        "notes",
        "keep_mode",
        "transport",
        "quality",
    ]

    def _order(self, session):
        keys = [k for k in session if k != "captures"]
        assert list(session)[-1] == "captures", "captures must be the last field"
        return keys

    def test_query_session_full(self):
        s = build_query_session(
            [("0x7EC", "2101", "6101AA", "12:00:00")],
            "L",
            ["READY"],
            "n",
            keep_mode="changes",
            date="2026-08-04",
            transport="slcan-tcp",
            quality={"exchanges": 3, "drop": 1},
        )
        assert self._order(s) == self._EXPECTED

    def test_omitted_metadata_leaves_no_gap(self):
        s = build_query_session([("0x7EC", "2101", "6101AA", "12:00:00")], "L", [], "")
        assert self._order(s) == ["date", "label"]

    def test_every_builder_puts_captures_last(self):
        from canair.captures.build import (
            build_discover_session,
            build_manual_session,
            build_raw_session,
            build_scan_session,
        )

        record = {"rx": "0x7EC", "pid": "2101", "payload": "6101"}
        base = ["date", "start", "label", "vehicle_states", "notes"]
        cases = {
            # build_manual_session defaults transport to "import".
            "manual": (
                build_manual_session([record], label="L", vehicle_states=["READY"], notes="n"),
                [*base, "transport"],
            ),
            "raw": (
                build_raw_session(
                    "0x7EC",
                    0x7E4,
                    "2101",
                    _uds_response(ok=True, hex="6101", bytes=b"\x61\x01"),
                    "L",
                    ["READY"],
                    "n",
                ),
                base,
            ),
            "discover": (
                build_discover_session(
                    [(0x7E0, 0x7E8, "ECU-A", "")], 1, 0, (0x700, 0x7FF), "L", ["READY"], "n"
                ),
                base,
            ),
            "scan": (
                build_scan_session(
                    "0x7EC", 0x7E4, 0x22, (0xB000, 0xB010), [], [], [], "L", ["READY"], "n"
                ),
                base,
            ),
        }
        for name, (session, expected) in cases.items():
            assert self._order(session) == expected, name


class TestSetCaptureNote:
    """set_capture_note: per-capture note editing (not hand-edit)."""

    def _write(self, tmp_path):
        from canair.captures.save import save_session

        s = build_query_session(
            [
                ("0x7EC", "2101", "6101AA", "12:00:00"),
                ("0x7EC", "2102", "6102BB", "12:00:01"),
            ],
            "L",
            ["ready"],
            "n",
        )
        return save_session(s, tmp_path, profile=active())

    def test_set_note(self, tmp_path):
        from canair.captures.session_edit import set_capture_note

        f = self._write(tmp_path)
        set_capture_note(f, 0, 1, "second cap note")
        doc = json.loads(f.read_text())
        assert doc["sessions"][0]["captures"][1]["notes"] == "second cap note"
        # sibling capture untouched
        assert "notes" not in doc["sessions"][0]["captures"][0]

    def test_clear_note(self, tmp_path):
        from canair.captures.session_edit import set_capture_note

        f = self._write(tmp_path)
        set_capture_note(f, 0, 0, "x")
        set_capture_note(f, 0, 0, "  ")
        doc = json.loads(f.read_text())
        assert "notes" not in doc["sessions"][0]["captures"][0]

    def test_bad_index_raises(self, tmp_path):
        from canair.captures.session_edit import set_capture_note

        f = self._write(tmp_path)
        with pytest.raises(IndexError):
            set_capture_note(f, 0, 9, "x")


class TestDeleteCapture:
    """delete_capture: index-addressed removal, dropping an emptied session."""

    def _write(self, tmp_path):
        from canair.captures.save import save_session

        s = build_query_session(
            [
                ("0x7EC", "2101", "6101AA", "12:00:00"),
                ("0x7EC", "2102", "6102BB", "12:00:01"),
            ],
            "L",
            ["ready"],
            "n",
        )
        return save_session(s, tmp_path, profile=active())

    def test_delete_leaves_session_when_more_remain(self, tmp_path):
        from canair.captures.session_edit import delete_capture

        f = self._write(tmp_path)
        removed_session = delete_capture(f, 0, 0)
        assert removed_session is False
        doc = json.loads(f.read_text())
        assert len(doc["sessions"]) == 1
        assert len(doc["sessions"][0]["captures"]) == 1
        assert doc["sessions"][0]["captures"][0]["pid"] == "2102"

    def test_delete_last_capture_removes_session(self, tmp_path):
        from canair.captures.session_edit import delete_capture

        f = self._write(tmp_path)
        delete_capture(f, 0, 0)
        removed_session = delete_capture(f, 0, 0)
        assert removed_session is True
        doc = json.loads(f.read_text())
        assert doc["sessions"] == []

    def test_bad_index_raises(self, tmp_path):
        from canair.captures.session_edit import delete_capture

        f = self._write(tmp_path)
        with pytest.raises(IndexError):
            delete_capture(f, 0, 9)


class TestLabelSuggesters:
    """suggest_*_label: human-readable session labels."""

    def test_scan_label_wide_did(self):
        from canair.captures.build import suggest_scan_label

        assert suggest_scan_label("BMS", 0x22, (0xB000, 0xB010)) == "Scan BMS 22 B000-B010"

    def test_scan_label_two_digit_did_and_suffix(self):
        from canair.captures.build import suggest_scan_label

        assert suggest_scan_label("BMS", 0x21, (0x01, 0x02), "AA") == "Scan BMS 21 01-02 +AA"

    def test_raw_label(self):
        from canair.captures.build import suggest_raw_label

        assert suggest_raw_label("BMS", "2101") == "Raw BMS 2101"

    def test_discover_label(self):
        from canair.captures.build import suggest_discover_label

        assert suggest_discover_label((0x700, 0x7FF)) == "Discovery scan 700-7FF"


class TestDecodePayload:
    """_decode_payload: on-demand decode of a stored payload for display."""

    _PIDS: ClassVar[dict] = {
        "ecus": {
            "BMS": {
                "tx_id": 0x7E4,
                "pids": {
                    "2101": {
                        "parameters": {
                            "SOC": {"expression": "B03/2", "unit": "%"},
                            "FLAG": {
                                "expression": "B03",
                                "unit": "",
                                "display": "'HI' if v > 100 else 'LO'",
                            },
                        }
                    }
                },
            }
        }
    }

    def test_decodes_params_and_display(self):
        from canair.captures.decode import _decode_payload

        # WiCAN layout of 6101C8: B00=PCI, B01=SID, B02=PID, B03=0xC8 (200)
        decoded = _decode_payload("BMS", "2101", "6101C8", self._PIDS)
        assert decoded == {"SOC": "100.0 %", "FLAG": "200.0  (HI)"}

    def test_bad_display_falls_back_to_plain_value(self):
        from canair.captures.decode import _decode_payload

        pids = {
            "ecus": {
                "BMS": {
                    "tx_id": 0x7E4,
                    "pids": {
                        "2101": {"parameters": {"X": {"expression": "B03/2", "display": "("}}}
                    },
                }
            }
        }
        assert _decode_payload("BMS", "2101", "6101C8", pids) == {"X": "100.0"}

    def test_unknown_ecu_returns_none(self):
        from canair.captures.decode import _decode_payload

        assert _decode_payload("NOPE", "2101", "6101C8", self._PIDS) is None

    def test_unknown_pid_returns_none(self):
        from canair.captures.decode import _decode_payload

        assert _decode_payload("BMS", "9999", "6101C8", self._PIDS) is None

    def test_pid_without_parameters_returns_none(self):
        from canair.captures.decode import _decode_payload

        pids = {"ecus": {"BMS": {"tx_id": 0x7E4, "pids": {"2101": {}}}}}
        assert _decode_payload("BMS", "2101", "6101C8", pids) is None


class TestPrintDecodedPreview:
    """The decoded-signal preview caps output but must make the cap visible."""

    def test_under_limit_no_marker(self, capsys):
        assert _print_decoded_preview({"A": 1, "B": 2}, limit=3) == 0
        out = capsys.readouterr().out
        assert "A: 1" in out and "B: 2" in out
        assert "more signal" not in out

    def test_over_limit_shows_the_hidden_count(self, capsys):
        decoded = {f"P{i}": i for i in range(8)}
        assert _print_decoded_preview(decoded, limit=3) == 5
        out = capsys.readouterr().out
        # only the first `limit` are printed
        assert "P0: 0" in out and "P2: 2" in out
        assert "P3: 3" not in out
        assert "+5 more signal" in out
        # the decode pointer is printed once per view, not after each entry
        assert "canair decode" not in out

    def test_exactly_at_limit_no_marker(self, capsys):
        assert _print_decoded_preview({"A": 1, "B": 2, "C": 3}, limit=3) == 0
        assert "more signal" not in capsys.readouterr().out


class TestHintFullDecode:
    def test_nothing_capped_prints_nothing(self, capsys):
        _hint_full_decode(set())
        assert capsys.readouterr().err == ""

    def test_one_pid_is_named(self, capsys):
        _hint_full_decode({("HVAC", "2201A0")})
        assert "`canair decode HVAC 2201A0` shows every signal" in capsys.readouterr().err

    def test_several_pids_get_the_generic_form(self, capsys):
        _hint_full_decode({("HVAC", "2201A0"), ("BMS", "2101")})
        assert "`canair decode ECU PID`" in capsys.readouterr().err


class TestCmdBackfillStateSpans:
    """`canair captures uds --backfill-state-spans` — state *timeline* back-fill.

    Uses the pinned real ``hyundai-ioniq-ae-ev`` profile and real VCU payloads that decode
    to known state signals, at two timestamps far enough apart to land in separate
    pseudo-cycles.
    """

    # VCU:2101, EV_READY=1 & GEAR_PARK=1 → READY, PARKED.
    _READY_PARK = TestCmdBackfillStates._VCU_READY_PARK
    # VCU:2101, EV_READY=0 & GEAR_PARK=1 → PARKED (READY provably false).
    _PARK_ONLY = TestCmdBackfillStates._VCU_PARK_NOT_READY

    def _seed(self, cdir, states, rows=None):
        rows = rows or [
            ("0x7EA", "2101", self._READY_PARK, "10:00:00"),
            ("0x7EA", "2101", self._PARK_ONLY, "10:30:00"),
        ]
        save_session(
            build_query_session(rows, "drive then park", states, ""), cdir, profile=active()
        )

    def _session(self, cdir):
        files = list(cdir.glob("*.json"))
        assert len(files) == 1
        return json.loads(files[0].read_text())["sessions"][0]

    def _run(self, cdir, **kw):
        from canair.captures.store import load_all_captures
        from canair.cli.commands.captures.backfill_spans import cmd_backfill_state_spans

        return cmd_backfill_state_spans(
            load_all_captures(cdir, profile=active()), captures_dir=cdir, **kw
        )

    def test_writes_a_timeline_for_a_sequential_session(self, tmp_path):
        self._seed(tmp_path, ["READY", "PARKED"])
        assert self._run(tmp_path, assume_yes=True) == 0
        block = self._session(tmp_path)["state_spans"]
        assert block["source"] == "backfill"
        assert [s["states"] for s in block["spans"]] == [
            ["READY", "PARKED", "IG3"],
            ["PARKED", "IG3"],
        ]
        assert [s["at"] for s in block["spans"]] == ["10:00:00", "10:30:00"]

    def test_each_capture_then_resolves_to_its_own_states(self, tmp_path):
        """The reported defect: --state READY must not return the parked capture."""
        from canair.captures.dates import filter_by_text
        from canair.captures.store import load_all_captures

        self._seed(tmp_path, ["READY", "PARKED"])
        self._run(tmp_path, assume_yes=True)

        entries = load_all_captures(tmp_path, profile=active())
        assert len(entries) == 2
        ready = filter_by_text(entries, state="READY", profile=active())
        assert [e["time"] for e in ready] == ["10:00:00"]
        # PARKED spans the whole session, so both captures still match it.
        assert len(filter_by_text(entries, state="PARKED", profile=active())) == 2

    def test_single_state_session_is_skipped(self, tmp_path):
        self._seed(tmp_path, ["PARKED"])
        assert self._run(tmp_path, assume_yes=True) == 0
        assert "state_spans" not in self._session(tmp_path)

    def test_an_unplaceable_recorded_state_is_carried_into_every_span(self, tmp_path):
        """SLEEP has no `when:` predicate, so back-fill may not un-tag it."""
        from canair.captures.dates import filter_by_text
        from canair.captures.store import load_all_captures

        self._seed(tmp_path, ["READY", "PARKED", "SLEEP"])
        assert self._run(tmp_path, assume_yes=True) == 0
        block = self._session(tmp_path)["state_spans"]
        assert all("SLEEP" in s["states"] for s in block["spans"])
        assert (
            len(
                filter_by_text(
                    load_all_captures(tmp_path, profile=active()), state="SLEEP", profile=active()
                )
            )
            == 2
        )

    def test_live_spans_are_not_clobbered(self, tmp_path, capsys):
        from canair.captures.session_edit import set_session_state_spans

        self._seed(tmp_path, ["READY", "PARKED"])
        fpath = next(tmp_path.glob("*.json"))
        live = [{"at": "10:00:00", "states": ["READY"]}]
        set_session_state_spans(fpath, 0, live, source="live")

        assert self._run(tmp_path, assume_yes=True) == 0
        assert self._session(tmp_path)["state_spans"]["spans"] == live
        assert "live" in capsys.readouterr().out

        assert self._run(tmp_path, assume_yes=True, overwrite=True) == 0
        assert len(self._session(tmp_path)["state_spans"]["spans"]) == 2

    def test_dry_run_leaves_the_stored_timeline_untouched(self, tmp_path):
        # save_session annotates on the way in (source="record"), so a dry run is
        # proven inert by the provenance staying "record" rather than by absence.
        self._seed(tmp_path, ["READY", "PARKED"])
        before = self._session(tmp_path)["state_spans"]
        assert before["source"] == "record"
        assert self._run(tmp_path, dry_run=True) == 0
        assert self._session(tmp_path)["state_spans"] == before

    def test_rederiving_a_recorded_timeline_is_allowed(self, tmp_path):
        # "record" spans came from these same payloads, so re-deriving is idempotent
        # — and is how a session picks up changed definitions. Only "live" is fenced.
        self._seed(tmp_path, ["READY", "PARKED"])
        recorded = self._session(tmp_path)["state_spans"]["spans"]
        assert self._run(tmp_path, assume_yes=True) == 0
        after = self._session(tmp_path)["state_spans"]
        assert after["source"] == "backfill"
        assert after["spans"] == recorded

    def test_json_dry_run_emits_rows(self, tmp_path, capsys):
        self._seed(tmp_path, ["READY", "PARKED"])
        capsys.readouterr()
        assert self._run(tmp_path, dry_run=True, as_json=True) == 0
        out = capsys.readouterr().out
        rows = json.loads(out[out.index("[") :])
        assert [r["verdict"] for r in rows] == ["spans"]
        assert rows[0]["n_spans"] == 2


class TestSaveSessionAnnotatesSpans:
    """`save_session` derives the state timeline as a recording lands on disk.

    Every save path (streaming query/monitor, one-shot scan/raw/discover, journal
    recovery, `import uds`) funnels through `save_session`, so this one hook makes
    a new recording queryable at per-capture state resolution with no follow-up.
    """

    _READY_PARK = TestCmdBackfillStates._VCU_READY_PARK
    _PARK_ONLY = TestCmdBackfillStates._VCU_PARK_NOT_READY

    def _save(self, cdir, states, rows):
        save_session(build_query_session(rows, "seed", states, ""), cdir, profile=active())
        return json.loads(next(cdir.glob("*.json")).read_text())["sessions"][0]

    def test_sequential_session_gets_a_timeline(self, tmp_path):
        session = self._save(
            tmp_path,
            ["READY", "PARKED"],
            [
                ("0x7EA", "2101", self._READY_PARK, "10:00:00"),
                ("0x7EA", "2101", self._PARK_ONLY, "10:30:00"),
            ],
        )
        block = session["state_spans"]
        assert block["source"] == "record"
        assert block["version"]  # provenance, as for a back-fill
        assert [s["states"] for s in block["spans"]] == [
            ["READY", "PARKED", "IG3"],
            ["PARKED", "IG3"],
        ]

    def test_each_capture_resolves_to_its_own_states(self, tmp_path):
        """The reported defect, fixed at the moment of recording."""
        self._save(
            tmp_path,
            ["READY", "PARKED"],
            [
                ("0x7EA", "2101", self._READY_PARK, "10:00:00"),
                ("0x7EA", "2101", self._PARK_ONLY, "10:30:00"),
            ],
        )
        from canair.captures.dates import filter_by_text
        from canair.captures.store import load_all_captures

        entries = load_all_captures(tmp_path, profile=active())
        assert [e["time"] for e in filter_by_text(entries, state="READY", profile=active())] == [
            "10:00:00"
        ]
        assert len(filter_by_text(entries, state="PARKED", profile=active())) == 2

    def test_single_state_session_is_not_annotated(self, tmp_path):
        session = self._save(tmp_path, ["PARKED"], [("0x7EA", "2101", self._PARK_ONLY, "10:00:00")])
        assert "state_spans" not in session

    def test_flat_multi_state_session_is_not_annotated(self, tmp_path):
        """Simultaneous overlap needs no timeline — the union is already exact."""
        session = self._save(
            tmp_path,
            ["READY", "PARKED"],
            [
                ("0x7EA", "2101", self._READY_PARK, "10:00:00"),
                ("0x7EA", "2101", self._READY_PARK, "10:30:00"),
            ],
        )
        assert "state_spans" not in session

    def test_undecodable_payload_still_saves(self, tmp_path):
        """A failure to derive spans must never cost the captures just recorded."""
        session = self._save(
            tmp_path,
            ["READY", "PARKED"],
            [("0x7EA", "2101", "7F2131", "10:00:00")],
        )
        assert len(session["captures"]) == 1
        assert "state_spans" not in session
