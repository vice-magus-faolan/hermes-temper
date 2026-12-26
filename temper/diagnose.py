# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded reasons for blocked and unclassified calls, and how often they recur by UTC day.

Every reason is a label written here. Producer text is only ever compared for equality with
these labels; a value that does not match becomes a fixed "unknown" label and is discarded.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Iterable

# Exact ``error_type`` values stock Hermes sends with ``post_tool_call`` status=blocked. They name
# the Hermes step that refused the call, not a plugin, a rule or a motive.
HOOK_BLOCK_SOURCES = frozenset({
    "plugin_block", "guardrail_block", "tool_scope_block", "hosted_tool_refused",
    "suspected_pruned_tool_arguments", "tool_dispatch_unrecorded", "tool_dispatch_interrupted",
})
# The terminal tool ran its own checks and replied status=blocked; the hook itself was not blocked.
TERMINAL_RESULT = "terminal_result"
BLOCK_SOURCES = HOOK_BLOCK_SOURCES | {TERMINAL_RESULT}
CONFLICTING = "conflicting"  # replays of one identity agree on the outcome but not on its reason
UNKNOWN_BLOCK_SOURCES = frozenset({"missing", "unsupported", CONFLICTING})
UNCLASSIFIED_REASONS = frozenset({
    "tool_timeout", "missing_status", "unsupported_status", "missing_reply", "oversized_reply",
    "unstructured_reply", "pending_approval", "background_process", "error_reply",
    "unsupported_reply", CONFLICTING,
})
NOT_RECORDED = "not_recorded"  # retained by a Temper version that stored no reason
_MAX_LABEL = max(map(len, HOOK_BLOCK_SOURCES))


def block_source(error_type: object) -> str:
    if error_type is None:
        return "missing"
    if type(error_type) is str and len(error_type) <= _MAX_LABEL and error_type in HOOK_BLOCK_SOURCES:
        return error_type
    return "unsupported"


def _recurrence(days: Counter) -> dict:
    return dict(count=days.total(), distinct_days=len(days), busiest_day_count=max(days.values(), default=0))


def diagnose(rows: Iterable[tuple[str, str | None, str | None, str, int]]) -> dict:
    """Summarize (tool, outcome, reason, day, count) groups of unconflicted retained calls."""
    classified: defaultdict[str, Counter] = defaultdict(Counter)
    blocked: defaultdict[str, Counter] = defaultdict(Counter)
    sources: defaultdict[tuple[str, str], Counter] = defaultdict(Counter)
    unclassified: defaultdict[tuple[str, str], Counter] = defaultdict(Counter)
    for tool, outcome, reason, day, count in rows:
        if outcome is None:
            allowed = UNCLASSIFIED_REASONS
        else:
            allowed = BLOCK_SOURCES | UNKNOWN_BLOCK_SOURCES if outcome == "blocked" else frozenset()
        if reason is not None and reason not in allowed:
            raise ValueError("unrecognized stored reason")
        label = NOT_RECORDED if reason is None else reason
        if outcome is None:
            unclassified[tool, label][day] += count
            continue
        classified[tool][day] += count
        if outcome == "blocked":
            blocked[tool][day] += count
            sources[tool, label][day] += count

    def ranked(groups: dict[tuple[str, str], Counter]) -> list[tuple[str, str, Counter]]:
        return sorted(((tool, label, days) for (tool, label), days in groups.items()),
                      key=lambda row: (row[0], -row[2].total(), row[1]))

    return {
        "blocks": [dict(tool_class=tool, **_recurrence(blocked[tool]),
                        classified_unique_denominator=days.total(), classified_days=len(days))
                   for tool, days in sorted(classified.items())],
        "block_sources": [dict(tool_class=tool, source=label if label in BLOCK_SOURCES else None,
                               unknown_reason=None if label in BLOCK_SOURCES else label, **_recurrence(days))
                          for tool, label, days in ranked(sources)],
        "unclassified": [dict(tool_class=tool, reason=label, **_recurrence(days))
                         for tool, label, days in ranked(unclassified)],
    }


def _spread(row: dict) -> str:
    if row["distinct_days"] == 1:
        return "on one UTC day only"
    return f"across {row['distinct_days']} distinct UTC days (busiest day: {row['busiest_day_count']})"


def _counts(counts: dict[str, int]) -> str:
    return ", ".join(f"{name} {count}" for name, count in counts.items() if count) or "none recorded"


def _render_blocks(result: dict) -> list[str]:
    lines = ["", "Blocked calls, out of classified calls for each tool:"]
    for row in result["diagnosis"]["blocks"]:
        tool, count, total = row["tool_class"], row["count"], row["classified_unique_denominator"]
        spread = f", {_spread(row)}" if count else ""
        lines.append(f"  {tool}: {count} of {total} ({count / total:.1%}){spread}; "
                     f"classified calls on {row['classified_days']} UTC day(s)")
        for source in result["diagnosis"]["block_sources"]:
            if source["tool_class"] == tool:
                label = source["source"] or f"unknown source ({source['unknown_reason']})"
                lines.append(f"    {label}: {source['count']} {_spread(source)}")
        others = {pattern["outcome_class"]: pattern["count"] for pattern in result["patterns"]
                  if pattern["tool_class"] == tool and pattern["outcome_class"] != "blocked"}
        lines.append(f"    other outcomes: {_counts(others)}")
    return lines if len(lines) > 2 else [*lines, "  no classified calls retained"]


def render_report(result: dict) -> str:
    window = result["window"]
    diagnostic = f" ({result['diagnostic']})" if result["diagnostic"] else ""
    lines = [f"Temper report: {result['state']}{diagnostic}",
             f"{window['start_day_utc']} to {window['end_day_utc']} UTC, inclusive; the last day is still in progress"]
    if result["diagnosis"] is None:
        lines += ["", "The store could not be read. Counts are unknown, not zero."]
    else:
        lines += _render_blocks(result)
        lines += ["", "Could not be classified, and not in the totals above:"]
        lines += [f"  {row['tool_class']}: {row['reason']}: {row['count']} {_spread(row)}"
                  for row in result["diagnosis"]["unclassified"]] or ["  none retained"]
        untyped = {name: count for name, count in result["exclusions"].items() if name != "unknown_outcome"}
        lines += [f"  no reliable tool or reason: {_counts(untyped)}",
                  "", f"Lost observations: {_counts(result['drops'])}"]
    if result["local_pending_drops"] or result["local_pending_facts"]:
        lines.append("This process also has unwritten observations or drops; see --json.")
    return "\n".join([*lines, "", "Counts are distinct retained calls, not every attempt. A source is the step that "
                      "refused the call; it does not identify a plugin, rule or cause."])
