"""Counting the store without building a row (:func:`canair.captures.store.count_captures`).

The count must equal the rows :func:`~canair.captures.store.load_all_captures` returns, counted,
on every kind of store: folded repeats, duplicates, layers, variant tags and sensitive PIDs.
"""

from __future__ import annotations

import dataclasses
import json
from collections import Counter
from pathlib import Path

import pytest

from canair.captures import folding
from canair.captures import io as capture_io
from canair.captures import store as capture_store
from canair.captures import tags as capture_tags
from canair.captures.store import count_captures, load_all_captures
from canair.cli import profile_context
from canair.cli.profile_context import active
from canair.ecus.pids import clear_cache
from canair.privacy import sensitive
from canair.profile.model import Profile

ECUS = """\
BMS:
  tx_id: 0x7E4
  pids:
    "2101":
      status: live
    22F102:
      sensitive: true
      status: static
"""


@pytest.fixture
def prof(tmp_path, monkeypatch):
    """A profile with one ECU, a sensitive PID and an empty capture store, made active."""
    root = tmp_path / "kia-ev6-cv-ev"
    (root / "ecus").mkdir(parents=True)
    (root / "captures").mkdir()
    (root / "profile.yaml").write_text('car_model: "x"\ninit: "ATSP6;"\n')
    (root / "ecus" / "bms.yaml").write_text(ECUS)
    clear_cache()
    capture_store._noted_sensitive.clear()
    capture_tags._noted_untagged.clear()
    p = Profile(root.name, root)
    monkeypatch.setattr(profile_context, "_active", p)
    yield p
    clear_cache()


def _polls(pid: str, payloads: str, *, rx: str = "0x7EC", start_ms: int = 0) -> list[dict]:
    """One poll per character of ``payloads``, a second apart: equal neighbours fold on disk."""
    return [
        {"rx": rx, "pid": pid, "payload": f"61{c}{c}", "t_ms": start_ms + 1000 * i}
        for i, c in enumerate(payloads)
    ]


def _session(label: str, captures: list[dict], *, variant: str | None = None, **extra) -> dict:
    session: dict = {"date": "2026-01-01", "start": "2026-01-01T09:00:00.000Z", "label": label}
    if variant:
        session |= {"variant": variant, "attribution": {"variant": "selected"}}
    return session | extra | {"captures": captures}


def _write(path: Path, *sessions: dict) -> None:
    capture_io.dump_capture_file(path, {"sessions": list(sessions)})


def _counted_rows() -> Counter:
    rows = load_all_captures(profile=active())
    return Counter((str(r["ecu"]).upper(), str(r["pid"]).upper()) for r in rows)


def _assert_counts_the_rows() -> Counter:
    counts = count_captures(profile=active())
    assert counts == _counted_rows()
    return counts


def test_a_folded_run_counts_every_poll(prof):
    captures = _polls("2101", "AAAAB") + _polls("2102", "CCC", start_ms=500)
    _write(prof.captures_dir / "2026-01-01.json", _session("drive", captures))
    stored = capture_io.load_sessions(prof.captures_dir / "2026-01-01.json", folded=True)
    assert len(stored[0][1]["captures"]) < len(captures)  # the store did fold
    assert _assert_counts_the_rows() == {("BMS", "2101"): 5, ("BMS", "2102"): 3}


def test_no_row_is_built_and_no_repeat_expanded(prof, monkeypatch):
    _write(prof.captures_dir / "2026-01-01.json", _session("drive", _polls("2101", "AAAA")))

    def refuse(*_a, **_k):
        raise AssertionError("the count built rows")

    monkeypatch.setattr(capture_store, "flatten_session", refuse)
    monkeypatch.setattr(capture_store, "expand_captures", refuse)
    monkeypatch.setattr(capture_io, "expand_file", refuse)
    assert count_captures(profile=active()) == {("BMS", "2101"): 4}


def test_an_unknown_address_and_the_legacy_key_count_as_the_loader_names_them(prof):
    captures = [
        {"ecu": "0x7EC", "pid": "2101", "payload": "6101"},
        {"rx": "0x7FF", "pid": "22f190", "payload": "62F190"},
        {"pid": "2101", "notes": "no address"},
    ]
    _write(prof.captures_dir / "2026-01-01.json", _session("mixed", captures))
    counts = _assert_counts_the_rows()
    assert counts[("BMS", "2101")] == 1 and sum(counts.values()) == 3


def test_a_session_stored_twice_counts_once(prof):
    session = _session("drive", _polls("2101", "AAB"))
    _write(prof.captures_dir / "2026-01-01.json", session, session)
    _write(prof.captures_dir / "2026-01-02.json", session)
    assert _assert_counts_the_rows() == {("BMS", "2101"): 3}


def test_a_folded_and_an_unfolded_copy_are_one_session(prof):
    session = _session("drive", _polls("2101", "AAAB"))
    _write(prof.captures_dir / "2026-01-01.json", session)
    assert "repeat" in (prof.captures_dir / "2026-01-01.json").read_text()
    (prof.captures_dir / "2026-01-02.json").write_text(json.dumps({"sessions": [session]}))
    assert _assert_counts_the_rows() == {("BMS", "2101"): 4}


def test_an_edited_copy_in_the_overlay_supersedes_the_base(prof, tmp_path):
    overlay = tmp_path / "overlay"
    (overlay / "captures").mkdir(parents=True)
    base = _session("drive", _polls("2101", "AAB") + _polls("2102", "C", start_ms=9000))
    edited = {**base, "captures": base["captures"][:-1], "notes": "trimmed"}
    other = _session("other", _polls("2101", "D"))
    _write(prof.captures_dir / "2026-01-01.json", base, other)
    _write(overlay / "captures" / "2026-01-01.json", edited, other)
    profile_context._active = dataclasses.replace(prof, overlays=(overlay,))
    assert _assert_counts_the_rows() == {("BMS", "2101"): 4}


def test_the_variant_scope_and_the_tagged_copy_are_the_loaders(prof):
    (prof.root / "variants.yaml").write_text(
        "variants:\n  28kwh:\n    name: A\n  38kwh:\n    name: B\n"
    )
    _write(
        prof.captures_dir / "2026-01-01.json",
        _session("a", _polls("2101", "AA"), variant="28kwh"),
        _session("a", _polls("2101", "AA")),  # the untagged copy of the session above
        _session("b", _polls("2101", "BBB"), variant="38kwh"),
        _session("c", _polls("2101", "C")),
    )
    for variant, total in (("28kwh", 3), ("38kwh", 6), ("all", 6), ("untagged", 3), (None, 5)):
        profile_context._active = dataclasses.replace(prof, variant=variant)
        assert sum(_assert_counts_the_rows().values()) == total, variant


def test_a_sensitive_pid_is_left_out_and_noted_once(prof, capsys):
    (mask,) = sensitive.REDACTED_VALUES
    captures = [
        *_polls("22F102", "AAA"),
        {"rx": "0x7EC", "pid": "22F102", "response": mask, "notes": "redacted"},
        *_polls("2101", "BB", start_ms=500),
    ]
    _write(prof.captures_dir / "2026-01-01.json", _session("ids", captures))
    assert count_captures(profile=active()) == {("BMS", "22F102"): 1, ("BMS", "2101"): 2}
    count_captures(profile=active())
    assert capsys.readouterr().err.count("3 capture(s) of sensitive PIDs hidden") == 1
    assert _assert_counts_the_rows()[("BMS", "22F102")] == 1


@pytest.mark.parametrize(
    "bad",
    [
        {folding.MERGED_FIELD: 5},
        {folding.MERGED_FIELD: [1], folding.INLINE_FIELD: [1]},
    ],
)
def test_a_malformed_gap_list_names_the_file(prof, bad):
    row = {"rx": "0x7EC", "pid": "2101", "payload": "6101", "t_ms": 0, **bad}
    path = prof.captures_dir / "2026-01-01.json"
    path.write_text(json.dumps({"sessions": [_session("bad", [row])]}))
    with pytest.raises(folding.CaptureFormatError, match=r"2026-01-01\.json"):
        count_captures(profile=active())
