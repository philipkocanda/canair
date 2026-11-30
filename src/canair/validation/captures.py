"""captures/ validation — payload files vs captures_schema.json + soft warnings."""

import json
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator

from canair.captures import io as capture_io
from canair.captures.clock import (
    day_shape,
    parse_day,
    parse_start,
    session_clock,
    utc_clock,
)
from canair.captures.payload_corpus import load_payload_corpus
from canair.captures.sensitive_purge import sensitive_findings
from canair.ecus.registry import SENTINELS, build_rx_index, parse_ecu_ref
from canair.privacy.sensitive import profile_set
from canair.profile.model import Profile
from canair.render.clock import format_epoch
from canair.states.implies import contradictory_states
from canair.states.predicates import StatePredicateError, StateRule
from canair.states.vocabulary import load_states, state_names
from canair.uds.memory import MEMORY_SIGNAL_MAX_BYTES, exceeds_signal_cap
from canair.uds.payload import payload_echo_mismatch, payload_not_hex

from ._common import CAPTURES_SCHEMA_FILE, DEPRECATED_FIELDS
from .capture_schema import CaptureSchemaChecker
from .link_events import link_event_warnings
from .misfiled import misfile_warnings
from .report import CapturesReport, CaptureWarning, FileFindings, LegacyClockReport
from .unsplit import unsplit_batch_warnings
from .variant_tags import variant_tag_report


def load_valid_rx_addrs(profile: Profile) -> set[int]:
    """Set of valid ECU CAN response addresses (each ECU's resolved ``rx_id``)."""

    return set(build_rx_index(profile=profile))


def _path_str(abs_path) -> str:
    """Render a jsonschema error path (deque) as e.g. sessions[0].captures[3].ecu."""
    out = ""
    for part in abs_path:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else part
    return out or "<root>"


def validate_captures_file(
    path: Path, validator: Validator | CaptureSchemaChecker, rx_addrs: set[int]
) -> list[str]:
    if not isinstance(validator, CaptureSchemaChecker):
        validator = CaptureSchemaChecker(validator.schema)
    errors: list[str] = []
    try:
        data = capture_io.load_capture_file(path)
    except ValueError as e:
        return [f"unreadable: {e}"]

    # Schema validation (structure, types, required/allowed fields, patterns).
    for at, err in sorted(validator.errors(data), key=lambda found: found[0]):
        loc = _path_str(at)
        # Nicer message for known-deprecated fields flagged by additionalProperties.
        dep = DEPRECATED_FIELDS & set(err.instance) if isinstance(err.instance, dict) else set()
        if err.validator == "additionalProperties" and dep:
            errors.append(f"{loc}: deprecated field(s): {sorted(dep)}")
        else:
            errors.append(f"{loc}: {err.message}")

    # Cross-file / cross-field checks not expressible in JSON Schema.
    if isinstance(data, dict):
        for si, session in enumerate(data.get("sessions", []) or []):
            if not isinstance(session, dict):
                continue
            date = session.get("date", "")
            if date:
                # Schema checks the shape; verify the leading date is a real
                # calendar date (a "-<suffix>" for same-day sessions is allowed).
                try:
                    datetime.strptime(str(date)[:10], "%Y-%m-%d")
                except ValueError:
                    errors.append(f"sessions[{si}]: date '{date}' is not a valid calendar date")
                if path.stem != date:
                    errors.append(
                        f"sessions[{si}]: date '{date}' doesn't match filename '{path.stem}'"
                    )
            errors.extend(_clock_form_errors(si, session))

            for ci, cap in enumerate(session.get("captures", []) or []):
                if not isinstance(cap, dict):
                    continue
                ecu = capture_io.capture_rx(cap) or None
                if ecu and str(ecu).lower() not in SENTINELS:
                    rx = parse_ecu_ref(ecu)
                    if rx is not None and rx not in rx_addrs:
                        errors.append(
                            f"sessions[{si}].captures[{ci}].rx: response address "
                            f"'{ecu}' is not a known ECU response address"
                        )

    return errors


def _clock_form_errors(si: int, session: Mapping[str, Any]) -> list[str]:
    """A UTC session's date must be its start's, and no row may use the other clock's field."""
    start = session.get("start")
    utc = start is not None
    errors: list[str] = []
    if utc:
        start_ms = parse_start(start)
        day = utc_clock(start_ms).day if start_ms is not None else None
        if day is not None and str(session.get("date", "")) != day.isoformat():
            errors.append(
                f"sessions[{si}]: date '{session.get('date')}' is not the UTC date of its "
                f"start '{start}'"
            )
    wrong = "time" if utc else "t_ms"
    bad = sum(
        1 for cap in session.get("captures", []) or [] if isinstance(cap, dict) and wrong in cap
    )
    if bad:
        form = "has a start" if utc else "has no start"
        errors.append(
            f"sessions[{si}]: {bad} capture(s) store '{wrong}', but the session {form}: a "
            "session never mixes the two clock forms"
        )
    return errors


def check_captures(
    strict: bool = False,
    max_untimed: int | None = None,
    show_untimed: bool = False,
    max_untagged: int | None = None,
    *,
    profile: Profile,
) -> CapturesReport:
    """Check every capture file of the active profile: errors first, then the soft warnings."""
    # Every check below reads the same files; parse each one once.
    with capture_io.reading_once():
        return _check_captures(strict, max_untimed, show_untimed, max_untagged, profile=profile)


def _check_captures(
    strict: bool,
    max_untimed: int | None,
    show_untimed: bool,
    max_untagged: int | None,
    *,
    profile: Profile,
) -> CapturesReport:
    with open(CAPTURES_SCHEMA_FILE) as f:
        schema = json.load(f)
    Draft202012Validator.check_schema(schema)
    validator = CaptureSchemaChecker(schema)
    rx_addrs = load_valid_rx_addrs(profile=profile)

    prof = profile
    # Both layers are validated: a layered profile's base holds captures the user
    # cannot edit, but a schema break there still breaks every analysis, so
    # `validate captures` must report it rather than only auditing the overlay.
    files: list[Path] = []
    for layer in prof.capture_layers:
        if not layer.is_dir():
            continue
        capture_io.ensure_migrated(layer)
        files.extend(capture_io.iter_capture_files(layer))

    report = CapturesReport(strict=strict, max_untimed=max_untimed, show_untimed=show_untimed)
    if not files:
        return report
    report.n_files = len(files)

    # State vocabulary for soft warnings (empty when no vehicle_states.yaml → no warnings).
    vocab = {n.lower() for n in state_names(profile=profile)}

    # excludes: declarations, for the sequenced-session warning. Empty (or a
    # profile whose states fail to load) simply disables that check.
    try:
        state_rules = [r for r in load_states(profile=profile) if r.excludes]
    except StatePredicateError:
        state_rules = []

    # Cross-file: a reply saved under the wrong ECU, or a multi-DID reply saved whole under one
    # DID, only stands out against the whole corpus. Load it once for both checks.
    corpus = load_payload_corpus(files)
    misfiled = misfile_warnings(files, corpus=corpus, profile=profile)
    unsplit = unsplit_batch_warnings(files, corpus=corpus, profile=profile)

    sset = profile_set(prof)
    for path in files:
        errors = validate_captures_file(path, validator, rx_addrs)
        errors += sensitive_findings(path, sset)
        errors += _oversized_memory_errors(path)
        warnings: list[CaptureWarning] = (
            _capture_state_warnings(path, vocab, state_rules) if vocab else []
        )
        warnings += _capture_echo_warnings(path)
        warnings += _capture_nonhex_warnings(path)
        warnings += _capture_quality_warnings(path)
        warnings += link_event_warnings(path)
        warnings += misfiled.get(path, [])
        warnings += unsplit.get(path, [])
        # Missing-time on payload captures: an error under --strict (new-data
        # gate). Otherwise the grandfathered rows are a single tracked COUNT (the
        # footer + the --max-untimed ratchet), not a per-file warning stream — 284
        # identical untimed lines otherwise drown the handful of echo/quality
        # warnings that need attention. --show-untimed opts back into per-file detail.
        time_gaps = _capture_missing_time_warnings(path)
        report.total_time_gaps += len(time_gaps)
        strict_gaps = time_gaps if strict else []
        if not strict and show_untimed:
            warnings += time_gaps
        found = FileFindings(path.name, errors, strict_gaps, warnings)
        # Only files with something to report are kept — a clean profile can
        # hold hundreds of capture files, so the "OK" lines would bury the signal.
        if not found.error_count and not warnings:
            continue
        report.files.append(found)
        report.total_errors += found.error_count
        report.total_warnings += len(warnings)

    report.tags = variant_tag_report(files, prof, max_untagged)
    report.total_warnings += report.tags.warnings
    report.legacy = legacy_clock_report(files)
    return report


def legacy_clock_report(files: list[Path]) -> LegacyClockReport:
    """The timed sessions still on the legacy clock, and those across a repeated hour.

    A legacy session stores local times with no zone, so a join reads them in the reading
    machine's zone, and an hour that zone repeats reads as its first pass. The sessions that
    span such an hour are the ones whose joins can be wrong.
    """
    count = 0
    repeated: list[str] = []
    for path in files:
        for si, session in capture_io.load_sessions(path):
            if session.get("start") is not None:
                continue
            clock = session_clock(session)
            minutes = {
                int(offset) // 60_000
                for cap in capture_io.session_captures(session, path, si)
                if (offset := clock.row(cap)[0]) is not None
            }
            if not minutes:
                continue
            count += 1
            day = parse_day(session.get("date"))
            if day is not None and minutes & day_shape(day).repeated:
                repeated.append(f"{path.name}[{si}]")
    return LegacyClockReport(count, tuple(repeated))


def session_captures_of(session: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """A session's captures that are objects (a malformed one is the schema check's finding)."""
    return [c for c in session.get("captures") or [] if isinstance(c, Mapping)]


def _capture_state_warnings(
    path: Path, vocab: set[str], rules: list[StateRule] | None = None
) -> list[CaptureWarning]:
    """Soft warnings for a session's vehicle_states: vocabulary, then exclusivity.

    A session's ``vehicle_states`` is a list of tokens (e.g. [ready, parked]); a
    session is flagged only when *none* of its tokens is a known state name
    (case-insensitive). Never an error — this only nudges toward the
    standardized vehicle_states.yaml vocabulary.

    The second check needs the profile's ``excludes:`` declarations. A session
    tagged with a pair that cannot hold at one instant did not overlap, it
    *sequenced* — so its tokens describe a span of time rather than a reading,
    and every capture in it currently answers for states it was never in. That
    is only a warning while the session carries no ``state_spans`` timeline to
    resolve each capture against; once it does, the pair is expected and
    correct.
    """
    warnings: list[CaptureWarning] = []
    exclusive = list(rules or [])
    data = capture_io.load_capture_file(path)
    if not isinstance(data, dict):
        return warnings
    for si, session in enumerate(data.get("sessions", []) or []):
        if not isinstance(session, dict):
            continue
        states = session.get("vehicle_states")
        if not states:
            continue
        if not isinstance(states, list):
            warnings.append(CaptureWarning(f"sessions[{si}]", "vehicle_states must be a list"))
            continue
        tokens = [str(t).strip().lower() for t in states if str(t).strip()]
        if tokens and not any(t in vocab for t in tokens):
            warnings.append(
                CaptureWarning(
                    f"sessions[{si}]",
                    f"vehicle_states {states} has no token in the vehicle_states.yaml vocabulary",
                )
            )
        if exclusive and not _has_spans(session):
            for a, b in contradictory_states(exclusive, states):
                warnings.append(
                    CaptureWarning(
                        f"sessions[{si}]",
                        f"vehicle_states has the mutually exclusive pair {a}+{b} but no "
                        "state_spans timeline — every capture in it answers for both; "
                        "run: canair captures uds --backfill-state-spans",
                    )
                )
    return warnings


def _has_spans(session: Mapping[str, Any]) -> bool:
    """Whether a session carries a non-empty ``state_spans`` timeline."""
    block = session.get("state_spans")
    return isinstance(block, dict) and bool(block.get("spans"))


def _capture_quality_warnings(path: Path) -> list[CaptureWarning]:
    """Soft warnings for sessions recorded with dropped/stale ISO-TP frames.

    A session's ``quality`` footprint (written at capture time from the transport
    diagnostics recorder) records ``drop``/``stale`` counts — dropped, duplicated,
    out-of-order, or truncated multi-frame reads, and stale frames leaking between
    requests. Those are exactly the faults that silently corrupted multi-frame
    payloads before the ISO-TP reassembly hardening, so a non-zero count is a
    trustworthiness flag on that session's multi-frame captures. Reported as a
    warning, never an error — the payloads that survived the guards are fine; this
    only nudges you to re-capture if a multi-frame PID looks off. ``no_data``/
    ``bus``/``decode`` are non-answers (nothing was stored), so they don't warn.
    """
    warnings: list[CaptureWarning] = []
    data = capture_io.load_capture_file(path)
    if not isinstance(data, dict):
        return warnings
    for si, session in enumerate(data.get("sessions", []) or []):
        if not isinstance(session, dict):
            continue
        quality = session.get("quality")
        if not isinstance(quality, dict):
            continue
        drops = (quality.get("drop", 0) or 0) + (quality.get("stale", 0) or 0)
        if drops:
            transport = session.get("transport", "?")
            warnings.append(
                CaptureWarning(
                    f"sessions[{si}]",
                    f"recorded {drops} dropped/stale ISO-TP frame(s) during capture "
                    f"(transport={transport}) — multi-frame payloads in this session "
                    "may be unreliable",
                )
            )
    return warnings


def _capture_echo_warnings(path: Path) -> list[CaptureWarning]:
    """Soft warnings for captures whose payload doesn't echo their recorded PID.

    A UDS positive response echoes the request SID (+0x40) and identifier bytes;
    a ``6101…`` payload stored under a ``2102`` request is a stale/misfiled frame
    (the ELM327 leaks a previous request's late response into the next read — see
    ``canair.uds.payload.payload_echo_mismatch``). Reported as a warning, never an error,
    since free-form/raw captures and multi-frame quirks shouldn't hard-fail.
    """

    warnings: list[CaptureWarning] = []
    data = capture_io.load_capture_file(path)
    if not isinstance(data, dict):
        return warnings
    for si, session in enumerate(data.get("sessions", []) or []):
        if not isinstance(session, dict):
            continue
        for ci, cap in enumerate(session.get("captures", []) or []):
            if not isinstance(cap, dict):
                continue
            pid = cap.get("pid")
            payload = cap.get("payload")
            if not pid or not payload:
                continue
            reason = payload_echo_mismatch(str(pid), str(payload))
            if reason:
                warnings.append(
                    CaptureWarning(
                        f"sessions[{si}].captures[{ci}] "
                        f"({capture_io.capture_rx(cap) or '?'} {pid} @ {_where(session, cap)})",
                        reason,
                    )
                )
    return warnings


def _where(session: Mapping[str, Any], cap: Mapping[str, Any]) -> str:
    """When a capture was taken, for a warning: its time in the display zone, or ``?``."""
    return format_epoch(session_clock(session).row(cap)[1], "%H:%M:%S", "?", ms=True)


def _oversized_memory_errors(path: Path) -> list[str]:
    """One error per stored memory reply over the signal cap: a dump, which stays local.

    Nothing writes one (:mod:`canair.privacy.sensitive` withholds it at save), so a hit is a
    file from an older canair or a hand edit. ``contribute`` runs this check, so a dump
    can never be shared through ``captures/``.
    """
    found: list[str] = []
    data = capture_io.load_capture_file(path)
    for si, session in enumerate((data or {}).get("sessions") or []):
        caps = session.get("captures") if isinstance(session, dict) else None
        for ci, cap in enumerate(caps or []):
            if isinstance(cap, dict) and cap.get("payload") and exceeds_signal_cap(cap.get("pid")):
                found.append(
                    f"sessions[{si}].captures[{ci}]: memory read {cap.get('pid')} holds more than "
                    f"{MEMORY_SIGNAL_MAX_BYTES} bytes — a dump; remove it with "
                    "`canair captures uds --delete`"
                )
    return found


def _capture_nonhex_warnings(path: Path) -> list[CaptureWarning]:
    """Soft warnings for captures whose payload isn't a valid UDS byte string.

    Payloads are recorded by the tool as raw response hex, so a non-hex one
    (an ELM327 status string like ``NO DATA``, free-text notes, or a mixed
    hex+ASCII transcription) signals a mis-recorded capture — see
    ``canair.uds.payload.payload_not_hex``. Reported as a warning, never an error.
    """

    warnings: list[CaptureWarning] = []
    data = capture_io.load_capture_file(path)
    if not isinstance(data, dict):
        return warnings
    for si, session in enumerate(data.get("sessions", []) or []):
        if not isinstance(session, dict):
            continue
        for ci, cap in enumerate(session.get("captures", []) or []):
            if not isinstance(cap, dict):
                continue
            payload = cap.get("payload")
            if not payload:
                continue
            reason = payload_not_hex(str(payload))
            if reason:
                warnings.append(
                    CaptureWarning(
                        f"sessions[{si}].captures[{ci}] "
                        f"({capture_io.capture_rx(cap) or '?'} {cap.get('pid', '?')} "
                        f"@ {_where(session, cap)})",
                        reason,
                    )
                )
    return warnings


def _capture_missing_time_warnings(path: Path) -> list[CaptureWarning]:
    """Soft warnings for time-series (``payload``) captures with no usable ``time``.

    A payload capture is a time-series sample and should carry a timestamp so
    cross-signal time-alignment (``canair correlate``/``hunt``) can use it. One-shot
    ``scan_results``/``response`` captures are exempt — a timestamp was never
    meaningful there. Existing untimed payload rows are grandfathered (warning,
    not error, unless ``validate captures --strict``). See Tranche 2.6.
    """

    warnings: list[CaptureWarning] = []
    data = capture_io.load_capture_file(path)
    if not isinstance(data, dict):
        return warnings
    for si, session in enumerate(data.get("sessions", []) or []):
        if not isinstance(session, dict):
            continue
        clock = session_clock(session)
        for ci, cap in enumerate(session.get("captures", []) or []):
            if not isinstance(cap, dict) or not cap.get("payload"):
                continue  # only payload (time-series) captures; scans exempt
            if clock.row(cap)[1] is None:
                warnings.append(
                    CaptureWarning(
                        f"sessions[{si}].captures[{ci}] "
                        f"({capture_io.capture_rx(cap) or '?'} {cap.get('pid', '?')})",
                        "payload capture has no usable time (excluded from time-aligned analysis)",
                    )
                )
    return warnings
