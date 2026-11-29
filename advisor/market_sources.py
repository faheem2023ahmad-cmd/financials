import os
import re
import time
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from threading import Lock
from urllib.parse import urlsplit

import httpx


def market_provider():
    provider = os.getenv("MARKET_PROVIDER", "alpaca").strip().lower()
    if provider not in {"alpaca", "fmp"}:
        raise ValueError("Set MARKET_PROVIDER to alpaca or fmp.")
    return provider


def alpaca_feed():
    return os.getenv("ALPACA_DATA_FEED", "iex").strip().lower() or "iex"


def _alpaca_headers():
    key = os.getenv("ALPACA_API_KEY")
    secret = os.getenv("ALPACA_API_SECRET")
    if not key or not secret:
        raise ValueError("Set ALPACA_API_KEY and ALPACA_API_SECRET to connect to Alpaca.")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}


@lru_cache(maxsize=256)
def _alpaca_bars(symbol, feed, cache_bucket):
    headers = _alpaca_headers()
    today = datetime.fromtimestamp(cache_bucket * 300, timezone.utc).date()
    params = {
        "timeframe": "1Day",
        "start": (today - timedelta(days=365)).isoformat(),
        "end": f"{today}T00:00:00Z",
        "adjustment": "split",
        "feed": feed,
        "limit": 1000,
    }
    rows, tokens = [], set()
    try:
        with httpx.Client(timeout=8, headers=headers) as client:
            while True:
                response = client.get(f"https://data.alpaca.markets/v2/stocks/{symbol}/bars", params=params)
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict) or not isinstance(data.get("bars"), list):
                    raise ValueError()
                rows.extend(
                    {"date": str(bar.get("t", ""))[:10], "close": bar.get("c"), "volume": bar.get("v")}
                    for bar in data["bars"] if isinstance(bar, dict)
                )
                token = data.get("next_page_token")
                if token is None:
                    return rows
                if not isinstance(token, str) or not token or token in tokens:
                    raise ValueError()
                tokens.add(token)
                params["page_token"] = token
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in {401, 403}:
            raise ValueError("Alpaca denied access. Check your credentials and data feed.") from None
        if status == 429:
            raise ValueError("Alpaca rate limit reached. Try again shortly.") from None
        raise ValueError("Alpaca daily prices are unavailable. Try again shortly.") from None
    except (httpx.HTTPError, ValueError):
        raise ValueError("Alpaca daily prices are unavailable. Try again shortly.") from None


def alpaca_bars(symbol):
    return _alpaca_bars(symbol, alpaca_feed(), int(time.time()) // 300)


def _latest_trades(symbols, feed, headers):
    try:
        response = httpx.get(
            "https://data.alpaca.markets/v2/stocks/trades/latest",
            headers=headers, params={"symbols": ",".join(symbols), "feed": feed}, timeout=8,
        )
        response.raise_for_status()
        trades = response.json().get("trades")
        return trades if isinstance(trades, dict) else {}
    except (httpx.HTTPError, ValueError, AttributeError):
        return {}


def portfolio_trades(symbols):
    if not symbols:
        return {}
    try:
        headers = _alpaca_headers()
    except ValueError:
        return {}
    feeds = tuple(dict.fromkeys((alpaca_feed(), "iex", "delayed_sip", "overnight")))
    latest = {}
    now = datetime.now(timezone.utc)
    with ThreadPoolExecutor(max_workers=len(feeds)) as pool:
        batches = pool.map(lambda feed: _latest_trades(symbols, feed, headers), feeds)
        for feed, trades in zip(feeds, batches):
            for symbol in symbols:
                try:
                    trade = trades[symbol]
                    price = trade["p"]
                    timestamp = datetime.fromisoformat(trade["t"])
                    age = now - timestamp
                except (KeyError, TypeError, ValueError):
                    continue
                if type(price) not in {int, float} or price <= 0 or not math.isfinite(price):
                    continue
                if age < -timedelta(minutes=1):
                    continue
                if symbol not in latest or timestamp > latest[symbol]["time"]:
                    latest[symbol] = {"price": price, "time": timestamp, "feed": feed, "stale": age > timedelta(days=4)}
    return latest


def safe_url(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        return value if parsed.scheme == "https" and parsed.hostname else None
    except ValueError:
        return None


@lru_cache(maxsize=64)
def _alpaca_news(symbols, cache_bucket):
    headers = _alpaca_headers()
    start = datetime.fromtimestamp(cache_bucket * 60, timezone.utc) - timedelta(days=7)
    params = {"start": start.isoformat(), "sort": "desc", "limit": 50, "include_content": "false"}
    if symbols:
        params["symbols"] = ",".join(symbols)
    try:
        response = httpx.get("https://data.alpaca.markets/v1beta1/news", headers=headers, params=params, timeout=8)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("news"), list):
            raise ValueError()
    except (httpx.HTTPError, ValueError):
        raise ValueError("News feed unavailable. Try again shortly.") from None

    holdings = {symbol.replace("-", "."): symbol for symbol in symbols}
    articles = {}
    for item in payload["news"]:
        if not isinstance(item, dict):
            continue
        headline = str(item.get("headline") or "").strip()
        url = safe_url(item.get("url"))
        try:
            published = datetime.fromisoformat(item["created_at"]).astimezone(timezone.utc)
        except (KeyError, TypeError, ValueError):
            continue
        tags = item.get("symbols")
        tagged_symbols = {tag.upper().replace("-", ".") for tag in tags if isinstance(tag, str)} if isinstance(tags, list) else set()
        matched = sorted(holdings[symbol] for symbol in holdings.keys() & tagged_symbols)
        if not headline or not url or (symbols and not matched):
            continue
        articles.setdefault(url, {
            "title": headline, "url": url, "source": item.get("source") or urlsplit(url).hostname,
            "published": published.isoformat(), "symbols": matched,
        })
    return sorted(articles.values(), key=lambda item: item["published"], reverse=True)[:12]


def alpaca_news(symbols=()):
    return _alpaca_news(tuple(sorted(symbols)), int(time.time()) // 60)


_sec_lock = Lock()
_sec_last_request = 0.0
_filing_forms = {"10-K", "10-Q", "8-K", "20-F", "40-F", "6-K"}
_financial_tags = {
    "Revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"),
    "Net income": ("NetIncomeLoss", "ProfitLoss"),
    "Operating income": ("OperatingIncomeLoss",),
}


@lru_cache(maxsize=256)
def _sec_json(url, user_agent, cache_bucket):
    global _sec_last_request
    try:
        with _sec_lock:
            time.sleep(max(0, 0.2 - (time.monotonic() - _sec_last_request)))
            _sec_last_request = time.monotonic()
        response = httpx.get(url, headers={"User-Agent": user_agent, "Accept": "application/json"}, timeout=8)
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict):
            return data
    except (httpx.HTTPError, ValueError):
        pass
    raise ValueError("SEC EDGAR data unavailable.")


def _filing_url(cik, accession):
    if isinstance(accession, str) and re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
        return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.html"
    return f"https://www.sec.gov/edgar/browse/?CIK={cik}"


def _filings(data, cik):
    recent = data.get("filings", {}).get("recent", {})
    rows = []
    for form, filed, accession in zip(*(recent.get(field, []) for field in ("form", "filingDate", "accessionNumber"))):
        if form.removesuffix("/A") not in _filing_forms:
            continue
        rows.append({
            "type": "filing", "date": filed, "title": f"SEC Form {form}",
            "detail": "Company filing on SEC EDGAR.", "url": _filing_url(cik, accession),
        })
        if len(rows) == 5:
            break
    return rows


def _financials(data, cik):
    facts = data.get("facts", {}).get("us-gaap", {})
    periods = {}
    for label, tags in _financial_tags.items():
        for tag in tags:
            for item in facts.get(tag, {}).get("units", {}).get("USD", []):
                try:
                    form = item["form"].removesuffix("/A")
                    start, end = date.fromisoformat(item["start"]), date.fromisoformat(item["end"])
                    filed = date.fromisoformat(item["filed"])
                    duration = (end - start).days
                    value, accession = item["val"], item["accn"]
                except (KeyError, ValueError, TypeError, AttributeError):
                    continue
                annual = form == "10-K" and 330 <= duration <= 380
                quarterly = form in {"10-K", "10-Q"} and 70 <= duration <= 110
                if not (annual or quarterly) or type(value) not in {int, float}:
                    continue
                period = periods.setdefault((start, end, annual), {})
                # Use one accession per period so different filings' figures are never combined.
                report = period.setdefault((filed, accession), {})
                report.setdefault(label, value)
    rows = []
    for (start, end, annual), reports in sorted(periods.items(), key=lambda entry: (entry[0][1], entry[0][2]), reverse=True)[:4]:
        filed, accession = max(reports)
        rows.append({
            "type": "financials", "date": end.isoformat(),
            "title": "SEC reported annual results" if annual else "SEC reported quarterly results",
            "detail": {"Period start": start.isoformat(), "Filed": filed.isoformat(), "Currency": "USD", **reports[filed, accession]},
            "url": _filing_url(cik, accession),
        })
    return rows


def _sec_company(symbol):
    user_agent = os.getenv("SEC_USER_AGENT", "").strip()
    if not user_agent:
        raise ValueError("Set SEC_USER_AGENT to enable SEC filings and financials")
    try:
        tickers = _sec_json("https://www.sec.gov/files/company_tickers.json", user_agent, int(time.time()) // 86400)
        cik = next(int(item["cik_str"]) for item in tickers.values() if item["ticker"].replace("-", ".") == symbol.replace("-", "."))
    except StopIteration:
        raise ValueError("No SEC EDGAR company mapping found for this ticker") from None
    except (KeyError, TypeError, ValueError):
        raise ValueError("SEC EDGAR ticker lookup unavailable") from None
    return cik, user_agent


def edgar_company_review(symbol):
    try:
        cik, user_agent = _sec_company(symbol)
    except ValueError as exc:
        return None, [], [str(exc)]
    bucket = int(time.time()) // 3600
    rows, gaps, industry = [], [], None
    try:
        submissions = _sec_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", user_agent, bucket)
        industry = {"sic": submissions.get("sic"), "description": submissions.get("sicDescription")}
        filings = _filings(submissions, cik)
        rows.extend(filings)
        if not filings:
            gaps.append("No SEC EDGAR filings returned")
    except (AttributeError, TypeError, ValueError):
        gaps.append("SEC EDGAR filings unavailable")
    try:
        facts = _sec_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json", user_agent, bucket)
        financials = _financials(facts, cik)
        rows.extend(financials)
        if not financials:
            gaps.append("No SEC EDGAR reported financials returned")
    except (AttributeError, TypeError, ValueError):
        gaps.append("SEC EDGAR reported financials unavailable")
    return industry, rows, gaps


def edgar_evidence(symbol):
    _, rows, gaps = edgar_company_review(symbol)
    return rows, gaps
