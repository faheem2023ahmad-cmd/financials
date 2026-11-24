import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from advisor import news_review


class NewsReviewTest(unittest.TestCase):
    def test_one_request_for_distinct_tickers_and_portfolio_sizing(self):
        scheduled = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
        state = {
            "watchlist": ["AAA", "BBB", "CCC"],
            "holdings": {"AAA": {"shares": 2}, "DDD": {"shares": 1}},
            "cash": 100,
        }

        def news(symbols):
            symbol, = symbols
            return [{"title": symbol, "url": "https://example.com", "source": "Example",
                     "published": "2026-01-05T11:30:00+00:00"}]

        response = json.dumps({"decisions": [
            {"symbol": symbol, "decision": action, "suggested_shares": shares,
             "description": "Based on the supplied evidence.", "source_ids": [symbol + ":1"]}
            for symbol, action, shares in (("AAA", "sell", 8), ("BBB", "buy", 1),
                                          ("CCC", "buy", 1), ("DDD", "hold", None))
        ]})
        with (
            patch.object(news_review.store, "read", return_value=(state, 1)),
            patch.object(news_review, "prices", return_value=[{"close": 60, "date": "2026-01-05"}]),
            patch.object(news_review, "alpaca_news", side_effect=news),
            patch.object(news_review, "_request_decisions", return_value=response) as request,
        ):
            status, _, summary, raw, rows = news_review._evaluate(scheduled, "connected", 60, "test-model")
        request.assert_called_once()
        inputs = request.call_args.args[-1]
        self.assertEqual([item["symbol"] for item in inputs], ["AAA", "BBB", "CCC", "DDD"])
        self.assertTrue(all(item["news"][0]["new_since_previous_slot"] for item in inputs))
        self.assertEqual(status, "completed")
        self.assertEqual(raw, response)
        self.assertEqual((summary["held_tickers"], summary["held_shares"]), (2, 3))
        self.assertEqual((summary["buy_tickers"], summary["sell_tickers"]), (2, 1))
        self.assertEqual([decision["shares"] for _, decision in rows], [2, 1, None, None])

    def test_missing_model_decisions_are_recorded_even_without_news(self):
        scheduled = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
        with (
            patch.object(news_review.store, "read", return_value=({"watchlist": ["AAA"]}, 1)),
            patch.object(news_review, "alpaca_news", side_effect=ValueError),
            patch.object(news_review, "_request_decisions", return_value='{"decisions": []}') as request,
        ):
            status, _, _, _, rows = news_review._evaluate(scheduled, "demo", 60, "test-model")
        request.assert_called_once()
        self.assertEqual(status, "failed")
        item, decision = rows[0]
        self.assertEqual(item["news_status"], "unavailable")
        self.assertIsNone(decision["decision"])
