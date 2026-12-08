# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import json
import math
import os
import select
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from typing import cast
from unittest.mock import patch

from temper.runtime import Collector, Fact, MAX_DB_BYTES, MAX_JOURNAL_BYTES, Store


def wait_for(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("timed out waiting for observable evidence")
        time.sleep(.01)


def ready(collector: Collector) -> None:
    if not collector._ready.wait(5) or collector._key is None:
        raise AssertionError("collector did not initialize")


def emit(collector: Collector, call: str | None = "call-identity-canary-01", status="error", **extra) -> None:
    event = dict(tool_name="read_file", status=status, session_id="session-identity-canary-01",
                 turn_id="turn-identity-canary-01", tool_call_id=call,
                 args={"secret": "argument-canary-01"}, result="result-canary-01",
                 error_message="error-canary-01")
    event.update(extra)
    collector.post_tool_call(**event)


def flush(collector: Collector) -> None:
    wait_for(lambda: not collector._queue.unfinished_tasks)


def count(report: dict) -> int:
    return sum(item["count"] for item in report["patterns"])


def producer(directory: Path, index: str) -> None:
    collector = Collector(directory)
    try:
        ready(collector)
        print("ready", flush=True)
        if not sys.stdin.readline():
            return
        emit(collector, "common")
        emit(collector, f"worker-{index}")
        if index == "interrupt":
            print("submitted", flush=True)
            sys.stdin.readline()  # controller terminates this process without graceful close
        else:
            flush(collector)
    finally:
        collector.close()


class TemperTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "plugin-data" / "temper"
        self.db = self.root / "temper.sqlite3"
        self.now = time.time()
        self.collector = self.open(self.root)

    def open(self, directory: Path, **kwargs) -> Collector:
        collector = Collector(directory, clock=lambda: self.now, **kwargs)
        self.addCleanup(collector.close)
        ready(collector)
        return collector

    def test_ambiguous_duplicate_and_identityless_are_not_classified(self):
        for _ in range(3):
            emit(self.collector)
        emit(self.collector, status="ok")  # same native IDs, different outcome, invalidate prior result
        emit(self.collector, status="ok", call="ok")
        emit(self.collector, status="not_a_native_status", call="unclassified")
        emit(self.collector, call="")
        emit(self.collector, call=None)
        emit(self.collector, call="ö" * 513)  # fits the character guard, exceeds the UTF-8 byte bound
        flush(self.collector)
        actual = self.collector.report(7)
        self.assertEqual(actual["exclusions"], {"conflicting_identity": 1, "unknown_outcome": 1, "identity": 3})
        self.assertEqual(actual["patterns"], [dict(tool_class="file_read", outcome_class="ok", count=1,
                                                   classified_unique_denominator=1)])
        self.assertEqual(self.collector.status()["state"], "partial")
        for bytes_ in (json.dumps(actual).encode(), *(p.read_bytes() for p in self.root.iterdir())):
            self.assertNotIn(b"canary-01", bytes_)

    def test_delimiters_cannot_alias_two_native_identities(self):
        emit(self.collector, call="x", session_id="a\0b", turn_id="c")
        emit(self.collector, call="x", session_id="a", turn_id="b\0c")
        flush(self.collector)
        self.assertEqual(count(self.collector.report(1)), 2)

    def test_terminal_requires_a_structured_outcome(self):
        foreground = {"output": "terminal_output_canary-01", "exit_code": 0, "error": None}
        emit(self.collector, "zero", tool_name="terminal", status="ok", result=json.dumps(foreground))
        emit(self.collector, "nonzero", tool_name="terminal", status="error",
             result={**foreground, "exit_code": 1, "exit_code_meaning": "advisory-canary-01"})
        emit(self.collector, "cancelled", tool_name="terminal", status="cancelled", result=None)
        emit(self.collector, "blocked", tool_name="terminal", status="blocked", result=None)
        # This label is valid in stored terminal facts, not a file-tool hook status.
        emit(self.collector, "file-hook", status="nonzero")
        emit(self.collector, "code-wrapper", tool_name="execute_code", status="ok", result={"status": "success"})
        unknown = (
            None,
            "blocked: exit 1 (text-canary-01)",
            {"exit_code": 0},
            {**foreground, "exit_code": False},
            {**foreground, "session_id": "background-id-canary-01"},
            {**foreground, "status": "yielded_to_background", "exit_code": None},
            {**foreground, "status": "pending_approval", "exit_code": -1, "error": ""},
            {**foreground, "exit_code": 124, "error": "backend-error-canary-01"},
            json.dumps({**foreground, "output": "x" * 100_000}),
        )
        for index, result in enumerate(unknown):
            for _ in range(2):
                emit(self.collector, f"unknown-{index}", tool_name="terminal", status="ok", result=result)
        flush(self.collector)
        actual = self.collector.report(1)
        self.assertEqual({(row["tool_class"], row["outcome_class"], row["count"],
                           row["classified_unique_denominator"]) for row in actual["patterns"]},
                         {("terminal", outcome, 1, 4) for outcome in ("ok", "nonzero", "cancelled", "blocked")})
        self.assertEqual(actual["exclusions"], {"unknown_outcome": len(unknown) + 1, "conflicting_identity": 0})
        for bytes_ in (json.dumps(actual).encode(), *(p.read_bytes() for p in self.root.iterdir())):
            self.assertNotIn(b"canary-01", bytes_)

    def test_skill_boolean_missing_is_distinct(self):
        for event in ({}, {"reused": True, "reuse_after_patch": False}):
            self.collector.on_skill_lifecycle(action="loaded", skill_name="skill-canary-01", **event)
        flush(self.collector)
        skills = self.collector.report(1)["skills"]
        self.assertEqual({(item["reused"], item["reuse_after_patch"]) for item in skills},
                         {(None, None), (True, False)})
        self.assertNotIn("skill-canary-01", json.dumps(skills))

    @contextmanager
    def _contended_startup(self):
        self.collector.close()  # setUp seeded a valid schema; only the blocker will hold it now.
        busy = Event()
        open_writer = Store.writer

        @contextmanager
        def observe_writer(store):
            try:
                with open_writer(store) as writer:
                    yield writer
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                    busy.set()
                raise

        with closing(sqlite3.connect(self.db, isolation_level=None)) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            with patch.object(Store, "writer", observe_writer):
                collector = Collector(self.root, clock=lambda: self.now)
                try:
                    # Observe a real startup timeout before delivering any calls or releasing the lock.
                    self.assertTrue(busy.wait(5), "startup writer did not hit the held SQLite lock")
                    yield collector, blocker
                finally:
                    collector.close()

    def test_startup_lock_recovers_and_persists_initializing_drops_once(self):
        day = datetime.fromtimestamp(self.now, timezone.utc).date().isoformat()
        reader = Store(self.root)  # read() opens its own read-only connection; no local counters.
        with self._contended_startup() as (collector, blocker):
            started = time.monotonic()
            for index in range(8):
                emit(collector, call=f"during-startup-{index}")
            self.assertLess(time.monotonic() - started, .25)
            self.assertEqual(reader.read(day, day)["patterns"], [])
            blocker.execute("ROLLBACK")
            ready(collector)
            wait_for(lambda: reader.read(day, day)["drops"] == {"initializing": 8})
            emit(collector, call="after-startup", status="ok")
            flush(collector)
            emit(collector, call="after-first-flush", status="ok")
            flush(collector)
            actual = reader.read(day, day)
            self.assertEqual(actual["patterns"], [dict(tool_class="file_read", outcome_class="ok", count=2,
                                                       classified_unique_denominator=2)])
            self.assertEqual(actual["drops"], {"initializing": 8})

    def test_close_stops_startup_retry_while_lock_is_held(self):
        with self._contended_startup() as (collector, _blocker):
            collector.close()
            self.assertFalse(collector._worker.is_alive(), "writer outlived the bounded shutdown wait")

    def test_busy_writer_queue_pressure_and_recovery(self):
        samples = []
        with sqlite3.connect(self.db, isolation_level=None) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            for index in range(800):
                now = time.perf_counter_ns()
                emit(self.collector, call=f"burst-{index}")
                samples.append((time.perf_counter_ns() - now) / 1e6)
            # Ensure real SQLite contention, not just queue saturation.
            def observed_write_drop():
                with self.collector._drop_lock:
                    return self.collector._drops["write"] > 0

            wait_for(observed_write_drop)
            blocker.execute("ROLLBACK")
        flush(self.collector)
        wait_for(lambda: self.collector.report(1)["drops"].get("queue_full", 0) > 0)
        emit(self.collector, status="ok", call="after-pressure")
        flush(self.collector)
        actual = self.collector.report(1)
        self.assertGreater(actual["drops"]["write"], 0)
        self.assertTrue(any(row["outcome_class"] == "ok" for row in actual["patterns"]))
        self.assertLessEqual(self.db.stat().st_size, MAX_DB_BYTES)
        journal = self.db.with_name(self.db.name + "-journal")
        self.assertLessEqual(journal.stat().st_size if journal.exists() else 0, MAX_JOURNAL_BYTES)
        samples.sort()
        print(json.dumps({"workload": "callback burst concurrent with SQLite writer lock", "samples": len(samples),
                          "callback_p95_ms": samples[math.ceil(.95 * len(samples)) - 1],
                          "callback_p99_ms": samples[math.ceil(.99 * len(samples)) - 1]}), flush=True)

    def test_capacity_preserves_original_rows_then_expires(self):
        with patch("temper.runtime.MAX_ROWS", 3):
            for index in range(4):
                emit(self.collector, call=f"call-{index}")
            flush(self.collector)
            actual = self.collector.report(30)
            self.assertEqual(actual["drops"], {"capacity": 1})
            self.assertEqual(count(actual), 3)
            self.now += 29 * 86400
            self.assertEqual(count(self.collector.report(30)), 3)
            self.assertEqual(count(self.collector.report(29)), 0)
            self.now += 86400
            emit(self.collector, call="new-day")
            flush(self.collector)
            self.assertEqual(count(self.collector.report(30)), 1)
            self.assertEqual(self.collector.report(30)["drops"], {})
            self.now -= 86400
            self.assertEqual(count(self.collector.report(30)), 0)

    def test_bad_internal_fact_is_counted_without_killing_writer(self):
        self.collector._queue.put_nowait(cast(Fact, object()))  # injected fault, not a hook output
        emit(self.collector, call="ordinary-after-fault")
        flush(self.collector)
        report = self.collector.report(1)
        self.assertEqual(report["drops"], {"write": 1})
        self.assertEqual(count(report), 1)

    def _start(self, index: str) -> subprocess.Popen:
        process = subprocess.Popen([sys.executable, __file__, "--producer", str(self.root), index],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self._retire, process)
        self._expect(process, "ready")
        return process

    @staticmethod
    def _retire(process: subprocess.Popen) -> None:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)

    def _expect(self, process: subprocess.Popen, marker: str) -> None:
        output = process.stdout
        assert output is not None
        self.assertTrue(select.select([output], [], [], 5)[0], "producer did not signal readiness")
        self.assertEqual(output.readline().strip(), marker)

    @staticmethod
    def _release(process: subprocess.Popen) -> None:
        stdin = process.stdin
        assert stdin is not None
        stdin.write("go\n")
        stdin.flush()

    def test_independent_writers_share_identity_and_hard_exit_preserves_retained_evidence(self):
        first, second = self._start("first"), self._start("second")
        for process in (first, second):
            self._release(process)
        for process in (first, second):
            self.assertEqual(process.wait(timeout=10), 0)
        self.assertEqual(count(self.collector.report(1)), 3)  # shared key, common ID recorded once
        interrupted = self._start("interrupt")
        self._release(interrupted)
        self._expect(interrupted, "submitted")
        interrupted.kill()
        self.assertLess(interrupted.wait(timeout=10), 0)
        self.collector.close()
        restarted = self.open(self.root)
        self.assertIn(count(restarted.report(1)), (3, 4))  # only the last pending observation is uncertain

    def test_unexpected_paths_and_corruption_are_preserved(self):
        redirected = self.home / "ambiguous"
        redirected.symlink_to(self.home / "missing")
        rejected = Collector(redirected / "temper")
        self.addCleanup(rejected.close)
        self.assertEqual(rejected.status()["state"], "unavailable")
        self.assertTrue(redirected.is_symlink())
        self.collector.close()
        self.db.write_bytes(b"not sqlite")
        corrupt = Collector(self.root)
        self.addCleanup(corrupt.close)
        self.assertEqual(corrupt.status()["state"], "unavailable")
        corrupt._worker.join(timeout=1)
        self.assertFalse(corrupt._worker.is_alive(), "corrupt storage must not enter startup retry")
        self.assertEqual(self.db.read_bytes(), b"not sqlite")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--producer":
        producer(Path(sys.argv[2]), sys.argv[3])
    else:
        unittest.main()
