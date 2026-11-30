"""Temporal vehicle-state spans: what the car was doing *when*, within one session.

A capture session's ``vehicle_states`` is a **union** over the whole recording — the
honest answer to "what did this session cover?", but the wrong answer to "what was
the car doing when this byte was sampled?". A single ``monitor --save`` run across a
drive → charge → drive trip is tagged ``DRIVING, CHARGING, …``, so filtering its
captures by ``CHARGING`` returns the driving ones too.

The fix is to model what is physically true: **vehicle state is piecewise constant in
time**. A span is one such piece — a start time plus the states that held from it
until the next span begins. Session #10 of the bundled Ioniq profile needs 52 spans
for 6,872 captures, so the temporal detail costs ~0.2% of the capture store.

Two deliberate shape choices:

* **A span carries only its start** (``at``), not a start *and* an end. Half-open
  intervals cannot express a gap, so there is never a "which span owns this capture?"
  question to arbitrate at read time — a question that *would* arise for spans
  recorded live, where a poll cycle that decodes nothing leaves a hole. They cannot
  express an overlap either, so the representation is total by construction.
* **A span's start is on its session's clock**, in the form the session stores
  (:mod:`canair.captures.clock`): ``at_ms``, the milliseconds since the session's UTC
  ``start``, or on a legacy session ``at``, an ``HH:MM:SS[.fff]`` time of day as its
  captures' ``time`` is stored.

This module is a **pure leaf**: no capture-model, profile or numpy imports, so the
raw-CAN broadcast domain can reuse it unchanged (same discipline as
:mod:`canair.analysis.counters`). Building spans from stored captures is
:mod:`canair.captures.state_inference`'s job; resolving a capture *through* them is
:func:`state_resolver`'s, and :mod:`canair.captures.store` puts the answer on each row.
"""

from __future__ import annotations

from bisect import bisect_right
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

from canair.states.tokens import state_tokens

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence


class StateSpan(TypedDict):
    """One piece of a session's timeline: the states holding from its start onward.

    Mirrors the ``state_spans`` item in ``src/canair/schema/captures_schema.json``: a UTC
    session's span starts at ``at_ms``, a legacy one's at ``at``.
    ``states`` may legitimately be empty — "nothing matched here" is a different
    answer from "no information", and :func:`states_at` keeps them distinct.
    """

    at: NotRequired[str]
    at_ms: NotRequired[int]
    states: list[str]


def parse_time_key(raw: Any) -> float | None:
    """Seconds-since-midnight ordering key for an ``HH:MM:SS[.fff]`` time, or None.

    Spans and captures are compared on this rather than lexicographically: string
    order is only correct while every hour is zero-padded, which an imported capture
    need not honour.
    """
    if raw is None:
        return None
    parts = str(raw).strip().split(":")
    if not 2 <= len(parts) <= 3:
        return None
    try:
        hours = int(parts[0])
        minutes = int(parts[1])
        seconds = float(parts[2]) if len(parts) == 3 else 0.0
    except ValueError:
        return None
    return hours * 3600.0 + minutes * 60.0 + seconds


def build_spans(observations: Iterable[tuple[Any, Sequence[str]]]) -> list[StateSpan]:
    """Coalesce timed state observations into spans, in chronological order.

    ``observations`` are ``(at, states)`` pairs — typically one per pseudo-cycle
    from :func:`canair.captures.state_inference.infer_state_spans`, or one per poll cycle
    from a live recording. ``at`` is an int ``at_ms`` (a UTC session) or an ``HH:MM:SS``
    time (a legacy one), and the span stores it in the same form. Consecutive observations
    carrying the *same* state set collapse into a single span, which is what makes the
    representation compact. Observations with an unparseable time are dropped (they cannot
    be placed on the timeline).

    ``states`` is compared as an ordered sequence, so a caller should hand over a
    canonically ordered list (``suggest_states`` returns vocabulary order) or two
    equivalent sets will fail to coalesce.
    """
    timed: list[tuple[float, int | str, list[str]]] = []
    for raw_at, states in observations:
        if type(raw_at) is int:
            key: float | None = float(raw_at) if raw_at >= 0 else None
            at: int | str = raw_at
        else:
            key, at = parse_time_key(raw_at), str(raw_at).strip()
        if key is None:
            continue
        timed.append((key, at, [str(s) for s in states or []]))
    timed.sort(key=lambda item: item[0])

    spans: list[StateSpan] = []
    for _key, at, states in timed:
        if spans and spans[-1]["states"] == states:
            continue
        spans.append(
            {"at_ms": at, "states": states}
            if type(at) is int
            else {"at": str(at), "states": states}
        )
    return spans


def span_keys(spans: Sequence[Mapping[str, Any]]) -> list[float]:
    """Sorted ordering keys for ``spans``, for repeated :func:`states_at` lookups.

    Resolving a whole session means one lookup per capture, so the caller hoists the
    key list out of the loop rather than re-parsing every span each time.
    """
    return [parse_time_key(s.get("at")) or 0.0 for s in spans]


def span_index(
    spans: Sequence[Mapping[str, Any]],
    when: Any,
    keys: Sequence[float] | None = None,
) -> int | None:
    """The position of the span holding at ``when``, or None when the timeline cannot answer.

    None for an absent/unparseable ``when``, for empty ``spans``, and for a time *before*
    the first span. A caller that resolves many captures against one session can key a
    cache on the position and build each span's state list once.
    """
    if not spans:
        return None
    key = parse_time_key(when)
    if key is None:
        return None
    if keys is None:
        keys = span_keys(spans)
    idx = bisect_right(keys, key) - 1
    return idx if idx >= 0 else None


def span_states(span: Mapping[str, Any]) -> list[str]:
    """The states of one span, as a fresh list of strings."""
    return [str(s) for s in state_tokens(span.get("states"))]


def states_at(
    spans: Sequence[Mapping[str, Any]],
    when: Any,
    keys: Sequence[float] | None = None,
) -> list[str] | None:
    """The states holding at ``when``, or None when the timeline cannot answer.

    Returns None for an absent/unparseable ``when``, for empty ``spans``, and for a
    time *before* the first span — all of which mean "no information". An empty list
    is a real answer: a span whose predicates matched nothing.

    Pass ``keys`` from :func:`span_keys` when resolving many captures against the
    same session.
    """
    idx = span_index(spans, when, keys)
    return None if idx is None else span_states(spans[idx])


def state_resolver(
    session_states: Sequence[str],
    spans: Sequence[Mapping[str, Any]],
    keys: Sequence[float] | None = None,
) -> Callable[[float | None], tuple[list[str], bool]]:
    """A function from a capture's position on the session clock to its states.

    The single seam that makes every state-aware analysis command temporally
    correct without changing any of them. A session's ``vehicle_states`` is a
    union over the whole recording, so using it per capture reports a drive's
    bytes as charging data; spans narrow it to the instant. The ladder:

    1. Spans cover this capture's timestamp → exact. An **empty** result is exact
       too ("nothing matched here"), so it is returned rather than falling
       through as if the lookup had missed.
    2. The session has at most one state → the union already *is* the per-capture
       truth. Exact.
    3. Otherwise (multi-state with no spans, or an untimed capture) → the union,
       flagged ``resolved=False``. The imprecision is reported, never assumed
       away: see :func:`unresolved_state_summary`.

    ``keys`` are the spans' positions in the unit the caller resolves in: the capture store
    passes milliseconds from its session clock (:mod:`canair.captures.clock`). They default to
    :func:`span_keys`, seconds since midnight. The function takes a position in that unit, or
    None for an untimed capture, and returns ``(states, resolved)``.

    Each distinct answer is built once, so the captures of one span share one list.
    Callers must not change it in place.
    """
    if spans and keys is None:
        keys = span_keys(spans)
    union = [str(s) for s in session_states]
    fallback = (union, len(union) <= 1)
    by_span: dict[int, tuple[list[str], bool]] = {}

    def resolve(when: float | None) -> tuple[list[str], bool]:
        if not spans or when is None or keys is None:
            return fallback
        idx = bisect_right(keys, when) - 1
        if idx < 0:
            return fallback
        answer = by_span.get(idx)
        if answer is None:
            answer = by_span[idx] = (span_states(spans[idx]), True)
        return answer

    return resolve


def resolve_capture_states(
    session_states: Sequence[str],
    spans: Sequence[Mapping[str, Any]],
    keys: Sequence[float] | None,
    when: Any,
) -> tuple[list[str], bool]:
    """One capture's states at the time of day ``when`` (see :func:`state_resolver`).

    ``keys`` are from :func:`span_keys`.
    """
    return state_resolver(session_states, spans, keys)(parse_time_key(when))


def span_state_union(spans: Sequence[Mapping[str, Any]]) -> set[str]:
    """Every state appearing in any span.

    The invariant a back-fill must preserve: this equals the session's recorded
    ``vehicle_states``, so spans are a strict *refinement* of the union rather than a
    contradiction of it. ``canair validate captures`` checks it.
    """
    out: set[str] = set()
    for span in spans:
        out.update(str(s) for s in state_tokens(span.get("states")))
    return out
