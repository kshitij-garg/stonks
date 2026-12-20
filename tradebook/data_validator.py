"""
Tradebook Data Validator Module
Validates calculated holdings against broker holdings.csv snapshots.
Personal ignore lists are loaded optionally from git-ignored ignore_symbols.json.
"""

from dataclasses import dataclass
import json
import os
from typing import Dict, List, Optional, Set

import numpy as np
import pandas as pd

from tradebook.price_fetcher import SYMBOL_RENAMES


@dataclass
class ValidationResult:
    """Container for validation results."""
    is_valid: bool
    total_symbols_expected: int
    total_symbols_found: int
    matching_symbols: int
    missing_in_tradebook: List[str]
    extra_in_tradebook: List[str]
    quantity_mismatches: List[dict]
    total_quantity_error_pct: float
    total_value_error_pct: float
    details: List[dict]


def load_ignore_symbols(path: Optional[str] = None) -> Set[str]:
    """Load optional ignore list from git-ignored JSON file."""
    candidates = [path] if path else [
        os.path.join("data", "ignore_symbols.json"),
        "ignore_symbols.json",
    ]
    for cand in candidates:
        if cand and os.path.exists(cand):
            try:
                with open(cand, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    return {str(s).strip().upper() for s in data if str(s).strip()}
            except (OSError, json.JSONDecodeError):
                pass
    return set()


IGNORE_SYMBOLS: Set[str] = load_ignore_symbols()


class DataValidator:
    """Validates calculated holdings against a broker holdings CSV."""

    def __init__(self, holdings_csv_path: str = "holdings.csv", ignore_symbols: Optional[Set[str]] = None):
        self.holdings_csv_path = holdings_csv_path
        self.expected_holdings: pd.DataFrame = pd.DataFrame()
        self.symbol_renames = SYMBOL_RENAMES
        self.ignore_symbols = ignore_symbols if ignore_symbols is not None else load_ignore_symbols()
        self.load_expected_holdings()

    def load_expected_holdings(self) -> bool:
        if not self.holdings_csv_path or not os.path.exists(self.holdings_csv_path):
            return False
        try:
            df = pd.read_csv(self.holdings_csv_path)
            df.columns = df.columns.str.strip()
            column_map = {
                "Instrument": "Symbol",
                "Qty.": "Quantity",
                "Avg. cost": "Avg_Price",
                "LTP": "CMP",
                "Cur. val": "Current_Value",
                "P&L": "PnL",
            }
            relevant_cols = [c for c in column_map if c in df.columns]
            if "Instrument" not in relevant_cols or "Qty." not in relevant_cols:
                return False
            self.expected_holdings = df[relevant_cols].rename(columns=column_map)
            self.expected_holdings["Symbol"] = self.expected_holdings["Symbol"].astype(str).str.strip().str.upper()
            # Filter out mutual funds (multi-word scheme names) when cross-checking equity/ETF tradebooks
            return True
        except Exception:
            return False

    def validate(self, calculated_holdings: pd.DataFrame, equities_only: bool = False) -> ValidationResult:
        if self.expected_holdings.empty:
            return ValidationResult(
                is_valid=False,
                total_symbols_expected=0,
                total_symbols_found=len(calculated_holdings),
                matching_symbols=0,
                missing_in_tradebook=[],
                extra_in_tradebook=[],
                quantity_mismatches=[],
                total_quantity_error_pct=100.0,
                total_value_error_pct=100.0,
                details=[{"error": "No expected holdings loaded"}],
            )

        calc = calculated_holdings.copy()
        calc["Symbol"] = calc["Symbol"].astype(str).str.strip().str.upper().replace(self.symbol_renames)
        calc = calc[~calc["Symbol"].isin(self.ignore_symbols)]

        expected = self.expected_holdings.copy()
        if equities_only:
            # Skip multi-word mutual fund scheme names when comparing against equity/ETF-only tradebooks
            expected = expected[~expected["Symbol"].str.contains(r"\s", regex=True)]
        expected = expected[~expected["Symbol"].isin(self.ignore_symbols)]

        def to_native(val):
            if isinstance(val, (np.integer,)):
                return int(val)
            if isinstance(val, (np.floating,)):
                return float(val)
            return val

        expected_symbols = set(expected["Symbol"].tolist())
        calculated_symbols = set(calc["Symbol"].tolist())
        matching = expected_symbols & calculated_symbols
        missing = sorted(expected_symbols - calculated_symbols)
        extra = sorted(calculated_symbols - expected_symbols)

        mismatches = []
        details = []
        total_expected_qty = 0.0
        total_qty_diff = 0.0
        total_expected_value = 0.0
        total_value_diff = 0.0

        for symbol in sorted(expected_symbols):
            exp_row = expected[expected["Symbol"] == symbol].iloc[0]
            exp_qty = float(to_native(exp_row["Quantity"]))
            exp_value = float(to_native(exp_row.get("Current_Value", exp_qty * exp_row.get("Avg_Price", 0))))
            total_expected_qty += abs(exp_qty)
            total_expected_value += abs(exp_value)

            if symbol in calculated_symbols:
                calc_row = calc[calc["Symbol"] == symbol].iloc[0]
                calc_qty = float(to_native(calc_row["Quantity"]))
                calc_value = float(to_native(calc_row.get("Current Value", calc_qty * calc_row.get("Avg Price", 0))))
                qty_diff = calc_qty - exp_qty
                value_diff = calc_value - exp_value

                if abs(qty_diff) > 1e-6:
                    mismatches.append({
                        "symbol": symbol,
                        "expected_qty": exp_qty,
                        "calculated_qty": calc_qty,
                        "difference": qty_diff,
                        "pct_error": round(abs(qty_diff / exp_qty * 100) if exp_qty != 0 else 100.0, 2),
                    })
                    total_qty_diff += abs(qty_diff)
                    total_value_diff += abs(value_diff)

                details.append({
                    "symbol": symbol,
                    "status": "MATCH" if abs(qty_diff) <= 1e-6 else "MISMATCH",
                    "expected_qty": exp_qty,
                    "calculated_qty": calc_qty,
                    "qty_diff": qty_diff,
                    "expected_value": round(exp_value, 2),
                    "calculated_value": round(calc_value, 2),
                    "value_diff": round(value_diff, 2),
                })
            else:
                mismatches.append({
                    "symbol": symbol,
                    "expected_qty": exp_qty,
                    "calculated_qty": 0,
                    "difference": -exp_qty,
                    "pct_error": 100.0,
                })
                total_qty_diff += abs(exp_qty)
                total_value_diff += abs(exp_value)
                details.append({
                    "symbol": symbol,
                    "status": "MISSING",
                    "expected_qty": exp_qty,
                    "calculated_qty": 0,
                    "qty_diff": -exp_qty,
                    "expected_value": round(exp_value, 2),
                    "calculated_value": 0,
                    "value_diff": round(-exp_value, 2),
                })

        for symbol in extra:
            calc_row = calc[calc["Symbol"] == symbol].iloc[0]
            calc_qty = float(to_native(calc_row["Quantity"]))
            calc_value = float(to_native(calc_row.get("Current Value", calc_qty * calc_row.get("Avg Price", 0))))
            details.append({
                "symbol": symbol,
                "status": "EXTRA",
                "expected_qty": 0,
                "calculated_qty": calc_qty,
                "qty_diff": calc_qty,
                "expected_value": 0,
                "calculated_value": round(calc_value, 2),
                "value_diff": round(calc_value, 2),
            })

        qty_err = (total_qty_diff / total_expected_qty * 100.0) if total_expected_qty > 0 else 0.0
        val_err = (total_value_diff / total_expected_value * 100.0) if total_expected_value > 0 else 0.0
        return ValidationResult(
            is_valid=len(mismatches) == 0 and len(missing) == 0,
            total_symbols_expected=len(expected_symbols),
            total_symbols_found=len(calculated_symbols),
            matching_symbols=len(matching),
            missing_in_tradebook=missing,
            extra_in_tradebook=extra,
            quantity_mismatches=mismatches,
            total_quantity_error_pct=round(qty_err, 2),
            total_value_error_pct=round(val_err, 2),
            details=sorted(details, key=lambda x: x["symbol"]),
        )

    def get_price_overrides(self) -> Dict[str, float]:
        if self.expected_holdings.empty or "CMP" not in self.expected_holdings.columns:
            return {}
        prices = {}
        for _, row in self.expected_holdings.iterrows():
            val = row["CMP"]
            if pd.notna(val) and float(val) > 0:
                prices[row["Symbol"]] = float(val)
        return prices
