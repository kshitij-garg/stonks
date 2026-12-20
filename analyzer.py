import time
import threading
import requests
import math
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

logger = logging.getLogger("analyzer")

_MAX_CACHE_ENTRIES = 256


class MarketAnalyzer:
    def __init__(self, max_workers: int = 6):
        self.session = requests.Session()
        self._cache_lock = threading.Lock()
        self._crumb_lock = threading.Lock()
        self.max_workers = max_workers
        self.crumb = None
        self.crumb_expiry = 0
        self.crumb_fail_until = 0
        self.cache = {}
        self.cache_ttl = 300  # 5 minutes cache
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }

    def clear_cache(self):
        with self._cache_lock:
            self.cache.clear()

    def _cache_get(self, key, ttl):
        with self._cache_lock:
            entry = self.cache.get(key)
            if entry and (time.time() - entry["time"] < ttl):
                return entry["data"]
        return None

    def _cache_set(self, key, data):
        with self._cache_lock:
            if len(self.cache) >= _MAX_CACHE_ENTRIES:
                oldest_key = min(self.cache, key=lambda k: self.cache[k]["time"])
                self.cache.pop(oldest_key, None)
            self.cache[key] = {"data": data, "time": time.time()}

    def _get_crumb(self):
        with self._crumb_lock:
            now = time.time()
            if self.crumb and now < self.crumb_expiry:
                return self.crumb
            if now < self.crumb_fail_until:
                return None
            try:
                self.session.get("https://fc.yahoo.com", headers=self.headers, timeout=5)
                r = self.session.get("https://query2.finance.yahoo.com/v1/test/getcrumb", headers=self.headers, timeout=5)
                if r.status_code == 200 and r.text:
                    self.crumb = r.text.strip()
                    self.crumb_expiry = now + 1800  # 30 mins
                    return self.crumb
            except Exception as e:
                logger.warning(f"Failed to fetch crumb: {e}")
            self.crumb_fail_until = now + 120  # 2 min negative cache
            return None

    def fetch_technical_data(self, ticker):
        cache_key = f"tech_{ticker}"
        cached = self._cache_get(cache_key, self.cache_ttl)
        if cached is not None:
            return cached

        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=1y&interval=1d"
        try:
            r = requests.get(url, headers=self.headers, timeout=8)
            if r.status_code != 200:
                return None
            res = r.json()
            if not res.get("chart", {}).get("result"):
                return None
            data = res["chart"]["result"][0]
            meta = data.get("meta", {})
            quotes = data.get("indicators", {}).get("quote", [{}])[0]

            # Align OHLC bars together so missing candles never misalign highs/lows/closes
            raw_closes = quotes.get("close", [])
            raw_highs = quotes.get("high", [])
            raw_lows = quotes.get("low", [])
            closes, highs, lows = [], [], []
            for h, l, c in zip(raw_highs, raw_lows, raw_closes):
                if c is None:
                    continue
                closes.append(float(c))
                highs.append(float(h) if h is not None else float(c))
                lows.append(float(l) if l is not None else float(c))

            if not closes:
                return None

            current_price = float(meta.get("regularMarketPrice") or closes[-1])
            prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
            day_chg_pct = None
            if len(closes) >= 2 and closes[-2] > 0:
                day_chg_pct = round(((current_price - closes[-2]) / closes[-2]) * 100.0, 2)
            elif prev_close and float(prev_close) > 0:
                day_chg_pct = round(((current_price - float(prev_close)) / float(prev_close)) * 100.0, 2)

            sma20 = sum(closes[-20:]) / 20 if len(closes) >= 20 else current_price
            sma50 = sum(closes[-50:]) / 50 if len(closes) >= 50 else current_price
            sma200 = sum(closes[-200:]) / 200 if len(closes) >= 200 else None

            # Wilder's RSI-14 smoothing
            if len(closes) >= 15:
                deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
                gains = [max(d, 0.0) for d in deltas]
                losses = [max(-d, 0.0) for d in deltas]
                avg_gain = sum(gains[:14]) / 14.0
                avg_loss = sum(losses[:14]) / 14.0
                for g, lo in zip(gains[14:], losses[14:]):
                    avg_gain = (avg_gain * 13.0 + g) / 14.0
                    avg_loss = (avg_loss * 13.0 + lo) / 14.0
                rs = (avg_gain / avg_loss) if avg_loss > 0 else 999.0
                rsi = 100.0 - (100.0 / (1.0 + rs))
            else:
                rsi = 50.0

            # 52w High / Low
            w52_high = float(meta.get("fiftyTwoWeekHigh") or (max(highs[-252:]) if highs else current_price))
            w52_low = float(meta.get("fiftyTwoWeekLow") or (min(lows[-252:]) if lows else current_price))
            pct_from_high = ((current_price - w52_high) / w52_high * 100.0) if w52_high else 0.0
            pct_from_low = ((current_price - w52_low) / w52_low * 100.0) if w52_low else 0.0

            # MACD (12, 26, 9) computed over the full available close series
            def ema_series(values, period):
                k = 2.0 / (period + 1.0)
                ema = values[0]
                out = [ema]
                for val in values[1:]:
                    ema = val * k + ema * (1.0 - k)
                    out.append(ema)
                return out

            if len(closes) >= 26:
                ema12_s = ema_series(closes, 12)
                ema26_s = ema_series(closes, 26)
                macd_line_s = [a - b for a, b in zip(ema12_s, ema26_s)]
                sig_s = ema_series(macd_line_s, 9)
                macd = macd_line_s[-1]
                macd_signal = sig_s[-1]
                macd_hist = macd - macd_signal
            else:
                macd, macd_signal, macd_hist = 0.0, 0.0, 0.0

            support = min(lows[-20:]) if len(lows) >= 20 else min(lows)
            resistance = max(highs[-20:]) if len(highs) >= 20 else max(highs)

            if sma200 and current_price > sma50 > sma200:
                trend = "Strong Bullish"
            elif current_price > sma20:
                trend = "Bullish Uptrend"
            elif sma200 and current_price < sma200:
                trend = "Bearish Breakdown"
            else:
                trend = "Consolidation / Pullback"

            result = {
                "current_price": round(current_price, 2),
                "day_chg_pct": day_chg_pct,
                "sma20": round(sma20, 2),
                "sma50": round(sma50, 2),
                "sma200": round(sma200, 2) if sma200 else None,
                "rsi14": round(rsi, 1),
                "macd": round(macd, 2),
                "macd_signal": round(macd_signal, 2),
                "macd_hist": round(macd_hist, 2),
                "w52_high": round(w52_high, 2),
                "w52_low": round(w52_low, 2),
                "pct_from_high": round(pct_from_high, 1),
                "pct_from_low": round(pct_from_low, 1),
                "support": round(support, 2),
                "resistance": round(resistance, 2),
                "trend": trend,
            }
            self._cache_set(cache_key, result)
            return result
        except Exception as e:
            logger.warning(f"Error fetching technical data for {ticker}: {e}")
            return None

    def fetch_fundamental_data(self, ticker):
        cache_key = f"fund_{ticker}"
        cached = self._cache_get(cache_key, self.cache_ttl)
        if cached is not None:
            return cached

        crumb = self._get_crumb()
        crumb_param = f"&crumb={crumb}" if crumb else ""
        url = f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{ticker}?modules=defaultKeyStatistics,financialData,summaryDetail,recommendationTrend{crumb_param}"
        try:
            r = self.session.get(url, headers=self.headers, timeout=8)
            if r.status_code != 200:
                return None
            res = r.json()
            if not res.get("quoteSummary", {}).get("result"):
                return None
            raw = res["quoteSummary"]["result"][0]
            fin = raw.get("financialData", {})
            sum_det = raw.get("summaryDetail", {})
            stats = raw.get("defaultKeyStatistics", {})
            
            pe = sum_det.get("trailingPE", {}).get("raw")
            fwd_pe = sum_det.get("forwardPE", {}).get("raw")
            market_cap = sum_det.get("marketCap", {}).get("raw")
            market_cap_fmt = sum_det.get("marketCap", {}).get("fmt", "N/A")
            profit_margins = fin.get("profitMargins", {}).get("raw")
            gross_margins = fin.get("grossMargins", {}).get("raw")
            roe = fin.get("returnOnEquity", {}).get("raw")
            debt_to_equity = fin.get("debtToEquity", {}).get("raw")
            
            # Analyst targets
            rec_key = fin.get("recommendationKey", "hold")
            num_analysts = fin.get("numberOfAnalystOpinions", {}).get("raw", 0)
            target_mean = fin.get("targetMeanPrice", {}).get("raw")
            target_high = fin.get("targetHighPrice", {}).get("raw")
            target_low = fin.get("targetLowPrice", {}).get("raw")

            result = {
                "pe": round(pe, 1) if pe else None,
                "forward_pe": round(fwd_pe, 1) if fwd_pe else None,
                "market_cap": market_cap,
                "market_cap_fmt": market_cap_fmt,
                "profit_margins_pct": round(profit_margins * 100, 1) if profit_margins else None,
                "gross_margins_pct": round(gross_margins * 100, 1) if gross_margins else None,
                "roe_pct": round(roe * 100, 1) if roe else None,
                "debt_to_equity": round(debt_to_equity, 1) if debt_to_equity else None,
                "recommendation_key": rec_key,
                "num_analysts": num_analysts,
                "target_mean": round(target_mean, 2) if target_mean else None,
                "target_high": round(target_high, 2) if target_high else None,
                "target_low": round(target_low, 2) if target_low else None,
            }
            self._cache_set(cache_key, result)
            return result
        except Exception as e:
            logger.warning(f"Error fetching fundamentals for {ticker}: {e}")
            return None

    def fetch_mf_data(self, fund_name, expected_ltp=None):
        cache_key = f"mf_{fund_name}_{expected_ltp}"
        cached = self._cache_get(cache_key, 3600)
        if cached is not None:
            return cached

        try:
            # Query AMFI open API with clean search terms
            search_query = fund_name.replace("Fund", "").replace("Direct", "").replace("Growth", "").replace("Option", "").replace("-", " ").strip()
            words = [w.strip() for w in search_query.split() if len(w.strip()) > 2]
            query_term = " ".join(words[:3]) if words else fund_name
            url = f"https://api.mfapi.in/mf/search?q={requests.utils.quote(query_term)}"

            r = requests.get(url, timeout=2.5)
            if r.status_code != 200:
                return self._fallback_mf_data(fund_name, expected_ltp, cache_key)
            results = r.json()
            if not results:
                return self._fallback_mf_data(fund_name, expected_ltp, cache_key)
                
            # Filter candidates having key words
            filter_words = [w.lower() for w in words if w.lower() not in ['fund', 'plan', 'growth', 'scheme', 'option', '-']]
            candidates = [x for x in results if all(w in x.get('schemeName', '').lower() for w in filter_words)]
            if not candidates:
                candidates = results

            # Prioritize Direct Plan Growth
            direct_growth = [x for x in candidates if "direct" in x.get("schemeName", "").lower() and "growth" in x.get("schemeName", "").lower()]
            eval_list = direct_growth if direct_growth else candidates

            best_candidate = eval_list[0]
            best_nav = expected_ltp
            best_date = None
            best_meta = {}

            # Fast evaluation: check at most 2 schemes with a short timeout
            eval_subset = eval_list[:2]
            best_diff = 999999
            for c in eval_subset:
                sc = c.get("schemeCode")
                if not sc:
                    continue
                try:
                    d_res = requests.get(f"https://api.mfapi.in/mf/{sc}", timeout=2.0)
                    if d_res.status_code == 200:
                        d_data = d_res.json()
                        nav_data = d_data.get("data", [])
                        if nav_data:
                            nav_val = float(nav_data[0]["nav"])
                            diff = abs(nav_val - expected_ltp) if expected_ltp else 0
                            if diff < best_diff:
                                best_diff = diff
                                best_candidate = c
                                best_nav = nav_val
                                best_date = nav_data[0]["date"]
                                best_meta = d_data.get("meta", {})
                                if expected_ltp and diff < 1.0:
                                    break
                except Exception:
                    continue

            result = {
                "scheme_code": best_candidate.get("schemeCode"),
                "scheme_name": best_meta.get("scheme_name") or best_candidate.get("schemeName") or fund_name,
                "scheme_category": best_meta.get("scheme_category", "Mutual Fund"),
                "fund_house": best_meta.get("fund_house", ""),
                "latest_nav": best_nav if best_nav is not None else expected_ltp,
                "nav_date": best_date
            }
            self._cache_set(cache_key, result)
            return result
        except Exception as e:
            logger.info(f"Using statement LTP for MF '{fund_name}' (lookup note: {e})")
            return self._fallback_mf_data(fund_name, expected_ltp, cache_key)

    def _fallback_mf_data(self, fund_name, expected_ltp, cache_key):
        result = {
            "scheme_code": None,
            "scheme_name": fund_name,
            "scheme_category": "Mutual Fund",
            "fund_house": fund_name.split()[0] if fund_name else "",
            "latest_nav": expected_ltp,
            "nav_date": datetime.now().strftime("%d-%m-%Y"),
        }
        self._cache_set(cache_key, result)
        return result

    def calculate_scores_and_recommendation(self, holding, tech_data, fund_data):
        current_price = holding.get("ltp", 0.0)
        if tech_data and tech_data.get("current_price"):
            current_price = tech_data["current_price"]

        # 1. Technical Score (0 to 100)
        tech_score = 50.0
        if tech_data:
            rsi = tech_data.get("rsi14", 50)
            # RSI score: Oversold (<35) is bullish buying opportunity in quality assets
            if rsi <= 20:
                tech_score += 25 # Deeply oversold
            elif rsi <= 35:
                tech_score += 15
            elif rsi >= 75:
                tech_score -= 20 # Overbought
            elif rsi >= 65:
                tech_score -= 5
                
            # Moving averages score
            sma20 = tech_data.get("sma20")
            sma50 = tech_data.get("sma50")
            sma200 = tech_data.get("sma200")
            
            if sma200:
                if current_price > sma200:
                    tech_score += 15 # Long term bull
                else:
                    tech_score -= 15
            if sma50 and current_price > sma50:
                tech_score += 10
            if sma20 and current_price > sma20:
                tech_score += 5
                
            # Support proximity: buying near support is lower risk
            support = tech_data.get("support", current_price)
            if current_price > 0 and (current_price - support) / current_price < 0.03:
                tech_score += 10
                
            tech_score = max(10, min(95, tech_score))
        
        # 2. Fundamental Score (0 to 100)
        fund_score = 50.0
        if fund_data:
            rec = str(fund_data.get("recommendation_key", "")).lower()
            if "strong_buy" in rec:
                fund_score += 25
            elif "buy" in rec:
                fund_score += 15
            elif "sell" in rec:
                fund_score -= 20
                
            num_analysts = fund_data.get("num_analysts", 0)
            if num_analysts >= 20:
                fund_score += 10 # Strong institutional coverage
                
            pe = fund_data.get("pe")
            fwd_pe = fund_data.get("forward_pe")
            if pe and fwd_pe and fwd_pe < pe:
                fund_score += 10 # Earnings growth expected
            if pe and pe < 20:
                fund_score += 10 # Value discount
            elif pe and pe > 80:
                fund_score -= 10 # Rich valuation
                
            margins = fund_data.get("profit_margins_pct")
            if margins and margins > 15:
                fund_score += 10 # High profitability
                
            fund_score = max(10, min(95, fund_score))
        elif holding.get("is_etf"):
            fund_score = 70.0 # ETFs carry lower single-stock idiosyncratic risk
        elif holding.get("is_mf"):
            fund_score = 65.0

        # Composite Score
        if fund_data and tech_data:
            composite_score = round(0.55 * fund_score + 0.45 * tech_score, 1)
        elif tech_data:
            composite_score = round(tech_score, 1)
        else:
            composite_score = 60.0

        # Consensus upside
        target_mean = None
        upside_pct = None
        if fund_data and fund_data.get("target_mean"):
            target_mean = fund_data["target_mean"]
            if current_price > 0:
                upside_pct = round(((target_mean - current_price) / current_price) * 100, 1)
                
        # Calculate Price Targets & Stop Loss
        # Target 1: Swing Resistance or +10%
        if tech_data and tech_data.get("resistance") and tech_data["resistance"] > current_price:
            t1 = tech_data["resistance"]
        else:
            t1 = round(current_price * 1.08, 2)
            
        # Target 2: Fundamental target or +20%
        if target_mean and target_mean > current_price:
            t2 = target_mean
        else:
            t2 = round(current_price * 1.20, 2)
            
        # Stop Loss: Support or -6%
        if tech_data and tech_data.get("support") and tech_data["support"] < current_price:
            sl = round(tech_data["support"] * 0.98, 2)
        else:
            sl = round(current_price * 0.94, 2)
            
        risk = max(0.01, current_price - sl)
        reward = max(0.01, t1 - current_price)
        rr_ratio = round(reward / risk, 1)

        # Recommendation determination
        if holding.get("asset_class") == "Arbitrage / Cash":
            recommendation = "HOLD / BUFFER"
            action_badge = "neutral"
            reason = "Liquid debt surrogate providing capital preservation and dry powder for market dips."
        elif composite_score >= 75 or (upside_pct is not None and upside_pct >= 25 and composite_score >= 60):
            recommendation = "STRONG BUY"
            action_badge = "success"
            upside_txt = f" and strong analyst upside ({upside_pct}%)" if upside_pct is not None else ""
            reason = f"High conviction score ({composite_score}/100) with favorable risk-reward ({rr_ratio}:1){upside_txt}."
        elif composite_score >= 60 or (tech_data and tech_data.get("rsi14", 50) < 30):
            recommendation = "ACCUMULATE"
            action_badge = "info"
            reason = f"Oversold pullback or solid fundamental backing ({composite_score}/100). Ideal accumulation zone near support ₹{sl}."
        elif composite_score <= 35:
            recommendation = "TRIM / REBALANCE"
            action_badge = "warning"
            reason = f"Weak momentum and stretched valuation. Consider trimming to reallocate to higher-conviction assets."
        else:
            recommendation = "HOLD"
            action_badge = "secondary"
            reason = "Consolidating within normal bounds. Maintain position and track trend."

        # Recommendation Category and Investment Theme
        instrument_name = (holding.get("instrument") or "").upper()
        ac = holding.get("asset_class", "")
        rsi_val = tech_data.get("rsi14", 50) if tech_data else 50
        
        if ac == "Arbitrage / Cash":
            rec_category = "Tactical Cash Reserve"
            rec_theme = "Capital Preservation and Dry Powder"
        elif "GOLD" in instrument_name or "SILVER" in instrument_name or ac == "Commodities":
            rec_category = "Precious Metals Hedge"
            rec_theme = "Inflation and Geopolitical Hedge"
        elif rsi_val <= 32 or (tech_data and tech_data.get("pct_from_high", 0) < -15 and composite_score >= 60):
            rec_category = "Oversold Deep Value"
            rec_theme = "High-Conviction Dip Accumulation"
        elif recommendation == "STRONG BUY" or (upside_pct and upside_pct >= 20):
            rec_category = "Growth Compounder"
            rec_theme = "High Upside and Strong Fundamentals"
        elif holding.get("sub_class") in ["Large Cap", "Index ETF"] or "NIFTY" in instrument_name:
            rec_category = "Institutional Core"
            rec_theme = "Market Beta and Bluechip Foundation"
        elif holding.get("is_mf"):
            rec_category = "Active Alpha Fund"
            rec_theme = "Managed Multi-Cap Alpha"
        else:
            rec_category = "Strategic Satellite"
            rec_theme = "Selective Mid/Small Cap Exposure"

        return {
            "tech_score": round(tech_score, 1) if tech_data else None,
            "fund_score": round(fund_score, 1) if fund_data else None,
            "composite_score": composite_score,
            "recommendation": recommendation,
            "recommendation_category": rec_category,
            "recommendation_theme": rec_theme,
            "action_badge": action_badge,
            "reason": reason,
            "target_1": t1,
            "target_2": t2,
            "stop_loss": sl,
            "risk_reward": rr_ratio,
            "upside_pct": upside_pct
        }

    def _enrich_single(self, raw_holding, manual_prices=None):
        h = dict(raw_holding)
        ticker = h.get("ticker")
        clean_sym = (ticker or h.get("instrument", "")).replace(".NS", "").replace(".BO", "").strip().upper()
        manual_override = manual_prices.get(clean_sym) if manual_prices else None

        tech_data = self.fetch_technical_data(ticker) if ticker else None
        fund_data = self.fetch_fundamental_data(ticker) if (ticker and h.get("is_equity")) else None

        mf_info = None
        live_price = None
        if manual_override and manual_override > 0:
            live_price = float(manual_override)
            if tech_data:
                tech_data = {**tech_data, "current_price": round(live_price, 2)}
        elif h.get("is_mf") and not ticker:
            mf_info = self.fetch_mf_data(h.get("instrument", ""), h.get("ltp"))
            if mf_info and mf_info.get("latest_nav"):
                live_price = float(mf_info["latest_nav"])
        elif tech_data and tech_data.get("current_price"):
            live_price = float(tech_data["current_price"])
            if tech_data.get("day_chg_pct") is not None:
                h["day_chg"] = tech_data["day_chg_pct"]

        if live_price is not None and live_price > 0:
            h["live_price"] = round(live_price, 2)
            h["current_value"] = round(h["quantity"] * live_price, 2)
            h["pnl"] = round(h["current_value"] - h["invested"], 2)
            h["net_chg"] = round(((h["current_value"] - h["invested"]) / h["invested"] * 100.0), 2) if h["invested"] > 0 else 0.0
        else:
            h["live_price"] = h.get("ltp", 0.0)

        analysis = self.calculate_scores_and_recommendation(h, tech_data, fund_data)
        return {
            **h,
            "technical": tech_data,
            "fundamental": fund_data,
            "mf_info": mf_info,
            "analysis": analysis,
        }

    def analyze_portfolio(self, holdings, manual_prices=None):
        """Enrich all holdings concurrently (ThreadPoolExecutor) without mutating caller dicts."""
        if not holdings:
            return []
        enriched = [None] * len(holdings)
        workers = min(self.max_workers, len(holdings))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_map = {
                executor.submit(self._enrich_single, h, manual_prices): idx
                for idx, h in enumerate(holdings)
            }
            for fut in as_completed(future_map):
                idx = future_map[fut]
                try:
                    enriched[idx] = fut.result()
                except Exception as e:
                    raw = dict(holdings[idx])
                    raw["live_price"] = raw.get("ltp", 0.0)
                    logger.warning(f"Failed enriching {raw.get('instrument')}: {e}")
                    enriched[idx] = {
                        **raw,
                        "technical": None,
                        "fundamental": None,
                        "mf_info": None,
                        "analysis": self.calculate_scores_and_recommendation(raw, None, None),
                    }
        return enriched
