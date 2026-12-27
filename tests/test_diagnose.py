# SPDX-License-Identifier: GPL-3.0-or-later
"""Why calls were blocked or unclassified, on how many days, and upgrades of v0.1 evidence."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from scripts.native_verify import CANDIDATE, NAMESPACE, cli, report as cli_report
from temper.diagnose import HOOK_BLOCK_SOURCES, UNCLASSIFIED_REASONS, render_report
from temper.evaluate import Window, compare
from temper.runtime import Collector, MAX_DB_BYTES, MAX_ROWS, Store, _digest
from test_temper import emit, flush, ready

# Frozen from the v0.1.0 release. Do not derive these from the current schema.
V1_DDL = (
    "CREATE TABLE calls(id BLOB PRIMARY KEY, day TEXT NOT NULL, tool_class TEXT NOT NULL, "
    "outcome TEXT, conflicted INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID",
    "CREATE INDEX calls_day ON calls(day)",
    "CREATE TABLE daily(day TEXT NOT NULL, kind TEXT NOT NULL, label TEXT NOT NULL, "
    "flags INTEGER NOT NULL, count INTEGER NOT NULL, PRIMARY KEY(day, kind, label, flags)) WITHOUT ROWID",
    "CREATE TABLE private(slot INTEGER PRIMARY KEY CHECK(slot = 1), key BLOB NOT NULL) WITHOUT ROWID",
)
V1_INSERT = "INSERT INTO calls(id, day, tool_class, outcome) VALUES (?, ?, ?, ?)"
V1_KEY = bytes(range(32))
CANARY = "canary-01"
FOREGROUND = {"output": "reply-canary-01", "exit_code": 0, "error": None}


def identity(call: str) -> bytes:
    """The digest v0.1 stored for the native IDs used by ``emit``."""
    digest = _digest(V1_KEY, dict(session_id="session-identity-canary-01", turn_id="turn-identity-canary-01",
                                  tool_call_id=call))
    assert digest is not None
    return digest


def v1_store(directory: Path, calls: list[tuple[str, str, str, str | None]], *, key: bytes = V1_KEY) -> Path:
    directory.mkdir(parents=True, mode=0o700)
    directory.parent.chmod(0o700)
    db = directory / "temper.sqlite3"
    os.close(os.open(db, os.O_CREAT | os.O_EXCL, 0o600))
    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        for ddl in V1_DDL:
            conn.execute(ddl)
        conn.execute("INSERT INTO private VALUES (1, ?)", (key,))
        conn.executemany(V1_INSERT, [(identity(call), *rest) for call, *rest in calls])
        conn.execute("PRAGMA user_version=1")
    return db


def schema(db: Path) -> tuple[int, dict]:
    with closing(sqlite3.connect(db)) as conn:
        return (conn.execute("PRAGMA user_version").fetchone()[0],
                dict(conn.execute("SELECT name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'")))


class DiagnoseTests(unittest.TestCase):
    today = date(2026, 12, 8)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "plugin-data" / "temper"
        self.db = self.root / "temper.sqlite3"
        self.at(0)

    def day(self, ago: int) -> str:
        return (self.today - timedelta(days=ago)).isoformat()

    def at(self, ago: int) -> None:
        self.now = datetime.fromisoformat(self.day(ago)).replace(tzinfo=timezone.utc).timestamp() + 3600

    def open(self) -> Collector:
        collector = Collector(self.root, clock=lambda: self.now)
        self.addCleanup(collector.close)
        ready(collector)
        return collector

    def read(self, collector: Collector, days: int = 7) -> dict:
        flush(collector)
        actual = collector.report(days)
        diagnosis = actual["diagnosis"]
        for row in diagnosis["blocks"]:
            tool = row["tool_class"]
            counted = [p["count"] for p in actual["patterns"]
                       if (p["tool_class"], p["outcome_class"]) == (tool, "blocked")]
            self.assertEqual([row["count"]], counted or [0])
            self.assertEqual(row["count"], sum(s["count"] for s in diagnosis["block_sources"]
                                               if s["tool_class"] == tool))
        self.assertEqual(actual["exclusions"]["unknown_outcome"],
                         sum(row["count"] for row in diagnosis["unclassified"]))
        for text in (json.dumps(actual), render_report(actual), *(p.read_bytes().decode("latin-1")
                                                                  for p in self.root.iterdir())):
            self.assertNotIn("canary", text)
        return actual

    def test_one_busy_day_is_not_repeated_days(self):
        collector = self.open()
        for ago, blocks in ((3, 6), (1, 1), (0, 2)):
            self.at(ago)
            for index in range(blocks):
                for _ in range(2):  # a replay is not another block
                    emit(collector, f"repeat-{ago}-{index}", status="blocked", error_type="plugin_block")
            flush(collector)
        self.at(2)
        for index in range(9):
            emit(collector, f"busy-{index}", tool_name="search_files", status="blocked", error_type="guardrail_block")
        emit(collector, "fine", tool_name="search_files", status="ok")
        flush(collector)
        self.at(0)
        actual = self.read(collector)
        self.assertEqual(actual["diagnosis"]["blocks"], [
            dict(tool_class="file_read", count=9, distinct_days=3, busiest_day_count=6,
                 classified_unique_denominator=9, classified_days=3),
            dict(tool_class="file_search", count=9, distinct_days=1, busiest_day_count=9,
                 classified_unique_denominator=10, classified_days=1),
        ])
        text = render_report(actual)
        self.assertIn("plugin_block: 9 across 3 distinct UTC days (busiest day: 6)", text)
        self.assertIn("file_search: 9 of 10 (90.0%), on one UTC day only", text)

    def test_block_sources_come_only_from_supported_structured_fields(self):
        collector = self.open()
        for source in sorted(HOOK_BLOCK_SOURCES):
            emit(collector, source, status="blocked", error_type=source)
        missing, unsupported = {"error_type": None}, ("PLUGIN_BLOCK", "secret-canary-01", "x" * 100_000, "", 7,
                                                      ["plugin_block"])
        emit(collector, "missing", status="blocked", **missing)
        for index, value in enumerate(unsupported):
            emit(collector, f"unsupported-{index}", status="blocked", error_type=value)
        # The hook names a source; the terminal reply names only its own refusal. Text names nothing.
        refusal = {"output": "", "exit_code": -1, "error": "plugin_block: rule-canary-01", "status": "blocked"}
        emit(collector, "t-hook", tool_name="terminal", status="blocked", error_type="plugin_block", result=None)
        emit(collector, "t-reply", tool_name="terminal", status="error", error_type="tool_error",
             result=json.dumps(refusal))
        emit(collector, "t-both", tool_name="terminal", status="blocked", result=refusal)
        diagnosis = self.read(collector)["diagnosis"]
        sources = {(row["tool_class"], row["source"], row["unknown_reason"]): row["count"]
                   for row in diagnosis["block_sources"]}
        self.assertEqual(sources, {
            **{("file_read", source, None): 1 for source in HOOK_BLOCK_SOURCES},
            ("file_read", None, "missing"): 1, ("file_read", None, "unsupported"): len(unsupported),
            ("terminal", "plugin_block", None): 1, ("terminal", "terminal_result", None): 1,
            ("terminal", None, "missing"): 1,
        })

    def test_unclassified_calls_have_a_bounded_reason_by_tool(self):
        collector = self.open()
        cases = {
            "tool_timeout": [("timeout", "timed out canary-01")],
            "missing_reply": [("ok", None)],
            "oversized_reply": [("ok", json.dumps({**FOREGROUND, "output": "x" * 100_000}))],
            "unstructured_reply": [("ok", "blocked: canary-01"), ("ok", "[]")],
            "pending_approval": [("ok", {**FOREGROUND, "status": "pending_approval", "error": ""})],
            "background_process": [("ok", {**FOREGROUND, "session_id": "canary-01"}),
                                   ("ok", {**FOREGROUND, "status": "yielded_to_background", "exit_code": None})],
            "error_reply": [("error", {**FOREGROUND, "error": "canary-01"}),
                            ("error", {**FOREGROUND, "error": "canary-01", "status": "degraded"})],
            "unsupported_reply": [("ok", {"exit_code": 0, "output": ""}), ("ok", {**FOREGROUND, "exit_code": True}),
                                  ("ok", {**FOREGROUND, "status": "canary-01"})],
        }
        for reason, replies in cases.items():
            for index, (status, reply) in enumerate(replies):
                emit(collector, f"{reason}-{index}", tool_name="terminal", status=status, result=reply)
        emit(collector, "f-timeout", status="timeout")
        emit(collector, "f-none", status=None)
        emit(collector, "f-other", status="label-canary-01")
        rows = self.read(collector)["diagnosis"]["unclassified"]
        self.assertEqual({(row["tool_class"], row["reason"]): row["count"] for row in rows}, {
            **{("terminal", reason): len(replies) for reason, replies in cases.items()},
            ("file_read", "tool_timeout"): 1, ("file_read", "missing_status"): 1, ("file_read", "unsupported_status"): 1,
        })
        self.assertEqual({row["reason"] for row in rows}, UNCLASSIFIED_REASONS - {"conflicting"})

    def test_replays_that_disagree_do_not_choose_a_reason(self):
        collector = self.open()
        for source in ("plugin_block", "guardrail_block", "plugin_block"):
            emit(collector, "same-outcome", status="blocked", error_type=source)
        emit(collector, "lost-source", status="blocked", error_type="plugin_block")
        emit(collector, "lost-source", status="blocked")
        for reply in ({**FOREGROUND, "session_id": "a"}, None):
            emit(collector, "unknown", tool_name="terminal", status="ok", result=reply)
        emit(collector, "other-outcome", status="blocked", error_type="plugin_block")
        emit(collector, "other-outcome", status="ok")
        actual = self.read(collector)
        self.assertEqual(actual["exclusions"]["conflicting_identity"], 1)
        self.assertEqual([(row["source"], row["unknown_reason"], row["count"])
                          for row in actual["diagnosis"]["block_sources"]], [(None, "conflicting", 2)])
        self.assertEqual([(row["tool_class"], row["reason"]) for row in actual["diagnosis"]["unclassified"]],
                         [("terminal", "conflicting")])
        self.assertIn("no reliable tool or reason: conflicting_identity 1", render_report(actual))

    def test_v1_evidence_survives_the_upgrade_without_invented_reasons(self):
        calls = [(f"old-{ago}-{index}", self.day(ago), "file_read", "blocked" if index < ago else "ok")
                 for ago in (3, 2) for index in range(5)]
        db = v1_store(self.root, [*calls, ("old-unknown", self.day(5), "terminal", None)])
        windows = Window(self.today - timedelta(days=3), self.today - timedelta(days=3)), \
            Window(self.today - timedelta(days=2), self.today - timedelta(days=2))

        def compared() -> dict:
            return compare(Store(self.root), *windows, tool="file_read", outcome="blocked", today=self.today)

        before, original = compared(), db.read_bytes()
        self.assertEqual((before["state"], before["percentage_point_change"]), ("compared", -20))
        unupgraded = Store(self.root).read_report(self.day(6), self.day(0))
        self.assertEqual(db.read_bytes(), original, "a reader changed a v1 store")

        # A v0.1 process that opened the store before the upgrade keeps writing its own columns.
        with closing(sqlite3.connect(db, isolation_level=None)) as old_writer:
            old_writer.execute("SELECT count(*) FROM calls").fetchone()
            collector = self.open()
            old_writer.execute(V1_INSERT, (identity("late-v1"), self.day(0), "file_read", "blocked"))
        fresh = Collector(self.root.with_name("fresh"), clock=lambda: self.now)
        self.addCleanup(fresh.close)
        ready(fresh)
        self.assertEqual(schema(db), schema(self.root.with_name("fresh") / "temper.sqlite3"))
        self.assertEqual(schema(db)[0], 2)
        self.assertEqual(compared(), before)

        emit(collector, "old-3-0", status="blocked", error_type="plugin_block")  # same key, same identity
        emit(collector, "new", status="blocked", error_type="plugin_block")
        actual = self.read(collector)
        self.assertEqual(unupgraded["diagnosis"]["unclassified"], actual["diagnosis"]["unclassified"])
        self.assertEqual([(row["source"], row["unknown_reason"], row["count"], row["distinct_days"])
                          for row in actual["diagnosis"]["block_sources"]],
                         [(None, "not_recorded", 6, 3), ("plugin_block", None, 1, 1)])
        self.assertEqual(actual["diagnosis"]["unclassified"][0]["reason"], "not_recorded")
        self.assertIn("unknown source (not_recorded): 6 across 3 distinct UTC days", render_report(actual))

    def test_v1_store_stays_readable_while_its_upgrade_waits(self):
        db = v1_store(self.root, [("old", self.day(1), "file_read", "blocked")])
        with closing(sqlite3.connect(db, isolation_level=None)) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            collector = Collector(self.root, clock=lambda: self.now)
            self.addCleanup(collector.close)
            actual = collector.report(7)
            self.assertEqual(actual["diagnosis"]["block_sources"][0]["unknown_reason"], "not_recorded")
            self.assertEqual(schema(db)[0], 1)
            blocker.execute("ROLLBACK")
        ready(collector)
        self.assertEqual(schema(db)[0], 2)

    def test_refused_upgrades_leave_the_store_as_found(self):
        def refused(directory: Path) -> None:
            db = directory / "temper.sqlite3"
            original = db.read_bytes()
            collector = Collector(directory, clock=lambda: self.now)
            self.addCleanup(collector.close)
            collector._worker.join(timeout=5)
            self.assertFalse(collector._worker.is_alive())
            emit(collector, "ignored", status="blocked", error_type="plugin_block")  # must not raise
            self.assertEqual(db.read_bytes(), original)

        broken_key = self.root.with_name("broken-key")
        v1_store(broken_key, [], key=b"short")
        refused(broken_key)
        interrupted = self.root.with_name("interrupted")
        v1_store(interrupted, [("old", self.day(0), "file_read", "blocked")])
        with patch("temper.runtime._REASON_COLUMN", "unexpected TEXT"):  # ALTER runs, then validation fails
            refused(interrupted)
        newer = self.root.with_name("newer")
        with closing(sqlite3.connect(v1_store(newer, []))) as conn:
            conn.execute("PRAGMA user_version=3")
        refused(newer)

    def test_unreadable_reasons_are_unknown_not_zero(self):
        collector = self.open()
        emit(collector, "call", status="blocked", error_type="plugin_block")
        flush(collector)
        with closing(sqlite3.connect(self.db, isolation_level=None)) as conn:
            conn.execute("UPDATE calls SET reason='stored-canary-01'")
        actual = collector.report(7)
        self.assertEqual((actual["state"], actual["diagnosis"]), ("unavailable", None))
        text = render_report(actual)
        self.assertIn("unknown, not zero", text)
        self.assertNotIn(CANARY, json.dumps(actual) + text)

    def test_empty_and_lossy_windows_say_so(self):
        collector = self.open()
        empty = render_report(self.read(collector))
        self.assertIn("no classified calls retained", empty)
        self.assertIn("Lost observations: none recorded", empty)
        emit(collector, "kept", status="ok")
        flush(collector)
        with patch("temper.runtime.MAX_ROWS", 1):
            emit(collector, "lost", status="blocked", error_type="plugin_block")
            flush(collector)
        actual = self.read(collector)
        self.assertEqual(actual["state"], "partial")
        text = render_report(actual)
        self.assertIn("file_read: 0 of 1 (0.0%); classified calls on 1 UTC day(s)", text)
        self.assertIn("Lost observations: capacity 1", text)

    def test_full_upgraded_store_fits_its_page_limit(self):
        collector = self.open()
        collector.close()
        longest = max(HOOK_BLOCK_SOURCES, key=len)
        with Store(self.root).writer() as (conn, _key):
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany("INSERT INTO calls VALUES (?, ?, 'file_search', 'blocked', 0, ?)",
                             ((os.urandom(20), self.day(index % 30), longest) for index in range(MAX_ROWS)))
            conn.execute("COMMIT")
        self.assertLess(self.db.stat().st_size, MAX_DB_BYTES)
        row = Store(self.root).read_report(self.day(29), self.day(0))["diagnosis"]["block_sources"][0]
        self.assertEqual((row["count"], row["distinct_days"]), (MAX_ROWS, 30))
        print(json.dumps({"rows": MAX_ROWS, "database_bytes": self.db.stat().st_size, "limit": MAX_DB_BYTES}), flush=True)


class StockCommandTests(unittest.TestCase):
    def test_stock_cli_upgrades_and_reports_v1_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "hermes"
            shutil.copytree(CANDIDATE, home / "plugins" / "temper")
            (home / "config.yaml").write_text("plugins:\n  enabled: [temper]\n")
            today = datetime.now(timezone.utc).date()
            db = v1_store(home / "plugin-data" / NAMESPACE, [
                (f"old-{ago}", (today - timedelta(days=ago)).isoformat(), "terminal", "blocked") for ago in (1, 2)])
            text = cli(home, "temper", "report", "--days", "7")
            self.assertIn("terminal: 2 of 2 (100.0%), across 2 distinct UTC days (busiest day: 1)", text)
            self.assertIn("unknown source (not_recorded): 2", text)
            deadline = time.monotonic() + 10
            while schema(db)[0] != 2 and time.monotonic() < deadline:
                cli(home, "temper", "status")
            actual = cli_report(home)
            self.assertEqual(schema(db)[0], 2)
            self.assertEqual(actual["schema_version"], 1)
            self.assertEqual(actual["patterns"], [dict(tool_class="terminal", outcome_class="blocked", count=2,
                                                       classified_unique_denominator=2)])
            self.assertEqual(actual["diagnosis"]["block_sources"], [
                dict(tool_class="terminal", source=None, unknown_reason="not_recorded", count=2, distinct_days=2,
                     busiest_day_count=1)])


if __name__ == "__main__":
    unittest.main()
