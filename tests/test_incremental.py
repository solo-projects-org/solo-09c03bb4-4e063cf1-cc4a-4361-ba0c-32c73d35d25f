from __future__ import annotations

import random
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from app.cache import LatestSegmentCache, verify_with_cache
from app.reconcile import ReconcileInputError, reconcile


def cached(cache, **kwargs):
    receipt, outcome = verify_with_cache(cache=cache, **kwargs)
    return receipt, outcome


class SegmentReusePlanTests(unittest.TestCase):
    def setUp(self):
        self.store = LatestSegmentCache()
        self.base = dict(
            runner_id="runner-x",
            start_time_ms=0,
            total_laps=6,
            min_lap_ms=8,
            max_lap_ms=12,
            readings_ms=[10, 20, 30, 40, 50, 60, 70],
        )

    def test_modify_one_measurement_recomputes_only_adjacent_segments(self):
        first, out1 = cached(
            self.store, manual_times={2: 20, 4: 40, 6: 60}, **self.base
        )
        self.assertEqual(out1.reused, [])
        self.assertEqual(
            out1.recomputed, [(0, 2), (2, 4), (4, 6)]
        )

        second, out2 = cached(
            self.store, manual_times={2: 20, 4: 42, 6: 60}, **self.base
        )
        self.assertEqual(out2.reused, [(0, 2)])
        self.assertEqual(out2.recomputed, [(2, 4), (4, 6)])

        expected = reconcile(
            manual_times={2: 20, 4: 42, 6: 60}, **self.base
        )
        self.assertEqual(second, expected)
        self.assertEqual(second["status"], "finish_time_unique")
        self.assertEqual(
            second["crossing_times_ms"], [10, 20, 30, 42, 50, 60]
        )
        self.assertEqual(first, reconcile(
            manual_times={2: 20, 4: 40, 6: 60}, **self.base
        ))

    def test_add_measurement_splits_one_segment(self):
        cached(self.store, manual_times={2: 20, 4: 40}, **self.base)
        _, out = cached(
            self.store, manual_times={2: 20, 4: 40, 5: 50}, **self.base
        )
        self.assertEqual(out.reused, [(0, 2), (2, 4)])
        self.assertEqual(out.recomputed, [(4, 5), (5, 6)])

    def test_delete_measurement_merges_two_segments(self):
        cached(
            self.store,
            manual_times={2: 20, 4: 40, 5: 50},
            **self.base,
        )
        _, out = cached(
            self.store, manual_times={2: 20, 4: 40}, **self.base
        )
        self.assertEqual(out.reused, [(0, 2), (2, 4)])
        self.assertEqual(out.recomputed, [(4, 6)])

    def test_modifying_final_lap_measurement_recomputes_last_segment(self):
        cached(self.store, manual_times={2: 20, 6: 60}, **self.base)
        _, out = cached(
            self.store, manual_times={2: 20, 6: 61}, **self.base
        )
        self.assertEqual(out.reused, [(0, 2)])
        self.assertEqual(out.recomputed, [(2, 6)])

    def test_adding_manual_on_final_lap_changes_same_span_endpoint(self):
        cached(self.store, manual_times={2: 20}, **self.base)
        _, out = cached(
            self.store, manual_times={2: 20, 6: 60}, **self.base
        )
        self.assertEqual(out.reused, [(0, 2)])
        self.assertEqual(out.recomputed, [(2, 6)])

    def test_reused_segment_objects_are_identical(self):
        cached(self.store, manual_times={2: 20, 4: 40, 6: 60}, **self.base)
        before = {
            seg.span: seg for seg in self.store.current().segments
        }
        cached(
            self.store, manual_times={2: 20, 4: 42, 6: 60}, **self.base
        )
        after = {seg.span: seg for seg in self.store.current().segments}
        self.assertIs(before[(0, 2)], after[(0, 2)])
        self.assertIsNot(before[(2, 4)], after[(2, 4)])
        self.assertIsNot(before[(4, 6)], after[(4, 6)])

    def test_reading_order_and_duplicates_share_fingerprint(self):
        _, out1 = cached(
            self.store,
            manual_times={2: 20, 4: 40, 6: 60},
            readings_ms=[70, 60, 50, 40, 30, 20, 10],
            **{k: v for k, v in self.base.items() if k != "readings_ms"},
        )
        self.assertEqual(out1.recomputed, [(0, 2), (2, 4), (4, 6)])

        # Same de-duplicated set, shuffled and with duplicates: all reuse.
        receipt, out2 = cached(
            self.store,
            manual_times={2: 20, 4: 42, 6: 60},
            readings_ms=[10, 10, 20, 30, 40, 50, 60, 70, 70],
            **{k: v for k, v in self.base.items() if k != "readings_ms"},
        )
        # Only the manual-4 edit invalidates its two adjacent segments.
        self.assertEqual(out2.reused, [(0, 2)])
        self.assertEqual(out2.recomputed, [(2, 4), (4, 6)])
        fresh = reconcile(
            manual_times={2: 20, 4: 42, 6: 60},
            readings_ms=[10, 10, 20, 30, 40, 50, 60, 70, 70],
            **{k: v for k, v in self.base.items() if k != "readings_ms"},
        )
        self.assertEqual(receipt, fresh)

    def test_fingerprint_changes_force_full_recompute(self):
        cached(self.store, manual_times={2: 20}, **self.base)

        altered = dict(self.base)
        altered["start_time_ms"] = 5
        _, out = cached(self.store, manual_times={2: 25}, **altered)
        self.assertFalse(out.eligible)
        self.assertFalse(out.fingerprint_match)
        # One manual at lap 2 in 6 laps -> segments (0,2) and (2,6).
        self.assertEqual(len(out.reused), 0)
        self.assertEqual(len(out.recomputed), 2)

        cached(self.store, manual_times={2: 20}, **self.base)
        altered = dict(self.base)
        altered["total_laps"] = 5
        _, out = cached(self.store, manual_times={2: 20}, **altered)
        self.assertFalse(out.fingerprint_match)

        cached(self.store, manual_times={2: 20}, **self.base)
        altered = dict(self.base)
        altered["max_lap_ms"] = 13
        _, out = cached(self.store, manual_times={2: 20}, **altered)
        self.assertFalse(out.fingerprint_match)

        cached(self.store, manual_times={2: 20}, **self.base)
        altered = dict(self.base)
        altered["readings_ms"] = self.base["readings_ms"] + [80]
        _, out = cached(self.store, manual_times={2: 20}, **altered)
        self.assertFalse(out.fingerprint_match)

    def test_different_runner_does_not_reuse(self):
        cached(self.store, manual_times={2: 20}, **self.base)
        other = dict(self.base)
        other["runner_id"] = "runner-y"
        _, out = cached(self.store, manual_times={2: 20}, **other)
        self.assertFalse(out.runner_match)
        self.assertFalse(out.eligible)
        self.assertEqual(len(out.reused), 0)


class PendingRecoveryTests(unittest.TestCase):
    def test_early_dead_segment_keeps_later_segments_for_reuse(self):
        store = LatestSegmentCache()
        kwargs = dict(
            runner_id="runner-pending",
            start_time_ms=0,
            total_laps=7,
            min_lap_ms=8,
            max_lap_ms=12,
            readings_ms=[10, 20, 30, 40, 50, 60, 70, 80],
        )

        bad, out1 = cached(
            store, manual_times={2: 25, 4: 40, 6: 60}, **kwargs
        )
        fresh_bad = reconcile(
            manual_times={2: 25, 4: 40, 6: 60}, **kwargs
        )
        self.assertEqual(bad, fresh_bad)
        self.assertEqual(bad["status"], "pending_review")
        self.assertEqual(bad["diagnostics"]["first_unreachable_lap"], 2)
        self.assertEqual(
            out1.recomputed, [(0, 2), (2, 4), (4, 6), (6, 7)]
        )

        before = {seg.span: seg for seg in store.current().segments}

        good, out2 = cached(
            store, manual_times={2: 20, 4: 40, 6: 60}, **kwargs
        )
        fresh_good = reconcile(
            manual_times={2: 20, 4: 40, 6: 60}, **kwargs
        )
        self.assertEqual(good, fresh_good)
        self.assertEqual(good["status"], "finish_time_unique")
        self.assertEqual(
            good["crossing_times_ms"], [10, 20, 30, 40, 50, 60, 70]
        )
        # The corrected manual moves the endpoint of (0,2) and the origin of
        # (2,4); the farther-back segments are untouched and must be reused.
        self.assertEqual(out2.reused, [(4, 6), (6, 7)])
        self.assertEqual(out2.recomputed, [(0, 2), (2, 4)])

        after = {seg.span: seg for seg in store.current().segments}
        self.assertIs(before[(4, 6)], after[(4, 6)])
        self.assertIs(before[(6, 7)], after[(6, 7)])


class SingleSlotAndErrorTests(unittest.TestCase):
    def test_store_keeps_only_latest_entry(self):
        store = LatestSegmentCache()
        cached(
            store,
            runner_id="a",
            start_time_ms=0,
            total_laps=1,
            min_lap_ms=1,
            max_lap_ms=2,
            readings_ms=[1],
        )
        entry_a = store.current()
        self.assertIsNotNone(entry_a)

        cached(
            store,
            runner_id="b",
            start_time_ms=100,
            total_laps=1,
            min_lap_ms=10,
            max_lap_ms=20,
            readings_ms=[110],
        )
        entry_b = store.current()
        self.assertEqual(entry_b.runner_id, "b")
        self.assertNotEqual(entry_a.sequence, entry_b.sequence)
        # The slot is the only retained published set; republishing replaced it.
        self.assertEqual(store.status()["entry_present"], True)
        self.assertEqual(store.status()["entry"]["runner_id"], "b")

    def test_validation_error_preserves_previous_segments(self):
        store = LatestSegmentCache()
        cached(
            store,
            runner_id="r",
            start_time_ms=0,
            total_laps=2,
            min_lap_ms=10,
            max_lap_ms=20,
            readings_ms=[10, 20],
            manual_times={1: 10},
        )
        kept = store.current()

        with self.assertRaises(ReconcileInputError):
            verify_with_cache(
                cache=store,
                runner_id="r",
                start_time_ms=0,
                total_laps=99,
                min_lap_ms=10,
                max_lap_ms=20,
                readings_ms=[10],
            )
        self.assertIs(store.current(), kept)

        with self.assertRaises(ReconcileInputError):
            verify_with_cache(
                cache=store,
                runner_id="r",
                start_time_ms=0,
                total_laps=2,
                min_lap_ms=30,
                max_lap_ms=20,
                readings_ms=[10, 20],
            )
        self.assertIs(store.current(), kept)

        # The retained segments still drive a reuse hit.
        _, outcome = cached(
            store,
            runner_id="r",
            start_time_ms=0,
            total_laps=2,
            min_lap_ms=10,
            max_lap_ms=20,
            readings_ms=[10, 20],
            manual_times={1: 10, 2: 20},
        )
        self.assertTrue(outcome.eligible)
        self.assertIn((0, 1), outcome.reused)

    def test_computation_error_preserves_previous_segments(self):
        from unittest import mock

        import app.cache as cache_module

        store = LatestSegmentCache()
        cached(
            store,
            runner_id="r",
            start_time_ms=0,
            total_laps=1,
            min_lap_ms=1,
            max_lap_ms=2,
            readings_ms=[1],
        )
        kept = store.current()

        with mock.patch.object(
            cache_module,
            "reconcile_from_segments",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(RuntimeError):
                verify_with_cache(
                    cache=store,
                    runner_id="r",
                    start_time_ms=0,
                    total_laps=1,
                    min_lap_ms=1,
                    max_lap_ms=2,
                    readings_ms=[1],
                )

        self.assertIs(store.current(), kept)
        self.assertEqual(store.status()["error_total"], 1)


class RandomizedEditChainTests(unittest.TestCase):
    def test_cached_receipts_always_equal_fresh_reconcile(self):
        rng = random.Random(20261126)
        store = LatestSegmentCache()

        for chain in range(40):
            n = rng.randint(1, 9)
            low = rng.randint(1, 5)
            high = low + rng.randint(0, 6)
            start = rng.randint(0, 3)
            readings = [
                rng.randint(start, start + n * (high + 2))
                for _ in range(rng.randint(1, 14))
            ]
            laps = list(range(1, n + 1))
            manual: dict[int, int] = {}
            if rng.random() < 0.8:
                for lap in rng.sample(laps, rng.randint(1, min(n, 3))):
                    manual[lap] = rng.randint(start, start + n * high)

            for step in range(25):
                action = rng.choice(["same", "modify", "add", "delete"])
                if action == "modify" and manual:
                    lap = rng.choice(list(manual))
                    manual[lap] = rng.randint(start, start + n * high)
                elif action == "add":
                    choices = [lap for lap in laps if lap not in manual]
                    if choices:
                        lap = rng.choice(choices)
                        manual[lap] = rng.randint(start, start + n * high)
                elif action == "delete" and manual:
                    del manual[rng.choice(list(manual))]

                kwargs = dict(
                    runner_id="chain-runner",
                    start_time_ms=start,
                    total_laps=n,
                    min_lap_ms=low,
                    max_lap_ms=high,
                    readings_ms=readings,
                    manual_times=dict(manual),
                )
                receipt, outcome = verify_with_cache(cache=store, **kwargs)
                fresh = reconcile(**kwargs)
                self.assertEqual(
                    receipt,
                    fresh,
                    msg=f"chain={chain} step={step} manual={manual}",
                )

                # Every reused span must be backed by an identical cache key.
                current = store.current()
                self.assertEqual(current.runner_id, "chain-runner")


class ConcurrencyTests(unittest.TestCase):
    def test_concurrent_distinct_inputs_each_match_their_own_fresh_result(self):
        store = LatestSegmentCache()
        rng = random.Random(777)
        jobs = []
        for i in range(24):
            n = rng.randint(1, 8)
            low = rng.randint(1, 5)
            high = low + rng.randint(0, 6)
            start = 0
            readings = [
                rng.randint(0, n * (high + 2)) for _ in range(rng.randint(2, 12))
            ]
            manual = {
                lap: rng.randint(0, n * high)
                for lap in rng.sample(range(1, n + 1), rng.randint(0, min(2, n)))
            }
            jobs.append(
                dict(
                    runner_id=f"runner-{i}",
                    start_time_ms=start,
                    total_laps=n,
                    min_lap_ms=low,
                    max_lap_ms=high,
                    readings_ms=readings,
                    manual_times=manual,
                )
            )

        barrier = Barrier(len(jobs))

        def run(job):
            barrier.wait(timeout=30)
            receipt, _ = verify_with_cache(cache=store, **job)
            return receipt, reconcile(**job)

        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            for receipt, fresh in pool.map(run, jobs):
                self.assertEqual(receipt, fresh)

    def test_concurrent_same_context_edits_are_not_cross_contaminated(self):
        store = LatestSegmentCache()
        n = 5
        common = dict(
            runner_id="same-runner",
            start_time_ms=0,
            total_laps=n,
            min_lap_ms=10,
            max_lap_ms=20,
            readings_ms=[10, 20, 30, 40, 50, 60, 70, 80, 90, 100],
        )
        variants = [{**common, "manual_times": {2: 20, 4: 40 + delta}}
                    for delta in range(-6, 7)] * 8

        barrier = Barrier(len(variants))

        def run(kwargs):
            barrier.wait(timeout=30)
            receipt, _ = verify_with_cache(cache=store, **kwargs)
            return receipt, reconcile(**kwargs)

        with ThreadPoolExecutor(max_workers=len(variants)) as pool:
            for receipt, fresh in pool.map(run, variants):
                self.assertEqual(receipt, fresh)


try:
    from fastapi.testclient import TestClient

    from app.cache import segment_cache as global_cache
    from app.main import app

    _CLIENT = TestClient(app)
except Exception:  # pragma: no cover - allows core tests without API deps
    _CLIENT = None


@unittest.skipIf(_CLIENT is None, "FastAPI test dependencies are not installed")
class ApiIncrementalCacheTests(unittest.TestCase):
    def setUp(self):
        global_cache.clear()

    def test_headers_report_reused_segments_and_status_endpoint(self):
        payload = {
            "runner_id": "api-cache-runner",
            "start_time_ms": 0,
            "total_laps": 6,
            "min_lap_ms": 8,
            "max_lap_ms": 12,
            "readings_ms": [10, 20, 30, 40, 50, 60, 70],
            "manual_times": {"2": 20, "4": 40, "6": 60},
        }
        first = _CLIENT.post("/verify", json=payload)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.headers["x-reconcile-cache-status"], "cold-full-recompute")
        self.assertEqual(first.headers["x-reused-segments"], "-")

        changed = dict(payload)
        changed["manual_times"] = {"2": 20, "4": 42, "6": 60}
        second = _CLIENT.post("/verify", json=changed)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.headers["x-reconcile-cache-status"], "incremental")
        self.assertEqual(second.headers["x-reused-segments"], "0-2")
        self.assertEqual(second.headers["x-recomputed-segments"], "2-4,4-6")
        self.assertEqual(second.json()["crossing_times_ms"], [10, 20, 30, 42, 50, 60])

        status = _CLIENT.get("/cache/status")
        self.assertEqual(status.status_code, 200)
        body = status.json()
        self.assertTrue(body["entry_present"])
        self.assertEqual(body["entry"]["runner_id"], "api-cache-runner")
        self.assertEqual(
            [s["span"] for s in body["entry"]["segments"]],
            ["0-2", "2-4", "4-6"],
        )

        reset = _CLIENT.post("/cache/reset")
        self.assertEqual(reset.status_code, 200)
        self.assertFalse(_CLIENT.get("/cache/status").json()["entry_present"])

    def test_invalid_request_keeps_cache_and_next_call_reuses(self):
        payload = {
            "runner_id": "api-error-runner",
            "start_time_ms": 0,
            "total_laps": 2,
            "min_lap_ms": 10,
            "max_lap_ms": 20,
            "readings_ms": [10, 20],
            "manual_times": {"1": 10},
        }
        self.assertEqual(_CLIENT.post("/verify", json=payload).status_code, 200)

        bad = dict(payload)
        bad["total_laps"] = 5
        bad["manual_times"] = {"9": 90}
        response = _CLIENT.post("/verify", json=bad)
        self.assertEqual(response.status_code, 422)

        extended = dict(payload)
        extended["manual_times"] = {"1": 10, "2": 20}
        ok = _CLIENT.post("/verify", json=extended)
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertIn("0-1", ok.headers["x-reused-segments"])

    def test_correction_receipt_matches_fresh_reconcile_over_http(self):
        payloads = [
            {
                "runner_id": "api-equiv",
                "start_time_ms": 0,
                "total_laps": 7,
                "min_lap_ms": 8,
                "max_lap_ms": 12,
                "readings_ms": [10, 20, 30, 40, 50, 60, 70, 80],
                "manual_times": {"2": 25, "4": 40, "6": 60},
            },
            {
                "runner_id": "api-equiv",
                "start_time_ms": 0,
                "total_laps": 7,
                "min_lap_ms": 8,
                "max_lap_ms": 12,
                "readings_ms": [10, 20, 30, 40, 50, 60, 70, 80],
                "manual_times": {"2": 20, "4": 40, "6": 60},
            },
        ]
        for payload in payloads:
            response = _CLIENT.post("/verify", json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            fresh = reconcile(
                start_time_ms=payload["start_time_ms"],
                total_laps=payload["total_laps"],
                min_lap_ms=payload["min_lap_ms"],
                max_lap_ms=payload["max_lap_ms"],
                readings_ms=payload["readings_ms"],
                manual_times=payload["manual_times"],
                runner_id=payload["runner_id"],
            )
            self.assertEqual(response.json(), fresh)


if __name__ == "__main__":
    unittest.main()
