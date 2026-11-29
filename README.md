# scalp_edge — NQ/ES Vectorized 1-min Scalping System

InsightSentry + vectorbt + monitoring for futures scalping (NQ/ES).

## Setup

```bash
# One-time
make setup
# or
./quickstart.sh

# Activate
source activate.sh
# or
make backtest
```

Uses Python 3.12 (required by vectorbt/numba).

## Market data

Set `INSIGHTSENTRY_API_KEY` in `.env` for historical bars and the live scanner. Set
`INSIGHTSENTRY_WEBSOCKET_API_KEY` if your account uses a separate streaming key.
The live scanner subscribes to `CME_MINI:NQ1!` and `CME_MINI:ES1!` on a single
WebSocket. Replay and backtests use REST OHLCV. Recent backtests use the series
endpoint, and longer ranges require access to the history endpoint.

## Archived DBN files

Existing Databento files can still be read offline with
`load_bars("NQ", files=[path_to_dbn], timeframe="5min")`.

### `data/backtest_cache/`
Raw Databento trade ticks (`.dbn.zst` + small `.symbology.json`):

| File | Size | Rows | Coverage (UTC) | Symbols |
|------|------|------|----------------|---------|
| `GLBX.MDP3__ES-NQ__2025-09-01__2026-06-06.*` | ~2.5 GB | 159.6M | 2025-09-01 → 2026-06-05 | ES.c.0, NQ.c.0 |
| `GLBX.MDP3__NQ__2026-01-01__2026-06-06.*` | ~646 MB | 41.2M | 2026-01-01 → 2026-06-05 | NQ.c.0 |
| `GLBX.MDP3__NQ__2026-06-06__2026-06-10T16:45:00.*` | ~27 MB | 1.75M | 2026-06-08 → 2026-06-10 | NQ.c.0 (fast dev slice) |

**Note:** The loader automatically normalizes `NQ.c.0` / `ES.c.0` → `NQ` / `ES`. Use the small recent file for fast iteration; use a larger archive for broader date ranges.

- Symbols resolve as `NQ.c.0`, `ES` etc. (continuous front-month style).
- Loader converts raw trades → 1-minute OHLCV bars.

### Other data
- `data/gex.txt` — Gamma wall levels (strikes) for a sample date.
- `data/signals.db` — SQLite with prior 5m bars + manually logged trade setups/signals (with entry/stop/target, R-multiples, notes).

## Project layout

- `src/data/loader.py` — loads historical OHLCV and archived DBN bars, with VWAP helpers
- `src/strategies/` — trading logic (VWAP reversion, etc.)
- `backtests/` — vectorized backtester (vectorbt)
- `monitoring/` — live signal / P&L monitor
- `data/backtest_cache/` — pre-downloaded .dbn.zst files
- `docs/` — vision, design, roadmap

## Quick commands

```bash
make setup          # create venv + install
make backtest       # run backtester
make test-imports   # verify packages
```

Run the backtester:
```bash
source activate.sh
python backtests/vectorized_backtest.py                 # latest week for ES and NQ
python backtests/vectorized_backtest.py --symbol ES --data recent
python backtests/vectorized_backtest.py --data nq_2026  # bigger history
```

## Status (as of now)

✅ **Both ES and NQ** supported in backtester + loader  
✅ Improved **session VWAP** (default 22:00 UTC ≈ 6pm ET Globex reset)  
✅ **VPA (Volume Profile)** added: POC, VAH, VAL, distance features + in_value_area per session. Signals can now use VPA bias.  
✅ Pattern analysis updated.  
✅ `python backtests/vectorized_backtest.py --both` (or `--symbol ES`)

Run examples:
```bash
python backtests/vectorized_backtest.py --symbol NQ --data recent
python backtests/vectorized_backtest.py --both --data recent   # ES will use multi file
```

Current runs show promising pockets (e.g. peak liquidity hours + extreme deviations + VPA context often better expectancy).

## TradingView + Paper Trades (APIs / Webhooks / MCP)

**TradingView itself does not have a full open execution API.** The standard and most reliable integration (2026) is:

1. **Alerts + Webhooks** (recommended starting point)
   - In TradingView (paid plan required for webhooks): create alert on a Pine Script strategy/indicator.
   - Enable "Webhook URL" and point it at your endpoint.
   - Message can be JSON with `{{ticker}}`, `{{strategy.order.action}}`, price, etc.
   - Your code (or a bridge) receives the POST and acts.

2. **For futures paper/live execution (ES/NQ)**:
   - **Bridge services** (easiest): PickMyTrade, TradersPost — receive TV webhook and route to Tradovate (excellent for CME micros), IBKR, etc. Many have explicit paper trading modes.
   - **Direct broker APIs**:
     - **Tradovate**: Full REST + WebSocket API. Paper mode supported (many Python wrappers and Lumibot integration). Good examples on GitHub (tradovate/example-api-trading-strategy, dearvn/tradovate).
     - **Interactive Brokers (IBKR)**: Strong TradingView charting integration + TWS/Gateway API for orders. Supports futures paper.
   - Your Python code can receive the webhook and call the broker paper endpoint.

3. **MCP (Model Context Protocol) for AI**
   - Several brokers now expose MCP servers so AI clients (Claude, etc.) can call tools for market data, analysis, and order placement (paper or live with safeguards).
   - Examples: Alpaca MCP, ThinkMarkets ChelseaAI MCP, IBKR Claude integration, CrossTrade MCP (with TV webhooks).
   - We can expose our own strategy/backtester signals as MCP tools in the future.

**In this repo right now:**
- `monitoring/live_monitor.py` contains a Flask webhook receiver + simple paper trade simulator/logger (writes to `signals.db`).
- Start it: `python monitoring/live_monitor.py server`
- Test: `curl -X POST ...` (see file) or point a TV alert at `http://localhost:5000/webhook`
- Next steps for you: plug in real Tradovate/IBKR paper credentials when ready, or use a bridge service.

See the file header for exact JSON examples and setup notes.

When ready we can:
- Add real broker paper order code.
- Build a small Pine Script alert generator.
- Expose strategy functions as MCP tools for this chat.

## Next

Continue refining VWAP + VPA signals on both contracts. Add CVD / orderflow features, proper walk-forward, and production webhook → paper execution path.

---

## Morning 5min OR Scalps (Current Focus)

**Entry windows (ET, America/New_York):**
- Set2 (preferred): 9:30–11:30 after 15-min OR (9:30-9:45)
- Set1: 10:00–11:30 after 30-min OR (10:00-10:30)

**Core rule (longs):** 5min close breaks OR high + above 3-week high + vwap_z > 0.5.  
**Management:** Single entry in window. Hold to TP (1.5R/2.5R), SL (OR low), or EOD 16:00 ET. **No overnight.**

See:
- `how_to_use.md` — commands, results locations, dependencies
- `docs/morning_or_5m_rules.md` — exact filters + data-backed performance
- `docs/design.md` — architecture & key modules

### Quick Live / Forward Test Commands

```bash
# Live (real-time signals during windows, logs paper trades)
caffeinate -i python live_morning_scanner.py --mode live --symbol NQ --slippage 0.25

# Replay (historical as live)
python live_morning_scanner.py --mode replay --symbol NQ --start 2026-04-01 --end 2026-05-01

# Forward test harness (full EOD resolution simulation)
python backtest_morning.py --symbol NQ --slippage 0.25 --start 2026-04-01 --end 2026-05-01
```

**Auto-start on Mac** (launchd + caffeinate, weekdays 9:15 AM ET):
```bash
launchctl list | grep scalpedge          # status
tail -f logs/morning_nq.out.log          # live output
launchctl unload ~/Library/LaunchAgents/com.rajeev.scalpedge.morning*.plist  # stop
```

**View results**
- Paper trades & outcomes: `data/signals.db`
- Analysis CSVs: `data/backtest_cache/analysis_set{1,2}_*.csv`
- Detailed forward runs: `data/backtest_cache/forward_test_*.csv`
- Logs: `logs/`

### Setup for Live Forward Testing

1. `source activate.sh`
2. `pip install -r requirements.txt`
3. Put InsightSentry key in `.env`:
   ```
   INSIGHTSENTRY_API_KEY=your_key_here
   # INSIGHTSENTRY_WEBSOCKET_API_KEY=your_streaming_key_if_separate
   ```
4. (Optional but recommended) Set up automatic daily start (see `how_to_use.md` for plist details).

The launch agents and `live_morning_scanner.py --mode live` are the "live during market hours" path. The harness + analysis CSVs are for validation before going live.

See `how_to_use.md` for full command reference and result locations.
