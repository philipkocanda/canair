"""``load_states`` compiles a vocabulary file once and notices when the file changes."""

from __future__ import annotations

import os

import pytest

from canair.core import yaml_io
from canair.states import vocabulary
from canair.states.predicates import StatePredicateError
from canair.states.vocabulary import clear_states_cache, load_states


class _Profile:
    def __init__(self, path):
        self.states_file = path


@pytest.fixture
def parses(monkeypatch):
    """The number of times a vocabulary file is parsed."""
    count = []
    real = yaml_io.safe_load

    def counting(text):
        count.append(1)
        return real(text)

    monkeypatch.setattr(yaml_io, "safe_load", counting)
    clear_states_cache()
    yield count
    clear_states_cache()


def _write(path, *names):
    path.write_text("states:\n" + "".join(f"  - name: {n}\n" for n in names))


def test_a_file_is_parsed_once(tmp_path, parses):
    path = tmp_path / "vehicle_states.yaml"
    _write(path, "READY", "DRIVING")
    profile = _Profile(path)
    first, second = load_states(profile), load_states(profile)
    assert [r.name for r in first] == ["READY", "DRIVING"]
    assert first == second
    assert len(parses) == 1


def test_a_caller_may_change_the_list_it_gets(tmp_path, parses):
    path = tmp_path / "vehicle_states.yaml"
    _write(path, "READY", "DRIVING")
    load_states(_Profile(path)).clear()
    assert [r.name for r in load_states(_Profile(path))] == ["READY", "DRIVING"]


def test_a_rewritten_file_is_read_again(tmp_path, parses):
    path = tmp_path / "vehicle_states.yaml"
    _write(path, "READY")
    assert [r.name for r in load_states(_Profile(path))] == ["READY"]
    _write(path, "READY", "DRIVING")
    assert [r.name for r in load_states(_Profile(path))] == ["READY", "DRIVING"]


def test_a_rewrite_with_the_same_stamp_needs_the_clear(tmp_path, parses):
    path = tmp_path / "vehicle_states.yaml"
    _write(path, "AAA")
    stat = path.stat()
    assert [r.name for r in load_states(_Profile(path))] == ["AAA"]
    _write(path, "BBB")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert path.stat().st_size == stat.st_size
    assert [r.name for r in load_states(_Profile(path))] == ["AAA"]
    clear_states_cache()
    assert [r.name for r in load_states(_Profile(path))] == ["BBB"]


def test_an_absent_file_is_an_empty_vocabulary(tmp_path, parses):
    assert load_states(_Profile(tmp_path / "vehicle_states.yaml")) == []
    assert parses == []


def test_an_invalid_file_raises_every_time(tmp_path, parses):
    path = tmp_path / "vehicle_states.yaml"
    path.write_text("states:\n  - name: A\n    implies: [B]\n  - name: B\n    implies: [A]\n")
    for _ in range(2):
        with pytest.raises(StatePredicateError, match="cycle"):
            load_states(_Profile(path))
    assert vocabulary._loaded == {}


def test_the_states_editor_clears_the_cache(tmp_path, parses):
    from canair.yaml_edit.states import STATES

    assert STATES.after_write is clear_states_cache
