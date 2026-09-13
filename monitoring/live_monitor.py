"""
Live monitoring + TradingView webhook receiver for paper trades.

Usage ideas:
- Run a small Flask server that receives TradingView webhook alerts.
- Parse the JSON and simulate (or forward to broker paper account) trades.
- Log to the existing signals.db or print for now.

TradingView side:
  - Create alert on your chart/strategy (Pine Script recommended).
  - In alert settings → Webhook URL: http://your-server:5000/webhook
  - Message (JSON example):
      {
        "ticker": "{{ticker}}",
        "action": "{{strategy.order.action}}",
        "price": "{{close}}",
        "qty": 1,
        "comment": "vwap_reversion long"
      }

For futures (ES / NQ):
  - Best production path 2026: TradingView alerts → bridge (PickMyTrade, TradersPost)
    or your own receiver → Tradovate paper API (or IBKR paper).
  - Tradovate has REST + WS API with paper mode (TRADOVATE_IS_PAPER=true in many wrappers).
  - IBKR also has direct TradingView integration + TWS API.

MCP note:
  Several brokers now expose MCP servers for AI agents (Claude, Grok tools, etc.)
  to read market data and place paper/live orders (with appropriate auth/approval).
  We can later expose our strategy signals as MCP tools.

Run example receiver:
    python monitoring/live_monitor.py
    # then in another terminal: curl -X POST ... (or point TV at it)
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

# Optional: pip install flask
try:
    from flask import Flask, request, jsonify
    HAS_FLASK = True
except ImportError:
    HAS_FLASK = False

DB_PATH = Path("data/signals.db")


def _ensure_signals_table(conn: sqlite3.Connection) -> None:
    """Create signals table (and parent dir) if it does not exist.
    Matches the schema used by the rest of the project.
    """
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS signals (
            id INTEGER PRIMARY KEY,
            ts_detected INTEGER NOT NULL,
            symbol TEXT NOT NULL,
            setup TEXT NOT NULL,
            direction TEXT NOT NULL,
            grade TEXT,
            entry_price REAL,
            stop_price REAL,
            target_price REAL,
            confluence TEXT,
            outcome TEXT,
            pnl_r REAL,
            notes TEXT,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        )
    """)
    conn.commit()


def log_paper_trade(symbol: str, direction: str, price: float, qty: int = 1,
                    comment: str = "", outcome: str | None = None) -> None:
    """Append a paper trade / signal to signals.db.
    Table and data/ dir are created automatically on first use.
    """
    # Ensure parent dir exists before attempting to connect
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    _ensure_signals_table(conn)
    cur = conn.cursor()
    now = datetime.now(timezone.utc).isoformat()
    ts_ns = int(datetime.now(timezone.utc).timestamp() * 1e9)

    try:
        cur.execute("""
            INSERT INTO signals
            (ts_detected, symbol, setup, direction, grade, entry_price, stop_price,
             target_price, confluence, outcome, pnl_r, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            ts_ns, symbol, "webhook", direction.lower(), "paper",
            price, None, None,
            json.dumps({"source": "tv_webhook", "comment": comment}),
            outcome, None,
            json.dumps({"paper_trade": True, "qty": qty}),
            now
        ))
        conn.commit()
        print(f"[paper] Logged {direction} {symbol} @ {price}")
    except Exception as e:
        print("DB log error:", e)
    finally:
        conn.close()


def simulate_paper_fill(symbol: str, action: str, price: float, qty: int = 1):
    """Very simple local paper trade simulator (no real broker)."""
    direction = "long" if action.lower() in ("buy", "long") else "short"
    log_paper_trade(symbol, direction, price, qty, comment="simulated fill")
    # In real version: call broker paper order API here (Tradovate, IBKR, etc.)
    return {"status": "filled_paper", "symbol": symbol, "direction": direction, "price": price}


def paper_trade_setup(setup: "TradeSetup", slippage: float = 0.25):
    """Paper trade a TradeSetup from morning_or_rules, with slippage."""
    from src.strategies.morning_or_rules import TradeSetup  # avoid circular if needed

    if setup is None:
        return None

    entry = setup.entry_price
    if setup.direction == "long":
        entry += slippage  # assume buy slippage positive
    else:
        entry -= slippage

    stop = setup.stop_price
    risk = abs(entry - stop)
    t1 = setup.target_1
    t2 = setup.target_2

    # Simulate simple path: assume it hits T1 then T2 or stop (simplified)
    # For harness, we use the R from backtest adjusted
    simulated_r = setup.risk  # placeholder, real harness adjusts

    log_paper_trade(
        symbol=setup.symbol,
        direction=setup.direction,
        price=entry,
        qty=1,
        comment=f"morning_or: {setup.reason} | targets {t1:.2f}/{t2:.2f} stop {stop:.2f}",
    )

    return {
        "status": "paper_filled",
        "symbol": setup.symbol,
        "direction": setup.direction,
        "entry": entry,
        "stop": stop,
        "target1": t1,
        "target2": t2,
        "reason": setup.reason,
    }


# ------------------- Webhook receiver (Flask) -------------------

app = Flask(__name__) if HAS_FLASK else None

if HAS_FLASK:
    @app.route("/webhook", methods=["POST"])
    def webhook():
        """Receive TradingView webhook."""
        if request.content_type == "application/json":
            payload = request.get_json(silent=True) or {}
        else:
            try:
                payload = json.loads(request.data.decode())
            except Exception:
                payload = {"raw": request.data.decode()}

        print("[webhook] received:", payload)

        ticker = payload.get("ticker") or payload.get("symbol") or "UNKNOWN"
        action = payload.get("action") or payload.get("strategy.order.action") or "flat"
        price = float(payload.get("price") or payload.get("close") or 0)
        qty = int(payload.get("qty") or 1)
        comment = payload.get("comment") or payload.get("strategy.order.comment") or ""

        # Normalize ticker for our symbols
        symbol = "NQ" if "NQ" in str(ticker).upper() else "ES" if "ES" in str(ticker).upper() else ticker

        result = simulate_paper_fill(symbol, action, price, qty)
        return jsonify({"ok": True, "paper_result": result, "received": payload}), 200


def run_webhook_server(host="0.0.0.0", port=5000):
    if not HAS_FLASK:
        print("Flask not installed. pip install flask")
        return
    print(f"Starting TradingView webhook paper trade receiver on {host}:{port}")
    print("Point your TV alert webhook at: http://<host>:{port}/webhook")
    app.run(host=host, port=port)


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "server":
        run_webhook_server()
    else:
        print("Example manual paper log + how to receive TV webhooks.")
        simulate_paper_fill("NQ", "buy", 29050.25, 1)
        print("\nTo start receiver: python monitoring/live_monitor.py server")
        print("Then test with curl -X POST -H 'Content-Type: application/json' \\")
        print('  -d \'{"ticker":"CME_MINI:NQ1!","action":"buy","price":29050.5,"qty":1}\' http://localhost:5000/webhook')