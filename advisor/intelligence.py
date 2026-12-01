"""Build a dated, source-labeled company profile for the workspace."""

import asyncio
import hashlib
import json
import logging
import os
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pyodbc

from . import macro, store, technicals
from .earnings import earnings_profile
from .fundamentals import company_facts, sec_payload, valuation_metrics
from .history import ADJUSTMENT, EASTERN, cached_history, load_history
from .market_sources import _filing_url, alpaca_feed, safe_url
from .supplementary import news_events, options_profile, ownership_disclosures, short_activity

logger = logging.getLogger(__name__)
HORIZONS = {"short": 90, "medium": 180, "long": 365}
MODULES = {"fundamentals", "earnings", "macro", "news", "ownership", "options"}


def enabled():
    return os.getenv("INTELLIGENCE_ENABLED", "").lower() == "true"


def enabled_modules():
    value = os.getenv("INTELLIGENCE_MODULES")
    return MODULES if value is None else {item.strip() for item in value.split(",")} & MODULES


def _persist_sections(symbol, sections):
    with closing(store.connection()) as conn:
        for section, content in sections.items():
            if not content:
                continue
            payload = json.dumps(content, sort_keys=True, allow_nan=False)
            digest = hashlib.sha256(payload.encode()).hexdigest()
            conn.execute(
                "INSERT dbo.InstrumentEvidenceSnapshot (Symbol,Section,EvidenceHash,Evidence) "
                "SELECT ?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM dbo.InstrumentEvidenceSnapshot WITH (UPDLOCK,HOLDLOCK) "
                "WHERE Symbol=? AND Section=? AND EvidenceHash=?)",
                symbol, section, digest, payload, symbol, section, digest,
            )
        conn.commit()


def excerpts(symbol, question):
    if not enabled() or os.getenv("RESEARCH_RETRIEVAL_ENABLED", "").lower() != "true":
        return []
    words = {word.casefold() for word in question.split() if len(word) >= 4}
    with closing(store.connection()) as conn:
        rows = conn.execute(
            "SELECT TOP (60) Id, Title, SourceUrl, PublishedAtUtc, Excerpt FROM dbo.AuthorizedResearchExcerpt "
            "WHERE Symbol=? AND AvailableAtUtc <= SYSUTCDATETIME() AND PublishedAtUtc <= SYSUTCDATETIME() "
            "ORDER BY PublishedAtUtc DESC, Id DESC", symbol,
        ).fetchall()
    ranked = []
    for identifier, title, url, published, excerpt in rows:
        match = sum(word in (title + " " + excerpt).casefold() for word in words)
        link = safe_url(url)
        if match and link:
            ranked.append((match, published, identifier, {
                "id": f"R{identifier}", "type": "research", "title": title, "url": link,
                "date": published.isoformat() + "Z", "detail": excerpt,
            }))
    return [item[-1] for item in sorted(ranked, reverse=True)[:4]]


def mappings(symbol):
    with closing(store.connection()) as conn:
        cursor = conn.cursor()
        relationships = defaultdict(list)
        for kind, related in cursor.execute("SELECT Kind, RelatedSymbol FROM dbo.TickerRelationship "
                                            "WHERE Symbol=? ORDER BY Kind, RelatedSymbol", symbol):
            relationships[kind].append(related)
        industry = cursor.execute("SELECT Industry FROM dbo.TickerIndustry WHERE Symbol=?", symbol).fetchval()
        criteria = [{"criterion": criterion, "url": safe_url(url), "note": note,
                     "observed_utc": observed.isoformat() + "Z" if observed else None}
                    for criterion, url, note, observed in cursor.execute(
                        "SELECT Criterion, EvidenceUrl, Note, ObservedAtUtc FROM dbo.IndustryCriterion "
                        "WHERE Industry=? ORDER BY Criterion", industry,
                    )] if industry else []
    return dict(relationships), industry, criteria


def _section(label, produce, gaps, fallback=None):
    try:
        return produce()
    except (ValueError, store.StoreError, pyodbc.Error) as exc:
        logger.info("%s unavailable (%s)", label, type(exc).__name__)
        message = str(exc) if isinstance(exc, ValueError) else "Azure SQL or its intelligence schema is unavailable"
        gaps.append(f"{label}: {message}")
        return fallback


def _history(symbol, timeframe, observed, gaps):
    live = _section("Price history", lambda: load_history(symbol, timeframe, now=observed), gaps)
    if live is not None:
        return live
    bars, source = _section("Stored price history", lambda: cached_history(symbol, timeframe), gaps, ([], {}))
    if bars:
        gaps.append("Showing stored history after a refresh failure")
    return bars, {**source, "refresh_failed": True}


def _security(symbol, day, price, analyst, include_ownership):
    cik, facts, submissions = sec_payload(symbol)
    history = company_facts(facts, cik, day)
    valuation = valuation_metrics(history, price)
    vendor = analyst.get("alpha_valuation", {})
    for metric, source in (("forward_pe", "ForwardPE"), ("peg", "PEGRatio")):
        valuation[metric] = vendor.get(source) if (vendor.get(source) or 0) > 0 else None
    disclosures = ownership_disclosures(cik, submissions) if include_ownership else {}
    guidance_sources = []
    recent = submissions.get("filings", {}).get("recent", {})
    for form, filed, accession in zip(*(recent.get(field, []) for field in ("form", "filingDate", "accessionNumber"))):
        if form in {"8-K", "6-K"}:
            guidance_sources.append({"title": f"SEC Form {form}", "date": filed, "url": _filing_url(cik, accession)})
        if len(guidance_sources) == 5:
            break
    history["valuation"] = valuation
    history["valuation_sources"] = {"forward_pe": "Alpha Vantage", "peg": "Alpha Vantage"}
    history["unavailable_valuation"] = [key for key, value in valuation.items() if value is None]
    history["company"] = submissions.get("name")
    history["sic"] = submissions.get("sic")
    history["guidance_sources"] = guidance_sources
    return history, disclosures


def _comparisons(symbol, relationships, bars, day, gaps):
    peers = set(relationships.get("peer", []))
    symbols = sorted(set().union(*relationships.values()) - {symbol}) if relationships else []

    def compare(other):
        issues = []
        history, quality = _section(f"{other} historical data", lambda: load_history(other, "1Day"), issues, ([], {}))
        result = {"relative": technicals.comparative(bars, history), "source": quality}
        if other in peers and history:
            def peer_values():
                cik, facts, _ = sec_payload(other)
                return valuation_metrics(company_facts(facts, cik, day), history[-1].close)
            result["valuation"] = _section(f"{other} peer valuation", peer_values, issues)
        return other, result, issues

    output = {}
    with ThreadPoolExecutor(max_workers=4) as executor:
        for other, result, issues in executor.map(compare, symbols):
            output[other] = result
            gaps.extend(issues)
    return output


def profile(symbol, timeframe, strategy, observed_at=None):
    observed_at = observed_at or datetime.now(EASTERN)
    today = observed_at.astimezone(EASTERN).date()
    gaps = []
    modules = enabled_modules()
    gaps.extend(f"{module.title()} module disabled" for module in sorted(MODULES - modules))
    bars, source = _history(symbol, timeframe, observed_at, gaps)
    daily, daily_source = (bars, source) if timeframe == "1Day" else _history(symbol, "1Day", observed_at, gaps)
    values = technicals.indicators(bars, timeframe)
    if bars:
        _section("Indicator persistence", lambda: technicals.persist(symbol, timeframe, bars, source, values), gaps)
    else:
        gaps.append("No validated bars for this interval")
    if source.get("missing_sessions"):
        gaps.append(f"{len(source['missing_sessions'])} requested sessions have no bars")
    if source.get("invalid_rows") or source.get("retained_bars_missing_on_refresh"):
        gaps.append("The provider returned invalid records or omitted previously collected bars")
    if daily_source.get("corporate_actions_gap"):
        gaps.append(daily_source["corporate_actions_gap"])
    relationships, industry, criteria = _section("Relationship mapping", lambda: mappings(symbol), gaps, ({}, None, []))
    if not relationships:
        gaps.append("No market, sector or peer mapping configured for this ticker")
    price = daily[-1].close if daily else None
    earnings = (_section("Earnings", lambda: earnings_profile(symbol, today, HORIZONS[strategy], daily), gaps, {})
                if "earnings" in modules else {})
    gaps.extend(earnings.get("gaps", []))
    fundamentals, ownership = (_section("SEC EDGAR", lambda: _security(symbol, today, price, earnings.get("analyst", {}),
                                                                         "ownership" in modules), gaps, ({}, {}))
                               if modules & {"fundamentals", "ownership"} else ({}, {}))
    if "fundamentals" not in modules:
        fundamentals = {}
    if "fundamentals" in modules and len(fundamentals.get("quarters", [])) < 8:
        gaps.append("Fewer than eight SEC quarterly periods with usable data")
    gaps.extend(ownership.get("gaps", []))
    if "ownership" in modules:
        ownership["short_sale_volume"] = _section("FINRA short-sale volume",
                                                 lambda: short_activity(symbol, daily[-1].session if daily else None), gaps)
        ownership["institutional_disclosure_basis"] = "Holdings disclosures cover earlier reporting periods"
        gaps.append("Outstanding short interest and days to cover need an authorized settlement-date dataset")
        if not earnings.get("analyst", {}).get("institutional_holdings"):
            gaps.append("Issuer-level institutional 13F aggregation needs a configured ownership provider")
    options = _section("Options", lambda: options_profile(symbol, price, today, int(time.time()) // 300),
                       gaps, {}) if price and "options" in modules else {}
    gaps.extend(options.get("gaps", []))
    economy = (_section("Macro", lambda: macro.refresh(today, today - timedelta(days=730), True), gaps, {})
               if "macro" in modules else {})
    gaps.extend(economy.get("gaps", []))
    news = (_section("Structured news", lambda: news_events(symbol, fundamentals.get("company")), gaps, [])
            if "news" in modules else [])
    missing = [row["criterion"] for row in criteria if not row["url"] or not row["observed_utc"]]
    if missing:
        gaps.append("Industry evidence unavailable for " + ", ".join(missing))
    recent = bars[-500:]
    sections = {"fundamentals": fundamentals, "earnings": earnings, "ownership": ownership, "options": options,
                "data_quality": {"gaps": gaps, "price": source}}
    _section("Evidence snapshot persistence", lambda: _persist_sections(symbol, sections), gaps)
    return {
        "symbol": symbol, "timeframe": timeframe, "strategy": strategy, "observed_at": observed_at.isoformat(),
        "bars": [{"at": bar.at.isoformat(), "date": bar.session.isoformat(), "open": bar.open, "high": bar.high,
                  "low": bar.low, "close": bar.close, "volume": bar.volume} for bar in recent],
        "price_data": source, "daily_price_data": daily_source, "indicators": values,
        "daily_indicators": values if timeframe == "1Day" else technicals.indicators(daily, "1Day"),
        "indicator_version": technicals.VERSION, "fundamentals": fundamentals, "earnings": earnings, "macro": economy,
        "event_risks": [*earnings.get("upcoming", []), *economy.get("releases", [])],
        "ownership": ownership, "options": options, "news": news, "industry": industry, "industry_criteria": criteria,
        "relationships": relationships, "comparisons": _comparisons(symbol, relationships, daily, today, gaps),
        "gaps": gaps,
    }


def refresh_tracked_history():
    with closing(store.connection()) as conn:
        tokens = conn.execute(
            "SELECT symbol FROM dbo.UserWatchlistTicker UNION SELECT symbol FROM dbo.UserPortfolioHolding WHERE shares > 0 "
            "UNION SELECT RelatedSymbol FROM dbo.TickerRelationship"
        ).fetchall()
    intervals = tuple(dict.fromkeys(interval.strip() for interval in os.getenv("HISTORY_INGEST_INTERVALS", "1Day").split(",")))
    if any(interval not in {"1Day", "1Hour", "15Min", "1Min"} for interval in intervals):
        raise ValueError("Invalid HISTORY_INGEST_INTERVALS.")
    for (symbol,) in tokens:
        for timeframe in intervals:
            gaps = []
            _section(f"{symbol} {timeframe}", lambda: load_history(symbol, timeframe), gaps)


def review_fresh_daily_bars():
    from .decision_engine import VERSION
    from .news_review import run_review

    strategy = os.getenv("NEWS_REVIEW_STRATEGY")
    if strategy not in HORIZONS:
        return
    with closing(store.connection()) as conn:
        due = conn.execute(
            "WITH tracked AS (SELECT UserId,symbol FROM dbo.UserWatchlistTicker "
            "UNION SELECT UserId,symbol FROM dbo.UserPortfolioHolding WHERE shares>0), "
            "sessions AS (SELECT t.UserId,MAX(s.CheckedThroughUtc) AS Newest FROM tracked t "
            "JOIN dbo.MarketHistorySync s ON s.Symbol=t.symbol "
            "WHERE s.Provider='alpaca' AND s.Timeframe='1Day' AND s.Feed=? AND s.Adjustment=? "
            "AND JSON_VALUE(s.Quality, '$.latest_bar_session')=JSON_VALUE(s.Quality, '$.latest_completed_session') "
            "GROUP BY t.UserId) SELECT s.UserId FROM sessions s JOIN dbo.AdvisorUser u ON u.UserId=s.UserId "
            "WHERE u.IsEnabled=1 AND u.VerifiedAt IS NOT NULL AND u.MustChangePassword=0 "
            "AND NOT EXISTS (SELECT 1 FROM dbo.UserNewsReviewRun r WHERE r.UserId=s.UserId "
            "AND r.Model=? AND r.CompletedAtUtc>=s.Newest AND r.Status='completed')",
            alpaca_feed(), ADJUSTMENT, VERSION,
        ).fetchall()
    for (user_id,) in due:
        with store.for_user(user_id):
            try:
                run_review(datetime.now(timezone.utc).replace(microsecond=0), "connected", strategy=strategy)
            except (ValueError, store.StoreError, pyodbc.Error) as exc:
                logger.warning("A new-session assessment was deferred (%s).", type(exc).__name__)


async def monitor_history():
    interval = max(60, int(os.getenv("HISTORY_INGEST_INTERVAL_SECONDS", "3600")))
    while True:
        try:
            await asyncio.to_thread(refresh_tracked_history)
            if os.getenv("NEWS_REVIEW_ON_NEW_DAILY_BAR", "").lower() == "true":
                await asyncio.to_thread(review_fresh_daily_bars)
        except (ValueError, store.StoreError, pyodbc.Error) as exc:
            logger.warning("History refresh deferred (%s).", type(exc).__name__)
        await asyncio.sleep(interval)
