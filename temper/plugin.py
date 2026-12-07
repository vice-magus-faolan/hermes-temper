# SPDX-License-Identifier: GPL-3.0-or-later
"""Passive hooks and CLI registration for Temper."""

from __future__ import annotations

import argparse
import atexit
import json
from pathlib import Path

from .runtime import Collector, RETENTION_DAYS, render_status


def _setup(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="temper_command", required=True)
    status = commands.add_parser("status", help="show collection state")
    status.add_argument("--json", action="store_true", dest="as_json")
    report = commands.add_parser("report", help="report bounded recurrence evidence")
    report.add_argument("--days", type=int, required=True, choices=range(1, RETENTION_DAYS + 1), metavar="N")
    report.add_argument("--json", action="store_true", required=True)


def register(ctx) -> None:
    # Capture once: the background thread and CLI must never re-resolve a profile.
    collector = Collector(Path(ctx.state.data_dir).absolute())
    atexit.register(collector.close)

    def close() -> None:
        atexit.unregister(collector.close)
        collector.close()

    def serve(args: argparse.Namespace) -> int:
        if args.temper_command == "status":
            result = collector.status()
            print(json.dumps(result, sort_keys=True) if args.as_json else render_status(result))
        else:
            print(json.dumps(collector.report(args.days), sort_keys=True))
        return 0

    ctx.on_unload(close)
    ctx.register_hook("post_tool_call", collector.post_tool_call)
    ctx.register_hook("on_skill_lifecycle", collector.on_skill_lifecycle)
    ctx.register_cli_command("temper", "inspect passive Temper evidence", _setup, serve)
