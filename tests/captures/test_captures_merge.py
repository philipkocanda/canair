"""Tests for the capture-file merge driver (canair.captures.merge + the
``canair captures merge-driver`` command).

Covers the pure 3-way union (disjoint appends, shared history, deletions, the
divergent-edit conflict guard, determinism/order-independence), the driver
command's file I/O + exit codes, and an end-to-end real ``git merge`` in a
temporary repo with the driver registered — reproducing the same-day
both-append conflict that motivated the feature.
"""

from __future__ import annotations

import json
import random
import subprocess
from pathlib import Path

import pytest

from canair.captures import io as capture_io
from canair.captures import merge as captures_merge
from canair.cli.commands.captures import merge_driver
from canair.variants import tags as variant_tags


def _session(label, time, *, date="2026-07-28", ecu="0x7EC", pid="2101", payload="6101AA"):
    return {
        "date": date,
        "label": label,
        "vehicle_states": ["ready", "parked"],
        "captures": [{"ecu": ecu, "pid": pid, "payload": payload, "time": time}],
    }


def _doc(*sessions):
    return {"sessions": list(sessions)}


# --------------------------------------------------------------------------
# Pure union function
# --------------------------------------------------------------------------


class TestMergeSessions:
    def test_disjoint_appends_are_unioned(self):
        shared = _session("shared", "10:00:00")
        base = _doc(shared)
        ours = _doc(shared, _session("ours-only", "12:00:00"))
        theirs = _doc(shared, _session("theirs-only", "11:00:00"))

        merged = captures_merge.merge_sessions(base, ours, theirs)

        labels = [s["label"] for s in merged]
        assert labels == ["shared", "theirs-only", "ours-only"]  # chronological

    def test_shared_history_not_duplicated(self):
        a = _session("a", "10:00:00")
        b = _session("b", "11:00:00")
        base = _doc(a)
        ours = _doc(a, b)
        theirs = _doc(a, b)  # both added the same session
        merged = captures_merge.merge_sessions(base, ours, theirs)
        assert [s["label"] for s in merged] == ["a", "b"]

    def test_deletion_on_one_side_unchanged_on_other_is_honoured(self):
        a = _session("a", "10:00:00")
        b = _session("b", "11:00:00")
        base = _doc(a, b)
        ours = _doc(a)  # we deleted b
        theirs = _doc(a, b)  # they left it untouched
        merged = captures_merge.merge_sessions(base, ours, theirs)
        assert [s["label"] for s in merged] == ["a"]

    def test_empty_base_two_new_files(self):
        base = _doc()
        ours = _doc(_session("x", "09:00:00"))
        theirs = _doc(_session("y", "08:00:00"))
        merged = captures_merge.merge_sessions(base, ours, theirs)
        assert [s["label"] for s in merged] == ["y", "x"]

    def test_divergent_edit_of_same_session_raises(self):
        a = _session("a", "10:00:00", payload="6101AA")
        base = _doc(a)
        ours = _doc(_session("a", "10:00:00", payload="6101BB"))  # edited
        theirs = _doc()  # deleted
        with pytest.raises(captures_merge.MergeConflict):
            captures_merge.merge_sessions(base, ours, theirs)

    def test_order_independent(self):
        base = _doc(_session("shared", "10:00:00"))
        o = _session("o", "12:00:00")
        t = _session("t", "11:00:00")
        ours = _doc(_session("shared", "10:00:00"), o)
        theirs = _doc(_session("shared", "10:00:00"), t)
        ab = captures_merge.merge_sessions(base, ours, theirs)
        ba = captures_merge.merge_sessions(base, theirs, ours)
        assert ab == ba

    def test_tolerates_missing_sessions_key(self):
        assert captures_merge.merge_sessions({}, {}, {}) == []


# --------------------------------------------------------------------------
# Contribute overlay (order-preserving, never deletes, no-op detectable)
# --------------------------------------------------------------------------


class TestOverlayDocuments:
    def test_nothing_new_returns_none(self):
        # The `canair contribute` no-op case: the caller must be able to tell
        # "adds nothing" so it can leave the upstream file's bytes untouched.
        doc = _doc(_session("a", "10:00:00"), _session("b", "11:00:00"))
        assert captures_merge.overlay_documents(doc, doc) is None

    def test_source_subset_of_upstream_returns_none(self):
        a, b = _session("a", "10:00:00"), _session("b", "11:00:00")
        assert captures_merge.overlay_documents(_doc(a, b), _doc(a)) is None

    def test_preserves_upstream_order_and_appends_new(self):
        # Upstream order is NOT the canonical sort order (labels descend, and
        # untimed sessions would sort by label) — it must survive verbatim.
        first = _session("zzz", "")
        second = _session("aaa", "")
        new = _session("mmm", "")
        merged = captures_merge.overlay_documents(_doc(first, second), _doc(second, new))
        assert merged is not None
        assert [s["label"] for s in merged["sessions"]] == ["zzz", "aaa", "mmm"]

    def test_never_drops_an_upstream_session(self):
        # A source that is merely *behind* upstream must not propose a deletion.
        upstream = _doc(_session("upstream-only", "10:00:00"))
        source = _doc(_session("source-only", "11:00:00"))
        merged = captures_merge.overlay_documents(upstream, source)
        assert merged is not None
        assert [s["label"] for s in merged["sessions"]] == ["upstream-only", "source-only"]

    def test_preserves_other_top_level_keys(self):
        merged = captures_merge.overlay_documents(
            {"schema": 2, "sessions": []}, _doc(_session("new", "10:00:00"))
        )
        assert merged is not None
        assert merged["schema"] == 2

    def test_tolerates_missing_sessions_key(self):
        assert captures_merge.overlay_documents({}, {}) is None
        merged = captures_merge.overlay_documents({}, _doc(_session("new", "10:00:00")))
        assert merged is not None
        assert [s["label"] for s in merged["sessions"]] == ["new"]


# --------------------------------------------------------------------------
# Driver command: file I/O + exit codes
# --------------------------------------------------------------------------


class TestDriverCommand:
    def _write(self, path: Path, doc) -> None:
        capture_io.dump_capture_file(path, doc)

    def test_run_driver_writes_union_and_returns_zero(self, tmp_path):
        base = tmp_path / "base.json"
        ours = tmp_path / "ours.json"
        theirs = tmp_path / "theirs.json"
        shared = _session("shared", "10:00:00")
        self._write(base, _doc(shared))
        self._write(ours, _doc(shared, _session("ours", "12:00:00")))
        self._write(theirs, _doc(shared, _session("theirs", "11:00:00")))

        rc = merge_driver._run_driver(str(base), str(ours), str(theirs), "captures/x.json")
        assert rc == 0
        result = json.loads(ours.read_text())
        assert [s["label"] for s in result["sessions"]] == ["shared", "theirs", "ours"]

    def test_run_driver_conflict_returns_nonzero_and_leaves_ours(self, tmp_path):
        base = tmp_path / "base.json"
        ours = tmp_path / "ours.json"
        theirs = tmp_path / "theirs.json"
        a = _session("a", "10:00:00", payload="6101AA")
        self._write(base, _doc(a))
        self._write(ours, _doc(_session("a", "10:00:00", payload="6101BB")))
        self._write(theirs, _doc())

        rc = merge_driver._run_driver(str(base), str(ours), str(theirs))
        assert rc != 0
        # git writes no markers for a driver's failure, so the driver leaves them itself
        assert "<<<<<<<" in ours.read_text()
        assert ">>>>>>>" in ours.read_text()

    def test_run_driver_unreadable_input_returns_nonzero(self, tmp_path):
        base = tmp_path / "base.json"
        ours = tmp_path / "ours.json"
        theirs = tmp_path / "theirs.json"
        base.write_text("{ not json")
        self._write(ours, _doc())
        self._write(theirs, _doc())
        assert merge_driver._run_driver(str(base), str(ours), str(theirs)) != 0

    @pytest.mark.parametrize("empty", ["", "\n"])
    def test_run_driver_empty_base_unions_both_sides(self, tmp_path, empty):
        # Both sides added the file: git hands the driver an empty ancestor.
        base = tmp_path / "base.json"
        ours = tmp_path / "ours.json"
        theirs = tmp_path / "theirs.json"
        base.write_text(empty)
        self._write(ours, _doc(_session("ours", "12:00:00")))
        self._write(theirs, _doc(_session("theirs", "11:00:00")))

        assert merge_driver._run_driver(str(base), str(ours), str(theirs)) == 0
        result = json.loads(ours.read_text())
        assert [s["label"] for s in result["sessions"]] == ["theirs", "ours"]

    def test_output_is_byte_identical_to_save_format(self, tmp_path):
        # Merged file must be indistinguishable from a normally-written one.
        base = tmp_path / "base.json"
        ours = tmp_path / "ours.json"
        theirs = tmp_path / "theirs.json"
        shared = _session("shared", "10:00:00")
        merged_doc = _doc(shared, _session("theirs", "11:00:00"), _session("ours", "12:00:00"))
        self._write(base, _doc(shared))
        self._write(ours, _doc(shared, _session("ours", "12:00:00")))
        self._write(theirs, _doc(shared, _session("theirs", "11:00:00")))
        merge_driver._run_driver(str(base), str(ours), str(theirs))

        expected = tmp_path / "expected.json"
        capture_io.dump_capture_file(expected, merged_doc)
        assert ours.read_text() == expected.read_text()


# --------------------------------------------------------------------------
# End-to-end: a real git merge with the driver registered
# --------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)


@pytest.fixture()
def git_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "you@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")
    return repo


class TestGitMergeIntegration:
    def _register_driver(self, repo: Path) -> None:
        # Point the driver at this test's interpreter so no install of `canair`
        # on PATH is needed inside the temp repo.
        import sys

        driver = f'"{sys.executable}" -m canair.cli captures merge-driver %O %A %B %P'
        _git(repo, "config", "merge.canair-captures.name", "canair session-union merge")
        _git(repo, "config", "merge.canair-captures.driver", driver)

    def _commit_file(self, repo: Path, rel: str, doc) -> None:
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        capture_io.dump_capture_file(path, doc)
        _git(repo, "add", rel)

    def test_same_day_both_append_merges_cleanly(self, git_repo, monkeypatch):
        repo = git_repo
        rel = "profiles/p/captures/2026-07-28.json"

        (repo / ".gitattributes").write_text(
            f"{rel} merge=canair-captures\n".replace("2026-07-28.json", "*.json")
        )
        _git(repo, "add", ".gitattributes")
        self._commit_file(repo, rel, _doc(_session("shared", "10:00:00")))
        _git(repo, "commit", "-qm", "base")

        # Branch A appends one session.
        _git(repo, "checkout", "-qb", "machine-a")
        self._commit_file(
            repo, rel, _doc(_session("shared", "10:00:00"), _session("a", "12:00:00"))
        )
        _git(repo, "commit", "-qm", "machine a append")

        # Branch B appends a different session.
        _git(repo, "checkout", "-q", "master") if _has_branch(repo, "master") else _git(
            repo, "checkout", "-q", "main"
        )
        _git(repo, "checkout", "-qb", "machine-b")
        self._commit_file(
            repo, rel, _doc(_session("shared", "10:00:00"), _session("b", "11:00:00"))
        )
        _git(repo, "commit", "-qm", "machine b append")

        # Register the driver and merge A into B.
        self._register_driver(repo)
        merge = subprocess.run(
            ["git", "merge", "machine-a", "-m", "merge"],
            cwd=repo,
            capture_output=True,
            text=True,
        )
        assert merge.returncode == 0, merge.stderr + merge.stdout

        result = json.loads((repo / rel).read_text())
        assert [s["label"] for s in result["sessions"]] == ["shared", "b", "a"]

    def test_both_add_the_same_file_merges_cleanly(self, git_repo):
        # Add/add: neither branch has the file in the merge base, so git gives the
        # driver an empty ancestor.
        repo = git_repo
        rel = "profiles/p/captures/2026-07-28.json"
        (repo / ".gitattributes").write_text("profiles/*/captures/*.json merge=canair-captures\n")
        _git(repo, "add", ".gitattributes")
        _git(repo, "commit", "-qm", "base")
        base_branch = "main" if _has_branch(repo, "main") else "master"

        _git(repo, "checkout", "-qb", "machine-a")
        self._commit_file(repo, rel, _doc(_session("a", "12:00:00")))
        _git(repo, "commit", "-qm", "machine a")
        _git(repo, "checkout", "-q", base_branch)
        _git(repo, "checkout", "-qb", "machine-b")
        self._commit_file(repo, rel, _doc(_session("b", "11:00:00")))
        _git(repo, "commit", "-qm", "machine b")

        self._register_driver(repo)
        merge = subprocess.run(
            ["git", "merge", "machine-a", "-m", "merge"],
            cwd=repo,
            capture_output=True,
            text=True,
        )
        assert merge.returncode == 0, merge.stderr + merge.stdout
        result = json.loads((repo / rel).read_text())
        assert [s["label"] for s in result["sessions"]] == ["b", "a"]

    def test_without_driver_conflicts(self, git_repo):
        # Sanity: prove the conflict is real when the driver is NOT registered
        # (so the driver's value is demonstrable, not assumed).
        repo = git_repo
        rel = "profiles/p/captures/2026-07-28.json"
        self._commit_file(repo, rel, _doc(_session("shared", "10:00:00")))
        _git(repo, "commit", "-qm", "base")
        _git(repo, "checkout", "-qb", "a")
        self._commit_file(
            repo, rel, _doc(_session("shared", "10:00:00"), _session("a", "12:00:00"))
        )
        _git(repo, "commit", "-qm", "a")
        base_branch = "main" if _has_branch(repo, "main") else "master"
        _git(repo, "checkout", "-q", base_branch)
        _git(repo, "checkout", "-qb", "b")
        self._commit_file(
            repo, rel, _doc(_session("shared", "10:00:00"), _session("b", "11:00:00"))
        )
        _git(repo, "commit", "-qm", "b")
        merge = subprocess.run(
            ["git", "merge", "a", "-m", "merge"], cwd=repo, capture_output=True, text=True
        )
        assert merge.returncode != 0  # conflicts without the driver


def _has_branch(repo: Path, name: str) -> bool:
    out = subprocess.run(
        ["git", "branch", "--list", name], cwd=repo, capture_output=True, text=True
    )
    return bool(out.stdout.strip())


class TestMergeEdges:
    def test_both_sides_deleting_the_same_session_is_not_a_conflict(self):
        a, b = _session("a", "10:00:00"), _session("b", "11:00:00")
        merged = captures_merge.merge_documents(_doc(a, b), _doc(b), _doc(b))
        assert [s["label"] for s in merged["sessions"]] == ["b"]

    def test_sessions_tied_on_date_label_and_time_merge_in_one_order(self):
        x = _session("same", "10:00:00", payload="6101AA")
        y = _session("same", "10:00:00", payload="6101BB")
        forward = captures_merge.merge_documents(_doc(), _doc(x), _doc(y))
        backward = captures_merge.merge_documents(_doc(), _doc(y), _doc(x))
        assert forward == backward


def _utc_session(label, start, t_ms, *, notes=None):
    session = {
        "date": start[:10],
        "start": start,
        "label": label,
        "captures": [{"rx": "0x7EC", "pid": "2101", "payload": "6101AA", "t_ms": t_ms}],
    }
    if notes:
        session["notes"] = notes
    return session


class TestUtcSessionIdentity:
    def test_the_anchor_is_the_start_and_the_first_offset(self):
        a = _utc_session("drive", "2026-07-28T10:00:00.000Z", 5)
        assert "2026-07-28T10:00:00.000Z+5" in captures_merge.session_anchor(a)
        assert captures_merge.session_anchor(a) == captures_merge.session_anchor(
            {**a, "notes": "edited"}
        )
        other = _utc_session("drive", "2026-07-28T10:00:00.001Z", 5)
        assert captures_merge.session_anchor(a) != captures_merge.session_anchor(other)

    def test_a_legacy_copy_and_a_utc_copy_do_not_pair(self):
        legacy = _session("drive", "12:00:00.005")
        utc = _utc_session("drive", "2026-07-28T10:00:00.000Z", 5)
        assert captures_merge.session_anchor(legacy) != captures_merge.session_anchor(utc)

    def test_an_edited_utc_session_replaces_its_original(self):
        upstream = _doc(_utc_session("drive", "2026-07-28T10:00:00.000Z", 0))
        source = _doc(_utc_session("drive", "2026-07-28T10:00:00.000Z", 0, notes="fixed"))
        result = captures_merge.overlay(upstream, source)
        assert result.added == 0 and [r.fields for r in result.replaced] == [["notes"]]

    def test_merged_utc_sessions_sort_by_their_first_instant(self):
        late = _utc_session("late", "2026-07-28T09:00:00.000Z", 7_200_000)  # 11:00
        early = _utc_session("early", "2026-07-28T10:00:00.000Z", 0)
        merged = captures_merge.merge_sessions(_doc(), _doc(late), _doc(early))
        assert [s["label"] for s in merged] == ["early", "late"]


# --------------------------------------------------------------------------
# The sessions a layered read keeps
# --------------------------------------------------------------------------


def _keep_by_content_alone(stored):
    """What a read keeps when every session is compared by content: the oracle."""
    digest, anchor = captures_merge.session_digest, captures_merge.session_anchor
    strip, variant = variant_tags.strip_tag, variant_tags.session_variant
    sessions = [session for _li, _f, _s, session in stored]
    superseded = set()
    for n, (li, _f, _s, session) in enumerate(stored):
        own = [s for (lj, _f2, _s2, s) in stored if lj == li]
        if sum(anchor(s) == anchor(session) for s in own) != 1 or anchor(session) is None:
            continue
        for lj in {lj for lj, *_rest in stored if lj > li}:
            later = [s for (lk, _f2, _s2, s) in stored if lk == lj and anchor(s) == anchor(session)]
            if len(later) == 1 and digest(later[0]) != digest(session):
                superseded.add(n)
    tagged: dict[bytes, int] = {}
    for n, session in enumerate(sessions):
        if variant(session):
            tagged.setdefault(digest(strip(session)), n)
    twins = {
        n: tagged[digest(s)]
        for n, s in enumerate(sessions)
        if variant(s) is None and digest(s) in tagged
    }
    dropped = (superseded - set(twins.values())) | set(twins)
    kept, seen = [], set()
    for n, session in enumerate(sessions):
        if n not in dropped and digest(session) not in seen:
            seen.add(digest(session))
            kept.append(n)
    return kept


class TestDistinctSessions:
    def _stored(self, *layers):
        return [(li, None, i, s) for li, layer in enumerate(layers) for i, s in enumerate(layer)]

    def test_a_store_of_distinct_recordings_is_never_hashed(self):
        stored = self._stored([_session(f"s{i}", f"10:00:{i:02d}") for i in range(20)])

        def refuse(_session):
            raise AssertionError("hashed a session that shares no anchor")

        assert captures_merge.distinct_sessions(stored, refuse) == list(range(20))

    def test_only_the_sessions_that_share_an_anchor_are_hashed(self):
        twice = _session("twice", "09:00:00")
        stored = self._stored([_session("a", "10:00:00"), twice, _session("b", "11:00:00"), twice])
        hashed = []

        def digest(session):
            hashed.append(session["label"])
            return captures_merge.session_digest(session)

        assert captures_merge.distinct_sessions(stored, digest) == [0, 1, 2]
        assert hashed == ["twice", "twice"]

    def test_a_session_in_both_layers_is_kept_once_and_the_base_wins(self):
        a, b = _session("a", "10:00:00"), _session("b", "11:00:00")
        assert captures_merge.distinct_sessions(self._stored([a, b], [a])) == [0, 1]

    def test_an_edited_copy_in_a_later_layer_supersedes_the_original(self):
        a = _session("a", "10:00:00")
        edited = {**a, "notes": "edited"}
        assert captures_merge.distinct_sessions(self._stored([a], [edited])) == [1]

    def test_an_ambiguous_anchor_hides_nothing(self):
        a = _session("a", "10:00:00")
        x, y = {**a, "notes": "x"}, {**a, "notes": "y"}
        assert captures_merge.distinct_sessions(self._stored([a], [x, y])) == [0, 1, 2]

    def test_the_tagged_copy_stays_whichever_comes_first(self):
        a = _session("a", "10:00:00")
        tagged = {**a, "variant": "28kwh", "attribution": {"variant": "selected"}}
        assert captures_merge.distinct_sessions(self._stored([a, tagged])) == [1]
        assert captures_merge.distinct_sessions(self._stored([tagged], [a])) == [0]

    def test_sessions_without_a_first_capture_are_still_compared(self):
        empty = {"date": "2026-07-28", "label": "empty", "captures": []}
        stored = self._stored([empty, empty, {**empty, "label": "other"}])
        assert captures_merge.distinct_sessions(stored) == [0, 2]

    @pytest.mark.parametrize("seed", range(40))
    def test_random_stores_keep_what_comparing_every_content_keeps(self, seed):
        rnd = random.Random(seed)
        pool = [_session(f"s{i % 4}", f"10:00:{i % 3:02d}", payload=f"61{i:02X}") for i in range(8)]
        pool += [{"date": "2026-07-28", "label": "empty", "captures": []}]

        def variation(session):
            roll = rnd.random()
            if roll < 0.25:
                return {**session, "notes": rnd.choice(["x", "y"])}
            if roll < 0.5:
                return {**session, "variant": "28kwh", "attribution": {"variant": "selected"}}
            return session

        layers = [
            [variation(rnd.choice(pool)) for _ in range(rnd.randint(0, 7))]
            for _ in range(rnd.randint(1, 3))
        ]
        stored = self._stored(*layers)
        assert captures_merge.distinct_sessions(stored) == _keep_by_content_alone(stored)
