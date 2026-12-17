import copy
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from advisor import accounts, market_sources, store
from advisor.analysis import analyze, plan_check, valuation
from advisor.main import app


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.trades = []
        self.state, self.revision = {}, 0
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"MARKET_MODE": "demo"}).start()
        patch.object(store, "read", side_effect=lambda: (copy.deepcopy(self.state), self.revision)).start()
        patch.object(store, "write", side_effect=self.save).start()
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        patch.object(accounts, "session_user", side_effect=lambda token: (
            {"id": 2, "username": "advisor", "admin": False, "must_change_password": False}
            if token == "test-session" else None
        )).start()
        self.auth = {"Cookie": accounts.COOKIE + "=test-session"}

    def save(self, state, revision, *, trade=None):
        if revision != self.revision:
            raise store.Conflict()
        self.state, self.revision = copy.deepcopy(state), revision + 1
        if trade is not None:
            self.trades.append(trade)

    def post(self, route, data, status=200):
        response = self.client.post("/api/" + route, json=data, headers=self.auth)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_trade_cash_basis_and_stale_submission(self):
        trade = {"symbol": "MU", "shares": 2, "price": 10, "side": "buy", "revision": 0}
        self.post("portfolio/trade", trade, 400)
        self.post("cash", {"amount": 100})
        self.post("portfolio/trade", dict(trade, revision=1))
        self.post("portfolio/trade", dict(trade, revision=1), 409)
        self.post("portfolio/trade", dict(trade, price=20, revision=2))
        self.assertEqual(self.state["holdings"]["MU"]["cost"], 15)
        self.assertEqual(self.state["cash"], 40)
        sale = dict(trade, side="sell", price=25, revision=3)
        self.post("portfolio/trade", dict(sale, shares=5), 400)
        self.post("portfolio/trade", dict(sale, shares=0), 422)
        self.post("portfolio/trade", dict(sale, shares=1.5))
        self.assertEqual(self.state["cash"], 77.5)
        self.assertEqual(self.state["holdings"]["MU"]["cost"], 15)
        self.post("portfolio/trade", dict(sale, shares=2.5, revision=4))
        self.assertEqual(self.state["cash"], 140)
        self.assertNotIn("MU", self.state["holdings"])
        self.assertEqual([t["side"] for t in self.trades], ["buy", "buy", "sell", "sell"])
        self.assertEqual([t["realized"] for t in self.trades], [None, None, 15, 25])
        self.assertEqual(self.trades[-1]["cash_before"], 77.5)
        self.assertEqual(self.trades[-1]["cash_after"], 140)

    def test_credit_privacy_and_extended_review(self):
        self.assertEqual(self.client.get("/api/openai-credit", headers=self.auth).status_code, 403)
        with patch("advisor.main.model_comparison.run", return_value="run") as run:
            self.post("news-reviews/run?extended=true", {})
            self.assertTrue(run.call_args.kwargs["extended"])
            self.assertEqual(run.call_args.args[2], ("openai",))

    def test_auth_and_validation(self):
        self.assertEqual(self.client.get("/", follow_redirects=False).status_code, 303)
        self.assertEqual(self.client.get("/api/admin/users", headers=self.auth).status_code, 403)
        self.assertEqual(self.client.get("/", headers=self.auth).status_code, 200)
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.post("holdings", {"symbol": "MU", "shares": -1, "cost": 100}, 422)

    def test_portfolio_selects_newest_trade_per_holding(self):
        now = datetime.now(timezone.utc)
        old = (now - timedelta(days=5)).isoformat()
        recent = (now - timedelta(minutes=2)).isoformat()
        self.state["holdings"] = {
            symbol: {"shares": 2, "cost": 10, "updated_at": recent} for symbol in ("MU", "NVDA", "MSFT")
        }
        batches = {
            "iex": {"MU": {"p": 11, "t": old}, "NVDA": {"p": 15, "t": old}},
            "overnight": {"MU": {"p": 12, "t": recent}},
        }
        settings = {"MARKET_MODE": "connected", "ALPACA_DATA_FEED": "iex"}
        with (
            patch.dict(os.environ, settings),
            patch.object(market_sources, "_alpaca_headers", return_value={}),
            patch.object(market_sources, "_latest_trades", side_effect=lambda symbols, feed, headers: batches.get(feed, {})) as trades,
        ):
            response = self.client.get("/api/portfolio", headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(all(call.args[0] == ("MU", "NVDA", "MSFT") for call in trades.call_args_list))
        rows = {row["symbol"]: row for row in response.json()["rows"]}
        self.assertEqual((rows["MU"]["price_feed"], rows["MU"]["basis"], rows["MU"]["pnl"]), ("overnight", 20, 4))
        self.assertTrue(rows["NVDA"]["stale"])
        self.assertIsNone(rows["MSFT"]["value"])

    def test_portfolio_rename_conflict_and_delete(self):
        holding = {"shares": 1.5, "cost": 100}
        self.post("holdings", {"symbol": "NVIDIA", **holding})
        original = self.state["holdings"]["NVIDIA"]["updated_at"]
        self.post("holdings", {"symbol": "NVDA", **holding, "original_symbol": "NVIDIA", "original_updated_at": original})
        self.assertEqual(set(self.state["holdings"]), {"NVDA"})
        self.post("holdings", {"symbol": "MU", **holding})
        self.post("holdings", {"symbol": "MU", **holding, "original_symbol": "NVDA"}, 409)
        self.assertEqual(set(self.state["holdings"]), {"NVDA", "MU"})
        self.post("holdings/delete", {"symbol": "NVDA", "original_updated_at": original}, 409)
        self.post("holdings/delete", {"symbol": "NVDA", "original_updated_at": self.state["holdings"]["NVDA"]["updated_at"]})
        self.assertEqual(set(self.state["holdings"]), {"MU"})

    def test_news_review_report_filters_and_manual_trigger(self):
        from datetime import datetime

        with patch("advisor.main.review_history", return_value={"runs": [], "has_next": False}) as history:
            response = self.client.get("/api/news-reviews", headers=self.auth, params={
                "symbol": "mu", "start": "2026-11-23T09:00", "end": "2026-11-23T16:00", "page": 2,
            })
        self.assertEqual(response.status_code, 200)
        history.assert_called_once_with("MU", datetime(2026, 11, 23, 9), datetime(2026, 11, 23, 16, 1), 2)
        self.assertEqual(self.client.get("/api/news-reviews").status_code, 401)
        with patch("advisor.main.run_review", side_effect=[True, False]) as run:
            self.post("news-reviews/run", {})
            self.post("news-reviews/run", {}, 409)
        self.assertEqual(run.call_args.kwargs["trigger"], "manual")

    def test_portfolio_plan_journal_and_paper_are_separate(self):
        self.post("holdings", {"symbol": "GOOGL", "shares": 3, "cost": 180})
        self.post("holdings", {"symbol": "MU", "shares": 3, "cost": 100})
        self.post("cash", {"amount": 75})
        self.post("watchlist", {"symbol": "mu"})
        self.post("plans", {"symbol": "MU", "horizon": "trade", "thesis": "Sample case",
                            "entry": 120, "earnings_after": "2025-02-07"})
        result = self.client.get("/api/analysis/MU", headers=self.auth).json()
        self.assertEqual([check["status"] for check in result["checks"]], ["Met", "Pending"])
        decision = {"symbol": "MU", "horizon": "trade", "reason": "Simulated fill", "shares": 2, "fill": 90}
        self.post("journal", {**decision, "action": "paper_sell"}, 400)
        self.post("journal", {**decision, "action": "paper_buy"})
        self.post("journal", {**decision, "action": "paper_sell"})
        self.post("journal", {**decision, "action": "wait", "shares": None, "fill": None})
        result = self.client.get("/api/portfolio", headers=self.auth).json()
        self.assertEqual(result["cash"], 75)
        self.assertEqual([row["shares"] for row in result["rows"]], [3, 3])
        self.assertEqual(self.state["paper"]["MU"], 0)
        self.assertEqual(len(self.state["journal"]), 3)
        self.assertEqual(self.post("scenario", {"shares": 3, "entry": 90, "exit": 81})["pnl"], -27)

    def test_calculations_and_missing_data(self):
        self.assertEqual(valuation(3, 180, 190)["pnl"], 30)
        self.assertIsNone(valuation(3, 100, None)["pnl"])
        snapshot = analyze("MU", "demo")
        self.assertIsNotNone(snapshot["ma50"])
        self.assertEqual(plan_check({"entry": 100}, {**snapshot, "stale": True})[0]["status"], "Data unavailable")

    def test_connected_alpaca_and_edgar(self):
        accession = "0000007231-25-000001"
        pages = [
            {"bars": [{"t": "2025-01-29T05:00:00Z", "c": 90, "v": 100}], "next_page_token": "next"},
            {"bars": [{"t": "2025-01-30T05:00:00Z", "c": 100, "v": 200}], "next_page_token": None},
        ]

        def alpaca_response(request):
            self.assertEqual(request.headers["APCA-API-KEY-ID"], "test-key")
            self.assertEqual(request.url.params["feed"], "iex")
            page = int(request.url.params.get("page_token") == "next")
            return httpx.Response(200, json=pages[page])

        def sec_response(url, *_args):
            if url.endswith("company_tickers.json"):
                return {"0": {"ticker": "MU", "cik_str": 7231}}
            if "/submissions/" in url:
                return {"filings": {"recent": {"form": ["10-Q"], "filingDate": ["2025-01-10"],
                                               "accessionNumber": [accession]}}}
            period = {"form": "10-Q", "start": "2024-10-01", "end": "2024-12-31",
                      "filed": "2025-01-10", "accn": accession, "val": 500}
            return {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [period]}}}}}

        client_type = httpx.Client

        def client_factory(**kwargs):
            return client_type(transport=httpx.MockTransport(alpaca_response), **kwargs)

        market_sources._alpaca_bars.cache_clear()
        self.addCleanup(market_sources._alpaca_bars.cache_clear)
        settings = {
            "MARKET_PROVIDER": "alpaca", "ALPACA_DATA_FEED": "iex", "ALPACA_API_KEY": "test-key",
            "ALPACA_API_SECRET": "test-secret", "SEC_USER_AGENT": "Test contact@example.com",
            "NEWS_PROVIDER": "none", "EARNINGS_PROVIDER": "none",
        }
        with (
            patch.dict(os.environ, settings),
            patch("advisor.market_sources.httpx.Client", side_effect=client_factory),
            patch("advisor.market_sources._sec_json", side_effect=sec_response),
        ):
            result = analyze("MU", "connected")
        self.assertEqual(result["price_source"], "Alpaca (IEX)")
        self.assertEqual(result["price"], 100)
        self.assertEqual(result["spy_pct"], result["change_pct"])
        self.assertEqual([item["type"] for item in result["evidence"]], ["filing", "financials"])
        self.assertEqual(result["evidence"][1]["detail"]["Revenue"], 500)
        self.assertIn("Upcoming earnings calendar not configured", result["gaps"])

    def test_connected_fmp_remains_selectable(self):
        def provider(endpoint, **_params):
            if endpoint == "historical-price-eod/full":
                return [{"date": "2025-01-30", "close": 99, "volume": 200}]
            return []

        with patch.dict(os.environ, {"MARKET_PROVIDER": "fmp"}), patch("advisor.analysis.provider", side_effect=provider):
            result = analyze("MU", "connected")
        self.assertEqual(result["price_source"], "Financial Modeling Prep")
        self.assertEqual(result["price"], 99)

    def test_today_news_matches_only_open_holdings(self):
        self.state = {
            "holdings": {"MU": {"shares": 2}, "MSFT": {"shares": 0}},
            "watchlist": ["GOOGL"],
            "paper": {"NVDA": 3},
        }
        articles = [
            {"headline": f"{symbol} headline", "url": f"https://example.com/{symbol}",
             "created_at": "2025-01-30T10:00:00Z", "symbols": [symbol]}
            for symbol in ("GOOGL", "MU", "MSFT", "NVDA")
        ]
        market_sources._alpaca_news.cache_clear()
        self.addCleanup(market_sources._alpaca_news.cache_clear)
        provider_response = httpx.Response(
            200, json={"news": articles}, request=httpx.Request("GET", "https://data.alpaca.markets")
        )
        with (
            patch.dict(os.environ, {"ALPACA_API_KEY": "test-key", "ALPACA_API_SECRET": "test-secret"}),
            patch.object(market_sources.httpx, "get", return_value=provider_response) as request,
        ):
            self.assertEqual(self.client.get("/api/news").status_code, 401)
            response = self.client.get("/api/news", headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(request.call_count, 2)
        self.assertNotIn("symbols", request.call_args_list[0].kwargs["params"])
        self.assertEqual(request.call_args_list[1].kwargs["params"]["symbols"], "MU")
        self.assertEqual(len(response.json()["market"]["articles"]), 4)
        portfolio = response.json()["portfolio"]["articles"]
        self.assertEqual([(item["title"], item["symbols"]) for item in portfolio], [("MU headline", ["MU"])])
