import io
import json
import unittest
from datetime import date
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import pandas as pd

from live_morning_scanner import MorningState, fetch_three_week_high, process_live_bar
from src.data.insightsentry import InsightSentryError, fetch_series, stream_bars
from src.data.loader import load_bars


def bar(timestamp, **changes):
    return {
        "time": pd.Timestamp(timestamp).timestamp(),
        "open": 6000,
        "high": 6004,
        "low": 5999,
        "close": 6001,
        "volume": 10,
        **changes,
    }


class InsightSentryTests(unittest.TestCase):
    @patch("src.data.insightsentry.api_key", return_value="fixture-key")
    @patch("src.data.insightsentry.urlopen")
    def test_rest_request_uses_bearer_and_encoded_symbol(self, open_url, _key):
        rows = [bar("2026-05-01T00:00:00Z")]
        open_url.return_value.__enter__.return_value = io.StringIO(
            json.dumps({"code": "CME_MINI:ES1!", "series": rows})
        )
        self.assertEqual(fetch_series("ES", "series", dp=30), rows)
        request = open_url.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/CME_MINI%3AES1%21/series?dp=30"))
        self.assertEqual(request.get_header("Authorization"), "Bearer fixture-key")

    @patch("src.data.insightsentry.api_key", return_value="fixture-key")
    @patch("src.data.insightsentry.urlopen", side_effect=HTTPError("", 401, "", {}, None))
    def test_rest_reports_auth_failure(self, _open, _key):
        with self.assertRaisesRegex(InsightSentryError, "HTTP 401"):
            fetch_series("ES", "series")

    @patch("src.data.loader.fetch_series")
    def test_history_queries_each_month_and_preserves_ohlcv_schema(self, fetch):
        first = bar("2026-04-30T20:00:00Z")
        second = bar("2026-05-01T20:00:00Z")
        fetch.side_effect = [[first], [second, first, bar("2026-05-02T01:00:00Z")]]
        bars = load_bars("es", start="2026-04-30", end="2026-05-01", timeframe="5min")

        self.assertEqual([call.kwargs["start_date"] for call in fetch.call_args_list], ["2026-04", "2026-05"])
        self.assertEqual(bars.columns.tolist(), ["symbol", "open", "high", "low", "close", "volume"])
        self.assertEqual(bars.index.name, "ts_event")
        self.assertEqual(bars.index.tolist(), list(pd.to_datetime([first["time"], second["time"]], unit="s", utc=True)))

    @patch("live_morning_scanner.fetch_series")
    def test_three_week_high_excludes_current_day(self, fetch):
        fetch.return_value = [
            bar("2026-04-08T22:00:00Z", high=6100),
            bar("2026-04-29T22:00:00Z", high=6050),
            bar("2026-04-30T22:00:00Z", high=6200),
        ]
        self.assertEqual(fetch_three_week_high("ES", date(2026, 5, 1)), 6050)

    @patch("src.data.insightsentry.connect")
    def test_websocket_finalizes_revised_bars_per_symbol(self, connect):
        start = bar("2026-05-01T13:30:00Z")
        next_bar = bar("2026-05-01T13:35:00Z")
        last = bar("2026-05-01T13:40:00Z")

        def update(symbol, *bars):
            return {"event": "series_update", "code": f"CME_MINI:{symbol}1!", "series": bars}

        messages = [
            {"event": "subscription_status", "status": "active", "subscription_count": 2},
            update("ES", start),
            update("NQ", start, next_bar),
            update("ES", {**start, "volume": 25}),
            update("ES", next_bar),
            update("NQ", last),
            update("ES", start, next_bar, last),
        ]
        socket = connect.return_value.__enter__.return_value
        socket.recv.side_effect = [json.dumps(msg) for msg in messages]
        session = MagicMock(side_effect=[True] * len(messages) + [False])
        rows = list(stream_bars(("NQ", "ES"), "fixture-key", session, {"NQ": start["time"]}))

        self.assertEqual([entry["code"] for entry in json.loads(socket.send.call_args.args[0])["subscriptions"]],
                         ["CME_MINI:NQ1!", "CME_MINI:ES1!"])
        self.assertEqual(rows, [("ES", {**start, "volume": 25}), ("NQ", next_bar), ("ES", next_bar)])

    @patch("src.data.insightsentry.connect")
    def test_websocket_surfaces_invalid_key(self, connect):
        connect.return_value.__enter__.return_value.recv.return_value = json.dumps(
            {"error": "invalid_apikey", "message": "untrusted response"}
        )
        with self.assertRaisesRegex(InsightSentryError, "invalid_apikey"):
            next(stream_bars(("ES",), "fixture-key", lambda: True, {}))

    def test_snapshot_builds_opening_range_without_signaling_on_stale_bar(self):
        state = MorningState("ES")
        state.check_signal = MagicMock()
        now = pd.Timestamp("2026-05-01 10:00:10", tz="America/New_York")
        process_live_bar(state, bar("2026-05-01T13:30:00Z"), now, 0.25)
        process_live_bar(state, bar("2026-05-01T13:50:00Z"), now, 0.25)
        state.check_signal.assert_not_called()
        self.assertEqual(state.or_high, 6004)

        state.check_signal.return_value = None
        process_live_bar(state, bar("2026-05-01T13:55:00Z"), now, 0.25)
        state.check_signal.assert_called_once()
