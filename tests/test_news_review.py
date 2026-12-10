import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from advisor import news_review
from advisor.backtest import measure


class NewsReviewTest(unittest.TestCase):
    def test_market_schedule_anchors_to_open_and_includes_regular_and_early_close(self):
        for day, open_hour, close_hour in [(date(2026, 1, 5), 14, 21), (date(2026, 7, 2), 13, 17)]:
            with self.subTest(day=day):
                opens = datetime(day.year, day.month, day.day, open_hour, 30, tzinfo=timezone.utc)
                closes = opens.replace(hour=close_hour, minute=0)
                session = opens, closes
                slot = news_review._market_review_slot
                self.assertIsNone(slot(opens - timedelta(seconds=1), session, 60))
                self.assertEqual(slot(opens, session, 60), opens)
                self.assertEqual(slot(opens + timedelta(minutes=75), session, 60), opens + timedelta(hours=1))
                self.assertEqual(slot(closes, session, 60), closes)
                self.assertIsNone(slot(closes + timedelta(minutes=1), session, 60))
                self.assertIsNone(slot(opens, None, 60))

    def test_hourly_reviews_keep_signal_when_trade_ages_and_audit_a_price_change(self):
        scheduled = datetime(2026, 1, 5, 23, tzinfo=timezone.utc)
        state = {
            "watchlist": ["BBB", "AAA"],
            "holdings": {"CCC": {"shares": 2}},
            "plans": {"CCC:trade": {"exit": 105}},
            "cash": 150,
        }
        bars = [
            {"close": 80 + 2 * index, "date": (scheduled.date() - timedelta(days=21 - index)).isoformat(),
             "volume": 1000}
            for index in range(21)
        ]
        trades = {symbol: {"price": 90, "time": scheduled, "feed": "iex"} for symbol in ("AAA", "BBB", "CCC")}
        story = {"title": "Company update!", "url": "https://example.com/story",
                 "source": "Example", "published": scheduled.isoformat()}
        duplicate = {**story, "title": "COMPANY UPDATE", "url": "https://other.example/story"}

        def clock(at):
            mocked_datetime.now.return_value = at

        with (
            patch.object(news_review.store, "read", return_value=(state, 1)),
            patch.object(news_review, "recent_bars", return_value=bars),
            patch.object(news_review, "portfolio_trades", return_value=trades),
            patch.object(news_review, "edgar_company_review", return_value=({"sic": "3674"}, [], [])),
            patch.object(news_review, "economic_events", return_value=([], None)),
            patch.object(news_review, "market_provider", return_value="alpaca"),
            patch.object(news_review, "alpaca_news", return_value=[story, duplicate]) as news,
            patch.object(news_review, "datetime", wraps=datetime) as mocked_datetime,
        ):
            clock(scheduled)
            status, summary, first = news_review._evaluate(scheduled, "connected", {})
            self.assertEqual(status, "completed")
            self.assertEqual(summary["buy_tickers"], 2)
            self.assertEqual([result["shares"] for _, result in first], [1, None, 2])
            previous = {item["symbol"]: (scheduled, result["decision"], result["shares"], item)
                        for item, result in first}
            self.assertEqual(len(first[0][0]["news"]), 1)
            self.assertTrue(first[0][0]["assessment"]["trade_eligible"])

            next_hour = scheduled + timedelta(hours=1)
            clock(next_hour)
            news.return_value = [story]
            _, _, second = news_review._evaluate(next_hour, "connected", previous)
            for (old, prior), (new, result) in zip(first, second):
                self.assertEqual(prior, result)
                self.assertEqual(old["assessment"]["fingerprint"], new["assessment"]["fingerprint"])
                self.assertEqual(new["assessment"]["changed_inputs"], {})
                self.assertFalse(new["assessment"]["recommendation_changed"])
                self.assertIn("No eligible trade in the last 30 minutes", new["gaps"])
                self.assertFalse(new["assessment"]["trade_eligible"])

            trades["AAA"]["price"] = 110
            _, _, third = news_review._evaluate(next_hour, "connected", previous)
            item, result = third[0]
            self.assertEqual(result["decision"], "hold")
            self.assertTrue(item["assessment"]["recommendation_changed"])
            self.assertEqual(item["assessment"]["changed_inputs"]["reference_price"], {"before": 90, "after": 110})
            self.assertEqual(third[1][1]["shares"], 1)

    def test_missing_evidence_and_legacy_history_are_recorded(self):
        scheduled = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
        previous = {"AAA": (scheduled - timedelta(hours=1), "hold", None, {})}
        with (
            patch.object(news_review.store, "read", return_value=({"watchlist": ["AAA"]}, 1)),
            patch.object(news_review, "portfolio_trades", return_value={}),
            patch.object(news_review, "alpaca_news", side_effect=ValueError),
            patch.object(news_review, "recent_bars", return_value=[]),
            patch.object(news_review, "edgar_company_review", return_value=(None, [], [])),
            patch.object(news_review, "economic_events", return_value=([], None)),
            patch.object(news_review, "market_provider", return_value="alpaca"),
        ):
            status, _, rows = news_review._evaluate(scheduled, "connected", previous)
        self.assertEqual(status, "completed")
        item, result = rows[0]
        self.assertIn("News feed unavailable", item["gaps"])
        self.assertEqual(result["decision"], "insufficient_evidence")
        self.assertTrue(item["assessment"]["recommendation_changed"])
        self.assertIn("predates", item["assessment"]["comparison"])

    def test_backtest_measures_direction_and_close_to_close_drawdown(self):
        start = date(2026, 1, 5)
        sessions = [start + timedelta(days=i) for i in range(5)]
        prices = {"AAA": list(zip(sessions, [98, 100, 80, 110, 115])),
                  "BBB": list(zip(sessions, [98, 100, 110, 120, 125]))}
        published = datetime(2026, 1, 5, 20)
        signals = [(published, "AAA", "buy"), (published, "BBB", "sell"),
                   (published, "CCC", "buy"), (published, "DDD", "hold")]
        result = measure(signals, prices, 2)
        self.assertEqual(result["directional_accuracy"], 0.5)
        self.assertEqual(result["false_signals"], 1)
        self.assertEqual(result["skipped_for_insufficient_prices"], 1)
        self.assertEqual(result["non_directional_assessments"], 1)
        self.assertAlmostEqual(result["long_only_by_symbol"]["AAA"]["compounded_return"], 0.1)
        self.assertAlmostEqual(result["long_only_by_symbol"]["AAA"]["max_drawdown"], 0.2)
