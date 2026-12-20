"""
recommender.py — Quantitative Recommendation Persistence and Strategy Engine.
Stores daily snapshots of recommendations, targets, stop-losses, and factor metrics in SQLite.
"""

from contextlib import contextmanager
import os
import json
import sqlite3
import logging
import threading
from datetime import datetime, date, timedelta
from typing import Dict, List, Any, Optional

logger = logging.getLogger("QuantRebalance.Recommender")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "recommendations.db")
_init_lock = threading.Lock()
_initialized_paths = set()


def get_db_path() -> str:
    return os.environ.get("RECOMMENDER_DB_PATH") or DB_PATH


@contextmanager
def get_db_connection():
    """Create and always close a thread-safe WAL connection to SQLite."""
    path = get_db_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    """Initialize database tables for recommendations, evaluations, and strategy ranks."""
    with get_db_connection() as conn:
        cursor = conn.cursor()
        
        # Recommendations master table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS recommendations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                strategy_key TEXT NOT NULL,
                symbol TEXT NOT NULL,
                instrument_name TEXT NOT NULL,
                asset_class TEXT NOT NULL,
                action TEXT NOT NULL,
                recommendation_category TEXT,
                recommendation_theme TEXT,
                price_at_rec REAL NOT NULL,
                target_1 REAL,
                target_2 REAL,
                stop_loss REAL,
                risk_reward REAL,
                composite_score REAL,
                time_horizon TEXT DEFAULT 'MEDIUM_TERM',
                technical_factors TEXT,
                fundamental_factors TEXT,
                rationale TEXT,
                status TEXT DEFAULT 'ACTIVE',
                resolved_date TEXT,
                realized_return_pct REAL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(snapshot_date, strategy_key, symbol, action)
            );
        """)

        # Daily tracking / evaluations per recommendation
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS daily_evaluations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recommendation_id INTEGER NOT NULL,
                eval_date TEXT NOT NULL,
                days_held INTEGER NOT NULL,
                current_price REAL NOT NULL,
                return_pct REAL NOT NULL,
                high_price_reached REAL,
                low_price_reached REAL,
                status TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (recommendation_id) REFERENCES recommendations(id) ON DELETE CASCADE,
                UNIQUE(recommendation_id, eval_date)
            );
        """)

        # Strategy performance and dynamic weighting
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS strategy_performance (
                strategy_key TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT,
                total_signals INTEGER DEFAULT 0,
                active_signals INTEGER DEFAULT 0,
                target1_hits INTEGER DEFAULT 0,
                target2_hits INTEGER DEFAULT 0,
                stop_loss_hits INTEGER DEFAULT 0,
                win_rate_pct REAL DEFAULT 0.0,
                profit_factor REAL DEFAULT 1.0,
                avg_return_pct REAL DEFAULT 0.0,
                avg_holding_days REAL DEFAULT 0.0,
                sharpe_ratio REAL DEFAULT 0.0,
                max_drawdown_pct REAL DEFAULT 0.0,
                composite_rank INTEGER DEFAULT 1,
                dynamic_weight REAL DEFAULT 25.0,
                tuning_recommendation TEXT,
                last_evaluated TEXT
            );
        """)

        # Daily snapshot log
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS snapshot_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT UNIQUE NOT NULL,
                total_recommendations INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_recs_date ON recommendations(snapshot_date);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_recs_strategy ON recommendations(strategy_key);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_recs_status ON recommendations(status);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_recs_symbol ON recommendations(symbol);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_eval_date ON daily_evaluations(eval_date);")

        conn.commit()
        with _init_lock:
            _initialized_paths.add(os.path.abspath(get_db_path()))
        logger.info("Recommendations database initialized successfully.")


def _ensure_initialized():
    abs_path = os.path.abspath(get_db_path())
    if abs_path not in _initialized_paths:
        init_db()

def save_recommendation_snapshot(recommendations: List[Dict[str, Any]], snapshot_date: Optional[str] = None) -> int:
    _ensure_initialized()
    """
    Save a daily snapshot of recommendations into the database.
    Idempotent: updates existing records for the same snapshot_date + strategy + symbol.
    """
    if not snapshot_date:
        snapshot_date = date.today().strftime("%Y-%m-%d")

    inserted_count = 0
    with get_db_connection() as conn:
        cursor = conn.cursor()
        for rec in recommendations:
            symbol = rec.get("symbol") or rec.get("instrument") or rec.get("ticker")
            if not symbol:
                continue

            price = rec.get("price") or rec.get("live_price") or rec.get("price_at_rec") or 0.0
            if price <= 0:
                continue

            strategy_key = rec.get("strategy_key") or "core_satellite"
            action = rec.get("action") or rec.get("recommendation") or "HOLD"
            category = rec.get("recommendation_category") or rec.get("category") or "Institutional Core"
            theme = rec.get("recommendation_theme") or rec.get("theme") or ""
            target_1 = rec.get("target_1") or round(price * 1.08, 2)
            target_2 = rec.get("target_2") or round(price * 1.20, 2)
            stop_loss = rec.get("stop_loss") or round(price * 0.94, 2)
            risk_reward = rec.get("risk_reward") or (round((target_1 - price) / max(price - stop_loss, 0.01), 2) if price > stop_loss else 1.5)
            score = rec.get("composite_score") or rec.get("score") or 60.0
            time_horizon = rec.get("time_horizon") or "MEDIUM_TERM"
            rationale = rec.get("reason") or rec.get("rationale") or ""
            instrument_name = rec.get("instrument") or rec.get("instrument_name") or symbol
            asset_class = rec.get("asset_class") or "Direct Equities"

            tech_factors = json.dumps(rec.get("technical") or rec.get("technical_factors") or {})
            fund_factors = json.dumps(rec.get("fundamental") or rec.get("fundamental_factors") or {})

            rec_date = rec.get("snapshot_date") or snapshot_date
            try:
                cursor.execute("""
                    INSERT INTO recommendations (
                        snapshot_date, strategy_key, symbol, instrument_name, asset_class,
                        action, recommendation_category, recommendation_theme, price_at_rec,
                        target_1, target_2, stop_loss, risk_reward, composite_score,
                        time_horizon, technical_factors, fundamental_factors, rationale,
                        status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE')
                    ON CONFLICT(snapshot_date, strategy_key, symbol, action) DO UPDATE SET
                        price_at_rec = excluded.price_at_rec,
                        target_1 = excluded.target_1,
                        target_2 = excluded.target_2,
                        stop_loss = excluded.stop_loss,
                        risk_reward = excluded.risk_reward,
                        composite_score = excluded.composite_score,
                        technical_factors = excluded.technical_factors,
                        fundamental_factors = excluded.fundamental_factors,
                        rationale = excluded.rationale;
                """, (
                    rec_date, strategy_key, symbol, instrument_name, asset_class,
                    action, category, theme, float(price),
                    float(target_1) if target_1 else None,
                    float(target_2) if target_2 else None,
                    float(stop_loss) if stop_loss else None,
                    float(risk_reward) if risk_reward else None,
                    float(score), time_horizon, tech_factors, fund_factors, rationale
                ))
                inserted_count += 1
            except Exception as e:
                logger.error(f"Failed to insert recommendation for {symbol}: {e}")

        # Record log
        cursor.execute("""
            INSERT INTO snapshot_logs (snapshot_date, total_recommendations)
            VALUES (?, ?)
            ON CONFLICT(snapshot_date) DO UPDATE SET
                total_recommendations = MAX(snapshot_logs.total_recommendations, excluded.total_recommendations),
                created_at = CURRENT_TIMESTAMP;
        """, (snapshot_date, inserted_count))

        conn.commit()

    logger.info(f"Saved {inserted_count} recommendations for snapshot {snapshot_date}.")
    return inserted_count

def get_active_recommendations(strategy: Optional[str] = None) -> List[Dict[str, Any]]:
    """Retrieve all active recommendations currently being tracked."""
    _ensure_initialized()
    with get_db_connection() as conn:
        cursor = conn.cursor()
        query = "SELECT * FROM recommendations WHERE status = 'ACTIVE'"
        params = []
        if strategy:
            query += " AND strategy_key = ?"
            params.append(strategy)
        query += " ORDER BY composite_score DESC, snapshot_date DESC"
        cursor.execute(query, params)
        rows = cursor.fetchall()
        return [_row_to_dict(row) for row in rows]

def get_recommendations_history(
    days: int = 90,
    strategy: Optional[str] = None,
    status: Optional[str] = None,
    symbol: Optional[str] = None,
    limit: int = 200
) -> List[Dict[str, Any]]:
    """Get historical recommendations enriched with their latest daily evaluation."""
    _ensure_initialized()
    start_date = (date.today() - timedelta(days=days)).strftime("%Y-%m-%d")
    with get_db_connection() as conn:
        cursor = conn.cursor()
        query = """
            SELECT r.*,
                   de.current_price AS current_price,
                   de.days_held AS days_held,
                   de.eval_date AS last_eval_date
            FROM recommendations r
            LEFT JOIN daily_evaluations de
              ON de.id = (
                  SELECT d2.id FROM daily_evaluations d2
                  WHERE d2.recommendation_id = r.id
                  ORDER BY d2.eval_date DESC LIMIT 1
              )
            WHERE r.snapshot_date >= ?
        """
        params = [start_date]

        if strategy and strategy != "all":
            query += " AND (r.strategy_key = ? OR r.recommendation_category = ?)"
            params.extend([strategy, strategy])
        if status and status != "all":
            query += " AND r.status = ?"
            params.append(status)
        if symbol:
            query += " AND r.symbol LIKE ?"
            params.append(f"%{symbol}%")

        query += " ORDER BY r.snapshot_date DESC, r.composite_score DESC LIMIT ?"
        params.append(limit)

        cursor.execute(query, params)
        rows = cursor.fetchall()
        return [_row_to_dict(row) for row in rows]

def get_recommendation_by_id(rec_id: int) -> Optional[Dict[str, Any]]:
    """Get a single recommendation record by ID with its evaluation history."""
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM recommendations WHERE id = ?", (rec_id,))
        row = cursor.fetchone()
        if not row:
            return None
        rec = _row_to_dict(row)

        cursor.execute("""
            SELECT * FROM daily_evaluations 
            WHERE recommendation_id = ? 
            ORDER BY eval_date ASC
        """, (rec_id,))
        rec["evaluations"] = [dict(eval_row) for eval_row in cursor.fetchall()]
        return rec

def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    """Convert sqlite3.Row to serializable dictionary with parsed JSON fields."""
    d = dict(row)
    for json_field in ["technical_factors", "fundamental_factors"]:
        if d.get(json_field) and isinstance(d[json_field], str):
            try:
                d[json_field] = json.loads(d[json_field])
            except Exception:
                d[json_field] = {}
        else:
            d[json_field] = {}
    return d
