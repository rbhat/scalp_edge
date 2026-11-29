#!/usr/bin/env python3
"""
Live Morning OR 5min Scalp Scanner

Runs during market hours (focused on 9:30-11:30 and 10:00-11:30 ET windows).

- Subscribes to live five-minute bars or replays historical bars.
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

Set INSIGHTSENTRY_API_KEY in .env for historical and live data.
"""

import argparse
import time
from datetime import datetime, time as dtime, timedelta
from json import JSONDecodeError
import pandas as pd
import pytz
import sys
from pathlib import Path

from websockets.exceptions import WebSocketException

sys.path.insert(0, str(Path(__file__).parent))

from src.strategies.morning_or_rules import check_nq_set2_long, check_es_set2_long
from monitoring.live_monitor import paper_trade_setup, log_paper_trade
from src.data.loader import load_bars, add_vwap
from src.data.insightsentry import BAR_SECONDS, InsightSentryError, api_key, fetch_series, stream_bars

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
        elif v:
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
    bars = load_bars(symbol, timeframe="5min", start=start, end=end)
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


def fetch_three_week_high(symbol, today):
    """Take the high of the previous 21 calendar days of completed daily bars."""
    start = today - timedelta(days=21)
    try:
        rows = fetch_series(symbol, "series", bar_type="day", bar_interval=1, dp=30, badj="false")
        highs = []
        for row in rows:
            # The provider timestamps futures daily bars at the prior evening's session open.
            trade_date = datetime.fromtimestamp(row["time"], ET).date() + timedelta(days=1)
            if start <= trade_date < today:
                highs.append(float(row["high"]))
        high = max(highs, default=None)
        print(f"3-week high for {symbol}: {high} ({len(highs)} daily bars)")
        return high
    except InsightSentryError as exc:
        print(f"WARNING: could not fetch 3-week high for {symbol}: {exc}")
        return None


def live_session_open(now_et):
    return now_et.weekday() < 5 and dtime(9, 0) <= now_et.time() < dtime(16, 15)


def process_live_bar(state, row, now_et, slippage):
    opened_at = pd.Timestamp(row["time"], unit="s", tz="UTC").tz_convert(ET)
    if opened_at.date() != now_et.date() or not dtime(9, 0) <= opened_at.time() < dtime(16, 0):
        return

    bar = {field: float(row[field]) for field in ("open", "high", "low", "close", "volume")}
    bar["et_time"] = opened_at.time()
    state.update_bar(bar)
    closed_at = opened_at + timedelta(seconds=BAR_SECONDS)

    if state.open_position:
        state.check_open_position(bar)
        if closed_at.time() >= dtime(16, 0) and state.open_position:
            position = state.open_position
            risk = abs(position["entry"] - position["stop"])
            realized = (bar["close"] - position["entry"]) / risk if risk > 0 else 0
            state._resolve_position(realized, "eod_close", bar["close"])
        return

    # Snapshot bars rebuild the morning state. Only timely closes can trigger entries.
    if not is_in_window(closed_at) or not is_in_window(now_et):
        return
    if not timedelta(0) <= now_et - closed_at <= timedelta(minutes=1):
        return

    setup = state.check_signal(bar)
    if setup:
        entry = bar["close"] + slippage
        state.open_position_from_setup(setup, entry)
        paper_trade_setup(setup, slippage=0)
        log_paper_trade(
            symbol=state.symbol,
            direction="long",
            price=entry,
            qty=1,
            comment=(f"LIVE SIGNAL {now_et} or_h={state.or_high} "
                     f"vwapz={state.get_vwap_z():.2f} 3w={state.three_week_high}"),
        )
        print(f"[{now_et}] *** LIVE SIGNAL *** {setup.reason} @ {entry:.2f} (stop {setup.stop_price:.2f})")


def run_live_mode(symbol, slippage=0.25):
    """Process completed InsightSentry five-minute bars during the ET session."""
    key = api_key(websocket=True)
    print(f"Starting InsightSentry LIVE mode for {symbol}; waiting for the 09:00–16:15 ET session.")
    symbols = ("NQ", "ES") if symbol == "both" else (symbol,)
    states = {name: MorningState(name) for name in symbols}
    last_bar = {}
    next_high_attempt = {}

    while True:
        now_et = get_current_et()
        if not live_session_open(now_et):
            time.sleep(15)
            continue
        if states[symbols[0]].current_date != now_et.date():
            for state in states.values():
                state.reset_for_new_day(now_et.date())
                state.three_week_high = fetch_three_week_high(state.symbol, now_et.date())
            last_bar.clear()
            next_high_attempt = {name: now_et + timedelta(minutes=5) for name in symbols}

        try:
            for name, row in stream_bars(symbols, key, lambda: live_session_open(get_current_et()), last_bar):
                now_et = get_current_et()
                state = states[name]
                if state.three_week_high is None and now_et >= next_high_attempt[name]:
                    next_high_attempt[name] = now_et + timedelta(minutes=5)
                    state.three_week_high = fetch_three_week_high(name, now_et.date())
                process_live_bar(state, row, now_et, slippage)
                last_bar[name] = row["time"]
        except (InsightSentryError, OSError, WebSocketException, JSONDecodeError) as exc:
            print(f"InsightSentry {symbol} feed interrupted ({exc}); reconnecting in 30 seconds.")
            time.sleep(30)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbol", default="NQ", choices=["NQ", "ES", "both"])
    parser.add_argument("--mode", default="replay", choices=["replay", "live"])
    parser.add_argument("--start", default="2026-05-01")
    parser.add_argument("--end", default="2026-05-10")
    parser.add_argument("--slippage", type=float, default=0.25)
    args = parser.parse_args()

    if args.mode == "replay":
        if args.symbol == "both":
            parser.error("--symbol both requires --mode live")
        run_replay_mode(args.symbol, args.start, args.end, args.slippage)
    else:
        run_live_mode(args.symbol, args.slippage)


if __name__ == "__main__":
    main()
