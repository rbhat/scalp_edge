#!/usr/bin/env python3
"""
Full Pattern Analysis for 5min High-R Scalps on ES and NQ

Focus windows (ET / America/New_York):
1. 10:00-11:30 ET , OR = first 30min (10:00-10:30) -- "late morning OR setup"
2. 9:30-11:30 ET , OR = first 15min (9:30-9:45)   -- "standard morning OR setup"

HTF context:
- Daily OHLC (previous day)
- Weekly OHLC (last 3 weeks high/low range)
- Monthly OHLC (current month so far)

Includes:
- Session VWAP + VPA (POC/VAH/VAL)
- NY / ET times
- Descriptive behavior + simulated high-R scalp trades (break OR, stop ~OR size or ATR, targets 1-3R+)
- Stats conditioned on HTF levels (above/below daily open, weekly high/low, monthly high/low, etc.)

Goal: Identify filters for profitable high R (2R+) 5min scalps in these windows.

Usage (after source activate.sh):
  python backtests/pattern_analysis_5min.py
"""

from __future__ import annotations
import sys
from pathlib import Path
from datetime import time

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.data.loader import load_bars, add_vwap, add_volume_profile

def load_clean_5min(symbol: str, start: str | None = None, end: str | None = None) -> pd.DataFrame:
    """Always load one symbol cleanly with strict validation.
    Never touches the raw .dbn.zst files.
    """
    cache_dir = Path("data/backtest_cache")

    if symbol.upper() == "ES":
        files = list(cache_dir.glob("*ES-NQ*.trades.dbn.zst"))
    else:
        files = sorted(cache_dir.glob(f"*_{symbol}*.trades.dbn.zst"))
        if not files:
            files = list(cache_dir.glob("*ES-NQ*.trades.dbn.zst"))

    bars = load_bars(symbol, files=files, timeframe="5min", start=start, end=end)
    bars = add_vwap(bars, session_start_hour=22)
    bars = add_volume_profile(bars)
    bars = add_et_columns(bars)
    bars = add_htf_levels(bars)
    return bars


# ----------------- Time helpers (ET) -----------------
ET_TZ = 'America/New_York'

def add_et_columns(bars: pd.DataFrame) -> pd.DataFrame:
    df = bars.copy()
    df['et'] = df.index.tz_convert(ET_TZ)
    df['et_date'] = df['et'].dt.date
    df['et_hour'] = df['et'].dt.hour
    df['et_minute'] = df['et'].dt.minute
    df['et_time'] = df['et'].dt.time
    return df

def between_time(df: pd.DataFrame, start: time, end: time) -> pd.DataFrame:
    """Filter using ET time."""
    return df[(df['et_time'] >= start) & (df['et_time'] < end)]


# ----------------- HTF levels -----------------
def add_htf_levels(bars: pd.DataFrame) -> pd.DataFrame:
    df = bars.copy()
    df['day'] = df['et_date']

    # Previous day OHLC
    daily = df.groupby('day').agg(
        day_open=('open', 'first'),
        day_high=('high', 'max'),
        day_low=('low', 'min'),
        day_close=('close', 'last')
    )
    prev_daily = daily.shift(1)
    df = df.join(prev_daily.add_prefix('prev_day_'), on='day')

    # Weekly (last 3 weeks high/low)
    df['week'] = df['et'].dt.isocalendar().week
    df['year'] = df['et'].dt.isocalendar().year
    weekly = df.groupby(['year', 'week']).agg(
        week_high=('high', 'max'),
        week_low=('low', 'min'),
        week_open=('open', 'first'),
        week_close=('close', 'last')
    )
    # Previous weeks
    weekly_shifted = weekly.shift(1)
    weekly_2 = weekly.shift(2)
    weekly_3 = weekly.shift(3)
    df = df.join(weekly_shifted.add_prefix('prev_week_'), on=['year', 'week'])
    df = df.join(weekly_2.add_prefix('week_2_'), on=['year', 'week'])
    df = df.join(weekly_3.add_prefix('week_3_'), on=['year', 'week'])

    # 3-week range high/low (rolling max of prev 3 week highs etc)
    df['three_week_high'] = df[['prev_week_week_high', 'week_2_week_high', 'week_3_week_high']].max(axis=1)
    df['three_week_low'] = df[['prev_week_week_low', 'week_2_week_low', 'week_3_week_low']].min(axis=1)

    # Monthly (current month so far - up to previous day)
    df['month'] = df['et'].dt.to_period('M')
    monthly = df.groupby('month').agg(
        month_open=('open', 'first'),
        month_high=('high', 'max'),
        month_low=('low', 'min'),
        month_close=('close', 'last')
    )
    # For "so far", we need cumulative within month. Simpler: use the monthly up to prev day.
    # Approximate by using the shifted monthly + intra-month adjustment.
    # For practicality: prev month + current month high/low up to day-1
    prev_month = monthly.shift(1)
    df = df.join(prev_month.add_prefix('prev_month_'), on='month')

    # Current month high/low up to previous day (simple cumulative for the month)
    df['cum_month_high'] = df.groupby('month')['high'].cummax()
    df['cum_month_low'] = df.groupby('month')['low'].cummin()
    # Shift one day for "previous"
    df['month_so_far_high'] = df.groupby('month')['cum_month_high'].shift(1)
    df['month_so_far_low'] = df.groupby('month')['cum_month_low'].shift(1)
    df['month_so_far_open'] = df.groupby('month')['open'].transform('first')  # month open

    # Clean
    for c in ['cum_month_high', 'cum_month_low']:
        if c in df.columns:
            df = df.drop(columns=[c])

    return df


# ----------------- OR and window analysis -----------------
def analyze_window(df: pd.DataFrame, 
                   window_name: str,
                   or_start: time, or_end: time,
                   analysis_start: time, analysis_end: time,
                   atr_period: int = 14) -> pd.DataFrame:
    """
    For each ET date, compute OR levels, then stats in the analysis window.
    Returns a per-day dataframe with many metrics + HTF tags.
    """
    results = []

    # Group by both date AND symbol — critical to prevent cross-symbol price pollution
    for (day, sym), day_df in df.groupby(['et_date', 'symbol']):
        if len(day_df) < 10:
            continue

        # OR
        or_df = between_time(day_df, or_start, or_end)
        if or_df.empty:
            continue
        or_high = or_df['high'].max()
        or_low = or_df['low'].min()
        or_mid = (or_high + or_low) / 2
        or_size = or_high - or_low
        if or_size <= 0:
            continue

        # Analysis window
        post_df = between_time(day_df, analysis_start, analysis_end)
        if post_df.empty:
            continue

        # Post OR behavior
        post_high = post_df['high'].max()
        post_low = post_df['low'].min()
        post_close = post_df['close'].iloc[-1]
        post_open = post_df['open'].iloc[0]

        # MFE / MAE in R (using OR size as risk unit)
        mfe_up = (post_high - post_open) / or_size if or_size > 0 else 0
        mfe_down = (post_open - post_low) / or_size if or_size > 0 else 0

        # Did it break OR?
        broke_high = post_high > or_high
        broke_low = post_low < or_low

        # ATR for risk (5min)
        atr = (day_df['high'] - day_df['low']).rolling(atr_period).mean().iloc[-1] if len(day_df) > atr_period else or_size
        atr_r = or_size / atr if atr > 0 else 1

        # HTF context at start of analysis (use first bar of post)
        first_post = post_df.iloc[0]
        above_prev_day_high = first_post['close'] > first_post.get('prev_day_day_high', np.nan)
        below_prev_day_low = first_post['close'] < first_post.get('prev_day_day_low', np.nan)
        above_daily_open = first_post['close'] > first_post.get('prev_day_day_open', np.nan)

        three_w_high = first_post.get('three_week_high', np.nan)
        three_w_low = first_post.get('three_week_low', np.nan)
        above_3w_high = first_post['close'] > three_w_high if pd.notna(three_w_high) else False
        below_3w_low = first_post['close'] < three_w_low if pd.notna(three_w_low) else False

        month_high = first_post.get('month_so_far_high', np.nan)
        month_low = first_post.get('month_so_far_low', np.nan)
        above_month_high = first_post['close'] > month_high if pd.notna(month_high) else False
        below_month_low = first_post['close'] < month_low if pd.notna(month_low) else False

        # VWAP / VPA at first post bar (if present)
        vwap_z = first_post.get('vwap_z', np.nan)
        in_va = first_post.get('in_value_area', np.nan)
        near_poc = abs(first_post['close'] - first_post.get('poc', first_post['close'])) / or_size if or_size > 0 else np.nan

        # Simple high-R scalp sim (long bias example + short)
        # Long: break OR high on first 5min bar close in post window, stop = or_low, target 2R and 3R
        long_entry_price = None
        long_r_multiple = None
        for i in range(len(post_df)):
            bar = post_df.iloc[i]
            if bar['close'] > or_high and long_entry_price is None:
                long_entry_price = bar['close']
                risk = long_entry_price - or_low
                if risk <= 0: break
                # Look forward for hit 2R or stop
                for j in range(i, len(post_df)):
                    fut = post_df.iloc[j]
                    if fut['low'] <= long_entry_price - risk:  # 1R stop? Wait, stop at or_low = entry - risk
                        long_r_multiple = -1.0
                        break
                    if fut['high'] >= long_entry_price + 2 * risk:
                        long_r_multiple = 2.0
                        break
                    if fut['high'] >= long_entry_price + 3 * risk:
                        long_r_multiple = 3.0
                        break
                else:
                    # end of window
                    long_r_multiple = (post_close - long_entry_price) / risk
                break

        # Symmetric short
        short_entry_price = None
        short_r_multiple = None
        for i in range(len(post_df)):
            bar = post_df.iloc[i]
            if bar['close'] < or_low and short_entry_price is None:
                short_entry_price = bar['close']
                risk = or_high - short_entry_price
                if risk <= 0: break
                for j in range(i, len(post_df)):
                    fut = post_df.iloc[j]
                    if fut['high'] >= short_entry_price + risk:
                        short_r_multiple = -1.0
                        break
                    if fut['low'] <= short_entry_price - 2 * risk:
                        short_r_multiple = 2.0
                        break
                    if fut['low'] <= short_entry_price - 3 * risk:
                        short_r_multiple = 3.0
                        break
                else:
                    short_r_multiple = (short_entry_price - post_close) / risk
                break

        results.append({
            'symbol': sym,
            'date': day,
            'window': window_name,
            'or_high': or_high,
            'or_low': or_low,
            'or_size': or_size,
            'post_high': post_high,
            'post_low': post_low,
            'post_close': post_close,
            'broke_or_high': broke_high,
            'broke_or_low': broke_low,
            'mfe_up_r': mfe_up,
            'mfe_down_r': mfe_down,
            'long_r': long_r_multiple,
            'short_r': short_r_multiple,
            'above_prev_day_high': above_prev_day_high,
            'below_prev_day_low': below_prev_day_low,
            'above_daily_open': above_daily_open,
            'above_3w_high': above_3w_high,
            'below_3w_low': below_3w_low,
            'above_month_high': above_month_high,
            'below_month_low': below_month_low,
            'vwap_z_entry': vwap_z,
            'in_va_entry': in_va,
            'near_poc_r': near_poc,
        })

    return pd.DataFrame(results)


def summarize(results_df: pd.DataFrame, name: str):
    print(f"\n{'='*70}")
    print(f"RESULTS: {name}")
    print('='*70)
    if results_df.empty:
        print("No data")
        return

    for sym in results_df['symbol'].unique():
        sym_df = results_df[results_df['symbol'] == sym]
        print(f"\n--- {sym} ({len(sym_df)} days) ---")

        # Overall behavior
        print(f"  Broke OR high: {sym_df['broke_or_high'].mean()*100:.1f}% of days")
        print(f"  Broke OR low : {sym_df['broke_or_low'].mean()*100:.1f}% of days")
        print(f"  Avg MFE up (R): {sym_df['mfe_up_r'].mean():.2f}")
        print(f"  Avg MFE down (R): {sym_df['mfe_down_r'].mean():.2f}")

        # Simulated high R trades
        longs = sym_df['long_r'].dropna()
        shorts = sym_df['short_r'].dropna()
        print(f"  Long setups (OR break): {len(longs)}")
        if len(longs) > 0:
            print(f"    Winrate (R>0): {(longs > 0).mean()*100:.1f}%")
            print(f"    Avg R: {longs.mean():.2f}")
            print(f"    % >=2R: {(longs >= 2).mean()*100:.1f}%   % >=3R: {(longs >= 3).mean()*100:.1f}%")
            print(f"    Expectancy (avg R): {longs.mean():.2f}")

        print(f"  Short setups (OR break): {len(shorts)}")
        if len(shorts) > 0:
            print(f"    Winrate (R>0): {(shorts > 0).mean()*100:.1f}%")
            print(f"    Avg R: {shorts.mean():.2f}")
            print(f"    % >=2R: {(shorts >= 2).mean()*100:.1f}%   % >=3R: {(shorts >= 3).mean()*100:.1f}%")

        # HTF conditioned
        print("\n  --- Conditioned on HTF ---")
        for cond in ['above_prev_day_high', 'below_prev_day_low', 'above_daily_open',
                     'above_3w_high', 'below_3w_low', 'above_month_high', 'below_month_low']:
            sub = sym_df[sym_df[cond] == True]
            if len(sub) > 3:
                l = sub['long_r'].dropna()
                s = sub['short_r'].dropna()
                print(f"    {cond}: {len(sub)} days | long avgR={l.mean():.2f} (n={len(l)}) | short avgR={s.mean():.2f} (n={len(s)})")

        # VWAP / VPA context (rough)
        if 'vwap_z_entry' in sym_df.columns:
            vwap_pos = sym_df[sym_df['vwap_z_entry'] > 0.5]
            if len(vwap_pos) > 3:
                print(f"    Above VWAP (z>0.5) at entry window: long avgR ~ {vwap_pos['long_r'].mean():.2f}")


def main():
    print("5min Scalp Pattern Analysis — ES + NQ (NY/ET times + HTF)")
    print("Loading 5min bars + VWAP + VPA **cleanly and separately** (strict filtering enforced)...\n")

    # === Clean separate loads only. Loader now has hard validation. ===
    # NOTE: For credible 5m scalp stats we want MANY more days than 17-19.
    # The previous narrow windows were only for fast iteration.
    # Using as much history as practical here.
    # ES main history
    # Use as much history as the caches have (no narrow start) so we get hundreds of days
    # for credible 5m OR scalp stats. (Loading full files takes time.)
    bars_es = load_clean_5min("ES", start=None, end="2026-06-06")
    print(f"ES 5min bars loaded: {len(bars_es)}")

    bars_nq = load_clean_5min("NQ", start=None, end="2026-06-10")
    print(f"NQ 5min bars loaded: {len(bars_nq)}")

    all_bars = pd.concat([bars_es, bars_nq])

    # ----------------- Setup 1: 10:00-11:30 with 30min OR -----------------
    print("\n" + "="*70)
    print("SETUP 1: 10:00-11:30 ET  |  OR first 30min (10:00-10:30)")
    or_start1 = time(10, 0)
    or_end1 = time(10, 30)
    analysis_start1 = time(10, 30)
    analysis_end1 = time(11, 30)

    res1 = analyze_window(all_bars, "10-1130_30minOR", or_start1, or_end1, analysis_start1, analysis_end1)
    summarize(res1, "Setup 1: 10:00-11:30 ET (30min OR)")

    # ----------------- Setup 2: 9:30-11:30 after first 15min -----------------
    print("\n" + "="*70)
    print("SETUP 2: 9:30-11:30 ET  |  after first 15min OR (9:30-9:45)")
    or_start2 = time(9, 30)
    or_end2 = time(9, 45)
    analysis_start2 = time(9, 45)
    analysis_end2 = time(11, 30)

    res2 = analyze_window(all_bars, "930-1130_15minOR", or_start2, or_end2, analysis_start2, analysis_end2)
    summarize(res2, "Setup 2: 9:30-11:30 ET after 15min OR")

    # === Clean outputs (never pollute with mixed-symbol bad data) ===
    res1.to_csv("data/backtest_cache/analysis_set1_esnq.csv", index=False)
    res2.to_csv("data/backtest_cache/analysis_set2_esnq.csv", index=False)
    print("\nSaved clean combined results to:")
    print("  data/backtest_cache/analysis_set1_esnq.csv")
    print("  data/backtest_cache/analysis_set2_esnq.csv")

    # Optional: per-symbol for easier consumption
    for sym in ["ES", "NQ"]:
        res1[res1.symbol == sym].to_csv(f"data/backtest_cache/analysis_set1_{sym.lower()}.csv", index=False)
        res2[res2.symbol == sym].to_csv(f"data/backtest_cache/analysis_set2_{sym.lower()}.csv", index=False)

    print("\n" + "="*70)
    print("Analysis complete. All data loaded with strict per-symbol + price-range validation.")
    print("Raw downloaded .dbn.zst files were never modified.")
    print("Use the CSVs in data/backtest_cache/ for the two requested 5min OR setups.")
    print("="*70)


if __name__ == "__main__":
    main()