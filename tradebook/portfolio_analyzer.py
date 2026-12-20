"""
Portfolio Analyzer Module (integrated into QuantRebalance)
Broker-accurate Zerodha Console PNL_Master.xlsx ingestion, FIFO closed-trade engine,
unmatched-sell diagnostics, unitized Time-Weighted Return (TWR / NAV) vs Nifty 50,
XIRR, Sharpe/Sortino/Max Drawdown/Rolling Returns, and full outer symbol summary.
"""

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import json
import os
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from tradebook.data_validator import DataValidator, ValidationResult
from tradebook.price_fetcher import (
    SYMBOL_RENAMES,
    fetch_benchmark_data,
    fetch_current_prices,
    fetch_historical_prices,
)


@dataclass
class PortfolioMetrics:
    """Container for portfolio performance metrics."""
    total_invested: float
    total_sold: float
    current_value: float
    realized_pnl: float
    unrealized_pnl: float
    total_pnl: float
    total_return_pct: float
    cagr: float
    xirr: Optional[float]
    volatility: float
    sharpe_ratio: float
    sortino_ratio: float
    max_drawdown: float
    max_drawdown_duration_days: int
    win_rate: float
    avg_win: float
    avg_loss: float
    profit_factor: float
    best_trade: float
    worst_trade: float
    total_trades: int
    closed_trades_count: int
    first_trade_date: str
    last_trade_date: str
    investment_duration_days: int
    data_error_pct: float = 0.0
    validation_passed: bool = True
    validation_status: str = "UNAVAILABLE"  # VALIDATED | MISMATCH | UNAVAILABLE
    missing_symbols: List[str] = field(default_factory=list)
    quantity_mismatches: int = 0
    using_historical_prices: bool = False
    unmatched_sells_count: int = 0
    duplicate_master_rows: int = 0


def _to_naive_timestamp(val) -> pd.Timestamp:
    ts = pd.Timestamp(val)
    if ts.tzinfo is not None:
        return ts.tz_convert(None)
    return ts


def _normalize_symbol(symbol: str) -> str:
    return str(symbol).strip().upper().removesuffix("-E")


def compute_xirr(cash_flows: List[Tuple[pd.Timestamp, float]]) -> Optional[float]:
    """Compute annualized money-weighted return (XIRR %) via Newton-Raphson + bisection fallback."""
    if len(cash_flows) < 2:
        return None
    amounts = [amt for _, amt in cash_flows]
    if not (any(a < 0 for a in amounts) and any(a > 0 for a in amounts)):
        return None

    t0 = min(dt for dt, _ in cash_flows)
    times = [(dt - t0).days / 365.25 for dt, _ in cash_flows]
    if max(times) <= 0:
        return None

    def npv(rate: float) -> float:
        if rate <= -0.9999:
            return float("inf")
        return sum(a / ((1.0 + rate) ** t) for a, t in zip(amounts, times))

    def d_npv(rate: float) -> float:
        if rate <= -0.9999:
            return float("inf")
        return sum(-t * a / ((1.0 + rate) ** (t + 1.0)) for a, t in zip(amounts, times))

    for guess in (0.1, 0.0, 0.3, -0.2):
        rate = guess
        for _ in range(100):
            val = npv(rate)
            if abs(val) < 1e-6:
                if -0.99 < rate < 100.0:
                    return rate * 100.0
                break
            deriv = d_npv(rate)
            if not np.isfinite(deriv) or abs(deriv) < 1e-12:
                break
            next_rate = rate - val / deriv
            if next_rate <= -0.999 or next_rate > 1000.0 or not np.isfinite(next_rate):
                break
            if abs(next_rate - rate) < 1e-9:
                if abs(npv(next_rate)) < 1e-4 and -0.99 < next_rate < 100.0:
                    return next_rate * 100.0
                break
            rate = next_rate

    lo, hi = -0.95, 10.0
    f_lo, f_hi = npv(lo), npv(hi)
    if not (np.isfinite(f_lo) and np.isfinite(f_hi)) or f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2.0
        f_mid = npv(mid)
        if abs(f_mid) < 1e-6 or (hi - lo) < 1e-9:
            return mid * 100.0
        if f_lo * f_mid <= 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return None


class PortfolioAnalyzer:
    """Tradebook analyzer supporting Zerodha Excel/CSV exports."""

    def __init__(
        self,
        file_path: str,
        pnl_master_path: Optional[str] = None,
        holdings_csv_path: Optional[str] = None,
        manual_prices_path: Optional[str] = None,
        use_historical_prices: bool = True,
        use_cache: bool = True,
    ):
        self.file_path = file_path
        self.pnl_master_path = pnl_master_path
        self.holdings_csv_path = holdings_csv_path
        self.manual_prices_path = manual_prices_path
        self.use_historical_prices = use_historical_prices
        self.use_cache = use_cache

        self.duplicate_master_rows: int = 0
        self.unmatched_sells: List[dict] = []
        self.master_prev_close: Dict[str, float] = {}
        self.master_realized_by_symbol: Dict[str, float] = {}
        self.price_sources: Dict[str, str] = {}
        self.using_historical_prices: bool = False
        self.isin_to_symbol: Dict[str, str] = {}

        self.df = self._load_data()
        self.pnl_master_df = self._load_pnl_master()
        self.current_prices: Dict[str, float] = {}
        self.holdings: Dict[str, dict] = {}
        self.closed_trades: List[dict] = []
        self.daily_portfolio_value: pd.DataFrame = pd.DataFrame()
        self.validator: Optional[DataValidator] = None
        self.validation_result: Optional[ValidationResult] = None
        self._init_validator()

    def _init_validator(self) -> None:
        if self.holdings_csv_path and os.path.exists(self.holdings_csv_path):
            dv = DataValidator(self.holdings_csv_path)
            if not dv.expected_holdings.empty:
                self.validator = dv

    def _load_manual_prices(self) -> Dict[str, float]:
        if self.manual_prices_path and os.path.exists(self.manual_prices_path):
            try:
                with open(self.manual_prices_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    return {
                        _normalize_symbol(k): float(v)
                        for k, v in raw.items()
                        if v is not None and float(v) > 0
                    }
            except (OSError, ValueError, TypeError):
                pass
        return {}

    def _load_pnl_master(self) -> pd.DataFrame:
        if not self.pnl_master_path or not os.path.exists(self.pnl_master_path):
            return pd.DataFrame()
        try:
            df = pd.read_excel(self.pnl_master_path)
            if "Symbol" in df.columns:
                df["Symbol"] = df["Symbol"].map(_normalize_symbol)
            if "ISIN" in df.columns and "Symbol" in df.columns:
                for isin, sym in zip(df["ISIN"].dropna(), df.loc[df["ISIN"].notna(), "Symbol"]):
                    self.isin_to_symbol[str(isin).strip()] = sym

            before_len = len(df)
            df = df.drop_duplicates().reset_index(drop=True)
            self.duplicate_master_rows = before_len - len(df)

            if "Symbol" in df.columns:
                latest_rows = df.groupby("Symbol", sort=False).last()
                if "Previous Closing Price" in latest_rows.columns:
                    for sym, p in latest_rows["Previous Closing Price"].items():
                        if pd.notna(p) and float(p) > 0:
                            self.master_prev_close[sym] = float(p)
                if "Realized P&L" in df.columns:
                    self.master_realized_by_symbol = (
                        df.groupby("Symbol")["Realized P&L"].sum().to_dict()
                    )
            return df
        except Exception:
            return pd.DataFrame()

    def _load_data(self) -> pd.DataFrame:
        if str(self.file_path).lower().endswith((".xlsx", ".xls")):
            df = pd.read_excel(self.file_path)
        else:
            df = pd.read_csv(self.file_path)

        df["Symbol"] = df["Symbol"].map(_normalize_symbol)
        if "Order Execution Time" in df.columns:
            dt = pd.to_datetime(df["Order Execution Time"])
        elif "Trade Date" in df.columns:
            dt = pd.to_datetime(df["Trade Date"])
        else:
            raise ValueError("Tradebook must include 'Order Execution Time' or 'Trade Date'")

        if getattr(dt.dt, "tz", None) is not None:
            dt = dt.dt.tz_localize(None)
        df["datetime"] = dt
        df["date"] = df["datetime"].dt.date
        df["Trade Type"] = df["Trade Type"].astype(str).str.strip().str.lower()
        return df.sort_values("datetime").reset_index(drop=True)

    def _canonical_symbol(self, row_symbol: str, isin: Optional[str] = None) -> str:
        if isin is not None and pd.notna(isin):
            mapped = self.isin_to_symbol.get(str(isin).strip())
            if mapped:
                return mapped
        sym = _normalize_symbol(row_symbol)
        return SYMBOL_RENAMES.get(sym, sym)

    def _all_known_symbols(self) -> List[str]:
        syms = set(self.df["Symbol"].unique().tolist())
        if not self.pnl_master_df.empty and "Symbol" in self.pnl_master_df.columns:
            syms.update(self.pnl_master_df["Symbol"].unique().tolist())
        syms.update(self.holdings.keys())
        return sorted(syms)

    def fetch_prices(self) -> Dict[str, float]:
        """Priority: manual overrides > live yfinance > holdings.csv LTP > PNL_Master prev close > last trade."""
        symbols = self._all_known_symbols()
        manual_prices = self._load_manual_prices()
        holdings_prices = self.validator.get_price_overrides() if self.validator else {}

        to_fetch = [s for s in symbols if s not in manual_prices]
        live_prices = fetch_current_prices(to_fetch, use_cache=self.use_cache) if to_fetch else {}

        self.current_prices = {}
        self.price_sources = {}
        for symbol in symbols:
            if symbol in manual_prices:
                self.current_prices[symbol] = manual_prices[symbol]
                self.price_sources[symbol] = "manual"
            elif symbol in live_prices and live_prices[symbol] > 0:
                self.current_prices[symbol] = live_prices[symbol]
                self.price_sources[symbol] = "live"
            elif symbol in holdings_prices and holdings_prices[symbol] > 0:
                self.current_prices[symbol] = holdings_prices[symbol]
                self.price_sources[symbol] = "holdings_csv"
            elif symbol in self.master_prev_close:
                self.current_prices[symbol] = self.master_prev_close[symbol]
                self.price_sources[symbol] = "pnl_master_prev_close"
            else:
                sym_trades = self.df[self.df["Symbol"] == symbol]
                if not sym_trades.empty:
                    self.current_prices[symbol] = float(sym_trades["Price"].iloc[-1])
                    self.price_sources[symbol] = "last_trade"
        return self.current_prices

    def validate_against_holdings(self) -> Optional[ValidationResult]:
        if not self.validator:
            return None
        if not self.holdings:
            self.calculate_holdings()
        self.validation_result = self.validator.validate(self.get_holdings_summary(), equities_only=True)
        return self.validation_result

    def _compute_fifo_trades(self) -> Tuple[Dict[str, dict], List[dict], List[dict]]:
        fifo_holdings: Dict[str, dict] = {}
        closed_trades: List[dict] = []
        unmatched_sells: List[dict] = []
        has_isin = "ISIN" in self.df.columns

        for _, row in self.df.iterrows():
            symbol = self._canonical_symbol(row["Symbol"], row["ISIN"] if has_isin else None)
            qty = float(row["Quantity"])
            price = float(row["Price"])
            trade_type = row["Trade Type"]
            trade_date = _to_naive_timestamp(row["datetime"])

            bucket = fifo_holdings.setdefault(
                symbol,
                {"inventory": deque(), "total_buy_value": 0.0, "total_buy_qty": 0.0},
            )
            if trade_type == "buy":
                bucket["inventory"].append({"qty": qty, "price": price, "date": trade_date})
                bucket["total_buy_value"] += qty * price
                bucket["total_buy_qty"] += qty
            elif trade_type == "sell":
                remaining_qty = qty
                while remaining_qty > 0 and bucket["inventory"]:
                    buy_lot = bucket["inventory"][0]
                    matched = min(buy_lot["qty"], remaining_qty)
                    pnl = matched * (price - buy_lot["price"])
                    pnl_pct = ((price - buy_lot["price"]) / buy_lot["price"] * 100.0) if buy_lot["price"] > 0 else 0.0
                    closed_trades.append({
                        "symbol": symbol,
                        "buy_date": buy_lot["date"],
                        "sell_date": trade_date,
                        "qty": matched,
                        "buy_price": buy_lot["price"],
                        "sell_price": price,
                        "pnl": pnl,
                        "pnl_pct": pnl_pct,
                        "holding_days": (trade_date - buy_lot["date"]).days,
                    })
                    remaining_qty -= matched
                    if matched >= buy_lot["qty"]:
                        bucket["inventory"].popleft()
                    else:
                        buy_lot["qty"] -= matched

                if remaining_qty > 1e-9:
                    unmatched_sells.append({
                        "symbol": symbol,
                        "date": trade_date.strftime("%Y-%m-%d"),
                        "unmatched_qty": round(remaining_qty, 4),
                        "sell_price": price,
                        "reason": "No matching buy lot in tradebook (possible IPO, split, bonus, or demerger)",
                    })

        return fifo_holdings, closed_trades, unmatched_sells

    def calculate_holdings(self) -> Tuple[Dict[str, dict], List[dict]]:
        """Always runs FIFO for closed-trade stats; uses latest PNL_Master snapshot for open holdings."""
        fifo_holdings, closed_trades, unmatched_sells = self._compute_fifo_trades()
        self.closed_trades = closed_trades
        self.unmatched_sells = unmatched_sells

        if not self.pnl_master_df.empty and "Open Quantity" in self.pnl_master_df.columns:
            self.holdings = {}
            latest_snapshot = self.pnl_master_df.groupby("Symbol", sort=False).last()
            open_positions = latest_snapshot[latest_snapshot["Open Quantity"] > 0]
            for symbol, row in open_positions.iterrows():
                qty = float(row["Open Quantity"])
                if qty <= 0:
                    continue
                # In Zerodha Console P&L exports, 'Open Value' is invested cost basis.
                invested_value = float(row["Open Value"])
                avg_price = invested_value / qty if qty > 0 else 0.0
                self.holdings[symbol] = {
                    "inventory": deque([{"qty": qty, "price": avg_price, "date": datetime.now()}]),
                    "total_buy_value": invested_value,
                    "total_buy_qty": qty,
                }
            return self.holdings, self.closed_trades

        self.holdings = fifo_holdings
        return self.holdings, self.closed_trades

    def _compute_holdings_current_value(self) -> Tuple[float, float]:
        current_value = 0.0
        unrealized_pnl = 0.0
        for symbol, data in self.holdings.items():
            open_qty = sum(lot["qty"] for lot in data["inventory"])
            if open_qty > 0:
                avg_price = sum(lot["qty"] * lot["price"] for lot in data["inventory"]) / open_qty
                cmp = self.current_prices.get(symbol, avg_price)
                current_value += open_qty * cmp
                unrealized_pnl += open_qty * (cmp - avg_price)
        return current_value, unrealized_pnl

    def get_holdings_summary(self) -> pd.DataFrame:
        if not self.holdings:
            self.calculate_holdings()
        if not self.current_prices:
            self.fetch_prices()

        rows = []
        total_current = 0.0
        for symbol, data in self.holdings.items():
            open_qty = sum(lot["qty"] for lot in data["inventory"])
            if open_qty > 0:
                avg_price = sum(lot["qty"] * lot["price"] for lot in data["inventory"]) / open_qty
                cmp = self.current_prices.get(symbol, avg_price)
                invested = open_qty * avg_price
                current = open_qty * cmp
                total_current += current
                unrealized = current - invested
                unrealized_pct = (unrealized / invested * 100.0) if invested > 0 else 0.0
                rows.append({
                    "Symbol": symbol,
                    "Quantity": int(open_qty) if open_qty.is_integer() else round(open_qty, 4),
                    "Avg Price": round(avg_price, 2),
                    "CMP": round(cmp, 2),
                    "Invested": round(invested, 2),
                    "Current Value": round(current, 2),
                    "Unrealized P&L": round(unrealized, 2),
                    "Unrealized %": round(unrealized_pct, 2),
                    "Price Source": self.price_sources.get(symbol, "unknown"),
                })

        if not rows:
            return pd.DataFrame(columns=[
                "Symbol", "Quantity", "Avg Price", "CMP",
                "Invested", "Current Value", "Unrealized P&L", "Unrealized %", "Weight %", "Price Source",
            ])

        df = pd.DataFrame(rows)
        df["Weight %"] = ((df["Current Value"] / total_current) * 100.0).round(2) if total_current > 0 else 0.0
        return df.sort_values("Unrealized P&L", ascending=False).reset_index(drop=True)

    def get_symbol_summary(self) -> pd.DataFrame:
        if not self.holdings:
            self.calculate_holdings()
        if not self.current_prices:
            self.fetch_prices()

        df = self.df.copy()
        has_isin = "ISIN" in df.columns
        df["_sym"] = [
            self._canonical_symbol(s, i if has_isin else None)
            for s, i in zip(df["Symbol"], df["ISIN"] if has_isin else [None] * len(df))
        ]
        df["_value"] = df["Quantity"] * df["Price"]

        buys = df[df["Trade Type"] == "buy"].groupby("_sym").agg(Buy_Qty=("Quantity", "sum"), Buy_Value=("_value", "sum"))
        sells = df[df["Trade Type"] == "sell"].groupby("_sym").agg(Sell_Qty=("Quantity", "sum"), Sell_Value=("_value", "sum"))
        counts = df.groupby("_sym").size().rename("Trade Count")
        summary = buys.join(sells, how="outer").join(counts, how="outer").fillna(0.0)

        fifo_realized: Dict[str, float] = {}
        for t in self.closed_trades:
            fifo_realized[t["symbol"]] = fifo_realized.get(t["symbol"], 0.0) + t["pnl"]

        holdings_df = self.get_holdings_summary()
        holdings_map = holdings_df.set_index("Symbol").to_dict("index") if not holdings_df.empty else {}

        all_syms = sorted(set(summary.index) | set(holdings_map.keys()) | set(self.master_realized_by_symbol.keys()))
        rows = []
        for sym in all_syms:
            buy_qty = float(summary.loc[sym, "Buy_Qty"]) if sym in summary.index else 0.0
            buy_val = float(summary.loc[sym, "Buy_Value"]) if sym in summary.index else 0.0
            sell_qty = float(summary.loc[sym, "Sell_Qty"]) if sym in summary.index else 0.0
            sell_val = float(summary.loc[sym, "Sell_Value"]) if sym in summary.index else 0.0
            trade_cnt = int(summary.loc[sym, "Trade Count"]) if sym in summary.index else 0

            h = holdings_map.get(sym, {})
            realized = self.master_realized_by_symbol.get(sym, fifo_realized.get(sym, 0.0))
            unrealized = float(h.get("Unrealized P&L", 0.0))
            rows.append({
                "Symbol": sym,
                "Buy Qty": int(buy_qty) if buy_qty.is_integer() else round(buy_qty, 4),
                "Buy Value": round(buy_val, 2),
                "Sell Qty": int(sell_qty) if sell_qty.is_integer() else round(sell_qty, 4),
                "Sell Value": round(sell_val, 2),
                "Open Qty": h.get("Quantity", 0),
                "Current Value": round(float(h.get("Current Value", 0.0)), 2),
                "Weight %": round(float(h.get("Weight %", 0.0)), 2),
                "Realized P&L": round(float(realized), 2),
                "Unrealized P&L": round(unrealized, 2),
                "Total P&L": round(float(realized) + unrealized, 2),
                "Trade Count": trade_cnt,
            })

        return pd.DataFrame(rows).sort_values("Total P&L", ascending=False).reset_index(drop=True)

    def calculate_daily_portfolio_value(self) -> pd.DataFrame:
        """Compute daily value, cash flows, and unitized TWR NAV (base 100) in O(N + D)."""
        if not self.holdings:
            self.calculate_holdings()
        if self.df.empty:
            self.daily_portfolio_value = pd.DataFrame()
            return self.daily_portfolio_value

        has_isin = "ISIN" in self.df.columns
        canonical_syms = [
            self._canonical_symbol(s, i if has_isin else None)
            for s, i in zip(self.df["Symbol"], self.df["ISIN"] if has_isin else [None] * len(self.df))
        ]
        trade_times = pd.to_datetime(self.df["datetime"])
        if getattr(trade_times.dt, "tz", None) is not None:
            trade_times = trade_times.dt.tz_localize(None)

        start_date = trade_times.min().strftime("%Y-%m-%d")
        end_date = datetime.now().strftime("%Y-%m-%d")
        dates = pd.date_range(start=start_date, end=end_date, freq="D")

        benchmark_series = fetch_benchmark_data(start_date, end_date, use_cache=self.use_cache)
        if not benchmark_series.empty:
            benchmark_series = benchmark_series.reindex(dates).ffill().bfill()

        hist_prices = pd.DataFrame()
        unique_syms = sorted(set(canonical_syms))
        if self.use_historical_prices and unique_syms:
            try:
                hist_prices = fetch_historical_prices(unique_syms, start_date, end_date, use_cache=self.use_cache)
                if not hist_prices.empty:
                    hist_prices = hist_prices.reindex(dates).ffill()
                    self.using_historical_prices = True
                else:
                    self.using_historical_prices = False
            except Exception:
                hist_prices = pd.DataFrame()
                self.using_historical_prices = False
        else:
            self.using_historical_prices = False

        trades_df = pd.DataFrame({
            "dt": trade_times,
            "sym": canonical_syms,
            "qty": self.df["Quantity"].astype(float),
            "price": self.df["Price"].astype(float),
            "type": self.df["Trade Type"],
        }).sort_values("dt")
        trade_records = list(trades_df.itertuples(index=False, name=None))
        sorted_closed = sorted(
            ((_to_naive_timestamp(t["sell_date"]), float(t["pnl"])) for t in self.closed_trades),
            key=lambda item: item[0],
        )

        hist_lookup: Dict[str, List[float]] = (
            {sym: hist_prices[sym].tolist() for sym in hist_prices.columns}
            if not hist_prices.empty
            else {}
        )

        holdings_state: Dict[str, List[float]] = {}
        last_trade_price: Dict[str, float] = {}
        trade_idx = 0
        trade_count = len(trade_records)
        closed_idx = 0
        closed_count = len(sorted_closed)
        realized_pnl_cum = 0.0

        nav = 100.0
        units = 0.0
        prev_value = 0.0

        portfolio_values, invested_values, cash_flows = [], [], []
        nav_values, twr_return_values = [], []
        realized_pnl_values, unrealized_pnl_values = [], []

        for day_i, date in enumerate(dates):
            day_end = pd.Timestamp(date) + pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1)
            net_cash_flow = 0.0

            while trade_idx < trade_count and trade_records[trade_idx][0] <= day_end:
                _, symbol, qty, price, trade_type = trade_records[trade_idx]
                state = holdings_state.setdefault(symbol, [0.0, 0.0])
                if trade_type == "buy":
                    state[1] += qty * price
                    state[0] += qty
                    net_cash_flow += qty * price
                elif trade_type == "sell":
                    if state[0] > 0:
                        avg_cost = state[1] / state[0]
                        state[1] -= min(qty, state[0]) * avg_cost
                    state[0] -= qty
                    net_cash_flow -= qty * price
                last_trade_price[symbol] = price
                trade_idx += 1

            while closed_idx < closed_count and sorted_closed[closed_idx][0] <= day_end:
                realized_pnl_cum += sorted_closed[closed_idx][1]
                closed_idx += 1

            invested = 0.0
            current_val = 0.0
            for symbol, (qty, cost) in holdings_state.items():
                if qty > 1e-9:
                    invested += max(cost, 0.0)
                    price_val = None
                    if symbol in hist_lookup:
                        hp = hist_lookup[symbol][day_i]
                        if hp is not None and not np.isnan(hp) and hp > 0:
                            price_val = float(hp)
                    if price_val is None:
                        price_val = last_trade_price.get(symbol, 0.0)
                    current_val += qty * price_val

            if units <= 0.0:
                if current_val > 0.0:
                    units = current_val / nav
            else:
                denom = prev_value + max(net_cash_flow, 0.0)
                if denom > 0.0:
                    day_ret = (current_val - prev_value - net_cash_flow) / denom
                    if np.isfinite(day_ret) and day_ret > -0.99:
                        nav *= (1.0 + day_ret)
                units = current_val / nav if (current_val > 0.0 and nav > 0.0) else 0.0

            prev_value = current_val
            invested_values.append(round(invested, 2))
            portfolio_values.append(round(current_val, 2))
            cash_flows.append(round(net_cash_flow, 2))
            nav_values.append(round(nav, 4))
            twr_return_values.append(round(nav - 100.0, 2))
            unrealized_pnl_values.append(round(current_val - invested, 2))
            realized_pnl_values.append(round(realized_pnl_cum, 2))

        bench_vals = benchmark_series.values if not benchmark_series.empty else [0.0] * len(dates)
        bench_returns = [None] * len(dates)
        first_valid_bench = next((float(b) for b in bench_vals if b is not None and np.isfinite(b) and b > 0), None)
        if first_valid_bench:
            bench_returns = [
                round(((float(b) / first_valid_bench) - 1.0) * 100.0, 2)
                if (b is not None and np.isfinite(b) and b > 0)
                else None
                for b in bench_vals
            ]

        self.daily_portfolio_value = pd.DataFrame({
            "Date": dates,
            "Portfolio Value": portfolio_values,
            "Invested": invested_values,
            "Cash Flow": cash_flows,
            "NAV": nav_values,
            "TWR Return %": twr_return_values,
            "Realized P&L": realized_pnl_values,
            "Unrealized P&L": unrealized_pnl_values,
            "Benchmark": bench_vals,
            "Benchmark Return %": bench_returns,
        }).set_index("Date")
        return self.daily_portfolio_value

    def calculate_xirr(self) -> Optional[float]:
        if not self.holdings:
            self.calculate_holdings()
        if not self.current_prices:
            self.fetch_prices()
        if self.df.empty:
            return None

        cash_flows: List[Tuple[pd.Timestamp, float]] = []
        for _, row in self.df.iterrows():
            dt = _to_naive_timestamp(row["datetime"])
            val = float(row["Quantity"]) * float(row["Price"])
            if row["Trade Type"] == "buy":
                cash_flows.append((dt, -val))
            elif row["Trade Type"] == "sell":
                cash_flows.append((dt, val))

        current_val, _ = self._compute_holdings_current_value()
        if current_val > 0:
            cash_flows.append((pd.Timestamp(datetime.now()), current_val))
        return compute_xirr(cash_flows)

    def calculate_cagr(self, start_date: Optional[str] = None, end_date: Optional[str] = None) -> float:
        if self.daily_portfolio_value.empty:
            self.calculate_daily_portfolio_value()
        df = self.daily_portfolio_value
        if df.empty or "NAV" not in df.columns:
            return 0.0

        if start_date and end_date:
            try:
                period_df = df.loc[(df.index >= pd.to_datetime(start_date)) & (df.index <= pd.to_datetime(end_date))]
                if len(period_df) < 2:
                    return 0.0
                start_nav = float(period_df["NAV"].iloc[0])
                end_nav = float(period_df["NAV"].iloc[-1])
                days = (period_df.index[-1] - period_df.index[0]).days
            except Exception:
                return 0.0
        else:
            start_nav = float(df["NAV"].iloc[0])
            end_nav = float(df["NAV"].iloc[-1])
            days = (df.index[-1] - df.index[0]).days

        if days <= 0 or start_nav <= 0 or end_nav <= 0:
            return 0.0
        return ((end_nav / start_nav) ** (1.0 / (days / 365.25)) - 1.0) * 100.0

    def _get_nav_returns(self) -> pd.Series:
        if self.daily_portfolio_value.empty:
            self.calculate_daily_portfolio_value()
        if "NAV" not in self.daily_portfolio_value.columns:
            return pd.Series(dtype=float)
        return self.daily_portfolio_value["NAV"].pct_change().replace([np.inf, -np.inf], np.nan).dropna()

    def calculate_drawdown(self) -> Tuple[float, int, pd.Series]:
        if self.daily_portfolio_value.empty:
            self.calculate_daily_portfolio_value()
        if "NAV" not in self.daily_portfolio_value.columns or self.daily_portfolio_value.empty:
            return 0.0, 0, pd.Series(dtype=float)

        values = self.daily_portfolio_value["NAV"]
        running_max = values.expanding().max()
        drawdown = pd.Series(np.where(running_max > 0, (values - running_max) / running_max * 100.0, 0.0), index=values.index)
        max_dd = float(drawdown.min())
        is_underwater = drawdown < 0
        underwater_periods = is_underwater.groupby((~is_underwater).cumsum()).sum()
        max_duration = int(underwater_periods.max()) if len(underwater_periods) > 0 else 0
        return abs(max_dd), max_duration, drawdown

    def calculate_volatility(self) -> float:
        returns = self._get_nav_returns()
        return float(returns.std() * np.sqrt(252) * 100.0) if len(returns) >= 2 else 0.0

    def calculate_sharpe_ratio(self, risk_free_rate: float = 0.06) -> float:
        returns = self._get_nav_returns()
        if len(returns) < 2:
            return 0.0
        excess = returns - (risk_free_rate / 252.0)
        std = excess.std()
        return float((excess.mean() / std) * np.sqrt(252)) if (std and np.isfinite(std)) else 0.0

    def calculate_sortino_ratio(self, risk_free_rate: float = 0.06) -> float:
        returns = self._get_nav_returns()
        if len(returns) < 2:
            return 0.0
        excess = returns - (risk_free_rate / 252.0)
        downside = excess[excess < 0]
        if len(downside) == 0:
            return float("inf")
        std = downside.std()
        return float((excess.mean() / std) * np.sqrt(252)) if (std and np.isfinite(std)) else 0.0

    def calculate_trade_statistics(self) -> Dict[str, float]:
        if not self.holdings:
            self.calculate_holdings()
        if not self.closed_trades:
            return {"win_rate": 0.0, "avg_win": 0.0, "avg_loss": 0.0, "profit_factor": 0.0, "best_trade": 0.0, "worst_trade": 0.0}

        pnls = [float(t["pnl"]) for t in self.closed_trades]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        total_losses = abs(sum(losses))
        return {
            "win_rate": len(wins) / len(pnls) * 100.0,
            "avg_win": float(np.mean(wins)) if wins else 0.0,
            "avg_loss": float(np.mean(losses)) if losses else 0.0,
            "profit_factor": sum(wins) / total_losses if total_losses > 0 else float("inf"),
            "best_trade": max(pnls),
            "worst_trade": min(pnls),
        }

    def calculate_rolling_returns(self) -> Dict[str, Optional[float]]:
        if self.daily_portfolio_value.empty:
            self.calculate_daily_portfolio_value()
        if "NAV" not in self.daily_portfolio_value.columns or self.daily_portfolio_value.empty:
            return {}
        values = self.daily_portfolio_value["NAV"]
        now = datetime.now()
        periods = {"1M": 30, "3M": 90, "6M": 180, "1Y": 365, "YTD": max(1, (now - datetime(now.year, 1, 1)).days)}
        out: Dict[str, Optional[float]] = {}
        for name, days in periods.items():
            if len(values) > days:
                s, e = float(values.iloc[-(days + 1)]), float(values.iloc[-1])
                out[name] = round((e / s - 1.0) * 100.0, 2) if s > 0 else 0.0
            else:
                out[name] = None
        return out

    def get_data_gaps(self) -> Dict:
        if not self.holdings:
            self.calculate_holdings()
        if not self.current_prices:
            self.fetch_prices()
        return {
            "holdings_csv_found": self.validator is not None,
            "pnl_master_found": not self.pnl_master_df.empty,
            "duplicate_master_rows_removed": self.duplicate_master_rows,
            "using_historical_prices": self.using_historical_prices,
            "last_trade_fallback_symbols": sorted(s for s, src in self.price_sources.items() if src == "last_trade"),
            "unmatched_sells": self.unmatched_sells,
            "unmatched_sells_count": len(self.unmatched_sells),
        }

    def get_all_metrics(self) -> PortfolioMetrics:
        if not self.holdings:
            self.calculate_holdings()
        if not self.current_prices:
            self.fetch_prices()

        validation = self.validate_against_holdings()
        if not self.pnl_master_df.empty:
            total_invested = float(self.pnl_master_df["Buy Value"].sum())
            total_sold = float(self.pnl_master_df["Sell Value"].sum())
            realized_pnl = float(self.pnl_master_df["Realized P&L"].sum())
        else:
            buys = self.df[self.df["Trade Type"] == "buy"]
            sells = self.df[self.df["Trade Type"] == "sell"]
            total_invested = float((buys["Quantity"] * buys["Price"]).sum())
            total_sold = float((sells["Quantity"] * sells["Price"]).sum())
            realized_pnl = float(sum(t["pnl"] for t in self.closed_trades))

        current_value, unrealized_pnl = self._compute_holdings_current_value()
        total_pnl = realized_pnl + unrealized_pnl
        total_return_pct = (total_pnl / total_invested * 100.0) if total_invested > 0 else 0.0

        if self.daily_portfolio_value.empty:
            self.calculate_daily_portfolio_value()
        cagr = self.calculate_cagr()
        xirr = self.calculate_xirr()
        volatility = self.calculate_volatility()
        sharpe = self.calculate_sharpe_ratio()
        sortino = self.calculate_sortino_ratio()
        max_dd, max_dd_duration, _ = self.calculate_drawdown()
        stats = self.calculate_trade_statistics()

        def safe(val, default: float = 0.0) -> float:
            if val is None or (isinstance(val, (float, np.floating)) and (np.isnan(val) or np.isinf(val))):
                return default
            return float(val)

        first_trade = _to_naive_timestamp(self.df["datetime"].min())
        last_trade = _to_naive_timestamp(self.df["datetime"].max())
        duration = (datetime.now() - first_trade).days

        val_err, val_ok, val_status, missing_syms, qty_mm = 0.0, True, "UNAVAILABLE", [], 0
        if validation:
            val_err = validation.total_value_error_pct
            val_ok = validation.is_valid
            val_status = "VALIDATED" if validation.is_valid else "MISMATCH"
            missing_syms = validation.missing_in_tradebook
            qty_mm = len(validation.quantity_mismatches)

        return PortfolioMetrics(
            total_invested=round(safe(total_invested), 2),
            total_sold=round(safe(total_sold), 2),
            current_value=round(safe(current_value), 2),
            realized_pnl=round(safe(realized_pnl), 2),
            unrealized_pnl=round(safe(unrealized_pnl), 2),
            total_pnl=round(safe(total_pnl), 2),
            total_return_pct=round(safe(total_return_pct), 2),
            cagr=round(safe(cagr), 2),
            xirr=round(xirr, 2) if (xirr is not None and np.isfinite(xirr)) else None,
            volatility=round(safe(volatility), 2),
            sharpe_ratio=round(safe(sharpe), 2),
            sortino_ratio=round(safe(sortino, 999.99), 2),
            max_drawdown=round(safe(max_dd), 2),
            max_drawdown_duration_days=int(safe(max_dd_duration)),
            win_rate=round(safe(stats["win_rate"]), 2),
            avg_win=round(safe(stats["avg_win"]), 2),
            avg_loss=round(safe(stats["avg_loss"]), 2),
            profit_factor=round(safe(stats["profit_factor"], 999.99), 2),
            best_trade=round(safe(stats["best_trade"]), 2),
            worst_trade=round(safe(stats["worst_trade"]), 2),
            total_trades=len(self.df),
            closed_trades_count=len(self.closed_trades),
            first_trade_date=first_trade.strftime("%Y-%m-%d"),
            last_trade_date=last_trade.strftime("%Y-%m-%d"),
            investment_duration_days=duration,
            data_error_pct=round(val_err, 2),
            validation_passed=val_ok,
            validation_status=val_status,
            missing_symbols=missing_syms,
            quantity_mismatches=qty_mm,
            using_historical_prices=self.using_historical_prices,
            unmatched_sells_count=len(self.unmatched_sells),
            duplicate_master_rows=self.duplicate_master_rows,
        )
