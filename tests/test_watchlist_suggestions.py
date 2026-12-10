import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from advisor import watchlist_suggestions as screen


class WatchlistSuggestionsTest(unittest.TestCase):
    def test_day_chart_uses_last_trading_session_and_includes_its_open(self):
        opening = datetime(2026, 12, 11, 14, 30, tzinfo=timezone.utc)
        close = opening + timedelta(hours=6, minutes=30)
        sunday = datetime(2026, 12, 13, 16, tzinfo=timezone.utc)
        rows = [
            {"t": opening.isoformat(), "o": 100, "h": 105, "l": 99, "c": 102, "v": 100},
            {"t": (opening + timedelta(minutes=15)).isoformat(), "o": 102, "h": 106, "l": 100, "c": 105, "v": 150},
        ]
        with patch.object(screen, "AlpacaHistory") as provider:
            chart = provider.return_value
            chart.feed = "iex"
            chart.sessions.return_value = {opening.date(): (opening, close)}
            chart.bars.return_value = rows
            result = screen._ticker_trend("ADP", "day", int(sunday.timestamp()) // 60)
        chart.bars.assert_called_once_with("ADP", "15Min", opening, close)
        self.assertEqual([point["price"] for point in result["points"]], [100, 102, 105])
        self.assertAlmostEqual(result["change_pct"], 5)

    def test_screen_ranks_eligible_companies_and_excludes_existing_exposure(self):
        def bars(growth, volume=2_000_000):
            today = date.today()
            return [{"date": (today - timedelta(days=63 - i)).isoformat(),
                     "close": 100 * growth**i, "volume": volume} for i in range(64)]

        histories = {"SPY": bars(1.001), "AAPL": bars(1.004), "MSFT": bars(1.003),
                     "V": bars(1.002), "GOOGL": bars(1.005), "IBM": bars(1.0001),
                     "KO": bars(1.003, 1)}
        with (
            patch.object(screen, "_history", side_effect=lambda symbol: histories.get(symbol, [])) as load,
            patch.object(screen, "_filing", return_value=None),
            patch.object(screen, "market_provider", return_value="alpaca"),
            patch.object(screen, "portfolio_trades", return_value={}),
        ):
            result = screen.suggestions({"holdings": {"AAPL": {}}, "watchlist": ["GOOG"]}, "connected")
        self.assertEqual([item["symbol"] for item in result["candidates"]], ["MSFT", "V"])
        self.assertEqual(len(result["candidates"][0]["quarter_trend"]), 13)
        self.assertEqual(len(result["candidates"][0]["quarter_trend_dates"]), 14)
        self.assertEqual(result["candidates"][0]["quarter_trend"][-1], result["candidates"][0]["return_63_pct"])
        self.assertNotIn("AAPL", [call.args[0] for call in load.call_args_list])
        self.assertNotIn("GOOGL", [call.args[0] for call in load.call_args_list])
