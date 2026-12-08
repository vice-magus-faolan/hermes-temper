# SPDX-License-Identifier: GPL-3.0-or-later
"""Descriptive comparisons of retained, classified Observe attempts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction

from .runtime import RETENTION_DAYS, SCHEMA_VERSION, Store, _STORE_ERRORS

MIN_CLASSIFIED = 5


@dataclass(frozen=True, slots=True)
class Window:
    start: date
    end: date

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError("window start must not be after its end")

    def bounds(self) -> tuple[str, str]:
        return self.start.isoformat(), self.end.isoformat()


def _sample(window: Window, evidence: dict | None = None, *, outcome: str) -> dict:
    start, end = window.bounds()
    sample: dict = dict(start_day_utc=start, end_day_utc=end, numerator=None,
                        classified_unique_denominator=None, rate=None, exclusions=None, drops=None)
    if evidence is not None:
        patterns = evidence["patterns"]  # Already restricted to the selected tool.
        denominator = sum(row["count"] for row in patterns)
        numerator = next((row["count"] for row in patterns if row["outcome_class"] == outcome), 0)
        sample.update(numerator=numerator, classified_unique_denominator=denominator,
                      rate=numerator / denominator if denominator else None,
                      exclusions=evidence["exclusions"], drops=evidence["drops"])
    return sample


def _shortfalls(sample: dict, window: Window, today: date) -> list[str]:
    reasons = []
    denominator = sample["classified_unique_denominator"]
    if denominator == 0:
        reasons.append("no_classified_observations")
    elif denominator < MIN_CLASSIFIED:
        reasons.append("below_minimum_classified")
    if any(sample["exclusions"].values()) or sample["drops"]:
        reasons.append("known_partial_evidence")
    if window.end == today:
        reasons.append("utc_day_in_progress")
    return reasons


def _describe_changes(result: dict, windows: dict[str, Window], observed: tuple[dict, ...],
                      outcome: str, today: date) -> dict:
    for (name, window), evidence in zip(windows.items(), observed, strict=True):
        sample = _sample(window, evidence, outcome=outcome)
        result[name] = sample
        reasons = _shortfalls(sample, window, today)
        if reasons:
            result["reasons"][name] = reasons
    if not result["reasons"]:
        previous, current = (Fraction(result[name]["numerator"], result[name]["classified_unique_denominator"])
                             for name in windows)
        result.update(state="compared", percentage_point_change=float((current - previous) * 100))
        if previous:
            result["relative_change"] = float((current - previous) / previous)
    return result


def compare(store: Store, baseline: Window, comparison: Window, *, tool: str, outcome: str,
            today: date | None = None) -> dict:
    if max(baseline.start, comparison.start) <= min(baseline.end, comparison.end):
        raise ValueError("windows must not overlap (end dates are inclusive)")
    today = today if today is not None else datetime.now(timezone.utc).date()
    cutoff = today - timedelta(days=RETENTION_DAYS - 1)
    windows = {"baseline": baseline, "comparison": comparison}
    result: dict = dict(schema_version=SCHEMA_VERSION, state="insufficient_evidence", tool_class=tool,
                        outcome_class=outcome, minimum_classified_per_window=MIN_CLASSIFIED,
                        percentage_point_change=None, reasons={},
                        coverage=dict(total_native_attempts=None, pending_evidence=None,
                                      retention_days=RETENTION_DAYS, workload_comparability="not_identifiable",
                                      intervention_attribution="not_identifiable", model_and_environment="not_identifiable",
                                      effective_skill_application="not_identifiable"))
    for name, window in windows.items():
        result[name] = _sample(window, outcome=outcome)
        if window.start < cutoff or window.end > today:
            result["reasons"][name] = ["outside_retention"]
    if result["reasons"]:
        return result

    try:
        observed = store.read_windows(baseline.bounds(), comparison.bounds(), tool_class=tool)
    except FileNotFoundError:
        result["reasons"]["store"] = ["store_missing"]
        return result
    except _STORE_ERRORS:
        result["reasons"]["store"] = ["store_unavailable"]
        return result

    return _describe_changes(result, windows, observed, outcome, today)
