"""Expected ``--json`` timestamps for test captures stored in local time."""

from __future__ import annotations

from datetime import UTC, datetime


def local_iso(text: str) -> str:
    """``YYYY-MM-DD HH:MM:SS[.fff]`` local wall time as the ISO 8601 UTC ``timestamp`` output."""
    moment = datetime.fromisoformat(text).astimezone(UTC)
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{moment.microsecond // 1000:03d}Z"
