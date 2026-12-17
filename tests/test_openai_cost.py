import unittest

from advisor.openai_cost import estimate


class CostTests(unittest.TestCase):
    def test_cached_and_reasoning_tokens(self):
        usage = {"prompt_tokens": 10000, "completion_tokens": 2000,
                 "prompt_tokens_details": {"cached_tokens": 4000},
                 "completion_tokens_details": {"reasoning_tokens": 1500}}
        cost = estimate("gpt-4o-mini-2024-07-18", usage)
        self.assertAlmostEqual(cost["usd"], 0.0024)
        self.assertEqual(cost["output"], 2000)

    def test_unknown_price_and_missing_usage(self):
        usage = {"prompt_tokens": 100, "completion_tokens": 20}
        self.assertIsNone(estimate("unknown", usage)["usd"])
        self.assertIsNone(estimate("gpt-4o-mini", None))
        self.assertAlmostEqual(estimate("gpt-6.2-sol", usage)["usd"], 0.0004)
