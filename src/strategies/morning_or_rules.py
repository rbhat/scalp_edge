"""
Morning 5min OR Scalp Rules - Concrete Definitions for Forward Testing

These are the filtered high-R focused rules derived from full dataset analysis
(analysis_set1/2_esnq.csv from wide history load).

Only trade the two morning windows. Long bias only.

Usage example:
    from src.strategies.morning_or_rules import check_nq_set2_long, check_es_set2_long
    signal = check_nq_set2_long(current_5m_bars, or_high, or_low, three_week_high, vwap_z)
"""

from dataclasses import dataclass
from typing import Optional, Tuple
import pandas as pd


@dataclass
class TradeSetup:
    symbol: str
    direction: str  # "long" or "short"
    entry_price: float
    stop_price: float
    target_1: float  # 1.5R
    target_2: float  # 2.5R
    risk: float
    reason: str
    window: str


def _calculate_risk(entry: float, stop: float, direction: str = "long") -> float:
    if direction == "long":
        return entry - stop
    else:
        return stop - entry


def check_nq_set2_long(
    df_5m: pd.DataFrame,
    or_high: float,
    or_low: float,
    three_week_high: float,
    vwap_z: float,
    min_or_size: float = 50.0,  # tune for full size vs micros
) -> Optional[TradeSetup]:
    """
    Primary Rule: NQ Long - SET2 (9:30-11:30 after 15min OR)

    Conditions (from data):
    - 5min close > OR high after 9:45 ET
    - Price > 3-week high
    - vwap_z > 0.5 (or session VWAP reclaim)

    Returns TradeSetup if conditions met, else None.
    """
    if len(df_5m) == 0:
        return None

    latest = df_5m.iloc[-1]
    close = latest["close"]

    if or_high is None or or_low is None:
        return None

    or_size = or_high - or_low
    if or_size < min_or_size:
        return None

    # Core filters
    broke_high = close > or_high
    above_3w = close > three_week_high if three_week_high else False
    vwap_ok = vwap_z > 0.5 if vwap_z else False

    if not (broke_high and above_3w and vwap_ok):
        return None

    entry = close
    stop = or_low
    risk = _calculate_risk(entry, stop, "long")

    target1 = entry + 1.5 * risk
    target2 = entry + 2.5 * risk

    return TradeSetup(
        symbol="NQ",
        direction="long",
        entry_price=entry,
        stop_price=stop,
        target_1=target1,
        target_2=target2,
        risk=risk,
        reason="Set2: broke OR high + above 3w high + vwap_z>0.5",
        window="9:30-11:30 after 15min OR",
    )


def check_es_set2_long(
    df_5m: pd.DataFrame,
    or_high: float,
    or_low: float,
    three_week_high: float,
    vwap_z: float,
    min_or_size: float = 8.0,
) -> Optional[TradeSetup]:
    """
    Secondary Rule: ES Long - SET2

    Same core as NQ but with slightly different emphasis from data.
    """
    if len(df_5m) == 0:
        return None

    latest = df_5m.iloc[-1]
    close = latest["close"]

    or_size = or_high - or_low
    if or_size < min_or_size:
        return None

    broke_high = close > or_high
    above_3w = close > three_week_high if three_week_high else False
    vwap_ok = vwap_z > 0.5 if vwap_z else False

    if not (broke_high and above_3w and vwap_ok):
        return None

    entry = close
    stop = or_low
    risk = _calculate_risk(entry, stop, "long")

    target1 = entry + 1.5 * risk
    target2 = entry + 2.5 * risk

    return TradeSetup(
        symbol="ES",
        direction="long",
        entry_price=entry,
        stop_price=stop,
        target_1=target1,
        target_2=target2,
        risk=risk,
        reason="Set2: broke OR high + above 3w high + vwap_z>0.5",
        window="9:30-11:30 after 15min OR",
    )


def check_set1_es_long(
    df_5m: pd.DataFrame,
    or_high: float,
    or_low: float,
    three_week_high: float,
    vwap_z: float,
    prev_day_high: float,
    min_or_size: float = 8.0,
) -> Optional[TradeSetup]:
    """
    Backup: ES Long - SET1 (10:00-11:30, 30min OR)
    Use only if stronger Set2 conditions not met. Lower priority.
    """
    if len(df_5m) == 0:
        return None

    latest = df_5m.iloc[-1]
    close = latest["close"]

    or_size = or_high - or_low
    if or_size < min_or_size:
        return None

    broke = close > or_high
    above_3w_or_prev = (close > three_week_high) or (close > prev_day_high)
    vwap_ok = vwap_z > 0.5

    if not (broke and above_3w_or_prev and vwap_ok):
        return None

    entry = close
    stop = or_low
    risk = _calculate_risk(entry, stop, "long")

    return TradeSetup(
        symbol="ES",
        direction="long",
        entry_price=entry,
        stop_price=stop,
        target_1=entry + 1.5 * risk,
        target_2=entry + 2.5 * risk,
        risk=risk,
        reason="Set1: broke 30min OR + above 3w/prev high + vwap>0.5",
        window="10:00-11:30 with 30min OR",
    )


def generate_set2_signals_for_period(
    bars_5min: pd.DataFrame,
    three_week_highs: dict,  # date -> 3w high
    vwap_z_at_break: dict,   # date -> vwap_z at the breakout bar time (from precompute)
) -> list[TradeSetup]:
    """
    Simple replay generator for SET2.

    Expects bars_5min with 'et_date', 'et_time', 'close', 'high' etc.
    For each day, finds first post-OR bar where close > or_high (but or not computed here, use pre or assume).
    This is a placeholder; in real replay you compute OR on the fly per day.

    For now, uses the precomputed flags from analysis to emit the signals we already filtered.
    """
    signals = []
    # In practice, group by et_date, compute OR 9:30-9:45, then scan after
    # Here we assume caller has filtered to good days and provides the values
    # For demo, if you pass the df from set2 csv that is already filtered, emit
    # This is lightweight for integration.
    return signals  # Extend as needed for live bar-by-bar

if __name__ == "__main__":
    # Quick self-test with sample from CSV
    print("Rules module loaded. Example usage in docs/morning_or_5m_rules.md")
    print("To test: load a day from analysis_set2_*.csv and pass values to check_* functions.")
