"""Offline unit & integration tests for the merged Tradebook + QuantRebalance engine."""

import io
import json
import os
import re
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

import analyzer as analyzer_mod
import app as app_mod
import csv_parser
import rebalancer as rebalancer_mod
from tradebook import PortfolioAnalyzer, compute_xirr
from tradebook import portfolio_analyzer as pa_mod
from tradebook import routes as tb_routes


class TestUnifiedQuantRebalance(unittest.TestCase):
    def test_xirr_one_year_20pct(self):
        cfs = [
            (pd.Timestamp("2025-01-01"), -10000.0),
            (pd.Timestamp("2026-01-01"), 12000.0),
        ]
        xirr = compute_xirr(cfs)
        self.assertIsNotNone(xirr)
        self.assertAlmostEqual(xirr, 20.0, delta=0.1)

    def test_pnl_master_dedup_latest_snapshot_and_cost_basis(self):
        with tempfile.TemporaryDirectory() as tmp:
            book_path = os.path.join(tmp, "Book1.xlsx")
            pnl_path = os.path.join(tmp, "PNL_Master.xlsx")
            pd.DataFrame({
                "Symbol": ["ABC", "ABC", "SPINOFF"],
                "ISIN": ["INE1", "INE1", "INE2"],
                "Trade Date": ["2024-05-01", "2025-05-01", "2025-06-01"],
                "Trade Type": ["buy", "sell", "sell"],
                "Quantity": [10, 4, 5],
                "Price": [100.0, 150.0, 200.0],
                "Order Execution Time": ["2024-05-01 10:00:00", "2025-05-01 10:00:00", "2025-06-01 10:00:00"],
            }).to_excel(book_path, index=False)

            pd.DataFrame({
                "Symbol": ["ABC", "ABC", "ABC", "ETFONE-E"],
                "ISIN": ["INE1", "INE1", "INE1", "INF1"],
                "Quantity": [0, 4, 4, 0],
                "Buy Value": [0.0, 400.0, 400.0, 0.0],
                "Sell Value": [0.0, 600.0, 600.0, 0.0],
                "Realized P&L": [0.0, 200.0, 200.0, 0.0],
                "Previous Closing Price": [120.0, 250.0, 250.0, 60.0],
                "Open Quantity": [10, 6, 6, 2],
                "Open Value": [1000.0, 600.0, 600.0, 100.0],
                "Unrealized P&L": [200.0, 900.0, 900.0, 20.0],
            }).to_excel(pnl_path, index=False)

            with patch.object(pa_mod, "fetch_current_prices", return_value={}), \
                 patch.object(pa_mod, "fetch_benchmark_data", return_value=pd.Series(dtype=float)):
                a = PortfolioAnalyzer(book_path, pnl_master_path=pnl_path, use_historical_prices=False, use_cache=False)
                metrics = a.get_all_metrics()
                h = a.get_holdings_summary().set_index("Symbol")
                syms = a.get_symbol_summary()

            self.assertEqual(a.duplicate_master_rows, 1)
            self.assertEqual(h.loc["ABC", "Quantity"], 6)
            self.assertAlmostEqual(h.loc["ABC", "Avg Price"], 100.0)
            self.assertAlmostEqual(h.loc["ABC", "CMP"], 250.0)
            self.assertEqual(h.loc["ETFONE", "Quantity"], 2)
            self.assertAlmostEqual(metrics.realized_pnl, 200.0)
            self.assertEqual(metrics.closed_trades_count, 1)
            self.assertEqual(metrics.unmatched_sells_count, 1)
            self.assertIn("SPINOFF", syms["Symbol"].values)
            self.assertEqual(metrics.validation_status, "UNAVAILABLE")

    def test_twr_immune_to_deposits(self):
        with tempfile.TemporaryDirectory() as tmp:
            book_path = os.path.join(tmp, "Book1.xlsx")
            pd.DataFrame({
                "Symbol": ["FLAT", "FLAT"],
                "Trade Type": ["buy", "buy"],
                "Quantity": [100, 900],
                "Price": [100.0, 100.0],
                "Order Execution Time": ["2025-01-01 10:00:00", "2025-01-05 10:00:00"],
            }).to_excel(book_path, index=False)

            with patch.object(pa_mod, "fetch_benchmark_data", return_value=pd.Series(dtype=float)):
                a = PortfolioAnalyzer(book_path, use_historical_prices=False, use_cache=False)
                dpv = a.calculate_daily_portfolio_value()

            self.assertAlmostEqual(dpv["TWR Return %"].iloc[-1], 0.0, places=4)
            self.assertAlmostEqual(dpv["Portfolio Value"].iloc[-1], 100000.0, places=2)

    def test_tradebook_blueprint_routes_and_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            tb_dir = os.path.join(tmp, "tradebook")
            mp_file = os.path.join(tmp, "manual_prices.json")
            os.makedirs(tb_dir)
            with patch.object(tb_routes, "TRADEBOOK_DIR", tb_dir), \
                 patch.object(tb_routes, "MANUAL_PRICES_FILE", mp_file), \
                 patch.object(pa_mod, "fetch_current_prices", return_value={"SYNTH": 130.0}), \
                 patch.object(pa_mod, "fetch_historical_prices", return_value=pd.DataFrame()), \
                 patch.object(pa_mod, "fetch_benchmark_data", return_value=pd.Series(dtype=float)):
                tb_routes.invalidate_tradebook_analyzer()
                client = app_mod.app.test_client()

                # Unconfigured state returns clean 404 on metrics & configured=False on status
                st = client.get("/api/tradebook/status")
                self.assertEqual(st.status_code, 200)
                self.assertFalse(st.get_json()["configured"])
                self.assertEqual(client.get("/api/tradebook/metrics").status_code, 404)

                # Upload synthetic tradebook
                buf = io.BytesIO()
                pd.DataFrame({
                    "Symbol": ["SYNTH", "SYNTH", "DEMERG"],
                    "Trade Type": ["buy", "sell", "sell"],
                    "Quantity": [10, 4, 2],
                    "Price": [100.0, 125.0, 50.0],
                    "Order Execution Time": ["2025-01-01 10:00:00", "2025-02-01 10:00:00", "2025-03-01 10:00:00"],
                }).to_excel(buf, index=False)
                buf.seek(0)
                up = client.post(
                    "/api/tradebook/upload",
                    data={"kind": "tradebook", "file": (buf, "Book1.xlsx")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(up.status_code, 200, up.get_json())
                self.assertTrue(up.get_json()["configured"])

                # Endpoints & CSV exports
                for ep in ("metrics", "holdings", "rolling-returns", "portfolio-value",
                           "trades-by-symbol", "closed-trades", "validation", "data-gaps", "failed-symbols"):
                    r = client.get(f"/api/tradebook/{ep}")
                    self.assertEqual(r.status_code, 200, ep)
                    self.assertTrue(r.get_json()["success"], ep)
                for exp in ("holdings.csv", "closed-trades.csv", "symbols.csv"):
                    r = client.get(f"/api/tradebook/export/{exp}")
                    self.assertEqual(r.status_code, 200, exp)
                    self.assertIn("text/csv", r.content_type)

                # Manual price override saves & rejects invalid
                self.assertEqual(client.post("/api/tradebook/manual-prices", json={"symbol": "", "price": -1}).status_code, 400)
                self.assertEqual(client.post("/api/tradebook/manual-prices", json={"symbol": "SYNTH", "price": 150.0}).status_code, 200)
                self.assertEqual(client.get("/api/tradebook/holdings").get_json()["data"][0]["CMP"], 150.0)
                self.assertEqual(client.delete("/api/tradebook/manual-prices/SYNTH").status_code, 200)
                tb_routes.invalidate_tradebook_analyzer()

    def test_security_path_traversal_blocked(self):
        client = app_mod.app.test_client()
        self.assertEqual(client.post("/api/files/select", json={"filename": "../../etc/passwd"}).status_code, 400)
        self.assertEqual(client.post("/api/files/select", json={"filename": "..\\user_holdings.csv"}).status_code, 400)
        self.assertIsNone(app_mod.safe_resolve_inside(app_mod.UPLOADS_DIR, "../secret.csv"))
        self.assertIsNone(app_mod.safe_resolve_inside(app_mod.UPLOADS_DIR, "evil.exe"))

    def test_csv_parser_fixes_and_sample_fixture(self):
        gold_mf = csv_parser.classify_instrument("HDFC Gold Savings Direct Fund")
        self.assertTrue(gold_mf["is_mf"])
        self.assertFalse(gold_mf["is_etf"])
        self.assertEqual(gold_mf["asset_class"], "Mutual Funds")

        # Exact P&L column must win over P&L %
        idx = csv_parser.find_column_index(["Instrument", "P&L %", "P&L"], ["p&l"])
        self.assertEqual(idx, 2)

        sample_path = os.path.join(app_mod.DATA_DIR, "sample_holdings.csv")
        with open(sample_path, "r", encoding="utf-8") as f:
            parsed = csv_parser.parse_holdings_csv(f.read())
        self.assertEqual(len(parsed), 22)

    def test_rebalancer_guards_and_non_mutation(self):
        reb = rebalancer_mod.PortfolioRebalancer()
        holdings = [
            {"instrument": "EQ1", "asset_class": "Direct Equities", "quantity": 10, "invested": 1000.0,
             "current_value": 1000.0, "live_price": 0.0, "ltp": 0.0, "is_equity": True, "is_etf": False, "is_mf": False},
            {"instrument": "Sample Equity Fund", "asset_class": "Mutual Funds", "quantity": 100, "invested": 1000.0,
             "current_value": 1000.0, "live_price": 10.0, "ltp": 10.0, "is_equity": False, "is_etf": False, "is_mf": True},
        ]
        custom = {"Direct Equities": 20.0, "Mutual Funds": 80.0}
        plan = reb.generate_rebalance_plan(holdings, custom_targets=custom, fresh_capital=10000.0)
        # Zero-price equity must stay HOLD (never sized at fake ₹1.0)
        eq_order = next(o for o in plan["orders"] if o["instrument"] == "EQ1")
        self.assertEqual(eq_order["action"], "HOLD")
        # Mutual funds must NOT appear in Zerodha NSE equity basket orders
        for bo in plan["basket_orders"]:
            self.assertNotIn("Sample", bo["tradingsymbol"])
        # Caller custom_targets dict must not be mutated
        self.assertEqual(set(custom.keys()), {"Direct Equities", "Mutual Funds"})

    def test_analyzer_non_mutation_and_no_hardcoded_html_values(self):
        ma = analyzer_mod.MarketAnalyzer()
        raw = [{"instrument": "SYNTH", "ticker": "SYNTH.NS", "quantity": 5, "invested": 500.0,
                "current_value": 500.0, "ltp": 100.0, "is_equity": True, "is_etf": False, "is_mf": False}]
        with patch.object(ma, "fetch_technical_data", return_value={"current_price": 120.0, "day_chg_pct": 1.5, "rsi14": 45.0, "support": 100.0, "resistance": 130.0}), \
             patch.object(ma, "fetch_fundamental_data", return_value=None):
            out = ma.analyze_portfolio(raw)
        self.assertEqual(raw[0]["ltp"], 100.0)
        self.assertNotIn("live_price", raw[0])
        self.assertEqual(out[0]["live_price"], 120.0)
        self.assertEqual(out[0]["day_chg"], 1.5)

        html_path = os.path.join(app_mod.BASE_DIR, "static", "index.html")
        with open(html_path, "r", encoding="utf-8") as f:
            html = f.read()
        self.assertIsNone(re.search(r"₹[1-9][0-9,]{4,}|₹[1-9][0-9]*\.[0-9]+\s*(Cr|L|Lakhs)|₹[1-9][0-9]*\s*Cr", html))
        self.assertNotIn("user_holdings.csv", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
