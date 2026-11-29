import json
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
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
        bars = [{"close": 50 + 2 * index, "date": (scheduled.date() - timedelta(days=21 - index)).isoformat(),
                 "volume": 1000} for index in range(21)]
        trades = {symbol: {"price": 60, "time": datetime.now(timezone.utc), "feed": "iex", "stale": False}
                  for symbol in ("AAA", "BBB", "CCC", "DDD")}
        with (
            patch.object(news_review.store, "read", return_value=(state, 1)),
            patch.object(news_review, "recent_bars", return_value=bars),
            patch.object(news_review, "portfolio_trades", return_value=trades),
            patch.object(news_review, "edgar_company_review", return_value=({"sic": "3674"}, [], [])),
            patch.object(news_review, "economic_events", return_value=([], None)),
            patch.object(news_review, "market_provider", return_value="alpaca"),
            patch.object(news_review, "alpaca_news", side_effect=news),
            patch.object(news_review, "_request_decisions", return_value=response) as request,
        ):
            status, _, summary, raw, rows = news_review._evaluate(scheduled, "connected", 60, "test-model")
        request.assert_called_once()
        inputs = request.call_args.args[-1]
        self.assertEqual([item["symbol"] for item in inputs], ["AAA", "BBB", "CCC", "DDD"])
        self.assertTrue(all(item["news"][0]["new_since_previous_slot"] for item in inputs))
        self.assertEqual(inputs[0]["price"], 60)
        self.assertEqual(inputs[0]["technical"]["last_daily_close"], 90)
        self.assertEqual(inputs[0]["sector_comparison"]["symbol"], "XLK")
        self.assertEqual(inputs[0]["portfolio_exposure"]["holding_weight_pct"], 66.67)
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

    def test_price_and_catalyst_guards_preserve_budget(self):
        item = {
            "price": 100, "price_usable": True, "news": [], "company_evidence": [{"id": "report"}],
            "technical": {"setup": {"reward_to_risk": 2.5, "saved_entry_ceiling": 95}},
            "upcoming_earnings": [{"date": "2026-01-06"}], "economic_events": [],
        }
        item["buy_constraints"] = news_review._buy_constraints(item, datetime(2026, 1, 5).date())
        self.assertEqual(len(item["buy_constraints"]), 2)
        proposed = {"decision": "buy", "suggested_shares": 1, "description": "Buy.", "source_ids": ["report"]}
        result, budget = news_review._decision(item, proposed, Decimal(500))
        self.assertEqual((result["decision"], result["shares"], budget), ("hold", None, Decimal(500)))
        result, _ = news_review._decision({**item, "price_usable": False}, proposed, budget)
        self.assertEqual(result["decision"], "insufficient_evidence")
