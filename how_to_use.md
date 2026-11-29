# How to Use scalp_edge — 5min Morning OR Scalp Forward Tester

## What This Is

This is a system for **forward testing and running live** 5-minute opening range (OR) scalping strategies on NQ and ES futures.

- Focuses on two specific NY morning windows only (high expectancy periods from analysis):
  - **Set2 (preferred)**: 9:30–11:30 ET (after 15-min OR 9:30-9:45)
  - **Set1**: 10:00–11:30 ET (after 30-min OR 10:00-10:30)
- Entry signals generated on 5min OR breakout + filters (3-week high, vwap_z > 0.5, etc.).
- Once in a trade: hold until TP, SL, or EOD (16:00 ET). No overnight holds.
- Single entry per symbol per window (no averaging in). Scale out at 1.5R / 2.5R.
- Uses InsightSentry REST bars for backtesting and analysis.
- Live mode uses InsightSentry WebSocket (key in .env).
- All paper trades/signals logged to `data/signals.db`.
- Automatic daily startup on macOS via launchd (9:15 AM ET weekdays, caffeinate to prevent sleep).

Results are **not** in a GUI. Everything is file/DB based.

## Quick Setup (One-Time)

```bash
# 1. Activate environment
source activate.sh

# 2. Install dependencies (if not already)
pip install -r requirements.txt

# 3. Put your InsightSentry API key in .env
# Example .env:
# INSIGHTSENTRY_API_KEY=your_key_here
```

## Main Commands

### 1. Run Live Scanner (during market hours / forward testing)

This connects to InsightSentry streaming data (or uses REST history in replay mode) and generates entry signals only in the morning windows. Logs paper trades.

```bash
# Manual run with caffeinate (keeps Mac awake)
caffeinate -i python live_morning_scanner.py --mode live --symbol NQ --slippage 0.25

# Same for ES
caffeinate -i python live_morning_scanner.py --mode live --symbol ES --slippage 0.25

# Replay mode (historical data as if live, for testing)
python live_morning_scanner.py --mode replay --symbol NQ --start 2026-04-01 --end 2026-05-01 --slippage 0.25
```

The script exits cleanly after the morning window (~11:45 ET).

### 2. Forward Test Harness (replay with full EOD resolution)

Replays historical data, triggers entries only in window, simulates holding to TP/SL/EOD with slippage, logs everything.

```bash
python backtest_morning.py --symbol NQ --slippage 0.25 --start 2026-04-01 --end 2026-05-01
python backtest_morning.py --symbol ES --slippage 0.25 --start 2026-04-01 --end 2026-05-01
```

### 3. Full Pattern Analysis (regenerates the CSVs)

```bash
./run_full_5m_analysis.sh
# or manually:
caffeinate -i python backtests/pattern_analysis_5min.py
```

### 4. Automatic Startup on Mac (launchd)

Already configured via launch agents (see setup below).

The agents start the live scanner weekdays at 9:15 AM ET.

**Timezone rule**: launchd CalendarInterval uses your Mac's **local time**.
- Right now you are in PDT → we set the plist to **6:15 AM PDT** so it triggers at 9:15 AM ET.
- If you later move to a different timezone, you must update the Hour/Minute in both .plist files to the correct local time that equals 9:15 AM ET.
- The Python code (`live_morning_scanner.py`) always uses `America/New_York` internally for trading windows/EOD, regardless of when the agent starts.

**Check status:**
```bash
launchctl list | grep scalpedge
ps aux | grep live_morning_scanner | grep -v grep
```

**View logs:**
```bash
tail -f logs/morning_nq.out.log
tail -f logs/morning_nq.err.log
tail -f logs/morning_es.out.log
tail -f logs/morning_es.err.log
```

**Stop agents (if needed):**
```bash
launchctl unload ~/Library/LaunchAgents/com.rajeev.scalpedge.morning*.plist
```

**Restart agents after editing:**
```bash
launchctl unload ~/Library/LaunchAgents/com.rajeev.scalpedge.morning*.plist
launchctl load ~/Library/LaunchAgents/com.rajeev.scalpedge.morning*.plist
```

### 5. View Results

- **Paper trades / signals / outcomes**: `data/signals.db` (SQLite)
  ```bash
  python -c "
  import sqlite3, pandas as pd
  conn = sqlite3.connect('data/signals.db')
  print(pd.read_sql('SELECT * FROM signals ORDER BY created_at DESC LIMIT 10', conn).to_string())
  conn.close()
  "
  ```

- **Analysis results** (days, MFE, R multiples, filters):
  - `data/backtest_cache/analysis_set1_esnq.csv` (and _es.csv, _nq.csv)
  - `data/backtest_cache/analysis_set2_esnq.csv` (and per-symbol)

- **Forward test outputs**: `data/backtest_cache/forward_test_*.csv`

- **Detailed logs**: `logs/` directory (morning_*.log, full_*.log)

- **Rules reference**: `docs/morning_or_5m_rules.md`

### Dependencies (to make it work)

- macOS (for caffeinate + launchd setup)
- Python 3.12+ (the .venv uses this)
- `.venv` virtual environment (created by `make setup` or `python3.12 -m venv .venv`)
- `pip install -r requirements.txt` (includes websockets, pandas, python-dotenv, and pytz)
- InsightSentry API key in `.env` for live and historical data
- For automatic start: launchd (built into macOS)
- For keeping awake: `caffeinate` (built into macOS)
- SQLite (for signals.db, built-in)

No need to install extra packages beyond requirements. The scripts are standalone.

### Typical Daily Flow

1. Agents auto-start at 9:15 AM ET (or run manually).
2. Scanner monitors live data in morning windows.
3. On valid signal → logs paper trade to signals.db.
4. You open/manage the trade in your platform (hold to TP/SL/EOD 16:00 ET).
5. At EOD (or next day) → query signals.db for outcomes.
6. Review CSVs/logs for performance.

See `README.md` for full repo overview and `docs/design.md` for architecture.