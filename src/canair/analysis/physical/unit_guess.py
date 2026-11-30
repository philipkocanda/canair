"""Physical-unit-guess candidate scalings for the byte/hunt unit sniffer.

``canair hunt`` / ``investigate`` guess a raw byte's physical scaling by fitting
each candidate ``physical = raw*factor + offset`` against a known reference and
picking the closest. The candidate list used to bake a Hyundai/Kia-specific
``raw/2−40 "HK temp"`` entry into the shared tool; it is now make-neutral here,
and a profile can *extend* it (the same tool-neutral / profile-declares pattern
as :mod:`canair.analysis.physical.bands`).

A candidate is ``(factor, offset, numeric_label, hint, dimension)``:

* ``numeric_label`` — the dimensionless scale, always shown (e.g. ``raw/2``).
* ``hint`` — an optional domain flavour (e.g. ``cell V``) shown only when a known
  reference unit's ``dimension`` agrees, so a speed reference never mislabels an
  RPM slope as a voltage. ``None`` for the plain scalings.
* ``dimension`` — coarse physical dimension (``voltage``/``temperature``/
  ``speed``) that gates the hint. ``None`` when there is nothing to gate.
"""

from __future__ import annotations

from typing import Any

from canair.analysis.stats import linear_fit, pearson

UnitCandidate = tuple[float, float, str, str | None, str | None]

# Make-neutral built-in scalings. The temperature entry that was once labelled
# "HK temp" is a plain half-degree-C with -40 C offset encoding used by many
# makes, so it keeps a neutral numeric label. A profile adds any make-specific
# scalings via `unit_guess_candidates:` rather than editing this list.
DEFAULT_UNIT_CANDIDATES: list[UnitCandidate] = [
    (1.0, 0.0, "raw (×1)", None, None),
    (0.5, 0.0, "raw/2", None, None),
    (0.1, 0.0, "raw/10", None, None),
    (0.01, 0.0, "raw/100", None, None),
    (0.02, 0.0, "raw×0.02", "cell V", "voltage"),
    (1.0, -40.0, "raw−40", "°C offset", "temperature"),
    (0.5, -40.0, "raw/2−40", "½°C −40", "temperature"),
    (1.609344, 0.0, "raw×1.609", "mph→km/h", "speed"),
    (0.621371, 0.0, "raw×0.621", "km/h→mph", "speed"),
]


def _parse_candidate(entry: Any) -> UnitCandidate | None:
    """Parse one profile ``unit_guess_candidates:`` entry into a tuple, or None.

    Accepts a mapping ``{factor, offset?, label, hint?, dimension?}``. Lenient by
    design: a malformed entry is dropped here and reported separately by
    ``canair validate`` — the resolver never raises on bad profile data.
    """
    if not isinstance(entry, dict):
        return None
    factor = entry.get("factor")
    label = entry.get("label")
    if isinstance(factor, bool) or not isinstance(factor, (int, float)):
        return None
    if not isinstance(label, str) or not label.strip():
        return None
    offset = entry.get("offset", 0.0)
    if isinstance(offset, bool) or not isinstance(offset, (int, float)):
        return None
    hint = entry.get("hint")
    dimension = entry.get("dimension")
    hint = hint if isinstance(hint, str) and hint.strip() else None
    dimension = dimension if isinstance(dimension, str) and dimension.strip() else None
    return (float(factor), float(offset), label.strip(), hint, dimension)


def resolve_unit_candidates(meta: dict | None) -> list[UnitCandidate]:
    """The effective unit-guess candidates for a profile.

    Starts from :data:`DEFAULT_UNIT_CANDIDATES` and appends any well-formed
    entries from the profile's ``unit_guess_candidates:`` list. Order is
    stable (built-ins first, profile candidates appended).
    """
    candidates = list(DEFAULT_UNIT_CANDIDATES)
    extra = (meta or {}).get("unit_guess_candidates")
    if isinstance(extra, list):
        for entry in extra:
            parsed = _parse_candidate(entry)
            if parsed is not None:
                candidates.append(parsed)
    return candidates


def unit_dimension(unit: str | None) -> str | None:
    """Coarse physical dimension of a reference unit string (or None if unknown).

    Used to gate the unit-guess domain hint: a candidate's flavour (voltage /
    temperature / speed) is only shown when it agrees with the reference's own
    dimension. Deliberately conservative — an unrecognized unit returns None so
    the hint is left as-is rather than wrongly suppressed.
    """
    if not unit:
        return None
    u = unit.strip().lower()
    if u in {"v", "mv", "kv", "volt", "volts"}:
        return "voltage"
    if u in {"°c", "c", "degc", "celsius", "°f", "f", "degf", "k", "kelvin"}:
        return "temperature"
    if u in {"km/h", "kmh", "kph", "mph", "m/s", "mps"}:
        return "speed"
    return None


# A guess needs a tight line: under this |r| the slope is too noisy to name a scale.
MIN_GUESS_R = 0.9
# How far the scale (as a ratio) and the offset (as a share of the reference span) may sit
# from a named candidate, and from a round number when no candidate fits.
CANDIDATE_FACTOR_TOL = 0.10
CANDIDATE_OFFSET_TOL = 0.05
ROUND_FACTOR_TOL = 0.05
ROUND_OFFSET_TOL = 0.02
_ROUND_DIVISORS = (1, 2, 4, 5, 8, 10, 16, 20, 25, 50, 64, 100, 128, 256, 1000)
ROUND_FACTORS = sorted({*_ROUND_DIVISORS, *(1 / k for k in _ROUND_DIVISORS)})
ROUND_OFFSETS = (0.0, 40.0, -40.0, 50.0, -50.0, 100.0, -100.0)


def _round_label(factor: float, offset: float) -> str:
    """``raw/10``, ``raw×4`` or ``raw−100`` for a snapped scale, in the labels' own style."""
    if factor == 1:
        label = "raw"
    elif factor < 1:
        label = f"raw/{1 / factor:g}"
    else:
        label = f"raw×{factor:g}"
    if offset:
        label += f"{'+' if offset > 0 else '−'}{abs(offset):g}"
    return label


def _snap(factor: float, offset: float, span: float) -> tuple[float, float] | None:
    """The round scale and offset nearest the fit, or ``None`` when either is not close."""
    near = min(ROUND_FACTORS, key=lambda f: abs(factor / f - 1))
    if abs(factor / near - 1) > ROUND_FACTOR_TOL:
        return None
    off = min(ROUND_OFFSETS, key=lambda o: abs(offset - o))
    if abs(offset - off) > ROUND_OFFSET_TOL * span:
        return None
    return near, off


def sniff_unit(
    xs: list[float],
    ys: list[float],
    ref_unit: str | None = None,
    candidates: list[UnitCandidate] | None = None,
) -> str | None:
    """Name the physical scaling that candidate ``ys`` has against reference ``xs``.

    ``xs`` is the reference in physical units and ``ys`` the raw candidate. The fit
    ``y = m·x + c`` implies ``physical = raw·(1/m) + (−c/m)``. That scale and offset are
    compared with each named scaling in ``candidates`` (see :func:`resolve_unit_candidates`;
    ``None`` uses the built-ins), and the closest within tolerance names the guess. A
    scale that fits no candidate is still named when it snaps to a round number
    (``raw×2``, ``raw−100``). Anything else returns ``None``.

    The guess rests on the fitted slope, not on how well a formula reproduces the reference:
    data that is mostly zero reproduces every formula. It also needs ``|r| ≥ MIN_GUESS_R``,
    because a noisy fit has a slope that names nothing. A negative slope names nothing.

    ``ref_unit`` (the reference signal's unit, when known) gates the domain hint: a
    candidate's flavour (e.g. "cell V") is dropped when the reference is a *different*
    dimension (e.g. a speed), leaving the numeric scale. An unknown ``ref_unit`` leaves the
    hint alone.

    Advisory only: a short human string (``slope≈0.6214 ⇒ raw×1.609 (mph→km/h)``) or None.
    """
    if candidates is None:
        candidates = DEFAULT_UNIT_CANDIDATES
    fit = linear_fit(xs, ys)
    if fit is None:
        return None
    m, c, _resid = fit
    r = pearson(xs, ys)
    if m <= 0 or r is None or r < MIN_GUESS_R:
        return None
    factor, offset = 1 / m, -c / m
    span = (max(xs) - min(xs)) or 1.0
    best: tuple[float, UnitCandidate] | None = None
    for cand in candidates:
        cand_factor, cand_offset = cand[0], cand[1]
        if cand_factor <= 0:
            continue
        err_f = abs(factor / cand_factor - 1)
        err_o = abs(offset - cand_offset) / span
        if err_f <= CANDIDATE_FACTOR_TOL and err_o <= CANDIDATE_OFFSET_TOL:
            if best is None or err_f + err_o < best[0]:
                best = (err_f + err_o, cand)
    if best is None:
        snapped = _snap(factor, offset, span)
        return f"slope≈{m:.4f} ⇒ {_round_label(*snapped)}" if snapped else None
    _score, (_f, _o, numeric_label, hint, dimension) = best
    ref_dim = unit_dimension(ref_unit)
    label = numeric_label
    if hint is not None and not (ref_dim is not None and ref_dim != dimension):
        label = f"{numeric_label} ({hint})"
    return f"slope≈{m:.4f} ⇒ {label}"
