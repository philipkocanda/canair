"""``decode --stats`` marks a signal that leaves its declared min/max."""

from __future__ import annotations

from canair.cli.commands.decode.views import print_stats_table


def _results(values):
    return [{"decoded": {"SPEED": {"value": v}}} for v in values]


def test_stats_mark_a_value_above_max(capsys):
    parameters = {"SPEED": {"unit": "mph", "min": 0, "max": 160}}
    print_stats_table(_results([0, 80, 255]), ["SPEED"], parameters, set())
    assert "> max(160)" in capsys.readouterr().out


def test_stats_mark_a_value_below_min(capsys):
    parameters = {"SPEED": {"unit": "km/h", "min": 0, "max": 160}}
    print_stats_table(_results([-4.83, 10]), ["SPEED"], parameters, set())
    assert "< min(0)" in capsys.readouterr().out


def test_stats_stay_quiet_inside_the_range(capsys):
    parameters = {"SPEED": {"unit": "mph", "min": 0, "max": 160}}
    print_stats_table(_results([0, 80, 160]), ["SPEED"], parameters, set())
    out = capsys.readouterr().out
    assert "max(" not in out and "min(" not in out.replace("min=", "")
