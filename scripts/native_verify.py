#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise pinned Hermes with stock dispatch, scripted turns and native Kanban."""
from __future__ import annotations

import importlib
import json
import os
import platform
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MethodType
from typing import TYPE_CHECKING, Callable, Mapping, NamedTuple, cast

if TYPE_CHECKING:
    from temper.runtime import Collector

HERMES = (sys.executable, "-m", "hermes_cli.main")
CANDIDATE = Path(__file__).resolve().parents[1] / "temper"
NAMESPACE = "agent-plugin-temper-ca98e822"  # native namespace for the exact directory key on each tested pin
SKILL = "oak-notice-canary-07"
BODY = "temperFixtureBodyCanary_83"
SESSION = "temperSessionCanary_17"
TURN = "temperTurnCanary_67"
CALL_PREFIX = "temperCallCanary_12"
BLOCKER = "temper-blocker-canary-58"
BLOCK_MESSAGE = "temperBlockMessageCanary_29"
OBSERVATION_ORDER = (("off", "on"), ("on", "off"), ("on", "off"), ("off", "on"))
WARMUPS, ORDINARY_CALLS, BURST_CALLS = 8, 120, 512
OBSERVATION_RESULT = "Temper observation arm: "
TURN_REPLY = "TEMPER-FIXTURE-TURN-COMPLETE"
TURN_KEY = "temper-loopback-fixture"
TURN_CALL_IDS = ("call_fake_1", "call_fake_2")  # Pinned fake allocates IDs per server.
KANBAN_SUMMARY = "Read the two disposable fixture files."
KANBAN_BOARD = "temper-probe"
# The launcher passes the expected release separately from the image build. The
# verifier compares it with the Hermes that is actually importable here.
TARGET_ENV = ("TEMPER_EXPECTED_HERMES_VERSION", "TEMPER_EXPECTED_HERMES_COMMIT")
TARGET_MISMATCH_EXIT = 3


class Target(NamedTuple):
    version: str
    commit: str


def expected_target(environ: Mapping[str, str] = os.environ) -> Target:
    version, commit = (environ.get(name, "") for name in TARGET_ENV)
    if not (re.fullmatch(r"\d+\.\d+\.\d+", version) and re.fullmatch(r"[0-9a-f]{40}", commit)):
        raise SystemExit(f"Set {TARGET_ENV[0]} to X.Y.Z and {TARGET_ENV[1]} to the full upstream commit.")
    return Target(version, commit)


def installed_target() -> tuple[str, str | None, int | None, str | None]:
    """Native version identity plus the checkout HEAD of the imported Hermes source."""
    import hermes_cli
    from hermes_cli.version_info import get_version_info

    info = get_version_info()
    source = Path(hermes_cli.__file__).resolve().parents[1]
    checkout = subprocess.run(("git", "-C", str(source), "rev-parse", "HEAD"),
                              capture_output=True, text=True, timeout=10)
    head = checkout.stdout.strip() if checkout.returncode == 0 else None
    return info.base_version, info.commit, info.distance, head


def check_target(expected: Target, installed: tuple[str, str | None, int | None, str | None]) -> None:
    """Refuse to verify anything but the exact expected stock release."""
    if installed != (expected.version, expected.commit, 0, expected.commit):
        version, commit, distance, head = installed
        print(f"Hermes target mismatch: expected v{expected.version} {expected.commit}; "
              f"found v{version} {commit} distance={distance} checkout={head}", file=sys.stderr, flush=True)
        raise SystemExit(TARGET_MISMATCH_EXIT)
    print(f"Hermes target: v{expected.version} {expected.commit}", flush=True)


def invoke(home: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    child_env = {**(os.environ if env is None else env), "HERMES_HOME": str(home)}
    return subprocess.run((*HERMES, *args), env=child_env, capture_output=True, text=True, timeout=60)


def cli(home: Path, *args: str, env: dict[str, str] | None = None) -> str:
    result = invoke(home, *args, env=env)
    if result.returncode:
        raise AssertionError(f"Hermes {args} exited {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def report(home: Path, *, env: dict[str, str] | None = None) -> dict:
    # A single JSON value is part of the public CLI contract.
    return json.loads(cli(home, "temper", "report", "--days", "7", "--json", env=env))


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


def timed_reads(paths: tuple[Path, ...], scope: str, calls: int) -> list[int]:
    from tools.calls import handle_function_call

    samples = []
    for index in range(calls):
        path = paths[index % len(paths)]
        args = {"path": str(path)}
        identity = f"{CALL_PREFIX}-{scope}-{index}"
        start = time.perf_counter_ns()
        result = handle_function_call("read_file", args, task_id=identity, session_id=SESSION,
                                      turn_id=TURN, tool_call_id=identity)
        samples.append(time.perf_counter_ns() - start)
        if path == paths[0]:
            assert BODY in result, result
        else:
            assert json.loads(result).get("error"), result
    return samples


def paired_latency(off: list[int], on: list[int]) -> dict:
    """Summarize equal samples with nearest-rank percentiles and signed ms deltas."""
    assert off and len(off) == len(on)
    off, on = sorted(off), sorted(on)
    summary = {}
    for percentile in (50, 95, 99):
        index = (percentile * len(off) + 99) // 100 - 1
        summary[f"p{percentile}"] = {
            "off_ms": off[index] / 1e6,
            "on_ms": on[index] / 1e6,
            "on_minus_off_ms": (on[index] - off[index]) / 1e6,
        }
    return {"samples_per_arm": len(off), **summary}


def registered_collector() -> Collector | None:
    from hermes_cli.plugins import get_plugin_manager

    callbacks = [cb for cb in get_plugin_manager().iter_hook_callbacks("post_tool_call")
                 if isinstance(cb, MethodType) and cb.__qualname__ == "Collector.post_tool_call"]
    assert len(callbacks) <= 1, "multiple Temper collectors in one fixture profile"
    return cast("Collector", callbacks[0].__self__) if callbacks else None


def wait_for_observation(predicate: Callable[[], bool], failure: str, *, timeout: float = 5,
                         interval: float = .01) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, failure
        time.sleep(interval)


def pending_drops(collector: Collector) -> dict:
    with collector._drop_lock:
        return dict(collector._drops)


def captured_reads(collector: Collector) -> dict:
    wait_for_observation(lambda: not collector._queue.unfinished_tasks and not pending_drops(collector),
                         "Temper did not drain accepted benchmark facts and losses")
    actual = collector.report(7)
    assert actual["state"] in ("collecting", "partial"), actual
    assert not actual["local_pending_facts"] and not actual["local_pending_drops"], actual
    return {"retained": {row["outcome_class"]: row["count"] for row in actual["patterns"]},
            "drops": actual["drops"], "exclusions": actual["exclusions"]}


def sqlite_bytes(db: Path) -> dict[str, int]:
    sizes = {}
    for suffix in ("", "-journal", "-wal", "-shm"):
        path = db.with_name(db.name + suffix)
        sizes[path.name] = path.stat().st_size if path.exists() else 0
    return {**sizes, "total": sum(sizes.values())}


def timed_burst(home: Path, fixture: Path, collector: Collector | None) -> tuple[list[int], dict]:
    db = home / "plugin-data" / NAMESPACE / "temper.sqlite3"
    # Same held-write-lock procedure in both arms; off has no Temper database to contend with.
    lock_db = db if collector else home / "burst-control.sqlite3"
    with closing(sqlite3.connect(lock_db, isolation_level=None)) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        try:
            samples = timed_reads((fixture,), "burst", BURST_CALLS)
            if collector:
                wait_for_observation(lambda: pending_drops(collector).get("write", 0) > 0,
                                     "native burst did not reach a contended Temper writer")
            locked = sqlite_bytes(db)
        finally:
            blocker.execute("ROLLBACK")
    return samples, locked


def check_burst(collector: Collector, before: dict, fixture: Path) -> dict:
    after = captured_reads(collector)
    retained = after["retained"]["ok"] - before["retained"]["ok"]
    drops = after["drops"]  # all counters were zero before the burst lock
    assert drops.get("write", 0) > 0 and not any(after["exclusions"].values()), after
    assert retained + sum(drops.values()) == BURST_CALLS, (retained, after)
    timed_reads((fixture,), "recovery", 1)
    recovered = captured_reads(collector)
    assert recovered["retained"] == {**after["retained"], "ok": after["retained"]["ok"] + 1}, recovered
    assert recovered["drops"] == drops and recovered["exclusions"] == after["exclusions"], recovered
    return {"retained": retained, "drops": drops, "exclusions": after["exclusions"], "recovery_reads_retained": 1}


def observation_arm(home: Path, fixture: Path, condition: str) -> dict:
    stock_tools()
    db = home / "plugin-data" / NAMESPACE / "temper.sqlite3"
    inputs = (fixture, fixture.with_name("file-not-present-39.txt"))
    with native_profile(home):
        collector = registered_collector()
        assert (collector is not None) == (condition == "on"), "Temper registration did not match arm"
        if collector:
            assert collector._ready.wait(5) and collector._key is not None, "Temper writer did not start"
        timed_reads(inputs, "ordinary-warmup", WARMUPS)
        ordinary = timed_reads(inputs, "ordinary", ORDINARY_CALLS)
        timed_reads((fixture,), "burst-warmup", WARMUPS)
        before = captured_reads(collector) if collector else None
        if before is not None:
            per_outcome = (WARMUPS + ORDINARY_CALLS) // 2
            assert before["retained"] == {"ok": per_outcome + WARMUPS, "error": per_outcome}, before
            assert not before["drops"] and not any(before["exclusions"].values()), before
        burst, locked = timed_burst(home, fixture, collector)
        if collector:
            assert before is not None
            pressure = check_burst(collector, before, fixture)
        else:
            timed_reads((fixture,), "recovery", 1)
            pressure = None
    if condition == "off":
        assert not db.parent.exists(), "disabled arm created a Temper store"
    return {"ordinary": ordinary, "burst": burst, "offered_before_burst": 2 * WARMUPS + ORDINARY_CALLS,
            "capture_before_burst": before, "burst_capture": pressure,
            "sqlite_bytes": {"under_lock_after_burst": locked, "after_unload": sqlite_bytes(db)}}


def run_observation_arm(directory: Path, fixture: Path, condition: str) -> dict:
    home = directory / "hermes"
    shutil.copytree(CANDIDATE, home / "plugins" / "temper")
    # Identical clean profile layout and installed bytes; only native opt-in differs.
    enabled = "[temper]" if condition == "on" else "[]"
    (home / "config.yaml").write_text(f"plugins:\n  enabled: {enabled}\n")
    scratch = directory / "tmp"
    scratch.mkdir()
    env = {**os.environ, "HOME": str(directory), "HERMES_HOME": str(home),
           "XDG_CACHE_HOME": str(directory / "cache"), "TMPDIR": str(scratch)}
    result = subprocess.run((sys.executable, __file__, "--observation-arm", condition, str(fixture)),
                            env=env, capture_output=True, text=True, timeout=60)
    lines = [line.removeprefix(OBSERVATION_RESULT) for line in result.stdout.splitlines()
             if line.startswith(OBSERVATION_RESULT)]
    assert result.returncode == 0 and len(lines) == 1, (directory.name, condition, result)
    return json.loads(lines[0])


def observation_timing(fixture: Path, target: Target) -> None:
    print(json.dumps({"benchmark": "Temper observation", "runner": platform.platform(),
                      "python": platform.python_version(), "sqlite": sqlite3.sqlite_version, "uid": os.getuid(),
                      "producer": f"stock v{target.version} tools.calls.handle_function_call (read_file)",
                      "ordinary": "alternating tiny present file and absent file", "burst": "present file, held write lock",
                      "order": OBSERVATION_ORDER, "pairs": len(OBSERVATION_ORDER), "warmups_per_workload_arm": WARMUPS,
                      "measure": "dispatch entry to return", "callback_own_time": "unmeasured"}), flush=True)
    with TemporaryDirectory(prefix="observe-", dir=fixture.parent.parent) as directory:
        for pair, order in enumerate(OBSERVATION_ORDER, 1):
            arm_dirs = {condition: Path(directory) / f"{pair}-{position}" for position, condition in enumerate(order, 1)}
            arms = {condition: run_observation_arm(arm_dirs[condition], fixture, condition) for condition in order}
            latency = {name: paired_latency(arms["off"].pop(name), arms["on"].pop(name))
                       for name in ("ordinary", "burst")}
            print(json.dumps({"observation_pair": pair, "order": order, "latency": latency, "arms": arms}), flush=True)
            if pair == len(OBSERVATION_ORDER):
                # Keep the public CLI recurrence check outside all timed arms.
                actual = report(arm_dirs["on"] / "hermes")
                assert any(p["count"] > 1 for p in actual["patterns"] if p["outcome_class"] == "ok"), actual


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
    # Native built-in discovery imports each release's own tool modules (file tools moved
    # between tested releases), registering their real handlers. No replacement handlers.
    from tools.registry import discover_builtin_tools, registry

    discover_builtin_tools()
    missing = [name for name in ("read_file", "search_files", "skill_manage", "skill_view", "terminal")
               if registry.get_entry(name) is None]
    assert not missing, f"stock built-in discovery did not register {missing}"


def stock_compare_facts(fixture: Path, baseline: date, comparison: date) -> None:
    # Set only Temper's fixture clock. Hermes discovery, registration, and the tool producer are stock.
    collector = registered_collector()
    assert collector is not None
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
    once = {"tool_class": "terminal", "count": 1, "distinct_days": 1, "busiest_day_count": 1}
    assert actual["diagnosis"]["block_sources"] == [
        {**once, "source": "terminal_result", "unknown_reason": None}], actual
    assert actual["diagnosis"]["unclassified"] == [{**once, "reason": "background_process"}], actual
    artifact_privacy(home, actual, fixture, extra_canaries=(
        "temperTerminalCommandCanary_36", ok["output"], str(fixture.parent), "temperTerminalMissingCanary_41",
        "temperTerminalSideEffectCanary_72", blocked["error"], background_id,
    ))
    print("Native terminal: unchanged foreground replies and workdir refusal; normal exit retained 4 classified "
          "outcomes and 1 unknown background start, excluding replay and private payloads")


def assert_native_plugin_block(home: Path, fixture: Path) -> None:
    """A real blocking plugin, not a synthetic event, must produce the plugin_block source."""
    guard = home / "plugins" / BLOCKER
    guard.mkdir(parents=True)
    (guard / "plugin.yaml").write_text(
        f"manifest_version: 1\nname: {BLOCKER}\nversion: 0.0.1\ndescription: Disposable blocking fixture\n"
        "provides_hooks:\n  - pre_tool_call\n")
    (guard / "__init__.py").write_text(
        "def register(ctx):\n"
        "    ctx.register_hook('pre_tool_call', lambda **event: "
        f"{{'action': 'block', 'message': {BLOCK_MESSAGE!r}}} if event['tool_name'] == 'read_file' else None)\n")
    cli(home, "plugins", "enable", BLOCKER)

    def blocked_reads() -> list[str]:
        with native_profile(home):
            if collector := registered_collector():
                assert collector._ready.wait(5) and collector._key is not None, "Temper writer did not start"
            return [dispatch("read_file", {"path": str(fixture)}, "blocked", f"{CALL_PREFIX}-blocked-{index}")
                    for index in (1, 2, 2)]  # the last call replays one identity

    baseline = blocked_reads()
    assert all(BLOCK_MESSAGE in json.loads(reply)["error"] for reply in baseline), baseline
    install(home)
    assert blocked_reads() == baseline, "Temper changed a native plugin block"
    actual = report(home)
    seen = {"tool_class": "file_read", "count": 2, "distinct_days": 1, "busiest_day_count": 2}
    assert actual["diagnosis"] == {
        "blocks": [{**seen, "classified_unique_denominator": 2, "classified_days": 1}],
        "block_sources": [{**seen, "source": "plugin_block", "unknown_reason": None}],
        "unclassified": [],
    }, actual
    artifact_privacy(home, actual, fixture, extra_canaries=(BLOCK_MESSAGE, BLOCKER))
    text = cli(home, "temper", "report", "--days", "7")
    assert "plugin_block: 2 on one UTC day only" in text, text
    assert not any(secret in text for secret in (BLOCK_MESSAGE, BLOCKER, str(fixture), SESSION, TURN, CALL_PREFIX)), text
    print("Native plugin block: unchanged refusals reported as plugin_block without the plugin name or message")


def model_turn_producer(base_url: str) -> None:
    from persistence_assembly import open_persistence, profile_scope
    from run_agent import AIAgent
    from tests.fakes.fake_llm_provider import MODEL_ID

    # Use the stock in-process session pattern from tests/e2e/core/history/_helpers.py.
    # Agent setup discovers plugins normally. The child exits without touching Temper's writer.
    with closing(open_persistence(profile_scope())) as persistence, closing(AIAgent(
        provider="custom", base_url=base_url, api_key=TURN_KEY, model=MODEL_ID,
        persistence=persistence, platform="cli", enabled_toolsets=["file"], quiet_mode=True,
        max_iterations=5, skip_background_review=True,
    )) as agent:
        result = agent.run_conversation("Read the two disposable fixture paths requested by the script.")
        assert result["final_response"] == TURN_REPLY and not result.get("failed") and not result.get("interrupted"), (
            "stock agent did not finish the scripted turn"
        )


def loopback_env(directory: Path) -> dict[str, str]:
    scratch = directory / "tmp"
    scratch.mkdir(parents=True)
    # No inherited credentials, proxies, profile/worker markers or bypasses.
    env = {name: os.environ[name] for name in ("PATH", "PYTHONPATH", "HERMES_RUNTIME_DIR")}
    env.update(HOME=str(directory), HERMES_HOME=str(directory / ".hermes"), TMPDIR=str(scratch),
               XDG_CACHE_HOME=str(directory / "cache"), PYTHONDONTWRITEBYTECODE="1")
    return env


def scripted_replies(requests: list[dict], expected: list[tuple[str, dict]], ids: tuple[str, ...]) -> tuple[str, ...]:
    # Count served responses, not script entries or repeated tool replies in later requests.
    assert [record.get("response") for record in requests] == ["ToolCall"] * len(expected) + ["Text"], (
        "provider did not serve exactly the scripted calls and final answer"
    )
    histories = [record["body"]["messages"] for record in requests]
    offered = {tool["function"]["name"] for tool in requests[0]["body"]["tools"]}
    assert {name for name, _ in expected} <= offered, "stock agent did not offer the scripted tools"
    results = [[message for message in history if message["role"] == "tool"] for history in histories]
    assert [tuple(message["tool_call_id"] for message in batch) for batch in results] == [
        ids[:index] for index in range(len(ids) + 1)
    ], "provider did not receive the native tool replies in sequence by original call ID"
    calls = [call for message in histories[-1] if message["role"] == "assistant"
             for call in message.get("tool_calls") or ()]
    assert [(call["id"], call["function"]["name"], json.loads(call["function"]["arguments"])) for call in calls] == [
        (call_id, name, arguments) for call_id, (name, arguments) in zip(ids, expected, strict=True)
    ], "stock agent did not relay exactly the scripted calls"
    return tuple(message["content"] for message in results[-1])


def assert_read_replies(paths: tuple[Path, Path], replies: tuple[str, ...]) -> None:
    found, missing = map(json.loads, replies)
    assert BODY in found.get("content", "") and not found.get("error"), "present file returned no canary"
    assert missing.get("not_found") is True and missing.get("error") == f"File not found: {paths[1]}", (
        "absent file did not return a native not-found error"
    )


def run_model_turn(directory: Path, paths: tuple[Path, Path], *, enabled: bool) -> tuple[dict, tuple[str, ...]]:
    from tests.fakes.fake_llm_provider import FakeLLMServer, Response, Text, ToolCall, write_hermes_home

    home = directory / ".hermes"
    env = loopback_env(directory)
    args = [{"path": str(path)} for path in paths]
    script: list[Response] = [ToolCall("read_file", arguments) for arguments in args]
    script.append(Text(TURN_REPLY))
    with FakeLLMServer(script, api_key=TURN_KEY) as provider:
        write_hermes_home(home, provider.base_url, api_key=TURN_KEY, extra_config="updates:\n  check: false\n")
        shutil.copytree(CANDIDATE, home / "plugins" / "temper")
        if enabled:
            print(cli(home, "plugins", "enable", "temper", env=env), end="")
        child = subprocess.run((sys.executable, str(Path(__file__).resolve()), "--model-turn-producer", provider.base_url),
                               cwd=directory, env=env, capture_output=True, text=True, timeout=60)
    assert child.returncode == 0, f"stock model turn exited {child.returncode}\n{child.stderr[-2000:]}"

    requests = [record for record in provider.requests if record["kind"] == "main"]
    replies = scripted_replies(requests, [("read_file", arguments) for arguments in args], TURN_CALL_IDS)
    assert_read_replies(paths, replies)

    store = home / "plugin-data" / NAMESPACE
    summary = {
        "main_model_requests": len(requests),
        "requested_tool_calls": sum(record["response"] == "ToolCall" for record in requests),  # one call per response
        "returned_file_reads": {"total": len(replies), "ok": 1, "not_found": 1},
        "distinct_returned_call_ids": len(set(TURN_CALL_IDS)),  # verified against the wire above
        "producer_exit": child.returncode,
        "temper_store_present_before_report": store.exists(),
    }
    db_present = (store / "temper.sqlite3").is_file()
    actual = report(home, env=env) if enabled else None
    if actual is not None and db_present:
        artifact_privacy(home, actual, paths[0], extra_canaries=(str(paths[1]), *TURN_CALL_IDS, TURN_KEY))
    summary["report"] = actual
    return summary, replies


def assert_native_model_turn(fixture: Path) -> None:
    paths = (fixture, fixture.with_name("temperTurnMissingCanary_35.txt"))
    assert not paths[1].exists()
    with TemporaryDirectory(prefix="model-turn-", dir=fixture.parent.parent) as directory:
        off, off_replies = run_model_turn(Path(directory) / "off", paths, enabled=False)
        on, on_replies = run_model_turn(Path(directory) / "on", paths, enabled=True)
        actual = on["report"]  # Separate stock CLI, only after the agent exited normally.
        # Preserve the observed aggregate even when it exposes a coverage gap. Neither
        # the wire ledger nor Temper counts duplicate callbacks for this producer.
        print(json.dumps({"fixture": "native_model_turn", "surface": "AIAgent.run_conversation",
                          "provider": "scripted_loopback", "captured_at_utc": datetime.now(timezone.utc).isoformat(),
                          "replies_identical": on_replies == off_replies, "duplicate_hook_callbacks": None,
                          "off": off, "on": on}, sort_keys=True), flush=True)
        assert not off["temper_store_present_before_report"], "disabled arm created a Temper store"
        assert on["temper_store_present_before_report"], "enabled producer exited without a Temper store"
        assert on_replies == off_replies, "Temper changed the native tool replies sent back to the provider"
        patterns = {(row["tool_class"], row["outcome_class"]):
                    (row["count"], row["classified_unique_denominator"]) for row in actual["patterns"]}
        assert patterns == {("file_read", "ok"): (1, 2), ("file_read", "error"): (1, 2)}, actual
        assert actual["schema_version"] == 1 and actual["state"] == "collecting", actual
        assert actual["coverage"]["total_native_attempts"] is None and not actual["skills"], actual
        assert not any(actual["exclusions"].values()) and not actual["drops"], actual


def wait_for_kanban_owner(home: Path, owner: subprocess.Popen[bytes], code_sha: str) -> None:
    from hermes_cli.gateway_runtime import discover_gateway_endpoint

    def ready() -> bool:
        assert owner.poll() is None, f"native Kanban owner exited at startup: {owner.returncode}"
        verdict = discover_gateway_endpoint(home, timeout=1)
        # Native startup treats a control timeout as a spent probe, not a refusal.
        if verdict.state in ("absent", "starting") or verdict.reason_code == "control_timeout":
            return False
        assert verdict.state == "ready" and verdict.endpoint, (
            f"native Kanban owner discovery: {verdict.state} ({verdict.reason_code})"
        )
        assert verdict.endpoint.profile_id == str(home) and verdict.endpoint.code_sha == code_sha
        return True

    wait_for_observation(ready, "native Kanban owner did not become ready", timeout=45, interval=.1)


def kanban_event(card: dict, run_id: int, kind: str) -> dict:
    matches = [event["payload"] for event in card["events"]
               if event["run_id"] == run_id and event["kind"] == kind]
    assert len(matches) == 1, f"expected one native {kind} event for the completed run"
    return matches[0]


def worker_exited(worker: dict) -> bool:
    # Only the exact PID/birth published by this board in this container; never signal it.
    birth = worker["started_at"].rsplit("|", 1)[-1]
    assert birth.isdecimal(), "native worker birth was not verified"
    try:
        stat = Path(f"/proc/{worker['pid']}/stat").read_text().rsplit(")", 1)[1].split()
    except FileNotFoundError:
        return True
    return stat[0] in ("Z", "X") or stat[19] != birth  # state (field 3), start ticks (field 22)


def read_kanban_policy(home: Path, admitted: dict) -> dict:
    # Pin the native owner's durable policy, not an environment flag or the generic platform label.
    db = home / "state.db"
    assert admitted["db"] == str(db), "owner admission did not name the disposable state DB"
    session_id = admitted["session_id"]
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
        row = conn.execute("SELECT value FROM state_meta WHERE key = ?",
                           ("gateway.local_policy.v1:" + session_id,)).fetchone()
    assert row is not None, "native owner did not persist the admitted session policy"
    receipt = json.loads(row[0])
    assert (receipt["session_id"], receipt["request_id"], receipt["profile_id"]) == (
        session_id, admitted["request_id"], str(home)
    ), "stored session does not match the native owner admission"
    return receipt["policy"]


def verify_kanban_worker(home: Path, card: dict, task_id: str, owner_pid: int, log: str) -> tuple[dict, dict]:
    assert card["task"]["status"] == "done" and len(card["runs"]) == 1, "card did not complete in one native run"
    run = card["runs"][0]
    run_id = run["id"]
    assert (run["profile"], run["status"], run["outcome"], run["summary"]) == (
        "default", "done", "completed", KANBAN_SUMMARY
    ), "native run is not the probe completion"
    admitted = kanban_event(card, run_id, "owner_admitted")
    assert admitted["pid"] == owner_pid and admitted["request_id"] == "kanban:" + json.dumps(
        [KANBAN_BOARD, task_id, run_id], separators=(",", ":")
    ), "native owner did not admit this board/card/run"
    assert f"Session: {admitted['session_id']}" in log.splitlines(), "submitter did not receive that admission"
    bound = kanban_event(card, run_id, "worker_bound")
    result = kanban_event(card, run_id, "worker_result")
    assert result == {"pid": bound["pid"], "claim_lock": bound["claim_lock"], "exit_code": 0,
                      "last_output": TURN_REPLY}, "bound interpreter did not return the scripted success"
    kanban_event(card, run_id, "completed")
    spawned = kanban_event(card, run_id, "spawned")
    assert len({spawned["pid"], bound["pid"], owner_pid}) == 3, "submitter, worker and owner were not distinct"
    for worker in (spawned, bound):
        wait_for_observation(lambda: worker_exited(worker), "native worker process did not exit")
    policy = read_kanban_policy(home, admitted)
    context = json.loads(policy["kanban_json"])
    assert (context["board"], context["task_id"], context["run_id"], context["claim_lock"]) == (
        KANBAN_BOARD, task_id, run_id, bound["claim_lock"]
    ), "worker context does not match this attempt"
    assert (policy["source"], policy["platform"], policy["safe_mode"], policy["ignore_user_config"]) == (
        "kanban", "cli", False, False
    ), "this attempt was not the ordinary Kanban worker policy"
    return run, policy


def kanban_ledger_progress(board_dir: Path, task_id: str) -> dict[str, int] | None:
    # This is a diagnostic read, not a second operator tick. Never select event payloads.
    kinds = ("spawned", "owner_admitted", "worker_bound", "worker_result", "worker_lost", "completed")
    try:
        with closing(sqlite3.connect((board_dir / "kanban.db").as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            rows = dict(conn.execute("""
                SELECT kind, count(*) FROM task_events
                WHERE task_id = ? AND run_id IS NOT NULL
                GROUP BY kind
            """, (task_id,)))
    except sqlite3.Error:
        return None  # unreadable is not an empty ledger
    return {kind: rows.get(kind, 0) for kind in kinds}


def print_kanban_failure(board_dir: Path, task_id: str, stage: str, requests: list[dict],
                         owner_exit: int | None) -> None:
    from hermes_cli.quiet_single_query import KANBAN_WORKER_EXIT_TRAILER

    try:
        log = (board_dir / "logs" / f"{task_id}.log").read_text(errors="replace")
        lines = set(log.split("\n")[:-1])  # only complete lines, even if the submitter is still alive
    except OSError:
        lines = set()
    # The submitter renders GatewayRPCError as a bounded reason. Never echo the line or its suffix.
    refusal_codes = ("permission_denied", "profile_mismatch", "invalid_params", "invalid_kanban_claim",
                     "stale_kanban_claim", "workspace_unavailable")
    posts = [record for record in requests.copy() if record["kind"] in ("main", "aux")]
    print(json.dumps({
        "fixture": "native_kanban_failure", "stage": stage, "owner_exit": owner_exit,
        "board_events": kanban_ledger_progress(board_dir, task_id),
        "submitter_exits": [code for code in (0, 1, 75, 78, 130) if f"{KANBAN_WORKER_EXIT_TRAILER}{code}" in lines],
        "submitter_refusal_codes": [code for code in refusal_codes if f"Kanban owner refused: {code}" in lines],
        "provider_posts": len(posts),
        "provider_main_posts": sum(record["kind"] == "main" for record in posts),
        # The pinned fake records valid JSON POSTs before checking the Bearer header (401 on mismatch).
        "provider_key_rejections": sum(record["auth"] != f"Bearer {TURN_KEY}" for record in posts),
        "provider_main_responses_selected": sum(
            record["kind"] == "main" and record.get("response") in ("ToolCall", "Text") for record in posts
        ),
    }, sort_keys=True), flush=True)


def run_kanban_card(home: Path, workspace: Path, env: dict[str, str], requests: list[dict],
                    code_sha: str) -> tuple[str, int, dict]:
    from hermes_cli.quiet_single_query import KANBAN_WORKER_EXIT_TRAILER

    def board(*args: str) -> str:
        return cli(home, "kanban", "--board", KANBAN_BOARD, *args, env=env)

    task_id = json.loads(board("create", "Temper coverage probe", "--assignee", "default",
                               "--workspace", f"dir:{workspace}", "--json"))["id"]
    board_dir = home / "kanban" / "boards" / KANBAN_BOARD
    with (home / "fixture-owner.log").open("wb") as log_file:
        owner = subprocess.Popen((*HERMES, "--profile", "default", "gateway", "run", "--quiet"),
                                 cwd=workspace, env=env, stdin=subprocess.DEVNULL,
                                 stdout=log_file, stderr=subprocess.STDOUT)
    stage = "owner_readiness"
    try:
        wait_for_kanban_owner(home, owner, code_sha)
        stage = "dispatch"
        tick = json.loads(board("dispatch", "--max", "1", "--json"))
        assert [entry["task_id"] for entry in tick["spawned"]] == [task_id], "native dispatcher did not spawn the card"
        log_path = board_dir / "logs" / f"{task_id}.log"

        def exit_recorded() -> bool:
            assert owner.poll() is None, f"native Kanban owner stopped during the attempt: {owner.returncode}"
            return log_path.is_file() and any(line.startswith(KANBAN_WORKER_EXIT_TRAILER) and line.endswith("\n")
                                              for line in log_path.read_text().splitlines(keepends=True))

        stage = "submitter_exit"
        wait_for_observation(exit_recorded, "native Kanban submitter did not publish an exit", timeout=75, interval=.1)
        log = log_path.read_text()
        # The native writer emits one flushed line. Read its complete value, not just the prefix.
        exits = [line.removeprefix(KANBAN_WORKER_EXIT_TRAILER) for line in log.splitlines()
                 if line.startswith(KANBAN_WORKER_EXIT_TRAILER)]
        assert exits == ["0"], "native Kanban submitter did not record one normal exit"
        stage = "completed_worker_provenance"
        card = json.loads(board("show", task_id, "--json"))
        run, policy = verify_kanban_worker(home, card, task_id, owner.pid, log)
        # Only reap after observing both actual exits. A tick while the completed submitter
        # is still alive may terminate it and would not demonstrate normal completion.
        stage = "post_exit_reap"
        reaped = json.loads(board("dispatch", "--max", "0", "--json"))
        assert not (reaped["spawned"] or reaped["reaped_terminal_workers"] or reaped["crashed"])
        provenance = {"task_status": card["task"]["status"], "source": policy["source"],
                      "policy_platform": policy["platform"], "safe_mode": policy["safe_mode"],
                      "submitter_exit": int(exits[0]), "managed_worker_exited": True,
                      "worker_result_exit_code": 0, "managed_worker_os_exit_code": None}
    except Exception:
        print_kanban_failure(board_dir, task_id, stage, requests, owner.poll())
        # CLI exceptions can contain raw stderr; even a chained traceback would publish it.
        raise AssertionError(f"native Kanban failed at {stage}; see native_kanban_failure") from None
    finally:
        # The owner, unlike the dispatcher/managed children, is this verifier's own process.
        # Ctrl-C is a native graceful stop. The enclosing disposable container owns timeout cleanup.
        if owner.poll() is None:
            owner.send_signal(signal.SIGINT)
        owner.wait(timeout=30)
    assert owner.returncode == 0, f"native Kanban owner did not stop cleanly: {owner.returncode}"
    return task_id, run["id"], provenance


def assert_native_kanban(fixture: Path, target: Target) -> None:
    from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall, write_hermes_home

    with TemporaryDirectory(prefix="kanban-", dir=fixture.parent.parent) as directory:
        root = Path(directory)
        home, workspace = root / ".hermes", root / "workspace"
        workspace.mkdir()
        env = loopback_env(root)
        env["HERMES_KANBAN_HOME"] = str(home)  # operator board root, not worker identity
        paths = (workspace / fixture.name, workspace / "temperKanbanMissingCanary_48.txt")
        shutil.copyfile(fixture, paths[0])
        expected = [("read_file", {"path": str(path)}) for path in paths]
        expected.append(("kanban_complete", {"summary": KANBAN_SUMMARY}))
        ids = (*TURN_CALL_IDS, "call_fake_3")
        with FakeLLMServer([*(ToolCall(name, args) for name, args in expected), Text(TURN_REPLY)],
                           api_key=TURN_KEY) as provider:
            write_hermes_home(home, provider.base_url, api_key=TURN_KEY, extra_config=(
                "updates:\n  check: false\nkanban:\n  dispatch_in_gateway: false\n"
                "platform_toolsets:\n  cli: [file]\n"
            ))
            # Unlike the in-process fixture, the managed worker resolves its own route. The pinned
            # resolver will not implicitly send OPENAI_API_KEY to this custom loopback endpoint.
            config_path = home / "config.yaml"
            config = config_path.read_text()
            assert config.startswith("model:\n"), "pinned fake provider config no longer starts with the model block"
            config_path.write_text(config.replace("model:\n", "model:\n  key_env: OPENAI_API_KEY\n", 1))
            shutil.copytree(CANDIDATE, home / "plugins" / "temper")
            cli(home, "plugins", "enable", "temper", env=env)
            cli(home, "kanban", "boards", "create", KANBAN_BOARD, env=env)
            task_id, run_id, provenance = run_kanban_card(home, workspace, env, provider.requests, target.commit)
        requests = [record for record in provider.requests if record["kind"] == "main"]
        replies = scripted_replies(requests, expected, ids)
        assert_read_replies(paths, replies[:2])
        assert any(message["role"] == "user" and f"work kanban task {task_id}" in message["content"]
                   for message in requests[0]["body"]["messages"]), "provider did not see the admitted card prompt"
        completion = json.loads(replies[2])
        assert (completion["ok"], completion["task_id"], completion["run_id"]) == (
            True, task_id, run_id
        ), "native completion reply did not close the admitted run"
        report_kanban_coverage(home, paths, env, provenance, len(requests), ids)


def report_kanban_coverage(home: Path, paths: tuple[Path, Path], env: dict[str, str],
                           provenance: dict, main_requests: int, ids: tuple[str, ...]) -> None:
    db_present = (home / "plugin-data" / NAMESPACE / "temper.sqlite3").is_file()
    actual = report(home, env=env)  # Separate stock CLI, after both worker processes exited.
    if db_present:
        artifact_privacy(home, actual, paths[0], extra_canaries=(str(paths[1]), *ids, TURN_KEY))
    readable = db_present and actual["state"] != "unavailable"
    print(json.dumps({
        "fixture": "native_kanban_worker", "surface": "kanban.run/agent.managed_worker",
        "captured_at_utc": datetime.now(timezone.utc).isoformat(), "provider": "scripted_loopback",
        **provenance, "main_model_requests": main_requests,
        "distinct_returned_call_ids": len(set(ids)), "attempted_probe_reads": 2,
        "returned_file_reads": {"ok": 1, "not_found": 1}, "outside_temper_tool_allowlist": 1,
        "classified_file_reads": sum(row["count"] for row in actual["patterns"]
                                     if row["tool_class"] == "file_read") if readable else None,
        "exclusions": actual["exclusions"] if readable else None,
        "drops": actual["drops"] if readable else None, "report": actual,
        "temper_db_present_before_report": db_present, "duplicate_hook_callbacks": None,
        "total_native_attempts": None,
        "safe_worker_contrast": "not exercised: this verifier submits no safe-mode Kanban admission; "
                                "no safe-worker call ledger, exits or retained counts",
    }, sort_keys=True), flush=True)
    assert actual["schema_version"] == 1 and actual["coverage"]["total_native_attempts"] is None, actual
    # Missing observations are the measurement, not a verdict on the worker or the plugin.
    assert all(row["tool_class"] == "file_read" and row["classified_unique_denominator"] <= 2
               for row in actual["patterns"]), "report attributed more than the independently verified probe scope"


def main() -> None:
    assert os.getuid() == 65532
    if len(sys.argv) == 3 and sys.argv[1] == "--terminal-producer":
        terminal_producer(Path(sys.argv[2]))
        return
    if len(sys.argv) == 3 and sys.argv[1] == "--model-turn-producer":
        model_turn_producer(sys.argv[2])
        return
    # The producers above are children of a checked parent; the loopback env omits the target.
    target = expected_target()
    check_target(target, installed_target())
    if sys.argv[1:] == ["--check-target"]:
        return
    assert len(sys.argv) == 1, "usage: native_verify.py [--check-target]"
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
    assert_native_plugin_block(home.with_name("blocked"), fixture)

    print(cli(home, "plugins", "disable", "temper"), end="")
    disabled = invoke(home, "temper", "status", "--json")
    assert disabled.returncode != 0
    print(cli(home, "plugins", "remove", "temper"), end="")
    assert not (home / "plugins" / "temper").exists() and (root / "temper.sqlite3").exists()
    shutil.rmtree(root)  # explicit operator purge, intentionally separate from uninstall
    assert not root.exists() and native_skill.read_bytes() == skill_bytes
    print("Native assertions: exact recurrence denominators, unchanged returns, skill mutation/reuse/lock, "
          "multiplexed profile isolation, fail-open corruption, artifact privacy, disable, uninstall and purge")
    observation_timing(fixture, target)
    assert_native_model_turn(fixture)
    assert_native_kanban(fixture, target)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--observation-arm"]:
        _, _, condition, fixture_arg = sys.argv
        arm = observation_arm(Path(os.environ["HERMES_HOME"]), Path(fixture_arg), condition)
        print(OBSERVATION_RESULT + json.dumps(arm))
    else:
        main()
