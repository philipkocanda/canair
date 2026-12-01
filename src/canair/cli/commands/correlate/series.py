"""Assembling the signal series a correlation run ranks.

Which ECU/PID specs are in scope, what their keep-modes imply about the data, and
the signal/byte/bit series built from them — plus the ``fill`` block every
``--json`` report carries, so a machine consumer can tell measured rows from
forward-filled ones.
"""

from __future__ import annotations

from canair.analysis.align import (
    load_signal_captures,
    payload_lengths,
)
from canair.analysis.columns import bit_columns, byte_columns, param_columns
from canair.analysis.cross_signal import (
    build_bit_series,
    build_byte_series,
    build_param_series,
)
from canair.analysis.fill import FillPolicy
from canair.captures.keepmode import scope_is_keep_changes, scope_is_keep_unique
from canair.cli.args.join import fill_summaries
from canair.cli.profile_context import active
from canair.ecus.pids import build_ecu_index, load_pids

NAME = "correlate"


def _fill_json(policy: FillPolicy, fills) -> dict:
    """The ``fill`` block every ``--json`` report carries.

    Machine consumers need the same "measured vs reconstructed" distinction the
    human report gets, or an agent reading a strong correlation cannot tell whether
    its rows were sampled or carried forward.
    """
    return {
        "mode": policy.mode,
        "max_hold_s": policy.max_hold_s,
        "signals": [f.as_json() for f in fills],
    }


def _scope_keep_flags(specs, since, until, state, label, entries) -> tuple[bool, bool]:
    """(has keep:unique, has keep:changes) across the captures in scope."""
    loaded = load_signal_captures(
        specs, since=since, until=until, state=state, label=label, entries=entries, profile=active()
    )
    has_unique = any(scope_is_keep_unique(lp.captures) for lp in loaded.values())
    has_changes = any(scope_is_keep_changes(lp.captures) for lp in loaded.values())
    return has_unique, has_changes


def _gather_series(
    specs,
    since,
    until,
    state,
    label,
    entries,
    want_bytes,
    want_bits=False,
    fill=None,
    tol_s=0.0,
    *,
    columns=False,
):
    """Build all signal series (params + optionally varying bytes/bits) for specs.

    Returns ``(series, payload_lens, fills)``. The ranked output mixes labels from
    every PID in scope, so the render layer needs each PID's payload length to
    resolve a WiCAN offset against the right frame layout (see
    notation.relabel_signal); ``fills`` names which PIDs contribute forward-filled
    run-length values, for the report header.

    ``columns`` returns each series prepared, in the column form of
    :mod:`canair.analysis.columns`, for a caller that only joins them.
    """

    loaded = load_signal_captures(
        specs,
        since=since,
        until=until,
        state=state,
        label=label,
        entries=entries,
        one_revision="correlate" if want_bytes or want_bits else None,
        profile=active(),
    )
    ecu_index = build_ecu_index(load_pids(profile=active()))
    if columns:
        params_of, bytes_of, bits_of = param_columns, byte_columns, bit_columns
    else:
        params_of, bytes_of, bits_of = build_param_series, build_byte_series, build_bit_series
    series: dict = {}
    for (ecu, pid), lp in loaded.items():
        if not lp.captures:
            continue
        params = ecu_index.get(ecu, {}).get("pids", {}).get(pid, {}).get("parameters", {})
        series.update(params_of(lp, params, fill=fill))
        if want_bytes:
            series.update(bytes_of(lp, fill=fill))
        if want_bits:
            series.update(bits_of(lp, fill=fill))
    fills = fill_summaries(loaded.values(), fill, tol_s) if fill is not None else []
    return series, payload_lengths(loaded), fills
