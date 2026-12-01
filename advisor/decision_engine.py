"""Versioned directional scores and separate portfolio checks."""

import json
import math
from contextlib import closing
from datetime import timedelta
from statistics import mean

from . import store

VERSION = "hybrid-v1"
FACTORS = ("technical", "fundamental", "relative", "catalysts", "earnings", "macro", "options", "portfolio")


def configuration(strategy):
    with closing(store.connection()) as conn:
        row = conn.execute("SELECT TOP (1) Version, Configuration FROM dbo.StrategyConfiguration "
                           "WHERE Strategy=? ORDER BY Version DESC", strategy).fetchone()
    if row is None:
        raise store.StoreError("Strategy configuration is missing.")
    config = json.loads(row[1])
    validate(config)
    return {**config, "strategy": strategy, "version": row[0]}


def validate(config):
    weights = config.get("weights", {})
    if set(weights) != set(FACTORS) or any(type(weight) not in {int, float} or not math.isfinite(weight) or weight < 0
                                          for weight in weights.values()) or sum(weights.values()) != 100:
        raise ValueError("Strategy weights must cover all eight factors and sum to 100.")
    if sum(weights[key] for key in FACTORS if key != "portfolio") == 0:
        raise ValueError("Strategy must assign weight to at least one directional factor.")
    for key in ("minimum_coverage", "position_limit", "sector_limit"):
        if type(config.get(key)) not in {int, float} or not 0 < config[key] <= 1:
            raise ValueError(f"Strategy {key} must be greater than zero and at most one.")
    if not (type(config.get("sell_threshold")) in {int, float} and type(config.get("buy_threshold")) in {int, float}
            and -1 <= config["sell_threshold"] < 0 < config["buy_threshold"] <= 1
            and config.get("lookback") in {5, 20, 60, 90, 252}):
        raise ValueError("Invalid strategy thresholds or lookback.")


def _scale(value, unit):
    return max(-1.0, min(1.0, value / unit)) if value is not None else None


def _factor(value, observed, source, basis):
    return {"score": value, "observed": observed, "source": source, "basis": basis}


def inputs(profile, config, risk, day):
    technical = profile.get("daily_indicators", {})
    averages = technical.get("distance_from_sma_pct", {})
    distance = averages.get({5: 20, 20: 20, 60: 50, 90: 50, 252: 200}[config["lookback"]])
    comparisons = profile.get("comparisons", {})
    sectors = profile.get("relationships", {}).get("sector", [])
    relative = {symbol: comparisons.get(symbol, {}).get("relative", {}).get(config["lookback"]) for symbol in sectors}
    aligned = [row["relative_return_points"] for row in relative.values() if row]
    relative_strength = mean(aligned) if aligned else None
    quarters = profile.get("fundamentals", {}).get("quarters", [])
    recent = quarters[0] if quarters else {}
    growth = recent.get("metrics", {}).get("revenue_yoy_pct")
    vintages = profile.get("macro", {}).get("latest", {})
    vix = vintages.get("VIXCLS", {})
    earnings = profile.get("earnings", {}).get("historical", [])
    latest = next(({key: event.get(key) for key in ("date", "source", "eps_surprise_pct", "eps_expected", "eps_actual")}
                   for event in earnings if event.get("eps_surprise_pct") is not None), {})
    surprise = latest.get("eps_surprise_pct")
    events = sorted({(event["date"], event["title"]) for event in profile.get("event_risks", [])
                     if day.isoformat() <= event["date"] <= (day + timedelta(days=2)).isoformat()})
    catalysts = {}
    for event in profile.get("news", []):
        if event.get("verification") != "confirmed" or event.get("sentiment") not in {"positive", "negative", "neutral"}:
            continue
        if not (day - timedelta(days=7)).isoformat() <= event["published"][:10] <= day.isoformat():
            continue
        catalysts[event["duplicate_event_id"]] = event
    catalyst_scores = [{"negative": -1, "neutral": 0, "positive": 1}[event["sentiment"]] for event in catalysts.values()]
    return {
        "engine": VERSION, "configuration": config, "risk": risk, "near_events": [list(event) for event in events],
        "factors": {
            "technical": _factor(_scale(distance, 10), distance, "Alpaca adjusted daily bars", "Close distance from trend SMA, scaled at 10 percentage points"),
            "fundamental": _factor(_scale(growth, 20), growth, recent.get("sources", {}).get("revenue"),
                                   "Reported quarterly revenue growth scaled at 20 percentage points"),
            "relative": _factor(_scale(relative_strength, 10), relative, "Configured sector benchmarks",
                                "Mean sector excess return scaled at 10 percentage points"),
            "catalysts": _factor(mean(catalyst_scores) if catalyst_scores else None, list(catalysts.values()), "Verified news events",
                                 "Mean of verified distinct event impacts"),
            "earnings": _factor(_scale(surprise, 20), latest or None, latest.get("source"), "EPS surprise scaled at 20 percentage points"),
            "macro": _factor(_scale(20 - vix["value"], 15) if "value" in vix else None,
                             {"date": vix["date"], "value": vix["value"]} if vix else None, "FRED VIXCLS",
                             "Risk regime relative to VIX 20, scaled at 15 points"),
            "options": _factor(None, None, profile.get("options", {}).get("feed"), "Supplementary coverage only until directional validity is established"),
            "portfolio": _factor(risk.get("suitability"), risk, "Workspace portfolio", "Separate suitability and risk overrides"),
        },
    }


def decide(material):
    config, factors, risk = (material[key] for key in ("configuration", "factors", "risk"))
    weight = config["weights"]
    available = [key for key in FACTORS if key != "portfolio" and factors[key]["score"] is not None and weight[key] > 0]
    used = sum(weight[key] for key in available)
    coverage = used / (100 - weight["portfolio"])
    score = sum(weight[key] * factors[key]["score"] for key in available) / used if used else None
    if coverage < config["minimum_coverage"] or not risk.get("market_data_usable"):
        return {"outlook": "insufficient_evidence", "decision": "insufficient_evidence", "score": score,
                "coverage": coverage, "rationale": "Required market data or weighted factor coverage is insufficient."}
    outlook = ("buy" if score >= config["buy_threshold"] else
               "sell" if score <= config["sell_threshold"] else "hold")
    decision, reason = outlook, "The weighted directional score was compared with the configured thresholds."
    if risk.get("exit_met") and risk.get("held_shares", 0) > 0:
        decision, reason = "sell", "The reference price met the saved exit-review threshold."
    elif outlook == "buy" and (risk.get("blocks") or material["near_events"]):
        decision, reason = "hold", "Portfolio checks or a tracked event in the next two days blocked an entry."
    elif outlook == "sell" and not risk.get("held_shares"):
        decision, reason = "hold", "The portfolio has no position to reduce."
    return {"outlook": outlook, "decision": decision, "score": score, "coverage": coverage, "rationale": reason}
