"""Tests for the `canair --version` flag and single-sourced package version."""

from __future__ import annotations

import re
import subprocess
import sys

import pytest
import yaml

import canair
from canair.cli import main
from canair.core import yaml_io
from canair.core.yaml_io import loader_summary
from canair.install.build_info import build_summary, full_version


def test_package_exposes_version():
    assert isinstance(canair.__version__, str)
    assert canair.__version__


def test_version_matches_installed_metadata():
    from importlib.metadata import version

    # __version__ is single-sourced from the installed package metadata
    # (pyproject.toml [project].version), not duplicated in Python.
    assert canair.__version__ == version("canair")


def test_version_flag_prints_version_and_exits(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    # argparse's `version` action exits 0.
    assert exc.value.code == 0
    out = capsys.readouterr().out
    # The reported version is the provenance-bearing one: the package version,
    # plus the branch/commit unless the code is a release, then where it came from.
    assert out.splitlines()[0] == f"canair {full_version()} ({build_summary()})"


def test_short_version_flag_is_an_alias(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["-V"])
    assert exc.value.code == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert first == f"canair {full_version()} ({build_summary()})"


def test_version_output_is_semver_shaped(capsys):
    with pytest.raises(SystemExit):
        main(["--version"])
    out = capsys.readouterr().out.strip()
    # "canair X.Y.Z" (allow dev/local suffixes after the core triple).
    assert re.match(r"^canair \d+\.\d+\.\d+", out)


def test_version_flag_reports_the_checkout_provenance(capsys, monkeypatch):
    """From a git checkout, --version names the branch and short commit."""
    from canair.install import build_info

    monkeypatch.setattr(
        build_info,
        "running_build",
        lambda: build_info.GitBuild(branch="main", commit="343b244", dirty=False),
    )
    monkeypatch.setattr(canair, "__version__", "1.2.3")
    monkeypatch.setattr(build_info, "build_summary", lambda: "from source")
    with pytest.raises(SystemExit):
        main(["--version"])
    assert capsys.readouterr().out.splitlines()[0] == "canair 1.2.3+main.343b244 (from source)"


def test_version_flag_names_an_installed_build(capsys, monkeypatch):
    """An installed copy says which build it is, so a CI build reads apart from a local one."""
    from canair.install import build_info

    stamp = build_info.BuildStamp(
        builder="ci", built_at="2026-11-05T10:12:34Z", commit="343b244" + "0" * 33
    )
    monkeypatch.setattr(build_info, "running_clone", lambda: None)
    monkeypatch.setattr(build_info, "running_stamp", lambda: stamp)
    monkeypatch.setattr(canair, "__version__", "1.2.3")
    with pytest.raises(SystemExit):
        main(["--version"])
    out = capsys.readouterr().out.splitlines()[0]
    assert out == "canair 1.2.3+343b244 (CI build 343b244, 2026-11-05 10:12 UTC)"


def test_version_flag_names_the_yaml_loader(capsys):
    with pytest.raises(SystemExit):
        main(["--version"])
    assert capsys.readouterr().out.splitlines()[1] == f"yaml: {loader_summary()}"


@pytest.mark.parametrize(
    ("loader", "words"),
    [(yaml.SafeLoader, "no libyaml"), (object, "libyaml (C loader)")],
)
def test_the_yaml_line_says_whether_libyaml_is_there(monkeypatch, loader, words):
    monkeypatch.setattr(yaml_io, "SafeLoader", loader)
    assert words in loader_summary()


# Runs in a fresh interpreter: the check replaces the version functions with ones that raise,
# and a replacement that outlived its test (or was bound by a module imported while it was in
# place) would break every later test that reads the version.
PARSER_PROBE = """
from canair.cli import build_parser
from canair.install import build_info
from canair.install import context as install_context


def boom():
    raise AssertionError("version resolved eagerly at parser-build time")


build_info.full_version = boom
install_context.full_version = boom
build_parser()
"""


def test_version_is_not_resolved_while_building_the_parser():
    """Building the parser must not shell out to git — it happens every run."""
    result = subprocess.run(
        [sys.executable, "-c", PARSER_PROBE], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
