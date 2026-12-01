"""Tests for the capture journal (write-ahead log) + reconciliation/recovery."""

import json

from canair.captures import io as capture_io
from canair.captures.journal import (
    CaptureJournal,
    build_session_from_records,
    list_orphans,
    reconcile_file,
    recover,
)
from canair.cli.profile_context import active

# A BMS 2101 reply recorded while the bundled Ioniq charged.
BMS_2101_CHARGING = (
    "6101FFFFFFFF7726482648A3FFE90DFE040304040303040003BA19BA01000094000593A0000591630002057E"
    "0001F5000163FC650901650000000003E8"
)


def _read_capture_file(captures_dir):
    files = list(captures_dir.glob("*.json"))
    assert len(files) == 1
    return capture_io.load_capture_file(files[0])


class TestJournalBasics:
    def test_open_writes_meta_and_creates_dir(self, tmp_path):
        j = CaptureJournal.open(
            tmp_path,
            label="L",
            vehicle_states=["ready"],
            notes="n",
            source="monitor",
            profile=active(),
        )
        assert j.path.exists()
        assert j.path.parent == tmp_path / ".journal"
        lines = j.path.read_text().splitlines()
        meta = json.loads(lines[0])
        assert meta["type"] == "meta"
        assert meta["label"] == "L"
        assert meta["vehicle_states"] == ["ready"]
        assert meta["source"] == "monitor"

    def test_string_states_are_split_into_tokens_not_characters(self, tmp_path):
        j = CaptureJournal.open(
            tmp_path, label="L", vehicle_states="charging, parked", profile=active()
        )
        j.update_meta(vehicle_states="CHARGING")
        metas = [json.loads(x) for x in j.path.read_text().splitlines() if '"meta"' in x]
        assert metas[0]["vehicle_states"] == ["CHARGING", "PARKED"]
        assert metas[-1]["vehicle_states"] == ["CHARGING"]

    def test_append_is_buffered_and_flush_syncs_once(self, tmp_path, monkeypatch):
        # append() is buffered (no per-row fsync); flush() syncs the whole batch
        # once — the per-cycle durability model for the monitor.
        import canair.captures.journal as cj

        calls = {"n": 0}
        monkeypatch.setattr(cj.os, "fsync", lambda _fd: calls.__setitem__("n", calls["n"] + 1))

        j = CaptureJournal.open(
            tmp_path, label="L", profile=active()
        )  # meta write is durable -> 1 fsync
        base = calls["n"]
        start = j.clock.start_ms / 1000
        j.append("0x7EC", "2101", "6101aabb", start + 1)
        j.append("0x7EC", "2102", "6102ccdd", start + 2)
        assert calls["n"] == base  # no per-append fsync
        j.flush()
        assert calls["n"] == base + 1  # a single fsync for the batch

        recs = [json.loads(x) for x in j.path.read_text().splitlines()]
        # append() stamps the offset from the journal's start; the meta record holds the start.
        assert recs[0]["v"] == 2 and recs[0]["start"].endswith("Z")
        assert recs[-1]["type"] == "capture"
        assert recs[-1]["rx"] == "0x7EC"
        assert recs[-1]["pid"] == "2102"
        assert recs[-1]["payload"] == "6102CCDD"
        assert recs[-1]["t_ms"] == 2000
        assert "date" not in recs[-1] and "time" not in recs[-1]


class TestReconcile:
    def test_reconcile_builds_session_and_deletes_journal(self, tmp_path):
        j = CaptureJournal.open(
            tmp_path,
            label="Live ref",
            vehicle_states=["ready", "parked"],
            notes="18C",
            profile=active(),
        )
        j.append("0x7EB", "2102", "6102AABB")
        j.append("0x7EA", "2101", "6101CCDD", j.clock.start_ms / 1000 + 1)
        written = j.reconcile()
        assert written is not None
        assert not j.path.exists()  # journal removed after reconcile
        data = capture_io.load_capture_file(written)
        sess = data["sessions"][0]
        assert sess["label"] == "Live ref"
        assert sess["vehicle_states"] == ["ready", "parked"]
        assert sess["captures"][0]["payload"] == "6102AABB"
        assert sess["start"] == j.clock.header()["start"]
        assert sess["captures"][1]["t_ms"] == 1000

    def test_meta_last_wins(self, tmp_path):
        j = CaptureJournal.open(tmp_path, label="orig", vehicle_states=["acc"], profile=active())
        j.append("0x7EC", "2101", "6101")
        j.update_meta(label="edited", vehicle_states=["ready"], notes="final")
        written = j.reconcile()
        sess = capture_io.load_capture_file(written)["sessions"][0]
        assert sess["label"] == "edited"
        assert sess["vehicle_states"] == ["ready"]
        assert sess["notes"] == "final"

    def test_a_legacy_unique_journal_reconciles_without_dedup(self, tmp_path):
        # A journal an older canair left with the retired global dedup: every row
        # is kept and no dedup policy is claimed, since nothing applied one.
        j = CaptureJournal.open(tmp_path, label="L", keep_mode="unique", profile=active())
        for payload in ("6101AA", "6101AA", "6101BB", "6101AA"):
            j.append("0x7EC", "2101", payload)
        written = j.reconcile()
        sess = capture_io.load_capture_file(written)["sessions"][0]
        assert [c["payload"] for c in sess["captures"]] == ["6101AA", "6101AA", "6101BB", "6101AA"]
        assert "keep_mode" not in sess

    def test_keep_mode_changes_is_run_length(self, tmp_path):
        # Run-length: only immediate repeats collapse, so genuine oscillation
        # A→B→A→B is preserved in full (unlike global "unique" dedup).
        j = CaptureJournal.open(tmp_path, label="L", keep_mode="changes", profile=active())
        for payload in ("6101AA", "6101AA", "6101BB", "6101AA", "6101BB", "6101BB"):
            j.append("0x7EC", "2101", payload)
        written = j.reconcile()
        sess = capture_io.load_capture_file(written)["sessions"][0]
        assert [c["payload"] for c in sess["captures"]] == [
            "6101AA",
            "6101BB",
            "6101AA",
            "6101BB",
        ]
        assert sess["keep_mode"] == "changes"

    def test_keep_mode_changes_is_per_pid(self, tmp_path):
        # The "immediately preceding" comparison is per (ecu, pid): an interleaved
        # poll of two PIDs must not mask each other's repeats.
        j = CaptureJournal.open(tmp_path, label="L", keep_mode="changes", profile=active())
        j.append("0x7EC", "2101", "6101AA")
        j.append("0x7EC", "2102", "6102CC")
        j.append("0x7EC", "2101", "6101AA")  # repeat for 2101 → dropped
        j.append("0x7EC", "2102", "6102CC")  # repeat for 2102 → dropped
        written = j.reconcile()
        caps = capture_io.load_capture_file(written)["sessions"][0]["captures"]
        by_pid = {}
        for c in caps:
            by_pid.setdefault(c["pid"], []).append(c["payload"])
        assert by_pid == {"2101": ["6101AA"], "2102": ["6102CC"]}

    def test_keep_all_keeps_duplicates(self, tmp_path):
        j = CaptureJournal.open(tmp_path, label="L", keep_mode="all", profile=active())
        j.append("0x7EC", "2101", "6101AA")
        j.append("0x7EC", "2101", "6101AA")
        written = j.reconcile()
        sess = capture_io.load_capture_file(written)["sessions"][0]
        assert len(sess["captures"]) == 2
        # "all" is not a dedup mode — don't clutter the session with it.
        assert "keep_mode" not in sess

    def test_empty_journal_reconcile_returns_none_and_removes(self, tmp_path):
        j = CaptureJournal.open(tmp_path, label="L", profile=active())
        assert j.reconcile() is None
        assert not j.path.exists()

    def test_append_session_roundtrips(self, tmp_path):
        j = CaptureJournal.open(tmp_path, label="Scan", vehicle_states=["ready"], profile=active())
        session = {
            "date": "2026-07-22",
            "label": "placeholder",
            "captures": [
                {"rx": "0x7EC", "pid": "scan 21 01-FF", "scan_results": {"rejected": "x"}}
            ],
        }
        j.append_session(session)
        written = j.reconcile()
        sess = capture_io.load_capture_file(written)["sessions"][0]
        assert sess["label"] == "Scan"
        assert sess["vehicle_states"] == ["ready"]
        assert sess["captures"][0]["pid"] == "scan 21 01-FF"


class TestOneSessionPerRecording:
    def test_a_recording_past_midnight_is_one_session(self, tmp_path):
        # An offset has no end of day: the journal reconciles into one session, filed under
        # the UTC date of its start.
        j = CaptureJournal.open(tmp_path, label="overnight drive", profile=active())
        start = j.clock.start_ms / 1000
        j.append("0x7EC", "2101", "6101AA", start + 1)
        j.append("0x7EC", "2101", "6101BB", start + 86_400 + 3)
        written = j.reconcile()
        assert written is not None and not j.path.exists()
        assert written.name == f"{j.clock.header()['date']}.json"
        (sess,) = capture_io.load_capture_file(written)["sessions"]
        assert [c["t_ms"] for c in sess["captures"]] == [1000, 86_403_000]

    def test_recovery_keeps_the_recordings_own_start(self, tmp_path):
        j = CaptureJournal.open(tmp_path, label="L", notes="orig", profile=active())
        j.append("0x7EC", "2101", "6101")
        j._close_fh()
        written = recover(j.path, profile=active())
        assert written is not None
        sess = capture_io.load_capture_file(written)["sessions"][0]
        assert sess["start"] == j.clock.header()["start"]
        assert "[recovered]" in sess["notes"]


def _v1_journal(tmp_path, records):
    """A journal an older canair left: version 1, local dates and times on each record."""
    jdir = tmp_path / ".journal"
    jdir.mkdir(parents=True, exist_ok=True)
    path = jdir / "20200101T000000000000-1.jsonl"
    meta = {"v": 1, "type": "meta", "date": "2026-07-22", "label": "old", "vehicle_states": []}
    path.write_text("".join(json.dumps(r) + "\n" for r in [meta, *records]))
    return path


class TestVersionOneJournal:
    def test_a_version_1_journal_recovers_as_legacy_sessions_per_day(self, tmp_path):
        path = _v1_journal(
            tmp_path,
            [
                {
                    "type": "capture",
                    "rx": "0x7EC",
                    "pid": "2101",
                    "payload": "AA",
                    "date": "2026-07-22",
                    "time": "23:59:58.100",
                },
                {
                    "type": "capture",
                    "rx": "0x7EC",
                    "pid": "2101",
                    "payload": "BB",
                    "date": "2026-07-23",
                    "time": "00:00:03.200",
                },
            ],
        )
        recover(path, profile=active())
        s22 = capture_io.load_capture_file(tmp_path / "2026-07-22.json")["sessions"][0]
        s23 = capture_io.load_capture_file(tmp_path / "2026-07-23.json")["sessions"][0]
        assert "start" not in s22 and s22["captures"][0]["time"] == "23:59:58.100"
        assert s23["date"] == "2026-07-23" and s23["captures"][0]["time"] == "00:00:03.200"


class TestContextManager:
    def test_clean_exit_reconciles(self, tmp_path):
        with CaptureJournal.open(tmp_path, label="ctx", profile=active()) as j:
            j.append("0x7EC", "2101", "6101")
            path = j.path
        assert not path.exists()
        assert _read_capture_file(tmp_path)["sessions"][0]["label"] == "ctx"

    def test_exception_leaves_journal(self, tmp_path):
        try:
            with CaptureJournal.open(tmp_path, label="ctx", profile=active()) as j:
                j.append("0x7EC", "2101", "6101")
                path = j.path
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        assert path.exists()  # preserved for recovery
        assert not list(tmp_path.glob("*.json"))  # not saved yet


class TestTruncatedLine:
    def test_truncated_final_line_tolerated(self, tmp_path):
        j = CaptureJournal.open(tmp_path, label="L", profile=active())
        j.append("0x7EC", "2101", "6101AA")
        j._close_fh()
        # Simulate a kill mid-write: append a partial JSON line.
        with open(j.path, "a") as f:
            f.write('{"type": "capture", "rx": "0x7E')
        written = reconcile_file(j.path, profile=active())
        caps = capture_io.load_capture_file(written)["sessions"][0]["captures"]
        assert [c["payload"] for c in caps] == ["6101AA"]


class TestOrphanRecovery:
    def test_list_orphans(self, tmp_path):
        assert list_orphans(tmp_path) == []
        j = CaptureJournal.open(tmp_path, label="L", profile=active())
        j.append("0x7EC", "2101", "6101")
        j._close_fh()
        orphans = list_orphans(tmp_path)
        assert orphans == [j.path]

    def test_recover_tags_notes_and_saves(self, tmp_path):
        j = CaptureJournal.open(tmp_path, label="L", notes="orig", profile=active())
        j.append("0x7EC", "2101", "6101")
        j._close_fh()
        written = recover(j.path, profile=active())
        assert written is not None
        assert not j.path.exists()
        sess = capture_io.load_capture_file(written)["sessions"][0]
        assert "[recovered]" in sess["notes"]
        assert "orig" in sess["notes"]

    def test_discard_deletes_without_saving(self, tmp_path):
        j = CaptureJournal.open(tmp_path, label="L", profile=active())
        j.append("0x7EC", "2101", "6101")
        j._close_fh()
        assert recover(j.path, discard=True, profile=active()) is None
        assert not j.path.exists()
        assert not list(tmp_path.glob("*.json"))

    def test_recovery_infers_the_states_a_dead_writer_never_wrote(self, tmp_path):
        j = CaptureJournal.open(tmp_path, label="L", profile=active())
        j.append("0x7EC", "2101", BMS_2101_CHARGING)
        j._close_fh()
        written = recover(j.path, profile=active())
        assert written is not None
        sess = capture_io.load_capture_file(written)["sessions"][0]
        assert "CHARGING" in sess["vehicle_states"]

    def test_recovery_keeps_the_journaled_states(self, tmp_path):
        j = CaptureJournal.open(tmp_path, label="L", vehicle_states=["READY"], profile=active())
        j.append("0x7EC", "2101", BMS_2101_CHARGING)
        j._close_fh()
        sess = capture_io.load_capture_file(recover(j.path, profile=active()))["sessions"][0]
        assert sess["vehicle_states"] == ["READY"]

    def test_a_clean_reconcile_infers_no_states(self, tmp_path):
        j = CaptureJournal.open(tmp_path, label="L", profile=active())
        j.append("0x7EC", "2101", BMS_2101_CHARGING)
        sess = capture_io.load_capture_file(j.reconcile())["sessions"][0]
        assert "vehicle_states" not in sess


class TestBuildSessionFromRecords:
    def test_default_label_when_missing(self):
        recs = [{"type": "capture", "rx": "0x7EC", "pid": "2101", "payload": "6101"}]
        sessions = build_session_from_records(recs, profile=active())
        assert len(sessions) == 1
        assert sessions[0]["label"] == "Recovered session"

    def test_legacy_ecu_key_still_reconciles(self):
        # A journal written before the ecu→rx rename still reconciles: the
        # reconcile read falls back to the legacy `ecu` key.
        recs = [{"type": "capture", "ecu": "0x7EC", "pid": "2101", "payload": "6101"}]
        sessions = build_session_from_records(recs, profile=active())
        assert len(sessions) == 1
        assert sessions[0]["captures"][0]["rx"] == "0x7EC"

    def test_none_when_no_payloads(self):
        recs = [{"type": "meta", "label": "L"}]
        assert build_session_from_records(recs, profile=active()) == []

    def test_non_answer_alone_is_a_session(self):
        # A probe whose only result is a refusal still records that refusal.
        recs = [
            {"type": "meta", "label": "probe", "date": "2026-11-01"},
            {
                "type": "response",
                "rx": "0x7A8",
                "pid": "24B004",
                "response": "NRC 0x11 (serviceNotSupported)",
            },
        ]
        (session,) = build_session_from_records(recs, profile=active())
        assert session["date"] == "2026-11-01"
        assert session["captures"] == [
            {"rx": "0x7A8", "pid": "24B004", "response": "NRC 0x11 (serviceNotSupported)"}
        ]

    def test_non_answers_follow_payloads_untimed_and_undeduplicated(self):
        refusal = {
            "type": "response",
            "rx": "0x7A8",
            "pid": "190A",
            "response": "NRC 0x12 (subFunctionNotSupported)",
            "date": "2026-11-01",
        }
        recs = [
            {"type": "meta", "label": "probe", "keep_mode": "changes"},
            refusal,
            {
                "type": "capture",
                "rx": "0x7A8",
                "pid": "1902FF",
                "payload": "590209",
                "date": "2026-11-01",
                "time": "23:07:01.000",
            },
            refusal,
        ]
        (session,) = build_session_from_records(recs, profile=active())
        caps = session["captures"]
        assert [c["pid"] for c in caps] == ["1902FF", "190A", "190A"]
        assert all("time" not in c for c in caps[1:])
        assert caps[1]["response"] == "NRC 0x12 (subFunctionNotSupported)"

    def test_non_answer_lands_on_its_own_date(self):
        recs = [
            {"type": "meta", "label": "overnight"},
            {
                "type": "capture",
                "rx": "0x7EC",
                "pid": "2101",
                "payload": "6101AA",
                "date": "2026-07-22",
                "time": "23:59:58.100",
            },
            {
                "type": "response",
                "rx": "0x7EC",
                "pid": "0101",
                "response": "No response from ECU (NO DATA)",
                "date": "2026-07-23",
            },
        ]
        by_date = {s["date"]: s for s in build_session_from_records(recs, profile=active())}
        assert [c["pid"] for c in by_date["2026-07-22"]["captures"]] == ["2101"]
        assert [c["pid"] for c in by_date["2026-07-23"]["captures"]] == ["0101"]

    def test_append_response_round_trips_through_reconcile(self, tmp_path):
        j = CaptureJournal.open(tmp_path, label="probe", profile=active())
        j.append_response("0x7A8", "24B004", "NRC 0x11 (serviceNotSupported)")
        j.reconcile()
        sess = _read_capture_file(tmp_path)["sessions"][0]
        assert sess["captures"][0]["response"] == "NRC 0x11 (serviceNotSupported)"
        assert "time" not in sess["captures"][0]

    def test_splits_sessions_by_capture_date(self):
        # A journal spanning midnight must reconcile into one session per
        # calendar day, each carrying its own date + the shared metadata.
        recs = [
            {"type": "meta", "label": "overnight", "vehicle_states": ["driving"]},
            {
                "type": "capture",
                "rx": "0x7EC",
                "pid": "2101",
                "payload": "6101AA",
                "date": "2026-07-22",
                "time": "23:59:58.100",
            },
            {
                "type": "capture",
                "rx": "0x7EC",
                "pid": "2101",
                "payload": "6101BB",
                "date": "2026-07-23",
                "time": "00:00:03.200",
            },
        ]
        sessions = build_session_from_records(recs, profile=active())
        assert len(sessions) == 2
        by_date = {s["date"]: s for s in sessions}
        assert set(by_date) == {"2026-07-22", "2026-07-23"}
        for s in sessions:
            assert s["label"] == "overnight"
            assert s["vehicle_states"] == ["driving"]
        assert by_date["2026-07-22"]["captures"][0]["payload"] == "6101AA"
        assert by_date["2026-07-22"]["captures"][0]["time"] == "23:59:58.100"
        assert by_date["2026-07-23"]["captures"][0]["payload"] == "6101BB"

    def test_record_date_falls_back_to_meta_date(self):
        # Older/partial journals without per-record dates use the meta date.
        recs = [
            {"type": "meta", "label": "L", "date": "2026-01-05"},
            {
                "type": "capture",
                "rx": "0x7EC",
                "pid": "2101",
                "payload": "6101",
                "time": "08:00:00",
            },
        ]
        sessions = build_session_from_records(recs, profile=active())
        assert len(sessions) == 1
        assert sessions[0]["date"] == "2026-01-05"


class TestRecoverCommand:
    def test_cmd_recover_no_orphans(self, tmp_path, capsys):
        from canair.cli.commands.captures.maint import cmd_recover

        rc = cmd_recover(tmp_path)
        assert rc == 0
        assert "No orphaned" in capsys.readouterr().out

    def test_cmd_recover_reconciles(self, tmp_path, capsys):
        from canair.cli.commands.captures.maint import cmd_recover

        j = CaptureJournal.open(tmp_path, label="L", profile=active())
        j.append("0x7EC", "2101", "6101")
        j._close_fh()
        rc = cmd_recover(tmp_path)
        assert rc == 0
        out = capsys.readouterr().out
        assert "Recovered 1 session" in out
        assert list(tmp_path.glob("*.json"))
        assert list_orphans(tmp_path) == []

    def test_cmd_recover_discard(self, tmp_path, capsys):
        from canair.cli.commands.captures.maint import cmd_recover

        j = CaptureJournal.open(tmp_path, label="L", profile=active())
        j.append("0x7EC", "2101", "6101")
        j._close_fh()
        rc = cmd_recover(tmp_path, discard=True)
        assert rc == 0
        assert "discarded" in capsys.readouterr().out
        assert list_orphans(tmp_path) == []
        assert not list(tmp_path.glob("*.json"))

    def test_orphan_notice(self, tmp_path, capsys):
        from canair.cli.commands.captures.maint import orphan_notice

        orphan_notice(tmp_path)
        captured = capsys.readouterr()
        assert captured.out == "" and captured.err == ""
        j = CaptureJournal.open(tmp_path, label="L", profile=active())
        j.append("0x7EC", "2101", "6101")
        j._close_fh()
        orphan_notice(tmp_path)
        captured = capsys.readouterr()
        assert captured.out == ""  # a note never shares stdout with a --json result
        assert captured.err.startswith("note: 1 orphaned capture journal")
