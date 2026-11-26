from __future__ import annotations

import unittest

try:
    from fastapi.testclient import TestClient

    from app.main import app

    _CLIENT = TestClient(app)
except Exception:  # pragma: no cover - allows core tests without API deps
    TestClient = None  # type: ignore[assignment]
    _CLIENT = None


@unittest.skipIf(_CLIENT is None, "FastAPI test dependencies are not installed")
class ApiTests(unittest.TestCase):
    def test_health_and_root(self):
        response = _CLIENT.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

        root = _CLIENT.get("/")
        self.assertEqual(root.status_code, 200)
        self.assertIn("/verify", root.json()["endpoints"])

    def test_unique_finish_endpoint(self):
        response = _CLIENT.post(
            "/verify",
            json={
                "start_time_ms": 0,
                "total_laps": 2,
                "min_lap_ms": 10,
                "max_lap_ms": 20,
                "readings_ms": [10, 15, 25],
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "finish_time_unique")
        self.assertEqual(body["net_time_ms"], 25)

    def test_multiple_finish_on_all_aliases(self):
        payload = {
            "start_time": 100,
            "laps": 1,
            "min_lap_duration_ms": 10,
            "max_lap_duration_ms": 20,
            "readings": [110, 120],
        }
        for path in [
            "/",
            "/verify",
            "/reconcile",
            "/api/reconcile",
            "/api/v1/reconcile",
        ]:
            with self.subTest(path=path):
                response = _CLIENT.post(path, json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                self.assertEqual(body["status"], "multiple_finish_times")
                self.assertEqual(body["earliest"]["finish_time_ms"], 110)
                self.assertEqual(body["latest"]["finish_time_ms"], 120)
                self.assertEqual(body["earliest_sequences"], [[110]])
                self.assertEqual(body["latest_sequences"], [[120]])

    def test_pending_review_response(self):
        response = _CLIENT.post(
            "/verify",
            json={
                "start_time_ms": 0,
                "total_laps": 1,
                "lap_duration_interval_ms": [10, 20],
                "readings_ms": [999],
            },
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "pending_review")
        self.assertEqual(body["status_zh"], "待核")

    def test_chinese_keys_and_manual_mapping(self):
        response = _CLIENT.post(
            "/verify",
            json={
                "起跑时刻": 0,
                "总圈数": 3,
                "单圈耗时闭区间": [10, 20],
                "读数时刻": [10, 30],
                "裁判实测": {"2": 20},
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "finish_time_unique", body)
        self.assertEqual(body["crossing_times_ms"], [10, 20, 30])

    def test_singular_judge_fields(self):
        response = _CLIENT.post(
            "/verify",
            json={
                "start_time_ms": 0,
                "total_laps": 2,
                "lap_duration_interval_ms": [10, 20],
                "readings_ms": [20],
                "judge_lap": 1,
                "judge_time_ms": 10,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["crossing_times_ms"], [10, 20])

    def test_validation_error_for_too_many_readings(self):
        response = _CLIENT.post(
            "/verify",
            json={
                "start_time_ms": 0,
                "total_laps": 1,
                "min_lap_ms": 1,
                "max_lap_ms": 2,
                "readings_ms": list(range(3001)),
            },
        )
        self.assertEqual(response.status_code, 422)

    def test_validation_error_for_bad_interval(self):
        response = _CLIENT.post(
            "/verify",
            json={
                "start_time_ms": 0,
                "total_laps": 1,
                "min_lap_ms": 21,
                "max_lap_ms": 20,
                "readings_ms": [30],
            },
        )
        self.assertEqual(response.status_code, 422, response.text)


if __name__ == "__main__":
    unittest.main()
