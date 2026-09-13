"""
VWAP Reversion Strategy

Core idea (from design):
- Price tends to revert toward the session VWAP after deviations.
- Best setups often involve volume confirmation + confluence (volume profile, CVD, etc.).
- Use vectorized signals for rapid testing.

See backtests/vectorized_backtest.py for the current implementation
and pattern analysis that helps discover what produces the best trades.
"""

from dataclasses import dataclass
from typing import Optional

import pandas as pd


@dataclass
class VwapConfig:
    z_entry_long: float = -1.3
    z_entry_short: float = 1.3
    target_z: float = 0.25
    stop_distance: float = 0.0035  # fraction of price


def generate_signals(bars_with_vwap: pd.DataFrame, cfg: Optional[VwapConfig] = None) -> pd.DataFrame:
    """Return a DataFrame with entry/exit signals for the bars."""
    cfg = cfg or VwapConfig()
    df = bars_with_vwap.copy()
    z = df["vwap_z"].fillna(0)
    close = df["close"]

    vol_ma = df["volume"].rolling(20).mean()
    vol_ok = df["volume"] > vol_ma * 0.6

    df["long_entry"] = (z.shift(1) <= cfg.z_entry_long) & (close > close.shift(1)) & vol_ok
    df["short_entry"] = (z.shift(1) >= cfg.z_entry_short) & (close < close.shift(1)) & vol_ok
    df["long_exit"] = z >= cfg.target_z
    df["short_exit"] = z <= -cfg.target_z

    return df

