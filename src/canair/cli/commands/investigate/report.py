"""What ``investigate`` reports about one byte, and how it scores it.

The per-byte record and the scoring that ranks it: state-discriminability, the
strongest co-polled cross-signal anchor (see :mod:`canair.analysis.anchors`), the
independence weighting behind ``--independent-of``, and the multi-byte word
heuristic. Pure — no printing, no capture loading — so each score is testable in
isolation from the sweep that produces it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import NamedTuple

from canair.analysis.align import (
    PreparedSeries,
    TimePoint,
    join_indices,
    join_prepared,
    prepare_series,
)
from canair.analysis.corrmatrix import best_partners
from canair.analysis.cross_signal import correlation, discriminability, linear_fit, sniff_unit
from canair.analysis.fill import join_timing
from canair.analysis.mirrors import EDGE_SHARE_LOW
from canair.analysis.stats import edge_agreement, session_agreement
from canair.analysis.triage import WordCandidate
from canair.cli.args.join import timing_note
from canair.expression.notation import ByteNotation, ByteRef, relabel_signal
from canair.render import ansi
from canair.uds.byteindex import wican_to_isotp

NAME = "investigate"


@dataclass
class _ByteReport:
    offset: int
    mapped_by: str | None
    mapped_verified: bool
    state_f: float | None
    anchor: str | None
    anchor_r: float | None
    anchor_n: int
    slope: float | None
    intercept: float | None
    unit_guess: str | None
    bit: int | None = None  # None = whole byte; 0-7 = a single bit Bn:k
    driver_r: float | None = None  # |r| vs the --independent-of driver, if set
    independence: float | None = None  # state_f weighted by (1 - |driver_r|)
    physical: str | None = None  # named physical band this byte's value lands in
    kind: str | None = None  # triage class: constant/counter/checksum/enum/continuous
    entropy: float | None = None  # Shannon entropy (bits) of the byte's values
    lag1: float | None = None  # lag-1 (sample) autocorrelation
    anchor_score: float | None = None  # lower confidence bound on |anchor_r|
    anchor_sessions: tuple[int, int] | None = None  # (sessions that agree, sessions that can tell)
    anchor_edges: tuple[int, int, int] | None = None  # (coincident, edges of target, of anchor)
    anchor_held: int | None = None  # rows carried forward, not sampled at the instant
    anchor_dt_s: float | None = None  # median time offset of the joined rows
    alternates: list[AnchorHit] = field(default_factory=list)  # next-best anchors
    signed: bool = False  # the anchors are for the byte read as signed (S), not unsigned (B)

    @property
    def label(self) -> str:
        return f"B{self.offset}:{self.bit}" if self.bit is not None else f"B{self.offset}"


def _independence_score(state_f: float | None, driver_r: float | None) -> float | None:
    """State separation weighted by independence from the driver.

    High when a byte separates cleanly by state (large ``state_f``) *and* barely
    tracks the driver (small ``|driver_r|``) — the "active but independent"
    fingerprint. ``None`` when there is no state separation to rank by. A missing
    ``driver_r`` (no time overlap with the driver) counts as fully independent.
    """
    if state_f is None:
        return None
    f = 1e6 if state_f == float("inf") else state_f
    return f * (1.0 - min(1.0, abs(driver_r or 0.0)))


def _state_f(frames_by_state: dict[str, list[float]]):
    return discriminability(frames_by_state)


def _parse_bit_key(key: str) -> tuple[int, int]:
    """``ECU:PID:B10:5`` → ``(10, 5)`` — the last two colon fields are offset:bit."""
    _, off, bit = key.rsplit(":", 2)
    return int(off.lstrip("B")), int(bit)


class AnchorHit(NamedTuple):
    label: str  # the anchoring ECU:PID:PARAM signal
    r: float  # Pearson correlation with the target series
    n: int  # aligned sample count
    slope: float | None  # least-squares fit y = slope·x + intercept
    intercept: float | None
    unit_guess: str | None  # sniffed physical-unit guess for the fit
    n_eff: float = 0.0  # independent-sample equivalent of n
    score: float = 0.0  # lower confidence bound on |r| from n_eff; what ranks the anchor
    sessions: tuple[int, int] = (0, 0)  # (sessions where r holds, sessions that can tell)
    n_held: int = 0  # rows carried forward from an earlier stored value (beyond the tolerance)
    median_dt_s: float = 0.0  # median time offset between the two samples of a row
    edges: tuple[int, int, int] | None = None  # two-state pair: (coincident, edges a, edges b)


def best_anchors(
    targets: dict[str, PreparedSeries],
    anchors: dict[str, PreparedSeries],
    tol: float,
    min_n: int,
    *,
    top: int = 1,
    anchor_units: dict[str, str | None] | None = None,
    unit_candidates: list | None = None,
) -> dict[str, list[AnchorHit]]:
    """The ``top`` best-evidenced anchors of every target series, best first.

    Each hit carries its linear fit, its unit guess and how many recording sessions repeat
    the pooled ``r``. ``anchor_units`` maps an anchor label to its declared unit, and
    ``unit_candidates`` is the profile's scaling list (see
    :func:`canair.analysis.physical.unit_guess.resolve_unit_candidates`); both only sharpen
    the unit guess.
    """
    hits: dict[str, list[AnchorHit]] = {}
    for name, partners in best_partners(targets, anchors, tol, min_n, top).items():
        target = targets[name]
        hits[name] = []
        for p in partners:
            anchor = anchors[p.label]
            ref_idx, cand_idx = join_indices(anchor.ts, target.ts, tol, target.hold_ts)
            xs = [anchor.values[k] for k in ref_idx]
            ys = [target.values[j] for j in cand_idx]
            fit = linear_fit(xs, ys)
            m, c = (fit[0], fit[1]) if fit else (None, None)
            unit = sniff_unit(xs, ys, (anchor_units or {}).get(p.label), unit_candidates)
            ref_ts = [anchor.ts[k] for k in ref_idx]
            sessions = session_agreement(ref_ts, xs, ys, p.r)
            edges = edge_agreement(ref_ts, xs, ys)
            timing = join_timing(anchor.ts, target.ts, ref_idx, cand_idx, tol)
            hits[name].append(
                AnchorHit(
                    p.label,
                    p.r,
                    p.n,
                    m,
                    c,
                    unit,
                    p.n_eff,
                    p.score,
                    sessions,
                    timing.n_held,
                    timing.median_dt_s,
                    edges,
                )
            )
    return hits


def signed_wins(unsigned: list[AnchorHit], signed: list[AnchorHit]) -> bool:
    """True when the signed reading of a byte has the better-evidenced anchor."""
    return bool(signed) and (not unsigned or signed[0].score > unsigned[0].score)


def session_note(
    sessions: tuple[int, int] | None, edges: tuple[int, int, int] | None = None
) -> str:
    """``sessions 3/9 edges 22/25`` after a hit.

    ``sessions``: how many recordings repeat the pooled r on their own. Yellow when under half
    do, because a pooled r that no single recording shows may only be two signals drifting
    between recordings. ``edges``: for two two-state signals, how many changes of the busier
    one the other changes with. Yellow under :data:`EDGE_SHARE_LOW`, where the two more likely
    hold at the same times than change at the same times.
    """
    note = ""
    if sessions and sessions[1]:
        agree, total = sessions
        color = ansi.YELLOW if 2 * agree < total else ansi.DIM
        note += f" {color}sessions {agree}/{total}{ansi.RESET}"
    if edges and max(edges[1:]):
        coincident, busier = edges[0], max(edges[1:])
        color = ansi.YELLOW if coincident < EDGE_SHARE_LOW * busier else ansi.DIM
        note += f" {color}edges {coincident}/{busier}{ansi.RESET}"
    return note


def alternate_lines(hits: list[AnchorHit], min_r: float, notation: ByteNotation) -> list[str]:
    """One dim ``also r=… vs …`` line per runner-up anchor that clears ``min_r``."""
    return [
        f"        {ansi.DIM}also r={h.r:+.3f} vs {relabel_signal(h.label, notation)} "
        f"n={h.n}{timing_note(h.n, h.n_held, h.median_dt_s)}{ansi.RESET}{session_note(h.sessions, h.edges)}"
        for h in hits
        if abs(h.r) >= min_r
    ]


def anchor_fields(hits: list[AnchorHit]) -> dict:
    """The :class:`_ByteReport` fields that describe a target's anchors (best hit first)."""
    best = hits[0] if hits else None
    return {
        "anchor": best.label if best else None,
        "anchor_r": best.r if best else None,
        "anchor_n": best.n if best else 0,
        "slope": best.slope if best else None,
        "intercept": best.intercept if best else None,
        "unit_guess": best.unit_guess if best else None,
        "anchor_score": best.score if best else None,
        "anchor_sessions": best.sessions if best else None,
        "anchor_edges": best.edges if best else None,
        "anchor_held": best.n_held if best else None,
        "anchor_dt_s": best.median_dt_s if best else None,
        "alternates": hits[1:],
    }


def _driver_r(
    series: list[TimePoint],
    driver_prepared: PreparedSeries | None,
    tol: float,
    min_n: int,
) -> float | None:
    """Correlation of one byte/bit series vs the --independent-of driver, or None.

    ``driver_prepared`` is a :class:`PreparedSeries` (built once) or ``None``.
    """
    if driver_prepared is None:
        return None
    xs, ys, n = join_prepared(driver_prepared, prepare_series(series), tol_s=tol)
    if n < min_n:
        return None
    return correlation(xs, ys)


def _word_expr(word: WordCandidate) -> str | None:
    """WiCAN big-endian word expression for a detected (hi, lo) offset pair.

    Returns ``None`` when the pair is **not** ISO-TP-adjacent (a gap byte sits
    between them) — such a pair isn't a real 16-bit word and must not be rendered
    as a misleading ``[Bhi:Blo]`` range. Adjacent pairs (including PCI-straddling
    ones) render via :class:`ByteRef`, which emits the correct shift-composition.
    """
    hi_key, lo_key = word.hi_key, word.lo_key
    if not (isinstance(hi_key, int) and isinstance(lo_key, int)):
        return None  # only int byte-offset keys form a UDS word expression
    hi_iso = wican_to_isotp(hi_key)
    lo_iso = wican_to_isotp(lo_key)
    if hi_iso is None or lo_iso is None or lo_iso != hi_iso + 1:
        return None
    return ByteRef.from_isotp(hi_iso, width=2).to_wican_expression()
