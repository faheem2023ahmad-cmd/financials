"""Standard USD per million tokens (input, cached input, output).
https://developers.openai.com/api/docs/pricing/
"""
import re

RATES = {
    "gpt-4o-mini": (0.15, 0.075, 0.60),
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "gpt-6.1-terra": (1, 0.05, 5),
    "gpt-6.2-sol": (2, 0.10, 10),
    "gpt-6.3-astra": (8, 0.40, 40),
}


def estimate(model, usage):
    if not isinstance(usage, dict):
        return None
    counts = (usage.get("prompt_tokens"), usage.get("completion_tokens"),
              (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0))
    if any(type(n) is not int or n < 0 for n in counts):
        return None
    prompt, completion, cached = counts
    if cached > prompt:
        return None
    rates = RATES.get(re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model))
    usd = None
    if rates:
        # Completion tokens already include reasoning tokens.
        usd = ((prompt - cached) * rates[0] + cached * rates[1] + completion * rates[2]) / 1e6
    return {"input": prompt, "cached": cached, "output": completion, "usd": usd}
