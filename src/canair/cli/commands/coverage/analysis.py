"""Coverage findings for one PID's signals against a representative payload.

Pure functions over ``(parameters, payload_hex, sfb)`` — no capture loading, no
rendering — so every finding category is unit-testable on a literal payload.
"""

from typing import NotRequired, TypedDict

from canair.analysis.align import DEFAULT_JOIN_TOL_S, TimePoint, prepare_series
from canair.analysis.corrmatrix import best_partners
from canair.analysis.cross_signal import build_param_series
from canair.analysis.signal_range import (
    Finding,
    constant_finding,
    monotonic_finding,
    range_finding,
    reads_narrower_signed,
    session_level_finding,
)
from canair.analysis.stats import is_trend_only
from canair.analysis.support_fields import FieldFit, known_fields, solve_fields
from canair.captures.types import CaptureEntry
from canair.expression.decoding import decode_payload
from canair.uds.byteindex import (
    declared_bits,
    extract_byte_indices,
    mapped_offsets,
    payload_index_to_wican,
    payload_to_wican_bytes,
    payload_to_wican_frame,
    references_full_byte,
)
from canair.uds.byteindex import mappable_data_indices as _mappable_data_indices
from canair.uds.support_map import MapDecl, ResolvedMap, resolve


class BitfieldGap(TypedDict):
    """One byte read bit-by-bit with some bits still undecoded.

    ``also_whole`` marks a byte that some param *additionally* reads whole
    (``Bn``/``Sn``). That does not account for the byte's bits, so the gap is
    still reported — but it is flagged, because on a byte that is genuinely a
    discrete code rather than independent flags the gap may be intentional.
    """

    byte: int
    have: list[int]
    missing: list[int]
    also_whole: bool
    # With a support map: bits the map does not mark, so neither defined nor open work.
    not_signals: NotRequired[list[int]]


class PastEnd(TypedDict):
    """A signal whose expression reads WiCAN bytes the payload does not reach."""

    signal: str
    bytes: list[int]


class OutsideMap(TypedDict):
    """A defined signal reading a position the PID's support map does not mark."""

    signal: str
    byte: int
    bit: int | None
    # True for a bit directly above a mark, which is read as the rest of a multi-bit field.
    continuation: bool


class FieldSplit(TypedDict):
    """How a field map's record splits into parameters on the representative payload."""

    verdict: str  # exact | consistent | broken (canair.analysis.support_fields)
    marked: int  # set bits of the leading bitmap
    parameters: list[int]  # fewest and most data parameters over every split
    defined: int  # parameters a defined signal reads
    # WiCAN index ranges [first, last] of marked parameters no signal reads (unique split only).
    open: list[list[int]]
    reason: str


class SupportMapFinding(TypedDict):
    """What a declared support map did to a PID's findings."""

    unit: str
    mask: str
    # WiCAN indices of the map's own bytes, and of covered bytes that carry no signal.
    map_bytes: list[int]
    not_signal_bytes: list[int]
    fields: NotRequired[FieldSplit]


class PidAnalysis(TypedDict):
    """Coverage findings for one PID's parameters against a payload."""

    data_bytes: int
    # Reassembled payload length in bytes. Carried so the render layer can index
    # WiCAN offsets against the *actual* frame layout — a single-frame (<=7B)
    # response has one PCI byte, a multi-frame response two.
    payload_len: int
    # One past the last WiCAN index the payload occupies (PCI bytes included).
    frame_len: int
    unmapped: list[int]
    unverified_mapped: list[int]
    incomplete_bitfields: list[BitfieldGap]
    past_end: list[PastEnd]
    support_map: NotRequired[SupportMapFinding]
    outside_map: NotRequired[list[OutsideMap]]
    # A declared map the representative payload is too short to contain.
    support_map_past_end: NotRequired[bool]


def subfunction_bytes(pid_code: str) -> int:
    """Number of subfunction/DID bytes after the service byte.

    ``2101`` -> 1 (service 21, sub 01); ``22BC03`` -> 2 (service 22, DID BC03).
    """
    return max(0, (len(pid_code) - 2) // 2)


def mappable_data_indices(payload_hex: str, sfb: int) -> list[int]:
    """Deprecated alias — the primitive now lives in :mod:`canair.uds.byteindex`.

    Kept so existing importers of this name keep working; new code should import
    it from ``canair.uds.byteindex`` directly.
    """
    return _mappable_data_indices(payload_hex, sfb)


def wican_frame_len(payload_hex: str) -> int:
    """How many WiCAN byte indices ``payload_hex`` occupies, PCI bytes included."""
    payload = [int(payload_hex[i : i + 2], 16) for i in range(0, len(payload_hex), 2)]
    return len(payload_to_wican_frame(payload))


def analyze_pid(
    parameters: dict, payload_hex: str, sfb: int, support: MapDecl | None = None
) -> PidAnalysis:
    """Return coverage findings for one PID's parameters against a payload.

    A signal reading a byte at or beyond the payload's end is reported in
    ``past_end`` rather than dropped: it either outgrew a short reply (a single
    truncated read, a ``variable_length:`` PID's shorter variant) or has the wrong
    offset, and both deserve a look.

    ``support`` is the PID's declared support map. With one, its own bytes and the bytes it
    marks as carrying no signal leave ``unmapped``, ``BITS`` only counts marked bits, and
    defined signals reading unmarked positions are reported in ``outside_map``. Without one
    the result is exactly what it always was.
    """
    data_idx = mappable_data_indices(payload_hex, sfb)
    frame_len = wican_frame_len(payload_hex)
    covered: set[int] = set()
    all_bits: dict[int, set[int]] = {}
    past_end: list[PastEnd] = []
    for name, pdef in parameters.items():
        expr = pdef.get("expression", "")
        if not expr:
            continue
        refs = extract_byte_indices(expr)
        covered |= refs
        beyond = sorted(i for i in refs if i >= frame_len)
        if beyond:
            past_end.append({"signal": str(name), "bytes": beyond})
        for b, bits in declared_bits(pdef).items():
            all_bits.setdefault(b, set()).update(bits)

    unmapped = [i for i in data_idx if i not in covered]

    # Bytes covered only by unverified params — mapped, but still needing confirmation.
    verified_covered = set(mapped_offsets(parameters, include_unverified=False))
    unverified_mapped = [i for i in data_idx if i in covered and i not in verified_covered]

    incomplete: list[BitfieldGap] = []
    for b, bits in sorted(all_bits.items()):
        if b not in data_idx or len(bits) >= 8:
            continue
        # A whole-byte read does NOT excuse the gap: `DEBUG_*_FLAGS`-style raw
        # bytes coexist with per-bit params by convention, and suppressing here
        # hid genuinely undecoded bits on the profile's most-captured bitfields.
        # Flag it instead and let the reader judge.
        also_whole = any(
            references_full_byte(p.get("expression", ""), b) for p in parameters.values()
        )
        incomplete.append(
            {
                "byte": b,
                "have": sorted(bits),
                "missing": [x for x in range(8) if x not in bits],
                "also_whole": also_whole,
            }
        )

    out: PidAnalysis = {
        "data_bytes": len(data_idx),
        "payload_len": len(payload_hex) // 2,
        "frame_len": frame_len,
        "unmapped": unmapped,
        "unverified_mapped": unverified_mapped,
        "incomplete_bitfields": incomplete,
        "past_end": past_end,
    }
    if support is not None:
        payload = bytes.fromhex(payload_hex)
        resolved = resolve(support, payload, 1 + sfb)
        if resolved is None:
            out["support_map_past_end"] = True
        elif support.unit == "field":
            _apply_field_map(out, resolved, parameters, payload, 1 + sfb)
        else:
            _apply_support_map(out, resolved, parameters, payload)
    return out


def _apply_field_map(
    out: PidAnalysis, rm: ResolvedMap, parameters: dict, payload: bytes, header: int
) -> None:
    """Fold a field map into ``out``: split the record, drop fill, flag reads of unmarked ones.

    One payload cannot show which bytes never change, so the split leans on the defined
    signals alone; only a unique split settles which bytes are fill.
    """
    to_wican = payload_index_to_wican(list(payload))
    to_index = {w: i for i, w in to_wican.items()}
    reads = {
        str(name): {to_index[w] - header for w in extract_byte_indices(p.get("expression") or "")
                    if w in to_index}
        for name, p in parameters.items()
    }  # fmt: skip
    known = known_fields(s for s in reads.values() if s)
    decl = rm.decl
    order = "lsb" if decl.order == "lsb" else "msb"
    fit = solve_fields([payload[header:]], known, at=decl.at, length=decl.length, order=order)
    map_bytes = sorted(to_wican[i] for i in rm.map_indices)
    fill = sorted(to_wican[header + o] for o in (fit.fill if fit else ()))
    skip = {*map_bytes, *fill}
    out["unmapped"] = [b for b in out["unmapped"] if b not in skip]
    out["outside_map"] = []
    finding: SupportMapFinding = {
        "unit": decl.unit,
        "mask": rm.mask_hex,
        "map_bytes": map_bytes,
        "not_signal_bytes": fill,
    }
    if fit is not None:
        finding["fields"] = _field_split(fit, to_wican, header)
        out["outside_map"] = _unmarked_reads(fit, reads, to_wican, header)
    out["support_map"] = finding


def _field_split(fit: FieldFit, to_wican: dict[int, int], header: int) -> FieldSplit:
    data = [f for f in fit.fields if not f.is_map]
    return {
        "verdict": fit.verdict,
        "marked": fit.marked,
        "parameters": list(fit.field_counts),
        "defined": sum(1 for f in data if f.defined),
        "open": [
            [to_wican[header + f.start], to_wican[header + f.end - 1]]
            for f in data
            if f.marked and not f.defined
        ],
        "reason": fit.reason,
    }


def _unmarked_reads(
    fit: FieldFit, reads: dict[str, set[int]], to_wican: dict[int, int], header: int
) -> list[OutsideMap]:
    """Signals reading a parameter the unique split leaves unmarked (unsupported here)."""
    unmarked = {
        o for f in fit.fields if not f.marked and not f.is_map for o in range(f.start, f.end)
    }
    return [
        {"signal": name, "byte": to_wican[header + o], "bit": None, "continuation": False}
        for name, offs in reads.items()
        for o in sorted(offs & unmarked)
    ]


def _apply_support_map(out: PidAnalysis, rm: ResolvedMap, parameters: dict, payload: bytes) -> None:
    """Fold a resolved support map into ``out``: drop non-signals, find reads outside it."""
    to_wican = payload_index_to_wican(list(payload))
    to_index = {w: i for i, w in to_wican.items()}
    map_bytes = sorted(to_wican[i] for i in rm.map_indices)
    not_signal = sorted(to_wican[i] for i in rm.covered if not rm.is_signal_byte(i))
    skip = {*map_bytes, *not_signal}
    out["unmapped"] = [b for b in out["unmapped"] if b not in skip]

    gaps: list[BitfieldGap] = []
    for gap in out["incomplete_bitfields"]:
        index = to_index.get(gap["byte"])
        if index is None or index not in rm.covered:
            gaps.append(gap)
            continue
        marks, have = rm.signal_bits(index), set(gap["have"])
        if marks - have:
            gaps.append(
                {
                    "byte": gap["byte"],
                    "have": gap["have"],
                    "missing": sorted(marks - have),
                    "also_whole": gap["also_whole"],
                    "not_signals": sorted(set(range(8)) - marks - have),
                }
            )
    out["incomplete_bitfields"] = gaps

    outside: list[OutsideMap] = []
    for name, pdef in parameters.items():
        expr = pdef.get("expression") or ""
        for byte, bits in declared_bits(pdef).items():
            index = to_index.get(byte)
            if index is None:
                continue
            bad, cont = rm.outside(index, bits)
            outside += [
                {"signal": str(name), "byte": byte, "bit": k, "continuation": k in cont}
                for k in sorted(bad | cont)
            ]
        for byte in sorted(extract_byte_indices(expr)):
            index = to_index.get(byte)
            if (
                index in rm.covered
                and references_full_byte(expr, byte)
                and not rm.is_signal_byte(index)
            ):
                outside.append(
                    {"signal": str(name), "byte": byte, "bit": None, "continuation": False}
                )
    out["outside_map"] = outside
    out["support_map"] = {
        "unit": rm.decl.unit,
        "mask": rm.mask_hex,
        "map_bytes": map_bytes,
        "not_signal_bytes": not_signal,
    }


# ── Signal health (``--health``) ────────────────────────────────────────────

# A partner check that joins fewer rows than this is not evidence.
PARTNER_MIN_N = 30

SignalKey = tuple[str, str, str]  # (ECU, PID, signal)


def numeric_series(lp, params: dict) -> dict[str, list[TimePoint]]:
    """One series per signal of the PID, keyed by its bare name."""
    prefix = f"{lp.ecu}:{lp.pid}:"
    return {k.removeprefix(prefix): v for k, v in build_param_series(lp, params).items()}


def untimed_values(entries: list[CaptureEntry], name: str, param: dict) -> list[float]:
    """What the signal decodes to in captures that carry no time."""
    out: list[float] = []
    for e in entries:
        decoded = decode_payload(payload_to_wican_bytes(str(e["payload"])), {name: param}).get(name)
        if decoded and decoded.get("value") is not None:
            out.append(decoded["value"])
    return out


def signal_findings(
    name: str,
    param: dict,
    points: list[TimePoint],
    duplicates: dict[str, list[str]],
    untimed: list[CaptureEntry],
) -> list[Finding]:
    values = [tp.value for tp in points]
    found = [
        range_finding(values + untimed_values(untimed, name, param), param),
        constant_finding(values),
        session_level_finding(points),
        monotonic_finding(name, param, values),
    ]
    twins = duplicates.get(name)
    if twins:
        found.append(
            Finding(
                "duplicate", f"decodes the same value as {', '.join(twins)}", {"same_as": twins}
            )
        )
    return [f for f in found if f is not None]


def signed_findings(
    candidates: dict[SignalKey, list[TimePoint]], anchors: dict[str, list[TimePoint]]
) -> dict[SignalKey, Finding]:
    """For each byte that reads narrower signed, whether a partner fits the signed reading better."""
    prepared = {
        label: prepare_series(s) for label, s in anchors.items() if not is_trend_only(_values(s))
    }
    out: dict[SignalKey, Finding] = {}
    for key, points in candidates.items():
        signed = reads_narrower_signed(points)
        if signed is None:
            continue
        ecu, pid, _ = key
        own = f"{ecu}:{pid}:"
        others = {label: ps for label, ps in prepared.items() if not label.startswith(own)}
        found = best_partners(
            {"unsigned": prepare_series(points), "signed": prepare_series(signed)},
            others,
            DEFAULT_JOIN_TOL_S,
            PARTNER_MIN_N,
        )
        raw, fixed = found["unsigned"], found["signed"]
        span = (
            f"reads {_num(min(tp.value for tp in signed))} to {_num(max(tp.value for tp in signed))}"
            f" signed, {_num(min(_values(points)))} to {_num(max(_values(points)))} unsigned"
        )
        if not fixed:
            out[key] = Finding("signed", f"{span}; no partner signal to confirm", {})
        elif not raw or fixed[0].score > raw[0].score:
            was = f", unsigned r={raw[0].r:+.3f}" if raw else ""
            out[key] = Finding(
                "signed",
                f"{span}; signed fits {fixed[0].label} better (r={fixed[0].r:+.3f}{was})",
                {
                    "partner": fixed[0].label,
                    "r_signed": fixed[0].r,
                    "r_unsigned": raw[0].r if raw else None,
                },
            )
    return out


def _values(points: list[TimePoint]) -> list[float]:
    return [tp.value for tp in points]


def _num(x: float) -> str:
    return str(int(x)) if x == int(x) else f"{x:.4g}"
