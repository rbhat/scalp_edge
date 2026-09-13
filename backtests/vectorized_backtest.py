#!/usr/bin/env python3
"""
scalp_edge vectorized backtester (VWAP + Volume Profile for ES + NQ)

Uses pre-cached Databento data only (no API key needed).

Improved session VWAP (Globex ~22:00 UTC reset) + VPA (POC/VAH/VAL).

Run:
    source activate.sh
    python backtests/vectorized_backtest.py --both
    python backtests/vectorized_backtest.py --symbol ES --data multi
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import vectorbt as vbt

# Add src to path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.data.loader import load_bars, add_vwap, add_volume_profile


def load_sample_data(symbol: str = "NQ", data: str = "recent") -> pd.DataFrame:
    """
    Load bars from pre-cached DBN data.

    data options:
        "recent"  → fast recent slice (NQ uses small dedicated file; ES uses multi + recent date filter)
        "nq_2026" → full NQ Jan-Jun 2026
        "multi"   → use the big ES+NQ combined file (good for both)
        "all"     → auto glob
    """
    multi_file = ["data/backtest_cache/GLBX.MDP3__ES-NQ__2025-09-01__2026-06-06.trades.dbn.zst"]

    start = end = None
    if data == "recent":
        if symbol.upper() == "NQ":
            files = ["data/backtest_cache/GLBX.MDP3__NQ__2026-06-06__2026-06-10T16:45:00.trades.dbn.zst"]
        else:
            files = multi_file
            # Target last ~week of the big multi file for "recent" ES (avoids loading everything)
            start = "2026-05-25"
            end = "2026-06-06"
    elif data == "multi":
        files = multi_file
    else:
        files = None

    print(f"[data] Loading symbol={symbol} data={data} (files={files or 'auto'}, start={start}, end={end})")
    bars = load_bars(symbol, files=files, timeframe="1min", start=start, end=end)
    if len(bars) > 20000:  # crude memory guard for very large slices
        print(f"[warning] Large dataset ({len(bars)} bars). Consider tighter start/end for speed.")
    bars = add_vwap(bars, session_start_hour=22)
    bars = add_volume_profile(bars)
    return bars


def build_vwap_reversion_signals(
    bars: pd.DataFrame,
    z_entry_long: float = -1.3,
    z_entry_short: float = 1.3,
    z_target: float = 0.25,
    vol_ma: int = 20,
    use_vpa: bool = True,
) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series]:
    """
    VWAP + Volume Profile (VPA) mean-reversion signals.

    Core: revert to VWAP session.
    VPA bias: longs prefer being below POC or near VAL (value area support).
             shorts prefer above POC or near VAH.
    """
    close = bars["close"]
    vwap_z = bars["vwap_z"].fillna(0)
    vol = bars["volume"]
    vol_ma_s = vol.rolling(vol_ma).mean()
    vol_ok = vol > (vol_ma_s * 0.6)

    # Base VWAP reversion
    long_base = (vwap_z.shift(1) <= z_entry_long) & (close > close.shift(1)) & vol_ok
    short_base = (vwap_z.shift(1) >= z_entry_short) & (close < close.shift(1)) & vol_ok

    if use_vpa and {"poc", "vah", "val"}.issubset(bars.columns):
        poc = bars["poc"]
        vah = bars["vah"]
        val = bars["val"]
        # Mild VPA bias: boost longs when price is below POC or close to VAL
        vpa_long = (close < poc) | (close <= val + (vah - val) * 0.3)
        vpa_short = (close > poc) | (close >= vah - (vah - val) * 0.3)
        long_entry = long_base & vpa_long
        short_entry = short_base & vpa_short
    else:
        long_entry = long_base
        short_entry = short_base

    # Exit near VWAP
    long_exit = (vwap_z >= z_target)
    short_exit = (vwap_z <= -z_target)

    long_entry = long_entry & ~short_entry
    short_entry = short_entry & ~long_entry

    return (
        long_entry.fillna(False),
        short_entry.fillna(False),
        long_exit.fillna(False),
        short_exit.fillna(False),
    )


def add_time_features(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["hour"] = df.index.hour
    df["day_of_week"] = df.index.dayofweek
    df["session"] = np.where(
        (df["hour"] >= 13) & (df["hour"] <= 20), "RTH", "ETH"   # rough UTC mapping for US session
    )
    return df


def run_backtest(bars: pd.DataFrame, fee: float = 0.00015, slippage: float = 0.0001, use_vpa: bool = True):
    """Core vectorbt run + stats."""
    long_entries, short_entries, long_exits, short_exits = build_vwap_reversion_signals(bars, use_vpa=use_vpa)

    # vectorbt expects boolean series aligned to price
    close = bars["close"]

    pf = vbt.Portfolio.from_signals(
        close=close,
        entries=long_entries,
        exits=long_exits,
        short_entries=short_entries,
        short_exits=short_exits,
        freq="1min",
        init_cash=100_000,
        fees=fee,
        slippage=slippage,
        size=1,
        # Hard risk management so losers don't run for hours
        sl_stop=0.0035,   # ~35bp stop loss (NQ ~10 points at 29000)
        tp_stop=0.0018,   # ~18bp take profit (asymmetric to try for positive EV)
    )

    stats = pf.stats()
    print("\n" + "=" * 60)
    print("VECTORBT PORTFOLIO STATS")
    print("=" * 60)
    print(stats)

    trades = pf.trades
    print(f"\nTotal trades: {len(trades)}")
    if len(trades) > 0:
        # vectorbt sometimes exposes these as properties or methods
        wr = trades.win_rate
        if callable(wr):
            wr = wr()
        pfct = getattr(trades, "profit_factor", None)
        if callable(pfct):
            pfct = pfct()
        expct = getattr(trades, "expectancy", None)
        if callable(expct):
            expct = expct()

        print("Win rate:      ", round(wr * 100, 1), "%" if isinstance(wr, (int, float)) else wr)
        print("Profit factor: ", round(pfct, 2) if pfct else "see stats above")
        print("Expectancy:    ", round(expct, 2) if expct else "see stats above")

    # Safe max drawdown
    mdd = pf.max_drawdown
    if callable(mdd):
        mdd = mdd()
    print("Max DD:        ", round(mdd * 100, 2), "%")

    return pf


def analyze_patterns(bars: pd.DataFrame, pf: vbt.Portfolio):
    """Deeper analysis to understand what produces the best trades."""
    print("\n" + "=" * 60)
    print("PATTERN ANALYSIS — What makes the best trades?")
    print("=" * 60)

    trades_df = pf.trades.records_readable
    if trades_df.empty:
        print("No trades generated in this run.")
        return

    # Merge entry bar info
    trades_df["entry_time"] = pd.to_datetime(trades_df["Entry Timestamp"], utc=True)
    bars_with_time = add_time_features(bars.copy())
    bars_with_time["entry_z"] = bars_with_time["vwap_z"]

    merged = trades_df.merge(
        bars_with_time[["hour", "day_of_week", "session", "vwap_z", "volume"]],
        left_on="entry_time",
        right_index=True,
        how="left",
        suffixes=("", "_entry"),
    )

    # Rename for clarity
    merged = merged.rename(columns={"vwap_z": "entry_z"})

    print("\n--- Overall ---")
    print(f"Total closed trades: {len(merged)}")
    print(f"Positive PnL trades: {(merged['PnL'] > 0).sum()}")

    # By hour of day
    print("\n--- By Hour (UTC) ---")
    by_hour = merged.groupby("hour").agg(
        trades=("PnL", "count"),
        win_rate=("PnL", lambda x: (x > 0).mean()),
        avg_pnl=("PnL", "mean"),
    ).round(2)
    print(by_hour.sort_values("avg_pnl", ascending=False).head(8))

    # By deviation at entry (z-score buckets)
    print("\n--- By Entry Z-score bucket (how far from VWAP) ---")
    merged["z_bucket"] = pd.cut(
        merged["entry_z"].abs(),
        bins=[0, 0.8, 1.2, 1.6, 2.5, 10],
        labels=["<0.8σ", "0.8-1.2σ", "1.2-1.6σ", "1.6-2.5σ", ">2.5σ"],
    )
    by_z = merged.groupby("z_bucket", observed=True).agg(
        trades=("PnL", "count"),
        win_rate=("PnL", lambda x: (x > 0).mean()),
        avg_pnl=("PnL", "mean"),
    ).round(3)
    print(by_z)

    # By session type
    print("\n--- By Session (rough RTH vs ETH) ---")
    by_session = merged.groupby("session").agg(
        trades=("PnL", "count"),
        win_rate=("PnL", lambda x: (x > 0).mean()),
        avg_pnl=("PnL", "mean"),
    ).round(2)
    print(by_session)

    # Best individual trades
    print("\n--- Top 5 winning trades (by PnL) ---")
    top_wins = merged.nlargest(5, "PnL")[["entry_time", "hour", "entry_z", "PnL", "Return"]]
    print(top_wins)

    print("\n--- Worst 3 losing trades ---")
    top_losses = merged.nsmallest(3, "PnL")[["entry_time", "hour", "entry_z", "PnL"]]
    print(top_losses)

    # Look for promising regimes
    extreme = merged[merged["entry_z"].abs() > 1.5]
    if len(extreme) > 0:
        print(f"\n[Insight] Extreme deviation entries (|z| > 1.5):")
        print(f"  Count={len(extreme)}, Win rate={(extreme['PnL']>0).mean()*100:.1f}%, Avg PnL={extreme['PnL'].mean():.2f}")

    peak_hours = merged[merged["hour"].isin([13,14,15,16,17,18,19,20])]
    if len(peak_hours) > 5:
        print(f"\n[Insight] Peak liquidity hours (13-20 UTC):")
        print(f"  Count={len(peak_hours)}, Win rate={(peak_hours['PnL']>0).mean()*100:.1f}%, Avg PnL={peak_hours['PnL'].mean():.2f}")


def main(symbol: str = "NQ", data: str = "recent"):
    print("scalp_edge — VWAP Reversion Vectorized Backtest")
    print("-" * 60)

    bars = load_sample_data(symbol, data=data)
    print(f"\nLoaded {len(bars)} 1-min bars for {bars['symbol'].iloc[0]}")
    print(f"Range: {bars.index.min()} → {bars.index.max()}")

    # Quick data sanity
    print("\nSample with VWAP features:")
    print(bars[["close", "vwap", "vwap_z", "volume"]].tail(3))

    pf = run_backtest(bars, use_vpa=True)

    analyze_patterns(bars, pf)

    print("\n" + "=" * 60)
    print("Done. All backtesting uses local pre-cached data in data/backtest_cache/.")
    print("Iterate here: tune build_vwap_reversion_signals(), session VWAP, VPA filters.")
    print("Next: CVD, walk-forward, costs tuning, live monitoring.")
    print("=" * 60)


def run_for_symbols(symbols=("ES", "NQ"), data: str = "recent"):
    """Convenience: run the full pipeline for multiple symbols."""
    results = {}
    for sym in symbols:
        print(f"\n{'='*70}\nRUNNING FOR {sym}\n{'='*70}")
        try:
            bars = load_sample_data(sym, data=data)
            if len(bars) < 50:
                print(f"Skipping {sym}: not enough bars")
                continue
            pf = run_backtest(bars)
            analyze_patterns(bars, pf)
            results[sym] = {"bars": len(bars), "trades": len(pf.trades.records) if hasattr(pf.trades, "records") else "see above"}
        except Exception as e:
            print(f"Error for {sym}: {e}")
    return results


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="scalp_edge vectorized backtester (ES + NQ)")
    parser.add_argument("--symbol", default=None, choices=["NQ", "ES"], help="Single symbol (omit for both)")
    parser.add_argument(
        "--data", default="recent",
        choices=["recent", "nq_2026", "multi", "all"],
        help="Which cached dataset (recent=fast NQ slice; multi for ES+NQ history)"
    )
    parser.add_argument("--both", action="store_true", help="Force run for both ES and NQ")
    args = parser.parse_args()

    if args.both or args.symbol is None:
        run_for_symbols(("ES", "NQ"), data=args.data)
    else:
        main(symbol=args.symbol, data=args.data)


if __name__ == "__main__":
    main()
