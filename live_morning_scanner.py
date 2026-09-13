#!/usr/bin/env python3
"""
Live Morning OR 5min Scalp Scanner

Runs during market hours (focused on 9:30-11:30 and 10:00-11:30 ET windows).

- Subscribes to live 1m (aggregated to 5min) or replays historical.
- Maintains per-day state: OR levels, session VWAP + z, 3w high, open position.
- Entry signals ONLY inside the morning windows.
- On signal: paper log + track open_position.
- Monitors open positions for TP (1.5R/2.5R), SL (OR low), or hard EOD flat at 16:00 ET.
- Only 1 entry per symbol per day/window.
- Clean exit after ~16:15 ET (no overnight).
- All activity logged to data/signals.db.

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

def add_et_columns(bars: pd.DataFrame) -> pd.DataFrame:
    """Add ET time columns."""
    df = bars.copy()
    et = 'America/New_York'
    df['et'] = df.index.tz_convert(et) if df.index.tz is not None else pd.to_datetime(df.index).tz_localize('UTC').tz_convert(et)
    df['et_date'] = df['et'].dt.date
    df['et_time'] = df['et'].dt.time
    df['et_hour'] = df['et'].dt.hour
    return df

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
        self.open_position = None  # {'entry': , 'stop': , 't1':, 't2':, 'entry_time': }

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
        self.open_position = None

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

    def open_position_from_setup(self, setup, entry_price):
        risk = abs(entry_price - setup.stop_price)
        self.open_position = {
            'entry': entry_price,
            'stop': setup.stop_price,
            't1': entry_price + 1.5 * risk,
            't2': entry_price + 2.5 * risk,
            'entry_time': self.bars_today[-1]['et_time'] if self.bars_today else None,
            'setup': setup
        }
        self.has_entered = True

    def check_open_position(self, bar):
        """Check if current bar hits TP/SL for open position. Returns realized_r and outcome or None."""
        if not self.open_position:
            return None

        pos = self.open_position
        high = bar['high']
        low = bar['low']
        close = bar['close']
        entry = pos['entry']
        stop = pos['stop']
        t1 = pos['t1']
        t2 = pos['t2']

        # Long only for now
        if low <= stop:
            realized = (stop - entry) / (entry - stop)   # should be -1.0
            outcome = 'stopped'
            self._resolve_position(realized, outcome, close)
            return realized, outcome

        if high >= t2:
            realized = (t2 - entry) / (entry - stop)
            outcome = 'target2'
            self._resolve_position(realized, outcome, close)
            return realized, outcome

        if high >= t1:
            # Could partial, but for logging we can note partial or just continue
            # For simplicity, we continue until t2 or stop or EOD
            pass

        return None

    def _resolve_position(self, realized_r, outcome, close_price):
        if not self.open_position:
            return
        pos = self.open_position
        setup = pos['setup']
        log_paper_trade(
            symbol=self.symbol,
            direction=setup.direction,
            price=close_price,
            qty=1,
            comment=f"RESOLVED {outcome} realized_r={realized_r:.2f} entry={pos['entry']:.2f} stop={pos['stop']:.2f} t1={pos['t1']:.2f} t2={pos['t2']:.2f}"
        )
        print(f"[{self.current_date}] Position resolved: {outcome} R={realized_r:.2f}")
        self.open_position = None
        self.has_entered = False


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


def fetch_three_week_high(symbol):
    """Highest high of the last ~15 sessions from Databento daily bars. None on failure (rules then skip signals)."""
    try:
        import databento as db
        end = get_current_et().date()
        data = db.Historical(key=DATABENTO_API_KEY).timeseries.get_range(
            dataset="GLBX.MDP3",
            schema="ohlcv-1d",
            symbols=[f"{symbol}.c.0"],
            stype_in="continuous",
            start=(end - timedelta(days=21)).isoformat(),
            end=end.isoformat(),
        )
        df = data.to_df()  # prices converted to floats
        high = float(df["high"].max()) if len(df) else None
        print(f"3-week high for {symbol}: {high} ({len(df)} daily bars)")
        return high
    except Exception as e:
        print(f"WARNING: could not fetch 3-week high, signals disabled until next refresh: {e}")
        return None


def run_live_mode(symbol, slippage=0.25):
    """Real live mode using Databento Live. Subscribes to ohlcv-1m and aggregates to 5min bars."""
    if not DATABENTO_API_KEY:
        print("ERROR: No Databento API key found in .env (DATABENTO_API_KEY or DATABENTO_API_KEy)")
        return

    print(f"Starting LIVE mode for {symbol}.")
    print("Entry signals only in morning window. Open positions monitored until 16:00 ET EOD.")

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
        stype_in="continuous",  # required for NQ.c.0-style rolling front-month symbols
    )

    state = MorningState(symbol)
    state.three_week_high = fetch_three_week_high(symbol)

    # 1m to 5m aggregator
    min_buffer = []
    current_5m_floor = None

    def on_5m_bar(bar_dict):
        """Process a completed 5min bar."""
        nonlocal state
        now_et = get_current_et()
        d = now_et.date()
        if state.current_date != d:
            state.reset_for_new_day(d)
            state.three_week_high = fetch_three_week_high(symbol)

        state.update_bar(bar_dict)

        # Always check for resolution of open position (even after window, till EOD)
        if state.open_position:
            result = state.check_open_position(bar_dict)
            if result:
                # resolved
                pass

        # Force EOD close at 16:00
        if now_et.time() >= dtime(16, 0) and state.open_position:
            pos = state.open_position
            close_price = bar_dict['close']
            entry = pos['entry']
            risk = abs(entry - pos['stop'])
            realized = (close_price - entry) / risk if risk > 0 else 0
            state._resolve_position(realized, 'eod_close', close_price)
            return

        window = is_in_window(now_et)
        if not window:
            return

        if state.open_position:
            return

        setup = state.check_signal(bar_dict)
        if setup:
            entry = bar_dict["close"] + slippage
            state.open_position_from_setup(setup, entry)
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

    recent_bars = []
    bars_seen = 0
    last_heartbeat = time.time()

    def print_status(bars, st, now):
        if not (dtime(9,0) <= now.time() <= dtime(16,30)):
            return
        print(f"\n[{now.strftime('%H:%M:%S')} ET] --- Status ---")
        print(f"OR High/Low: {st.or_high} / {st.or_low}")
        print(f"Session VWAP: {st.session_vwap:.2f}  vwap_z: {st.get_vwap_z():.2f}")
        print(f"3W High: {st.three_week_high}   Has entered: {st.has_entered}")
        if st.open_position:
            p = st.open_position
            print(f"Open Pos: entry={p['entry']:.2f} stop={p['stop']:.2f} t1={p.get('t1',0):.2f} t2={p.get('t2',0):.2f}")
        else:
            print("No open position")
        print("Last 10 5m bars:")
        for b in bars[-10:]:
            print(f"  {b['et_time']} O={b['open']:.2f} H={b['high']:.2f} L={b['low']:.2f} C={b['close']:.2f} V={b.get('volume',0)}")
        print("----------------\n")

    for record in live:
        try:
            ts = pd.to_datetime(record.ts_event, unit="ns", utc=True).tz_convert(ET)
            now_et = get_current_et()

            # Heartbeat every 15 min so a silent feed is visible in journalctl
            if time.time() - last_heartbeat >= 900:
                print(f"[{now_et.strftime('%Y-%m-%d %H:%M')} ET] heartbeat: {bars_seen} 1m bars in last 15 min")
                bars_seen = 0
                last_heartbeat = time.time()

            # Skip any non-bar records from Databento (SystemMsg, SymbolMappingMsg, heartbeats, etc.)
            if not hasattr(record, "pretty_close"):
                if hasattr(record, "msg") and "Heartbeat" not in record.msg:
                    print(f"[databento] {record.msg}")
                continue
            bars_seen += 1

            # Keep processing bars during RTH (9:00-16:30) to support position monitoring till EOD
            if not (dtime(9,0) <= now_et.time() <= dtime(16,30)):
                continue

            five_min_floor = ts.floor("5min")

            # OHLCV fields are fixed-point ints (1e-9); pretty_* are float prices
            bar_1m = {
                "open": record.pretty_open,
                "high": record.pretty_high,
                "low": record.pretty_low,
                "close": record.pretty_close,
                "volume": record.volume,
                "et_time": ts.time(),
            }

            if current_5m_floor is None or five_min_floor != current_5m_floor:
                if min_buffer:
                    o = min_buffer[0]["open"]
                    h = max(b["high"] for b in min_buffer)
                    l = min(b["low"] for b in min_buffer)
                    c = min_buffer[-1]["close"]
                    v = sum(b["volume"] for b in min_buffer)
                    completed_bar = {
                        "open": o, "high": h, "low": l, "close": c, "volume": v,
                        "et_time": min_buffer[0]["et_time"],
                    }
                    on_5m_bar(completed_bar)
                    recent_bars.append(completed_bar)
                    print_status(recent_bars, state, now_et)
                min_buffer = []
                current_5m_floor = five_min_floor

            min_buffer.append(bar_1m)

            # Keep the feed alive until after EOD so we can resolve open positions
            if now_et.time() > dtime(16, 15):
                print("Past EOD, shutting down for today.")
                break

        except Exception as e:
            # Only log real errors, not the expected non-bar records
            if "SystemMsg" not in str(e) and "has no attribute" not in str(e):
                print(f"Error processing record: {e}")
            continue

    if state.open_position:
        # Force EOD close using last known close if not already resolved
        last_close = min_buffer[-1]['close'] if min_buffer else 0
        # The force close at exactly 16:00 is handled inside on_5m_bar
        pass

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