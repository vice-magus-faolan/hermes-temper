# SPDX-License-Identifier: GPL-3.0-or-later
"""Passive hooks and CLI registration for Temper."""

from __future__ import annotations

import argparse
import atexit
import json
import sys
from datetime import date
from pathlib import Path

from .diagnose import render_report
from .evaluate import Window, compare
from .runtime import Collector, OUTCOMES, RETENTION_DAYS, Store, TOOL_CLASSES, render_status


def _utc_day(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a UTC date in YYYY-MM-DD form") from None
    if value != parsed.isoformat():
        raise argparse.ArgumentTypeError("expected a UTC date in YYYY-MM-DD form")
    return parsed


def _setup(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="temper_command", required=True)
    status = commands.add_parser("status", help="show collection state")
    status.add_argument("--json", action="store_true", dest="as_json")
    report = commands.add_parser("report", help="show what was blocked or unclassified, and on how many days")
    report.add_argument("--days", type=int, required=True, choices=range(1, RETENTION_DAYS + 1), metavar="N")
    report.add_argument("--json", action="store_true", dest="as_json", help="print all retained counts as JSON")
    comparison = commands.add_parser("compare", help="compare one observed tool outcome across UTC dates")
    comparison.add_argument("--tool", required=True, choices=sorted(TOOL_CLASSES.values()))
    comparison.add_argument("--outcome", required=True, choices=sorted(OUTCOMES))
    for name in ("baseline", "comparison"):
        comparison.add_argument(f"--{name}", required=True, nargs=2, type=_utc_day, metavar=("START", "END"))
    comparison.add_argument("--json", action="store_true", required=True)
    comparison.set_defaults(compare_parser=comparison)


def _compare_invocation() -> bool:
    # Pinned Hermes discovers this plugin before argparse runs. Match its command
    # prefix without treating a flag value or a chat prompt as a command.
    argv = sys.argv[1:]
    if argv[:2] == ["temper", "compare"]:
        return True
    if not argv or not argv[0].startswith("-"):
        return False
    # An accepted global flag can take a value or be abbreviated. Let the stock
    # top-level grammar decide, without parsing the comparison's own options.
    prefix = next((argv[:i + 1] for i in reversed(range(1, len(argv) - 1))
                   if argv[i:i + 2] == ["temper", "compare"]), None)
    if prefix is None:
        return False
    from hermes_cli._parser import build_top_level_parser, command_argv

    if command_argv(argv)[:2] == ["temper", "compare"]:
        return True  # also avoids reprinting top-level help on the common discovery path
    parser, commands, _ = build_top_level_parser()
    parser.exit_on_error = False
    commands.add_parser("temper", add_help=False)
    try:
        parsed, _ = parser.parse_known_args(prefix)
    except (argparse.ArgumentError, SystemExit):
        return False
    return parsed.command == "temper"


def _serve_compare(directory: Path, args: argparse.Namespace) -> int:
    try:
        result = compare(Store(directory), Window(*args.baseline), Window(*args.comparison),
                         tool=args.tool, outcome=args.outcome)
    except ValueError as exc:
        parser: argparse.ArgumentParser = args.compare_parser
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))
    return 0


def register(ctx) -> None:
    # Capture once: the background thread and CLI must never re-resolve a profile.
    directory = Path(ctx.state.data_dir).absolute()

    def serve(args: argparse.Namespace) -> int:
        if args.temper_command == "compare":
            return _serve_compare(directory, args)
        assert collector is not None
        if args.temper_command == "status":
            result = collector.status()
            print(json.dumps(result, sort_keys=True) if args.as_json else render_status(result))
        else:
            result = collector.report(args.days)
            print(json.dumps(result, sort_keys=True) if args.as_json else render_report(result))
        return 0

    collector = None if _compare_invocation() else Collector(directory)
    if collector is not None:
        atexit.register(collector.close)

        def close() -> None:
            atexit.unregister(collector.close)
            collector.close()

        ctx.on_unload(close)
        ctx.register_hook("post_tool_call", collector.post_tool_call)
        ctx.register_hook("on_skill_lifecycle", collector.on_skill_lifecycle)
    ctx.register_cli_command("temper", "inspect passive Temper evidence", _setup, serve)
