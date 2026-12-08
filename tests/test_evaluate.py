# SPDX-License-Identifier: GPL-3.0-or-later
"""Behavior of the Evaluate CLI on disposable profile evidence."""
from __future__ import annotations

import argparse
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Callable
from unittest.mock import patch

from temper.plugin import _setup, register
from temper.runtime import Collector
from test_temper import emit, flush, ready


class EvaluateTests(unittest.TestCase):
    def test_compare_cli_accepts_explicit_windows(self):
        parser = argparse.ArgumentParser(prog="hermes temper")
        _setup(parser)
        args = parser.parse_args([
            "compare", "--tool", "file_read", "--outcome", "error",
            "--baseline", "2026-12-01", "2026-12-02",
            "--comparison", "2026-12-03", "2026-12-04", "--json",
        ])
        self.assertEqual(args.temper_command, "compare")


class CompareEvidenceTests(unittest.TestCase):
    handler: Callable[[argparse.Namespace], int]
    today = date(2026, 12, 8)
    baseline = ("2026-12-01", "2026-12-02")
    comparison = ("2026-12-03", "2026-12-04")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "plugin-data" / "temper"
        self.parser = argparse.ArgumentParser(prog="hermes temper")

        def bind(_name, _help, setup, handler):
            setup(self.parser)
            self.handler = handler

        context = SimpleNamespace(state=SimpleNamespace(data_dir=self.directory), register_cli_command=bind)
        # Stock argparse accepts an abbreviated global option before the plugin command.
        with patch.object(sys, "argv", ["hermes", "--reas", "low", "temper", "compare"]):
            register(context)

    def query(self, baseline=None, comparison=None, *, tool="file_read", outcome="error"):
        now = datetime.combine(self.today, datetime.min.time(), timezone.utc)
        output = io.StringIO()
        with patch("temper.evaluate.datetime") as cli_clock, redirect_stdout(output):
            cli_clock.now.return_value = now
            args = self.parser.parse_args([
                "compare", "--tool", tool, "--outcome", outcome, "--json",
                "--baseline", *(baseline or self.baseline), "--comparison", *(comparison or self.comparison),
            ])
            self.assertEqual(self.handler(args), 0)
        return json.loads(output.getvalue())

    def open_producer(self):
        self.at(self.today.isoformat())
        collector = Collector(self.directory, clock=lambda: self.clock)
        self.addCleanup(collector.close)
        ready(collector)
        return collector

    def at(self, day):
        self.clock = datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()

    def test_dates_are_inclusive_and_zero_baseline_has_no_relative_change(self):
        producer = self.open_producer()
        for day, count, outcome in ((self.baseline[0], 2, "ok"), (self.baseline[1], 3, "ok"),
                                    (self.comparison[0], 2, "error"), (self.comparison[1], 3, "ok")):
            self.at(day)
            for index in range(count):
                emit(producer, f"{day}-{index}", status=outcome)
            emit(producer, f"{day}-0", status=outcome)  # native replay, not another attempt
            flush(producer)
        self.at(self.baseline[0])
        emit(producer, "unknown-other-tool", tool_name="search_files", status="not-classified")
        flush(producer)
        self.at("2026-12-05")
        emit(producer, "outside-both", status="error")
        flush(producer)

        result = self.query()
        self.assertEqual(result["state"], "compared")
        self.assertEqual((result["baseline"]["numerator"], result["baseline"]["classified_unique_denominator"],
                          result["baseline"]["rate"]), (0, 5, 0))
        self.assertEqual((result["comparison"]["numerator"], result["comparison"]["classified_unique_denominator"],
                          result["comparison"]["rate"]), (2, 5, .4))
        self.assertEqual(result["percentage_point_change"], 40)
        self.assertNotIn("relative_change", result)
        reverse = self.query(self.comparison, self.baseline)
        self.assertEqual((reverse["percentage_point_change"], reverse["relative_change"]), (-40, -1))

    def test_sparse_and_partial_windows_do_not_produce_deltas(self):
        producer = self.open_producer()
        self.at(self.baseline[0])
        for index in range(4):
            emit(producer, f"sparse-{index}")
        flush(producer)
        self.at(self.comparison[0])
        for index in range(5):
            emit(producer, f"admitted-{index}", status="ok")
        emit(producer, "ambiguous", tool_name="search_files", status="ok")
        emit(producer, "ambiguous", status="ok")
        emit(producer, "unknown", status="not-classified")
        emit(producer, None, status="ok")
        flush(producer)
        with patch("temper.runtime.MAX_ROWS", 1):
            emit(producer, "capacity-drop", status="ok")
            flush(producer)

        result = self.query()
        self.assertEqual(result["state"], "insufficient_evidence")
        self.assertEqual(result["reasons"], {"baseline": ["below_minimum_classified"],
                                            "comparison": ["known_partial_evidence"]})
        sample = result["comparison"]
        self.assertEqual((sample["numerator"], sample["classified_unique_denominator"]), (0, 5))
        self.assertEqual(sample["exclusions"], {"conflicting_identity": 1, "unknown_outcome": 1, "identity": 1})
        self.assertEqual(sample["drops"], {"capacity": 1})
        self.assertIsNone(result["coverage"]["pending_evidence"])
        self.assertIsNone(result["percentage_point_change"])
        self.assertNotIn("relative_change", result)

    def test_terminal_compare_uses_classified_deduplicated_terminal_replies(self):
        producer = self.open_producer()
        self.at(self.baseline[0])
        reply = {"output": "", "exit_code": 1, "error": None}
        for _ in range(2):
            emit(producer, "nonzero", tool_name="terminal", result=reply)
        emit(producer, "async", tool_name="terminal", status="ok",
             result={**reply, "exit_code": 0, "session_id": "native-background-id"})
        emit(producer, "other-tool")
        flush(producer)

        actual = self.query(tool="terminal", outcome="nonzero")
        self.assertEqual(actual["state"], "insufficient_evidence")
        sample = actual["baseline"]
        self.assertEqual((sample["numerator"], sample["classified_unique_denominator"], sample["rate"]), (1, 1, 1))
        self.assertEqual(sample["exclusions"]["unknown_outcome"], 1)

    def test_retention_and_coverage_are_distinct(self):
        producer = self.open_producer()
        boundary = self.today - timedelta(days=29)
        self.at(boundary.isoformat())
        for index in range(5):
            emit(producer, f"at-boundary-{index}")
        flush(producer)
        self.at(self.today.isoformat())
        for index in range(5):
            emit(producer, f"today-{index}")
        flush(producer)
        oldest = (boundary.isoformat(),) * 2
        over = ((boundary - timedelta(days=1)).isoformat(),) * 2
        result = self.query(oldest)
        self.assertEqual(result["baseline"]["classified_unique_denominator"], 5)
        self.assertEqual(result["reasons"], {"comparison": ["no_classified_observations"]})
        self.assertEqual(self.query(over)["reasons"], {"baseline": ["outside_retention"]})
        self.assertEqual(self.query(oldest, (self.today.isoformat(),) * 2)["reasons"],
                         {"comparison": ["utc_day_in_progress"]})
        tomorrow = (self.today + timedelta(days=1)).isoformat()
        self.assertEqual(self.query(oldest, (tomorrow, tomorrow))["reasons"], {"comparison": ["outside_retention"]})

    def test_invalid_windows_do_not_read_or_create_a_store(self):
        for baseline, comparison, tool in (
            (("20261201", "2026-12-02"), self.comparison, "file_read"),
            (("2026-12-03", "2026-12-02"), self.comparison, "file_read"),
            (self.baseline, (self.baseline[1], self.comparison[1]), "file_read"),
            (self.baseline, self.comparison, "not-allowlisted"),
        ):
            with self.subTest(baseline=baseline, comparison=comparison, tool=tool), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as failure:
                    self.query(baseline, comparison, tool=tool)
                self.assertEqual(failure.exception.code, 2)
        self.assertFalse(self.directory.exists())
