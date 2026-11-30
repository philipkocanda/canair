"""``best_anchors`` — the bucketed anchor sweep behind ``investigate``."""

from __future__ import annotations

import random
from datetime import datetime, timedelta

from canair.analysis.align import PreparedSeries, TimePoint, join_prepared, prepare_series
from canair.analysis.cross_signal import linear_fit, sniff_unit
from canair.analysis.stats import pearson
from canair.cli.commands.investigate.report import AnchorHit, best_anchors

BASE = datetime(2026, 7, 22, 9, 0, 0)


def _series(vals, step=1.0, start=0.0, hold=None):
    return [
        TimePoint(
            BASE + timedelta(seconds=start + i * step),
            float(v),
            BASE + timedelta(seconds=start + i * step + hold) if hold is not None else None,
        )
        for i, v in enumerate(vals)
    ]


def _naive(target, anchors, tol, min_n) -> AnchorHit | None:
    """The pair-at-a-time sweep that ``best_anchors`` replaces."""
    best: AnchorHit | None = None
    for label, aprep in anchors.items():
        xs, ys, n = join_prepared(aprep, target, tol_s=tol)
        if n < min_n:
            continue
        r = pearson(xs, ys)
        if r is None:
            continue
        if best is None or abs(r) > abs(best.r):
            fit = linear_fit(xs, ys)
            m, c = (fit[0], fit[1]) if fit else (None, None)
            best = AnchorHit(label, r, n, m, c, sniff_unit(xs, ys))
    return best


def test_picks_the_strongest_anchor():
    target = prepare_series(_series(range(20)))
    anchors = {
        "E:P:MATCH": prepare_series(_series(range(20))),
        "E:P:NOISE": prepare_series(_series([(i * 7) % 5 for i in range(20)])),
    }
    hit = best_anchors({"t": target}, anchors, tol=1.0, min_n=10)["t"]
    assert hit is not None
    assert hit.label == "E:P:MATCH"
    assert hit.r > 0.99


def test_no_anchor_when_nothing_joins():
    target = prepare_series(_series(range(20)))
    far = prepare_series(_series(range(20), start=100000.0))
    assert best_anchors({"t": target}, {"a": far}, tol=1.0, min_n=5) == {"t": None}
    assert best_anchors({"t": target}, {}, tol=1.0, min_n=5) == {"t": None}


def test_equal_scores_go_to_the_first_anchor():
    target = prepare_series(_series(range(20)))
    twin = prepare_series(_series(range(20)))
    anchors = {"first": twin, "second": prepare_series(_series(range(20)))}
    hit = best_anchors({"t": target}, anchors, tol=1.0, min_n=5)["t"]
    assert hit is not None and hit.label == "first"


def test_matches_the_pair_at_a_time_sweep():
    rng = random.Random(7)
    clocks = [(1.0, 0.0), (1.0, 0.3), (2.5, 0.0), (1.0, 40.0)]
    anchors: dict[str, PreparedSeries] = {}
    for i in range(12):
        step, start = clocks[i % len(clocks)]
        n = rng.choice([25, 40, 60])
        anchors[f"A:{i}"] = prepare_series(
            _series([rng.randint(0, 9) + (j if i % 3 == 0 else 0) for j in range(n)], step, start)
        )
    targets: dict[str, PreparedSeries] = {}
    for i in range(8):
        step, start = clocks[i % 2]
        held = _series([rng.randint(0, 5) for _ in range(50)], step, start, hold=3.0 * step)
        plain = _series([j * (i + 1) % 11 for j in range(50)], step, start)
        targets[f"t{i}"] = prepare_series(held if i % 4 == 3 else plain)
    got = best_anchors(targets, anchors, tol=1.0, min_n=10)
    for name, target in targets.items():
        want = _naive(target, anchors, 1.0, 10)
        assert got[name] == want, name
