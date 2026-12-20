import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import market_providers


class _FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class TestMarketProviders(unittest.TestCase):
    def test_load_dotenv_does_not_overwrite_existing(self):
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False, encoding="utf-8") as tmp:
            tmp.write("# comment\nTEST_MP_KEY='from_file'\nTEST_MP_EXISTING=ignored\n")
            tmp_path = tmp.name
        try:
            with patch.dict(os.environ, {"TEST_MP_EXISTING": "preset"}, clear=False):
                os.environ.pop("TEST_MP_KEY", None)
                market_providers.load_dotenv_file(tmp_path)
                self.assertEqual(os.environ.get("TEST_MP_KEY"), "from_file")
                self.assertEqual(os.environ.get("TEST_MP_EXISTING"), "preset")
        finally:
            os.remove(tmp_path)
            os.environ.pop("TEST_MP_KEY", None)

    def test_provider_status_hides_secret_values(self):
        secret = "SUPER_SECRET_TOKEN_XYZ"
        with patch.dict(
            os.environ,
            {"MARKET_DATA_PROVIDER": "auto", "TWELVEDATA_API_KEY": secret, "EODHD_API_KEY": ""},
            clear=False,
        ):
            status = market_providers.get_provider_status()
            self.assertEqual(status["active_order"], ["twelvedata", "yahoo"])
            self.assertTrue(status["configured"]["twelvedata"])
            self.assertFalse(status["configured"]["eodhd"])
            self.assertNotIn(secret, repr(status))

    def test_twelvedata_chart_reverses_bars(self):
        session = MagicMock()
        session.get.return_value = _FakeResponse(
            200,
            {
                "values": [
                    {"datetime": "2026-12-19", "high": "110", "low": "104", "close": "108"},
                    {"datetime": "2026-12-18", "high": "105", "low": "99", "close": "100"},
                ]
            },
        )
        out = market_providers.fetch_chart_twelvedata(session, "TCS.NS", "dummy-key")
        self.assertIsNotNone(out)
        self.assertEqual(out["source"], "twelvedata")
        self.assertEqual(out["closes"], [100.0, 108.0])
        self.assertEqual(out["prev_close"], 100.0)
        self.assertEqual(out["current_price"], 108.0)

    def test_eodhd_chart_maps_ns_suffix(self):
        session = MagicMock()
        session.get.return_value = _FakeResponse(
            200,
            [
                {"date": "2026-12-18", "high": 205.0, "low": 198.0, "close": 200.0},
                {"date": "2026-12-19", "high": 212.0, "low": 201.0, "close": 210.0},
            ],
        )
        out = market_providers.fetch_chart_eodhd(session, "INFY.NS", "dummy-token")
        self.assertIsNotNone(out)
        self.assertEqual(out["source"], "eodhd")
        self.assertEqual(out["current_price"], 210.0)
        self.assertIn("INFY.NSE", session.get.call_args.args[0])

    def test_fallback_to_yahoo_when_primary_fails(self):
        session = MagicMock()
        with (
            patch.dict(
                os.environ,
                {"MARKET_DATA_PROVIDER": "auto", "TWELVEDATA_API_KEY": "k", "EODHD_API_KEY": ""},
                clear=False,
            ),
            patch.object(market_providers, "fetch_chart_twelvedata", return_value=None) as td_mock,
            patch.object(
                market_providers,
                "fetch_chart_yahoo",
                return_value={
                    "source": "yahoo",
                    "current_price": 50.0,
                    "prev_close": 49.0,
                    "w52_high": 60.0,
                    "w52_low": 40.0,
                    "closes": [49.0, 50.0],
                    "highs": [50.0, 51.0],
                    "lows": [48.0, 49.0],
                },
            ) as yf_mock,
        ):
            out = market_providers.fetch_chart_data(session, "TCS.NS", headers={})
            self.assertEqual(out["source"], "yahoo")
            td_mock.assert_called_once()
            yf_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
