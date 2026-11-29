import re
import time
from datetime import timedelta
from functools import lru_cache
from statistics import mean, stdev

import httpx

from .analysis import positive, prices


BLS_CALENDAR = "https://www.bls.gov/schedule/news_release/bls.ics"
MAJOR_RELEASES = ("Employment Situation", "Consumer Price Index", "Producer Price Index",
                  "Employment Cost Index", "Job Openings and Labor Turnover Survey")


@lru_cache(maxsize=4)
def _bls_releases(bucket):
    try:
        response = httpx.get(BLS_CALENDAR, headers={"User-Agent": "FinancialAdvisor/1.0 (economic calendar)"}, timeout=8)
        response.raise_for_status()
    except httpx.HTTPError:
        raise ValueError("BLS calendar unavailable") from None
    content = re.sub(r"\r?\n[ \t]", "", response.text)
    if "BEGIN:VCALENDAR" not in content or "BEGIN:VEVENT" not in content:
        raise ValueError("BLS calendar unavailable")
    events = []
    for entry in content.split("BEGIN:VEVENT")[1:]:
        title = re.search(r"(?m)^SUMMARY:([^\r\n]+)", entry)
        when = re.search(r"(?m)^DTSTART(?:;[^:]+)?:(\d{4})(\d{2})(\d{2})", entry)
        if title and when and title[1].startswith(MAJOR_RELEASES):
            events.append({"title": title[1], "date": "-".join(when.groups()), "url": BLS_CALENDAR})
    if not events:
        raise ValueError("BLS calendar unavailable")
    return events


def economic_events(day):
    try:
        events = _bls_releases(int(time.time()) // 3600)
    except ValueError:
        return [], "BLS calendar unavailable"
    end = (day + timedelta(days=7)).isoformat()
    upcoming = [event for event in events if day.isoformat() <= event["date"] <= end]
    return sorted(upcoming, key=lambda event: event["date"]), None


def sector_proxy(symbol, industry):
    """Map well-defined SEC industries to comparison ETFs. Leave ambiguous mappings unknown."""
    if symbol in {"GOOG", "GOOGL", "META"}:
        return "XLC"
    try:
        sic = int((industry or {}).get("sic"))
    except (TypeError, ValueError):
        return None
    for start, end, proxy in (
        (1311, 1389, "XLE"), (2833, 2836, "XLV"), (3570, 3579, "XLK"),
        (3670, 3679, "XLK"), (4812, 4899, "XLC"), (4911, 4941, "XLU"),
        (6020, 6411, "XLF"), (6798, 6798, "XLRE"), (7371, 7374, "XLK"),
    ):
        if start <= sic <= end:
            return proxy
    return None


def recent_bars(symbol, mode):
    try:
        return prices(symbol, mode)[-21:]
    except ValueError:
        return []


def technical_checks(bars, price, plan):
    closes = [row["close"] for row in bars]
    result = {}
    if closes:
        result["daily_bar_date"] = bars[-1]["date"]
        result["last_daily_close"] = closes[-1]
        if price:
            result["change_since_daily_close_pct"] = round(100 * (price / closes[-1] - 1), 2)
    if len(closes) >= 21:
        returns = [100 * (current / previous - 1) for previous, current in zip(closes, closes[1:])]
        result["daily_volatility_20_pct"] = round(stdev(returns), 2)
    volume_history = [row["volume"] for row in bars[-21:-1] if positive(row.get("volume"))]
    if volume_history and positive(bars[-1].get("volume")):
        result["last_daily_volume_ratio"] = round(bars[-1]["volume"] / mean(volume_history), 2)
    dollar_volumes = [row["close"] * row["volume"] for row in bars[-20:] if positive(row.get("volume"))]
    if dollar_volumes:
        result["average_daily_dollar_volume_proxy"] = round(mean(dollar_volumes))
        result["volume_sessions"] = len(dollar_volumes)

    stop = plan.get("exit")
    stop_source = "saved exit review threshold" if stop is not None else None
    target = None
    if len(closes) >= 20:
        target = max(closes[-20:])
        if stop is None:
            stop = min(closes[-20:])
            stop_source = "20-session closing low"
    ratio = (target - price) / (price - stop) if price and target and stop and stop < price < target else None
    result["setup"] = {
        "saved_entry_ceiling": plan.get("entry"), "downside_level": stop, "downside_source": stop_source,
        "upside_level": target, "upside_source": "20-session closing high" if target is not None else None,
        "reward_to_risk": round(ratio, 4) if ratio is not None else None,
        "planned_downside_per_share": round(price - stop, 6) if price and stop and stop < price else None,
        "saved_invalidation": plan.get("invalidation") or None,
    }
    return result


def benchmark_comparison(bars, benchmark, symbol):
    prices_by_day = {row["date"]: row["close"] for row in bars}
    benchmark_by_day = {row["date"]: row["close"] for row in benchmark}
    common_days = sorted(prices_by_day.keys() & benchmark_by_day.keys())
    if len(common_days) < 6:
        return None
    first, last = common_days[-6], common_days[-1]
    own = 100 * (prices_by_day[last] / prices_by_day[first] - 1)
    peer = 100 * (benchmark_by_day[last] / benchmark_by_day[first] - 1)
    return {"symbol": symbol, "through": last, "benchmark_return_pct": round(peer, 2),
            "stock_return_pct": round(own, 2), "relative_return_points": round(own - peer, 2)}


def catalyst_is_near(events, day):
    return any(day.isoformat() <= item["date"] <= (day + timedelta(days=1)).isoformat() for item in events)
