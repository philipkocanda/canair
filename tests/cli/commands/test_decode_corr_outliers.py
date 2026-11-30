""":command:`decode --corr`: the unit-aware error on a cross-signal reference, and ``--outliers``."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from canair.analysis.align import TimePoint, join_nearest
from canair.analysis.fill import JoinedPair
from canair.cli.commands.decode import analysis
from canair.cli.commands.decode.calc import corr_json, corr_rows, join_held_pairs, join_pairs
from canair.cli.commands.decode.entry import check_modifier_flags

BASE = datetime(2026, 7, 22, 9, 0, 0)
PARAMS = {"SOC": {"unit": "%", "expression": "B4"}}


def _results(*pairs):
    """Local reads of ``SOC`` every 10 s from 09:00:00."""
    return [
        {
            "capture": {"date": "2026-07-22", "time": f"09:00:{10 * i:02d}"},
            "decoded": {"SOC": {"value": v}},
        }
        for i, v in enumerate(pairs)
    ]


def _reference(*values):
    return [TimePoint.at(datetime(2026, 7, 22, 9, 0, 10 * i), v) for i, v in enumerate(values)]


def _rows(results, reference, **kw):
    return corr_rows(
        results,
        ["SOC"],
        PARAMS,
        "REF",
        ref_unit="%",
        cross_ref_series=reference,
        tol_s=1.0,
        **kw,
    )


class TestJoinPairs:
    def test_the_values_equal_join_nearest(self):
        ref = [TimePoint(0.0, 1.0), TimePoint(10.0, 2.0), TimePoint(20.0, 3.0)]
        cand = [TimePoint(0.5, 11.0), TimePoint(10.2, 12.0), TimePoint(40.0, 13.0)]
        xs, ys, n = join_nearest(ref, cand, tol_s=1.0)
        pairs = join_pairs(ref, cand, 1.0)
        assert ([p.x for p in pairs], [p.y for p in pairs], len(pairs)) == (xs, ys, n)

    def test_a_pair_keeps_the_reference_instant_and_the_offset(self):
        pairs = join_pairs([TimePoint(100.0, 1.0)], [TimePoint(100.5, 2.0)], 1.0)
        assert pairs == [JoinedPair(100.0, 1.0, 2.0, 0.5)]

    def test_nothing_to_join_is_empty(self):
        assert join_pairs([], [TimePoint(0.0, 1.0)], 1.0) == []


class TestJoinHeldPairs:
    def test_a_stale_reference_shows_as_a_disagreement(self):
        """The signal wrote a new record at t=100; the reference still holds the old one."""
        signal = [TimePoint(0.0, 95.2), TimePoint(100.0, 40.5)]
        reference = [TimePoint(0.0, 95.2, hold_ts=200.0), TimePoint(130.0, 40.5)]
        pairs = join_held_pairs(signal, reference, 5.0)
        assert [(p.x, p.y) for p in pairs] == [(95.2, 95.2), (95.2, 40.5)]
        assert pairs[1].dt_s == 100.0

    def test_without_a_hold_a_row_beyond_the_tolerance_has_no_pair(self):
        signal = [TimePoint(100.0, 40.5)]
        assert join_held_pairs(signal, [TimePoint(0.0, 95.2)], 5.0) == []


def test_a_reference_in_the_same_unit_gets_the_absolute_error(capsys):
    analysis.print_correlations(
        _results(10.0, 20.0, 30.0, 41.0),
        ["SOC"],
        PARAMS,
        set(),
        "REF",
        cross_ref_series=_reference(10.0, 20.0, 30.0, 40.0),
        cross_ref_label="REF",
        ref_unit="%",
        tol_s=1.0,
    )
    out = capsys.readouterr().out
    assert "|y-x| mean 0.25 max 1" in out


def test_a_reference_in_another_unit_gets_the_fit_only(capsys):
    analysis.print_correlations(
        _results(10.0, 20.0, 30.0, 40.0),
        ["SOC"],
        PARAMS,
        set(),
        "REF",
        cross_ref_series=_reference(1.0, 2.0, 3.0, 4.0),
        cross_ref_label="REF",
        ref_unit="V",
        tol_s=1.0,
    )
    out = capsys.readouterr().out
    assert "fit y=10.0000·x" in out and "|y-x|" not in out


def _json(results, reference, outliers):
    """``decode --corr BMS:2101:SOC_BMS`` (a signal in %) as JSON, for a local ``SOC`` in %."""
    args = SimpleNamespace(
        corr="BMS:2101:SOC_BMS",
        join_tol=1.0,
        corr_transform=None,
        method="pearson",
        outliers=outliers,
    )
    out = corr_json(args, results, ["SOC"], PARAMS, "BMS:2101:SOC_BMS", reference)
    return json.loads(json.dumps(out))


def test_the_json_carries_the_fit_and_the_error():
    out = _json(_results(10.0, 20.0, 30.0, 41.0), _reference(10.0, 20.0, 30.0, 40.0), None)
    assert out["reference"] == "BMS:2101:SOC_BMS" and out["join_tol_s"] == 1.0
    entry = out["correlations"]["SOC"]
    assert entry["n"] == 4
    assert entry["abs_error"] == {"mean": 0.25, "max": 1.0}
    assert set(entry["fit"]) == {"slope", "intercept"}
    assert "outliers" not in entry


def test_outliers_list_the_worst_pair_first_with_its_time(capsys):
    results = _results(10.0, 20.0, 30.0, 41.0)
    analysis.print_correlations(
        results,
        ["SOC"],
        PARAMS,
        set(),
        "REF",
        cross_ref_series=_reference(10.0, 20.0, 30.0, 40.0),
        cross_ref_label="REF",
        ref_unit="%",
        tol_s=1.0,
        outliers=2,
    )
    out = capsys.readouterr().out
    assert "Largest disagreements of SOC" in out
    first = out.split("Largest disagreements")[1].splitlines()[1]
    assert "2026-07-22" in first and "x=40" in first and "y=41" in first and "err 1" in first


def test_a_reference_that_has_not_caught_up_is_an_outlier():
    """The signal wrote a new value; the reference holds the old one for a minute."""
    reference = [TimePoint.at(BASE, 95.0, datetime(2026, 7, 22, 9, 1, 0))]
    rows = _rows(_results(95.0, 95.0, 40.0), reference, with_outliers=True)
    worst = rows[0].outliers()
    assert [(o.pair.x, o.pair.y, o.reads) for o in worst] == [(95.0, 95.0, 2), (95.0, 40.0, 1)]
    assert worst[1].error == pytest.approx(55.0)
    assert worst[1].pair.dt_s == 20.0


def test_the_outlier_json_names_its_basis_and_runs():
    reference = [TimePoint.at(BASE, 95.0, datetime(2026, 7, 22, 9, 1, 0))]
    entry = _json(_results(95.0, 95.0, 40.0), reference, 1)["correlations"]["SOC"]["outliers"]
    assert entry["basis"] == "abs_diff" and entry["runs"] == 2
    assert [w["value"] for w in entry["worst"]] == [40.0]
    assert entry["worst"][0]["timestamp"].endswith("Z")


def test_a_local_reference_pairs_the_reads_of_one_payload(capsys):
    results = [
        {"capture": {"date": "2026-07-22", "time": "09:00:00"}, "decoded": v}
        for v in (
            {"REF": {"value": 1.0}, "SOC": {"value": 1.0}},
            {"REF": {"value": 2.0}, "SOC": {"value": 9.0}},
        )
    ]
    params = {"REF": {"unit": "%"}, "SOC": {"unit": "%"}}
    analysis.print_correlations(results, ["REF", "SOC"], params, set(), "REF", outliers=1)
    out = capsys.readouterr().out
    assert "x=2  y=9" in out and "err 7" in out


def test_outliers_without_corr_is_refused():
    class Args:
        outliers = 3
        corr = None

    assert check_modifier_flags(Args()) == "--outliers requires --corr"


def test_a_transformed_reference_has_no_absolute_error():
    rows = _rows(
        _results(10.0, 20.0, 30.0, 40.0), _reference(10.0, 20.0, 30.0, 40.0), transform="delta"
    )
    assert rows[0].fit is not None and rows[0].abs_error is None and not rows[0].same_unit


def test_no_fit_and_no_shared_unit_lists_no_outliers():
    rows = corr_rows(
        _results(10.0, 20.0, 30.0),
        ["SOC"],
        PARAMS,
        "REF",
        ref_unit="V",
        cross_ref_series=_reference(1.0, 2.0, 3.0),
        tol_s=1.0,
        method="cramers_v",
        with_outliers=True,
    )
    assert rows[0].fit is None and rows[0].outliers() == []


@pytest.mark.parametrize("bad", ["0", "-1", "two"])
def test_outliers_needs_a_positive_count(bad):
    from canair.cli.commands.decode.parser import _positive_count

    with pytest.raises(argparse.ArgumentTypeError):
        _positive_count(bad)
