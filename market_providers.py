"""Pluggable OHLC market-data providers for NSE/BSE tickers.

Reads optional API keys from environment variables (or a git-ignored `.env`
file loaded by `load_dotenv_file`). Falls back cleanly to Yahoo Finance when
no API key is configured or an upstream provider fails/rate-limits.
"""

from datetime import datetime, timedelta
import logging
import os
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger("market_providers")

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}


def load_dotenv_file(path: str) -> None:
    """Minimal stdlib .env loader (never overwrites already-set env vars)."""
    if not path or not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if (
                    len(value) >= 2
                    and value[0] == value[-1]
                    and value[0] in ("'", '"')
                ):
                    value = value[1:-1]
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError as exc:
        logger.warning(f"Could not read .env file: {exc}")


def get_provider_status() -> Dict[str, Any]:
    """Return active provider selection and boolean key status (never secret values)."""
    preferred = (os.environ.get("MARKET_DATA_PROVIDER") or "auto").strip().lower()
    has_eodhd = bool((os.environ.get("EODHD_API_KEY") or "").strip())
    has_twelvedata = bool((os.environ.get("TWELVEDATA_API_KEY") or "").strip())

    order = _resolve_provider_order(preferred, has_eodhd, has_twelvedata)
    return {
        "preferred": preferred,
        "active_order": order,
        "configured": {
            "eodhd": has_eodhd,
            "twelvedata": has_twelvedata,
            "yahoo": True,
            "mfapi": True,
        },
    }


def _resolve_provider_order(
    preferred: str, has_eodhd: bool, has_twelvedata: bool
) -> List[str]:
    if preferred == "yahoo":
        return ["yahoo"]
    if preferred == "eodhd":
        return (["eodhd", "yahoo"] if has_eodhd else ["yahoo"])
    if preferred == "twelvedata":
        return (["twelvedata", "yahoo"] if has_twelvedata else ["yahoo"])
    order: List[str] = []
    if has_eodhd:
        order.append("eodhd")
    if has_twelvedata:
        order.append("twelvedata")
    order.append("yahoo")
    return order


def fetch_chart_twelvedata(
    session: requests.Session, ticker: str, api_key: str, timeout: float = 8.0
) -> Optional[Dict[str, Any]]:
    exchange = "BSE" if ticker.upper().endswith(".BO") else "NSE"
    symbol = ticker.upper().removesuffix(".NS").removesuffix(".BO")
    url = "https://api.twelvedata.com/time_series"
    params = {
        "symbol": symbol,
        "exchange": exchange,
        "interval": "1day",
        "outputsize": 252,
        "apikey": api_key,
    }
    try:
        resp = session.get(url, params=params, headers=_DEFAULT_HEADERS, timeout=timeout)
        if resp.status_code != 200:
            return None
        payload = resp.json()
        values = payload.get("values")
        if not isinstance(values, list) or not values:
            return None
        bars = list(reversed(values))
        closes, highs, lows = [], [], []
        for bar in bars:
            c = bar.get("close")
            if c is None:
                continue
            cf = float(c)
            closes.append(cf)
            highs.append(float(bar["high"]) if bar.get("high") is not None else cf)
            lows.append(float(bar["low"]) if bar.get("low") is not None else cf)
        if not closes:
            return None
        return {
            "source": "twelvedata",
            "current_price": closes[-1],
            "prev_close": closes[-2] if len(closes) >= 2 else None,
            "w52_high": max(highs[-252:]),
            "w52_low": min(lows[-252:]),
            "closes": closes,
            "highs": highs,
            "lows": lows,
        }
    except Exception as exc:
        logger.warning(f"Twelve Data error for {ticker}: {exc}")
        return None


def fetch_chart_eodhd(
    session: requests.Session, ticker: str, api_key: str, timeout: float = 8.0
) -> Optional[Dict[str, Any]]:
    upper = ticker.upper()
    if upper.endswith(".BO"):
        symbol = upper[:-3] + ".BSE"
    elif upper.endswith(".NS"):
        symbol = upper[:-3] + ".NSE"
    else:
        symbol = upper + ".NSE"
    from_date = (datetime.now() - timedelta(days=370)).strftime("%Y-%m-%d")
    url = f"https://eodhd.com/api/eod/{requests.utils.quote(symbol, safe='')}"
    params = {"from": from_date, "fmt": "json", "api_token": api_key}
    try:
        resp = session.get(url, params=params, headers=_DEFAULT_HEADERS, timeout=timeout)
        if resp.status_code != 200:
            return None
        bars = resp.json()
        if not isinstance(bars, list) or not bars:
            return None
        closes, highs, lows = [], [], []
        for bar in bars:
            c = bar.get("close")
            if c is None:
                continue
            cf = float(c)
            closes.append(cf)
            highs.append(float(bar["high"]) if bar.get("high") is not None else cf)
            lows.append(float(bar["low"]) if bar.get("low") is not None else cf)
        if not closes:
            return None
        return {
            "source": "eodhd",
            "current_price": closes[-1],
            "prev_close": closes[-2] if len(closes) >= 2 else None,
            "w52_high": max(highs[-252:]),
            "w52_low": min(lows[-252:]),
            "closes": closes,
            "highs": highs,
            "lows": lows,
        }
    except Exception as exc:
        logger.warning(f"EODHD error for {ticker}: {exc}")
        return None


def fetch_chart_yahoo(
    session: requests.Session, ticker: str, headers: Dict[str, str], timeout: float = 8.0
) -> Optional[Dict[str, Any]]:
    encoded = requests.utils.quote(ticker, safe="")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?range=1y&interval=1d"
    try:
        r = session.get(url, headers=headers, timeout=timeout)
        if r.status_code != 200:
            return None
        res = r.json()
        results = res.get("chart", {}).get("result")
        if not results:
            return None
        data = results[0]
        meta = data.get("meta", {})
        quotes = data.get("indicators", {}).get("quote", [{}])[0]
        raw_closes = quotes.get("close", [])
        raw_highs = quotes.get("high", [])
        raw_lows = quotes.get("low", [])
        closes, highs, lows = [], [], []
        for h, l, c in zip(raw_highs, raw_lows, raw_closes):
            if c is None:
                continue
            cf = float(c)
            closes.append(cf)
            highs.append(float(h) if h is not None else cf)
            lows.append(float(l) if l is not None else cf)
        if not closes:
            return None
        current_price = float(meta.get("regularMarketPrice") or closes[-1])
        prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
        w52_high = float(meta.get("fiftyTwoWeekHigh") or max(highs[-252:]))
        w52_low = float(meta.get("fiftyTwoWeekLow") or min(lows[-252:]))
        return {
            "source": "yahoo",
            "current_price": current_price,
            "prev_close": float(prev_close) if prev_close else None,
            "w52_high": w52_high,
            "w52_low": w52_low,
            "closes": closes,
            "highs": highs,
            "lows": lows,
        }
    except Exception as exc:
        logger.warning(f"Yahoo chart error for {ticker}: {exc}")
        return None


def fetch_chart_data(
    session: requests.Session, ticker: str, headers: Dict[str, str], timeout: float = 8.0
) -> Optional[Dict[str, Any]]:
    """Try configured OHLC providers in priority order, falling back to Yahoo Finance."""
    eodhd_key = (os.environ.get("EODHD_API_KEY") or "").strip()
    twelvedata_key = (os.environ.get("TWELVEDATA_API_KEY") or "").strip()
    preferred = (os.environ.get("MARKET_DATA_PROVIDER") or "auto").strip().lower()
    order = _resolve_provider_order(preferred, bool(eodhd_key), bool(twelvedata_key))

    for provider in order:
        if provider == "eodhd" and eodhd_key:
            data = fetch_chart_eodhd(session, ticker, eodhd_key, timeout=timeout)
        elif provider == "twelvedata" and twelvedata_key:
            data = fetch_chart_twelvedata(session, ticker, twelvedata_key, timeout=timeout)
        else:
            data = fetch_chart_yahoo(session, ticker, headers=headers, timeout=timeout)
        if data is not None:
            return data
    return None
