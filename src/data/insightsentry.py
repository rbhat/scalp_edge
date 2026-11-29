"""InsightSentry REST and WebSocket OHLCV for continuous futures."""

import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from dotenv import load_dotenv
from websockets.sync.client import connect

REST_URL = "https://api.insightsentry.com/v3/symbols"
WS_URL = "wss://realtime.insightsentry.com/live"
BAR_SECONDS = 300


class InsightSentryError(RuntimeError):
    """A market data request could not be completed."""


def api_key(*, websocket=False):
    load_dotenv()
    key = os.getenv("INSIGHTSENTRY_WEBSOCKET_API_KEY") if websocket else None
    key = key or os.getenv("INSIGHTSENTRY_API_KEY")
    if not key:
        raise InsightSentryError("Set INSIGHTSENTRY_API_KEY in .env")
    return key


def symbol_code(symbol):
    return f"CME_MINI:{symbol.upper()}1!"


def fetch_series(symbol, endpoint, **params):
    code = symbol_code(symbol)
    request = Request(
        f"{REST_URL}/{quote(code, safe='')}/{endpoint}?{urlencode(params)}",
        headers={"Authorization": f"Bearer {api_key()}"},
    )
    try:
        with urlopen(request, timeout=60) as response:
            payload = json.load(response)
    except HTTPError as exc:
        raise InsightSentryError(f"{code} {endpoint}: HTTP {exc.code}") from None
    except (URLError, TimeoutError) as exc:
        raise InsightSentryError(f"{code} {endpoint}: {type(exc).__name__}") from None

    if payload.get("code") != code or not isinstance(payload.get("series"), list):
        raise InsightSentryError(f"{code} {endpoint}: expected an OHLCV series")
    return payload["series"]


def subscribe(socket, codes, key):
    socket.send(json.dumps({
        "api_key": key,
        "subscriptions": [{
            "code": code,
            "type": "series",
            "bar_type": "minute",
            "bar_interval": 5,
            "badj": False,
            "dp": 500,
        } for code in codes],
    }))


def stream_bars(symbols, key, session_open, after):
    """Emit finalized five-minute bars for each symbol on one connection."""
    codes = {symbol_code(symbol): symbol for symbol in symbols}
    pending = {}
    processed = after.copy()
    active = False
    with connect(WS_URL, open_timeout=15, ping_timeout=60) as socket:
        subscribe(socket, codes, key)
        while session_open():
            try:
                message = json.loads(socket.recv(timeout=15 if active else 20))
            except TimeoutError:
                if not active:
                    raise
                continue

            if "error" in message:
                error = message["error"]
                if error in {"invalid_apikey", "missing_api_key", "websocket_access_required",
                             "subscription_expired", "no_valid_symbols", "max_connection_reached",
                             "connection_evicted"}:
                    raise InsightSentryError(f"WebSocket: {error}")
                raise InsightSentryError("InsightSentry WebSocket subscription or feed error")
            if message.get("event") == "subscription_status" and message.get("status") == "active":
                active = message.get("subscription_count") == len(codes)
                if not active:
                    raise InsightSentryError("InsightSentry did not accept all requested symbols")
                print(f"InsightSentry subscription active for {', '.join(codes)}")

            code = message.get("code")
            if not active or code not in codes or not message.get("series"):
                continue
            if message.get("delay_seconds", 0):
                raise InsightSentryError(f"{code} WebSocket is delayed")

            # The latest bar can be revised until a newer timestamp arrives.
            symbol = codes[code]
            for bar in sorted(message["series"], key=lambda row: row["time"]):
                stamp = bar["time"]
                if stamp <= processed.get(symbol, float("-inf")):
                    continue
                previous = pending.get(symbol)
                if previous is None or stamp == previous["time"]:
                    pending[symbol] = bar
                elif stamp > previous["time"]:
                    pending[symbol] = bar
                    processed[symbol] = previous["time"]
                    yield symbol, previous
