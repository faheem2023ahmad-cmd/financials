from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from statistics import mean, stdev

import httpx

from .analysis import positive, prices
from .history import AlpacaHistory, EASTERN, INTERVALS, _validate
from .market_sources import alpaca_feed, edgar_evidence, market_provider, portfolio_trades


# A curated research universe, independent of the user's holdings and watchlist.
COMPANIES = {
    "AAPL": "Apple", "ABBV": "AbbVie", "ADP": "Automatic Data Processing",
    "BRK.B": "Berkshire Hathaway", "CAT": "Caterpillar", "COST": "Costco",
    "CSCO": "Cisco", "CVX": "Chevron", "GOOGL": "Alphabet",
    "HD": "Home Depot", "IBM": "IBM", "JNJ": "Johnson & Johnson",
    "JPM": "JPMorgan Chase", "KO": "Coca-Cola", "MA": "Mastercard",
    "MCD": "McDonald's", "MRK": "Merck", "MSFT": "Microsoft",
    "PEP": "PepsiCo", "PG": "Procter & Gamble", "UNP": "Union Pacific",
    "V": "Visa", "WMT": "Walmart", "XOM": "Exxon Mobil",
}


def _history(symbol):
    try:
        return prices(symbol, "connected")
    except ValueError:
        return []


def _metrics(rows, sessions, benchmark_return):
    by_date = {row["date"]: row for row in rows}
    if any(day not in by_date for day in sessions):
        return None
    aligned = [by_date[day] for day in sessions]
    closes = [row["close"] for row in aligned]
    move = 100 * (closes[-1] / closes[-21] - 1)
    quarter = 100 * (closes[-1] / closes[0] - 1)
    returns = [current / previous - 1 for previous, current in zip(closes[-21:-1], closes[-20:])]
    volatility = 100 * stdev(returns) * 252**0.5
    peak, drawdown = closes[0], 0
    for price in closes:
        peak = max(peak, price)
        drawdown = max(drawdown, 100 * (1 - price / peak))
    volumes = [row["close"] * row["volume"] for row in aligned[-20:] if positive(row.get("volume"))]
    if len(volumes) < 18:
        return None
    dollar_volume = mean(volumes)
    if move <= max(0, benchmark_return) or quarter <= 0 or volatility > 35 or drawdown > 15 or dollar_volume < 10_000_000:
        return None
    trend_indices = (*range(5, 63, 5), 63)
    return {
        "return_20_pct": move, "return_63_pct": quarter, "benchmark_20_pct": benchmark_return,
        "relative_20_points": move - benchmark_return, "volatility_20_pct": volatility,
        "drawdown_63_pct": drawdown, "average_dollar_volume": dollar_volume,
        "quarter_trend": [100 * (closes[index] / closes[0] - 1) for index in trend_indices],
        "quarter_trend_dates": [sessions[index] for index in (0, *trend_indices)],
        "price": closes[-1], "price_feed": None, "price_time": None,
    }


def _filing(symbol):
    rows, _ = edgar_evidence(symbol)
    return next(({key: row[key] for key in ("title", "url", "date")} for row in rows if row["type"] == "filing"), None)


def suggestions(state, mode):
    if mode != "connected":
        return {"candidates": [], "message": "Connected market data is required for ticker suggestions."}
    benchmark = _history("SPY")[-64:]
    today = datetime.now(EASTERN).date()
    if len(benchmark) < 64 or date.fromisoformat(benchmark[-1]["date"]) < today - timedelta(days=5):
        return {"candidates": [], "message": "Recent SPY benchmark data is unavailable."}
    days = [row["date"] for row in benchmark]
    spy_return = 100 * (benchmark[-1]["close"] / benchmark[-21]["close"] - 1)
    owned = set(state.get("holdings", {})) | set(state.get("watchlist", []))
    # Treat widely used alternate share-class spellings as existing exposure.
    aliases = ({"GOOG", "GOOGL"}, {"BRK.A", "BRK.B", "BRK-A", "BRK-B"})
    excluded = owned.union(*(group for group in aliases if group & owned))
    symbols = [symbol for symbol in COMPANIES if symbol not in excluded]
    if not symbols:
        return {"candidates": [], "message": "Every company in this screen is already held or on your watchlist."}
    eligible, covered = [], 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        for symbol, history in zip(symbols, pool.map(_history, symbols)):
            covered += bool(set(days) <= {row["date"] for row in history})
            metrics = _metrics(history, days, spy_return)
            if metrics:
                eligible.append({"symbol": symbol, "name": COMPANIES[symbol], **metrics})
        for item in eligible:
            item["rank_score"] = (
                0.6 * item["relative_20_points"] + 0.4 * item["return_63_pct"]
                - 0.25 * item["drawdown_63_pct"] - 0.1 * item["volatility_20_pct"]
            )
        candidates = sorted(eligible, key=lambda item: (-item["rank_score"], item["symbol"]))[:10]
        shortlisted = tuple(item["symbol"] for item in candidates)
        quotes = pool.submit(portfolio_trades, shortlisted)
        for item, filing in zip(candidates, pool.map(_filing, shortlisted)):
            item["filing"] = filing
        marks = quotes.result()
        for item in candidates:
            mark = marks.get(item["symbol"])
            if mark and not mark["stale"]:
                item.update(price=mark["price"], price_feed=mark["feed"], price_time=mark["time"].isoformat())
    source = f"Alpaca ({alpaca_feed().upper()})" if market_provider() == "alpaca" else "Financial Modeling Prep"
    message = "" if candidates else (
        "No eligible company passed the screen." if covered else "Candidate price history is unavailable."
    )
    return {"candidates": candidates, "as_of": days[-1], "source": source, "screened": len(symbols),
            "covered": covered, "message": message}


PERIODS = {"day": (14, "15Min"), "week": (7, "15Min"), "month": (30, "1Day"), "year": (365, "1Day")}


@lru_cache(maxsize=256)
def _ticker_trend(symbol, period, minute):
    now = datetime.fromtimestamp(minute * 60, timezone.utc)
    today = now.astimezone(EASTERN).date()
    days, timeframe = PERIODS[period]
    provider = AlpacaHistory()
    try:
        sessions = {day: times for day, times in provider.sessions(today - timedelta(days=days), today).items()
                    if times[0] < now and (timeframe != "1Day" or times[1] <= now)}
        if period == "day" and sessions:
            latest = max(sessions)
            sessions = {latest: sessions[latest]}
        data = []
        if sessions:
            start = min(times[0] for times in sessions.values())
            if timeframe == "1Day":
                start = datetime.combine(min(sessions), datetime.min.time(), EASTERN)
            end = min(now, max(times[1] for times in sessions.values()))
            data, _ = _validate(provider.bars(symbol, timeframe, start, end), timeframe, sessions, now)
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise ValueError("Alpaca price history is unavailable for this ticker and range.") from None
    points = [
        {"time": bar.session.isoformat() if timeframe == "1Day" else
         (bar.at + timedelta(minutes=INTERVALS[timeframe])).isoformat(), "price": bar.close}
        for bar in data
    ]
    if points and timeframe != "1Day":
        points.insert(0, {"time": data[0].at.isoformat(), "price": data[0].open})
    change = 100 * (points[-1]["price"] / points[0]["price"] - 1) if len(points) > 1 else None
    return {"points": points, "change_pct": change, "source": f"Alpaca ({provider.feed.upper()})",
            "interval": "Daily closes" if timeframe == "1Day" else "15-minute regular-session bars"}


def ticker_trend(symbol, period, mode):
    if period not in PERIODS:
        raise ValueError("Choose Day, Week, Month, or 1 Year.")
    if mode != "connected":
        raise ValueError("Connect market data to view historical prices.")
    return _ticker_trend(symbol, period, int(datetime.now(timezone.utc).timestamp()) // 60)
