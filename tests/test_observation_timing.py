# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import unittest

from scripts.native_verify import OBSERVATION_ORDER, paired_latency


class ObservationTimingTests(unittest.TestCase):
    def test_each_pair_has_both_arms_and_each_arm_goes_first_twice(self):
        self.assertCountEqual(OBSERVATION_ORDER, [("off", "on"), ("on", "off")] * 2)

    def test_nearest_rank_tail_and_signed_millisecond_deltas(self):
        off = [ms * 1_000_000 for ms in range(100, 0, -1)]
        on = [96_000_000] * 100
        self.assertEqual(paired_latency(off, on), {
            "samples_per_arm": 100,
            "p50": {"off_ms": 50, "on_ms": 96, "on_minus_off_ms": 46},
            "p95": {"off_ms": 95, "on_ms": 96, "on_minus_off_ms": 1},
            "p99": {"off_ms": 99, "on_ms": 96, "on_minus_off_ms": -3},
        })

    def test_nearest_rank_rounds_up_with_short_samples(self):
        result = paired_latency([7_000_000, 2_000_000, 4_000_000], [0, 0, 0])
        self.assertEqual(result["samples_per_arm"], 3)
        self.assertEqual(result["p50"]["off_ms"], 4)
        self.assertEqual(result["p95"]["off_ms"], 7)
        self.assertEqual(result["p99"]["off_ms"], 7)

    def test_incomplete_pairs_are_not_summarized(self):
        with self.assertRaises(AssertionError):
            paired_latency([1], [1, 2])
        with self.assertRaises(AssertionError):
            paired_latency([], [])
