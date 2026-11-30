"""Tests for capture variant tags: selection, stamping, scoping, merging and migration.

Plan: ``plans/2026-10-30-profile-variants-3-capture-tags.md``.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
from pathlib import Path

import pytest

from canair.captures import io as capture_io
from canair.cli import profile_context
from canair.cli.profile_context import active
from canair.dtc.log import log_file
from canair.profile.model import Profile, ProfileError
from canair.variants.selection import apply_variant, require_named_car
from canair.yaml_edit import variants as variants_edit

VARIANTS = "variants:\n  28kwh:\n    name: A\n  38kwh:\n    name: B\n"


def _session(label: str, *, variant: str | None = None, time: str = "09:00:00") -> dict:
    s: dict = {"date": "2026-01-01", "label": label}
    if variant:
        s["variant"] = variant
        s["attribution"] = {"variant": "selected"}
    s["captures"] = [{"rx": "0x7EC", "pid": "2101", "payload": "6101AA", "time": time}]
    return s


@pytest.fixture
def prof(tmp_path, monkeypatch):
    """A two-variant profile with an empty capture store, made active."""
    monkeypatch.delenv("CANAIR_VARIANT", raising=False)
    monkeypatch.setattr("canair.dtc.log.log_dir", lambda: tmp_path / "dtc_log")
    root = tmp_path / "kia-ev6-cv-ev"
    (root / "ecus").mkdir(parents=True)
    (root / "captures").mkdir()
    (root / "profile.yaml").write_text('car_model: "x"\ninit: "ATSP6;"\n')
    (root / "ecus" / "bms.yaml").write_text("BMS:\n  tx_id: 0x7E4\n")
    (root / "variants.yaml").write_text(VARIANTS)
    p = Profile(root.name, root)
    monkeypatch.setattr(profile_context, "_active", p)
    return p


def _select(prof: Profile, variant: str | None, source: str = "flag") -> Profile:
    chosen = dataclasses.replace(prof, variant=variant, variant_source=source if variant else None)
    profile_context._active = chosen
    return chosen


def _write(path: Path, *sessions: dict) -> Path:
    capture_io.dump_capture_file(path, {"sessions": list(sessions)})
    return path


class TestSelection:
    def test_flag_and_env(self, prof, monkeypatch):
        assert apply_variant(prof, "38KWH").variant == "38kwh"
        monkeypatch.setenv("CANAIR_VARIANT", "28kwh")
        chosen = apply_variant(prof)
        assert (chosen.variant, chosen.variant_source) == ("28kwh", "env")
        assert apply_variant(prof, "38kwh").variant_source == "flag"

    def test_nothing_selected(self, prof):
        assert apply_variant(prof).variant is None

    @pytest.mark.parametrize("scope", ["all", "untagged"])
    def test_scope_keywords(self, prof, scope):
        assert apply_variant(prof, scope).variant == scope

    def test_undeclared_variant_is_an_error_listing_the_valid_ones(self, prof):
        with pytest.raises(ProfileError, match="Declared: 28kwh, 38kwh"):
            apply_variant(prof, "64kwh")

    def test_profile_without_variants(self, prof):
        prof.variants_file.unlink()
        with pytest.raises(ProfileError, match="declares no variants"):
            apply_variant(prof, "28kwh")


class TestStamping:
    def test_save_session_tags_the_selected_variant(self, prof):
        from canair.captures.build import build_manual_session
        from canair.captures.save import save_session

        _select(prof, "38kwh")
        session = build_manual_session(
            [{"rx": "0x7EC", "pid": "2101", "payload": "6101", "time": "09:00:00"}], label="L"
        )
        path = save_session(session, profile=active())
        (saved,) = capture_io.load_capture_file(path)["sessions"]
        assert saved["variant"] == "38kwh"
        assert saved["attribution"] == {"variant": "selected"}
        assert list(saved)[-1] == "captures"

    @pytest.mark.parametrize("variant", [None, "all", "untagged"])
    def test_no_car_named_means_no_tag(self, prof, variant):
        from canair.captures.build import build_manual_session
        from canair.captures.save import save_session

        _select(prof, variant)
        path = save_session(
            build_manual_session([{"rx": "0x7EC", "pid": "2101"}], label="L"), profile=active()
        )
        (saved,) = capture_io.load_capture_file(path)["sessions"]
        assert "variant" not in saved

    def test_a_write_to_another_directory_is_not_tagged(self, prof, tmp_path):
        from canair.captures.build import build_manual_session
        from canair.captures.save import save_session

        _select(prof, "28kwh")
        other = tmp_path / "elsewhere"
        other.mkdir()
        path = save_session(
            build_manual_session([{"rx": "0x7EC", "pid": "2101"}], label="L"),
            other,
            profile=active(),
        )
        assert "variant" not in capture_io.load_capture_file(path)["sessions"][0]

    def test_a_recovered_journal_keeps_the_car_it_recorded(self, prof):
        from canair.captures.journal import CaptureJournal, recover

        _select(prof, "38kwh")
        journal = CaptureJournal.open(prof.captures_dir, label="drive", profile=active())
        journal.append("0x7EC", "2101", "6101AA")
        journal.flush()
        journal._close_fh()  # killed before reconcile
        _select(prof, "28kwh")  # a later run selects another car
        written = recover(journal.path, profile=active())
        assert written is not None
        (saved,) = capture_io.load_capture_file(written)["sessions"]
        assert saved["variant"] == "38kwh"


class TestScope:
    @pytest.fixture
    def store(self, prof):
        _write(
            prof.captures_dir / "2026-01-01.json",
            _session("a", variant="28kwh", time="09:00:00"),
            _session("b", variant="38kwh", time="10:00:00"),
            _session("c", time="11:00:00"),
        )
        return prof

    @pytest.mark.parametrize(
        ("scope", "labels"),
        [
            # No car named: every tagged session, but not the untagged one (whose car?).
            (None, {"a", "b"}),
            ("all", {"a", "b", "c"}),
            # A car named: its sessions, plus the untagged ones read as that car.
            ("28kwh", {"a", "c"}),
            ("untagged", {"c"}),
        ],
    )
    def test_load_all_captures_honours_the_scope(self, store, scope, labels):
        from canair.captures.store import load_all_captures

        _select(store, scope)
        rows = load_all_captures(profile=active())
        assert {r["session_label"] for r in rows} == labels
        assert {r["session_variant"] for r in rows} <= {"28kwh", "38kwh", ""}

    def test_a_single_variant_profile_reads_everything(self, store):
        from canair.captures.store import load_all_captures

        variants_edit.remove_variant("38kwh", profile=store)
        _select(store, None)
        assert len(load_all_captures(profile=active())) == 3

    def test_the_untagged_sessions_are_noted_once(self, store, capsys):
        from canair.captures import store as capture_store
        from canair.captures import tags as capture_tags

        capture_tags._noted_untagged.clear()
        _select(store, None)
        capture_store.load_all_captures(profile=active())
        capture_store.load_all_captures(profile=active())
        err = capsys.readouterr().err
        assert err.count("1 untagged capture session(s) left out") == 1

    def test_an_explicit_directory_is_never_scoped(self, store):
        from canair.captures.store import load_all_captures

        _select(store, "28kwh")
        assert len(load_all_captures(store.captures_dir, profile=active())) == 3


class TestTaggedCopyWins:
    def test_layered_read_keeps_the_tagged_copy(self, prof, tmp_path):
        from canair.captures.store import load_all_captures

        overlay = tmp_path / "overlay"
        (overlay / "captures").mkdir(parents=True)
        _write(prof.captures_dir / "2026-01-01.json", _session("a", variant="28kwh"))
        _write(overlay / "captures" / "2026-01-01.json", _session("a"))
        profile_context._active = dataclasses.replace(prof, overlays=(overlay,))
        (row,) = load_all_captures(profile=active())
        assert row["session_variant"] == "28kwh"

    def test_merge_driver_keeps_one_tagged_copy(self):
        from canair.captures.merge import merge_documents

        merged = merge_documents(
            {"sessions": []},
            {"sessions": [_session("a", variant="28kwh")]},
            {"sessions": [_session("a")]},
        )
        assert [s.get("variant") for s in merged["sessions"]] == ["28kwh"]

    def test_merge_driver_accepts_a_migration_on_one_side(self):
        from canair.captures.merge import merge_documents

        base = {"sessions": [_session("a")]}
        merged = merge_documents(base, {"sessions": [_session("a", variant="28kwh")]}, base)
        assert [s.get("variant") for s in merged["sessions"]] == ["28kwh"]

    def test_overlay_never_strips_an_upstream_tag(self):
        from canair.captures.merge import overlay

        result = overlay(
            {"sessions": [_session("a", variant="28kwh")]}, {"sessions": [_session("a")]}
        )
        assert result.doc is None

    def test_overlay_still_contributes_a_tag(self):
        from canair.captures.merge import overlay

        result = overlay(
            {"sessions": [_session("a")]}, {"sessions": [_session("a", variant="28kwh")]}
        )
        assert result.doc is not None
        assert result.doc["sessions"][0]["variant"] == "28kwh"
        assert [r.fields for r in result.replaced] == [["attribution", "variant"]]


class TestMigrateVariants:
    def _run(self, **kw):
        from canair.cli.commands.captures.migrate_variants import cmd_migrate_variants

        base = {"id": "28kwh", "date": None, "since": None, "until": None, "label": None}
        base.update(dry_run=False, json=True, dir=None)
        base.update(kw)
        return cmd_migrate_variants(argparse.Namespace(**base))

    def test_tags_only_untagged_sessions_in_scope(self, prof, capsys):
        path = _write(
            prof.captures_dir / "2026-01-01.json",
            _session("commute"),
            _session("trip", variant="38kwh"),
            _session("other"),
        )
        assert self._run(label="comm") == 0
        assert json.loads(capsys.readouterr().out)["sessions"] == 1
        sessions = capture_io.load_capture_file(path)["sessions"]
        assert [s.get("variant") for s in sessions] == ["28kwh", "38kwh", None]
        assert sessions[0]["attribution"] == {"variant": "migrated"}
        assert sessions[1]["attribution"] == {"variant": "selected"}

    def test_dry_run_and_idempotence(self, prof, capsys):
        path = _write(prof.captures_dir / "2026-01-01.json", _session("a"))
        before = path.read_text()
        self._run(dry_run=True)
        assert path.read_text() == before
        self._run()
        capsys.readouterr()
        self._run()
        assert json.loads(capsys.readouterr().out)["sessions"] == 0  # nothing left to tag
        assert capture_io.load_capture_file(path)["sessions"][0]["variant"] == "28kwh"

    def test_an_undeclared_variant_is_refused(self, prof):
        assert self._run(id="64kwh") == 2


class TestSetVariant:
    def test_asserts_and_clears(self, prof):
        from canair.captures.session_edit import set_session_variant

        path = _write(prof.captures_dir / "2026-01-01.json", _session("a", variant="28kwh"))
        set_session_variant(path, 0, "38kwh")
        session = capture_io.load_capture_file(path)["sessions"][0]
        assert (session["variant"], session["attribution"]) == ("38kwh", {"variant": "asserted"})
        set_session_variant(path, 0, "")
        session = capture_io.load_capture_file(path)["sessions"][0]
        assert "variant" not in session and "attribution" not in session

    def test_an_undeclared_variant_is_refused(self, prof, capsys):
        from canair.captures.store import load_all_captures
        from canair.cli.commands.captures.session_fields import cmd_set_variant

        _write(prof.captures_dir / "2026-01-01.json", _session("a"))
        assert cmd_set_variant(load_all_captures(profile=active()), "64kwh", assume_yes=True) == 2


class TestImportsNameTheCar:
    def test_a_multi_variant_profile_needs_the_flag(self, prof, monkeypatch):
        with pytest.raises(ProfileError, match="--variant ID import uds"):
            require_named_car(prof, "import uds")
        monkeypatch.setenv("CANAIR_VARIANT", "28kwh")
        with pytest.raises(ProfileError):
            require_named_car(apply_variant(prof), "import uds")  # an env default is not enough
        assert require_named_car(_select(prof, "38kwh"), "import uds")[0] == "38kwh"

    def test_a_single_variant_profile_needs_nothing(self, prof):
        prof.variants_file.write_text("variants:\n  28kwh:\n    name: A\n")
        assert require_named_car(prof, "import uds")[0] is None


class TestRenameAndRemove:
    def test_rename_retags_history(self, prof):
        from canair.yaml_edit.variant_refs import find_references, rename_everywhere

        path = _write(
            prof.captures_dir / "2026-01-01.json", _session("a", variant="28kwh"), _session("b")
        )
        prof.can_dir.mkdir(parents=True)
        prof.can_index_file.write_text("logs:\n- file: x.asc\n  format: asc\n  variant: 28kwh\n")
        dtc_log = log_file(prof)
        dtc_log.parent.mkdir(parents=True, exist_ok=True)
        dtc_log.write_text("scans:\n- timestamp: t\n  variant: 28kwh\n")
        assert find_references(prof, "28kwh").total == 3
        _, written = rename_everywhere("28kwh", "28kwh-eu", prof)
        assert len(written) == 3
        assert capture_io.load_capture_file(path)["sessions"][0]["variant"] == "28kwh-eu"
        assert "variant: 28kwh-eu" in prof.can_index_file.read_text()
        assert "variant: 28kwh-eu" in dtc_log.read_text()
        assert "28kwh-eu" in prof.variants_file.read_text()
        assert find_references(prof, "28kwh").total == 0

    def test_remove_is_refused_while_referenced(self, prof):
        from canair.yaml_edit.variant_refs import remove_unreferenced
        from canair.yaml_edit.variants import VariantsEditError

        _write(prof.captures_dir / "2026-01-01.json", _session("a", variant="38kwh"))
        with pytest.raises(VariantsEditError, match="still used by 1 capture session"):
            remove_unreferenced("38kwh", prof)
        remove_unreferenced("28kwh", prof)
        assert "28kwh" not in prof.variants_file.read_text()


class TestValidation:
    def test_untagged_and_undeclared_tags_are_reported(self, prof):
        from canair.validation.variant_tags import variant_tag_report

        path = _write(
            prof.captures_dir / "2026-01-01.json",
            _session("a"),
            _session("b", variant="64kwh"),
            _session("c", variant="28kwh"),
        )
        report = variant_tag_report([path], prof)
        assert (report.warnings, report.failed) == (1, False)
        assert any("'64kwh', which the profile does not declare" in p for p in report.problems)
        assert (report.untagged, report.several_variants) == (1, True)

    def test_untagged_sessions_are_not_flagged_on_a_single_variant_profile(self, prof):
        from canair.validation.variant_tags import variant_tag_report

        variants_edit.remove_variant("38kwh", profile=prof)
        path = _write(prof.captures_dir / "2026-01-01.json", _session("a"))
        report = variant_tag_report([path], prof)
        assert (report.warnings, report.failed, report.several_variants) == (0, False, False)

    def test_the_untagged_ratchet(self, prof, capsys):
        from canair.cli.commands.validate.captures import run_captures
        from canair.validation.variant_tags import variant_tag_report

        path = _write(prof.captures_dir / "2026-01-01.json", _session("a"), _session("b"))
        assert not variant_tag_report([path], prof, max_untagged=2).failed
        assert variant_tag_report([path], prof, max_untagged=1).failed
        assert run_captures(max_untagged=1) == 1
        assert "exceeds the --max-untagged 1 baseline" in capsys.readouterr().err


def test_sessions_view_names_each_car(prof, capsys):
    from canair.captures.store import load_all_captures
    from canair.cli.commands.captures.sessions import cmd_sessions

    _write(prof.captures_dir / "2026-01-01.json", _session("a", variant="28kwh"), _session("b"))
    _select(prof, "all")
    cmd_sessions(load_all_captures(profile=active()))
    out = capsys.readouterr().out
    assert "28kwh" in out and "untagged" in out
    cmd_sessions(load_all_captures(profile=active()), as_json=True)
    assert [s["variant"] for s in json.loads(capsys.readouterr().out)] == ["28kwh", None]


def test_bundled_history_is_tagged_where_the_car_is_known():
    """Ioniq, Kona and XPeng captures came from one known car each; all are tagged."""
    from canair.profile.discovery import resolve_profile
    from canair.validation.variant_tags import variant_tag_findings
    from canair.variants import load_variants

    for name in ("hyundai-ioniq-ae-ev", "hyundai-kona-os-ev", "xpeng-g6-f30-ev"):
        prof = resolve_profile(name)
        files = capture_io.iter_capture_files(prof.captures_dir)
        untagged, undeclared = variant_tag_findings(files, set(load_variants(prof)))
        assert (untagged, dict(undeclared)) == (0, {}), name
