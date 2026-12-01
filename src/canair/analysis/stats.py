#!/usr/bin/env python3
"""Statistics — the single home for the hand-rolled (numpy-free) coefficients
and descriptive stats used across the analysis suite (``decode``, ``correlate``,
``hunt``, the plot overlay).

Kept dependency-free and leaf (imports nothing from ``canair``) so every caller
can import it without a cycle. Consolidates what were three separate ``pearson``
copies and the duplicated ``mean``/``median``/``stdev``/``fmt_num`` helpers.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence

CORRELATION_METHODS = ("pearson", "spearman")
CATEGORICAL_METHODS = ("cramers_v", "mutual_info")


# What a categorical method's coefficient is called. It is unsigned, so it is never ``r``.
CATEGORICAL_NAMES = {"cramers_v": "V", "mutual_info": "MI"}


def format_coefficient(value: float, method: str = "pearson") -> str:
    """``r=+0.912``, or ``V=0.912`` / ``MI=0.912`` for a categorical method (no sign)."""
    name = CATEGORICAL_NAMES.get(method)
    return f"{name}={value:.3f}" if name else f"r={value:+.3f}"


def categorical_method_nudge(method: str) -> str:
    """A one-line nudge to switch a numeric method to a categorical one.

    Returned (with a leading space) when ``method`` is a numeric coefficient
    (pearson/spearman) — for use after a "reference looks like an enum/flag"
    warning, where |r| ranks cluster separation rather than a real relationship.
    Empty when the caller is already using a categorical method.
    """
    if method in CATEGORICAL_METHODS:
        return ""
    return (
        " For an enum/flag/mode reference, rank with `--method cramers_v` "
        "(or `mutual_info`) instead of the numeric default."
    )


# A compact "which --method when?" cheat sheet, shared verbatim by the help
# epilogs of every command exposing --method (correlate, decode). One source of
# truth so the guidance can't drift between commands.
METHOD_CHEAT_SHEET = """\
--method cheat sheet (which coefficient when):
  pearson      linear correlation of two continuous signals (DEFAULT). Use for
               analog values that scale together — speed vs wheel-rpm, current
               vs power. Misses nonlinear/curved links. Reports signed r (±1).
  spearman     rank correlation — catches any MONOTONE relationship, even
               nonlinear/quantized/saturating (a signal that rises then flattens,
               or is coarsely stepped). Reach for it when pearson looks weak but
               the plot clearly tracks. Reports signed r (±1).
  cramers_v    categorical association [0..1]: treats each distinct value as an
               unordered CATEGORY. Use for mode/gear/flag/enum bytes where the
               numeric spacing is meaningless (state 3 isn't "more" than state 1).
  mutual_info  categorical too — normalized mutual information [0..1]. Like
               cramers_v but detects ANY statistical dependence between two
               enum/flag signals, not just a table-association pattern.

  Rule of thumb: numeric-and-proportional → pearson; numeric-but-curved/stepped
  → spearman; a code/mode/flag (not a magnitude) → cramers_v / mutual_info.
  The two categorical methods rank by association strength only — they have no
  sign (no ±direction) and no linear fit."""


def tie_value(value: float) -> float:
    """``|value|`` rounded to 12 digits: the number to rank a coefficient or score by.

    A sum of products carries a rounding error in its last bits, and that is all that separates
    the coefficients of two pairs that are equal in truth (several at ``|r| = 1.000``). Ranked
    on the raw bits, such pairs sort on noise. Ranked on this value they tie, and the position
    of the pair decides, as it does for any other tie.
    """
    return round(abs(value), 12)


def pearson(xs: list[float], ys: list[float]) -> float | None:
    """Pearson product-moment correlation, or None if undefined (<2 points, a
    zero-variance series, or non-finite/overflowing values).

    Robust to the pathological inputs the byte-sweep hunters feed it: reading raw
    CAN bytes as ``f64``/``f32`` can yield ``inf``/``nan`` or values near the
    float max whose squared deviations overflow. Rather than raise
    ``OverflowError`` mid-sweep (which aborts the whole hunt), such a series is
    simply reported as undefined (``None``).
    """
    n = len(xs)
    if n < 2:
        return None
    if not all(math.isfinite(v) for v in xs) or not all(math.isfinite(v) for v in ys):
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    dx = [x - mx for x in xs]
    dy = [y - my for y in ys]
    # ``math.sumprod`` sums the products with extra precision and does not raise on overflow:
    # an overflowing sum comes back as inf (or nan), which is undefined here.
    sx = math.sumprod(dx, dx)
    sy = math.sumprod(dy, dy)
    if not (math.isfinite(sx) and math.isfinite(sy)) or sx == 0 or sy == 0:
        return None
    cov = math.sumprod(dx, dy)
    r = cov / (sx**0.5 * sy**0.5)
    if not math.isfinite(r):
        return None
    return r


def linear_fit(xs: list[float], ys: list[float]) -> tuple[float, float, float] | None:
    """Least-squares fit ``y = m*x + c``; returns ``(m, c, mean_abs_resid)``.

    ``xs`` is the reference (e.g. known speed), ``ys`` the candidate byte. None
    if degenerate.
    """
    n = len(xs)
    if n < 2:
        return None
    sx = sum(xs)
    sy = sum(ys)
    sxx = sum(x * x for x in xs)
    sxy = sum(x * y for x, y in zip(xs, ys, strict=True))
    denom = n * sxx - sx * sx
    if denom == 0:
        return None
    m = (n * sxy - sx * sy) / denom
    c = (sy - m * sx) / n
    resid = sum(abs(y - (m * x + c)) for x, y in zip(xs, ys, strict=True)) / n
    return m, c, resid


def rank(values: list[float]) -> list[float]:
    """Fractional ranks (1-based); tied values share their average rank.

    The basis for Spearman correlation (Pearson of the ranks).
    """
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0  # mean of 0-based positions i..j, shifted to 1-based
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman(xs: list[float], ys: list[float]) -> float | None:
    """Spearman rank correlation — Pearson of the rank-transformed series.

    Catches monotone-but-nonlinear relationships (quantized/saturating signals)
    that Pearson under-scores. None if undefined (a fully-tied series has no rank
    variance).
    """
    n = len(xs)
    if n < 2:
        return None
    return pearson(rank(xs), rank(ys))


def correlation(xs: list[float], ys: list[float], method: str = "pearson") -> float | None:
    """Dispatch to a correlation/association coefficient by ``method`` name.

    ``pearson``/``spearman`` measure ordered/linear correlation (the default,
    for continuous signals). ``cramers_v``/``mutual_info`` measure *categorical*
    association: the series are treated as nominal categories (each distinct
    value is a level), which is the right question for a mode/flag/enum byte
    where numeric spacing is meaningless. All return a comparable 0..1-ish
    magnitude, so callers can rank uniformly.
    """
    if method == "spearman":
        return spearman(xs, ys)
    if method in CATEGORICAL_METHODS:
        return categorical_association(xs, ys, method)
    return pearson(xs, ys)


def partial_correlation(
    xs: list[float],
    ys: list[float],
    zs: list[float],
    method: str = "pearson",
) -> float | None:
    """Partial correlation of ``xs`` and ``ys`` controlling for ``zs``.

    The correlation that *remains* between ``xs`` (reference) and ``ys``
    (candidate) once the linear influence of the nuisance signal ``zs`` (the
    control/confounder) is removed from both. Uses the closed form
    ``r_xy·z = (r_xy − r_xz·r_yz) / √((1−r_xz²)(1−r_yz²))`` — three pairwise
    coefficients, so it stays numpy-free and exact.

    All three series must be **aligned** (same length, same sample points).
    ``method`` is ``pearson`` (product-moment) or ``spearman`` (rank); the
    categorical methods are undefined here. Returns ``None`` when a pairwise
    coefficient is undefined, or when the control is (near-)collinear with the
    reference or candidate (denominator → 0, so the partial is unidentifiable).
    """
    if method in CATEGORICAL_METHODS:
        raise ValueError(f"partial correlation is undefined for method {method!r}")
    r_xy = correlation(xs, ys, method)
    r_xz = correlation(xs, zs, method)
    r_yz = correlation(ys, zs, method)
    if r_xy is None or r_xz is None or r_yz is None:
        return None
    denom = ((1.0 - r_xz**2) * (1.0 - r_yz**2)) ** 0.5
    if denom <= 1e-9:
        return None  # control collinear with reference or candidate — unidentifiable
    r = (r_xy - r_xz * r_yz) / denom
    return max(-1.0, min(1.0, r))


# ── Categorical association ──────────────────────────────────────────────────
# Pearson/Spearman assume ordered, interval-scaled data — invalid for a nominal
# signal (an enum mode, a flag set, a gear). These measure association between
# *categorical* series (or a low-cardinality byte binned as categorical), which
# is the right question for "which byte encodes the fan setting / climate mode?".
# Both are leaf/numpy-free like the rest of this module.

CATEGORICAL_METHODS = ("cramers_v", "mutual_info")


def _contingency(xs: list, ys: list) -> tuple[dict, dict, dict, int]:
    """Build a contingency table over two aligned categorical series.

    Returns ``(joint, row_tot, col_tot, n)`` where ``joint[(a, b)]`` is the
    co-occurrence count. Values are compared by equality (hashable categories:
    ints, strings, tuples), so numeric levels and string labels both work.
    """
    joint: dict[tuple, int] = {}
    row_tot: dict = {}
    col_tot: dict = {}
    n = 0
    for a, b in zip(xs, ys, strict=False):
        joint[(a, b)] = joint.get((a, b), 0) + 1
        row_tot[a] = row_tot.get(a, 0) + 1
        col_tot[b] = col_tot.get(b, 0) + 1
        n += 1
    return joint, row_tot, col_tot, n


def cramers_v(xs: list, ys: list) -> float | None:
    """Bias-corrected Cramér's V — association between two categorical series.

    Ranges 0 (no association) to 1 (perfect). Symmetric. Uses the bias
    correction of Bergsma (2013) so small tables don't inflate. Returns None
    when undefined (fewer than 2 points, or a degenerate single-category
    series).
    """
    if len(xs) < 2 or len(ys) < 2:
        return None
    joint, row_tot, col_tot, n = _contingency(xs, ys)
    r, k = len(row_tot), len(col_tot)
    if r < 2 or k < 2 or n == 0:
        return None
    # Chi-square statistic.
    chi2 = 0.0
    for a, rt in row_tot.items():
        for b, ct in col_tot.items():
            expected = rt * ct / n
            observed = joint.get((a, b), 0)
            chi2 += (observed - expected) ** 2 / expected
    phi2 = chi2 / n
    # Bergsma bias correction.
    phi2corr = max(0.0, phi2 - (r - 1) * (k - 1) / (n - 1))
    rcorr = r - (r - 1) ** 2 / (n - 1)
    kcorr = k - (k - 1) ** 2 / (n - 1)
    denom = min(rcorr - 1, kcorr - 1)
    if denom <= 0:
        return None
    return (phi2corr / denom) ** 0.5


def mutual_information(xs: list, ys: list, *, normalized: bool = True) -> float | None:
    """Mutual information between two categorical series (in nats).

    With ``normalized=True`` (default) returns the symmetric normalized MI
    (0..1), so it is comparable across pairs like a correlation coefficient.
    Returns None for fewer than 2 points or a degenerate series.
    """
    if len(xs) < 2 or len(ys) < 2:
        return None
    joint, row_tot, col_tot, n = _contingency(xs, ys)
    if n == 0 or len(row_tot) < 2 or len(col_tot) < 2:
        return None
    mi = 0.0
    for (a, b), c in joint.items():
        pxy = c / n
        px = row_tot[a] / n
        py = col_tot[b] / n
        if pxy > 0:
            mi += pxy * math.log(pxy / (px * py))
    if not normalized:
        return mi
    hx = -sum((rt / n) * math.log(rt / n) for rt in row_tot.values())
    hy = -sum((ct / n) * math.log(ct / n) for ct in col_tot.values())
    denom = (hx * hy) ** 0.5
    if denom <= 0:
        return None
    return max(0.0, min(1.0, mi / denom))


def categorical_association(xs: list, ys: list, method: str = "cramers_v") -> float | None:
    """Dispatch to :func:`cramers_v` or :func:`mutual_information` by name."""
    if method == "mutual_info":
        return mutual_information(xs, ys)
    return cramers_v(xs, ys)


# ── Evidence behind a coefficient ────────────────────────────────────────────


def effective_n(n: int, rho_x: float, rho_y: float) -> float:
    """Independent-sample equivalent of ``n`` rows of two autocorrelated series.

    ``rho_x`` and ``rho_y`` are the lag-1 autocorrelations of the joined series (Bretherton:
    ``n (1 - ρxρy) / (1 + ρxρy)``). Slow signals sampled every few seconds hold about one
    independent value per plateau, so a thousand rows can carry a few dozen samples.
    """
    p = min(max(rho_x * rho_y, 0.0), 0.999)
    return n * (1.0 - p) / (1.0 + p)


def r_lower_bound(r: float, n_eff: float, z: float = 1.96) -> float:
    """Lower confidence bound on ``|r|`` from ``n_eff`` independent samples (Fisher z).

    0 when ``n_eff`` is too small to bound anything. Ranks a hit by the evidence behind it: an
    ``r = 1`` over two plateaus scores 0, while ``r = 0.9`` over thousands of rows scores high.
    """
    if n_eff <= 4:
        return 0.0
    fisher = math.atanh(min(abs(r), 0.999999))
    return math.tanh(max(0.0, fisher - z / math.sqrt(n_eff - 3)))


def is_trend_only(values: Sequence[float], *, min_steps: int = 20, share: float = 0.95) -> bool:
    """True when a series only ever moves one way: a counter, an odometer, a clock.

    Any series that drifts correlates with another one that drifts, so such a signal anchors
    every drifting byte and says nothing about it.
    """
    up = down = 0
    for a, b in itertools.pairwise(values):
        if b > a:
            up += 1
        elif b < a:
            down += 1
    steps = up + down
    return steps >= min_steps and max(up, down) >= share * steps


def session_agreement(
    ts: list[float],
    xs: list[float],
    ys: list[float],
    pooled_r: float,
    *,
    gap_s: float = 300.0,
    min_rows: int = 10,
) -> tuple[int, int]:
    """``(agreeing, informative)`` recording sessions for a pooled coefficient.

    ``ts`` are the joined rows' epoch seconds, in order. A gap above ``gap_s`` starts a new
    session. A session is informative when it has ``min_rows`` rows and both series move in it.
    It agrees when its own ``r`` has the pooled sign and at least half the pooled size. Pooled
    ``r`` mixes the level difference between sessions with the variation inside one session,
    so a hit that fails here may only be a shared drift.
    """
    agreeing = informative = 0
    start = 0
    for end in range(1, len(ts) + 1):
        if end < len(ts) and ts[end] - ts[end - 1] <= gap_s:
            continue
        if end - start >= min_rows:
            r = pearson(xs[start:end], ys[start:end])
            if r is not None:
                informative += 1
                if r * pooled_r > 0 and abs(r) >= 0.5 * abs(pooled_r):
                    agreeing += 1
        start = end
    return agreeing, informative


def edge_agreement(
    ts: list[float],
    xs: list[float],
    ys: list[float],
    *,
    gap_s: float = 300.0,
    slack: int = 1,
) -> tuple[int, int, int] | None:
    """``(coincident, edges_x, edges_y)`` for two joined two-state series, or ``None``.

    An edge is a change between consecutive joined rows of one recording (a gap above
    ``gap_s`` starts a new one, and a step across it is not an edge). An edge of ``xs``
    coincides with an edge of ``ys`` in the same direction within ``slack`` rows, which absorbs
    the poll skew between two ECUs. Each edge is used once.

    Two states that merely hold at the same times agree on every row and share few edges. A
    mirror shares nearly all. ``None`` when either series is not two-state or the busier one
    has no edge, which gives nothing to compare.
    """
    if len(set(xs)) != 2 or len(set(ys)) != 2:
        return None

    def edges(vals: list[float]) -> dict[int, int]:
        return {
            i: 1 if vals[i] > vals[i - 1] else -1
            for i in range(1, len(vals))
            if vals[i] != vals[i - 1] and ts[i] - ts[i - 1] <= gap_s
        }

    ex, ey = edges(xs), edges(ys)
    if not ex and not ey:
        return None
    free = dict(ey)
    matched = 0
    for i, direction in sorted(ex.items()):
        for j in sorted(range(i - slack, i + slack + 1), key=lambda j: abs(j - i)):
            if free.get(j) == direction:
                del free[j]
                matched += 1
                break
    return matched, len(ex), len(ey)


# ── Descriptive statistics ───────────────────────────────────────────────────
# Also numpy-free and leaf, shared by decode's stats table and the plot overlay.


def mean(xs: list[float]) -> float:
    """Arithmetic mean (0.0 for an empty series)."""
    return sum(xs) / len(xs) if xs else 0.0


def median(xs: list[float]) -> float:
    """Median (assumes a non-empty series)."""
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def stdev(xs: list[float]) -> float:
    """Sample standard deviation (0.0 for fewer than two points)."""
    if len(xs) < 2:
        return 0.0
    m = mean(xs)
    return (sum((x - m) ** 2 for x in xs) / (len(xs) - 1)) ** 0.5


def compute_stats(values: list[float]) -> dict:
    """Descriptive statistics for one parameter's value series."""
    distinct = sorted(set(values))
    return {
        "n": len(values),
        "distinct": len(distinct),
        "min": min(values),
        "max": max(values),
        "mean": mean(values),
        "median": median(values),
        "stdev": stdev(values),
        "values": distinct,
    }


def fmt_num(x: float) -> str:
    """Compact numeric formatting: integers stay integral, else 2 decimals.

    Non-finite values (which float byte-interpretations routinely produce) are
    rendered as text rather than crashing ``int()``.
    """
    if not math.isfinite(x):
        return "nan" if math.isnan(x) else ("inf" if x > 0 else "-inf")
    return str(int(x)) if x == int(x) else f"{x:.2f}"
