"""Optional earnings and analyst data, labeled with provider and entitlement gaps."""

import csv
import json
import math
import os
import time
from datetime import date, timedelta
from functools import lru_cache

import httpx

from .history import get_response


def number(value):
    if isinstance(value, bool):
        return None
    try:
        numeric = float(value)
        return numeric if math.isfinite(numeric) else None
    except (TypeError, ValueError):
        return None


def _surprise(actual, expected):
    return 100 * (actual - expected) / abs(expected) if actual is not None and expected else None


@lru_cache(maxsize=256)
def _alpha(symbol, function, bucket):
    with httpx.Client(timeout=8) as client:
        response = get_response(client, "https://www.alphavantage.co/query",
                                {"symbol": symbol, "function": function, "apikey": os.environ["ALPHA_VANTAGE_API_KEY"]})
        if function == "EARNINGS_CALENDAR" and response.text.startswith("symbol,"):
            return list(csv.DictReader(response.text.splitlines()))
        payload = response.json()
    if not isinstance(payload, dict) or {"Information", "Note", "Error Message"} & payload.keys():
        raise ValueError("Alpha Vantage endpoint denied, rate limited, or unavailable.")
    return payload


@lru_cache(maxsize=512)
def _finn(symbol, endpoint, params, bucket):
    with httpx.Client(timeout=8) as client:
        return get_response(client, "https://api.finnhub.io/api/v1/" + endpoint,
                            {**dict(params), "symbol": symbol, "token": os.environ["FINNHUB_API_KEY"]}).json()


def _capture(output, field, produce, gaps, provider):
    try:
        value = produce()
        if value:
            json.dumps(value, allow_nan=False)
            output[field] = value
        else:
            gaps.append(f"{provider} returned no {field.replace('_', ' ')}")
    except (ValueError, TypeError, KeyError, AttributeError):
        gaps.append(f"{provider} {field.replace('_', ' ')} unavailable or outside the configured entitlement")


def _events(rows, symbol, source):
    events = []
    for row in rows:
        if row.get("symbol", symbol) != symbol:
            continue
        day = date.fromisoformat(row.get("reportDate") or row.get("reportedDate") or row["date"])
        actual = number(row.get("epsActual", row.get("reportedEPS")))
        estimate = number(row.get("epsEstimate", row.get("estimatedEPS", row.get("estimate"))))
        revenue, revenue_estimate = number(row.get("revenueActual")), number(row.get("revenueEstimate"))
        events.append({"date": day.isoformat(), "session_hint": row.get("hour") or row.get("reportTime"),
                       "fiscal_period": row.get("fiscalDateEnding"), "source": source, "title": "Earnings",
                       "eps_actual": actual, "eps_expected": estimate, "revenue_actual": revenue,
                       "revenue_expected": revenue_estimate, "eps_surprise_pct": _surprise(actual, estimate),
                       "revenue_surprise_pct": _surprise(revenue, revenue_estimate)})
    return events


def earnings_profile(symbol, today, days, bars=()):
    bucket = int(time.time()) // 3600
    output, gaps = {}, []
    if os.getenv("ALPHA_VANTAGE_API_KEY"):
        for function, label, parse in (
            ("EARNINGS_CALENDAR", "alpha_calendar", lambda data: _events(data, symbol, "Alpha Vantage")),
            ("EARNINGS", "alpha_history", lambda data: _events(data["quarterlyEarnings"][:12], symbol, "Alpha Vantage")),
            ("EARNINGS_ESTIMATES", "alpha_estimate_revisions", lambda data: data.get("estimates")),
            ("OVERVIEW", "alpha_valuation", lambda data: {key: number(data.get(key)) for key in ("ForwardPE", "PEGRatio")}),
        ):
            _capture(output, label, lambda: parse(_alpha(symbol, function, bucket)), gaps, "Alpha Vantage")
    if os.getenv("FINNHUB_API_KEY"):
        recent_window = (("from", (today - timedelta(days=364)).isoformat()), ("to", today.isoformat()))
        upcoming_window = (("from", today.isoformat()), ("to", (today + timedelta(days=days)).isoformat()))
        for label, endpoint, params, parse in (
            ("finnhub_calendar", "calendar/earnings", upcoming_window, lambda data: _events(data["earningsCalendar"], symbol, "Finnhub")),
            ("finnhub_history", "calendar/earnings", recent_window, lambda data: _events(data["earningsCalendar"], symbol, "Finnhub")),
            ("recommendation_trends", "stock/recommendation", (), lambda data: data[:12]),
            ("recommendation_changes", "stock/upgrade-downgrade", recent_window, lambda data: data[:15]),
            ("price_targets", "stock/price-target", (), lambda data: {**data, "range": (
                number(data["targetHigh"]) - number(data["targetLow"]))}),
            ("eps_estimates", "stock/eps-estimate", (("freq", "annual"),), lambda data: data["data"]),
            ("revenue_estimates", "stock/revenue-estimate", (("freq", "annual"),), lambda data: data["data"]),
            ("institutional_holdings", "stock/ownership", (("limit", 10),), lambda data: data.get("ownership")),
        ):
            _capture(output, label, lambda: parse(_finn(symbol, endpoint, params, bucket)), gaps, "Finnhub")
    if not output:
        gaps.append("Earnings consensus and analyst coverage need authorized Alpha Vantage or Finnhub credentials")
    events = [event for key in ("finnhub_history", "finnhub_calendar", "alpha_history", "alpha_calendar")
              for event in output.pop(key, [])]
    upcoming, historical = {}, {}
    for event in events:
        day = date.fromisoformat(event["date"])
        reported = event["eps_actual"] is not None or event["revenue_actual"] is not None
        group = upcoming if day >= today and not reported else historical
        if day <= today + timedelta(days=days):
            # Keep the preferred provider's report intact. Estimates may reflect different consensus panels.
            group.setdefault(event["date"], event)
    for event in historical.values():
        day = date.fromisoformat(event["date"])
        close = {bar.session: bar.close for bar in bars}
        later = [session for session in close if session > day]
        earlier = [session for session in close if session < day]
        hint = str(event["session_hint"]).lower()
        if hint in {"amc", "post-market"} and day in close and later:
            event["reaction_pct"] = 100 * (close[min(later)] / close[day] - 1)
        elif hint in {"bmo", "pre-market"} and day in close and earlier:
            event["reaction_pct"] = 100 * (close[day] / close[max(earlier)] - 1)
        else:
            event["reaction_pct"] = None
    return {"upcoming": [upcoming[key] for key in sorted(upcoming)], "historical": [
        historical[key] for key in sorted(historical, reverse=True)[:12]], "analyst": output, "gaps": gaps}
