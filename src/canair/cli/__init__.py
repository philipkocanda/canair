#!/usr/bin/env python3
# PYTHON_ARGCOMPLETE_OK
"""``canair`` — unified CAN/UDS/KWP2000 diagnostic reverse-engineering CLI.

A single entry point dispatching to subcommands (query, scan, decode,
captures, coverage, research, pids, validate, wican, bix, ...). Run
``canair <command> --help`` for command-specific help. The global options
(--profile, --profiles-dir, --variant, --revision) may come before or after
the command.

Belongs: the interface: the argument parser, the subcommand modules under ``cli/commands/`` (flags,
output and glue only) and the live runtime that connects a device and runs a command's operation.
Not here: anything a test could call without the CLI (it goes to the package that owns it) and
Textual apps (``tui/``).
Imports: every package below it. It is the only code that imports ``argparse``.
"""

from __future__ import annotations

import argparse
import os
import re
import signal
import sys
from typing import NoReturn

from canair.captures.io import CaptureFormatError, LegacyCaptureError
from canair.cli.args.categories import CategorizedHelpFormatter
from canair.cli.args.domain import apply_domain_tags
from canair.cli.args.notation import apply_display_zone
from canair.cli.commands import iter_command_modules
from canair.cli.first_run import run_first_run_setup, should_offer
from canair.cli.global_options import hoist_global_options, skip_leading_globals
from canair.cli.lock_notice import warn_if_connection_held
from canair.cli.profile_context import set_active
from canair.config.file import ALLOW_UNSAFE_KEY, ensure_config_dir, unsafe_allowed
from canair.core.edit_errors import EditError
from canair.core.prompt import PromptUnavailable
from canair.core.yaml_io import loader_summary
from canair.install import update_check
from canair.install.build_info import build_summary, full_version
from canair.migrations.devices import maybe_auto_migrate
from canair.privacy.sensitive import take_withheld_note
from canair.profile.model import ProfileError
from canair.render import ansi, glyphs, messages
from canair.safety.blocklist import SafetyBlocked

# Command groups that default to a kind when the token after them isn't a known
# sub-kind. Maps command -> (known kinds, default kind).
#
# The kind sets are duplicated from each command's subparsers because injection
# runs on raw argv, before a parser exists. A kind missing here is not an error —
# it is silently rewritten into the default kind and then rejected as a stray
# argument, which is why tests/contracts/test_cli_group_defaults.py pins each set against
# the real subparsers.
_GROUP_DEFAULTS = {
    # Only `uds` exists today; a `can` kind joins when raw-frame search is designed.
    "search": ({"uds"}, "uds"),
    "scan": ({"range", "iocontrol", "routines", "sessions", "memory"}, "range"),
    "ecu": ({"show", "add", "rename", "revisions", "set-variants"}, "show"),
    "dtc": ({"read", "log"}, "read"),
    # A bare token after `states` (e.g. `canair states READY`) is a state name to
    # look up (which ECUs are readable in it), routed through the `list` kind.
    "states": (
        {
            "list",
            "add",
            "rm",
            "rename",
            "set-description",
            "set-predicate",
            "set-implies",
            "set-excludes",
        },
        "list",
    ),
    # The uds/can domain-kind spine (ingest/list/analyze). A bare invocation
    # defaults to the mature domain-A (uds) surface, preserving muscle memory.
    "captures": (
        {
            "uds",
            "can",
            "migrate",
            "migrate-rx",
            "migrate-discover",
            "split-batched",
            "compact",
            "purge-sensitive",
            "migrate-variants",
            "merge-driver",
        },
        "uds",
    ),
    "correlate": ({"uds", "can"}, "uds"),
    "hunt": ({"uds", "can"}, "uds"),
    "investigate": ({"uds", "can"}, "uds"),
}

# Alias -> canonical command name for the group-default injection below, so a
# command alias (e.g. `cap` for `captures`) still gets its default kind injected.
# argparse resolves aliases itself, but _inject_default_subcommand runs on raw
# argv before argparse, so it must know the alias maps to a _GROUP_DEFAULTS key.
_GROUP_ALIASES = {"cap": "captures"}

# Intuitive-but-wrong top-level tokens that are really subcommands living under
# another command. When argparse rejects one as an invalid <command> choice, we
# append a pointer to where it actually lives, so a user typing `canair mode …`
# is steered to `canair wican mode` instead of only being shown the raw choice
# list. Keyed conservatively: every value must be a real command path.
_RELOCATED_COMMANDS = {
    "mode": "wican mode",
    "autopid": "wican autopid",
    "auto-pid": "wican autopid",
    "auto_pid": "wican autopid",
}

_INVALID_CHOICE_RE = re.compile(r"invalid choice: '([^']+)'")


def _relocation_hint(message: str) -> str | None:
    """A pointer to a relocated command, if ``message`` rejected one as <command>."""
    m = _INVALID_CHOICE_RE.search(message)
    if m is None:
        return None
    dest = _RELOCATED_COMMANDS.get(m.group(1))
    if dest is None:
        return None
    return f"hint: '{m.group(1)}' is not a canair command — try 'canair {dest}'."


class _CanairParser(argparse.ArgumentParser):
    """canair's parser class: every subcommand parser is one too (argparse reuses the class).

    It turns off abbreviated long options, so ``--lab`` is not silently read as ``--label``
    and a flag added later cannot change what an existing command line means. The top-level
    parser also points a relocated command to its real home.
    """

    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> NoReturn:
        hint = _relocation_hint(message)
        if hint is None:
            super().error(message)
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: {message}\n\n{hint}\n")


# Commands that manage/report versions themselves or shouldn't be interrupted by
# an update notice (they have their own output contract or run non-interactively).
_UPDATE_CHECK_SKIP_COMMANDS = {"update", "completion", "config"}


def _update_check_allowed(args) -> bool:
    """Whether to run the background update check / print a notice this run.

    Conservative, mirroring the first-run gate: interactive TTY only, a command
    that actually dispatches (not bare ``canair`` / ``--help`` / ``--version``),
    and not one of the self-managing commands.
    """
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        return False
    if getattr(args, "func", None) is None:
        return False
    if getattr(args, "command", None) in _UPDATE_CHECK_SKIP_COMMANDS:
        return False
    return True


def _rewrite_help_tokens(argv: list[str]) -> list[str]:
    """Accept a bare ``help`` word as a universal alias for ``-h``/``--help``.

    ``canair help``            -> ``canair -h``            (top-level help)
    ``canair help decode``     -> ``canair decode -h``     (command help)
    ``canair decode help``     -> ``canair decode -h``     (command help)
    ``canair captures uds help`` -> ``canair captures uds -h`` (kind help)

    Only a leading ``help`` (after any global options) or a trailing ``help``
    token is treated specially, so an argument that merely *contains* "help"
    (an ECU/PID/label value) is never clobbered. If ``-h``/``--help`` is already
    present, argv is returned unchanged.
    """
    if not argv or any(tok in ("-h", "--help") for tok in argv):
        return argv

    i = skip_leading_globals(argv)
    n = len(argv)

    # Leading `help [rest...]` -> `[rest...] -h` (rest may be empty = top-level).
    if i < n and argv[i] == "help":
        return [*argv[:i], *argv[i + 1 :], "-h"]

    # Trailing `... help` -> `... -h`.
    if argv[-1] == "help":
        return [*argv[:-1], "-h"]

    return argv


def _inject_default_subcommand(argv: list[str]) -> list[str]:
    """Make command groups default to a kind when none is given.

    `canair scan BMS`  -> `canair scan range BMS`   (bare = range wizard/sweep)
    `canair ecu BMS`   -> `canair ecu show BMS`      (bare = list/detail)
    `canair scan -h`   -> unchanged (show the group help)
    `canair ecu add …` -> unchanged (explicit kind).

    This keeps the pre-group muscle memory (`canair scan/ecu <ECU>`) working now
    that those are command groups.
    """
    i = skip_leading_globals(argv)
    n = len(argv)
    if i >= n:
        return argv
    group = _GROUP_DEFAULTS.get(_GROUP_ALIASES.get(argv[i], argv[i]))
    if group is None:
        return argv
    kinds, default_kind = group
    j = i + 1
    # A kind or a help flag already present → leave as-is.
    if j < n and (argv[j] in kinds or argv[j] in ("-h", "--help")):
        return argv
    # Otherwise inject the default kind right after the command.
    return [*argv[:j], default_kind, *argv[j:]]


class _VersionAction(argparse.Action):
    """``--version``, resolved only when actually asked for.

    The reported version is provenance-bearing — it names the branch and commit
    unless the code is exactly a release, and says where the copy came from (from
    source, a CI build, a local build). From a checkout that costs a ``git`` call
    (see :mod:`canair.install.build_info`). argparse's stock ``version`` action
    captures its string at ``add_argument`` time, i.e. while *building* the
    parser, which would tax every single canair invocation; this one defers the
    lookup to the flag's use.
    """

    def __init__(
        self,
        option_strings,
        dest=argparse.SUPPRESS,
        default=argparse.SUPPRESS,
        help=None,
    ):
        super().__init__(
            option_strings=option_strings, dest=dest, default=default, nargs=0, help=help
        )

    def __call__(self, parser, namespace, values, option_string=None):
        print(f"{parser.prog} {full_version()} ({build_summary()})")
        print(f"yaml: {loader_summary()}")
        parser.exit()


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level argument parser with all subcommands registered."""
    parser = _CanairParser(
        prog="canair",
        description=__doc__.split("Belongs:")[0].rstrip(),
        formatter_class=CategorizedHelpFormatter,
    )
    parser.add_argument(
        "-V",
        "--version",
        action=_VersionAction,
        help="Show the canair version, where this copy came from and which YAML loader it uses, and exit.",
    )
    parser.add_argument(
        "--profile",
        metavar="NAME|PATH",
        default=None,
        help="Vehicle profile to use (name or path). Overrides CANAIR_PROFILE / config.",
    )
    parser.add_argument(
        "--profiles-dir",
        metavar="DIR",
        default=None,
        help="Extra directory to search for vehicle profiles.",
    )
    parser.add_argument(
        "--variant",
        metavar="ID",
        default=None,
        help="The profile variant your car is (a variants.yaml ID): tags what you record "
        "and scopes analysis to that car's sessions (all / untagged also scope "
        "analysis). Overrides CANAIR_VARIANT.",
    )
    parser.add_argument(
        "--revision",
        metavar="ECU=ID",
        action="append",
        dest="revision_pins",
        default=None,
        help="Which revision an ECU of your car is (an ECU's revisions: ID), for one "
        "command: decides its definitions, tags what you record and scopes analysis to "
        "that revision's sessions. Repeat for several ECUs. Overrides a pin set with "
        "`profile use --pin`.",
    )
    subparsers = parser.add_subparsers(dest="command", metavar="<command>")

    for module in iter_command_modules():
        module.add_parser(subparsers)

    apply_domain_tags(subparsers)

    return parser


def _print_unsafe_banner() -> None:
    """Warn on every command while ``safety.allow_unsafe`` is on, so it is not left on."""
    if not unsafe_allowed():
        return
    rule = "═" * 72
    lines = [
        f"{glyphs.WARN} {rule}",
        f"{glyphs.WARN}  UNSAFE MODE IS ENABLED ({ALLOW_UNSAFE_KEY}: true)",
        f"{glyphs.WARN}  Live commands accept --unsafe, which can send requests that damage an ECU.",
        f"{glyphs.WARN}  Turn it off when you are done: canair config unset {ALLOW_UNSAFE_KEY}",
        f"{glyphs.WARN} {rule}",
    ]
    print(ansi.cerr("\n".join(lines), ansi.raw.BOLD + ansi.raw.YELLOW), file=sys.stderr)


# What a shell reports for a process that SIGPIPE ended, as `yes | head -1` does.
EXIT_BROKEN_PIPE = 128 + signal.SIGPIPE


def main(argv: list[str] | None = None) -> int:
    """Run one canair command. A reader that closes stdout early (`| head`) ends it quietly.

    Python ignores SIGPIPE, so a write to a closed pipe raises ``BrokenPipeError``. Only a
    stdout that fails to flush counts as the reader leaving: the same error from a device socket
    is a real failure and propagates. Restoring SIGPIPE instead would kill the process on a
    dropped device link, before a session could release its actuators.
    """
    try:
        code = _run(argv)
        sys.stdout.flush()
    except BrokenPipeError:
        if not _stdout_closed():
            raise
        _discard_stdout()
        return EXIT_BROKEN_PIPE
    return code


def _stdout_closed() -> bool:
    try:
        sys.stdout.flush()
    except BrokenPipeError:
        return True
    return False


def _discard_stdout() -> None:
    """Point stdout at the null device, so the flush at interpreter exit cannot fail again."""
    try:
        fd = sys.stdout.fileno()
    except (AttributeError, OSError, ValueError):
        return
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, fd)
    os.close(devnull)


def _run(argv: list[str] | None) -> int:
    parser = build_parser()

    if argv is None:
        argv = sys.argv[1:]
    argv = _rewrite_help_tokens(argv)
    argv = _inject_default_subcommand(argv)
    argv = hoist_global_options(parser, argv)

    try:
        import argcomplete

        argcomplete.autocomplete(parser)
    except ImportError:
        pass

    # After tab completion (which exits above), before anything else prints, --help included.
    _print_unsafe_banner()

    args = parser.parse_args(argv)

    # Ensure ~/.config/canair (and profiles/) exists so no manual setup is needed.
    seeded = ensure_config_dir()

    # One-time, best-effort migration of a legacy wican_addresses block to the
    # richer devices: form (never blocks; runtime precedence handles the rest).
    maybe_auto_migrate()
    apply_display_zone()

    # On a genuine first run, offer to pick or create a vehicle profile (only
    # when interactive and the command actually needs one).
    if should_offer(args, seeded=seeded):
        run_first_run_setup(args)

    # Resolve the active vehicle profile before dispatching.
    if (
        getattr(args, "profile", None) is not None
        or getattr(args, "profiles_dir", None) is not None
        or getattr(args, "variant", None) is not None
        or getattr(args, "revision_pins", None)
    ):
        try:
            set_active(args.profile, args.profiles_dir, args.variant, args.revision_pins)
        except ProfileError as e:
            messages.error(str(e))
            return 2

    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 1

    warn_if_connection_held(args)

    # Fire a non-blocking, cached update check (interactive only; opt-out via
    # config/env). Never blocks or affects the command's outcome.
    check_updates = _update_check_allowed(args)
    if check_updates:
        update_check.maybe_check_in_background()

    try:
        result = func(args)
    except (
        ProfileError,
        LegacyCaptureError,
        CaptureFormatError,
        SafetyBlocked,
        PromptUnavailable,
    ) as e:
        messages.error(str(e))
        return 2
    except EditError as e:
        # A rejected profile edit: the editor has already put the file back.
        messages.error(str(e))
        return 1
    finally:
        # A save whose every row was withheld printed no banner to carry the note.
        if note := take_withheld_note():
            print(note, file=sys.stderr)
    if check_updates:
        if notice := update_check.pending_notice():
            print(ansi.cerr(f"\u2191 {notice}", ansi.raw.DIM + ansi.raw.YELLOW), file=sys.stderr)
    return result if isinstance(result, int) else 0
