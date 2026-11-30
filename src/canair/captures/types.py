"""TypedDicts for the on-disk capture-file shapes (``captures/*.json``).

The persisted capture store is machine-written by the ``canair.captures``
builders / the journal-reconcile path and read on every history-consuming
command. These TypedDicts mirror ``src/canair/schema/captures_schema.json`` 1:1 so
the shape is enforced by the ``ty`` type checker (a wrong key or a missing
required field fails the build) — the schema stays the runtime source of truth,
these are its static-typing companion.

Scope: the on-disk shapes, plus :class:`CaptureEntry` — the flattened
*in-memory* row that ``load_all_captures()`` produces (session metadata joined
onto each capture, with the on-disk ``rx`` address resolved to a short ``ecu``
name). That row is what every history-consuming command actually reads, so it is
modelled here rather than passed around as a bare ``dict``.
"""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

from canair.captures.actuations import Actuation
from canair.captures.keepmode import EntryKeepMode, PersistedKeepMode
from canair.captures.link_events import LinkEvent
from canair.states.spans import StateSpan

StateSpanSource = Literal["record", "live", "backfill"]
"""How a session's ``state_spans`` were produced (see :class:`StateSpans`)."""


class RespondingEntry(TypedDict):
    """One responder in a scan's ``scan_results.responding`` list.

    Keyed by ``did`` (DID/service scans) or ``rx`` (broadcast/discover scans) —
    the schema requires at least one of the two, which TypedDict can't express,
    so both are optional here and the ``anyOf`` is enforced by the JSON schema.
    A discover responder also carries ``tx``, the request id that was probed.
    """

    response: str
    did: NotRequired[str]
    tx: NotRequired[str]  # request id probed (discover)
    rx: NotRequired[str]  # CAN response address of the originating ECU
    notes: NotRequired[str]


class ScanResults(TypedDict, total=False):
    """The ``scan_results`` payload of a scan/discover capture."""

    responding: list[RespondingEntry]
    rejected: str
    notes: str


class Quality(TypedDict):
    """Transport data-quality footprint recorded at capture time.

    ``exchanges`` is always present; the error categories appear only when
    non-zero (NRCs are legitimate ECU answers and are not counted here).
    ``resyncs`` is not a response category — it counts transport realignments
    (recoveries) and is likewise only present when non-zero.
    """

    exchanges: int
    drop: NotRequired[int]
    stale: NotRequired[int]
    no_data: NotRequired[int]
    bus: NotRequired[int]
    decode: NotRequired[int]
    other: NotRequired[int]
    resyncs: NotRequired[int]


class CaptureRecord(TypedDict):
    """One capture: an ECU response address (``rx``) + PID and exactly one payload field.

    The schema requires exactly one of ``payload`` / ``response`` /
    ``scan_results`` (a ``oneOf`` TypedDict can't express); all three are
    NotRequired here and the constraint is enforced by the JSON schema.
    """

    rx: str  # CAN response address (the ECU's rx_id), e.g. "0x7EC"; or "broadcast"
    pid: str | int
    payload: NotRequired[str]
    response: NotRequired[str]
    scan_results: NotRequired[ScanResults]
    label: NotRequired[str]
    # A legacy session's local time of day. A UTC session stores t_ms instead.
    time: NotRequired[str]
    # Milliseconds since the session's start (a UTC session, see canair.captures.clock).
    t_ms: NotRequired[int]
    notes: NotRequired[str]
    # Wall-clock UDS round-trip in ms (transport + ECU, not pure ECU time).
    # Recorded only for single per-DID reads on the live query path; absent for
    # batched multi-DID reads, monitor --save, scans, and imports. Comparable
    # only within the same session `transport`.
    elapsed_ms: NotRequired[int]


class StateSpans(TypedDict):
    """A session's ``state_spans`` block: the spans plus what produced them.

    Provenance is nested with the data it describes rather than added as sibling
    ``state_spans_*`` session keys, so one concept stays one field. ``source``
    matters at write time: a back-fill must never overwrite ``live`` spans, since
    the live evaluation saw signals a stored capture may not have preserved.
    """

    spans: list[StateSpan]
    source: NotRequired[StateSpanSource]
    version: NotRequired[str]


AttributionSource = Literal["selected", "alias", "only", "migrated", "asserted"]
"""How a session's ``variant`` tag was decided (see :class:`Attribution`)."""

RevisionAttributionSource = Literal["pinned", "only", "detected", "migrated", "asserted"]
"""How one ECU's revision tag was decided: ``pinned`` (``--revision`` or a config pin),
``only`` (the only revision the car can carry), ``detected`` (from the ECU's own
answers), ``migrated`` or ``asserted``."""


class Attribution(TypedDict, total=False):
    """Where a session's tags came from, per tagged field.

    ``selected``: the recording named the car (``--variant``, ``CANAIR_VARIANT`` or the
    config); ``alias``: implied by the old profile name it was recorded under (shown as
    unconfirmed); ``only``: the profile declares one variant;
    ``migrated``: stamped onto existing history by ``captures migrate-variants``;
    ``asserted``: set afterwards with ``captures uds --set-variant``.
    """

    variant: AttributionSource
    # Per ECU: how its revision tag was decided.
    revisions: dict[str, RevisionAttributionSource]


class SessionMeta(TypedDict, total=False):
    """The optional metadata fields of a :class:`CaptureSession`.

    Split out so a builder can *accumulate* only the fields it actually has —
    every write checked against this shape — and then splat them into the session
    literal (``{"date": …, "label": …, **meta, "captures": …}``). That yields a
    fully-typed :class:`CaptureSession` while preserving the schema's on-disk field
    order, which a single typed literal can't express (a conditional key can't
    appear in a literal, and appending after construction would put the large
    ``captures`` array before the small metadata fields).

    The alternative the builders used before was an untyped ``dict`` plus
    ``cast(CaptureSession, …)`` at return — which type-checked nothing at all: a
    write of ``session["keep_mode"] = "all"`` (a value the schema forbids) passed
    silently. :class:`CaptureSession` inherits these fields rather than repeating
    them, so the two can't drift.
    """

    vehicle_states: list[str]
    state_spans: StateSpans
    notes: str
    # Only the two dedup policies are recordable; `all`/`last` applied no dedup,
    # so the field is omitted rather than claiming one (see keepmode.py).
    keep_mode: PersistedKeepMode
    transport: str
    quality: Quality
    # When the recording could not see the car (see canair.captures.link_events).
    link_events: list[LinkEvent]
    # What the recording switched on the car (see canair.captures.actuations).
    actuations: list[Actuation]
    # The profile variant (variants.yaml ID) the recorded car is, and how that was decided.
    variant: str
    # ECU name -> its revision, for each captured ECU that declares several.
    revisions: dict[str, str]
    attribution: Attribution


class CaptureSession(SessionMeta):
    """One recording session: metadata + its list of captures.

    Required fields here; the optional metadata is inherited from
    :class:`SessionMeta` (a ``total=False`` base keeps its keys optional).
    """

    date: str
    label: str
    captures: list[CaptureRecord]
    version: NotRequired[str]
    # The UTC instant the recording opened (canair.captures.clock). Absent on a legacy session.
    start: NotRequired[str]


class CaptureFile(TypedDict):
    """A whole ``captures/YYYY-MM-DD.json`` document."""

    sessions: list[CaptureSession]


class CaptureEntry(TypedDict):
    """One flattened ``(session, capture)`` row from ``load_all_captures()``.

    The read-side counterpart to the on-disk shapes above: each session's metadata
    is denormalised onto every capture so the analysis commands
    (``decode``/``correlate``/``hunt``/``investigate``/``align``) can filter and
    time-align without walking the file structure.

    Naming: ``ecu`` is the resolved canonical **short name** (``"IGPM"``), while
    the on-disk field is the CAN **response address** under ``rx`` — kept here as
    ``ecu_addr``. ``session_*`` keys carry the owning session's metadata;
    ``label``/``notes`` are the capture's own.

    **States are resolved per row, not copied from the session.** ``vehicle_states``
    is what held at *this capture's* timestamp, resolved through the session's
    ``state_spans`` by :func:`canair.states.spans.state_resolver`;
    ``session_states`` keeps the session-level union (what a session view wants);
    and ``states_resolved`` is False when the row had to fall back to that union,
    so the imprecision can be reported rather than assumed away.

    ``_session_idx``/``_capture_idx`` locate the row inside its source file, which
    is how in-place note edits and deletes address a capture. ``file`` is the
    *display* name (``"2026-08-05.json"``, ambiguous across profiles) and ``_path``
    the absolute path a mutation must actually open — the two differ once reads
    span more than one directory, so never rebuild a path by joining ``file`` onto
    a captures dir.

    Consumers that only *read* rows should accept ``Sequence[CaptureEntry]``, not
    ``list[CaptureEntry]``: ``list`` is invariant, so a ``list`` parameter refuses
    a ``list[CaptureEntry]`` argument wherever the annotation says ``list[dict]``,
    which makes the type impossible to adopt incrementally.
    """

    file: str
    date: str
    # -- the owning session's metadata, denormalised onto every row --
    session_start: str  # the session's ``start``, "" on a legacy session
    session_label: str
    session_version: str
    vehicle_states: list[str]  # resolved to this capture's own timestamp
    session_states: list[str]  # the session-level union
    states_resolved: bool  # False when the row fell back to the union
    session_notes: str
    session_variant: str  # "" when the session carries no variant tag
    session_revisions: dict[str, str]  # ECU -> revision tag ({} when none)
    keep_mode: EntryKeepMode  # "" when the session recorded no dedup policy
    transport: str
    quality: Quality | None
    # The session's link events, one list shared by every row of the session.
    session_link_events: list[LinkEvent]
    session_actuations: list[Actuation]
    # -- the capture itself --
    ecu: str  # resolved short name ("" when the rx address is unknown)
    ecu_addr: str  # raw CAN response address, e.g. "0x7EC"
    pid: str | int
    payload: str | None
    response: str | None
    scan_results: ScanResults | None
    notes: str
    time: str  # the stored legacy time string, "" on a UTC session: never read it
    # The capture's place on its session clock in ms and its instant in POSIX epoch seconds
    # (both None when untimed), derived once by the loader (canair.captures.clock).
    t_ms: float | None
    epoch_s: float | None
    label: str
    # -- locator within ``file`` (for in-place edit/delete) --
    _path: str
    _session_idx: int
    _capture_idx: int
