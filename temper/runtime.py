# SPDX-License-Identifier: GPL-3.0-or-later
"""Normalize at the hook boundary; store and report only profile-local facts."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import sqlite3
import stat
import threading
import time
from collections import Counter
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator

from .diagnose import CONFLICTING, TERMINAL_RESULT, block_source, diagnose

SCHEMA_VERSION = 1  # public JSON contract; additive fields do not change it
STORE_VERSION = 2
QUEUE_CAPACITY = 256
MAX_ID_BYTES = 1024
MAX_ROWS = 20_000
PAGE_SIZE = 4096
MAX_PAGES = 1024
MAX_DB_BYTES = PAGE_SIZE * MAX_PAGES
MAX_JOURNAL_BYTES = 8 * 1024 * 1024
BUSY_SECONDS = .040
RETENTION_DAYS = 30
TOOL_CLASSES = {"read_file": "file_read", "search_files": "file_search", "terminal": "terminal"}
_HOOK_OUTCOMES = {"ok", "error", "blocked", "cancelled"}
OUTCOMES = _HOOK_OUTCOMES | {"nonzero"}
_MAX_TERMINAL_RESULT_CHARS = 100_000  # Bound parsing at the pre-transform hook, before downstream result limits.
SKILL_ACTIONS = {"created": "create", "patched": "patch", "edited": "edit", "loaded": "load"}
IDENTITY_FIELDS = ("session_id", "turn_id", "tool_call_id")
_STORE_ERRORS = (OSError, ValueError, sqlite3.Error)
_SCHEMA_V1 = {
    "calls": "CREATE TABLE calls(id BLOB PRIMARY KEY, day TEXT NOT NULL, tool_class TEXT NOT NULL, "
             "outcome TEXT, conflicted INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID",
    "calls_day": "CREATE INDEX calls_day ON calls(day)",
    "daily": "CREATE TABLE daily(day TEXT NOT NULL, kind TEXT NOT NULL, label TEXT NOT NULL, "
             "flags INTEGER NOT NULL, count INTEGER NOT NULL, "
             "PRIMARY KEY(day, kind, label, flags)) WITHOUT ROWID",
    "private": "CREATE TABLE private(slot INTEGER PRIMARY KEY CHECK(slot = 1), "
               "key BLOB NOT NULL) WITHOUT ROWID",
}
_REASON_COLUMN = "reason TEXT"
# SQLite appends an added column to the stored DDL, so upgraded and fresh stores have the same text.
_SCHEMA = {**_SCHEMA_V1, "calls": _SCHEMA_V1["calls"].replace(") WITHOUT", f", {_REASON_COLUMN}) WITHOUT")}
_SCHEMAS = {1: _SCHEMA_V1, STORE_VERSION: _SCHEMA}


@dataclass(frozen=True, slots=True)
class ToolFact:
    day: str
    digest: bytes
    tool_class: str
    outcome: str | None
    reason: str | None = None  # set only for blocked and unclassified calls


@dataclass(frozen=True, slots=True)
class DailyFact:
    day: str
    kind: str
    label: str
    flags: int = 0


Fact = ToolFact | DailyFact


def _today(clock: Callable[[], float]) -> date:
    return datetime.fromtimestamp(clock(), timezone.utc).date()


def _digest(key: bytes, event: dict) -> bytes | None:
    mac = hmac.new(key, b"temper-v1-tool", hashlib.sha256)
    for field in IDENTITY_FIELDS:
        value = event.get(field)
        # Limit work before encoding even when the producer supplies a huge string.
        if type(value) is not str or not 0 < len(value) <= MAX_ID_BYTES or not value.strip():
            return None
        part = value.encode("utf-8", errors="surrogatepass")
        if len(part) > MAX_ID_BYTES:
            return None
        mac.update(len(part).to_bytes(2, "big"))
        mac.update(part)
    return mac.digest()[:20]


def _flag(value: object) -> int:
    return int(value) if type(value) is bool else 2


def _hook_outcome(status: object, error_type: object) -> tuple[str | None, str | None]:
    """Classify the native hook status alone, as (outcome, reason)."""
    known = status if type(status) is str and len(status) <= 16 else ""
    if known == "blocked":
        return known, block_source(error_type)
    if known in _HOOK_OUTCOMES:
        return known, None
    if known == "timeout":
        return None, "tool_timeout"
    return None, "missing_status" if status is None else "unsupported_status"


def _terminal_outcome(status: object, error_type: object, result: object) -> tuple[str | None, str | None]:
    # Stock dispatch explicitly emits these; its generic ok/error may describe
    # a launch acknowledgement or an error envelope with no command outcome.
    hook_outcome, hook_reason = _hook_outcome(status, error_type)
    if hook_outcome in ("blocked", "cancelled"):
        return hook_outcome, hook_reason
    outcome, reason = _terminal_reply(result)
    if outcome is None and hook_reason == "tool_timeout":
        reason = hook_reason
    return outcome, reason


def _terminal_reply(result: object) -> tuple[str | None, str | None]:
    """Classify the terminal tool's own structured reply, as (outcome, reason)."""
    if result is None:
        return None, "missing_reply"
    if type(result) is str:
        if len(result) > _MAX_TERMINAL_RESULT_CHARS:
            return None, "oversized_reply"
        try:
            result = json.loads(result)
        except (ValueError, RecursionError):
            return None, "unstructured_reply"
    if type(result) is not dict:
        return None, "unstructured_reply"
    status = result.get("status")
    if status == "blocked":
        return "blocked", TERMINAL_RESULT
    # Background launches carry a session ID and can report zero before exit.
    # Pending, yielded and error replies are not foreground exit results either.
    if status == "pending_approval":
        return None, "pending_approval"
    if "session_id" in result or status == "yielded_to_background":
        return None, "background_process"
    if status == "error" or result.get("error") is not None:
        return None, "error_reply"
    exit_code = result.get("exit_code")
    if ("status" in result or "error" not in result or type(exit_code) is not int
            or type(result.get("output")) is not str):
        return None, "unsupported_reply"
    return "ok" if exit_code == 0 else "nonzero", None


def _check_mode(info: os.stat_result, mode: int, *, parent: bool = False) -> None:
    if info.st_uid != os.getuid():
        raise ValueError("unexpected store owner")
    if mode == 0o700:
        permissions = stat.S_IMODE(info.st_mode)
        if not stat.S_ISDIR(info.st_mode) or (permissions & 0o022 if parent else permissions != mode):
            raise ValueError("unexpected store directory")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != mode:
        raise ValueError("unexpected store file")



@contextmanager
def _transaction(conn: sqlite3.Connection, begin: str) -> Iterator[None]:
    conn.execute(begin)
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


class Store:
    """Private rollback-journal SQLite, bounded independently of hook pressure."""

    def __init__(self, data_dir: Path):
        self.directory = data_dir
        self.db = data_dir / "temper.sqlite3"

    def _check_layout(self, *, create: bool) -> None:
        # Hermes picks the home. Only inspect/create this namespace and its immediate parent.
        for directory in (self.directory.parent, self.directory):
            if create:
                directory.mkdir(mode=0o700, exist_ok=True)
            _check_mode(directory.lstat(), 0o700, parent=directory == self.directory.parent)
        for suffix in ("-wal", "-shm", "-journal", ""):
            path = self.db.with_name(self.db.name + suffix)
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if suffix in ("-wal", "-shm"):
                raise ValueError("unexpected SQLite sidecar")
            _check_mode(info, 0o600)
            if info.st_size > (MAX_JOURNAL_BYTES if suffix else MAX_DB_BYTES):
                raise ValueError("store size limit")

    @contextmanager
    def _connect(self, *, writer: bool) -> Iterator[sqlite3.Connection]:
        self._check_layout(create=writer)
        if writer:
            try:
                fd = os.open(self.db, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        info = self.db.lstat()
        _check_mode(info, 0o600)
        if info.st_size:
            with self.db.open("rb") as handle:
                header = handle.read(20)
            if header != b"SQLite format 3\0" + PAGE_SIZE.to_bytes(2, "big") + b"\x01\x01":
                raise ValueError("unsupported SQLite header")
        mode = "rw" if writer else "ro"
        with closing(sqlite3.connect(f"{self.db.as_uri()}?mode={mode}", uri=True,
                                     isolation_level=None, timeout=BUSY_SECONDS)) as conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA temp_store=MEMORY")
            if conn.execute("PRAGMA page_size").fetchone()[0] != PAGE_SIZE:
                raise ValueError("unsupported SQLite page size")
            if writer:
                limit = conn.execute(f"PRAGMA max_page_count={MAX_PAGES}").fetchone()[0]
                if limit != MAX_PAGES or conn.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                    raise ValueError("unsupported SQLite limits")
            yield conn

    @staticmethod
    def _schema_version(conn: sqlite3.Connection) -> int:
        """The supported version of this store, or 0 when it has no version or objects yet."""
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        objects = dict(conn.execute("SELECT name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"))
        if (version or objects) and _SCHEMAS.get(version) != objects:
            raise ValueError("unsupported Temper schema")
        return version

    @staticmethod
    def _key(conn: sqlite3.Connection) -> bytes:
        row = conn.execute("SELECT key FROM private WHERE slot=1").fetchone()
        if row is None or type(row[0]) is not bytes or len(row[0]) != 32:
            raise ValueError("unavailable Temper key")
        return row[0]

    @classmethod
    def _prepare(cls, conn: sqlite3.Connection) -> bytes:
        """Create or upgrade the schema in the caller's transaction, so a failure changes nothing."""
        version = cls._schema_version(conn)
        if version == 0:
            for ddl in _SCHEMA.values():
                conn.execute(ddl)
            conn.execute("INSERT INTO private VALUES (1, ?)", (os.urandom(32),))
        elif version < STORE_VERSION:
            cls._key(conn)  # leave a store without a usable identity key as it was found
            conn.execute(f"ALTER TABLE calls ADD COLUMN {_REASON_COLUMN}")
        if version != STORE_VERSION:
            conn.execute(f"PRAGMA user_version={STORE_VERSION}")
            cls._schema_version(conn)  # commit only a schema that later readers will accept
        return cls._key(conn)

    @contextmanager
    def writer(self) -> Iterator[tuple[sqlite3.Connection, bytes]]:
        with self._connect(writer=True) as conn:
            # Lock only schema/key decision. Independent writers share one persisted key.
            with _transaction(conn, "BEGIN IMMEDIATE"):
                key = self._prepare(conn)
            yield conn, key

    @staticmethod
    def _count(conn: sqlite3.Connection, fact: DailyFact, amount: int = 1) -> None:
        conn.execute("INSERT INTO daily VALUES (?, ?, ?, ?, ?) "
                     "ON CONFLICT(day, kind, label, flags) DO UPDATE SET count=count+excluded.count",
                     (fact.day, fact.kind, fact.label, fact.flags, amount))

    @classmethod
    def _store_call(cls, conn: sqlite3.Connection, fact: ToolFact) -> None:
        row = conn.execute("SELECT tool_class, outcome, conflicted, reason FROM calls WHERE id=?",
                           (fact.digest,)).fetchone()
        if row is not None:
            if not row[2] and row[:2] != (fact.tool_class, fact.outcome):
                # Conflicts invalidate the original row, including its original window.
                conn.execute("UPDATE calls SET conflicted=1 WHERE id=?", (fact.digest,))
            elif not row[2] and row[3] not in (None, fact.reason):
                # The outcome still agrees, so its count stands; only the reason becomes unknown.
                # An older row without a reason keeps none: a replay does not explain history.
                conn.execute("UPDATE calls SET reason=? WHERE id=?", (CONFLICTING, fact.digest))
        elif conn.execute("SELECT count(*) FROM calls").fetchone()[0] >= MAX_ROWS:
            cls._count(conn, DailyFact(fact.day, "drop", "capacity"))
        else:
            conn.execute("INSERT INTO calls(id, day, tool_class, outcome, reason) VALUES (?, ?, ?, ?, ?)",
                         (fact.digest, fact.day, fact.tool_class, fact.outcome, fact.reason))

    def write(self, conn: sqlite3.Connection, today: date, fact: Fact | None, drops: Counter) -> None:
        cutoff = (today - timedelta(days=RETENTION_DAYS - 1)).isoformat()
        with _transaction(conn, "BEGIN IMMEDIATE"):
            conn.execute("DELETE FROM calls WHERE day < ?", (cutoff,))
            conn.execute("DELETE FROM daily WHERE day < ?", (cutoff,))
            if fact is not None and fact.day >= cutoff:
                if isinstance(fact, ToolFact):
                    self._store_call(conn, fact)
                else:
                    self._count(conn, fact)
            for label, count in drops.items():
                self._count(conn, DailyFact(today.isoformat(), "drop", label), count)

    def read(self, start: str, end: str) -> dict:
        return self.read_windows((start, end))[0]

    def read_windows(self, *windows: tuple[str, str], tool_class: str | None = None) -> tuple[dict, ...]:
        """Read all requested windows from one validated rollback-journal snapshot."""
        with self._snapshot() as (conn, _version):
            return tuple(self._read_window(conn, start, end, tool_class) for start, end in windows)

    def read_report(self, start: str, end: str) -> dict:
        """Read one window and its diagnosis from the same snapshot."""
        with self._snapshot() as (conn, version):
            reason = "reason" if version == STORE_VERSION else "NULL"
            rows = conn.execute(f"SELECT tool_class, outcome, {reason}, day, count(*) FROM calls "
                                "WHERE conflicted = 0 AND day BETWEEN ? AND ? GROUP BY 1, 2, 3, 4", (start, end))
            # Validate tools and outcomes before grouping their reasons.
            return {**self._read_window(conn, start, end, None), "diagnosis": diagnose(rows)}

    @contextmanager
    def _snapshot(self) -> Iterator[tuple[sqlite3.Connection, int]]:
        # Readers accept every supported version and never create or upgrade a store.
        with self._connect(writer=False) as conn, _transaction(conn, "BEGIN"):
            version = self._schema_version(conn)
            if not version:
                raise ValueError("unsupported Temper schema")
            self._key(conn)
            yield conn, version

    @staticmethod
    def _read_window(conn: sqlite3.Connection, start: str, end: str, tool_class: str | None) -> dict:
        # Conflict rows retain only their original tool; the other tool may have been the selected one.
        rows = conn.execute("SELECT tool_class, outcome, conflicted, count(*) FROM calls "
                            "WHERE day BETWEEN ? AND ? AND (? IS NULL OR tool_class = ? OR conflicted != 0) "
                            "GROUP BY tool_class, outcome, conflicted ORDER BY tool_class, outcome, conflicted",
                            (start, end, tool_class, tool_class)).fetchall()
        daily = conn.execute("SELECT kind, label, flags, sum(count) FROM daily WHERE day BETWEEN ? AND ? "
                             "GROUP BY kind, label, flags ORDER BY kind, label, flags", (start, end)).fetchall()
        return _summarize(rows, daily)


def _summarize(calls: list, daily: list) -> dict:
    exclusions: dict[str, int] = {"conflicting_identity": 0, "unknown_outcome": 0}
    denominators: Counter = Counter()
    admitted = []
    for tool, outcome, conflicted, count in calls:
        if (tool not in TOOL_CLASSES.values() or (outcome is not None and outcome not in OUTCOMES)
                or conflicted not in (0, 1)):
            raise ValueError("unrecognized stored observation")
        if conflicted:
            exclusions["conflicting_identity"] += count
        elif outcome is None:
            exclusions["unknown_outcome"] += count
        else:
            denominators[tool] += count
            admitted.append((tool, outcome, count))
    patterns = [dict(tool_class=tool, outcome_class=outcome, count=count,
                     classified_unique_denominator=denominators[tool]) for tool, outcome, count in admitted]
    drops, skills = {}, []
    flags_table = (False, True, None)
    for kind, label, flags, count in daily:
        if type(flags) is not int or type(count) is not int or count < 1:
            raise ValueError("invalid stored counter")
        if kind == "exclude" and label == "identity":
            exclusions[label] = count
        elif kind == "drop" and label in ("capacity", "queue_full", "write", "initializing"):
            drops[label] = count
        elif kind == "skill" and label in SKILL_ACTIONS.values() and 0 <= flags <= 8:
            reused, after_patch = divmod(flags, 3)
            skills.append(dict(action=label, reused=flags_table[reused],
                               reuse_after_patch=flags_table[after_patch], notices=count))
        else:
            raise ValueError("unrecognized stored counter")
    return dict(patterns=patterns, exclusions=exclusions, drops=drops, skills=skills)


class Collector:
    def __init__(self, data_dir: Path, *, clock: Callable[[], float] = time.time,
                 queue_capacity: int = QUEUE_CAPACITY):
        self._store = Store(Path(data_dir))
        self._clock = clock
        self._queue: queue.Queue[Fact | None] = queue.Queue(maxsize=queue_capacity)
        self._drops: Counter = Counter()
        self._drop_lock = threading.Lock()
        self._ready = threading.Event()
        self._closed = threading.Event()
        self._key: bytes | None = None
        self._worker = threading.Thread(target=self._run, name="temper-writer", daemon=True)
        self._worker.start()

    def _drop(self, reason: str) -> None:
        with self._drop_lock:
            self._drops[reason] += 1

    def _admit(self, fact: Fact) -> None:
        if not self._closed.is_set():
            try:
                self._queue.put_nowait(fact)
            except queue.Full:
                self._drop("queue_full")

    def post_tool_call(self, *, tool_name=None, status=None, error_type=None, result=None, **event) -> None:
        tool_class = TOOL_CLASSES.get(tool_name) if type(tool_name) is str and len(tool_name) <= 32 else None
        if tool_class is None or self._closed.is_set():
            return
        key = self._key
        if key is None:
            self._drop("initializing")
            return
        day = _today(self._clock).isoformat()
        digest = _digest(key, event)
        if digest is None:
            self._admit(DailyFact(day, "exclude", "identity"))
            return
        if tool_class == "terminal":
            outcome, reason = _terminal_outcome(status, error_type, result)
        else:
            outcome, reason = _hook_outcome(status, error_type)
        self._admit(ToolFact(day, digest, tool_class, outcome, reason))

    def on_skill_lifecycle(self, *, action=None, reused=None, reuse_after_patch=None, **_ignored) -> None:
        label = SKILL_ACTIONS.get(action) if type(action) is str and len(action) <= 16 else None
        if label:
            flags = _flag(reused) * 3 + _flag(reuse_after_patch) if label == "load" else 8
            self._admit(DailyFact(_today(self._clock).isoformat(), "skill", label, flags))

    def close(self) -> None:
        if not self._closed.is_set():
            self._closed.set()
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass  # already awake to drain the queue
            self._worker.join(timeout=.25)

    def _record(self, conn: sqlite3.Connection, fact: Fact | None) -> None:
        with self._drop_lock:
            pending = self._drops.copy()
        if fact is None and not pending:
            return
        try:
            self._store.write(conn, _today(self._clock), fact, pending)
        except Exception:
            # Even a malformed internal queue fact must not end observation.
            # Count it without reflecting the event or exception in logs.
            if fact is not None:
                self._drop("write")
        else:
            with self._drop_lock:
                self._drops -= pending

    def _open_writer(self, stack: ExitStack) -> tuple[sqlite3.Connection, bytes] | None:
        # Retry entry only; a failed entry closes its connection and registers no exit.
        while True:
            try:
                return stack.enter_context(self._store.writer())
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY:
                    raise
                if self._closed.wait(BUSY_SECONDS):
                    return None

    def _run(self) -> None:
        try:
            with ExitStack() as stack:
                opened = self._open_writer(stack)
                if opened is None:
                    return
                conn, key = opened
                self._key = key
                self._ready.set()
                while not self._closed.is_set() or not self._queue.empty():
                    try:
                        fact = self._queue.get(timeout=.05)
                    except queue.Empty:
                        self._record(conn, None)
                    else:
                        try:
                            self._record(conn, fact)
                        finally:
                            self._queue.task_done()
                self._record(conn, None)
        except _STORE_ERRORS:
            pass  # the CLI reports a safe code; never log native metadata or paths
        finally:
            self._key = None
            self._ready.set()

    def report(self, days: int) -> dict:
        if not 1 <= days <= RETENTION_DAYS:
            raise ValueError("days must be between 1 and 30")
        end = _today(self._clock)
        start = (end - timedelta(days=days - 1)).isoformat()
        self._ready.wait(timeout=.20)
        result = {
            "schema_version": SCHEMA_VERSION,
            "window": {"days": days, "start_day_utc": start, "end_day_utc": end.isoformat()},
            "coverage": {
                "allowlisted_tool_classes": list(TOOL_CLASSES.values()),
                "identity_required": list(IDENTITY_FIELDS),
                "total_native_attempts": None,
                "queue_capacity_per_registration": QUEUE_CAPACITY,
                "retention_days": RETENTION_DAYS,
                "maximum_unique_calls": MAX_ROWS,
            },
            "patterns": [], "skills": [], "drops": {}, "exclusions": {}, "diagnosis": None,
        }
        try:
            result.update(self._store.read_report(start, end.isoformat()))
        except _STORE_ERRORS:
            result.update(state="unavailable", diagnostic="store_unavailable")
        else:
            result.update(state="no_evidence", diagnostic=None)
            if any(result[key] for key in ("patterns", "skills")):
                result["state"] = "collecting"
        # Local pending drops are a separate snapshot, not additive to persisted window counts.
        with self._drop_lock:
            pending = dict(self._drops)
        result["local_pending_drops"] = pending
        result["local_pending_facts"] = self._queue.qsize()
        if result["state"] != "unavailable" and (pending or result["drops"] or any(result["exclusions"].values())):
            result["state"] = "partial"
        return result

    def status(self) -> dict:
        report = self.report(RETENTION_DAYS)
        return {name: report[name] for name in ("schema_version", "state", "diagnostic", "window", "coverage",
                                               "exclusions", "drops", "local_pending_drops", "local_pending_facts")}


def render_status(result: dict) -> str:
    diagnostic = f" ({result['diagnostic']})" if result["diagnostic"] else ""
    return f"Temper: {result['state']}{diagnostic}"
