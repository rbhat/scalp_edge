#!/usr/bin/env python3
"""
Live Morning OR 5min Scalp Scanner

Runs during market hours (focused on 9:30-11:30 and 10:00-11:30 ET windows).

- Subscribes to live 5min data (or replays historical as "live").
- Maintains per-day state: OR levels, session VWAP + z, 3w high.
- On each new 5min bar in the post-OR period:
  - Calls the rule check functions from src/strategies/morning_or_rules.py
  - On signal: logs via paper system, prints alert.
- Only 1 signal per symbol per window.
- Flat by end of window (no hold to full close).

Forward testing strategy:
- Entry signals generated only in the morning window (on 5min breakout + filters).
- Once open: hold the trade till it resolves by TP, SL or end of day (16:00 ET flat).
- No averaging in.
- No carry to next trading day.
- Stop at OR low.
- Scale at 1.5R / 2.5R if desired, or let run to EOD.

To run "live" during market hours:
  caffeinate -i python live_morning_scanner.py --mode live

For testing (replay historical as live):
  python live_morning_scanner.py --mode replay --start 2026-05-01 --end 2026-05-10

When Databento live key is available, switch to live mode.

Requirements:
- The DBN caches for replay mode.
- For true live: Databento live key + pip install databento (live client).
"""

import argparse
import os
import time
from datetime import datetime, time as dtime, timedelta
import pandas as pd
import pytz
import sys
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()
DATABENTO_API_KEY = os.getenv("DATABENTO_API_KEY") or os.getenv("DATABENTO_API_KEy")

sys.path.insert(0, str(Path(__file__).parent))

from src.strategies.morning_or_rules import check_nq_set2_long, check_es_set2_long
from monitoring.live_monitor import paper_trade_setup, log_paper_trade
from src.data.loader import load_bars, add_vwap

ET = pytz.timezone("America/New_York")

# Window definitions
SET2_OR_START = dtime(9, 30)
SET2_OR_END = dtime(9, 45)
SET2_WINDOW_END = dtime(11, 30)

SET1_OR_START = dtime(10, 0)
SET1_OR_END = dtime(10, 30)
SET1_WINDOW_END = dtime(11, 30)


def get_current_et():
    return datetime.now(ET)


def is_in_window(now_et):
    """Check if we are in one of the active trading windows."""
    t = now_et.time()
    # Set2 window
    if SET2_OR_START <= t < SET2_WINDOW_END:
        return "set2"
    # Set1 window (overlaps a bit, but ok)
    if SET1_OR_START <= t < SET1_WINDOW_END:
        return "set1"
    return None


class MorningState:
    """Per-day state for OR, vwap, etc."""
    def __init__(self, symbol):
        self.symbol = symbol
        self.current_date = None
        self.or_high = None
        self.or_low = None
        self.in_or_period = False
        self.post_or = False
        self.has_entered = False
        self.session_vwap = None
        self.session_vol = 0
        self.three_week_high = None  # Preloaded or updated
        self.bars_today = []  # for vwap calc if needed

    def reset_for_new_day(self, d):
        self.current_date = d
        self.or_high = None
        self.or_low = None
        self.in_or_period = False
        self.post_or = False
        self.has_entered = False
        self.session_vwap = None
        self.session_vol = 0
        self.bars_today = []

    def update_bar(self, bar):
        """bar: dict with 'high', 'low', 'close', 'volume', 'et_time' """
        ts = bar['et_time']
        h, l, c, v = bar['high'], bar['low'], bar['close'], bar.get('volume', 1)

        # Session VWAP update (typical price)
        tp = (h + l + c) / 3
        if self.session_vol == 0:
            self.session_vwap = tp
            self.session_vol = v
            return
        self.session_vol += v
        self.session_vwap = (self.session_vwap * (self.session_vol - v) + tp * v) / self.session_vol

        self.bars_today.append(bar)

        # OR logic for Set2 (primary)
        if SET2_OR_START <= ts < SET2_OR_END:
            self.in_or_period = True
            if self.or_high is None or h > self.or_high:
                self.or_high = h
            if self.or_low is None or l < self.or_low:
                self.or_low = l
        elif ts >= SET2_OR_END:
            self.in_or_period = False
            self.post_or = True

        # Also handle Set1 if needed
        if SET1_OR_START <= ts < SET1_OR_END:
            self.in_or_period = True
            # similar update, but we prioritize Set2

    def get_vwap_z(self, lookback=30):
        """Simple rolling z vs session vwap using recent closes."""
        if len(self.bars_today) < 5 or self.session_vwap is None:
            return 0.0
        recent = [b['close'] for b in self.bars_today[-lookback:]]
        mean = sum(recent) / len(recent)
        var = sum((x - mean)**2 for x in recent) / len(recent)
        std = var ** 0.5
        if std == 0:
            return 0.0
        return (self.bars_today[-1]['close'] - self.session_vwap) / std

    def check_signal(self, bar):
        """Check if we should enter now."""
        if self.has_entered or not self.post_or or self.or_high is None:
            return None

        current_vwap_z = self.get_vwap_z()
        three_w = self.three_week_high or 0

        single = pd.DataFrame([{
            'close': bar['close'],
            'high': bar['high'],
            'low': bar['low'],
            'et_time': bar['et_time']
        }])

        if self.symbol == "NQ":
            return check_nq_set2_long(single, self.or_high, self.or_low, three_w, current_vwap_z)
        else:
            return check_es_set2_long(single, self.or_high, self.or_low, three_w, current_vwap_z)


def load_historical_5min(symbol, start, end):
    """Load 5min for replay. Returns df with et columns."""
    if symbol == "ES":
        files = ["data/backtest_cache/GLBX.MDP3__ES-NQ__2025-09-01__2026-06-06.trades.dbn.zst"]
    else:
        files = ["data/backtest_cache/GLBX.MDP3__NQ__2026-01-01__2026-06-06.trades.dbn.zst"]

    bars = load_bars(symbol, files=files, timeframe="5min", start=start, end=end)
    bars = add_vwap(bars)
    # inline et columns
    et = 'America/New_York'
    bars['et'] = bars.index.tz_convert(et) if bars.index.tz is not None else pd.to_datetime(bars.index).tz_localize('UTC').tz_convert(et)
    bars['et_date'] = bars['et'].dt.date
    bars['et_time'] = bars['et'].dt.time
    bars['et_hour'] = bars['et'].dt.hour
    return bars


def run_replay_mode(symbol, start, end, slippage=0.25):
    """Replay historical bars as if they were live."""
    print(f"Starting REPLAY mode for {symbol} from {start} to {end}")
    bars = load_historical_5min(symbol, start, end)
    bars = bars.reset_index()  # ts_event as column if needed

    state = MorningState(symbol)
    # Precompute 3w high for simplicity (in real live, update daily)
    state.three_week_high = bars['high'].rolling(15*3).max().iloc[-1]  # rough

    for _, row in bars.iterrows():
        et_t = row['et_time']
        d = row['et_date']

        # "New day" detection
        if state.current_date != d:
            state.reset_for_new_day(d)

        bar = {
            'high': row['high'],
            'low': row['low'],
            'close': row['close'],
            'volume': row.get('volume', 1),
            'et_time': et_t
        }

        state.update_bar(bar)

        now_et = datetime.combine(d, et_t)  # fake now
        window = is_in_window(now_et)
        if not window or state.has_entered:
            continue

        setup = state.check_signal(bar)
        if setup:
            state.has_entered = True
            entry = bar['close'] + slippage
            # log
            paper_trade_setup(setup, slippage=0)  # already applied in entry
            log_paper_trade(
                symbol=symbol,
                direction="long",
                price=entry,
                qty=1,
                comment=f"REPLAY LIVE SIGNAL {d} {et_t} or_h={state.or_high} vwapz={state.get_vwap_z():.2f}"
            )
            print(f"[{d} {et_t}] SIGNAL: {setup.reason} @ {entry}")

    print("Replay complete.")


def run_live_mode(symbol, slippage=0.25):
    """Real live mode using Databento Live. Subscribes to ohlcv-1m and aggregates to 5min bars."""
    if not DATABENTO_API_KEY:
        print("ERROR: No Databento API key found in .env (DATABENTO_API_KEY or DATABENTO_API_KEy)")
        return

    print(f"Starting LIVE mode for {symbol} during active morning windows.")
    print("Connecting to Databento Live... (will only process signals in 9:30-11:30 ET windows)")

    try:
        from databento import Live
    except ImportError:
        print("ERROR: databento package not installed or version issue. pip install databento")
        return

    live = Live(key=DATABENTO_API_KEY)

    sym = f"{symbol}.c.0"
    live.subscribe(
        dataset="GLBX.MDP3",
        schema="ohlcv-1m",
        symbols=[sym],
    )

    state = MorningState(symbol)

    # Preload recent data for 3-week high (last ~25 trading days)
    try:
        preload_start = (datetime.now(ET) - timedelta(days=40)).strftime("%Y-%m-%d")
        preload_files = (
            ["data/backtest_cache/GLBX.MDP3__ES-NQ__2025-09-01__2026-06-06.trades.dbn.zst"]
            if symbol == "ES"
            else ["data/backtest_cache/GLBX.MDP3__NQ__2026-01-01__2026-06-06.trades.dbn.zst"]
        )
        preload = load_bars(symbol, files=preload_files, timeframe="5min", start=preload_start)
        preload = add_et_columns(preload)
        if len(preload) > 0:
            state.three_week_high = preload["high"].max()
            print(f"Preloaded approximate 3-week high: {state.three_week_high}")
    except Exception as e:
        print(f"Warning: could not preload 3w high: {e}")
        state.three_week_high = 0

    # 1m to 5m aggregator
    min_buffer = []
    current_5m_floor = None

    def on_5m_bar(bar_dict):
        """Process a completed 5min bar."""
        nonlocal state
        now_et = get_current_et()
        window = is_in_window(now_et)
        if not window:
            return

        d = now_et.date()
        if state.current_date != d:
            state.reset_for_new_day(d)

        state.update_bar(bar_dict)

        if state.has_entered:
            return

        setup = state.check_signal(bar_dict)
        if setup:
            state.has_entered = True
            entry = bar_dict["close"] + slippage
            paper_trade_setup(setup, slippage=0)
            log_paper_trade(
                symbol=symbol,
                direction="long",
                price=entry,
                qty=1,
                comment=f"LIVE SIGNAL {now_et} or_h={state.or_high} vwapz={state.get_vwap_z():.2f} 3w={state.three_week_high}",
            )
            print(f"[{now_et}] *** LIVE SIGNAL *** {setup.reason} @ {entry:.2f} (stop {setup.stop_price:.2f})")

    # Process incoming 1m records, aggregate to 5m
    print("Subscribed. Waiting for live data...")
    for record in live:
        try:
            ts = pd.to_datetime(record.ts_event, unit="ns", utc=True).tz_convert(ET)
            now_et = get_current_et()
            window = is_in_window(now_et)

            if not window:
                # Still drain the feed but don't act
                continue

            five_min_floor = ts.floor("5min")

            bar_1m = {
                "open": getattr(record, "open", record.close),
                "high": record.high,
                "low": record.low,
                "close": record.close,
                "volume": getattr(record, "volume", 0),
                "et_time": ts.time(),
            }

            if current_5m_floor is None or five_min_floor != current_5m_floor:
                if min_buffer:
                    o = min_buffer[0]["open"]
                    h = max(b["high"] for b in min_buffer)
                    l = min(b["low"] for b in min_buffer)
                    c = min_buffer[-1]["close"]
                    v = sum(b["volume"] for b in min_buffer)
                    on_5m_bar({
                        "open": o, "high": h, "low": l, "close": c, "volume": v,
                        "et_time": min_buffer[0]["et_time"],
                    })
                min_buffer = []
                current_5m_floor = five_min_floor

            min_buffer.append(bar_1m)

            # Check if we should exit after window
            if now_et.time() > dtime(11, 45):
                print("Past active window, shutting down for today.")
                break

        except Exception as e:
            print(f"Error processing record: {e}")
            continue

    # Clean exit after window
    try:
        live.stop()
    except:
        pass
    print("Live session ended for the day.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbol", default="NQ", choices=["NQ", "ES"])
    parser.add_argument("--mode", default="replay", choices=["replay", "live"])
    parser.add_argument("--start", default="2026-05-01")
    parser.add_argument("--end", default="2026-05-10")
    parser.add_argument("--slippage", type=float, default=0.25)
    args = parser.parse_args()

    if args.mode == "replay":
        run_replay_mode(args.symbol, args.start, args.end, args.slippage)
    else:
        run_live_mode(args.symbol, args.slippage)


if __name__ == "__main__":
    main()