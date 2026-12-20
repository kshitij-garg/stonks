"""
Tradebook Price Fetcher Module
Batched NSE market price and historical quote fetching via yfinance,
with thread-safe local TTL disk caching (stored under git-ignored data/cache/).
"""

from datetime import datetime
import json
import os
import re
import threading
import time
from typing import Dict, List, Optional
import urllib.request

import pandas as pd
import yfinance as yf

# Public NSE symbol formatting & corporate ticker renames
SYMBOL_MAPPING: Dict[str, str] = {
    "M&M": "M&M.NS",
    "NIFTY50": "^NSEI",
    "ZOMATO": "ETERNAL.NS",
    "TATAMOTORS": "TMPV.NS",
}

SYMBOL_RENAMES: Dict[str, str] = {
    "ZOMATO": "ETERNAL",      # Zomato Ltd renamed to Eternal Ltd
    "TATAMOTORS": "TMPV",     # Tata Motors renamed to TMPV
}

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CACHE_DIR = os.path.join(_BASE_DIR, "data", "cache")
_QUOTE_CACHE_FILE = os.path.join(_CACHE_DIR, "tradebook_quotes.json")
_LIVE_TTL_SECONDS = 900          # 15 minutes
_HIST_TTL_SECONDS = 6 * 3600     # 6 hours
_cache_lock = threading.Lock()


def get_nse_symbol(symbol: str) -> str:
    """Convert symbol to NSE format for yfinance."""
    symbol = str(symbol).strip().upper()
    if symbol in SYMBOL_MAPPING:
        return SYMBOL_MAPPING[symbol]
    if not symbol.endswith((".NS", ".BO")) and not symbol.startswith("^"):
        return f"{symbol}.NS"
    return symbol


def extract_batch_closes(batch_df: Optional[pd.DataFrame], yf_symbols: List[str]) -> Dict[str, pd.Series]:
    """Extract per-symbol Close series cleanly from a yfinance download DataFrame."""
    closes: Dict[str, pd.Series] = {}
    if batch_df is None or batch_df.empty:
        return closes
    if isinstance(batch_df.columns, pd.MultiIndex):
        lvl0 = set(batch_df.columns.get_level_values(0))
        lvl1 = set(batch_df.columns.get_level_values(1))
        for yf_sym in yf_symbols:
            if yf_sym in lvl0 and "Close" in batch_df[yf_sym]:
                s = batch_df[yf_sym]["Close"].dropna()
                if not s.empty:
                    closes[yf_sym] = s
            elif yf_sym in lvl1:
                try:
                    sub = batch_df.xs(yf_sym, axis=1, level=1)
                    if "Close" in sub.columns:
                        s = sub["Close"].dropna()
                        if not s.empty:
                            closes[yf_sym] = s
                except Exception:
                    continue
    elif len(yf_symbols) == 1 and "Close" in batch_df.columns:
        s = batch_df["Close"].dropna()
        if not s.empty:
            closes[yf_symbols[0]] = s
    return closes


def _read_cache() -> dict:
    with _cache_lock:
        if os.path.exists(_QUOTE_CACHE_FILE):
            try:
                with open(_QUOTE_CACHE_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except (OSError, json.JSONDecodeError):
                pass
    return {"live": {}, "hist": {}, "bench": {}}


def _write_cache(cache: dict) -> None:
    with _cache_lock:
        try:
            os.makedirs(_CACHE_DIR, exist_ok=True)
            tmp_path = _QUOTE_CACHE_FILE + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(cache, f)
            os.replace(tmp_path, _QUOTE_CACHE_FILE)
        except OSError:
            pass


def clear_quote_cache() -> None:
    """Clear disk quote cache (used on explicit user refresh)."""
    with _cache_lock:
        if os.path.exists(_QUOTE_CACHE_FILE):
            try:
                os.remove(_QUOTE_CACHE_FILE)
            except OSError:
                pass


def fetch_price_yfinance(symbol: str) -> Optional[float]:
    """Try fetching a single ticker's latest close from yfinance."""
    try:
        ticker = yf.Ticker(get_nse_symbol(symbol))
        for period in ("1d", "5d"):
            hist = ticker.history(period=period)
            if not hist.empty and "Close" in hist.columns:
                val = float(hist["Close"].dropna().iloc[-1])
                if val > 0:
                    return val
    except Exception:
        pass
    return None


def fetch_price_google(symbol: str) -> Optional[float]:
    """Fallback scrape from Google Finance (disabled by default unless called directly)."""
    try:
        url = f"https://www.google.com/finance/quote/{symbol}:NSE"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5) as response:
            html = response.read().decode("utf-8", errors="ignore")
        match = re.search(r'data-last-price="([0-9.]+)"', html)
        if match:
            return float(match.group(1))
    except Exception:
        pass
    return None


def fetch_current_prices(
    symbols: List[str],
    manual_prices: Optional[Dict[str, float]] = None,
    holdings_prices: Optional[Dict[str, float]] = None,
    use_cache: bool = True,
) -> Dict[str, float]:
    """Fetch current market prices using TTL cache + batched yfinance download."""
    prices: Dict[str, float] = {}
    fallback_prices: Dict[str, float] = {}
    if holdings_prices:
        fallback_prices.update(holdings_prices)
    if manual_prices:
        fallback_prices.update(manual_prices)

    normalized = list(dict.fromkeys(str(s).strip().upper() for s in symbols if str(s).strip()))
    if not normalized:
        return prices

    now = time.time()
    cache = _read_cache() if use_cache else {"live": {}, "hist": {}, "bench": {}}
    live_cache = cache.setdefault("live", {})

    to_fetch: List[str] = []
    for sym in normalized:
        if manual_prices and sym in manual_prices:
            prices[sym] = manual_prices[sym]
            continue
        cached = live_cache.get(sym)
        if use_cache and cached and (now - cached.get("ts", 0)) < _LIVE_TTL_SECONDS and cached.get("price", 0) > 0:
            prices[sym] = float(cached["price"])
        else:
            to_fetch.append(sym)

    if to_fetch:
        yf_to_orig: Dict[str, List[str]] = {}
        for sym in to_fetch:
            yf_to_orig.setdefault(get_nse_symbol(sym), []).append(sym)
        yf_symbols = list(yf_to_orig.keys())

        try:
            batch = yf.download(
                yf_symbols,
                period="5d",
                group_by="ticker",
                progress=False,
                threads=True,
            )
            closes = extract_batch_closes(batch, yf_symbols)
            for yf_sym, series in closes.items():
                latest = float(series.iloc[-1])
                if latest > 0:
                    for orig in yf_to_orig[yf_sym]:
                        prices[orig] = latest
                        live_cache[orig] = {"price": latest, "ts": now}
        except Exception:
            pass

        for sym in to_fetch:
            if sym in prices:
                continue
            price = fetch_price_yfinance(sym)
            if price is not None and price > 0:
                prices[sym] = price
                live_cache[sym] = {"price": price, "ts": now}
            elif sym in fallback_prices:
                prices[sym] = fallback_prices[sym]

        if use_cache:
            _write_cache(cache)

    return prices


def fetch_historical_prices(
    symbols: List[str],
    start_date: str,
    end_date: Optional[str] = None,
    use_cache: bool = True,
) -> pd.DataFrame:
    """Fetch historical daily Close prices using TTL disk cache + batched yfinance download."""
    if end_date is None:
        end_date = datetime.now().strftime("%Y-%m-%d")

    normalized = list(dict.fromkeys(str(s).strip().upper() for s in symbols if str(s).strip()))
    if not normalized:
        return pd.DataFrame()

    cache_key = f"{start_date}|{end_date}|" + ",".join(sorted(normalized))
    now = time.time()
    cache = _read_cache() if use_cache else {"live": {}, "hist": {}, "bench": {}}
    hist_cache = cache.setdefault("hist", {})

    if use_cache and cache_key in hist_cache:
        entry = hist_cache[cache_key]
        if (now - entry.get("ts", 0)) < _HIST_TTL_SECONDS and entry.get("data"):
            df = pd.DataFrame(entry["data"])
            df.index = pd.to_datetime(entry["index"])
            return df

    yf_map = {sym: get_nse_symbol(sym) for sym in normalized}
    unique_yf = list(dict.fromkeys(yf_map.values()))
    all_prices: Dict[str, pd.Series] = {}

    try:
        batch = yf.download(
            unique_yf,
            start=start_date,
            end=end_date,
            group_by="ticker",
            progress=False,
            threads=True,
        )
        closes = extract_batch_closes(batch, unique_yf)
        for orig, yf_sym in yf_map.items():
            if yf_sym in closes:
                all_prices[orig] = closes[yf_sym]
    except Exception:
        pass

    if not all_prices:
        return pd.DataFrame()

    df = pd.DataFrame(all_prices)
    df.index = pd.to_datetime(df.index).tz_localize(None)

    if use_cache:
        # Keep cache bounded to 3 historical slices
        if len(hist_cache) >= 3:
            hist_cache.clear()
        clean_df = df.where(pd.notnull(df), None)
        hist_cache[cache_key] = {
            "ts": now,
            "index": [d.strftime("%Y-%m-%d") for d in clean_df.index],
            "data": clean_df.to_dict(orient="list"),
        }
        _write_cache(cache)

    return df


def fetch_benchmark_data(
    start_date: str,
    end_date: Optional[str] = None,
    use_cache: bool = True,
) -> pd.Series:
    """Fetch Nifty 50 (^NSEI) benchmark daily close series with TTL disk caching."""
    if end_date is None:
        end_date = datetime.now().strftime("%Y-%m-%d")

    cache_key = f"^NSEI|{start_date}|{end_date}"
    now = time.time()
    cache = _read_cache() if use_cache else {"live": {}, "hist": {}, "bench": {}}
    bench_cache = cache.setdefault("bench", {})

    if use_cache and cache_key in bench_cache:
        entry = bench_cache[cache_key]
        if (now - entry.get("ts", 0)) < _HIST_TTL_SECONDS and entry.get("values"):
            return pd.Series(entry["values"], index=pd.to_datetime(entry["index"]))

    try:
        nifty = yf.Ticker("^NSEI")
        hist = nifty.history(start=start_date, end=end_date)
        if not hist.empty and "Close" in hist.columns:
            series = hist["Close"].dropna()
            series.index = pd.to_datetime(series.index).tz_localize(None)
            if use_cache:
                if len(bench_cache) >= 3:
                    bench_cache.clear()
                bench_cache[cache_key] = {
                    "ts": now,
                    "index": [d.strftime("%Y-%m-%d") for d in series.index],
                    "values": [float(v) for v in series.values],
                }
                _write_cache(cache)
            return series
    except Exception:
        pass

    return pd.Series(dtype=float)
