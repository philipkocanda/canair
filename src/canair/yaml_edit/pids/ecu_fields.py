"""Editors for an ECU's own fields: ``identity:``, ``can_bus:``, ``iocontrol_scan_ranges:``,
``wake:`` and ``isotp:``.

The PID and signal editors are in :mod:`canair.yaml_edit.pids.params`. Each edit changes one field
or block, re-parses the YAML and restores the file on any failure, so the rest of the file stays
byte-for-byte the same. In ``isotp:`` (:data:`canair.transport.isotp_params.ECU_ISOTP_FIELDS`) a
value of ``None`` removes that field; removing the last one removes the block, so the ECU falls
back to the profile's ``isotp:`` block.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from canair.profile.model import Profile
from canair.transport.isotp_params import ECU_ISOTP_FIELDS
from canair.yaml_edit.text import (
    PidsEditError,
    _cut_block,
    _ecu_def_of,
    _find_ecu_block,
    _format_block_scalar,
    _format_inline_list_field,
    _format_scalar_field,
    _keyed_block,
    _remove_field_line,
    _replace_field_in_block_at,
    edit_ecu_text,
    locate_section,
)

# ── Identity field editor ─────────────────────────────────────────────────────
#
# The ``identity:`` block (part number, versions, protocol, notes, …) is normally filled by
# ``canair discover``/``identity``, but a few fields (free-text ``notes``, ``description``) are
# curated by hand. This editor keeps those surgical and validated too.


def set_identity_field(
    ecu_name: str, field: str, value: str, *, pids_dir: Path | None = None, profile: Profile
) -> Path:
    """Set a single field under ``ECU.identity`` (e.g. ``notes``/``description``).

    Adds the field if missing, replaces it in place if present. ``notes`` is
    rendered as a folded block scalar (multi-line safe); all other fields are
    written as quoted scalars. The write is verified by a YAML re-parse; on any
    failure the original file is restored.
    """
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", field or ""):
        raise PidsEditError(f"invalid identity field name {field!r}")
    if value is None or not str(value).strip():
        raise PidsEditError("value must not be empty")

    def transform(text: str) -> str:
        identity = locate_section(text, ecu_name, "identity")
        _, _, id_body_start, id_body_end, _ = identity
        block = text[id_body_start:id_body_end]
        if field == "notes":
            repl = _format_block_scalar(" " * 4, "notes", str(value))
        else:
            repl = _format_scalar_field(" " * 4, field, str(value))
        new_block = _replace_field_in_block_at(block, field, repl, indent=4)
        return text[:id_body_start] + new_block + text[id_body_end:]

    def checker(ecu_def: dict) -> None:
        identity = ecu_def.get("identity")
        if not isinstance(identity, dict):
            raise PidsEditError("identity: section missing after edit")
        got = identity.get(field)
        if got is None:
            raise PidsEditError(f"identity.{field} missing after edit")
        # Folded block scalars collapse newlines to spaces; compare normalized.
        if " ".join(str(got).split()) != " ".join(str(value).split()):
            raise PidsEditError(f"identity.{field} mismatch after edit")

    return edit_ecu_text(ecu_name, transform, checker, pids_dir=pids_dir, profile=profile)


def remove_identity_field(
    ecu_name: str, field: str, *, pids_dir: Path | None = None, profile: Profile
) -> Path:
    """Remove a single field from ``ECU.identity`` (the inverse of :func:`set_identity_field`).

    Drops the field and any block-scalar/nested continuation it owns. Raises if
    the field isn't present, so a typo is a loud failure rather than a silent
    no-op. The write is verified by a YAML re-parse; on any failure the original
    file is restored.
    """
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", field or ""):
        raise PidsEditError(f"invalid identity field name {field!r}")

    def transform(text: str) -> str:
        identity = locate_section(text, ecu_name, "identity")
        id_start, _, id_body_start, id_body_end, _ = identity
        existing = _keyed_block(text, field, 4, id_body_start, id_body_end)
        if not existing:
            raise PidsEditError(f"ECU {ecu_name!r} has no identity.{field}")
        # If this is the ONLY field, drop the whole ``identity:`` block — an
        # empty ``identity:`` key parses to None and reads as "no identity".
        sibling = re.compile(r"^ {4}[^\s#]", re.MULTILINE)
        others = [
            m
            for m in sibling.finditer(text, id_body_start, id_body_end)
            if not (existing[0] <= m.start() < existing[3])
        ]
        if not others:
            return _cut_block(text, id_start, id_body_end)
        block = text[id_body_start:id_body_end]
        new_block = _replace_field_in_block_at(block, field, [], indent=4)
        return text[:id_body_start] + new_block + text[id_body_end:]

    def checker(ecu_def: dict) -> None:
        identity = ecu_def.get("identity")
        if identity is None:
            return  # the field was the last one; the whole block is gone
        if not isinstance(identity, dict):
            raise PidsEditError("identity: section malformed after edit")
        if field in identity:
            raise PidsEditError(f"identity.{field} still present after edit")

    return edit_ecu_text(ecu_name, transform, checker, pids_dir=pids_dir, profile=profile)


# ── Top-level list-field editor ───────────────────────────────────────────────
#
# `can_bus` is a top-level ECU field (a sibling of tx_id/identity): a list of physical CAN bus
# segment codes, curated by hand, so it gets a surgical/validated editor too.


def set_can_bus(
    ecu_name: str, codes: list[str], *, pids_dir: Path | None = None, profile: Profile
) -> Path:
    """Set the top-level ``can_bus:`` list on an ECU (physical bus segment codes).

    Renders a flow (inline) list (``can_bus: [B-CAN, P-CAN]``) — short and
    readable for the handful of segment codes. Adds the field if missing,
    replaces it in place if present. The write is verified by a YAML re-parse;
    on any failure the original file is restored.
    """
    cleaned = [str(c).strip() for c in codes if str(c).strip()]
    if not cleaned:
        raise PidsEditError("can_bus must have at least one code")

    def transform(text: str) -> str:
        ecu_start, ecu_end = _find_ecu_block(text, ecu_name)
        # The ECU block body is everything after the `ECU:` header line; top-level
        # fields (tx_id/identity/can_bus/…) live at 2-space indent within it.
        header_end = text.find("\n", ecu_start)
        body_start = header_end + 1
        block = text[body_start:ecu_end]
        repl = _format_inline_list_field(" " * 2, "can_bus", cleaned)
        if re.search(r"^ {2}can_bus:", block, re.MULTILINE):
            new_block = _replace_field_in_block_at(block, "can_bus", repl, indent=2)
            return text[:body_start] + new_block + text[ecu_end:]
        # Absent — insert right after the `tx_id:` line (its natural home), so it
        # doesn't land at the very end of a long ECU block.
        tx_m = re.search(r"^ {2}tx_id:.*$", block, re.MULTILINE)
        insert_at = body_start + (tx_m.end() + 1 if tx_m else 0)
        payload = "".join(ln + "\n" for ln in repl)
        return text[:insert_at] + payload + text[insert_at:]

    def checker(ecu_def: dict) -> None:
        got = ecu_def.get("can_bus")
        if got != cleaned:
            raise PidsEditError(f"can_bus mismatch after edit (got {got!r})")

    return edit_ecu_text(ecu_name, transform, checker, pids_dir=pids_dir, profile=profile)


def _normalize_iocontrol_range(spec: str) -> str:
    """Normalize/validate a ``"START-END"`` hex range to canonical upper hex.

    Raises :class:`PidsEditError` on a malformed range so a bad CLI arg is caught
    before the file is touched.
    """
    parts = str(spec).strip().split("-")
    if len(parts) != 2:
        raise PidsEditError(f"range '{spec}' must be 'START-END' (e.g. B000-BFFF)")
    try:
        lo = int(parts[0], 16)
        hi = int(parts[1], 16)
    except ValueError as e:
        raise PidsEditError(f"range '{spec}' has non-hex bounds") from e
    if not 0 <= lo <= 0xFFFF or not 0 <= hi <= 0xFFFF:
        raise PidsEditError(f"range '{spec}' bounds must be within 0000-FFFF")
    if lo > hi:
        raise PidsEditError(f"range '{spec}' start must be <= end")
    return f"{lo:04X}-{hi:04X}"


def set_iocontrol_scan_ranges(
    ecu_name: str, ranges: list[str], *, pids_dir: Path | None = None, profile: Profile
) -> Path:
    """Set the top-level ``iocontrol_scan_ranges:`` list on an ECU.

    A curated list of ``"START-END"`` hex DID ranges the 0x2F scanner sweeps on
    this ECU (the make-neutral replacement for the old hardcoded HK zones).
    Renders a flow (inline) list; adds the field if missing, replaces it in
    place if present. Verified by a YAML re-parse; restores the original on any
    failure.
    """
    cleaned = [_normalize_iocontrol_range(r) for r in ranges if str(r).strip()]
    if not cleaned:
        raise PidsEditError("iocontrol_scan_ranges must have at least one range")

    field = "iocontrol_scan_ranges"

    def transform(text: str) -> str:
        ecu_start, ecu_end = _find_ecu_block(text, ecu_name)
        header_end = text.find("\n", ecu_start)
        body_start = header_end + 1
        block = text[body_start:ecu_end]
        repl = _format_inline_list_field(" " * 2, field, cleaned)
        if re.search(rf"^ {{2}}{field}:", block, re.MULTILINE):
            new_block = _replace_field_in_block_at(block, field, repl, indent=2)
            return text[:body_start] + new_block + text[ecu_end:]
        # Absent — insert right after the `tx_id:` line (its natural home).
        tx_m = re.search(r"^ {2}tx_id:.*$", block, re.MULTILINE)
        insert_at = body_start + (tx_m.end() + 1 if tx_m else 0)
        payload = "".join(ln + "\n" for ln in repl)
        return text[:insert_at] + payload + text[insert_at:]

    def checker(ecu_def: dict) -> None:
        got = ecu_def.get(field)
        if got != cleaned:
            raise PidsEditError(f"{field} mismatch after edit (got {got!r})")

    return edit_ecu_text(ecu_name, transform, checker, pids_dir=pids_dir, profile=profile)


# Canonical field order for a rendered `wake:` block (the ECU schema's wake properties).
WAKE_FIELD_ORDER = (
    "method",
    "prime_pid",
    "attempts",
    "interval_ms",
    "sleep_timer_ms",
    "session_mode",
    "notes",
)


def set_wake(
    ecu_name: str, fields: dict, *, pids_dir: Path | None = None, profile: Profile
) -> Path:
    """Set (or replace) the top-level ``wake:`` block on an ECU.

    ``fields`` is the wake mapping (``method`` required; ``prime_pid``/
    ``attempts``/``interval_ms``/``sleep_timer_ms``/``session_mode``/``notes``
    optional). Rendered as a nested block at 2-space indent, keys in the
    canonical schema order. Adds the block if missing (right after ``can_bus:``/
    ``vehicle_states:``/``tx_id:``), replaces it in place if present. The write is
    verified by a YAML re-parse; on any failure the original file is restored.
    """
    method = str(fields.get("method", "")).strip()
    if not method:
        raise PidsEditError("wake requires a 'method'")

    # Render in canonical order, dropping keys not supplied.
    lines: list[str] = ["  wake:"]
    _int_keys = {"attempts", "interval_ms", "sleep_timer_ms"}
    for key in WAKE_FIELD_ORDER:
        if key not in fields or fields[key] is None:
            continue
        val = fields[key]
        if key == "notes":
            lines.extend(_format_block_scalar(" " * 4, key, str(val)))
        elif key in _int_keys:
            # Bare integer (not quoted) so the schema's int check passes.
            lines.append(f"    {key}: {int(val)}")
        else:
            lines.append(_format_scalar_field(" " * 4, key, val))

    def transform(text: str) -> str:
        ecu_start, ecu_end = _find_ecu_block(text, ecu_name)
        header_end = text.find("\n", ecu_start)
        body_start = header_end + 1
        block = text[body_start:ecu_end]
        if re.search(r"^ {2}wake:", block, re.MULTILINE):
            new_block = _replace_field_in_block_at(block, "wake", lines, indent=2)
            return text[:body_start] + new_block + text[ecu_end:]
        # Absent — insert after can_bus:/vehicle_states:/tx_id: (whichever is
        # last present), so it sits with the other top-level ECU fields.
        anchor_end = body_start
        for anchor in ("vehicle_states", "can_bus", "tx_id"):
            m = re.search(rf"^ {{2}}{anchor}:.*$", block, re.MULTILINE)
            if m:
                anchor_end = body_start + m.end() + 1
                break
        payload = "".join(ln + "\n" for ln in lines)
        return text[:anchor_end] + payload + text[anchor_end:]

    def checker(ecu_def: dict) -> None:
        got = ecu_def.get("wake")
        if not isinstance(got, dict):
            raise PidsEditError("wake: block missing after edit")
        if got.get("method") != method:
            raise PidsEditError(f"wake.method mismatch after edit (got {got.get('method')!r})")

    return edit_ecu_text(ecu_name, transform, checker, pids_dir=pids_dir, profile=profile)


# ── isotp: ──────────────────────────────────────────────────────────────────────

ISOTP_FIELD = "isotp"

# Where a new block goes: after the last of these the ECU has, with the other transport keys.
_AFTER = ("addressing", "rx_id", "tx_id")


def _current(text: str, ecu_name: str) -> dict[str, Any]:
    """The ECU's ``isotp:`` block as it stands (empty when it has none)."""
    data = yaml.safe_load(text)
    block = _ecu_def_of(data if isinstance(data, dict) else {}, ecu_name).get(ISOTP_FIELD)
    return dict(block) if isinstance(block, Mapping) else {}


def set_ecu_isotp(
    ecu_name: str,
    values: Mapping[str, int | None],
    *,
    pids_dir: Path | None = None,
    profile: Profile,
) -> Path:
    """Set (an int) or remove (``None``) fields of an ECU's own ``isotp:`` block."""
    unknown = [k for k in values if k not in ECU_ISOTP_FIELDS]
    if unknown:
        raise PidsEditError(
            f"isotp.{unknown[0]} cannot be set per ECU (allowed: {', '.join(ECU_ISOTP_FIELDS)})"
        )
    if not values:
        raise PidsEditError("nothing to set: give at least one isotp field")
    # The block the edit must leave, worked out from the file it reads and judged by check().
    want: dict[str, int] = {}

    def transform(text: str) -> str:
        merged: dict[str, Any] = {**_current(text, ecu_name), **values}
        want.clear()
        want.update({k: int(merged[k]) for k in ECU_ISOTP_FIELDS if merged.get(k) is not None})
        lines = [f"  {ISOTP_FIELD}:"] + [f"    {k}: {v}" for k, v in want.items()]
        start, end = _find_ecu_block(text, ecu_name)
        body = text.find("\n", start) + 1
        if _keyed_block(text, ISOTP_FIELD, 2, body, end):
            block = text[body:end]
            if want:
                new = _replace_field_in_block_at(block, ISOTP_FIELD, lines, indent=2)
            else:
                new = _remove_field_line(block, ISOTP_FIELD, 2)
            return text[:body] + new + text[end:]
        if not want:
            return text
        at = body
        for key in _AFTER:
            anchor = _keyed_block(text, key, 2, body, end)
            if anchor:
                at = anchor.end if key == "addressing" else anchor.line_end + 1
                break
        return text[:at] + "".join(ln + "\n" for ln in lines) + text[at:]

    def check(ecu_def: dict) -> None:
        got = ecu_def.get(ISOTP_FIELD)
        if (dict(got) if isinstance(got, Mapping) else {}) != want:
            raise PidsEditError(f"{ISOTP_FIELD} mismatch after edit (got {got!r})")

    return edit_ecu_text(ecu_name, transform, check, pids_dir=pids_dir, profile=profile)
