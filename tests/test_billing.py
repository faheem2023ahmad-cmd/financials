import json
import unittest
from unittest.mock import patch

import httpx

from advisor import billing, model_comparison as models


class BillingTests(unittest.TestCase):
    def test_snapshot_and_paged_spending(self):
        settings = {"OPENAI_CREDIT_USD": "4.02", "OPENAI_ADMIN_KEY": "test",
                    "OPENAI_CREDIT_AS_OF": "2026-01-01T00:00:00Z"}
        def page(amount, more):
            return httpx.Response(200, request=httpx.Request("GET", "https://api.openai.com"),
                                  json={"data": [{"results": [{"amount": {"currency": "usd", "value": amount}}]}],
                                        "has_more": more, "next_page": "next" if more else None})
        with patch.dict("os.environ", settings), patch.object(httpx.Client, "get") as get:
            get.side_effect = [page(0.2, True), page(0.3, False), httpx.ReadTimeout("timeout")]
            self.assertEqual(billing.balance()["usd"], 3.52)
            self.assertEqual(get.call_args.kwargs["params"]["page"], "next")
            self.assertIn("sync failed", billing.balance()["status"])
            with patch.dict("os.environ", {"OPENAI_ADMIN_KEY": ""}):
                self.assertEqual(billing.balance()["usd"], 4.02)
            self.assertEqual(get.call_count, 3)

    def test_extended_review_request(self):
        snapshot = {"stocks": [{"symbol": "MU", "sources": []}]}
        content = {"decisions": [{"symbol": "MU", "decision": "hold", "reason": "Mixed.", "source_ids": []}]}
        response = httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(content)}}]})
        with patch.dict("os.environ", {"OPENAI_API_KEY": "test", "NEWS_REVIEW_OPENAI_EXTENDED_MODEL": "custom"}),                 patch.object(httpx, "post", return_value=response) as post:
            status, _ = models._request("openai", models.extended_model(), snapshot, prompt=models.EXTENDED_PROMPT)
            self.assertEqual(status, "completed")
            payload = post.call_args.kwargs["json"]
            self.assertEqual(payload["model"], "custom")
            self.assertEqual(payload["reasoning_effort"], "high")
