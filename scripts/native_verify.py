#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the actual pinned Hermes plugin and stock dispatch, without a model."""
from __future__ import annotations

import importlib
import json
import math
import os
import platform
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import MethodType
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from temper.runtime import Collector

HERMES = (sys.executable, "-m", "hermes_cli.main")
CANDIDATE = Path(__file__).resolve().parents[1] / "temper"
NAMESPACE = "agent-plugin-temper-ca98e822"  # v0.23.6 namespace for the exact directory key
SKILL = "oak-notice-canary-07"
BODY = "temperFixtureBodyCanary_83"
SESSION = "temperSessionCanary_17"
TURN = "temperTurnCanary_67"
CALL_PREFIX = "temperCallCanary_12"


def invoke(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run((*HERMES, *args), env={**os.environ, "HERMES_HOME": str(home)},
                          capture_output=True, text=True, timeout=60)


def cli(home: Path, *args: str) -> str:
    result = invoke(home, *args)
    if result.returncode:
        raise AssertionError(f"Hermes {args} exited {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def report(home: Path) -> dict:
    # A single JSON value is part of the public CLI contract.
    return json.loads(cli(home, "temper", "report", "--days", "7", "--json"))


def compare(home: Path, baseline: str, comparison: str) -> dict:
    return json.loads(cli(home, "temper", "compare", "--tool", "file_read", "--outcome", "error",
                          "--baseline", baseline, baseline, "--comparison", comparison, comparison, "--json"))


def install(home: Path, *, diagnostics: bool = False) -> None:
    target = home / "plugins" / "temper"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(CANDIDATE, target)
    if diagnostics:
        print(cli(home, "plugins", "validate", str(target)), end="")
        print(cli(home, "plugins", "doctor", str(target), "--ci"), end="")
    print(cli(home, "plugins", "enable", "temper"), end="")
    if diagnostics:
        root = home / "plugin-data" / NAMESPACE
        today = datetime.now(timezone.utc).date()
        assert not root.exists(), "Temper store exists before the fresh-profile comparison"
        fresh = compare(home, (today - timedelta(days=2)).isoformat(), (today - timedelta(days=1)).isoformat())
        assert fresh["state"] == "insufficient_evidence" and fresh["reasons"] == {"store": ["store_missing"]}, fresh
        assert not root.exists(), "Native compare created the Temper store"
        print("Native compare: fresh enabled profile remained without a Temper store")
    deadline = time.monotonic() + 10
    while True:
        status = json.loads(cli(home, "temper", "status", "--json"))
        if status["state"] != "unavailable" or time.monotonic() >= deadline:
            break
        time.sleep(.05)
    assert status["schema_version"] == 1 and status["state"] == "no_evidence", status


@contextmanager
def native_profile(home: Path):
    from hermes_cli.plugins import discover_plugins, get_plugin_manager
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    token = set_hermes_home_override(home)
    try:
        discover_plugins(force=True)
        yield
    finally:
        try:
            get_plugin_manager().unload()
        finally:
            reset_hermes_home_override(token)


def dispatch(tool: str, args: dict, task: str, call: str | None) -> str:
    from tools.calls import handle_function_call

    return handle_function_call(tool, args, task_id=task, session_id=SESSION if call else "",
                                turn_id=TURN if call else None, tool_call_id=call)


def stock_results(fixture: Path, scope: str, *, excluded: bool = False) -> tuple[str, ...]:
    missing = {"path": str(fixture.with_name("file-not-present-39.txt"))}
    results = (
        dispatch("read_file", {"path": str(fixture)}, f"{scope}-present", CALL_PREFIX + "-ok"),
        dispatch("read_file", missing, f"{scope}-missing1", CALL_PREFIX + "-error1"),
        dispatch("read_file", missing, f"{scope}-missing2", CALL_PREFIX + "-error2"),
        dispatch("search_files", {"path": str(fixture.parent), "pattern": BODY},
                 f"{scope}-search", CALL_PREFIX + "-search"),
    )
    assert BODY in results[0] and BODY in results[3], results
    assert all(json.loads(result).get("error") for result in results[1:3]), results
    if excluded:
        assert json.loads(dispatch("read_file", missing, f"{scope}-missing-id", None)).get("error")
    return results


def skill_actions() -> None:
    from tools.skill_usage import is_locked, set_locked

    def act(action: str, **args) -> dict:
        return json.loads(dispatch("skill_manage", {"name": SKILL, "action": action, **args},
                                   "skill-fixture", CALL_PREFIX + "-" + action))

    def view(label: str) -> dict:
        return json.loads(dispatch("skill_view", {"name": SKILL}, label, CALL_PREFIX + "-" + label))

    start = "---\nname: " + SKILL + "\ndescription: Explain a harmless fixture.\n---\n\n# Fixture\n\nOriginal example.\n"
    made = act("create", content=start)
    assert made.get("success") and not made.get("staged"), made
    assert "Original example." in json.dumps(view("first-load"))
    changed = act("patch", old_string="Original example.", new_string="Revised example.")
    assert changed.get("success") and not changed.get("staged"), changed
    assert "Revised example." in json.dumps(view("after-patch"))
    assert set_locked(SKILL, True) and is_locked(SKILL)
    refused = act("patch", old_string="Revised example.", new_string="Must not be written.")
    assert refused.get("_locked") and not refused.get("success"), refused


def assert_report(actual: dict) -> None:
    patterns = {(row["tool_class"], row["outcome_class"]):
                (row["count"], row["classified_unique_denominator"]) for row in actual["patterns"]}
    assert patterns == {("file_read", "ok"): (1, 3), ("file_read", "error"): (2, 3),
                        ("file_search", "ok"): (1, 1)}, actual
    assert actual["state"] == "partial" and actual["coverage"]["total_native_attempts"] is None, actual
    assert actual["exclusions"]["identity"] == 1 and not actual["drops"], actual
    notices = {(row["action"], row["reused"], row["reuse_after_patch"]): row["notices"]
               for row in actual["skills"]}
    assert notices == {("create", None, None): 1, ("patch", None, None): 1,
                       ("load", False, False): 1, ("load", True, True): 1}, actual


def timing(fixture: Path, scope: str) -> dict:
    from tools.calls import handle_function_call

    samples = []
    for index in range(108):  # discard the first eight, equally in both conditions
        start = time.perf_counter_ns()
        result = handle_function_call("read_file", {"path": str(fixture)},
                                      task_id=f"bench-{scope}-{index}", session_id=SESSION,
                                      turn_id=TURN, tool_call_id=f"bench-{index}")
        elapsed = time.perf_counter_ns() - start
        assert BODY in result
        if index >= 8:
            samples.append(elapsed / 1e6)
    samples.sort()
    return {"samples": len(samples), "p50_ms": samples[49],
            "p95_ms": samples[math.ceil(.95 * len(samples)) - 1], "p99_ms": samples[98]}


def artifact_privacy(home: Path, actual: dict, fixture: Path, *, extra_canaries: tuple[str, ...] = ()) -> Path:
    root = home / "plugin-data" / NAMESPACE
    assert (root / "temper.sqlite3").is_file(), root.name
    assert root.stat().st_mode & 0o777 == 0o700
    artifacts = list(root.iterdir())
    assert sum(file.stat().st_size for file in artifacts) <= 16 * 1024**2
    secrets = tuple(value.encode() for value in (str(fixture), SKILL, BODY, SESSION, TURN, CALL_PREFIX, *extra_canaries))
    for file in artifacts:
        assert file.is_file() and file.stat().st_mode & 0o777 == 0o600, file.name
        assert not any(secret in file.read_bytes() for secret in secrets), file.name
    assert not any(secret in json.dumps(actual).encode() for secret in secrets)
    return root


def stock_tools() -> None:
    # Native registry modules register their real handlers on import. No replacement handlers.
    for module in ("file_tools", "skill_manager_tool", "skills_tool"):
        importlib.import_module(f"tools.{module}")


def stock_compare_facts(fixture: Path, baseline: date, comparison: date) -> None:
    from hermes_cli.plugins import get_plugin_manager

    # Set only Temper's fixture clock. Hermes discovery, registration, and the tool producer are stock.
    callback = next(cb for cb in get_plugin_manager().iter_hook_callbacks("post_tool_call")
                    if isinstance(cb, MethodType) and cb.__qualname__ == "Collector.post_tool_call")
    collector = cast("Collector", callback.__self__)
    assert collector._ready.wait(5) and collector._key is not None, "Temper writer did not start"
    missing = fixture.with_name("file-not-present-39.txt")
    for day, errors in ((baseline, 1), (comparison, 3)):
        instant = datetime.combine(day, datetime.min.time(), timezone.utc).timestamp()
        collector._clock = lambda instant=instant: instant
        for index in range(5):
            label = f"evaluate-{day}-{index}"
            path = missing if index < errors else fixture
            observed = dispatch("read_file", {"path": str(path)}, label, CALL_PREFIX + label)
            if index < errors:
                assert json.loads(observed).get("error"), observed
            else:
                assert BODY in observed, observed
        deadline = time.monotonic() + 5
        while collector._queue.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(.01)
        assert not collector._queue.unfinished_tasks, "Temper did not persist the synthetic window"


def assert_native_compare(home: Path, other: Path, root: Path, fixture: Path) -> None:
    def snapshot(directory: Path) -> dict:
        return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in directory.iterdir()}

    today = datetime.now(timezone.utc).date()
    baseline, comparison = today - timedelta(days=2), today - timedelta(days=1)
    with native_profile(home):
        stock_compare_facts(fixture, baseline, comparison)
    before = snapshot(root)
    actual = compare(home, baseline.isoformat(), comparison.isoformat())
    assert actual["state"] == "compared", actual
    for name, numerator, rate in (("baseline", 1, .2), ("comparison", 3, .6)):
        sample = actual[name]
        assert (sample["numerator"], sample["classified_unique_denominator"], sample["rate"]) == (numerator, 5, rate), actual
    assert actual["percentage_point_change"] == 40 and actual["relative_change"] == 2, actual
    assert actual["coverage"]["workload_comparability"] == "not_identifiable", actual
    assert snapshot(root) == before, "Native compare changed retained Temper artifacts"
    artifact_privacy(home, actual, fixture)

    # An empty existing DB is damage a writer can initialize. The reader must leave it alone.
    other_db = other / "plugin-data" / NAMESPACE / "temper.sqlite3"
    other_db.write_bytes(b"")
    before = snapshot(other_db.parent)
    unavailable = compare(other, baseline.isoformat(), comparison.isoformat())
    assert unavailable["state"] == "insufficient_evidence" and unavailable["reasons"] == {
        "store": ["store_unavailable"],
    }, unavailable
    assert snapshot(other_db.parent) == before, "Native compare initialized damaged Temper evidence"
    print("Native compare: exact observed fractions and deltas; intact and damaged stores unchanged")


def terminal_producer(fixture: Path) -> None:
    from hermes_cli.plugins import discover_plugins, iter_hook_callbacks
    from terminal_backends.process_registry import process_registry

    importlib.import_module("tools.terminal_tool")
    discover_plugins()
    for callback in iter_hook_callbacks("post_tool_call"):
        if isinstance(callback, MethodType) and callback.__qualname__ == "Collector.post_tool_call":
            collector = cast("Collector", callback.__self__)
            assert collector._ready.wait(5) and collector._key is not None

    def terminal(label: str, command: str, **options) -> str:
        args = {"command": command, "workdir": str(fixture.parent), **options}
        return dispatch("terminal", args, "terminal-fixture", CALL_PREFIX + "-terminal-" + label)

    missing = shlex.quote(str(fixture.with_name("temperTerminalMissingCanary_41")))
    marker = fixture.with_name("temperTerminalSideEffectCanary_72")
    replies = (
        terminal("ok", "printf '%.0s%s%s' temperTerminalCommandCanary_36 temperTerminal OutputCanary_64"),
        terminal("failed", f"cat {missing}"),
        terminal("expected", f"test -f {missing}"),
        terminal("blocked", f"touch {shlex.quote(str(marker))}", workdir=str(fixture.parent) + ";invalid"),
    )
    assert terminal("failed", f"cat {missing}") == replies[1]  # same native IDs, once in the report
    assert not marker.exists(), "native workdir guard let the command run"
    started = json.loads(terminal("background", "true", background=True))
    assert started.get("exit_code") == 0 and started.get("session_id"), started
    complete = process_registry.wait(started["session_id"], timeout=5)
    assert (complete["status"], complete.get("exit_code")) == ("exited", 0), complete
    # Process exit exercises normal atexit draining; no test-only flush or explicit unload.
    print(json.dumps([replies, started["session_id"]]))


def terminal_run(home: Path, fixture: Path) -> tuple[list[str], str]:
    result = subprocess.run((sys.executable, __file__, "--terminal-producer", str(fixture)),
                            env={**os.environ, "HERMES_HOME": str(home), "TERMINAL_ENV": "local"},
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    replies, background_id = json.loads(result.stdout.splitlines()[-1])
    return replies, background_id


def assert_native_terminal(home: Path, base: Path, fixture: Path) -> None:
    baseline, _ = terminal_run(base, fixture)
    assert not (base / "plugin-data" / NAMESPACE).exists()
    install(home)
    enabled, background_id = terminal_run(home, fixture)
    assert enabled == baseline, "Temper changed native terminal reply bytes"
    ok, failed, expected, blocked = map(json.loads, enabled)
    assert (ok["exit_code"], ok["output"]) == (0, "temperTerminalOutputCanary_64"), ok
    assert failed["exit_code"] == 1 and "temperTerminalMissingCanary_41" in failed["output"], failed
    assert expected["exit_code"] == 1 and expected.get("exit_code_meaning"), expected
    assert blocked["status"] == "blocked" and blocked["error"], blocked

    actual = report(home)  # Separate Hermes CLI, only after the short producer has exited.
    patterns = {(row["tool_class"], row["outcome_class"]):
                (row["count"], row["classified_unique_denominator"]) for row in actual["patterns"]}
    assert patterns == {("terminal", "ok"): (1, 4), ("terminal", "nonzero"): (2, 4),
                        ("terminal", "blocked"): (1, 4)}, actual
    assert actual["state"] == "partial" and actual["coverage"]["total_native_attempts"] is None, actual
    assert actual["exclusions"] == {"unknown_outcome": 1, "conflicting_identity": 0}, actual
    assert not actual["drops"], actual
    artifact_privacy(home, actual, fixture, extra_canaries=(
        "temperTerminalCommandCanary_36", ok["output"], str(fixture.parent), "temperTerminalMissingCanary_41",
        "temperTerminalSideEffectCanary_72", blocked["error"], background_id,
    ))
    print("Native terminal: unchanged foreground replies and workdir refusal; normal exit retained 4 classified "
          "outcomes and 1 unknown background start, excluding replay and private payloads")


def main() -> None:
    from hermes_cli.version_info import get_version_info

    assert os.getuid() == 65532 and get_version_info().base_version == "0.23.6"
    if len(sys.argv) == 3 and sys.argv[1] == "--terminal-producer":
        terminal_producer(Path(sys.argv[2]))
        return
    stock_tools()
    home = Path(os.environ["HERMES_HOME"])
    base, other = home.with_name("baseline"), home.with_name("other")
    base.mkdir(mode=0o700)
    fixture_dir = Path(os.environ["TMPDIR"]) / "fixture-inputs"
    fixture_dir.mkdir(mode=0o700)
    fixture = fixture_dir / "native-fixture-privacy-53.txt"
    fixture.write_text(BODY + "\n")
    with native_profile(base):
        baseline = stock_results(fixture, "baseline")
        without = timing(fixture, "off")
    install(home, diagnostics=True)
    install(other)
    # Two live managers, with identical native IDs. Switching native home must not
    # transfer a registration or its queued writes to the other profile.
    with native_profile(home):
        skill_actions()
        with native_profile(other):
            skill_actions()
            assert stock_results(fixture, "other", excluded=True) == baseline
        assert stock_results(fixture, "enabled", excluded=True) == baseline
    actual = report(home)
    assert_report(actual)
    assert_report(report(other))
    root = artifact_privacy(home, actual, fixture)
    native_skill = next((home / "skills").rglob(f"{SKILL}/SKILL.md"))
    skill_bytes = native_skill.read_bytes()
    assert b"Revised example." in skill_bytes and b"Must not be written." not in skill_bytes
    with native_profile(other):
        with_plugin = timing(fixture, "on")
    assert any(p["count"] > 1 for p in report(other)["patterns"] if p["outcome_class"] == "ok")
    print(json.dumps({"runner": platform.platform(), "uid": os.getuid(), "without_temper": without,
                      "with_temper": with_plugin, "workload": "stock file read, warmed, same input"}))

    # Native results are unchanged during genuine SQLite contention and damage.
    other_db = other / "plugin-data" / NAMESPACE / "temper.sqlite3"
    with closing(sqlite3.connect(other_db, isolation_level=None)) as blocker, native_profile(other):
        blocker.execute("BEGIN IMMEDIATE")
        try:
            assert stock_results(fixture, "contended") == baseline
        finally:
            blocker.execute("ROLLBACK")
    corrupt = b"not a SQLite database"
    other_db.write_bytes(corrupt)
    with native_profile(other):
        assert stock_results(fixture, "corrupt") == baseline
    assert report(other)["state"] == "unavailable" and other_db.read_bytes() == corrupt
    assert_report(report(home))
    assert_native_compare(home, other, root, fixture)
    assert_native_terminal(home.with_name("terminal"), base, fixture)

    print(cli(home, "plugins", "disable", "temper"), end="")
    disabled = invoke(home, "temper", "status", "--json")
    assert disabled.returncode != 0
    print(cli(home, "plugins", "remove", "temper"), end="")
    assert not (home / "plugins" / "temper").exists() and (root / "temper.sqlite3").exists()
    shutil.rmtree(root)  # explicit operator purge, intentionally separate from uninstall
    assert not root.exists() and native_skill.read_bytes() == skill_bytes
    print("Native assertions: exact recurrence denominators, unchanged returns, skill mutation/reuse/lock, "
          "multiplexed profile isolation, fail-open corruption, artifact privacy, disable, uninstall and purge")


if __name__ == "__main__":
    main()
