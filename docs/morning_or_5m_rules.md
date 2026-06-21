# Morning 5min OR Scalp Rules (High R Focus)

Based on full analysis of data/backtest_cache (Jan-Jun 2026 + available history, ~150-278 qualifying days per setup/symbol).

Focus: Two specific NY morning windows only. High R means targeting 1.5R-2.5R+ with good filters.

## Common Rules for Both Setups
- Timezone: America/New_York (ET)
- Timeframe: 5-minute chart (for entries/exits)
- Session: Only trade the defined window. Flat by end of window (11:30 ET).
- Direction: Long bias only (shorts showed poor expectancy in data).
- OR Definition: High/Low of the first X minutes after 9:30 ET.
- Entry: 5min close above OR high (breakout), confirmed after OR period ends.
- Stop: Below OR low (full OR size as initial risk unit). Consider tightening to recent swing or 5min ATR(14) in live if OR is wide.
- Targets: Scale out for high R.
  - 50% at +1.5R
  - 50% at +2.5R or 11:30 ET (whichever first)
- Position: 1 contract per signal (scale later). Avoid if OR size < 8-10 points (noise filter, tune per symbol).
- Filters: Must satisfy HTF + VPA conditions below. No trade if against 3-week high for longs.
- Risk Management: Max 1 trade per symbol per window. No revenge trading. Daily loss limit: 2R total.

## Setup 1: Late Morning (10:00-11:30 ET)
- OR: First 30 minutes of the window (10:00-10:30 ET)
- Analysis/Post-OR: 10:30-11:30 ET
- Best for: ES (slightly better base expectancy)

**Long Filters (best combos from data):**
- Broke OR high (required)
- Above 3-week high OR above previous day high (strongest single: above_prev_day_high gave avgR +0.22 on ES)
- vwap_z > 0.5 at/near entry
- Preferably also above daily open and in value area

**Example Rule (ES Long - Set1):**
- After 10:30 ET: 5min close > OR high
- AND price > 3-week high (or at minimum > prev day high)
- AND vwap_z_entry > 0.5
- Enter on that 5min close or next bar open
- Stop: OR low
- Targets: Scale 50% @ 1.5R, remainder @ 2.5R 
- Or hold the trade open till TP, SL or end of day (16:00 ET flat). No carry to next trading day.

From data (ES Set1):
- Base longs: avgR +0.06 (n=90)
- With above_prev_day_high: avgR +0.22 (n=31)
- Best combo (broke + 3w + prev_h): avgR +0.26 (n=16)

Note: Very few 2R+ even in best buckets for this window (max R ~1.08 in full data). Lower priority. Use for reference only.

## Setup 2: Standard Morning (9:30-11:30 ET) - PREFERRED
- OR: First 15 minutes (9:30-9:45 ET)
- Analysis/Post-OR: 9:45-11:30 ET
- Best overall in data, especially for NQ.

**Long Filters (strongest combos):**
- Broke OR high (required)
- Above 3-week high (biggest edge: NQ avgR +0.49, ES +0.20)
- vwap_z > 0.5
- Preferably above daily open or previous day high

**Primary Rule: NQ Long - Set2 (Best edge found)**
- After 9:45 ET: 5min close > OR high
- AND current price > 3-week high (high of the prior 3 completed weeks)
- AND vwap_z > 0.5 (at the breakout bar or session VWAP reclaim)
- Enter on the 5min breakout close (or limit on retest of OR high if missed)
- Stop: Below OR low (risk = OR size)
- Targets: 50% at +1.5R, 50% at +2.5R 
- Or hold till TP/SL or EOD (16:00 ET). No overnight.
- Additional: Prefer if also in value area or broke with volume (future addition).

From data (NQ Set2):
- Base: avgR +0.13 (n=73), 4.1% >=2R
- Above 3w high: avgR +0.49 (n=15), 6.7% >=2R, several 1.4-2.0R
- Broke + 3w + vwap>0.5: avgR +0.41 (n=13)

**Secondary Rule: ES Long - Set2**
- Same window/OR
- Broke high + above 3-week high + vwap_z > 0.5
- Stop and targets same as NQ.

From data (ES Set2):
- Base: avgR +0.02 (n=127)
- Broke + 3w + vwap>0.5: avgR +0.35 (n=17), 5.9% >=2R
- Broke + 3w + prev day high: avgR +0.35 (n=12)

## Implementation Notes for Forward Testing
- Use 5min chart with session VWAP (reset ~18:00 CT / 22:00-23:00 UTC previous).
- 3-week high: manually or script the high of weeks -3 to -1.
- Only trade these two windows. No other times.
- Log every trade in signals.db format (or extend live_monitor.py).
- Track slippage vs backtest (5min bars are reasonably realistic for entry).
- Review after 20-30 trades per rule.
- If avgR stays below +0.30 after filters, pause or tighten (e.g. require vwap reclaim on 5min close).

## Data Summary (Full Run)
- Total qualifying days much larger than prior narrow slices (ES ~278, NQ ~157 in main windows).
- Unfiltered OR breaks have low expectancy → filters essential.
- Max realistic R within window ~2.0 with current stop definition. Consider ATR stops for higher R potential in live.

Next: Build real-time signal generator + paper trade these rules via existing webhook/paper logging.
