import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import httpx

from advisor import decision_engine, fundamentals, history, intelligence, supplementary, technicals
from advisor.backtest import measure


class HistoryTest(unittest.TestCase):
    def test_early_close_dst_duplicates_and_invalid_ohlc(self):
        day = date(2026, 11, 27)
        opening, closing = history.utc_wall(day, "09:30"), history.utc_wall(day, "13:00")
        self.assertEqual(opening.hour, 14)
        regular = {"t": opening.isoformat(), "o": 10, "h": 11, "l": 9, "c": 10, "v": 100}
        same_time_conflict = {**regular, "c": 11}
        later = {**regular, "t": (opening + timedelta(minutes=15)).isoformat()}
        after_close = {**regular, "t": closing.isoformat()}
        invalid = {**regular, "t": (opening + timedelta(minutes=30)).isoformat(), "h": 8}
        bars, rejected = history._validate([regular, regular, same_time_conflict, later, after_close, invalid],
                                           "15Min", {day: (opening, closing)}, closing)
        self.assertEqual(rejected, 2)
        self.assertEqual([bar.at for bar in bars], [opening + timedelta(minutes=15)])

    def test_alpaca_uses_paginated_split_and_dividend_prices(self):
        calls = []

        def respond(request):
            calls.append(request)
            token = request.url.params.get("page_token")
            if len(calls) == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            return httpx.Response(200, json={"bars": [{"c": 50 if token else 49}],
                                             "next_page_token": None if token else "next"})

        original = httpx.Client
        with (patch.object(history, "_alpaca_headers", return_value={}),
              patch.object(history.httpx, "Client", side_effect=lambda **kwargs:
                           original(transport=httpx.MockTransport(respond), **kwargs))):
            day = datetime(2026, 11, 25, tzinfo=timezone.utc)
            rows = history.AlpacaHistory().bars("MU", "1Day", day, day + timedelta(days=4))
        self.assertEqual(rows, [{"c": 49}, {"c": 50}])
        self.assertTrue(all(request.url.params["adjustment"] == "split,dividend" for request in calls))

    def test_history_refresh_failure_labels_persisted_data(self):
        observations = object()
        gaps = []
        with (patch.object(intelligence, "load_history", side_effect=ValueError("provider unavailable")),
              patch.object(intelligence, "cached_history", return_value=(observations, {"feed": "iex"}))):
            bars, quality = intelligence._history("MU", "1Day", datetime.now(timezone.utc), gaps)
        self.assertIs(bars, observations)
        self.assertTrue(quality["refresh_failed"])
        self.assertIn("Showing stored history after a refresh failure", gaps)


class AnalysisTest(unittest.TestCase):
    def bars(self, n):
        start = datetime(2025, 1, 1, tzinfo=timezone.utc)
        return [history.Bar(start + timedelta(days=i), (start + timedelta(days=i)).date(),
                            100 + i, 101 + i, 99 + i, 100 + i, 1000, 100 + i) for i in range(n)]

    def test_indicators_against_linear_series(self):
        bars = self.bars(253)
        values = technicals.indicators(bars, "1Day")
        self.assertEqual(values["sma"][20], 342.5)
        self.assertAlmostEqual(values["ema"][9], 348)
        self.assertAlmostEqual(values["macd"]["line"], 7)
        self.assertEqual(values["rsi14"], 100)
        self.assertEqual(values["adx14"], 100)
        self.assertEqual(values["atr14"], 2)
        self.assertEqual(values["relative_daily_volume20"], 1)
        self.assertEqual(values["obv"], 252000)
        self.assertAlmostEqual(values["session_returns_pct"][252], 252)
        self.assertEqual(technicals.indicators(bars[:3], "1Day")["sma"][200], None)
        self.assertAlmostEqual(technicals.comparative(bars, bars)[20]["beta"], 1)

    def test_edgar_excludes_later_amendments_in_as_of_replay(self):
        row = {"start": "2025-09-01", "end": "2025-11-30", "filed": "2025-12-20",
               "form": "10-Q", "val": 100, "accn": "0000000001-25-000001"}
        amended = {**row, "filed": "2026-01-10", "val": 90, "form": "10-Q/A",
                   "accn": "0000000001-26-000001"}
        data = {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [row, amended]}}}}}
        before = fundamentals.company_facts(data, 1, date(2025, 12, 24))
        after = fundamentals.company_facts(data, 1, date(2026, 2, 1))
        self.assertEqual(before["quarters"][0]["metrics"]["revenue"], 100)
        self.assertEqual(after["quarters"][0]["metrics"]["revenue"], 90)

    def test_news_rejects_wrong_ticker_and_deduplicates_without_scoring_conflicting_claims(self):
        story = {"title": "MU raises outlook", "url": "https://example.com/story?ref=1", "source": "Example",
                 "published": "2026-11-27T20:00:00+00:00", "symbols": ["MU"]}
        posts = [story, {**story, "title": " MU RAISES outlook! ", "url": "https://other.test/duplicate"},
                 {**story, "title": "MU cuts outlook", "url": "https://example.com/updated"},
                 {**story, "title": "Wrong ticker", "url": "https://example.com/wrong", "symbols": ["AMD"]}]
        events = supplementary._news_items("MU", "Micron", posts)
        self.assertEqual(len(events), 2)
        self.assertTrue(all(event["category"] == "guidance" and event["sentiment"] == "uncertain"
                            and event["verification"] == "unverified" for event in events.values()))

    def test_configurable_scoring_and_separate_risk_gate(self):
        config = {"weights": dict(zip(decision_engine.FACTORS, (25, 15, 15, 15, 10, 10, 5, 5))),
                  "lookback": 20, "buy_threshold": .3, "sell_threshold": -.3, "position_limit": .2,
                  "sector_limit": .4, "minimum_coverage": .5}
        decision_engine.validate(config)
        profile = {"daily_indicators": {"distance_from_sma_pct": {20: 12}},
                   "fundamentals": {"quarters": [{"metrics": {"revenue_yoy_pct": 21}}]},
                   "relationships": {"sector": ["SOXX"]},
                   "comparisons": {"SOXX": {"relative": {20: {"relative_return_points": 12}}}},
                   "options": {"feed": "opra"}}
        day = date(2026, 11, 27)
        clean = decision_engine.inputs(profile, config, {"market_data_usable": True}, day)
        self.assertEqual(decision_engine.decide(clean)["decision"], "buy")
        blocked = decision_engine.inputs(profile, config, {"market_data_usable": True, "blocks": ["limit"]}, day)
        self.assertEqual(decision_engine.decide(blocked)["outlook"], "buy")
        self.assertEqual(decision_engine.decide(blocked)["decision"], "hold")
        stale = decision_engine.inputs(profile, config, {"market_data_usable": False}, day)
        self.assertEqual(decision_engine.decide(stale)["decision"], "insufficient_evidence")
        changed = {**config, "weights": {**config["weights"], "technical": 5, "options": 25}}
        decision_engine.validate(changed)
        low_coverage = decision_engine.inputs(profile, changed, {"market_data_usable": True}, day)
        self.assertEqual(decision_engine.decide(low_coverage)["decision"], "insufficient_evidence")

    def test_replay_excludes_publication_day_and_applies_cost_and_benchmark(self):
        days = [date(2026, 11, 25) + timedelta(days=i) for i in range(4)]
        closes = {"AAA": list(zip(days, [10, 100, 110, 120])), "SPY": list(zip(days, [20, 100, 105, 110]))}
        report = measure([(datetime(2026, 11, 25), "AAA", "buy")], closes, 2, "SPY", 100)
        expected = 120 * .99 / 101 - 1
        self.assertAlmostEqual(report["mean_buy_return"], expected)
        self.assertAlmostEqual(report["mean_benchmark_excess_net_return"], expected - .1)
