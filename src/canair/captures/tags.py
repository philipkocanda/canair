"""Variant tags against a profile: the tag a new recording gets, and the sessions a read keeps.

The rules every reader of a session's tags shares (scopes, twins, spreads) are
:mod:`canair.variants.tags`. The tag itself needs the profile's definitions (which ECUs have
several revisions, and which one this car has), so it is built here. So is the scope of a read
of the store (:func:`read_scope`): the selected car and the revisions its definitions were
resolved for.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NamedTuple

from canair.ecus.pids import load_raw_pids, revision_resolutions
from canair.ecus.revisions import determined_revisions
from canair.profile.model import Profile, ProfileError
from canair.render import messages
from canair.variants import VariantsError, load_variants
from canair.variants import tags as variant_tags
from canair.variants.revisions import declared
from canair.variants.tags import SCOPE_ALL, SCOPE_UNTAGGED, selected_variant

# How each way of selecting a variant is recorded on the session it tags.
_ATTRIBUTION = {"flag": "selected", "env": "selected", "config": "selected", "alias": "alias"}
# How each way of resolving a revision is recorded.
_REVISION_ATTRIBUTION = {
    "flag": "pinned",
    "config": "pinned",
    "only": "only",
    "detected": "detected",
}


def _revision_tags(profile: Profile) -> tuple[dict[str, str], dict[str, str]]:
    """``({ECU: revision}, {ECU: attribution})`` for every determined multi-revision ECU."""
    try:
        resolutions = revision_resolutions(profile)
        ecus = load_raw_pids(profile).get("ecus") or {}
    except Exception:
        return {}, {}
    revisions: dict[str, str] = {}
    sources: dict[str, str] = {}
    for name, res in resolutions.items():
        if res.revision is None or len(declared(ecus.get(name))) < 2:
            continue
        revisions[name] = res.revision
        sources[name] = _REVISION_ATTRIBUTION.get(res.source or "only", "only")
    return revisions, sources


def capture_tag(profile: Profile) -> dict[str, Any] | None:
    """The tag a new recording against ``profile`` gets, or None (left untagged).

    The revisions cover every determined ECU with several revisions;
    :func:`canair.variants.tags.narrow_to_captured` keeps only those a session actually captured.
    """
    variant = selected_variant(profile)
    revisions, rev_sources = _revision_tags(profile)
    if variant is None and not revisions:
        return None
    tag: dict[str, Any] = {}
    attribution: dict[str, Any] = {}
    if variant is not None:
        tag["variant"] = variant
        source = getattr(profile, "variant_source", None)
        attribution["variant"] = _ATTRIBUTION.get(source, "only")
    if revisions:
        tag["revisions"] = revisions
        attribution["revisions"] = rev_sources
    tag["attribution"] = attribution
    return tag


class ReadScope(NamedTuple):
    """Which stored sessions a read keeps: a ``--variant`` scope and the resolved revisions."""

    variant: str | None
    several: bool  # the profile declares more than one variant
    revisions: Mapping[str, str]  # ECU -> revision

    def keeps(self, session: Mapping[Any, Any]) -> bool:
        return variant_tags.in_scope(
            session, self.variant, several=self.several
        ) and variant_tags.revisions_in_scope(session, self.revisions)


# The scope of an explicit captures directory: it is read whole, whichever car is selected.
EVERY_SESSION = ReadScope(SCOPE_ALL, False, {})


def read_scope(profile: Profile) -> ReadScope:
    """The scope of a read of ``profile``'s own store."""
    try:
        variant, several = profile.variant, len(load_variants(profile)) > 1
    except (ProfileError, VariantsError):
        variant, several = SCOPE_ALL, False
    try:
        revisions = determined_revisions(profile)
    except ProfileError:
        revisions = {}
    return ReadScope(variant, several, revisions)


_noted_untagged: set[str | None] = set()


def note_untagged(count: int, scope: ReadScope) -> None:
    """Say once per process how ``count`` untagged sessions were treated in ``scope``."""
    variant = scope.variant
    if not count or variant in (SCOPE_ALL, SCOPE_UNTAGGED) or variant in _noted_untagged:
        return
    _noted_untagged.add(variant)
    how = f"read as {variant}" if variant else "left out, since no car is selected"
    messages.note(
        f"{count} untagged capture session(s) {how} — tag them with "
        "`canair captures migrate-variants` (or scope with --variant all/untagged)."
    )
