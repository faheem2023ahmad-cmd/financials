"""Disclosures, supplementary options evidence and structured news events."""

import csv
import hashlib
import json
import os
import re
import time
import unicodedata
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from statistics import median
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx

from . import store
from .earnings import number
from .history import get_response, paginated
from .market_sources import _alpaca_headers, _filing_url, alpaca_news


@lru_cache(maxsize=256)
def _form4(cik, accession, document, user_agent):
    filename = document.rsplit("/", 1)[-1]
    if not re.fullmatch(r"[\w.-]+\.xml", filename) or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
        return []
    with httpx.Client(timeout=8, headers={"User-Agent": user_agent}) as client:
        response = get_response(client, f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{filename}", {})
    root = ElementTree.fromstring(response.content)
    rows = []
    for table in ("nonDerivativeTransaction", "derivativeTransaction"):
        for transaction in root.findall(f".//{table}"):
            rows.append({
                "security": transaction.findtext("securityTitle/value"),
                "transaction_date": transaction.findtext("transactionDate/value"),
                "code": transaction.findtext("transactionCoding/transactionCode"),
                "shares": number(transaction.findtext("transactionAmounts/transactionShares/value")),
                "price": number(transaction.findtext("transactionAmounts/transactionPricePerShare/value")),
                "acquired_or_disposed": transaction.findtext("transactionAmounts/transactionAcquiredDisposedCode/value"),
                "derivative": table == "derivativeTransaction",
            })
    return rows


def ownership_disclosures(cik, submissions):
    recent = submissions.get("filings", {}).get("recent", {})
    columns = ("form", "reportDate", "filingDate", "acceptanceDateTime", "accessionNumber", "primaryDocument")
    result, gaps = [], []
    for form, report, filed, accepted, accession, document in zip(*(recent.get(field, []) for field in columns)):
        if form.removesuffix("/A") not in {"4", "SC 13D", "SC 13G", "SCHEDULE 13D", "SCHEDULE 13G", "13F-HR"}:
            continue
        row = {"form": form, "report_date": report or None, "filing_date": filed or None,
               "publication_timestamp": accepted or None, "source": "SEC EDGAR",
               "url": _filing_url(cik, accession), "transactions": []}
        if form.removesuffix("/A") == "4" and len(result) < 4:
            try:
                row["transactions"] = _form4(cik, accession, document, os.environ["SEC_USER_AGENT"])
            except (ValueError, ElementTree.ParseError, KeyError):
                gaps.append(f"Form 4 transaction detail unavailable for {accession}")
        result.append(row)
        if len(result) == 12:
            break
    return {"filings": result, "gaps": gaps}


@lru_cache(maxsize=5)
def _finra(day):
    url = f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{day:%Y%m%d}.txt"
    with httpx.Client(timeout=8) as client:
        data = get_response(client, url, {}).text
    rows = {}
    for row in csv.DictReader(data.splitlines(), delimiter="|"):
        if row.get("Date") == day.strftime("%Y%m%d") and row.get("Symbol"):
            short, total = number(row.get("ShortVolume")), number(row.get("TotalVolume"))
            if short is not None and total and 0 <= short <= total:
                rows[row["Symbol"]] = {"settled_short_interest": None, "days_to_cover": None,
                                       "short_volume": short, "total_reported_volume": total,
                                       "short_volume_ratio": short / total, "trade_date": day.isoformat(), "url": url}
    return rows


def short_activity(symbol, day):
    if day is None or os.getenv("FINRA_SHORT_VOLUME_ENABLED", "").lower() != "true":
        return None
    return _finra(day).get(symbol)


def _options_activity(symbol, spot, today, chain, headers):
    limit = today + timedelta(days=45)
    sessions = [day for day, (_, end) in _calendar_for_options(today).items()
                if end + timedelta(minutes=30) < datetime.now(timezone.utc)]
    session = max(sessions, default=None)
    if session is None:
        return {}, ["No completed session for the options activity sample"]
    ranked = []
    for contract in chain:
        match = re.search(r"(\d{6})([CP])(\d{8})$", contract)
        if match:
            ranked.append((abs(int(match[3]) / 1000 - spot), match[1], contract, match[2]))
    sample = sorted(ranked)[:100]
    if not sample:
        return {}, ["No eligible option contracts for activity"]
    sides = {contract: side for _, _, contract, side in sample}
    gaps, series, interest = [], {}, []
    with httpx.Client(timeout=10, headers=headers) as client:
        try:
            pages = paginated(client, "https://paper-api.alpaca.markets/v2/options/contracts", {
                "underlying_symbols": symbol, "expiration_date_gte": today.isoformat(),
                "expiration_date_lte": limit.isoformat(), "limit": 10000,
            }, "option_contracts", list)
            interest = [row for page in pages for row in page if row.get("symbol") in sides
                        and number(row.get("open_interest")) is not None and row.get("open_interest_date")]
        except (ValueError, TypeError, AttributeError):
            gaps.append("Alpaca options open-interest endpoint unavailable")
        try:
            pages = paginated(client, "https://data.alpaca.markets/v1beta1/options/bars", {
                "symbols": ",".join(sides), "timeframe": "1Day", "start": (session - timedelta(days=24)).isoformat(),
                "end": datetime.combine(session, datetime.min.time(), tzinfo=timezone.utc).replace(hour=23).isoformat(),
                "limit": 10000,
            }, "bars", dict)
            for page in pages:
                for contract, rows in page.items():
                    series.setdefault(contract, {}).update({str(row["t"])[:10]: number(row.get("v")) for row in rows})
        except (ValueError, TypeError, KeyError, AttributeError):
            gaps.append("Alpaca historical option volume unavailable or outside the configured entitlement")
            series = {}
    latest_interest_day = max((row["open_interest_date"] for row in interest), default=None)
    interest = [row for row in interest if row["open_interest_date"] == latest_interest_day]
    interest_totals = {side: sum(number(row["open_interest"]) for row in interest if sides[row["symbol"]] == side)
                       for side in ("P", "C")}
    current_volume = {contract: rows[session.isoformat()] for contract, rows in series.items()
                      if rows.get(session.isoformat()) is not None}
    volumes = {side: sum(value for contract, value in current_volume.items() if sides.get(contract) == side)
               for side in ("P", "C")}
    unusual = []
    for contract, value in sorted(current_volume.items()):
        prior = [amount for day, amount in series[contract].items() if day < session.isoformat() and amount is not None]
        baseline = median(prior) if len(prior) >= 5 else None
        if baseline and value >= 100 and value >= 3 * baseline:
            unusual.append({"contract": contract, "volume": value, "prior_median": baseline, "multiple": value / baseline})
    if not current_volume:
        gaps.append("No option volumes returned for the completed session")
    if not interest:
        gaps.append("No dated option open interest returned for the selected contracts")
    return {"contracts_sampled": len(sample), "volume_session": session.isoformat(),
            "contracts_with_reported_volume": len(current_volume), "put_call_volume_ratio": (
                volumes["P"] / volumes["C"] if volumes["C"] and any(sides.get(key) == "P" for key in current_volume) else None),
            "open_interest_date": latest_interest_day, "contracts_with_open_interest": len(interest),
            "put_call_open_interest_ratio": (interest_totals["P"] / interest_totals["C"]
                                             if interest_totals["C"] and any(sides[row["symbol"]] == "P" for row in interest) else None),
            "unusual_reported_volume": sorted(unusual, key=lambda row: row["multiple"], reverse=True)[:10]}, gaps


def _calendar_for_options(today):
    from .history import AlpacaHistory
    return AlpacaHistory().sessions(today - timedelta(days=10), today)


@lru_cache(maxsize=64)
def options_profile(symbol, spot, today, bucket):
    feed = os.getenv("ALPACA_OPTIONS_FEED", "").strip().lower()
    if not feed:
        return {"gaps": ["Optional Alpaca options coverage is disabled"]}
    if feed not in {"indicative", "opra"}:
        raise ValueError("Set ALPACA_OPTIONS_FEED to indicative or opra.")
    params = {"feed": feed, "limit": 1000, "expiration_date_gte": today.isoformat(),
              "expiration_date_lte": (today + timedelta(days=45)).isoformat()}
    headers = _alpaca_headers()
    with httpx.Client(timeout=8, headers=headers) as client:
        pages = paginated(client, f"https://data.alpaca.markets/v1beta1/options/snapshots/{symbol}",
                          params, "snapshots", dict)
        snapshots = {contract: snapshot for page in pages for contract, snapshot in page.items()}
    by_expiry = defaultdict(dict)
    for contract, snapshot in snapshots.items():
        match = re.search(r"(\d{6})([CP])(\d{8})$", contract)
        if not match or not isinstance(snapshot, dict):
            continue
        raw_day, side, raw_strike = match.groups()
        try:
            expiration = date(2000 + int(raw_day[:2]), int(raw_day[2:4]), int(raw_day[4:6]))
        except ValueError:
            continue
        by_expiry[expiration][(side, int(raw_strike) / 1000)] = snapshot
    gaps, activity = [], {}
    if os.getenv("ALPACA_OPTIONS_ACTIVITY_ENABLED", "").lower() == "true":
        try:
            activity, gaps = _options_activity(symbol, spot, today, snapshots, headers)
        except ValueError:
            gaps.append("Options activity calendar unavailable")
    else:
        gaps.append("Optional sampled volume and open-interest analysis is disabled")
    report = []
    for expiration, chain in sorted(by_expiry.items()):
        paired = {strike for side, strike in chain if side == "C" and ("P", strike) in chain}
        if not paired:
            continue
        strike = min(paired, key=lambda value: (abs(value - spot), value))
        volatilities = [number(chain[(side, strike)].get("impliedVolatility")) for side in ("C", "P")]
        iv = [value for value in volatilities if value is not None and value > 0]
        quotes = [chain[(side, strike)].get("latestQuote") or {} for side in ("C", "P")]
        mids = []
        for quote in quotes:
            bid, ask = number(quote.get("bp")), number(quote.get("ap"))
            if bid is not None and ask is not None and 0 < bid <= ask and quote.get("t"):
                mids.append((bid + ask) / 2)
        skew = None
        puts = [(value, number(row.get("impliedVolatility"))) for (side, value), row in chain.items() if side == "P" and value < spot]
        calls = [(value, number(row.get("impliedVolatility"))) for (side, value), row in chain.items() if side == "C" and value > spot]
        put = min(puts, key=lambda row: abs(row[0] / spot - 0.95), default=(None, None))
        call = min(calls, key=lambda row: abs(row[0] / spot - 1.05), default=(None, None))
        if put[1] and call[1]:
            skew = {"put_strike": put[0], "call_strike": call[0], "put_minus_call_iv": put[1] - call[1]}
        report.append({"expiration": expiration.isoformat(), "days_to_expiration": (expiration - today).days,
                       "atm_strike": strike, "atm_implied_volatility": median(iv) if iv else None,
                       "atm_straddle_mid_pct": 100 * sum(mids) / spot if len(mids) == 2 else None,
                       "quote_timestamps": [quote.get("t") for quote in quotes], "skew": skew})
    if not report:
        gaps.append("No paired options quotes available within 45 days")
    return {"feed": feed, "data_type": "indicative quotes and delayed trades" if feed == "indicative" else "consolidated OPRA",
            "expirations": report, "activity": activity, "gaps": gaps, "interpretation": "Options activity may reflect hedging."}


EVENT_PATTERNS = {
    "earnings": r"\b(earnings|quarterly results|financial results)\b",
    "guidance": r"\b(guidance|outlook|forecast)\b",
    "capital_return": r"\b(buyback|repurchase|dividend)\b",
    "regulatory": r"\b(export restrictions?|regulator|antitrust|tariffs?)\b",
    "capacity": r"\b(capacity|fab|manufacturing|inventory)\b",
    "product_or_demand": r"\b(hbm|dram|nand|launch|demand)\b",
    "merger_or_acquisition": r"\b(acquires?|acquisition|merger)\b",
}


def _news_items(symbol, company, articles):
    events = {}
    for story in sorted(articles, key=lambda item: (item["published"], item["url"])):
        if symbol not in story["symbols"]:
            continue
        headline = unicodedata.normalize("NFKC", story["title"]).casefold()
        normalized = " ".join(re.findall(r"\w+", headline))
        parsed = urlsplit(story["url"])
        url_key = parsed.netloc.lower() + parsed.path.rstrip("/")
        if not normalized or any(event["url_key"] == url_key for event in events.values()):
            continue
        digest = hashlib.sha256(normalized.encode()).hexdigest()
        events.setdefault(digest, {**story, "company": company, "symbol": symbol, "ticker_verification": "provider tag",
                                  "url_key": url_key, "category": next((kind for kind, pattern in EVENT_PATTERNS.items()
                                                                        if re.search(pattern, headline)), "uncategorized"),
                                  "source_credibility": "publisher attribution supplied by Alpaca",
                                  "occurred": None, "impact": "unknown", "sentiment": "uncertain",
                                  "relevance": "provider ticker association", "materiality": None,
                                  "financial_impact": None, "expected_duration": None, "verification": "unverified",
                                  "duplicate_event_id": digest})
    return events


def news_events(symbol, company):
    observed = datetime.now(timezone.utc).replace(microsecond=0)
    events = _news_items(symbol, company, alpaca_news((symbol,)))
    if not events:
        return []
    with closing(store.connection()) as conn:
        cursor = conn.cursor()
        for digest, event in events.items():
            cursor.execute(
                "INSERT dbo.NewsEvent (Symbol, HeadlineHash, DiscoveredAtUtc, Evidence) "
                "SELECT ?, ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM dbo.NewsEvent WITH (UPDLOCK, HOLDLOCK) "
                "WHERE Symbol=? AND HeadlineHash=?)",
                symbol, digest, observed.replace(tzinfo=None), json.dumps(event, allow_nan=False), symbol, digest,
            )
            first = cursor.execute("SELECT DiscoveredAtUtc FROM dbo.NewsEvent WHERE Symbol=? AND HeadlineHash=?",
                                   symbol, digest).fetchval()
            event["discovered"] = first.replace(tzinfo=timezone.utc).isoformat()
        conn.commit()
    return sorted(events.values(), key=lambda event: event["published"], reverse=True)
