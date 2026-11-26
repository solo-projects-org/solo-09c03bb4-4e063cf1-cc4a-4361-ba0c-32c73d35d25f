from __future__ import annotations

import itertools
import json
import random
import time
import unittest
from pathlib import Path

from app.reconcile import (
    STATUS_MULTIPLE,
    STATUS_PENDING,
    STATUS_UNIQUE,
    ReconcileInputError,
    reconcile,
)

EXAMPLE_DIR = Path(__file__).resolve().parents[1] / "examples"


def brute_force(
    start,
    total_laps,
    low,
    high,
    readings,
    manual,
):
    candidates = []
    unique_readings = sorted(set(readings))
    for lap in range(1, total_laps + 1):
        candidates.append([manual[lap]] if lap in manual else unique_readings)

    valid = []
    for seq in itertools.product(*candidates):
        previous = start
        ok = True
        for current in seq:
            delta = current - previous
            if current <= previous or not (low <= delta <= high):
                ok = False
                break
            previous = current
        if ok:
            valid.append(list(seq))
    return valid


def assert_valid_witness(testcase, result, witness):
    testcase.assertIn("crossing_times_ms", witness)
    seq = witness["crossing_times_ms"]
    testcase.assertEqual(len(seq), result["total_laps"])
    points = [result["start_time_ms"], *seq]
    low, high = result["lap_duration_interval_ms"]
    for i in range(1, len(points)):
        testcase.assertLess(points[i - 1], points[i])
        testcase.assertGreaterEqual(points[i] - points[i - 1], low)
        testcase.assertLessEqual(points[i] - points[i - 1], high)
    testcase.assertEqual(witness["finish_time_ms"], seq[-1])
    testcase.assertEqual(witness["net_time_ms"], seq[-1] - result["start_time_ms"])


class ReconcileTests(unittest.TestCase):
    def test_unique_finish_with_internal_alternatives(self):
        result = reconcile(
            start_time_ms=0,
            total_laps=2,
            min_lap_ms=10000,
            max_lap_ms=20000,
            readings_ms=[10000, 10000, 15000, 25000],
        )
        self.assertEqual(result["status"], STATUS_UNIQUE)
        self.assertEqual(result["finish_time_ms"], 25000)
        self.assertEqual(result["net_time_ms"], 25000)
        self.assertEqual(result["feasible_finish_time_count"], 1)
        self.assertEqual(result["feasible_sequence_count"], 2)
        self.assertEqual(
            result["representative_sequence"]["crossing_times_ms"], [10000, 25000]
        )
        assert_valid_witness(testcase=self, result=result, witness=result["representative_sequence"])

    def test_multiple_finish_returns_extreme_witnesses(self):
        result = reconcile(
            start_time_ms=0,
            total_laps=2,
            min_lap_ms=10000,
            max_lap_ms=20000,
            readings_ms=[10000, 15000, 25000, 30000],
        )
        self.assertEqual(result["status"], STATUS_MULTIPLE)
        self.assertEqual(result["feasible_finish_time_count"], 2)
        self.assertEqual(result["feasible_sequence_count"], 4)
        self.assertEqual(result["earliest"]["finish_time_ms"], 25000)
        self.assertEqual(result["latest"]["finish_time_ms"], 30000)
        self.assertEqual(
            result["earliest"]["crossing_times_ms"], [10000, 25000]
        )
        # Largest predecessor gives the lexicographically largest latest path.
        self.assertEqual(result["latest"]["crossing_times_ms"], [15000, 30000])
        assert_valid_witness(self, result, result["earliest"])
        assert_valid_witness(self, result, result["latest"])

    def test_manual_time_fills_missed_reading(self):
        result = reconcile(
            start_time_ms=0,
            total_laps=3,
            min_lap_ms=10000,
            max_lap_ms=20000,
            readings_ms=[10000, 30000],
            manual_times=[{"lap": 2, "time_ms": 20000}],
        )
        self.assertEqual(result["status"], STATUS_UNIQUE)
        self.assertEqual(result["net_time_ms"], 30000)
        self.assertEqual(
            result["crossing_times_ms"], [10000, 20000, 30000]
        )
        self.assertTrue(result["representative_sequence"]["crossings"][1]["is_manual"])

    def test_all_laps_can_be_manual_without_readings(self):
        result = reconcile(
            start_time_ms=1000,
            total_laps=2,
            min_lap_ms=100,
            max_lap_ms=200,
            readings_ms=[],
            manual_times={1: 1150, 2: 1300},
        )
        self.assertEqual(result["status"], STATUS_UNIQUE)
        self.assertEqual(result["net_time_ms"], 300)

    def test_single_manual_object_shape(self):
        result = reconcile(
            start_time_ms=0,
            total_laps=2,
            min_lap_ms=10,
            max_lap_ms=20,
            readings_ms=[20],
            manual_times={"lap": 1, "time_ms": 10},
        )
        self.assertEqual(result["status"], STATUS_UNIQUE)
        self.assertEqual(result["crossing_times_ms"], [10, 20])

    def test_no_solution_is_pending_review(self):
        result = reconcile(
            start_time_ms=0,
            total_laps=3,
            min_lap_ms=10000,
            max_lap_ms=20000,
            readings_ms=[10000, 30000],
            manual_times={"2": 25000},
        )
        self.assertEqual(result["status"], STATUS_PENDING)
        self.assertEqual(result["status_zh"], "待核")
        self.assertEqual(result["feasible_sequence_count"], 0)
        self.assertEqual(result["diagnostics"]["first_unreachable_lap"], 3)

    def test_strict_increase_is_enforced_when_minimum_is_zero(self):
        result = reconcile(
            start_time_ms=0,
            total_laps=2,
            min_lap_ms=0,
            max_lap_ms=100,
            readings_ms=[0, 1, 10],
        )
        self.assertEqual(result["status"], STATUS_UNIQUE)
        self.assertEqual(result["crossing_times_ms"], [1, 10])

    def test_closed_interval_boundaries_are_included(self):
        result = reconcile(
            start_time_ms=100,
            total_laps=1,
            min_lap_ms=10,
            max_lap_ms=20,
            readings_ms=[110, 120],
        )
        self.assertEqual(result["status"], STATUS_MULTIPLE)
        self.assertEqual(result["earliest"]["finish_time_ms"], 110)
        self.assertEqual(result["latest"]["finish_time_ms"], 120)

    def test_unsorted_and_duplicate_readings(self):
        result = reconcile(
            start_time_ms=1000,
            total_laps=1,
            min_lap_ms=10,
            max_lap_ms=20,
            readings_ms=[1020, 1010, 1010, 1015],
        )
        self.assertEqual(result["status"], STATUS_MULTIPLE)
        self.assertEqual(result["distinct_reading_count"], 3)
        self.assertEqual(result["earliest"]["finish_time_ms"], 1010)
        self.assertEqual(result["latest"]["finish_time_ms"], 1020)

    def test_invalid_inputs(self):
        with self.assertRaises(ReconcileInputError):
            reconcile(
                start_time_ms=0,
                total_laps=51,
                min_lap_ms=1,
                max_lap_ms=2,
                readings_ms=[],
            )
        with self.assertRaises(ReconcileInputError):
            reconcile(
                start_time_ms=0,
                total_laps=1,
                min_lap_ms=3,
                max_lap_ms=2,
                readings_ms=[],
            )
        with self.assertRaises(ReconcileInputError):
            reconcile(
                start_time_ms=0,
                total_laps=1,
                min_lap_ms=1,
                max_lap_ms=2,
                readings_ms=list(range(3001)),
            )
        with self.assertRaises(ReconcileInputError):
            reconcile(
                start_time_ms=0,
                total_laps=2,
                min_lap_ms=1,
                max_lap_ms=2,
                readings_ms=[1],
                manual_times={3: 2},
            )

    def test_example_files_1_to_4(self):
        expected = {
            "01_unique_finish.json": STATUS_UNIQUE,
            "02_multiple_finish.json": STATUS_MULTIPLE,
            "03_manual_fill.json": STATUS_UNIQUE,
            "04_no_solution.json": STATUS_PENDING,
        }
        for name, status in expected.items():
            with self.subTest(name=name):
                payload = json.loads((EXAMPLE_DIR / name).read_text(encoding="utf-8"))
                low = payload.get("min_lap_ms")
                high = payload.get("max_lap_ms")
                if low is None or high is None:
                    low, high = payload["lap_duration_interval_ms"]
                result = reconcile(
                    start_time_ms=payload["start_time_ms"],
                    total_laps=payload["total_laps"],
                    min_lap_ms=low,
                    max_lap_ms=high,
                    readings_ms=payload["readings_ms"],
                    manual_times=payload.get("manual_times"),
                    runner_id=payload.get("runner_id"),
                )
                self.assertEqual(result["status"], status)

    def test_random_small_cases_match_brute_force(self):
        rng = random.Random(20261125)
        for case in range(300):
            n = rng.randint(1, 4)
            low = rng.randint(1, 4)
            high = low + rng.randint(0, 5)
            start = rng.randint(0, 3)
            readings = [rng.randint(start, start + n * (high + 2)) for _ in range(7)]
            manual = {}
            if rng.random() < 0.45:
                lap = rng.randint(1, n)
                # Sometimes choose a reading, sometimes an arbitrary integer.
                manual[lap] = rng.choice(readings) if readings and rng.random() < 0.7 else rng.randint(start, start + n * high)

            with self.subTest(case=case, n=n, low=low, high=high, manual=manual):
                result = reconcile(
                    start_time_ms=start,
                    total_laps=n,
                    min_lap_ms=low,
                    max_lap_ms=high,
                    readings_ms=readings,
                    manual_times=manual,
                )
                valid = brute_force(start, n, low, high, readings, manual)
                finishes = sorted({seq[-1] for seq in valid})

                if not valid:
                    self.assertEqual(result["status"], STATUS_PENDING)
                    self.assertEqual(result["feasible_sequence_count"], 0)
                    continue

                self.assertEqual(result["feasible_sequence_count"], len(valid))
                self.assertEqual(
                    result["feasible_finish_time_count"], len(finishes)
                )

                if len(finishes) == 1:
                    self.assertEqual(result["status"], STATUS_UNIQUE)
                    self.assertEqual(result["finish_time_ms"], finishes[0])
                    witness = result["representative_sequence"]["crossing_times_ms"]
                    self.assertIn(witness, valid)
                else:
                    self.assertEqual(result["status"], STATUS_MULTIPLE)
                    self.assertEqual(
                        result["earliest"]["finish_time_ms"], finishes[0]
                    )
                    self.assertEqual(
                        result["latest"]["finish_time_ms"], finishes[-1]
                    )
                    earliest_seq = result["earliest"]["crossing_times_ms"]
                    latest_seq = result["latest"]["crossing_times_ms"]
                    self.assertIn(earliest_seq, valid)
                    self.assertIn(latest_seq, valid)
                    self.assertEqual(earliest_seq[-1], finishes[0])
                    self.assertEqual(latest_seq[-1], finishes[-1])

    def test_maximum_shape_is_fast(self):
        readings = list(range(0, 3000))
        started = time.perf_counter()
        result = reconcile(
            start_time_ms=0,
            total_laps=50,
            min_lap_ms=40,
            max_lap_ms=60,
            readings_ms=readings,
        )
        elapsed = time.perf_counter() - started
        self.assertIn(
            result["status"],
            {STATUS_UNIQUE, STATUS_MULTIPLE, STATUS_PENDING},
        )
        # A generous bound for a pure-Python O(N*M) DP in a shared CI container.
        self.assertLess(elapsed, 2.0)
        if result["status"] == STATUS_MULTIPLE:
            assert_valid_witness(self, result, result["earliest"])
            assert_valid_witness(self, result, result["latest"])


if __name__ == "__main__":
    unittest.main()
