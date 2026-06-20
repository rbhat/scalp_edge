# scalp_edge System Design

**Tech Stack**
- Data: Databento (historical + live ticks for NQ/ES)
- Backtesting: vectorbt (primary) + custom Python
- Visualization/ Alerts: TradingView (secondary) + Streamlit dashboard
- Execution: Manual/paper initially, broker API later
- Collaboration: This chat as Grok Builder

**Key Components**
- data/ : loaders
- src/strategies/ : VWAP reversion, Volume Profile, CVD
- backtests/ : vectorized runners with costs
- monitoring/ : live signal, P&L tracker, alerts
- docs/ : vision, design, rules, roadmap

**Core Edges (from our discussion)**
1. VWAP + Volume mean reversion
2. Volume Profile nodes (POC/VAH/VAL)
3. CVD/Order flow imbalances

Testing protocol: vectorized, walk-forward, slippage modeled, regime splits, paper forward test.

This design ensures modularity, testability, and rapid iteration with Grok.
