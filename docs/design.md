# scalp_edge System Design

**Overview**
scalp_edge is a focused system for forward-testing and live execution of **5-minute Opening Range (OR) scalping strategies** on NQ and ES futures. Emphasis is on two specific high-expectancy New York morning windows, with strict time-boxing (entry in window, hold to TP/SL/EOD 16:00 ET, no overnight).

Backtesting uses InsightSentry REST bars. Live mode uses the InsightSentry WebSocket. Paper trades are logged to SQLite. Automatic daily startup on macOS via launchd + caffeinate.

**Tech Stack**
- Data: InsightSentry continuous futures OHLCV, with an offline DBN archive reader
- Backtesting / Analysis: Custom Python (pandas + loader helpers); historical vectorbt in backtests/
- Live/Replay: InsightSentry WebSocket client, state machines for OR + filters
- Paper Execution / Logging: Internal simulation + SQLite (`data/signals.db`); Flask webhook receiver for TradingView alerts
- Auto-start: macOS launchd + caffeinate
- Time handling: pytz (America/New_York)

**Core Strategy (Morning OR Scalps)**
Two setups (entry signals only in window; hold to resolution or EOD):
- **Set2 (preferred)**: 9:30–11:30 ET after 15-min OR (9:30-9:45)
- **Set1**: 10:00–11:30 ET after 30-min OR (10:00-10:30)

**Entry Filters** (long bias only):
- 5min close breaks OR high
- Above 3-week high (or previous day high)
- vwap_z > 0.5 (session VWAP)
- Additional: in value area, above daily open, broke with momentum

**Position Management**:
- Single entry (no scaling in)
- Stop: OR low
- Scale out: 50% @ 1.5R, 50% @ 2.5R
- Hard exit: 16:00 ET (EOD) — no carry to next day

See `docs/morning_or_5m_rules.md` for full rules + data-backed stats.

**Key Modules & Components**

- `src/data/loader.py`
  - `load_bars(symbol, start, end, timeframe="5min")`: Loads historical OHLCV through InsightSentry REST. An explicit archive path enables offline DBN reads.
  - `add_vwap(df)`: Adds session VWAP, vwap_z, bands (22:00 UTC reset ≈ 6pm ET).
  - `add_volume_profile(df)`: Computes POC, VAH, VAL, in_value_area, distances per session.
  - Internal: `compute_three_week_high`, ET helpers (used by analysis/harness).

- `src/strategies/morning_or_rules.py`
  - `TradeSetup` (dataclass): symbol, direction, entry_price, stop_price, target_1/2, risk, reason, window.
  - `check_nq_set2_long(df, or_high, or_low, three_week_high, vwap_z)` → TradeSetup or None
  - `check_es_set2_long(...)`
  - `check_set1_es_long(...)`
  - Used by both replay harness and live scanner.

- `backtest_morning.py`
  - Full bar-by-bar replay forward tester.
  - Loads 5min data, computes OR per day, applies rules only in window.
  - Simulates holding to EOD (16:00 ET) with slippage; logs via paper system.
  - Outputs detailed CSV + entries in signals.db.
  - Computes 3-week highs, full-day post-OR scanning.

- `live_morning_scanner.py`
  - Main live / replay driver.
  - `MorningState` class: tracks per-day OR (high/low), session VWAP/z, has_entered, three_week_high.
    - `update_bar(bar)`, `check_signal(bar)`, `get_vwap_z()`
  - `run_live_mode(symbol)`: Subscribes to InsightSentry five-minute OHLCV, processes completed bars, and logs qualifying signals.
  - `run_replay_mode(...)`: Same logic on historical data (chronological "as if live").
  - Time checks: only generates entries in windows; exits cleanly after ~11:45 ET.
  - Integrates directly with paper logging.

- `monitoring/live_monitor.py`
  - `log_paper_trade(...)`: Writes to signals.db (symbol, direction, entry, notes with context, outcome).
  - `paper_trade_setup(setup, slippage)`: Takes TradeSetup, applies slip, calls log_paper_trade.
  - Flask webhook receiver (`/webhook`) for external alerts (e.g. from TradingView).
  - `simulate_paper_fill(...)`: Basic simulator.

- `backtests/pattern_analysis_5min.py`
  - Generates the analysis CSVs.
  - Loads 5min + VWAP/VPA/HTF, computes OR per setup, MFE, simulated R on breaks, HTF conditioning.
  - Produces `analysis_set1/2_*.csv` used by harness and rules.

- `run_full_5m_analysis.sh`
  - Wrapper: `caffeinate -i python backtests/pattern_analysis_5min.py`
  - Produces fresh CSVs + notification on macOS.

**Data Flow**
1. InsightSentry five-minute OHLCV → VWAP, VPA, and higher-timeframe features.
2. Analysis (pattern_analysis) → per-day stats + filtered signals in CSVs.
3. Rules module → reusable check_* functions.
4. Harness (forward_test) or Live Scanner → replay or real-time → signals via paper logging.
5. Results: signals.db (trades), analysis CSVs (stats), logs/ (runtime), forward_test_*.csv.

**Key Design Principles**
- Strict time-boxing (only the two morning windows for entries).
- Recent bars for fast iteration. Longer date ranges use monthly history requests.
- Paper-first forward testing (no real money until edge proven).
- Mac-friendly automation (launchd + caffeinate).
- Modularity: rules are pure functions; scanner is data-source agnostic (replay vs live).
- No overnight risk.

**Data**
- Primary: InsightSentry five-minute OHLCV.
- Outputs: analysis_*.csv, forward_test_*.csv, signals.db.
- .env: INSIGHTSENTRY_API_KEY (for live and historical data).

**Testing / Forward Test Flow**
- Historical analysis → mine filters → define rules in morning_or_5m_rules.md.
- backtest_morning.py (EOD resolution) → validate.
- live_morning_scanner.py (replay then live) → paper logging.
- Review in signals.db + CSVs.
- Auto daily via launchd.

See:
- how_to_use.md (commands + quick start)
- README.md (setup + pointers)
- docs/morning_or_5m_rules.md (exact rules + stats)
- backtest_morning.py and live_morning_scanner.py (implementation)

This design prioritizes rapid iteration on a narrow, high-conviction edge while keeping production paths (live data, paper logging, Mac automation) clean and low-maintenance.
