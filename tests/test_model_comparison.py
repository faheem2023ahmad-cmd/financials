import json
import unittest
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import httpx

from advisor import model_comparison as comparison, news_review


ITEM = {"symbol": "MU", "price": 90, "price_date": "2026-11-27", "price_usable": False,
        "held_shares": 2, "on_watchlist": True, "technical": {"setup": {"saved_exit": 50}},
        "gaps": ["Recorded cash unavailable"], "upcoming_earnings": [],
        "news": [{"id": "news:1", "title": "Latest company update"}], "company_evidence": []}
DECISION = {"symbol": "MU", "decision": "hold", "reason": "Mixed evidence.", "source_ids": ["news:1"]}
RESULT = {"decisions": [DECISION]}


class ModelComparisonTest(unittest.TestCase):
    def test_gemini_accepts_a_bare_array_and_validates_every_ticker(self):
        snapshot = comparison._public_snapshot([(ITEM, {})], "connected")
        def response(decisions):
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                   "message": {"content": json.dumps(decisions)}}]})
        with (patch.dict("os.environ", {"GEMINI_API_KEY": "example-key"}),
              patch.object(comparison.httpx, "post", side_effect=[response([DECISION]), response([])]) as post):
            self.assertEqual(comparison._request("gemini", "gemini-3.1-flash-lite", snapshot)[0], "completed")
            self.assertEqual(comparison._request("gemini", "gemini-3.1-flash-lite", snapshot)[0], "failed")
        self.assertEqual(post.call_args.kwargs["json"]["response_format"]["type"], "json_schema")

    def test_shared_input_excludes_portfolio_and_validates_sources(self):
        snapshot = comparison._public_snapshot([(ITEM, {})], "connected")
        public = snapshot["stocks"][0]
        self.assertFalse(public["price_usable"])
        self.assertNotIn("held_shares", public)
        self.assertNotIn("setup", public["technical"])
        self.assertEqual(public["coverage_gaps"], [])
        self.assertEqual(comparison._validated(RESULT, snapshot), [DECISION])
        for invalid in ({"decisions": [DECISION, DECISION]}, {"decisions": [{**DECISION, "source_ids": ["foreign"]}]}):
            with self.assertRaises(ValueError):
                comparison._validated(invalid, snapshot)

    def test_provider_specific_errors_do_not_leak_response_or_key(self):
        snapshot = comparison._public_snapshot([(ITEM, {})], "connected")
        with (patch.dict("os.environ", {"GEMINI_API_KEY": "example-key"}),
              patch.object(comparison.httpx, "post", return_value=httpx.Response(429, text="secret-response")) as post):
            status, result = comparison._request("gemini", "test-model", snapshot)
        self.assertEqual(status, "failed")
        self.assertIn("quota", result["message"])
        self.assertNotIn("secret-response", str(result))
        self.assertEqual(post.call_count, 1)

    def test_selected_models_run_once_and_openai_is_published_without_another_call(self):
        for selected in [("openai", "gemini", "nemotron", "muse"), ("gemini",), ("openai", "muse")]:
            with self.subTest(selected=selected):
                cursor = Mock()
                cursor.execute.return_value.fetchall.return_value = []
                cursor.execute.return_value.fetchval.return_value = 0
                cursor.execute.return_value.fetchone.return_value = None
                connection = Mock()
                connection.cursor.return_value = cursor
                with (patch.object(comparison.store, "connection", return_value=connection),
                      comparison.store.for_user(1),
                      patch.object(news_review, "_evaluate", return_value=("completed", {}, [(ITEM, {})])),
                      patch.object(comparison, "_request", side_effect=lambda *args, **kwargs: ("completed", deepcopy(RESULT))) as request):
                    run = comparison.run(datetime.now(timezone.utc), "connected", selected)
                self.assertTrue(run)
                individual = [call for call in request.call_args_list if "prompt" not in call.kwargs]
                synthesis = [call for call in request.call_args_list if "prompt" in call.kwargs]
                self.assertCountEqual([call.args[0] for call in individual], selected)
                self.assertEqual(len({json.dumps(call.args[2]) for call in individual}), 1)
                self.assertEqual(len(synthesis), int(len(selected) == 4))
                if synthesis:
                    self.assertEqual(synthesis[0].args[2]["stocks"][0]["vote_weights"]["hold"], 100)
                writes = [call for call in cursor.execute.call_args_list if "INSERT dbo.UserNewsReviewDecision" in call.args[0]]
                self.assertEqual(len(writes), int("openai" in selected))
                if writes:
                    self.assertEqual(writes[0].args[9], DECISION["decision"])

    def test_final_rejects_direction_without_majority_weight(self):
        inputs = {
            provider: ("model", "completed", {"decisions": [{**DECISION, "decision": action}]})
            for provider, action in zip(comparison.FINAL_WEIGHTS, ("sell", "hold", "sell", "hold"))
        }
        with patch.object(comparison, "_request", return_value=("completed", {"decisions": [{**DECISION, "decision": "sell"}]})):
            _, status, result = comparison._final_opinion(inputs)
        self.assertEqual(status, "completed")
        self.assertEqual(result["decisions"][0]["decision"], "hold")
        self.assertEqual(result["decisions"][0]["vote_weights"]["sell"], 50)

    def test_sizes_fractional_sell_and_reserves_cash_across_buys(self):
        items = [(ITEM, {}), ({**ITEM, "symbol": "ZZZ"}, {}), ({**ITEM, "symbol": "ZZZZ", "held_shares": 4.5}, {})]
        result = {"decisions": [{"symbol": item["symbol"], "decision": action}
                                for (item, _), action in zip(items, ("buy", "buy", "sell"))]}
        comparison._size_opinion(result, items, 200)
        self.assertEqual([row["suggested_shares"] for row in result["decisions"]], [2, 0, 4.5])

    def test_only_completed_scheduled_changes_send_one_email_after_commit(self):
        changes = [("user@example.com", "AMD", "hold", "sell", 4.5, "The saved exit threshold was crossed."),
                   ("user@example.com", "MU", "buy", "hold", None, "A new entry constraint applies.")]
        for trigger, status, returned, expected in [
            ("scheduled", "completed", changes, True),
            ("scheduled", "completed", [], False),
            ("scheduled", "failed", changes, False),
            ("manual", "completed", changes, False),
        ]:
            with self.subTest(trigger=trigger, status=status, expected=expected):
                cursor = Mock()
                cursor.execute.return_value.fetchall.return_value = []
                cursor.execute.return_value.fetchval.return_value = 0
                cursor.execute.return_value.fetchone.return_value = None
                connection = Mock()
                connection.cursor.return_value = cursor

                def send_after_commit(*args):
                    self.assertEqual(connection.method_calls[-2][0], "commit")
                    self.assertEqual(connection.method_calls[-1][0], "close")

                result = deepcopy(RESULT) if status == "completed" else {"message": "Unavailable"}
                with (patch.object(comparison.store, "connection", return_value=connection),
                      comparison.store.for_user(1),
                      patch.object(news_review, "_evaluate", return_value=("completed", {}, [(ITEM, {})])),
                      patch.object(comparison, "_request", return_value=(status, result)),
                      patch.object(comparison, "_changed_decisions", return_value=returned) as lookup,
                      patch.object(comparison.accounts, "send_email", side_effect=send_after_commit) as send):
                    comparison.run(datetime.now(timezone.utc), "connected", ("openai",), trigger=trigger)

                self.assertEqual(lookup.called, trigger == "scheduled" and status == "completed")
                self.assertEqual(send.call_count, int(expected))
                if expected:
                    self.assertEqual(send.call_args.args[0], "user@example.com")
                    self.assertIn("AMD: Hold → Sell (suggested shares: 4.5)", send.call_args.args[2])
                    self.assertIn("MU: Buy → Hold", send.call_args.args[2])
                    self.assertIn("The saved exit threshold was crossed.", send.call_args.args[2])

    def test_reversal_requires_directional_evidence_and_reuses_prior_label(self):
        prior = {"price_usable": True, "technical": {"setup": {}},
                 "market_comparison": {"symbol": "SPY", "relative_return_points": -3}}
        item = {**ITEM, "symbol": "GOOGL", "held_shares": 4.5, "price": 282.57,
                "price_usable": True, "market_comparison": {"symbol": "SPY", "relative_return_points": -2.5}}
        cursor = Mock()
        cursor.execute.return_value.fetchall.return_value = [("GOOGL", "sell", 279.26, 4.5, json.dumps(prior))]
        raw = {"decisions": [{**DECISION, "symbol": "GOOGL"}]}
        at = datetime.now(timezone.utc)
        result = comparison._published_opinion(cursor, 1, at, raw, [(item, {})], 0)["decisions"][0]
        self.assertEqual(result["decision"], "sell")
        self.assertFalse(result["decision_change"]["accepted"])
        self.assertNotIn("suggested_shares", result)
        self.assertEqual(raw["decisions"][0]["decision"], "hold")
        item["market_comparison"]["relative_return_points"] = 1.5
        result = comparison._published_opinion(cursor, 1, at, raw, [(item, {})], 0)["decisions"][0]
        self.assertEqual(result["decision"], "hold")
        self.assertTrue(result["decision_change"]["accepted"])
        self.assertIn("-3.00 to +1.50 percentage points", result["decision_change"]["reason"])

    def test_same_openai_inputs_reuse_saved_response(self):
        cursor = Mock()
        cursor.execute.return_value.fetchall.return_value = []
        cursor.execute.return_value.fetchval.return_value = 0
        cursor.execute.return_value.fetchone.side_effect = [(json.dumps(RESULT),), None]
        connection = Mock()
        connection.cursor.return_value = cursor
        with (patch.object(comparison.store, "connection", return_value=connection),
              comparison.store.for_user(1),
              patch.object(news_review, "_evaluate", return_value=("completed", {}, [(ITEM, {})])),
              patch.object(comparison, "_request") as request):
            comparison.run(datetime.now(timezone.utc), "connected", ("openai",))
        request.assert_not_called()
