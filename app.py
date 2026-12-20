import os
import json
import logging
import threading
from datetime import datetime
from typing import Optional

from flask import Flask, request, jsonify, send_from_directory, Response

from csv_parser import parse_holdings_csv
from analyzer import MarketAnalyzer
from market_providers import get_provider_status, load_dotenv_file
from rebalancer import PortfolioRebalancer, STRATEGIES
import recommender
import backtester
from tradebook.routes import (
    configure_tradebook,
    load_manual_prices,
    tradebook_bp,
)

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s: %(message)s")
logger = logging.getLogger("QuantRebalance")

app = Flask(__name__, static_folder="static", static_url_path="")

# File paths (all user data strictly quarantined inside git-ignored paths)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv_file(os.path.join(BASE_DIR, ".env"))
DATA_DIR = os.path.join(BASE_DIR, "data")
UPLOADS_DIR = os.path.join(DATA_DIR, "uploads")
os.makedirs(UPLOADS_DIR, exist_ok=True)
SAMPLE_HOLDINGS_FILE = os.path.join(DATA_DIR, "sample_holdings.csv")
USER_HOLDINGS_FILE = os.path.join(DATA_DIR, "user_holdings.csv")

analyzer = MarketAnalyzer()
rebalancer = PortfolioRebalancer()

_portfolio_lock = threading.Lock()
cached_portfolio = {
    "raw_holdings": [],
    "enriched_holdings": [],
    "metrics": {},
    "last_synced": None,
    "is_user_data": False,
    "active_filename": "sample_holdings.csv",
    "active_display_name": "Sample Benchmark Portfolio",
    "active_path": None,
}


def safe_resolve_inside(base_dir: str, filename: str, allowed_exts=(".csv",)) -> Optional[str]:
    """Safely resolve a single filename strictly inside base_dir, rejecting any path separators or '..'."""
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


def _get_active_csv_path() -> Optional[str]:
    with _portfolio_lock:
        active = cached_portfolio.get("active_path")
    if active and os.path.exists(active):
        return active
    if os.path.exists(USER_HOLDINGS_FILE):
        return USER_HOLDINGS_FILE
    if os.path.exists(SAMPLE_HOLDINGS_FILE):
        return SAMPLE_HOLDINGS_FILE
    return None


def _invalidate_live_analyzer_cache() -> None:
    analyzer.clear_cache()
    with _portfolio_lock:
        cached_portfolio["enriched_holdings"] = []


configure_tradebook(
    active_holdings_provider=_get_active_csv_path,
    on_price_override=_invalidate_live_analyzer_cache,
)
app.register_blueprint(tradebook_bp)


def get_available_files():
    """Return metadata for available holdings CSV statements."""
    files = []
    active_name = cached_portfolio.get("active_filename")

    if os.path.exists(SAMPLE_HOLDINGS_FILE):
        stat = os.stat(SAMPLE_HOLDINGS_FILE)
        files.append({
            "id": "sample_holdings.csv",
            "filename": "sample_holdings.csv",
            "display_name": "Sample Benchmark Portfolio (22 Synthetic Assets)",
            "is_sample": True,
            "is_active": active_name == "sample_holdings.csv",
            "size_bytes": stat.st_size,
            "last_modified": datetime.fromtimestamp(stat.st_mtime).strftime("%d %b %Y, %H:%M"),
            "path": SAMPLE_HOLDINGS_FILE,
        })

    if os.path.exists(USER_HOLDINGS_FILE):
        stat = os.stat(USER_HOLDINGS_FILE)
        files.append({
            "id": "user_holdings.csv",
            "filename": "user_holdings.csv",
            "display_name": "Local Statement (user_holdings.csv)",
            "is_sample": False,
            "is_active": active_name == "user_holdings.csv",
            "size_bytes": stat.st_size,
            "last_modified": datetime.fromtimestamp(stat.st_mtime).strftime("%d %b %Y, %H:%M"),
            "path": USER_HOLDINGS_FILE,
        })

    if os.path.exists(UPLOADS_DIR):
        for fname in sorted(os.listdir(UPLOADS_DIR)):
            if fname.lower().endswith(".csv") and fname not in ("sample_holdings.csv", "user_holdings.csv"):
                fpath = os.path.join(UPLOADS_DIR, fname)
                if os.path.isfile(fpath):
                    stat = os.stat(fpath)
                    files.append({
                        "id": f"upload_{fname}",
                        "filename": fname,
                        "display_name": f"{fname} (Uploaded Statement)",
                        "is_sample": False,
                        "is_active": active_name == fname,
                        "size_bytes": stat.st_size,
                        "last_modified": datetime.fromtimestamp(stat.st_mtime).strftime("%d %b %Y, %H:%M"),
                        "path": fpath,
                    })

    return files


def load_holdings_from_path(file_path, filename=None, force_live: bool = False):
    """Load, parse, analyze, and thread-safely cache holdings from a given CSV file path."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File '{file_path}' not found.")

    with open(file_path, "r", encoding="utf-8-sig", errors="replace") as f:
        csv_content = f.read()

    raw = parse_holdings_csv(csv_content)
    if not raw:
        raise ValueError("Could not parse valid holdings from CSV. Check column headers.")

    if force_live:
        analyzer.clear_cache()

    manual_prices = load_manual_prices()
    enriched = analyzer.analyze_portfolio(raw, manual_prices=manual_prices)
    metrics = rebalancer.compute_portfolio_metrics(enriched)

    is_user = os.path.realpath(file_path) != os.path.realpath(SAMPLE_HOLDINGS_FILE)
    clean_name = filename or os.path.basename(file_path)

    with _portfolio_lock:
        cached_portfolio["raw_holdings"] = raw
        cached_portfolio["enriched_holdings"] = enriched
        cached_portfolio["metrics"] = metrics
        cached_portfolio["last_synced"] = datetime.now().strftime("%d %b %Y, %H:%M:%S IST")
        cached_portfolio["is_user_data"] = is_user
        cached_portfolio["active_filename"] = clean_name
        cached_portfolio["active_display_name"] = "Sample Benchmark Portfolio" if not is_user else clean_name
        cached_portfolio["active_path"] = file_path

    logger.info(f"Loaded {len(enriched)} holdings from {clean_name}.")

    if is_user:
        try:
            extract_and_snapshot_recommendations(enriched)
        except Exception as snap_err:
            logger.warning(f"Could not auto-snapshot recommendations: {snap_err}")

    return raw, enriched, metrics


def get_active_holdings_file():
    with _portfolio_lock:
        active_path = cached_portfolio.get("active_path")
        active_name = cached_portfolio.get("active_filename")
    if active_path and os.path.exists(active_path):
        is_user = os.path.realpath(active_path) != os.path.realpath(SAMPLE_HOLDINGS_FILE)
        return active_path, is_user, active_name or os.path.basename(active_path)
    if os.path.exists(USER_HOLDINGS_FILE):
        return USER_HOLDINGS_FILE, True, "user_holdings.csv"
    return SAMPLE_HOLDINGS_FILE, False, "sample_holdings.csv"


def load_initial_holdings(force_live: bool = False):
    active_file, _, fname = get_active_holdings_file()
    try:
        load_holdings_from_path(active_file, filename=fname, force_live=force_live)
    except Exception as e:
        logger.error(f"Error loading holdings from {active_file}: {e}")


def extract_and_snapshot_recommendations(enriched_holdings):
    """Convert enriched holdings into recommendation records and persist daily snapshot."""
    recs = []
    for h in enriched_holdings:
        analysis = h.get("analysis") or {}
        sym = h.get("ticker") or h.get("instrument")
        clean_sym = sym.replace(".NS", "").replace(".BO", "") if sym else h.get("instrument")
        recs.append({
            "symbol": clean_sym,
            "instrument_name": h.get("instrument"),
            "asset_class": h.get("asset_class"),
            "strategy_key": "core_satellite",
            "action": analysis.get("recommendation", "HOLD"),
            "recommendation_category": analysis.get("recommendation_category", "Institutional Core"),
            "recommendation_theme": analysis.get("recommendation_theme", ""),
            "price": h.get("live_price") or h.get("ltp") or 0.0,
            "target_1": analysis.get("target_1"),
            "target_2": analysis.get("target_2"),
            "stop_loss": analysis.get("stop_loss"),
            "risk_reward": analysis.get("risk_reward", 1.5),
            "composite_score": analysis.get("composite_score", 60.0),
            "time_horizon": "MEDIUM_TERM",
            "reason": analysis.get("reason", ""),
            "technical": h.get("technical") or {},
            "fundamental": h.get("fundamental") or {},
        })
    if recs:
        recommender.save_recommendation_snapshot(recs)


@app.route("/")
def index():
    return send_from_directory("static", "index.html")


@app.route("/api/health", methods=["GET"])
def health():
    active_csv = _get_active_csv_path()
    return jsonify({
        "status": "online",
        "service": "QuantRebalance Portfolio Engine",
        "timestamp": datetime.now().isoformat(),
        "holdings_count": len(cached_portfolio["enriched_holdings"]),
        "active_file": cached_portfolio.get("active_filename"),
        "holdings_csv_available": bool(active_csv),
    })


@app.route("/api/files", methods=["GET"])
def list_files():
    try:
        files = get_available_files()
        return jsonify({
            "success": True,
            "files": files,
            "active_file": cached_portfolio.get("active_filename"),
            "active_display_name": cached_portfolio.get("active_display_name"),
        })
    except Exception as e:
        logger.error(f"Error listing files: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/files/select", methods=["POST"])
def select_file():
    try:
        data = request.get_json(silent=True) or {}
        raw_name = (data.get("filename") or data.get("file_id") or "").strip()
        if not raw_name:
            return jsonify({"success": False, "error": "No filename specified"}), 400

        if raw_name.startswith("upload_"):
            raw_name = raw_name[len("upload_"):]

        # Reject path traversal segments before resolution
        if "/" in raw_name or "\\" in raw_name or ".." in raw_name:
            return jsonify({"success": False, "error": "Invalid filename"}), 400

        target_path = None
        if raw_name == "sample_holdings.csv":
            target_path = SAMPLE_HOLDINGS_FILE
        elif raw_name == "user_holdings.csv":
            target_path = USER_HOLDINGS_FILE
        else:
            cand = safe_resolve_inside(UPLOADS_DIR, raw_name, allowed_exts=(".csv",))
            if cand and os.path.exists(cand):
                target_path = cand
            else:
                cand_data = safe_resolve_inside(DATA_DIR, raw_name, allowed_exts=(".csv",))
                if cand_data and os.path.exists(cand_data):
                    target_path = cand_data

        if not target_path or not os.path.exists(target_path):
            return jsonify({"success": False, "error": f"File '{raw_name}' not found on server"}), 404

        raw, enriched, metrics = load_holdings_from_path(target_path, filename=os.path.basename(target_path))
        return jsonify({
            "success": True,
            "message": f"Switched active portfolio to '{os.path.basename(target_path)}'.",
            "active_file": cached_portfolio.get("active_filename"),
            "active_display_name": cached_portfolio.get("active_display_name"),
            "is_user_data": cached_portfolio["is_user_data"],
            "metrics": metrics,
            "holdings": enriched,
            "last_synced": cached_portfolio["last_synced"],
            "files": get_available_files(),
        })
    except Exception as e:
        logger.error(f"Error selecting file: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/portfolio", methods=["GET"])
def get_portfolio():
    refresh = request.args.get("refresh", "false").lower() == "true"
    if refresh or not cached_portfolio["enriched_holdings"]:
        load_initial_holdings(force_live=refresh)

    with _portfolio_lock:
        payload = {
            "success": True,
            "metrics": cached_portfolio["metrics"],
            "holdings": cached_portfolio["enriched_holdings"],
            "strategies": STRATEGIES,
            "last_synced": cached_portfolio["last_synced"],
            "active_file": cached_portfolio.get("active_filename"),
            "active_display_name": cached_portfolio.get("active_display_name"),
            "is_user_data": cached_portfolio.get("is_user_data", False),
            "available_files": get_available_files(),
        }
    return jsonify(payload)


@app.route("/api/upload", methods=["POST"])
def upload_csv():
    try:
        csv_text = None
        orig_filename = None
        if "file" in request.files:
            file = request.files["file"]
            if file.filename:
                orig_filename = os.path.basename(file.filename.replace("\\", "/"))
                csv_text = file.read().decode("utf-8-sig", errors="replace")
        elif request.is_json:
            body = request.get_json(silent=True) or {}
            csv_text = body.get("csv_content")
            raw_fname = body.get("filename")
            if raw_fname and isinstance(raw_fname, str):
                orig_filename = os.path.basename(raw_fname.replace("\\", "/"))
        elif request.data:
            csv_text = request.data.decode("utf-8-sig", errors="replace")

        if not csv_text:
            return jsonify({"success": False, "error": "No CSV content provided"}), 400

        raw = parse_holdings_csv(csv_text)
        if not raw:
            return jsonify({"success": False, "error": "Could not parse valid holdings. Please verify CSV column headers."}), 400

        if not orig_filename or not orig_filename.lower().endswith(".csv"):
            orig_filename = f"upload_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"

        saved_upload_path = safe_resolve_inside(UPLOADS_DIR, orig_filename, allowed_exts=(".csv",))
        if not saved_upload_path:
            return jsonify({"success": False, "error": "Invalid upload filename"}), 400

        os.makedirs(UPLOADS_DIR, exist_ok=True)
        with open(saved_upload_path, "w", encoding="utf-8") as f:
            f.write(csv_text)
        with open(USER_HOLDINGS_FILE, "w", encoding="utf-8") as f:
            f.write(csv_text)

        safe_name = os.path.basename(saved_upload_path)
        raw, enriched, metrics = load_holdings_from_path(saved_upload_path, filename=safe_name)

        return jsonify({
            "success": True,
            "message": f"Successfully parsed and analyzed {len(raw)} holdings from '{safe_name}'.",
            "metrics": metrics,
            "holdings": enriched,
            "last_synced": cached_portfolio["last_synced"],
            "active_file": safe_name,
            "is_user_data": True,
            "files": get_available_files(),
        })
    except Exception as e:
        logger.error(f"Upload error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/reset", methods=["POST"])
def reset_portfolio():
    try:
        load_holdings_from_path(SAMPLE_HOLDINGS_FILE, filename="sample_holdings.csv")
        return jsonify({
            "success": True,
            "message": "Reset to default benchmark sample holdings.",
            "metrics": cached_portfolio["metrics"],
            "holdings": cached_portfolio["enriched_holdings"],
            "last_synced": cached_portfolio["last_synced"],
            "active_file": "sample_holdings.csv",
            "is_user_data": False,
            "files": get_available_files(),
        })
    except Exception as e:
        logger.error(f"Reset error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/provider", methods=["GET"])
def provider_status():
    """Return active market-data provider order and boolean config flags (never keys)."""
    return jsonify({"success": True, **get_provider_status()})


@app.route("/api/rebalance", methods=["POST"])
def rebalance():
    try:
        data = request.get_json(silent=True) or {}
        strategy_key = data.get("strategy_key", "core_satellite")
        rebalance_mode = data.get("rebalance_mode", "smart_inflow")
        fresh_capital = float(data.get("fresh_capital", 0.0))
        tolerance_band = float(data.get("tolerance_band", 3.0))
        custom_targets = data.get("custom_targets")

        if not cached_portfolio["enriched_holdings"]:
            load_initial_holdings()

        plan = rebalancer.generate_rebalance_plan(
            cached_portfolio["enriched_holdings"],
            strategy_key=strategy_key,
            rebalance_mode=rebalance_mode,
            fresh_capital=fresh_capital,
            tolerance_band=tolerance_band,
            custom_targets=custom_targets,
        )
        return jsonify({"success": True, "plan": plan})
    except Exception as e:
        logger.error(f"Rebalance error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/deepdive/<symbol>", methods=["GET"])
def deepdive(symbol):
    try:
        if not cached_portfolio["enriched_holdings"]:
            load_initial_holdings()
        matching = [
            h for h in cached_portfolio["enriched_holdings"]
            if h.get("instrument") == symbol
            or h.get("ticker") == symbol
            or (h.get("ticker") and h.get("ticker").startswith(symbol))
        ]
        if not matching:
            return jsonify({"success": False, "error": f"Instrument '{symbol}' not found in holdings"}), 404

        holding = matching[0]
        ticker = holding.get("ticker")
        # Reuse cached enrichment results before falling back to live lookup
        tech = holding.get("technical") or (analyzer.fetch_technical_data(ticker) if ticker else None)
        fund = holding.get("fundamental") or (analyzer.fetch_fundamental_data(ticker) if (ticker and holding.get("is_equity")) else None)
        mf_info = holding.get("mf_info") or (
            analyzer.fetch_mf_data(holding.get("instrument", ""), holding.get("ltp")) if holding.get("is_mf") else None
        )

        return jsonify({
            "success": True,
            "instrument": holding.get("instrument"),
            "holding": holding,
            "technical": tech,
            "fundamental": fund,
            "mf_info": mf_info,
            "analysis": holding.get("analysis"),
        })
    except Exception as e:
        logger.error(f"Deepdive error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/export-basket", methods=["POST"])
def export_basket():
    try:
        data = request.get_json(silent=True) or {}
        basket_orders = data.get("basket_orders", [])
        return Response(
            json.dumps(basket_orders, indent=2),
            mimetype="application/json",
            headers={"Content-Disposition": "attachment;filename=zerodha_basket_orders.json"},
        )
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


# =============================================================================
# RECOMMENDATIONS, BACKTESTING & STRATEGY LEADERBOARD APIS
# =============================================================================

@app.route("/api/recommendations/current", methods=["GET"])
def get_current_recommendations():
    try:
        strategy = request.args.get("strategy")
        recs = recommender.get_active_recommendations(strategy=strategy)
        return jsonify({"success": True, "recommendations": recs, "count": len(recs)})
    except Exception as e:
        logger.error(f"Error fetching active recommendations: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/recommendations/snapshot", methods=["POST"])
def trigger_snapshot():
    try:
        if not cached_portfolio["enriched_holdings"]:
            load_initial_holdings()
        extract_and_snapshot_recommendations(cached_portfolio["enriched_holdings"])
        eval_results = backtester.evaluate_recommendations()
        return jsonify({
            "success": True,
            "message": "Daily recommendation snapshot and evaluation completed successfully.",
            "leaderboard": eval_results,
        })
    except Exception as e:
        logger.error(f"Snapshot error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/recommendations/history", methods=["GET"])
def get_recommendations_history():
    try:
        days = int(request.args.get("days", 90))
        strategy = request.args.get("strategy")
        status = request.args.get("status")
        symbol = request.args.get("symbol")
        limit = int(request.args.get("limit", 200))
        history = recommender.get_recommendations_history(
            days=days, strategy=strategy, status=status, symbol=symbol, limit=limit
        )
        return jsonify({"success": True, "history": history, "count": len(history)})
    except Exception as e:
        logger.error(f"History fetch error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/backtest/run", methods=["POST"])
def run_backtest():
    try:
        leaderboard = backtester.evaluate_recommendations()
        return jsonify({"success": True, "leaderboard": leaderboard})
    except Exception as e:
        logger.error(f"Backtest run error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/strategies/leaderboard", methods=["GET"])
def get_strategy_leaderboard():
    try:
        leaderboard = backtester.compute_strategy_leaderboard()
        return jsonify({"success": True, "leaderboard": leaderboard})
    except Exception as e:
        logger.error(f"Leaderboard fetch error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/backtest/seed", methods=["POST"])
def seed_simulation():
    try:
        body = request.get_json(silent=True) or {}
        days = int(body.get("days") or request.args.get("days", 90))
        result = backtester.seed_historical_simulation(days_back=days)
        return jsonify({"success": True, "result": result})
    except Exception as e:
        logger.error(f"Simulation seeding error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    print("\n=======================================================")
    print("  QuantRebalance Institutional Engine running on:")
    print(f"  -> Local URL: http://127.0.0.1:{port}")
    print("=======================================================\n")
    app.run(host="127.0.0.1", port=port, debug=False)
