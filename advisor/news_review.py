import asyncio
import hashlib
import json
import logging
import os
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlsplit

from . import store
from . import decision_engine, intelligence
from .analysis import fmp_evidence, positive
from .history import AlpacaHistory, EASTERN
from .market_sources import alpaca_news, edgar_company_review, market_provider, portfolio_trades
from .trade_checks import benchmark_comparison, catalyst_is_near, economic_events, recent_bars, sector_proxy, technical_checks


logger = logging.getLogger(__name__)
POLICY = "rules-v1"
PRIOR_OPENAI_DECISION = (
    "OUTER APPLY (SELECT TOP (1) p.Decision FROM dbo.UserNewsReviewDecision p "
    "JOIN dbo.UserNewsReviewRun r ON r.UserId=p.UserId AND r.ScheduledAtUtc=p.ScheduledAtUtc "
    "WHERE p.UserId=d.UserId AND p.Symbol=d.Symbol AND p.ScheduledAtUtc<d.ScheduledAtUtc "
    "AND p.Status='completed' AND r.Status='completed' AND p.Decision IS NOT NULL "
    "AND r.Model NOT IN ('rules-v1','hybrid-v1') ORDER BY p.ScheduledAtUtc DESC) prior "
)


def _unique_news(stories):
    titles, urls = set(), set()
    unique = []
    for story in sorted(stories, key=lambda row: (row["published"], row["title"], row["url"], row["source"]), reverse=True):
        title = " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", story["title"]).casefold()))
        parsed = urlsplit(story["url"])
        url = (parsed.netloc.lower(), parsed.path.rstrip("/"))
        if not title or title in titles or url in urls:
            continue
        titles.add(title)
        urls.add(url)
        unique.append({"id": f"news:{len(unique) + 1}", **{key: story[key] for key in ("title", "url", "source", "published")}})
        if len(unique) == 4:
            break
    return unique


def _collect(symbol, state, market_mode, observed_at, trades):
    news_error = False
    try:
        news = _unique_news(alpaca_news((symbol,))) if market_mode == "connected" else []
    except ValueError:
        news = []
        news_error = True
    mark = trades.get(symbol)
    price = mark["price"] if mark else None
    price_time = mark["time"] if mark else None
    fresh_price = price_time is not None and -timedelta(minutes=1) <= observed_at - price_time <= timedelta(minutes=30)
    company, upcoming, gaps, bars, industry = [], [], [], [], None
    if market_mode == "connected":
        bars = recent_bars(symbol, market_mode)
        industry, reports, gaps = edgar_company_review(symbol)
        recent_filings = [row for row in reports if row["type"] == "filing"][:2]
        financials = [row for row in reports if row["type"] == "financials"][:2]
        if os.getenv("EARNINGS_PROVIDER", "").strip().lower() == "fmp" or market_provider() == "fmp":
            earnings, errors = fmp_evidence(symbol, {"earnings"})
            if errors:
                gaps.extend(errors)
            upcoming = [{**row, "title": "Upcoming earnings"} for row in earnings
                        if not row["detail"]["reported"] and (price_time is None or row["date"] >= price_time.date().isoformat())]
            reported = [{**row, "title": "Reported earnings"} for row in earnings if row["detail"]["reported"]][:2]
            financials.extend(reported)
        else:
            gaps.append("No dedicated earnings calendar configured. Check dated company announcements in the news.")
        company = [{"id": f"{symbol}:report:{index}", **row}
                   for index, row in enumerate(recent_filings + financials, 1)]
    if news_error:
        gaps.append("News feed unavailable")
    if market_mode != "connected":
        gaps.append("Demo mode has no live market evidence")
    if price is None:
        gaps.append("No eligible trade price returned")
    if not bars:
        gaps.append("Recent daily price and volume history unavailable")
    elif len(bars) < 20:
        gaps.append("Fewer than 20 daily bars available")
    if not company and not news:
        gaps.append("No company evidence returned")
    if mark and mark["feed"] == "delayed_sip":
        gaps.append("The reference trade comes from a delayed feed")
    if bars and any(not positive(bar.get("volume")) for bar in bars):
        gaps.append("Recent daily volume coverage is incomplete")
    if not fresh_price:
        gaps.append("No eligible trade in the last 30 minutes")
    plan = state.get("plans", {}).get(f"{symbol}:trade", {})
    return {
        "symbol": symbol, "on_watchlist": symbol in state.get("watchlist", []),
        "held_shares": state.get("holdings", {}).get(symbol, {}).get("shares", 0),
        "price": price, "price_date": price_time.date().isoformat() if price_time else None,
        "price_session_date": price_time.astimezone(intelligence.EASTERN).date().isoformat() if price_time else None,
        "price_time": price_time.isoformat() if price_time else None, "price_feed": mark["feed"] if mark else None,
        "price_usable": fresh_price, "news_status": "unavailable" if news_error or market_mode != "connected" else "ok", "news": news,
        "company_evidence": company, "upcoming_earnings": upcoming[:2], "industry": industry,
        "sector_proxy": sector_proxy(symbol, industry), "gaps": gaps, "bars": bars,
        "technical": technical_checks(bars, price, plan),
    }


def _add_context(inputs, mode, day, cash):
    if not inputs or mode != "connected":
        return
    reference_days = {item["symbol"]: date.fromisoformat(item["price_date"]) if item["price_date"] else day
                      for item in inputs}
    benchmarks = {"SPY"} | {item["sector_proxy"] for item in inputs if item["sector_proxy"]}
    with ThreadPoolExecutor(max_workers=6) as pool:
        calendars_future = pool.submit(
            lambda: {anchor: economic_events(anchor) for anchor in sorted(set(reference_days.values()))}
        )
        symbols = sorted(benchmarks)
        history = dict(zip(symbols, pool.map(lambda symbol: recent_bars(symbol, mode), symbols)))
        calendars = calendars_future.result()
    holdings = [item for item in inputs if item["held_shares"] > 0]
    priced = {item["symbol"]: item["held_shares"] * item["price"] for item in holdings
              if item["price"] is not None and item["price_usable"]}
    total = sum(priced.values())
    max_loss = _max_planned_loss()
    sectors = {}
    for item in holdings:
        sector = item["sector_proxy"]
        if sector:
            sectors[sector] = sectors.get(sector, 0) + priced.get(item["symbol"], 0)
    for item in inputs:
        sector = item["sector_proxy"]
        bars = item.pop("bars")
        item["market_comparison"] = benchmark_comparison(bars, history["SPY"], "SPY")
        item["sector_comparison"] = benchmark_comparison(bars, history[sector], sector) if sector else None
        anchor_day = reference_days[item["symbol"]]
        events, error = calendars[anchor_day]
        item["economic_events"] = events
        item["nearby_catalysts"] = sorted({
            f'{event["date"]} {event["title"]}'
            for event in item["upcoming_earnings"] + events if catalyst_is_near([event], anchor_day)
        })
        item["max_planned_loss_usd"] = max_loss
        item["portfolio_exposure"] = {
            "holding_weight_pct": round(100 * priced.get(item["symbol"], 0) / total, 2)
            if total and len(priced) == len(holdings) else None,
            "identified_sector_weight_pct": round(100 * sectors.get(sector, 0) / total, 2)
            if sector and total and len(priced) == len(holdings) else None,
            "positions_without_sector": sum(not holding["sector_proxy"] for holding in holdings),
            "basis": "holdings valued at latest trades, excluding cash",
        }
        if error:
            item["gaps"].append(error)
        if item["market_comparison"] is None:
            item["gaps"].append("SPY comparison unavailable")
        if item["sector_comparison"] is None:
            item["gaps"].append("Sector benchmark unavailable")
        if len(priced) != len(holdings):
            item["gaps"].append("Portfolio weights incomplete because some holdings could not be priced")
        if max_loss is None:
            item["gaps"].append("No maximum planned dollar loss configured")
        if cash is None:
            item["gaps"].append("Recorded cash unavailable for Buy sizing")
        item["buy_constraints"] = _buy_constraints(item)


def _max_planned_loss():
    try:
        value = float(os.getenv("NEWS_REVIEW_MAX_TRADE_LOSS_USD", ""))
        if 0 < value < float("inf"):
            return value
    except ValueError:
        pass
    return None


def _buy_constraints(item):
    setup = item["technical"]["setup"]
    constraints = []
    if setup["reward_to_risk"] is None or setup["reward_to_risk"] < 2:
        constraints.append("The measured setup does not show at least 2:1 reward to planned downside")
    ceiling = setup["saved_entry_ceiling"]
    if ceiling is not None and item["price"] is not None and item["price"] > ceiling:
        constraints.append("The latest trade is above the saved entry level")
    if item["nearby_catalysts"]:
        constraints.append("A tracked earnings or economic release falls on the reference trade date or the following day")
    return constraints


def _material_inputs(item, cash, budget, market_mode):
    setup = item["technical"]["setup"]
    market = item.get("market_comparison")
    return {
        "policy": POLICY,
        "market_mode": market_mode,
        "reference_price": item["price"],
        "reference_date": item["price_date"],
        "daily_bar_date": item["technical"].get("daily_bar_date"),
        "market_comparison": market,
        "bar_count": item["bar_count"],
        "saved_entry_ceiling": setup["saved_entry_ceiling"],
        "saved_exit": setup["downside_level"] if setup["downside_source"] == "saved exit review threshold" else None,
        "reward_to_risk": setup["reward_to_risk"],
        "downside_level": setup["downside_level"],
        "buy_constraints": item.get("buy_constraints", []),
        "nearby_catalysts": item.get("nearby_catalysts", []),
        "held_shares": item["held_shares"],
        "recorded_cash": cash,
        "remaining_cash": str(budget.normalize()) if budget is not None else None,
        "max_planned_loss_usd": item.get("max_planned_loss_usd"),
        "company_evidence_available": bool(item["news"] or item["company_evidence"]),
    }


def _buy_quantity(price, budget, max_loss, downside_level):
    if budget is None or budget <= 0 or price is None or price <= 0:
        return 0, budget
    share_price = Decimal(str(price))
    affordable = budget // share_price
    if max_loss is not None:
        if downside_level is None or downside_level >= price:
            return 0, budget
        downside = share_price - Decimal(str(downside_level))
        affordable = min(affordable, Decimal(str(max_loss)) // downside)
    return int(affordable), budget - affordable * share_price


def _decision(inputs, budget):
    price = inputs["reference_price"]
    held = inputs["held_shares"]
    market = inputs["market_comparison"]
    exit_level = inputs["saved_exit"]
    shares = None
    if price is None:
        action, description = "insufficient_evidence", "No eligible reference trade was available."
    elif held > 0 and exit_level is not None and price <= exit_level:
        action, shares = "sell", held
        description = f"The reference trade at ${price:g} met the saved exit-review threshold of ${exit_level:g}."
    elif inputs["bar_count"] < 20 or market is None or not inputs["company_evidence_available"]:
        action, description = "insufficient_evidence", "The entry assessment needs 20 daily bars, a SPY comparison and company evidence."
    elif inputs["buy_constraints"]:
        action, description = "hold", ". ".join(inputs["buy_constraints"]) + "."
    elif market["stock_return_pct"] <= 0 or market["relative_return_points"] < 0:
        action, description = "hold", "The stock needs a positive five-session return and must at least match SPY over those sessions."
    else:
        action, description = "buy", "The setup passed the entry checks and the stock rose over five sessions while at least matching SPY."
        quantity, budget = _buy_quantity(price, budget, inputs["max_planned_loss_usd"], inputs["downside_level"])
        if quantity:
            shares = float(quantity)
        if shares is None:
            description += " The recorded cash and planned-loss limits did not produce a whole-share quantity."
    return {"status": "completed", "decision": action, "shares": shares, "description": description, "sources": []}, budget


def _assessment(item, material, result, previous):
    prior_slot, prior_action, prior_shares, prior_evidence = previous or (None, None, None, {})
    prior_inputs = prior_evidence.get("assessment", {}).get("material_inputs")
    changes = {}
    if prior_inputs is not None:
        changes = {key: {"before": prior_inputs.get(key), "after": material.get(key)}
                   for key in sorted(prior_inputs.keys() | material.keys()) if prior_inputs.get(key) != material.get(key)}
    if prior_slot is None:
        comparison = "First recorded assessment"
    elif prior_inputs is None:
        comparison = "Previous assessment predates the versioned rules and material-input audit"
    elif changes:
        comparison = "Material inputs changed"
    else:
        comparison = "Material inputs unchanged"
    checks = {
        "recent_trade": item["price_usable"],
        "non_delayed_feed": item["price_feed"] not in {None, "delayed_sip"},
        "daily_history": material["bar_count"] >= 20,
        "market_comparison": material["market_comparison"] is not None,
        "company_evidence": material["company_evidence_available"],
        "news_feed": item["news_status"] == "ok",
    }
    return {
        "material_inputs": material,
        "fingerprint": hashlib.sha256(json.dumps(material, sort_keys=True, allow_nan=False).encode()).hexdigest(),
        "previous_review_utc": prior_slot.replace(tzinfo=timezone.utc).isoformat() if prior_slot else None,
        "previous_decision": prior_action,
        "previous_suggested_shares": prior_shares,
        "previous_score": prior_evidence.get("assessment", {}).get("score"),
        "score": result.get("score"),
        "weighted_factor_coverage": result.get("coverage"),
        "outlook": result.get("outlook"),
        "recommendation_changed": prior_slot is not None and (prior_action, prior_shares) != (result["decision"], result["shares"]),
        "comparison": comparison,
        "changed_inputs": changes,
        "confidence": {"coverage_checks_passed": sum(checks.values()), "coverage_checks": checks},
        "trade_eligible": checks["recent_trade"] and checks["non_delayed_feed"] and result["shares"] is not None,
    }


def _hybrid_decision(item, profile, config, budget, state, marks, portfolio_industries, pending, day):
    symbol = item["symbol"]
    risk_holding = state.get("holdings", {}).get(symbol, {})
    holding_cost = risk_holding.get("cost")
    holdings = {ticker: holding for ticker, holding in sorted(state.get("holdings", {}).items()) if holding["shares"] > 0}
    marked = {ticker: holding["shares"] * marks[ticker]["price"] for ticker, holding in holdings.items()
              if ticker in marks and not marks[ticker].get("stale", False)}
    complete = len(holdings) == len(marked)
    portfolio_value = sum(marked.values()) + state.get("cash", 0) if state.get("cash") is not None and complete else None
    industry = portfolio_industries.get(symbol)
    own_weight = marked.get(symbol, 0) / portfolio_value if portfolio_value else None
    sector_weight = (sum(value for ticker, value in marked.items() if portfolio_industries.get(ticker) == industry)
                     / portfolio_value if portfolio_value and industry else None)
    projected_sector_weight = (sector_weight + float(pending.get(industry, 0)) / portfolio_value
                               if sector_weight is not None else None)
    price = item["price"]
    volume = item["technical"].get("average_daily_dollar_volume_proxy")
    setup = item["technical"]["setup"]
    exit_level = setup["downside_level"] if setup["downside_source"] == "saved exit review threshold" else None
    source = profile.get("daily_price_data", {})
    blocks = list(item.get("buy_constraints", []))
    if own_weight is None or sector_weight is None or any(not portfolio_industries.get(ticker) for ticker in holdings):
        blocks.append("Complete position and sector concentration are required for an entry.")
    if budget is None or budget <= 0:
        blocks.append("Recorded buying power is unavailable or exhausted.")
    if own_weight is not None and own_weight >= config["position_limit"]:
        blocks.append("The current position has reached the strategy limit.")
    if projected_sector_weight is not None and projected_sector_weight >= config["sector_limit"]:
        blocks.append("The current sector has reached the strategy limit.")
    risk = {
        "reference_price": price, "price_date": item["price_date"], "held_shares": item["held_shares"],
        "average_purchase_price": holding_cost,
        "unrealized_pnl": (price - holding_cost) * item["held_shares"] if price and holding_cost else None,
        "position_weight": own_weight, "sector_weight": sector_weight, "sector": industry,
        "projected_sector_weight_before_order": projected_sector_weight,
        "volatility_weighted_position": (own_weight * profile["daily_indicators"]["historical_volatility20_annualized_pct"] / 100
                                         if own_weight is not None and
                                         profile.get("daily_indicators", {}).get("historical_volatility20_annualized_pct") is not None else None),
        "daily_dollar_volume_proxy": volume, "recorded_buying_power": str(budget.normalize()) if budget is not None else None,
        "blocks": blocks, "suitability": 0 if blocks else 1,
        "exit_met": price is not None and exit_level is not None and price <= exit_level,
        "saved_exit_review_level": exit_level,
        "saved_entry_ceiling": setup["saved_entry_ceiling"],
        "validated_daily_session": source.get("latest_bar_session"),
        "max_planned_loss_usd": item.get("max_planned_loss_usd"),
        "max_new_exposure": max(0, min(config["position_limit"] - own_weight, config["sector_limit"] - projected_sector_weight)
                                * portfolio_value) if portfolio_value and None not in (own_weight, projected_sector_weight) else None,
        "market_data_usable": bool(price is not None and source.get("latest_completed_session") and
                                   source.get("latest_bar_session") == source["latest_completed_session"] and
                                   item["price_session_date"] >= source["latest_completed_session"] and
                                   not source.get("refresh_failed") and not source.get("invalid_rows")
                                   and not source.get("retained_bars_missing_on_refresh")),
    }
    material = decision_engine.inputs(profile, config, risk, day)
    verdict = decision_engine.decide(material)
    shares = None
    if verdict["decision"] == "sell":
        shares = item["held_shares"]
    elif verdict["decision"] == "buy" and budget is not None and risk["max_new_exposure"] is not None:
        mark = Decimal(str(price))
        affordable = min(budget, Decimal(str(risk["max_new_exposure"]))) // mark
        if risk["max_planned_loss_usd"] is not None:
            downside = Decimal(str(price)) - Decimal(str(setup["downside_level"]))
            affordable = min(affordable, Decimal(str(risk["max_planned_loss_usd"])) // downside)
        if affordable > 0:
            shares = float(affordable)
            budget -= affordable * mark
            pending[industry] = pending.get(industry, Decimal(0)) + affordable * mark
        else:
            verdict.update(decision="hold", rationale="Buying power or an exposure limit prevented a whole-share entry.")
    return material, {**verdict, "status": "completed", "description": verdict["rationale"], "shares": shares,
                      "sources": []}, budget


def _evaluate(scheduled, market_mode, previous, config=None):
    state, _ = store.read()
    symbols = sorted(set(state.get("watchlist", [])) |
                     {symbol for symbol, holding in state.get("holdings", {}).items() if holding["shares"] > 0})
    cash = state.get("cash")
    trades = portfolio_trades(tuple(symbols)) if market_mode == "connected" else {}
    observed_at = datetime.now(timezone.utc)
    with ThreadPoolExecutor(max_workers=6) as executor:
        inputs = list(executor.map(lambda symbol: _collect(symbol, state, market_mode, observed_at, trades), symbols))
    for item in inputs:
        item["bar_count"] = len(item["bars"])
    _add_context(inputs, market_mode, scheduled.date(), cash)
    budget = Decimal(str(cash)) if cash is not None else None
    rows = []
    industries = {}
    pending = {}
    if config:
        for symbol in symbols:
            _, industry, _ = intelligence._section("Industry mapping", lambda: intelligence.mappings(symbol),
                                                    [], ({}, None, []))
            industries[symbol] = industry
    for item in inputs:
        material = _material_inputs(item, cash, budget, market_mode)
        if config:
            profile = intelligence.profile(item["symbol"], "1Day", config["strategy"], observed_at)
            hybrid, result, budget = _hybrid_decision(item, profile, config, budget, state, trades, industries, pending,
                                                       observed_at.astimezone(intelligence.EASTERN).date())
            material.update(hybrid)
            item["gaps"].extend(profile["gaps"])
            item["event_risks"] = profile["event_risks"]
        else:
            result, budget = _decision(material, budget)
        item["assessment"] = _assessment(item, material, result, previous.get(item["symbol"]))
        rows.append((item, result))
    summary = {
        "reviewed_tickers": len(rows),
        "held_tickers": sum(item["held_shares"] > 0 for item, _ in rows),
        "held_shares": sum(item["held_shares"] for item, _ in rows),
        "cash_usd": cash,
        "buy_tickers": sum(result["decision"] == "buy" for _, result in rows),
        "sell_tickers": sum(result["decision"] == "sell" for _, result in rows),
        "suggested_shares": {item["symbol"]: {"decision": result["decision"], "shares": result["shares"]}
                             for item, result in rows if result["shares"] is not None},
    }
    return "completed" if rows else "empty", summary, rows


def run_review(scheduled, market_mode, trigger="scheduled", strategy=None):
    user_id = store.owner_id()
    slot = scheduled.astimezone(timezone.utc).replace(tzinfo=None)
    if trigger == "manual" and slot.second == 0:
        slot += timedelta(seconds=1)
    with closing(store.connection()) as conn:
        conn.timeout = 15
        cursor = conn.cursor()
        lock = cursor.execute(
            "SET NOCOUNT ON; DECLARE @result int; "
            "EXEC @result = sp_getapplock @Resource=?, @LockMode='Exclusive', "
            "@LockOwner='Session', @LockTimeout=0; SELECT @result;",
            f"FinancialAdvisor.NewsReview:{user_id}",
        ).fetchval()
        if lock < 0:
            if lock == -1:
                return False
            raise store.StoreError("Could not acquire the news review lock.")
        if cursor.execute("SELECT 1 FROM dbo.UserNewsReviewRun WHERE UserId = ? AND ScheduledAtUtc = ?", user_id, slot).fetchone():
            return False
        previous = {
            symbol: (prior_slot, action, shares, json.loads(evidence))
            for symbol, prior_slot, action, shares, evidence in cursor.execute(
                "SELECT Symbol, ScheduledAtUtc, Decision, SuggestedShares, Evidence FROM ("
                "SELECT d.Symbol, d.ScheduledAtUtc, d.Decision, d.SuggestedShares, d.Evidence, "
                "ROW_NUMBER() OVER (PARTITION BY d.Symbol ORDER BY r.CompletedAtUtc DESC, d.ScheduledAtUtc DESC) AS seq "
                "FROM dbo.UserNewsReviewDecision d JOIN dbo.UserNewsReviewRun r "
                "ON r.UserId = d.UserId AND r.ScheduledAtUtc = d.ScheduledAtUtc "
                "WHERE d.UserId = ? AND d.Decision IS NOT NULL"
                ") AS prior WHERE seq = 1", user_id,
            )
        }
        conn.commit()
        config = decision_engine.configuration(strategy) if strategy and market_mode == "connected" and intelligence.enabled() else None
        status, summary, rows = _evaluate(scheduled, market_mode, previous, config)
        cursor.execute(
            "INSERT dbo.UserNewsReviewRun (UserId, ScheduledAtUtc, Model, Status, Description, PortfolioSummary, ModelResponse, TriggerType) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", user_id, slot, decision_engine.VERSION if config else POLICY,
            status, None, json.dumps(summary), None, trigger,
        )
        for item, result in rows:
            cursor.execute(
                "INSERT dbo.UserNewsReviewDecision (UserId, ScheduledAtUtc, Symbol, OnWatchlist, HeldShares, Price, PriceDate, "
                "Status, Decision, SuggestedShares, Description, Evidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                user_id, slot, item["symbol"], item["on_watchlist"], item["held_shares"], item["price"], item["price_date"],
                result["status"], result["decision"], result["shares"], result["description"],
                json.dumps({**{key: value for key, value in item.items()
                               if key not in {"symbol", "on_watchlist", "held_shares", "price", "price_date", "bars"}},
                            "cited_sources": result["sources"]}, allow_nan=False),
            )
        conn.commit()
    return True


def review_history(symbol, start, end, page):
    user_id = store.owner_id()
    conditions, params = ["r.UserId = ?", "r.Model NOT IN ('rules-v1', 'hybrid-v1')"], [user_id]
    if symbol:
        conditions.append("EXISTS (SELECT 1 FROM dbo.UserNewsReviewDecision d WHERE d.UserId = r.UserId "
                          "AND d.ScheduledAtUtc = r.ScheduledAtUtc AND d.Symbol = ?)")
        params.append(symbol)
    for bound, comparison in ((start, ">="), (end, "<")):
        if bound:
            conditions.append(
                "CAST(r.ScheduledAtUtc AT TIME ZONE 'UTC' AT TIME ZONE 'Eastern Standard Time' AS datetime2) "
                f"{comparison} CAST(? AS datetime2)"
            )
            params.append(bound)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    try:
        with closing(store.connection()) as conn:
            conn.timeout = 15
            cursor = conn.cursor()
            runs = cursor.execute(
                "SELECT r.ScheduledAtUtc, r.CompletedAtUtc, r.Model, r.Status, r.Description, r.PortfolioSummary, r.TriggerType "
                "FROM dbo.UserNewsReviewRun r" + where +
                " ORDER BY r.ScheduledAtUtc DESC OFFSET ? ROWS FETCH NEXT 26 ROWS ONLY",
                *params, (page - 1) * 25,
            ).fetchall()
            decisions_by_run = {row[0]: [] for row in runs[:25]}
            if decisions_by_run:
                placeholders = ", ".join("?" for _ in decisions_by_run)
                query = (
                    "SELECT d.ScheduledAtUtc,d.Symbol,d.HeldShares,d.Price,d.PriceDate,d.Status,d.Decision,"
                    "d.SuggestedShares,d.Description,d.Evidence,prior.Decision FROM dbo.UserNewsReviewDecision d "
                    + PRIOR_OPENAI_DECISION
                    + f"WHERE d.UserId = ? AND d.ScheduledAtUtc IN ({placeholders})"
                )
                args = (user_id, *decisions_by_run)
                if symbol:
                    query += " AND d.Symbol = ?"
                    args += (symbol,)
                for slot, ticker, held, price, price_date, state, decision, shares, reason, evidence, prior in cursor.execute(
                    query + " ORDER BY d.Symbol", *args
                ):
                    decisions_by_run[slot].append({
                        "symbol": ticker, "held_shares": held, "price": price, "price_date": price_date,
                        "status": state, "decision": decision, "suggested_shares": shares,
                        "previous_decision": prior,
                        "decision_changed": state == "completed" and prior is not None and decision is not None and decision != prior,
                        "description": reason, "evidence": json.loads(evidence),
                    })
            records = []
            for slot, completed, model, status, description, summary, trigger in runs[:25]:
                records.append({
                    "time": slot.replace(tzinfo=timezone.utc), "completed": completed.replace(tzinfo=timezone.utc),
                    "model": model, "status": status, "description": description, "trigger": trigger,
                    "summary": json.loads(summary), "decisions": decisions_by_run[slot],
                })
            return {"runs": records, "has_next": len(runs) > 25}
    except Exception as exc:
        raise store.StoreError("News review history is unavailable. Check the database migration and access.") from exc


def _market_review_slot(now, session, interval):
    if session is None:
        return None
    opens, closes = session
    if now < opens or now >= closes + timedelta(minutes=1):
        return None
    if now >= closes:
        return closes
    step = timedelta(minutes=interval)
    return opens + ((now - opens) // step) * step


async def monitor_reviews(market_mode, interval):
    from .model_comparison import run as run_comparison

    last_slot = None
    calendar = AlpacaHistory()
    while True:
        try:
            now = datetime.now(timezone.utc)
            eastern = now.astimezone(EASTERN)
            if eastern.weekday() >= 5 or not 9 <= eastern.hour <= 16:
                await asyncio.sleep(60)
                continue
            day = eastern.date()
            sessions = await asyncio.to_thread(calendar.sessions, day, day)
            slot = _market_review_slot(datetime.now(timezone.utc), sessions.get(day), interval)
            if slot is None or slot == last_slot:
                await asyncio.sleep(10)
                continue
            for user_id in await asyncio.to_thread(store.active_users):
                with store.for_user(user_id):
                    try:
                        await asyncio.to_thread(run_review, slot, market_mode,
                                                strategy=os.getenv("NEWS_REVIEW_STRATEGY") or None)
                        if os.getenv("NEWS_REVIEW_OPENAI_SCHEDULED", "").lower() == "true":
                            await asyncio.to_thread(run_comparison, slot + timedelta(seconds=1),
                                                    market_mode, ("openai",), trigger="scheduled")
                    except Exception as exc:
                        logger.warning("A workspace review could not be saved (%s).", type(exc).__name__)
            last_slot = slot
        except Exception as exc:
            logger.warning("Scheduled news review deferred (%s). Check the exchange calendar and SQL access.", type(exc).__name__)
        await asyncio.sleep(10)
