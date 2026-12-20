"""
Flask Blueprint mounting TradebookAnalyser APIs under /api/tradebook.
All user files live strictly inside git-ignored data/tradebook/ and data/manual_prices.json.
"""

import csv
import io
import json
import os
import threading
from typing import Callable, Dict, Optional

from flask import Blueprint, Response, jsonify, request
import numpy as np
import pandas as pd

from tradebook.portfolio_analyzer import PortfolioAnalyzer
from tradebook.price_fetcher import clear_quote_cache

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(_BASE_DIR, "data")
TRADEBOOK_DIR = os.path.join(DATA_DIR, "tradebook")
MANUAL_PRICES_FILE = os.path.join(DATA_DIR, "manual_prices.json")

_ALLOWED_EXTS = {".xlsx", ".xls", ".csv"}

_lock = threading.Lock()
_analyzer: Optional[PortfolioAnalyzer] = None
_active_holdings_provider: Optional[Callable[[], Optional[str]]] = None
_on_price_override_cb: Optional[Callable[[], None]] = None

tradebook_bp = Blueprint("tradebook", __name__, url_prefix="/api/tradebook")


def configure_tradebook(
    active_holdings_provider: Optional[Callable[[], Optional[str]]] = None,
    on_price_override: Optional[Callable[[], None]] = None,
) -> None:
    global _active_holdings_provider, _on_price_override_cb
    _active_holdings_provider = active_holdings_provider
    _on_price_override_cb = on_price_override


def _safe_resolve_inside(base_dir: str, filename: str, allowed_exts=_ALLOWED_EXTS) -> Optional[str]:
    if not filename or not isinstance(filename, str) or "\x00" in filename:
        return None
    cleaned = filename.strip()
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned or cleaned in ("", "."):
        return None
    _, ext = os.path.splitext(cleaned)
    if allowed_exts and ext.lower() not in allowed_exts:
        return None
    base_real = os.path.realpath(base_dir)
    candidate = os.path.realpath(os.path.join(base_real, cleaned))
    try:
        if os.path.commonpath([base_real, candidate]) != base_real:
            return None
    except ValueError:
        return None
    return candidate


def _find_tradebook_files():
    os.makedirs(TRADEBOOK_DIR, exist_ok=True)
    book_candidates = [
        os.path.join(TRADEBOOK_DIR, "Book1.xlsx"),
        os.path.join(TRADEBOOK_DIR, "tradebook.xlsx"),
        os.path.join(TRADEBOOK_DIR, "tradebook.csv"),
    ]
    book_path = next((p for p in book_candidates if os.path.exists(p)), None)
    if not book_path:
        for fname in sorted(os.listdir(TRADEBOOK_DIR)):
            low = fname.lower()
            if low.endswith((".xlsx", ".xls", ".csv")) and "pnl" not in low and "master" not in low:
                book_path = os.path.join(TRADEBOOK_DIR, fname)
                break

    pnl_candidates = [
        os.path.join(TRADEBOOK_DIR, "PNL_Master.xlsx"),
        os.path.join(TRADEBOOK_DIR, "pnl_master.xlsx"),
    ]
    pnl_path = next((p for p in pnl_candidates if os.path.exists(p)), None)
    return book_path, pnl_path


def _sanitize(obj):
    if isinstance(obj, dict):
        return {k: _sanitize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize(v) for v in obj]
    if isinstance(obj, (float, np.floating)):
        return None if (np.isnan(obj) or np.isinf(obj)) else float(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    return obj


def load_manual_prices() -> Dict[str, float]:
    if os.path.exists(MANUAL_PRICES_FILE):
        try:
            with open(MANUAL_PRICES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {str(k).strip().upper(): float(v) for k, v in data.items() if float(v) > 0}
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass
    return {}


def _save_manual_prices(prices: Dict[str, float]) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(MANUAL_PRICES_FILE, "w", encoding="utf-8") as f:
        json.dump(prices, f, indent=2, sort_keys=True)


def invalidate_tradebook_analyzer() -> None:
    global _analyzer
    with _lock:
        _analyzer = None


def get_tradebook_analyzer(force_refresh: bool = False) -> Optional[PortfolioAnalyzer]:
    global _analyzer
    with _lock:
        if _analyzer is not None and not force_refresh:
            return _analyzer
        book_path, pnl_path = _find_tradebook_files()
        if not book_path:
            _analyzer = None
            return None
        holdings_csv = _active_holdings_provider() if _active_holdings_provider else None
        a = PortfolioAnalyzer(
            file_path=book_path,
            pnl_master_path=pnl_path,
            holdings_csv_path=holdings_csv,
            manual_prices_path=MANUAL_PRICES_FILE,
            use_historical_prices=True,
            use_cache=not force_refresh,
        )
        a.calculate_holdings()
        a.fetch_prices()
        _analyzer = a
        return _analyzer


def _require_analyzer():
    a = get_tradebook_analyzer()
    if a is None:
        return None, (jsonify({
            "success": False,
            "configured": False,
            "error": "No tradebook uploaded yet. Upload Book1.xlsx (and optional PNL_Master.xlsx) in the Performance & Ledger tab.",
        }), 404)
    return a, None


def _csv_response(filename: str, df: pd.DataFrame) -> Response:
    buf = io.StringIO()
    df.to_csv(buf, index=False, quoting=csv.QUOTE_MINIMAL)
    return Response(
        buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@tradebook_bp.route("/status", methods=["GET"])
def status():
    book_path, pnl_path = _find_tradebook_files()
    holdings_csv = _active_holdings_provider() if _active_holdings_provider else None
    return jsonify({
        "success": True,
        "configured": book_path is not None,
        "tradebook_file": os.path.basename(book_path) if book_path else None,
        "pnl_master_file": os.path.basename(pnl_path) if pnl_path else None,
        "holdings_csv_linked": bool(holdings_csv and os.path.exists(holdings_csv)),
        "manual_overrides_count": len(load_manual_prices()),
    })


@tradebook_bp.route("/upload", methods=["POST"])
def upload_tradebook():
    """Upload a tradebook (.xlsx/.xls/.csv) or PNL_Master.xlsx into git-ignored data/tradebook/."""
    if "file" not in request.files:
        return jsonify({"success": False, "error": "No file attached"}), 400
    f = request.files["file"]
    kind = (request.form.get("kind") or "tradebook").strip().lower()
    if not f or not f.filename:
        return jsonify({"success": False, "error": "Empty filename"}), 400

    os.makedirs(TRADEBOOK_DIR, exist_ok=True)
    target_name = "PNL_Master.xlsx" if kind == "pnl_master" else (
        "Book1.xlsx" if f.filename.lower().endswith((".xlsx", ".xls")) else "tradebook.csv"
    )
    target_path = _safe_resolve_inside(TRADEBOOK_DIR, target_name)
    if not target_path:
        return jsonify({"success": False, "error": "Invalid file type or name"}), 400

    orig_ext = os.path.splitext(os.path.basename(f.filename))[1].lower()
    if orig_ext not in _ALLOWED_EXTS:
        return jsonify({"success": False, "error": "Only .xlsx, .xls, and .csv files are allowed"}), 400

    f.save(target_path)
    invalidate_tradebook_analyzer()
    try:
        a = get_tradebook_analyzer(force_refresh=True)
        if a is None:
            return jsonify({"success": True, "configured": False, "message": f"Saved {target_name}."})
        metrics = a.get_all_metrics()
        return jsonify({
            "success": True,
            "configured": True,
            "message": f"Uploaded {target_name} and analyzed {metrics.total_trades} trades.",
            "data": _sanitize(metrics.__dict__),
        })
    except Exception as e:
        return jsonify({"success": False, "error": f"Uploaded file could not be parsed: {e}"}), 400


@tradebook_bp.route("/metrics", methods=["GET"])
def metrics():
    a, err = _require_analyzer()
    if err:
        return err
    try:
        return jsonify({"success": True, "data": _sanitize(a.get_all_metrics().__dict__)})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@tradebook_bp.route("/holdings", methods=["GET"])
def holdings():
    a, err = _require_analyzer()
    if err:
        return err
    try:
        return jsonify({"success": True, "data": _sanitize(a.get_holdings_summary().to_dict("records"))})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@tradebook_bp.route("/rolling-returns", methods=["GET"])
def rolling_returns():
    a, err = _require_analyzer()
    if err:
        return err
    try:
        return jsonify({"success": True, "data": _sanitize(a.calculate_rolling_returns())})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@tradebook_bp.route("/portfolio-value", methods=["GET"])
def portfolio_value():
    a, err = _require_analyzer()
    if err:
        return err
    try:
        if a.daily_portfolio_value.empty:
            a.calculate_daily_portfolio_value()
        df = a.daily_portfolio_value.reset_index()
        df["Date"] = df["Date"].dt.strftime("%Y-%m-%d")
        return jsonify({
            "success": True,
            "using_historical_prices": a.using_historical_prices,
            "data": _sanitize(df.where(pd.notnull(df), None).to_dict("records")),
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@tradebook_bp.route("/cagr", methods=["GET"])
def cagr():
    a, err = _require_analyzer()
    if err:
        return err
    try:
        start_date = request.args.get("start")
        end_date = request.args.get("end")
        val = a.calculate_cagr(start_date, end_date)
        return jsonify({"success": True, "data": {"cagr": round(val, 2), "start_date": start_date, "end_date": end_date}})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@tradebook_bp.route("/trades-by-symbol", methods=["GET"])
def trades_by_symbol():
    a, err = _require_analyzer()
    if err:
        return err
    try:
        return jsonify({"success": True, "data": _sanitize(a.get_symbol_summary().to_dict("records"))})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@tradebook_bp.route("/closed-trades", methods=["GET"])
def closed_trades():
    a, err = _require_analyzer()
    if err:
        return err
    try:
        limit = max(1, min(request.args.get("limit", default=200, type=int) or 200, 1000))
        sorted_trades = sorted(a.closed_trades, key=lambda t: t["sell_date"], reverse=True)[:limit]
        out = []
        for t in sorted_trades:
            entry = dict(t)
            entry["buy_date"] = entry["buy_date"].strftime("%Y-%m-%d") if hasattr(entry["buy_date"], "strftime") else str(entry["buy_date"])
            entry["sell_date"] = entry["sell_date"].strftime("%Y-%m-%d") if hasattr(entry["sell_date"], "strftime") else str(entry["sell_date"])
            entry["buy_price"] = round(float(entry["buy_price"]), 2)
            entry["sell_price"] = round(float(entry["sell_price"]), 2)
            entry["pnl"] = round(float(entry["pnl"]), 2)
            entry["pnl_pct"] = round(float(entry["pnl_pct"]), 2)
            out.append(entry)
        return jsonify({"success": True, "total_count": len(a.closed_trades), "data": _sanitize(out)})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@tradebook_bp.route("/validation", methods=["GET"])
def validation():
    a, err = _require_analyzer()
    if err:
        return err
    try:
        v = a.validate_against_holdings()
        if v is None:
            return jsonify({
                "success": True,
                "data": {"status": "UNAVAILABLE", "is_valid": True, "message": "No active holdings CSV linked.", "details": []},
            })
        return jsonify({
            "success": True,
            "data": _sanitize({
                "status": "VALIDATED" if v.is_valid else "MISMATCH",
                "is_valid": v.is_valid,
                "total_symbols_expected": v.total_symbols_expected,
                "total_symbols_found": v.total_symbols_found,
                "matching_symbols": v.matching_symbols,
                "missing_in_tradebook": v.missing_in_tradebook,
                "extra_in_tradebook": v.extra_in_tradebook,
                "quantity_mismatches": v.quantity_mismatches,
                "total_quantity_error_pct": v.total_quantity_error_pct,
                "total_value_error_pct": v.total_value_error_pct,
                "details": v.details,
            }),
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@tradebook_bp.route("/data-gaps", methods=["GET"])
def data_gaps():
    a, err = _require_analyzer()
    if err:
        return err
    try:
        return jsonify({"success": True, "data": _sanitize(a.get_data_gaps())})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@tradebook_bp.route("/manual-prices", methods=["GET"])
def get_manual_prices():
    return jsonify({"success": True, "data": load_manual_prices()})


@tradebook_bp.route("/manual-prices", methods=["POST"])
def set_manual_price():
    try:
        data = request.get_json(silent=True) or {}
        symbol = str(data.get("symbol", "")).strip().upper()
        price = float(data.get("price", 0))
        if not symbol or not np.isfinite(price) or price <= 0:
            return jsonify({"success": False, "error": "Invalid symbol or price"}), 400
        prices = load_manual_prices()
        prices[symbol] = round(price, 4)
        _save_manual_prices(prices)
        invalidate_tradebook_analyzer()
        if _on_price_override_cb:
            _on_price_override_cb()
        return jsonify({"success": True, "message": f"Price for {symbol} set to ₹{price:.2f}"})
    except (ValueError, TypeError):
        return jsonify({"success": False, "error": "Invalid symbol or price"}), 400


@tradebook_bp.route("/manual-prices/<symbol>", methods=["DELETE"])
def delete_manual_price(symbol: str):
    sym = symbol.strip().upper()
    prices = load_manual_prices()
    if sym not in prices:
        return jsonify({"success": False, "error": f"{sym} not found"}), 404
    del prices[sym]
    _save_manual_prices(prices)
    invalidate_tradebook_analyzer()
    if _on_price_override_cb:
        _on_price_override_cb()
    return jsonify({"success": True, "message": f"Removed manual price for {sym}"})


@tradebook_bp.route("/failed-symbols", methods=["GET"])
def failed_symbols():
    a, err = _require_analyzer()
    if err:
        return err
    fallback = sorted(
        sym for sym in a.holdings
        if a.price_sources.get(sym) == "last_trade" or a.current_prices.get(sym, 0) <= 0
    )
    return jsonify({"success": True, "data": fallback})


@tradebook_bp.route("/refresh", methods=["POST"])
def refresh():
    clear_quote_cache()
    invalidate_tradebook_analyzer()
    a, err = _require_analyzer()
    if err:
        return err
    return jsonify({"success": True, "message": "Tradebook quotes refreshed", "data": _sanitize(a.get_all_metrics().__dict__)})


@tradebook_bp.route("/export/holdings.csv", methods=["GET"])
def export_holdings():
    a, err = _require_analyzer()
    if err:
        return err
    return _csv_response("tradebook_holdings.csv", a.get_holdings_summary())


@tradebook_bp.route("/export/closed-trades.csv", methods=["GET"])
def export_closed_trades():
    a, err = _require_analyzer()
    if err:
        return err
    rows = [
        {
            **t,
            "buy_date": t["buy_date"].strftime("%Y-%m-%d") if hasattr(t["buy_date"], "strftime") else str(t["buy_date"]),
            "sell_date": t["sell_date"].strftime("%Y-%m-%d") if hasattr(t["sell_date"], "strftime") else str(t["sell_date"]),
        }
        for t in sorted(a.closed_trades, key=lambda x: x["sell_date"], reverse=True)
    ]
    return _csv_response("closed_trades.csv", pd.DataFrame(rows))


@tradebook_bp.route("/export/symbols.csv", methods=["GET"])
def export_symbols():
    a, err = _require_analyzer()
    if err:
        return err
    return _csv_response("symbol_summary.csv", a.get_symbol_summary())
