"""
test_recommendations_backtest.py — Isolated offline unit/API tests for Recommender,
Backtester, and Leaderboard APIs. Uses a temporary SQLite DB (never touches data/recommendations.db).
"""

import json
import os
import tempfile
import unittest
from datetime import date, timedelta
from unittest.mock import patch

import pandas as pd

from app import app
import recommender
import backtester


class TestRecommendationsAndBacktest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._tmp.name, "test_recs.db")
        self._env_patch = patch.dict(os.environ, {"RECOMMENDER_DB_PATH": self._db_path})
        self._env_patch.start()
        recommender.init_db()
        self.client = app.test_client()

    def tearDown(self):
        self._env_patch.stop()
        self._tmp.cleanup()

    def _seed_sample_recs(self):
        today = date.today().strftime("%Y-%m-%d")
        sample_recs = [
            {
                "snapshot_date": today,
                "strategy_key": "core_satellite",
                "symbol": "TESTSYM1",
                "instrument_name": "Test Instrument 1",
                "asset_class": "Direct Equities",
                "action": "BUY",
                "recommendation_category": "Oversold Deep Value",
                "price": 1000.0,
                "target_1": 1080.0,
                "target_2": 1180.0,
                "stop_loss": 940.0,
                "risk_reward": 1.33,
                "composite_score": 85.0,
                "reason": "Synthetic oversold buy",
            },
            {
                "snapshot_date": today,
                "strategy_key": "balanced_growth",
                "symbol": "TESTSYM2",
                "instrument_name": "Test Instrument 2",
                "asset_class": "Index & Sectoral ETFs",
                "action": "ACCUMULATE",
                "recommendation_category": "Growth Compounder",
                "price": 250.0,
                "target_1": 275.0,
                "target_2": 300.0,
                "stop_loss": 235.0,
                "risk_reward": 1.67,
                "composite_score": 78.0,
                "reason": "Synthetic compounder accumulation",
            },
        ]
        return recommender.save_recommendation_snapshot(sample_recs)

    def test_recommender_snapshot_and_retrieval(self):
        saved = self._seed_sample_recs()
        self.assertEqual(saved, 2)

        active = recommender.get_active_recommendations()
        self.assertEqual(len(active), 2)
        symbols = {r["symbol"] for r in active}
        self.assertEqual(symbols, {"TESTSYM1", "TESTSYM2"})

        history = recommender.get_recommendations_history(days=7, symbol="TESTSYM1")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["target_1"], 1080.0)
        self.assertIn("current_price", history[0])

    def test_empty_leaderboard_reports_zero_winrate(self):
        lb = backtester.compute_strategy_leaderboard()
        self.assertEqual(lb["strategies"], [])
        self.assertEqual(lb["summary"]["overall_win_rate"], 0.0)

    def test_leaderboard_computation_and_weights(self):
        self._seed_sample_recs()
        lb = backtester.compute_strategy_leaderboard()
        self.assertIn("strategies", lb)
        self.assertIn("thematic_models", lb)
        self.assertGreaterEqual(len(lb["strategies"]), 2)
        weights = [s["dynamic_weight"] for s in lb["strategies"]]
        self.assertAlmostEqual(sum(weights), 100.0, delta=1.5)
        self.assertEqual(lb["summary"]["overall_win_rate"], 0.0)

    def test_api_endpoints(self):
        self._seed_sample_recs()
        res_lb = self.client.get("/api/strategies/leaderboard")
        self.assertEqual(res_lb.status_code, 200)
        self.assertTrue(res_lb.get_json()["success"])

        res_curr = self.client.get("/api/recommendations/current")
        self.assertEqual(res_curr.status_code, 200)
        self.assertEqual(res_curr.get_json()["count"], 2)

        res_hist = self.client.get("/api/recommendations/history?days=30")
        self.assertEqual(res_hist.status_code, 200)
        self.assertIsInstance(res_hist.get_json()["history"], list)


if __name__ == "__main__":
    unittest.main(verbosity=2)
