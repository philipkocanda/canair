"""``best_anchors`` — the bucketed, evidence-ranked anchor sweep behind ``investigate``."""

from __future__ import annotations

import random
from datetime import datetime, timedelta

from canair.analysis.align import TimePoint, prepare_series
from canair.analysis.signal_range import signed_reading
from canair.cli.commands.investigate.report import best_anchors, signed_wins

BASE = datetime(2026, 7, 22, 9, 0, 0)


def _series(vals, step=1.0, start=0.0, hold=None):
    return [
        TimePoint.at(
            BASE + timedelta(seconds=start + i * step),
            float(v),
            BASE + timedelta(seconds=start + i * step + hold) if hold is not None else None,
        )
        for i, v in enumerate(vals)
    ]


def _noisy(rng, n, scale=1.0):
    return [rng.gauss(0, scale) for _ in range(n)]


def test_picks_the_strongest_anchor():
    rng = random.Random(1)
    base = _noisy(rng, 200)
    target = prepare_series(_series(base))
    anchors = {
        "E:P:MATCH": prepare_series(_series(base)),
        "E:P:NOISE": prepare_series(_series(_noisy(rng, 200))),
    }
    hit = best_anchors({"t": target}, anchors, 1.0, 10)["t"][0]
    assert hit.label == "E:P:MATCH"
    assert hit.r > 0.99


def test_two_plateaus_carry_no_evidence():
    # A perfect r over two stretches of constant values is two samples, however many rows.
    rng = random.Random(2)
    wide = _noisy(rng, 300)
    plateau = [0.0] * 20 + [1.0] * 20
    target = prepare_series(_series([v * 3 for v in plateau] + wide[:0]))
    anchors = {"E:P:PLATEAU": prepare_series(_series(plateau))}
    assert best_anchors({"t": target}, anchors, 1.0, 10)["t"] == []


def test_more_evidence_beats_a_higher_r():
    rng = random.Random(3)
    base = _noisy(rng, 400)
    target = prepare_series(_series(base))
    near_but_short = prepare_series(_series([v + rng.gauss(0, 0.2) for v in base[:12]]))
    good_and_long = prepare_series(_series([v + rng.gauss(0, 0.7) for v in base]))
    anchors = {"E:P:SHORT": near_but_short, "E:P:LONG": good_and_long}
    hits = best_anchors({"t": target}, anchors, 1.0, 10, top=2)["t"]
    assert [h.label for h in hits] == ["E:P:LONG", "E:P:SHORT"]
    assert hits[0].r < hits[1].r


def test_no_anchor_when_nothing_joins():
    target = prepare_series(_series(range(20)))
    far = prepare_series(_series(range(20), start=100000.0))
    assert best_anchors({"t": target}, {"a": far}, 1.0, 5) == {"t": []}
    assert best_anchors({"t": target}, {}, 1.0, 5) == {"t": []}


def test_equal_scores_go_to_the_first_anchor():
    base = _noisy(random.Random(4), 100)
    anchors = {"first": prepare_series(_series(base)), "second": prepare_series(_series(base))}
    hit = best_anchors({"t": prepare_series(_series(base))}, anchors, 1.0, 5)["t"][0]
    assert hit.label == "first"


def test_runners_up_are_ranked_and_counted_per_session():
    rng = random.Random(5)
    # Two recordings an hour apart, so the sessions can be counted.
    base = _noisy(rng, 60)
    target = prepare_series(_series(base) + _series(base, start=3600.0))
    close = prepare_series(
        _series([v + rng.gauss(0, 0.1) for v in base])
        + _series([v + rng.gauss(0, 0.1) for v in base], start=3600.0)
    )
    far = prepare_series(
        _series([v + rng.gauss(0, 1.0) for v in base])
        + _series([v + rng.gauss(0, 1.0) for v in base], start=3600.0)
    )
    hits = best_anchors({"t": target}, {"far": far, "close": close}, 1.0, 10, top=3)["t"]
    assert [h.label for h in hits] == ["close", "far"]
    assert hits[0].sessions == (2, 2)


def test_signed_reading_wraps_only_the_high_half():
    series = _series([0, 5, 127, 128, 255])
    assert [tp.value for tp in signed_reading(series)] == [0, 5, 127, -128, -1]
    assert signed_reading(_series([0, 5, 127])) is None


def test_signed_reading_wins_only_with_better_evidence():
    rng = random.Random(6)
    signed_truth = [rng.gauss(0, 30) for _ in range(300)]
    raw = [float(int(v) % 256) for v in signed_truth]
    anchors = {"E:P:TRUTH": prepare_series(_series(signed_truth))}
    unsigned = best_anchors({"b": prepare_series(_series(raw))}, anchors, 1.0, 10)["b"]
    signed = best_anchors({"b": prepare_series(signed_reading(_series(raw)))}, anchors, 1.0, 10)[
        "b"
    ]
    assert signed_wins(unsigned, signed)
    assert not signed_wins(signed, unsigned)
