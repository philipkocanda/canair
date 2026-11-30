"""The ``display:`` config keys: the shared ``--notation`` flag, and the display zone.

The notations themselves (:class:`~canair.expression.notation.ByteNotation`) are protocol code; reading
the ``display.byte_notation`` config key and registering the flag are the CLI's part. The same
goes for ``display.timezone``: :mod:`canair.render.clock` converts, this module reads the key.
"""

from __future__ import annotations

from canair.config.file import get_config_key
from canair.expression.notation import ByteNotation
from canair.render import messages
from canair.render.clock import set_display_zone

TIMEZONE_KEY = "display.timezone"


def add_notation_arg(parser) -> None:
    """Register the shared ``--notation`` flag on an analysis command's parser.

    Default is ``None`` so :func:`resolve_notation` can fall back to the
    ``display.byte_notation`` config key (then ``wican``).
    """
    parser.add_argument(
        "--notation",
        choices=[n.value for n in ByteNotation],
        default=None,
        metavar="NAME",
        help="byte-index notation for output labels: wican (default), isotp, "
        "torque, bix. Overrides the display.byte_notation config key.",
    )


def resolve_notation(value: str | None) -> ByteNotation:
    """Effective notation: explicit ``--notation`` > ``display.byte_notation`` > wican."""
    if value:
        return ByteNotation(value)

    configured = get_config_key("display.byte_notation")
    if configured:
        try:
            return ByteNotation(str(configured))
        except ValueError:
            pass
    return ByteNotation.WICAN


def apply_display_zone() -> None:
    """Set the display zone from ``display.timezone`` (``local``, ``utc`` or a zone name).

    An unknown zone name is reported, and the system zone is used.
    """
    configured = get_config_key(TIMEZONE_KEY)
    try:
        set_display_zone(str(configured) if configured is not None else None)
    except ValueError as e:
        messages.warning(f"{TIMEZONE_KEY}: {e}; showing times in the system zone")
        set_display_zone(None)
