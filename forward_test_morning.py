#!/usr/bin/env python3
"""
Forward-test harness for Morning 5min OR rules - proper bar-by-bar replay.

This does a true forward test simulation:
- Loads 5min bars from the DBN caches (full or sliced).
- Processes day by day in chronological order (no lookahead).
- For each day, identifies the OR in the window.
- On subsequent 5min bars, checks the exact rule conditions using on-the-fly computation.
- When a signal triggers, simulates entry with slippage.
- Scans forward bars to determine outcome (hit target, stop, or timeout at window end).
- Logs every decision and trade via the paper system (signals.db).
- At the end, reports detailed stats.

This can be extended to live by feeding bars one-by-one from a stream.

Usage examples:
  python forward_test_morning.py --symbol NQ --slippage 0.25 --start 2026-04-01 --end 2026-06-06
  python forward_test_morning.py --symbol ES --setup set2

Requires the rules in src/strategies/morning_or_rules.py
"""

import argparse
from datetime import time as dtime, date
import pandas as pd
import numpy as np
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from src.strategies.morning_or_rules import (
    check_nq_set2_long, check_es_set2_long, TradeSetup
)
from monitoring.live_monitor import paper_trade_setup, log_paper_trade
from src.data.loader import load_bars, add_vwap


def add_et_columns(bars: pd.DataFrame) -> pd.DataFrame:
    """Add ET time columns."""
    df = bars.copy()
    et = 'America/New_York'
    df['et'] = df.index.tz_convert(et) if df.index.tz is not None else pd.to_datetime(df.index).tz_localize('UTC').tz_convert(et)
    df['et_date'] = df['et'].dt.date
    df['et_time'] = df['et'].dt.time
    df['et_hour'] = df['et'].dt.hour
    return df


def compute_three_week_high(bars: pd.DataFrame) -> pd.DataFrame:
    """Compute 3-week high per day (max high of previous 3 weeks)."""
    df = bars.copy()
    daily_high = df.groupby('et_date')['high'].max().reset_index()
    daily_high['week'] = pd.to_datetime(daily_high['et_date']).dt.isocalendar().week
    daily_high['year'] = pd.to_datetime(daily_high['et_date']).dt.isocalendar().year
    
    weekly_high = daily_high.groupby(['year', 'week'])['high'].max().reset_index()
    weekly_high['3w_high'] = weekly_high['high'].rolling(3, min_periods=1).max().shift(1)
    
    df = df.merge(daily_high[['et_date', 'week', 'year']], on='et_date', how='left')
    df = df.merge(weekly_high[['year','week','3w_high']], on=['year','week'], how='left')
    df['three_week_high'] = df['3w_high'].ffill()
    return df


def simulate_path(post_bars: pd.DataFrame, entry: float, stop: float, t1: float, t2: float, direction: str = "long"):
    """Scan forward bars to find when target or stop is hit. Return realized R and outcome."""
    if len(post_bars) == 0:
        return 0.0, "timeout"
    
    risk = abs(entry - stop)
    if risk <= 0:
        return 0.0, "invalid"
    
    for _, bar in post_bars.iterrows():
        high = bar['high']
        low = bar['low']
        close = bar['close']
        
        if direction == "long":
            if low <= stop:
                return -1.0, "stopped"
            if high >= t2:
                return 2.5, "target2"
            if high >= t1:
                # For simplicity in harness, we can continue or count as partial. Here we let it run to t2 or end.
                pass
        # shorts omitted for now as per rules focus
    
    final_r = (close - entry) / risk if direction == "long" else (entry - close) / risk
    return final_r, "timeout"


def run_forward_test_replay(symbol: str = "NQ", slippage: float = 0.25, 
                            start: str = "2026-04-01", end: str = "2026-06-06"):
    """
    Main replay forward tester.
    Loads 5min data, processes chronologically, triggers on rules, simulates with slippage.
    """
    print(f"=== Forward Test Replay: {symbol} Set2 (main) ===")
    print(f"Period: {start} to {end}, slippage={slippage}")
    
    if symbol == "ES":
        files = ["data/backtest_cache/GLBX.MDP3__ES-NQ__2025-09-01__2026-06-06.trades.dbn.zst"]
    else:
        files = ["data/backtest_cache/GLBX.MDP3__NQ__2026-01-01__2026-06-06.trades.dbn.zst"]
    
    # Load broader to cover full day for EOD resolution (9am to 5pm ET approx)
    # The start/end params should cover the dates; we slice per day
    bars = load_bars(symbol, files=files, timeframe="5min", start=start, end=end)
    bars = add_vwap(bars, session_start_hour=22)
    bars = add_et_columns(bars)
    bars = compute_three_week_high(bars)
    
    print(f"Loaded {len(bars)} 5min bars")
    
    EOD_TIME = dtime(16, 0)
    
    trades = []
    for d, day_df in bars.groupby('et_date'):
        day_df = day_df.sort_values('et')
        
        # Full day slice for resolution (filter to reasonable RTH)
        full_day = day_df[(day_df.et_hour >= 8) & (day_df.et_hour < 17)]
        if len(full_day) < 20:
            continue
        
        # OR for Set2: 9:30-9:45
        or_mask = (full_day.et_time >= dtime(9,30)) & (full_day.et_time < dtime(9,45))
        or_df = full_day[or_mask]
        if or_df.empty:
            continue
        or_h = or_df['high'].max()
        or_l = or_df['low'].min()
        if or_h <= or_l:
            continue
        
        # Entry checks only in the window post-OR (up to ~10:30 to have room)
        entry_post_mask = (full_day.et_time >= dtime(9,45)) & (full_day.et_time < dtime(10, 30))
        entry_post_df = full_day[entry_post_mask]
        if entry_post_df.empty:
            continue
        
        # For simulation, all post OR till EOD
        sim_post_df = full_day[(full_day.et_time >= dtime(9,45)) & (full_day.et_time < EOD_TIME)]
        
        # Check each bar for signal (first one) - only generate entry in window
        for i in range(len(entry_post_df)):
            bar = entry_post_df.iloc[i]
            current_vwap_z = bar.get('vwap_z', 0)
            three_w = bar.get('three_week_high', 0)
            
            single_bar_df = pd.DataFrame([bar])
            setup = check_nq_set2_long(single_bar_df, or_h, or_l, three_w, current_vwap_z) if symbol == "NQ" else \
                    check_es_set2_long(single_bar_df, or_h, or_l, three_w, current_vwap_z)
            
            if setup is not None:
                entry = bar['close'] + slippage if setup.direction == "long" else bar['close'] - slippage
                stop = setup.stop_price
                risk = abs(entry - stop)
                t1 = entry + 1.5 * risk
                t2 = entry + 2.5 * risk
                
                # Find the position in sim_post for future
                # Use iloc from the entry_post index in full, but to simple, use time based or reindex
                entry_time = bar['et']
                future_bars = sim_post_df[sim_post_df['et'] > entry_time]
                realized_r, outcome = simulate_path(future_bars, entry, stop, t1, t2, setup.direction)
                
                adj_setup = TradeSetup(
                    symbol=setup.symbol,
                    direction=setup.direction,
                    entry_price=entry,
                    stop_price=stop,
                    target_1=t1,
                    target_2=t2,
                    risk=risk,
                    reason=setup.reason + f" | replay {d}",
                    window=setup.window
                )
                
                paper_trade_setup(adj_setup, slippage=0)
                
                log_paper_trade(
                    symbol=symbol,
                    direction=adj_setup.direction,
                    price=entry,
                    qty=1,
                    comment=f"FORWARD: date={d} or_h={or_h:.2f} or_l={or_l:.2f} realized_r={realized_r:.2f} outcome={outcome} vwapz={current_vwap_z:.2f} 3wh={three_w} (held to EOD or resolution)"
                )
                
                trades.append({
                    "date": str(d),
                    "symbol": symbol,
                    "entry": entry,
                    "stop": stop,
                    "realized_r": realized_r,
                    "outcome": outcome,
                    "or_size": or_h - or_l,
                    "vwap_z": current_vwap_z,
                    "three_w_high": three_w
                })
                
                break  # only first per day
    
    if not trades:
        print("No trades generated in this period.")
        return pd.DataFrame()
    
    trades_df = pd.DataFrame(trades)
    print(f"\n=== Forward Test Results ({len(trades_df)} trades) ===")
    print(trades_df.groupby('symbol')['realized_r'].agg(['count', 'mean', 'std']).round(2))
    print(f"Winrate (R>0): {(trades_df.realized_r > 0).mean()*100:.1f}%")
    print(f"Avg R: {trades_df.realized_r.mean():.2f}")
    print(f"Max R: {trades_df.realized_r.max():.2f}")
    print(f"% >=2R: {(trades_df.realized_r >= 2).mean()*100:.1f}%")
    
    out_name = f"data/backtest_cache/forward_test_{symbol}_{start}_{end}.csv"
    trades_df.to_csv(out_name, index=False)
    print(f"\nDetailed trades saved to {out_name}")
    print("All decisions logged to data/signals.db")
    
    return trades_df


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Forward test replay for 5m morning OR scalps")
    parser.add_argument("--symbol", default="NQ", choices=["NQ", "ES"])
    parser.add_argument("--slippage", type=float, default=0.25)
    parser.add_argument("--start", default="2026-04-01")
    parser.add_argument("--end", default="2026-06-06")
    args = parser.parse_args()
    
    run_forward_test_replay(args.symbol, args.slippage, args.start, args.end)