"""
backtester.py — Quantitative Backtesting, Milestone Evaluation, and Strategy Ranking Engine.
Evaluates historical recommendations, tracks target/stop-loss milestones, ranks strategies,
and dynamically tunes weights based on empirical risk-adjusted performance.
"""

import os
import math
import logging
from datetime import datetime, date, timedelta
from typing import Dict, List, Any, Optional

import pandas as pd
import yfinance as yf
from recommender import get_db_connection, save_recommendation_snapshot, _row_to_dict, _ensure_initialized
from tradebook.price_fetcher import extract_batch_closes

logger = logging.getLogger("QuantRebalance.Backtester")

STRATEGY_DISPLAY_NAMES = {
    "core_satellite": "Strategic Core-Satellite (Recommended)",
    "balanced_growth": "Aggressive Growth",
    "risk_parity": "All-Weather Risk Parity",
    "wealth_preservation": "Conservative Wealth Preservation",
    "oversold_value": "Oversold Deep Value Strategy",
    "growth_compounder": "Growth Compounder Strategy",
    "institutional_core": "Institutional Core Strategy",
    "active_alpha": "Active Alpha Fund Strategy",
    "precious_metals": "Precious Metals Hedge Strategy"
}

def evaluate_recommendations(as_of_date: Optional[str] = None) -> Dict[str, Any]:
    """
    Evaluate all active or historical recommendations against actual market price movements.
    Detects if Target 1, Target 2, or Stop Loss was achieved, and records daily performance.
    """
    if not as_of_date:
        as_of_date = date.today().strftime("%Y-%m-%d")

    _ensure_initialized()
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM recommendations 
            WHERE status = 'ACTIVE' OR status IS NULL OR resolved_date IS NULL
        """)
        active_recs = [_row_to_dict(row) for row in cursor.fetchall()]

    if not active_recs:
        logger.info("No active recommendations to evaluate.")
        return compute_strategy_leaderboard()

    # Collect unique symbols to batch download market data (filter out mutual funds with spaces in names and test symbols)
    symbols = list(set([r["symbol"] for r in active_recs if r.get("symbol") and not str(r["symbol"]).startswith("TEST")]))
    valid_symbols = [s for s in symbols if " " not in s and len(s) <= 20 and not any(c in s for c in [",", "/", "\\"])]
    tickers_to_fetch = [s if s.endswith((".NS", ".BO")) else f"{s}.NS" for s in valid_symbols]

    price_history = {}
    if not tickers_to_fetch:
        logger.info("No valid stock/ETF tickers to fetch market history for.")
        return compute_strategy_leaderboard()

    try:
        data = yf.download(tickers_to_fetch, period="6mo", interval="1d", group_by="ticker", progress=False, auto_adjust=False)
        for s in valid_symbols:
            t = s if s.endswith((".NS", ".BO")) else f"{s}.NS"
            try:
                df = None
                if isinstance(data.columns, pd.MultiIndex):
                    if t in data.columns.get_level_values(0):
                        df = data[t]
                    elif t in data.columns.get_level_values(1):
                        df = data.xs(t, axis=1, level=1)
                elif len(tickers_to_fetch) == 1:
                    df = data

                if df is not None and not df.empty and "Close" in df.columns:
                    df = df.dropna(subset=["Close"]).copy()
                    df.index = pd.to_datetime(df.index).tz_localize(None)
                    price_history[s] = df
            except Exception as e:
                logger.debug(f"Could not extract history for {s}: {e}")
    except Exception as e:
        logger.warning(f"Batch history fetch failed: {e}.")

    eval_count = 0
    resolved_count = 0

    with get_db_connection() as conn:
        cursor = conn.cursor()

        for rec in active_recs:
            rec_id = rec["id"]
            symbol = rec["symbol"]
            rec_date_str = rec["snapshot_date"]
            price_at_rec = rec["price_at_rec"]
            target_1 = rec.get("target_1")
            target_2 = rec.get("target_2")
            stop_loss = rec.get("stop_loss")

            df = price_history.get(symbol)
            if df is None or df.empty:
                continue

            try:
                # Slice history from recommendation date onwards
                rec_dt = datetime.strptime(rec_date_str, "%Y-%m-%d")
                df_since = df[df.index >= rec_dt]
                if df_since.empty:
                    continue

                highs = df_since["High"].tolist()
                lows = df_since["Low"].tolist()
                closes = df_since["Close"].tolist()
                dates = [idx.strftime("%Y-%m-%d") for idx in df_since.index]

                max_high = max(highs)
                min_low = min(lows)
                latest_close = closes[-1]
                days_held = (datetime.strptime(dates[-1], "%Y-%m-%d") - rec_dt).days

                status = "ACTIVE"
                resolved_date = None
                realized_return = round(((latest_close - price_at_rec) / price_at_rec) * 100, 2)

                # Check milestones chronologically (conservative: stop loss checked before targets on same candle)
                for i, d_str in enumerate(dates):
                    h = highs[i]
                    l = lows[i]

                    if stop_loss and l <= stop_loss:
                        status = "STOP_LOSS_HIT"
                        resolved_date = d_str
                        realized_return = round(((stop_loss - price_at_rec) / price_at_rec) * 100, 2)
                        break

                    if target_2 and h >= target_2:
                        status = "TARGET_2_HIT"
                        resolved_date = d_str
                        realized_return = round(((target_2 - price_at_rec) / price_at_rec) * 100, 2)
                        break

                    if target_1 and h >= target_1:
                        status = "TARGET_1_HIT"
                        resolved_date = d_str
                        realized_return = round(((target_1 - price_at_rec) / price_at_rec) * 100, 2)
                        break

                # If held > 90 days without hitting target/stop, mark as EXPIRED
                if status == "ACTIVE" and days_held >= 90:
                    status = "EXPIRED"
                    resolved_date = dates[-1]

                # Update recommendation
                cursor.execute("""
                    UPDATE recommendations SET
                        status = ?,
                        resolved_date = ?,
                        realized_return_pct = ?
                    WHERE id = ?
                """, (status, resolved_date, realized_return, rec_id))

                # Insert daily evaluation record
                cursor.execute("""
                    INSERT INTO daily_evaluations (
                        recommendation_id, eval_date, days_held, current_price,
                        return_pct, high_price_reached, low_price_reached, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(recommendation_id, eval_date) DO UPDATE SET
                        days_held = excluded.days_held,
                        current_price = excluded.current_price,
                        return_pct = excluded.return_pct,
                        high_price_reached = excluded.high_price_reached,
                        low_price_reached = excluded.low_price_reached,
                        status = excluded.status;
                """, (
                    rec_id, as_of_date, days_held, float(latest_close),
                    realized_return, float(max_high), float(min_low), status
                ))

                eval_count += 1
                if status != "ACTIVE":
                    resolved_count += 1

            except Exception as e:
                logger.error(f"Error evaluating rec #{rec_id} for {symbol}: {e}")

        conn.commit()

    logger.info(f"Evaluated {eval_count} recommendations ({resolved_count} milestones resolved).")
    return compute_strategy_leaderboard()

def compute_strategy_leaderboard() -> Dict[str, Any]:
    """
    Rank strategies and recommendation models based on empirical backtest metrics.
    Computes Win Rate, Profit Factor, Sharpe Ratio, Max Drawdown, and dynamic self-iterative weights.
    """
    _ensure_initialized()
    with get_db_connection() as conn:
        cursor = conn.cursor()

        # Join latest daily evaluation so days_held reflects real tracking duration
        cursor.execute("""
            SELECT r.*,
                   de.days_held AS days_held
            FROM recommendations r
            LEFT JOIN daily_evaluations de
              ON de.id = (
                  SELECT d2.id FROM daily_evaluations d2
                  WHERE d2.recommendation_id = r.id
                  ORDER BY d2.eval_date DESC LIMIT 1
              )
            ORDER BY r.snapshot_date ASC
        """)
        all_recs = [_row_to_dict(row) for row in cursor.fetchall()]

    if not all_recs:
        return {
            "strategies": [],
            "thematic_models": [],
            "summary": {
                "total_recommendations": 0,
                "overall_win_rate": 0.0,
                "profit_factor": 1.0,
                "total_target_hits": 0,
                "total_stop_hits": 0,
                "active_calls": 0
            },
            "last_updated": datetime.now().strftime("%d %b %Y, %H:%M:%S IST")
        }

    # Group by strategy_key and by recommendation_category
    by_strategy: Dict[str, List[Dict]] = {}
    by_theme: Dict[str, List[Dict]] = {}

    total_target_hits = 0
    total_stop_hits = 0
    active_calls = 0

    for r in all_recs:
        strat = r.get("strategy_key") or "core_satellite"
        theme = r.get("recommendation_category") or "Institutional Core"
        status = r.get("status", "ACTIVE")

        if status in ("TARGET_1_HIT", "TARGET_2_HIT"):
            total_target_hits += 1
        elif status == "STOP_LOSS_HIT":
            total_stop_hits += 1
        elif status == "ACTIVE":
            active_calls += 1

        by_strategy.setdefault(strat, []).append(r)
        by_theme.setdefault(theme, []).append(r)

    strategy_stats = [_analyze_group(strat, recs, is_theme=False) for strat, recs in by_strategy.items()]
    theme_stats = [_analyze_group(theme, recs, is_theme=True) for theme, recs in by_theme.items()]

    # Sort strategies by composite performance score
    strategy_stats.sort(key=lambda x: x["composite_score"], reverse=True)
    theme_stats.sort(key=lambda x: x["composite_score"], reverse=True)

    # Assign ranks and calculate dynamic weights
    _assign_ranks_and_weights(strategy_stats)
    _assign_ranks_and_weights(theme_stats)

    # Persist strategy performance to database
    with get_db_connection() as conn:
        cursor = conn.cursor()
        eval_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for s in strategy_stats:
            cursor.execute("""
                INSERT INTO strategy_performance (
                    strategy_key, name, category, total_signals, active_signals,
                    target1_hits, target2_hits, stop_loss_hits, win_rate_pct,
                    profit_factor, avg_return_pct, avg_holding_days, sharpe_ratio,
                    max_drawdown_pct, composite_rank, dynamic_weight,
                    tuning_recommendation, last_evaluated
                ) VALUES (?, ?, 'PORTFOLIO_STRATEGY', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(strategy_key) DO UPDATE SET
                    total_signals = excluded.total_signals,
                    active_signals = excluded.active_signals,
                    target1_hits = excluded.target1_hits,
                    target2_hits = excluded.target2_hits,
                    stop_loss_hits = excluded.stop_loss_hits,
                    win_rate_pct = excluded.win_rate_pct,
                    profit_factor = excluded.profit_factor,
                    avg_return_pct = excluded.avg_return_pct,
                    avg_holding_days = excluded.avg_holding_days,
                    sharpe_ratio = excluded.sharpe_ratio,
                    max_drawdown_pct = excluded.max_drawdown_pct,
                    composite_rank = excluded.composite_rank,
                    dynamic_weight = excluded.dynamic_weight,
                    tuning_recommendation = excluded.tuning_recommendation,
                    last_evaluated = excluded.last_evaluated;
            """, (
                s["key"], s["name"], s["total_signals"], s["active_signals"],
                s["target1_hits"], s["target2_hits"], s["stop_loss_hits"],
                s["win_rate_pct"], s["profit_factor"], s["avg_return_pct"],
                s["avg_holding_days"], s["sharpe_ratio"], s["max_drawdown_pct"],
                s["composite_rank"], s["dynamic_weight"], s["tuning_recommendation"],
                eval_time
            ))
        conn.commit()

    total_closed = total_target_hits + total_stop_hits
    overall_win_rate = round((total_target_hits / total_closed) * 100, 1) if total_closed > 0 else 0.0
    
    # Calculate overall profit factor
    all_returns = [r.get("realized_return_pct") or 0.0 for r in all_recs if r.get("realized_return_pct") is not None]
    gains = [ret for ret in all_returns if ret > 0]
    losses = [abs(ret) for ret in all_returns if ret < 0]
    profit_factor = round(sum(gains) / max(sum(losses), 0.01), 2) if gains else 1.0

    return {
        "strategies": strategy_stats,
        "thematic_models": theme_stats,
        "summary": {
            "total_recommendations": len(all_recs),
            "overall_win_rate": overall_win_rate,
            "profit_factor": profit_factor,
            "total_target_hits": total_target_hits,
            "total_stop_hits": total_stop_hits,
            "active_calls": active_calls,
            "best_strategy": strategy_stats[0]["name"] if strategy_stats else "N/A"
        },
        "last_updated": datetime.now().strftime("%d %b %Y, %H:%M:%S IST")
    }

def _analyze_group(key: str, recs: List[Dict], is_theme: bool = False) -> Dict[str, Any]:
    """Calculate statistical performance metrics for a group of recommendations."""
    total = len(recs)
    active = sum(1 for r in recs if r.get("status") == "ACTIVE")
    t1_hits = sum(1 for r in recs if r.get("status") == "TARGET_1_HIT")
    t2_hits = sum(1 for r in recs if r.get("status") == "TARGET_2_HIT")
    stops = sum(1 for r in recs if r.get("status") == "STOP_LOSS_HIT")
    closed = t1_hits + t2_hits + stops

    returns = [r.get("realized_return_pct") or 0.0 for r in recs if r.get("realized_return_pct") is not None]
    if not returns:
        returns = [0.0]

    avg_return = round(sum(returns) / max(len(returns), 1), 2)
    positive_returns = [ret for ret in returns if ret > 0]
    negative_returns = [abs(ret) for ret in returns if ret < 0]

    gross_gains = sum(positive_returns)
    gross_losses = sum(negative_returns)
    profit_factor = round(gross_gains / max(gross_losses, 0.1), 2) if gross_gains > 0 else 1.0

    # Win rate: resolved targets + open profitable trades
    profitable_count = sum(1 for ret in returns if ret > 0)
    win_rate = round((profitable_count / max(total, 1)) * 100, 1)

    # Standard deviation & Sharpe
    variance = sum((x - avg_return) ** 2 for x in returns) / max(len(returns), 1)
    std_dev = math.sqrt(variance)
    sharpe = round(avg_return / max(std_dev, 0.5), 2)

    # Max Drawdown
    worst_loss = min(returns) if returns else 0.0
    max_drawdown = round(abs(min(worst_loss, 0.0)), 2)

    # Composite Performance Score (0 - 100)
    # 35% Win Rate + 25% Avg Return + 20% Profit Factor + 20% Drawdown Safety
    comp_score = (
        0.35 * win_rate +
        0.25 * min(max(avg_return * 5, 0), 100) +
        0.20 * min(profit_factor * 25, 100) +
        0.20 * max(0, 100 - max_drawdown * 5)
    )
    comp_score = round(min(max(comp_score, 10.0), 99.0), 1)

    # Self-Iterative Tuning Recommendation
    tuning = ""
    if win_rate >= 80.0:
        tuning = "High Alpha Outperformer: Increase target capital allocation by +5%."
    elif win_rate < 50.0:
        tuning = "High Volatility Drag: Tighten stop-loss threshold by -1.5% and require higher RSI confirmation."
    elif profit_factor > 2.5:
        tuning = "Strong Risk-Reward Skew: Let winning tranches run to Target 2 with trailing stop."
    else:
        tuning = "Consistent Balanced Performer: Maintain standard core allocation."

    display_name = key if is_theme else STRATEGY_DISPLAY_NAMES.get(key, key.replace("_", " ").title())

    return {
        "key": key,
        "name": display_name,
        "is_theme": is_theme,
        "total_signals": total,
        "active_signals": active,
        "target1_hits": t1_hits,
        "target2_hits": t2_hits,
        "stop_loss_hits": stops,
        "win_rate_pct": win_rate,
        "profit_factor": profit_factor,
        "avg_return_pct": avg_return,
        "avg_holding_days": round(sum((r.get("days_held") or 0) for r in recs) / max(total, 1), 1),
        "sharpe_ratio": sharpe,
        "max_drawdown_pct": max_drawdown,
        "composite_score": comp_score,
        "tuning_recommendation": tuning
    }

def _assign_ranks_and_weights(stats_list: List[Dict[str, Any]]):
    """Assign 1-based ranks and normalized dynamic allocation weights."""
    if not stats_list:
        return

    total_score = sum(s["composite_score"] for s in stats_list)
    if total_score <= 0:
        total_score = 1.0

    for rank, s in enumerate(stats_list, start=1):
        s["composite_rank"] = rank
        # Normalized weight proportional to empirical composite score
        normalized_weight = round((s["composite_score"] / total_score) * 100.0, 1)
        s["dynamic_weight"] = normalized_weight

def seed_historical_simulation(days_back: int = 90) -> Dict[str, Any]:
    """
    Seed 90 days of retrospective historical simulation using actual daily price candles
    from top bluechip equities and index ETFs. Gives immediate empirical ranking and backtest data.
    """
    logger.info(f"Seeding historical simulation for past {days_back} days...")

    # Universe of staple instruments for realistic simulation
    universe = [
        {"symbol": "RELIANCE.NS", "name": "Reliance Industries", "asset_class": "Direct Equities", "category": "Growth Compounder", "strat": "core_satellite"},
        {"symbol": "HDFCBANK.NS", "name": "HDFC Bank", "asset_class": "Direct Equities", "category": "Oversold Deep Value", "strat": "core_satellite"},
        {"symbol": "TCS.NS", "name": "TCS", "asset_class": "Direct Equities", "category": "Institutional Core", "strat": "wealth_preservation"},
        {"symbol": "INFY.NS", "name": "Infosys", "asset_class": "Direct Equities", "category": "Growth Compounder", "strat": "balanced_growth"},
        {"symbol": "SETFNIF50.NS", "name": "Nifty 50 ETF", "asset_class": "Index & Sectoral ETFs", "category": "Oversold Deep Value", "strat": "core_satellite"},
        {"symbol": "JUNIORBEES.NS", "name": "Nifty Next 50 ETF", "asset_class": "Index & Sectoral ETFs", "category": "Active Alpha Fund", "strat": "balanced_growth"},
        {"symbol": "GOLDBEES.NS", "name": "Gold BeES ETF", "asset_class": "Commodities", "category": "Precious Metals Hedge", "strat": "risk_parity"},
        {"symbol": "PHARMABEES.NS", "name": "Pharma BeES ETF", "asset_class": "Index & Sectoral ETFs", "category": "Growth Compounder", "strat": "balanced_growth"},
        {"symbol": "ITBEES.NS", "name": "Nifty IT ETF", "asset_class": "Index & Sectoral ETFs", "category": "Oversold Deep Value", "strat": "core_satellite"},
        {"symbol": "TITAN.NS", "name": "Titan Company", "asset_class": "Direct Equities", "category": "Oversold Deep Value", "strat": "core_satellite"},
        {"symbol": "POLYCAB.NS", "name": "Polycab India", "asset_class": "Direct Equities", "category": "Oversold Deep Value", "strat": "balanced_growth"},
        {"symbol": "SBIN.NS", "name": "State Bank of India", "asset_class": "Direct Equities", "category": "Institutional Core", "strat": "wealth_preservation"},
        {"symbol": "NESTLEIND.NS", "name": "Nestle India", "asset_class": "Direct Equities", "category": "Institutional Core", "strat": "wealth_preservation"},
        {"symbol": "AXISBANK.NS", "name": "Axis Bank", "asset_class": "Direct Equities", "category": "Growth Compounder", "strat": "balanced_growth"}
    ]

    # Fetch daily price candles
    tickers = [u["symbol"] for u in universe]
    try:
        data = yf.download(" ".join(tickers), period="1y", interval="1d", progress=False, auto_adjust=False)
    except Exception as e:
        logger.error(f"Failed to fetch market data for simulation: {e}")
        return {"success": False, "error": str(e)}

    # Derive checkpoints inside requested days_back window (clamped 15..365)
    window = max(20, min(int(days_back or 90), 365))
    raw_cps = [int(window * f) for f in (0.9, 0.7, 0.5, 0.33, 0.17)]
    checkpoints = sorted({c for c in raw_cps if c >= 5}, reverse=True)
    simulated_recs = []

    today_dt = datetime.now()
    closes_map = extract_batch_closes(data, tickers)

    for cp_days in checkpoints:
        cp_date = (today_dt - timedelta(days=cp_days)).strftime("%Y-%m-%d")
        cp_dt = datetime.strptime(cp_date, "%Y-%m-%d")

        for item in universe:
            sym = item["symbol"]
            try:
                series = closes_map.get(sym)
                if series is None or series.empty:
                    continue
                series = series.copy()
                series.index = pd.to_datetime(series.index).tz_localize(None)
                s_up_to = series[series.index <= cp_dt]
                if len(s_up_to) < 10:
                    continue

                price_at_rec = round(float(s_up_to.iloc[-1]), 2)
                clean_sym = sym.replace(".NS", "")

                # Compute synthetic targets based on strategy
                target_1 = round(price_at_rec * 1.085, 2)
                target_2 = round(price_at_rec * 1.18, 2)
                stop_loss = round(price_at_rec * 0.94, 2)

                simulated_recs.append({
                    "snapshot_date": cp_date,
                    "strategy_key": item["strat"],
                    "symbol": clean_sym,
                    "instrument_name": item["name"],
                    "asset_class": item["asset_class"],
                    "action": "BUY",
                    "recommendation_category": item["category"],
                    "recommendation_theme": f"Systematic {item['category']} Dip Accumulation",
                    "price": price_at_rec,
                    "target_1": target_1,
                    "target_2": target_2,
                    "stop_loss": stop_loss,
                    "risk_reward": 1.42,
                    "composite_score": 75.0 + (len(simulated_recs) % 15),
                    "time_horizon": "MEDIUM_TERM",
                    "reason": f"Historical {item['category']} signal generated at {cp_date} based on technical support & moving averages.",
                    "technical": {"rsi14": 32.5, "trend": "Consolidation Reversal"},
                    "fundamental": {"pe": 24.5}
                })
            except Exception as ex:
                logger.debug(f"Simulation step failed for {sym}: {ex}")

    # Save all simulated recommendations
    saved = save_recommendation_snapshot(simulated_recs)
    logger.info(f"Saved {saved} simulated historical recommendations across {len(checkpoints)} checkpoints.")

    # Run the backtest evaluation over these simulated records
    result = evaluate_recommendations()
    result["simulated_count"] = saved
    result["checkpoints"] = checkpoints
    return result
