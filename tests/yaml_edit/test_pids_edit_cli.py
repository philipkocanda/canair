"""Tests for `canair pids` CLI orchestration (edit -> schema gate -> confirm)."""

import argparse

import pytest

from canair.cli.commands.pids import ecu_facts, entries, pid_settings, upsert
from canair.cli.commands.pids import parser as pids_parser
from canair.cli.commands.pids import research as research_cmd
from canair.core.edit_errors import EditError
from canair.yaml_edit.pids import PidsEditError


@pytest.fixture
def pids_dir(tmp_path):
    (tmp_path / "e.yaml").write_text(
        "TESTECU:\n  tx_id: 0x700\n  pids:\n    2101:\n      status: active\n      parameters: {}\n"
    )
    return tmp_path


def _status_args(pids_dir, **kw):
    return argparse.Namespace(
        ecu="TESTECU", pid="2101", status="draft", dir=pids_dir, no_validate=False, **kw
    )


def test_the_gate_commits_when_the_schema_check_passes(pids_dir, monkeypatch):
    fp = pids_dir / "e.yaml"
    monkeypatch.setattr(
        "canair.yaml_edit.ecufile.validate_pids_file", lambda p, *a, **__: (True, "")
    )
    assert pid_settings.cmd_set_pid_status(_status_args(pids_dir)) == 0
    assert "status: draft" in fp.read_text()


def test_the_gate_rolls_back_when_the_schema_check_fails(pids_dir, monkeypatch):
    fp = pids_dir / "e.yaml"
    original = fp.read_text()
    monkeypatch.setattr(
        "canair.yaml_edit.ecufile.validate_pids_file", lambda p, *a, **__: (False, "  ERROR: bad")
    )
    with pytest.raises(PidsEditError, match="reverted"):
        pid_settings.cmd_set_pid_status(_status_args(pids_dir))
    assert fp.read_text() == original  # reverted


def test_the_gate_is_skipped_when_disabled(pids_dir, monkeypatch):
    def _boom(*_a):
        raise AssertionError("validator should not run with --no-validate")

    monkeypatch.setattr("canair.yaml_edit.ecufile.validate_pids_file", _boom)
    args = _status_args(pids_dir)
    args.no_validate = True
    assert pid_settings.cmd_set_pid_status(args) == 0
    assert "status: draft" in (pids_dir / "e.yaml").read_text()


class _Args:
    def __init__(self, **kw):
        self.ecu = "TESTECU"
        self.dir = None
        self.mode = self.target_address = self.source_address = None
        self.fc_id = self.rx_id = None
        self.no_validate = False
        self.__dict__.update(kw)


def test_set_addressing_writes_block(pids_dir):
    import canair.core.yaml_io as yaml_io

    rc = ecu_facts.cmd_set_addressing(
        _Args(dir=pids_dir, mode="normal_extended_11bit", target_address="0x12", rx_id="0x708")
    )
    assert rc == 0
    doc = yaml_io.safe_load((pids_dir / "e.yaml").read_text())
    assert doc["TESTECU"]["addressing"]["mode"] == "normal_extended_11bit"
    assert doc["TESTECU"]["addressing"]["target_address"] == 0x12
    assert doc["TESTECU"]["rx_id"] == 0x708


def test_set_addressing_requires_a_field(pids_dir):
    with pytest.raises(EditError, match="nothing to set"):
        ecu_facts.cmd_set_addressing(_Args(dir=pids_dir))


def test_set_addressing_bad_hex(pids_dir):
    with pytest.raises(EditError, match="fc-id"):
        ecu_facts.cmd_set_addressing(_Args(dir=pids_dir, fc_id="nothex"))


@pytest.fixture
def io_dir(tmp_path):
    (tmp_path / "e.yaml").write_text(
        "TESTECU:\n  tx_id: 0x745\n  iocontrol:\n    6900:\n      label: Mirrors\n"
        '      on: "30690001"\n      off: "30690000"\n'
    )
    return tmp_path


def _io_args(io_dir, **kw):
    fields = dict.fromkeys(
        (
            "label",
            "notes",
            "verified",
            "on",
            "off",
            "release",
            "enable_mask",
            "session",
            "session_mode",
            "hold",
        )
    )
    fields["status_param"] = None
    fields.update(kw)
    return _Args(dir=io_dir, did="6900", **fields)


def test_set_iocontrol_writes_only_the_given_fields(io_dir):
    import canair.core.yaml_io as yaml_io

    rc = ecu_facts.cmd_set_iocontrol(_io_args(io_dir, session_mode="0xc0", hold=False))
    assert rc == 0
    entry = yaml_io.safe_load((io_dir / "e.yaml").read_text())["TESTECU"]["iocontrol"][6900]
    assert entry["session_mode"] == "C0"
    assert entry["hold"] is False
    assert entry["label"] == "Mirrors"


def test_set_iocontrol_writes_a_quoted_release(io_dir):
    import canair.core.yaml_io as yaml_io

    assert ecu_facts.cmd_set_iocontrol(_io_args(io_dir, release="30690000")) == 0
    text = (io_dir / "e.yaml").read_text()
    assert 'release: "30690000"' in text
    entry = yaml_io.safe_load(text)["TESTECU"]["iocontrol"][6900]
    assert entry["release"] == "30690000"


def test_set_iocontrol_rejects_a_non_hex_release(io_dir):
    with pytest.raises(EditError, match="--release"):
        ecu_facts.cmd_set_iocontrol(_io_args(io_dir, release="off"))


def test_set_iocontrol_reports_a_notes_only_edit(io_dir, capsys):
    assert ecu_facts.cmd_set_iocontrol(_io_args(io_dir, notes="Folds both mirrors.")) == 0
    assert "iocontrol 6900 -> {notes set (3 words)}" in capsys.readouterr().out


def test_set_iocontrol_writes_a_quoted_enable_mask(io_dir):
    assert ecu_facts.cmd_set_iocontrol(_io_args(io_dir, enable_mask="80")) == 0
    assert 'enable_mask: "80"' in (io_dir / "e.yaml").read_text()
    with pytest.raises(EditError, match="--enable-mask"):
        ecu_facts.cmd_set_iocontrol(_io_args(io_dir, enable_mask="x"))


def test_set_iocontrol_rejects_a_non_hex_command(io_dir):
    with pytest.raises(EditError, match="--on"):
        ecu_facts.cmd_set_iocontrol(_io_args(io_dir, on="lock"))


def test_set_iocontrol_rolls_back_a_programming_session(io_dir):
    original = (io_dir / "e.yaml").read_text()
    with pytest.raises(EditError, match="reverted"):
        ecu_facts.cmd_set_iocontrol(_io_args(io_dir, session_mode="02"))
    assert (io_dir / "e.yaml").read_text() == original


def test_set_iocontrol_requires_a_field(io_dir):
    with pytest.raises(EditError, match="nothing to set"):
        ecu_facts.cmd_set_iocontrol(_io_args(io_dir))


class _RangeArgs:
    def __init__(self, ranges, **kw):
        self.ecu = "TESTECU"
        self.dir = None
        self.ranges = ranges
        self.no_validate = True  # skip the active-profile schema gate in unit tests
        self.__dict__.update(kw)


def test_set_iocontrol_ranges_writes_field(pids_dir):
    import canair.core.yaml_io as yaml_io

    rc = ecu_facts.cmd_set_iocontrol_ranges(_RangeArgs(["b000-bfff", "C000-C0FF"], dir=pids_dir))
    assert rc == 0
    doc = yaml_io.safe_load((pids_dir / "e.yaml").read_text())
    # Normalized to canonical upper hex.
    assert doc["TESTECU"]["iocontrol_scan_ranges"] == ["B000-BFFF", "C000-C0FF"]


def test_set_iocontrol_ranges_rejects_bad_range(pids_dir):

    with pytest.raises(EditError):
        ecu_facts.cmd_set_iocontrol_ranges(_RangeArgs(["not-a-range"], dir=pids_dir))


class _NotesArgs:
    def __init__(self, value, **kw):
        self.ecu = "TESTECU"
        self.pid = "2101"
        self.dir = None
        self.value = value
        self.no_validate = True  # skip the active-profile schema gate in unit tests
        self.__dict__.update(kw)


def test_set_pid_notes_writes_and_clears(pids_dir, capsys):
    import canair.core.yaml_io as yaml_io

    def notes():
        doc = yaml_io.safe_load((pids_dir / "e.yaml").read_text())
        return doc["TESTECU"]["pids"][2101].get("notes")

    assert pid_settings.cmd_set_pid_notes(_NotesArgs("Corrected by RE.", dir=pids_dir)) == 0
    assert notes() == "Corrected by RE."
    assert "notes set" in capsys.readouterr().out

    # Omitting the value (argparse nargs="?" -> None) clears the field.
    assert pid_settings.cmd_set_pid_notes(_NotesArgs(None, dir=pids_dir)) == 0
    assert notes() is None
    assert "notes cleared" in capsys.readouterr().out


def test_set_pid_notes_parses_optional_value():
    import argparse

    p = pids_parser.add_parser(argparse.ArgumentParser().add_subparsers())
    # VALUE is optional so the same verb both sets and clears.
    assert p.parse_args(["set-pid-notes", "BCM", "22C011"]).value is None
    assert p.parse_args(["set-pid-notes", "BCM", "22C011", "hi"]).value == "hi"


class _ResearchArgs:
    def __init__(self, **kw):
        self.ecu = "TESTECU"
        self.target = "2101"
        self.dir = None
        self.type = None
        self.index = None
        self.no_validate = True  # skip the active-profile schema gate in unit tests
        self.__dict__.update(kw)


@pytest.fixture
def research_pids_dir(tmp_path):
    (tmp_path / "e.yaml").write_text(
        "TESTECU:\n"
        "  tx_id: 0x700\n"
        "  pids:\n"
        "    2101:\n"
        "      status: active\n"
        "      parameters: {}\n"
        "  research:\n"
        "    - type: decode\n"
        '      target: "2101"\n'
        "      status: captured\n"
        "    - type: decode\n"
        '      target: "2101"\n'
        "      status: captured\n"
    )
    return tmp_path


def test_set_status_index_disambiguates(research_pids_dir):
    import canair.core.yaml_io as yaml_io

    args = _ResearchArgs(status="done", type="decode", index=1, dir=research_pids_dir)
    assert research_cmd.cmd_set_status(args) == 0
    doc = yaml_io.safe_load((research_pids_dir / "e.yaml").read_text())
    research = doc["TESTECU"]["research"]
    assert research[0]["status"] == "captured"
    assert research[1]["status"] == "done"


def test_set_status_ambiguous_without_index_exits(research_pids_dir):

    args = _ResearchArgs(status="done", type="decode", dir=research_pids_dir)
    with pytest.raises(EditError):
        research_cmd.cmd_set_status(args)


def test_rm_research_removes_selected_item(research_pids_dir):
    import canair.core.yaml_io as yaml_io

    args = _ResearchArgs(type="decode", index=0, dir=research_pids_dir)
    assert research_cmd.cmd_rm_research(args) == 0
    doc = yaml_io.safe_load((research_pids_dir / "e.yaml").read_text())
    assert len(doc["TESTECU"]["research"]) == 1


@pytest.mark.parametrize("field", ["notes", "result", "capture_protocol"])
def test_set_research_text_sets_and_clears(research_pids_dir, field):
    import canair.core.yaml_io as yaml_io

    def value(index):
        doc = yaml_io.safe_load((research_pids_dir / "e.yaml").read_text())
        return doc["TESTECU"]["research"][index].get(field)

    args = _ResearchArgs(
        value="Corrected.", research_field=field, type="decode", index=0, dir=research_pids_dir
    )
    assert research_cmd.cmd_set_research_text(args) == 0
    assert value(0) == "Corrected."

    args = _ResearchArgs(
        value=None, research_field=field, type="decode", index=0, dir=research_pids_dir
    )
    assert research_cmd.cmd_set_research_text(args) == 0
    assert value(0) is None


def test_research_verbs_parse_index_and_optional_value():
    import argparse

    p = pids_parser.add_parser(argparse.ArgumentParser().add_subparsers())
    a = p.parse_args(["set-status", "BCM", "2101", "done", "--type", "decode", "--index", "1"])
    assert a.index == 1
    b = p.parse_args(["rm-research", "BCM", "2101", "--index", "0"])
    assert b.index == 0
    # VALUE is optional on set-research-notes, same as set-pid-notes.
    c = p.parse_args(["set-research-notes", "BCM", "2101"])
    assert c.value is None
    d = p.parse_args(["set-research-notes", "BCM", "2101", "hi", "--index", "1"])
    assert d.value == "hi" and d.index == 1
    # VALUE is optional on set-research-result too.
    e = p.parse_args(["set-research-result", "BCM", "2101"])
    assert e.value is None
    f = p.parse_args(["set-research-result", "BCM", "2101", "yo", "--index", "1"])
    assert f.value == "yo" and f.index == 1
    # Each verb names the field it edits.
    g = p.parse_args(["set-research-capture-protocol", "BCM", "2101", "read it in READY"])
    assert (g.research_field, g.value) == ("capture_protocol", "read it in READY")
    assert c.research_field == "notes" and e.research_field == "result"


def _upsert_args(pids_dir, *flags):
    # Through the real parser, so the --send-to wiring is covered too.
    parser = argparse.ArgumentParser()
    pids_parser.add_parser(parser.add_subparsers())
    argv = ["pids", "upsert-param", "TESTECU", "2101", "POWER", "B10", "--dir", str(pids_dir)]
    return parser.parse_args([*argv, *flags])


def test_upsert_send_to_round_trips(pids_dir):
    import canair.core.yaml_io as yaml_io

    assert upsert.cmd_upsert_param(_upsert_args(pids_dir, "--send-to", "car/stream/power")) == 0
    doc = yaml_io.safe_load((pids_dir / "e.yaml").read_text())
    assert doc["TESTECU"]["pids"][2101]["parameters"]["POWER"]["send_to"] == "car/stream/power"


def test_upsert_reverts_an_invalid_send_to(pids_dir):
    fp = pids_dir / "e.yaml"
    original = fp.read_text()
    with pytest.raises(EditError, match="reverted"):
        upsert.cmd_upsert_param(_upsert_args(pids_dir, "--send-to", "car/#"))
    assert fp.read_text() == original


def test_upsert_without_an_expression_changes_only_the_given_fields(pids_dir):
    import canair.core.yaml_io as yaml_io

    assert upsert.cmd_upsert_param(_upsert_args(pids_dir, "--unit", "kW", "--verified")) == 0
    parser = argparse.ArgumentParser()
    pids_parser.add_parser(parser.add_subparsers())
    argv = ["pids", "upsert-param", "TESTECU", "2101", "POWER", "--clear", "unit"]
    assert upsert.cmd_upsert_param(parser.parse_args([*argv, "--dir", str(pids_dir)])) == 0
    doc = yaml_io.safe_load((pids_dir / "e.yaml").read_text())
    assert doc["TESTECU"]["pids"][2101]["parameters"]["POWER"] == {
        "expression": "B10",
        "verified": True,
    }


def test_rm_param_warns_about_an_actuator_status(pids_dir, capsys):
    fp = pids_dir / "e.yaml"
    fp.write_text(
        fp.read_text() + "  iocontrol:\n    BC01:\n      label: lamp\n      status_param: POWER\n"
    )
    assert upsert.cmd_upsert_param(_upsert_args(pids_dir)) == 0
    args = argparse.Namespace(
        ecu="TESTECU", pid="2101", name="POWER", dir=pids_dir, no_validate=True
    )
    assert entries.cmd_rm_param(args) == 0
    err = capsys.readouterr()
    out = err.out + err.err
    assert "BC01" in out and "status_param" in out
