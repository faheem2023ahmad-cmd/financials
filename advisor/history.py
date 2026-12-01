"""Exchange-session-aware OHLCV ingestion and Azure SQL persistence."""

import json
import math
import os
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from threading import Lock
from typing import Protocol
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

from . import store
from .market_sources import _alpaca_headers, alpaca_feed

EASTERN = ZoneInfo("America/New_York")
ADJUSTMENT = "split,dividend"
INTERVALS = {"1Day": 1440, "1Hour": 60, "15Min": 15, "1Min": 1}
KEY = "Symbol = ? AND Provider = ? AND Feed = ? AND Adjustment = ? AND Timeframe = ?"
_requests = Counter()
_requests_lock = Lock()


def request_counts():
    with _requests_lock:
        return [{"host": host, "status": status, "count": count}
                for (host, status), count in sorted(_requests.items())]


def _record_request(url, status):
    with _requests_lock:
        _requests[(urlsplit(url).hostname, str(status))] += 1


@dataclass(frozen=True)
class Bar:
    at: datetime
    session: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    vwap: float | None
    retrieved: datetime | None = field(default=None, compare=False)


class HistoryProvider(Protocol):
    name: str
    feed: str
    adjustment: str

    def sessions(self, start: date, end: date) -> dict[date, tuple[datetime, datetime]]: ...
    def bars(self, symbol: str, timeframe: str, start: datetime, end: datetime) -> list: ...


def get_response(client, url, params):
    for attempt in range(4):
        try:
            response = client.get(url, params=params)
        except httpx.TransportError:
            _record_request(url, "transport_error")
            delay = 2 ** attempt
        else:
            _record_request(url, response.status_code)
            if response.status_code not in {429, 500, 502, 503, 504}:
                if response.is_success:
                    return response
                raise ValueError(f"Provider request failed (HTTP {response.status_code}).")
            retry = response.headers.get("Retry-After")
            try:
                delay = float(retry) if retry else 2 ** attempt
            except ValueError:
                try:
                    delay = (parsedate_to_datetime(retry) - datetime.now(timezone.utc)).total_seconds()
                except (ValueError, TypeError):
                    delay = 2 ** attempt
        if attempt == 3 or delay > 20:
            break
        time.sleep(max(0, delay))
    raise ValueError("Provider unavailable or rate limited. Try again later.")


def paginated(client, url, params, field, expected_type):
    seen = set()
    params = dict(params)
    while True:
        payload = get_response(client, url, params).json()
        if not isinstance(payload, dict) or not isinstance(payload.get(field), expected_type):
            raise ValueError("Provider returned an invalid page.")
        yield payload[field]
        token = payload.get("next_page_token")
        if token is None:
            return
        if not isinstance(token, str) or not token or token in seen:
            raise ValueError("Provider returned an invalid pagination token.")
        seen.add(token)
        params["page_token"] = token


def utc_wall(day, clock):
    return datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=EASTERN).astimezone(timezone.utc)


@lru_cache(maxsize=64)
def _calendar(start, end, bucket):
    with httpx.Client(timeout=10, headers=_alpaca_headers()) as client:
        rows = get_response(client, "https://paper-api.alpaca.markets/v2/calendar",
                            {"start": start.isoformat(), "end": end.isoformat()}).json()
    if not isinstance(rows, list):
        raise ValueError("Exchange calendar returned a malformed response.")
    return {date.fromisoformat(row["date"]): (utc_wall(row["date"], row["open"]), utc_wall(row["date"], row["close"]))
            for row in rows}


class AlpacaHistory:
    name = "alpaca"
    adjustment = ADJUSTMENT

    def __init__(self):
        self.feed = alpaca_feed()

    def sessions(self, start, end):
        try:
            return _calendar(start, end, int(time.time()) // 3600)
        except (ValueError, TypeError, KeyError):
            raise ValueError("Alpaca exchange calendar unavailable.") from None

    def bars(self, symbol, timeframe, start, end):
        params = {"timeframe": timeframe, "start": start.isoformat(), "end": end.isoformat(),
                  "adjustment": self.adjustment, "feed": self.feed, "limit": 10000, "sort": "asc"}
        with httpx.Client(timeout=15, headers=_alpaca_headers()) as client:
            return [row for page in paginated(client, f"https://data.alpaca.markets/v2/stocks/{symbol}/bars",
                                               params, "bars", list) for row in page]

    def actions(self, symbol, start, end):
        params = {"symbols": symbol, "start": start.isoformat(), "end": end.isoformat(),
                  "types": "forward_split,reverse_split,cash_dividend,stock_dividend", "limit": 1000}
        actions = {}
        with httpx.Client(timeout=10, headers=_alpaca_headers()) as client:
            pages = paginated(client, "https://data.alpaca.markets/v1/corporate-actions", params, "corporate_actions", dict)
            for page in pages:
                for kind, rows in page.items():
                    for row in rows:
                        if row.get("symbol") != symbol or not isinstance(row.get("id"), str):
                            continue
                        process = date.fromisoformat(row["process_date"]) if row.get("process_date") else None
                        effective = date.fromisoformat(row["ex_date"]) if row.get("ex_date") else None
                        action = (row["id"], kind, process, effective, json.dumps(row, sort_keys=True, allow_nan=False))
                        if row["id"] in actions and actions[row["id"]] != action:
                            raise ValueError("Corporate action has conflicting records.")
                        actions[row["id"]] = action
        return [actions[key] for key in sorted(actions)]


def _validate(rows, timeframe, sessions, as_of):
    interval = timedelta(minutes=INTERVALS[timeframe])
    bars, conflicted = {}, set()
    invalid = 0
    for row in rows:
        try:
            at = datetime.fromisoformat(row["t"])
            if at.tzinfo is None:
                raise ValueError()
            at = at.astimezone(timezone.utc)
            if at.microsecond:
                raise ValueError()
            session = at.astimezone(EASTERN).date()
            values = [row[key] for key in ("o", "h", "l", "c", "v")]
            vwap = row.get("vw")
            if any(type(value) not in {int, float} or not math.isfinite(value) for value in values):
                raise ValueError()
            op, hi, lo, close, volume = values
            if not 0 < lo <= min(op, close) <= max(op, close) <= hi or volume < 0:
                raise ValueError()
            if vwap is not None and (type(vwap) not in {int, float} or not math.isfinite(vwap) or vwap <= 0):
                raise ValueError()
        except (KeyError, TypeError, ValueError, AttributeError):
            invalid += 1
            continue
        if session not in sessions:
            continue
        opening, closing = sessions[session]
        if timeframe == "1Day":
            if closing > as_of:
                continue
        elif not opening <= at <= min(closing, as_of) - interval:
            continue
        bar = Bar(at, session, op, hi, lo, close, volume, vwap)
        if at in bars and bar != bars[at]:
            conflicted.add(at)
        bars[at] = bar
    return [bars[at] for at in sorted(bars.keys() - conflicted)], invalid + len(conflicted)


def history_window(timeframe, now):
    days = {"1Day": (1827, "HISTORY_DAILY_DAYS"), "1Hour": (92, "HISTORY_HOURLY_DAYS"),
            "15Min": (30, "HISTORY_15MIN_DAYS"), "1Min": (5, "HISTORY_MINUTE_DAYS")}
    maximum, setting = days[timeframe]
    configured = int(os.getenv(setting, str(maximum)))
    maximum = 30 if timeframe == "1Min" else maximum
    if not 1 <= configured <= maximum:
        raise ValueError(f"Set {setting} between 1 and {maximum}.")
    return now - timedelta(days=configured)


def _db_time(value):
    return value.astimezone(timezone.utc).replace(tzinfo=None, microsecond=0)


def _read(cursor, key, start):
    rows = cursor.execute(
        "SELECT BarAtUtc, SessionDate, [Open], High, Low, [Close], Volume, Vwap, RetrievedAtUtc FROM dbo.MarketBar WHERE "
        + KEY + " AND BarAtUtc >= ? ORDER BY BarAtUtc", *key, _db_time(start),
    )
    return [Bar(row[0].replace(tzinfo=timezone.utc), *row[1:8], row[8].replace(tzinfo=timezone.utc)) for row in rows]


def cached_history(symbol, timeframe):
    key = (symbol, AlpacaHistory.name, alpaca_feed(), ADJUSTMENT, timeframe)
    with closing(store.connection()) as conn:
        cursor = conn.cursor()
        row = cursor.execute("SELECT WindowStartUtc, Quality FROM dbo.MarketHistorySync WHERE " + KEY, *key).fetchone()
        if row:
            return _read(cursor, key, row[0].replace(tzinfo=timezone.utc)), json.loads(row[1])
    return [], {}


def _replace_window(cursor, key, start, end, rows, retrieved):
    cursor.execute("DELETE dbo.MarketBar WHERE " + KEY + " AND BarAtUtc BETWEEN ? AND ?",
                   *key, _db_time(start), _db_time(end))
    if rows:
        cursor.fast_executemany = True
        cursor.executemany(
            "INSERT dbo.MarketBar (Symbol, Provider, Feed, Adjustment, Timeframe, BarAtUtc, SessionDate, "
            "[Open], High, Low, [Close], Volume, Vwap, RetrievedAtUtc) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(*key, _db_time(bar.at), bar.session, bar.open, bar.high, bar.low, bar.close, bar.volume, bar.vwap,
              _db_time(bar.retrieved or retrieved)) for bar in rows],
        )


def _actions(cursor, provider, symbol, start, end, refresh_start):
    if not hasattr(provider, "actions"):
        return False, None
    try:
        records = provider.actions(symbol, refresh_start, end)
    except (ValueError, TypeError, AttributeError, KeyError):
        return False, "Corporate-action metadata unavailable. Prices retain provider adjustments."
    updated = False
    for action_id, kind, process, effective, evidence in records:
        mark = cursor.execute("SELECT Evidence FROM dbo.MarketCorporateAction WHERE Symbol=? AND Provider=? AND ActionId=?",
                              symbol, provider.name, action_id).fetchone()
        if mark and mark[0] == evidence:
            continue
        cursor.execute(
            "MERGE dbo.MarketCorporateAction WITH (HOLDLOCK) AS d "
            "USING (SELECT ? Symbol, ? Provider, ? ActionId, ? Kind, ? ProcessDate, ? EffectiveDate, ? Evidence) AS s "
            "ON s.Symbol=d.Symbol AND s.Provider=d.Provider AND s.ActionId=d.ActionId "
            "WHEN MATCHED THEN UPDATE SET Kind=s.Kind, ProcessDate=s.ProcessDate, EffectiveDate=s.EffectiveDate, "
            "Evidence=s.Evidence, RetrievedAtUtc=SYSUTCDATETIME() "
            "WHEN NOT MATCHED THEN INSERT (Symbol,Provider,ActionId,Kind,ProcessDate,EffectiveDate,Evidence) "
            "VALUES (s.Symbol,s.Provider,s.ActionId,s.Kind,s.ProcessDate,s.EffectiveDate,s.Evidence);",
            symbol, provider.name, action_id, kind, process, effective, evidence,
        )
        updated |= effective is not None and start <= effective <= end
    return updated, None


def load_history(symbol, timeframe, provider=None, now=None):
    """Backfill on first use, then refresh an overlapping tail to detect adjusted revisions."""
    provider = provider or AlpacaHistory()
    now = now or datetime.now(timezone.utc)
    start = history_window(timeframe, now).astimezone(EASTERN)
    start = start.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    # Closed bars only. A conservative feed delay avoids querying restricted recent SIP history.
    end = (now - timedelta(minutes=16)).replace(second=0, microsecond=0)
    cadence = {"1Day": 3600, "1Hour": 900, "15Min": 300, "1Min": 60}[timeframe]
    end = datetime.fromtimestamp(int(end.timestamp()) // cadence * cadence, timezone.utc)
    sessions = provider.sessions(start.astimezone(EASTERN).date(), end.astimezone(EASTERN).date())
    if timeframe == "1Day":
        completed_closes = [closing for _, closing in sessions.values() if closing <= end]
        if not completed_closes:
            raise ValueError("No completed exchange sessions in the requested daily history window.")
        end = max(completed_closes)
    else:
        active_closes = [closing for opening, closing in sessions.values() if opening < end]
        if not active_closes:
            raise ValueError("No exchange sessions in the requested intraday history window.")
        end = min(end, max(active_closes))
    key = (symbol, provider.name, provider.feed, provider.adjustment, timeframe)
    with closing(store.connection()) as conn:
        conn.timeout = 60
        cursor = conn.cursor()
        lock = cursor.execute(
            "SET NOCOUNT ON; DECLARE @result int; EXEC @result = sp_getapplock "
            "@Resource=?, @LockMode='Exclusive', @LockOwner='Session', @LockTimeout=20000; SELECT @result;",
            "Advisor.OHLCV:" + ":".join(key),
        ).fetchval()
        if lock < 0:
            raise store.StoreError("Historical refresh is busy.")
        checked = cursor.execute("SELECT WindowStartUtc, CheckedThroughUtc, Quality FROM dbo.MarketHistorySync WHERE "
                                 + KEY, *key).fetchone()
        existing = _read(cursor, key, start)
        if checked and checked[0] <= _db_time(start) and checked[1] >= _db_time(end):
            return existing, json.loads(checked[2])
        tail = max(start, existing[-1].at - timedelta(days=8)) if existing and checked and checked[0] <= _db_time(start) else start
        action_gap = json.loads(checked[2]).get("corporate_actions_gap") if checked else None
        replace_adjusted = False
        if timeframe == "1Day" and (not checked or checked[1].date() < end.date()):
            session_start = start.astimezone(EASTERN).date()
            changed, action_gap = _actions(cursor, provider, symbol, session_start, end.astimezone(EASTERN).date(),
                                           tail.astimezone(EASTERN).date())
            if changed:
                replace_adjusted = True
                tail = start
        new, invalid = _validate(provider.bars(symbol, timeframe, tail, end), timeframe, sessions, end)
        stamps = {bar.at: bar for bar in existing if bar.at >= tail}
        if tail > start and any(bar.at in stamps and not math.isclose(bar.close, stamps[bar.at].close, rel_tol=1e-6)
                                for bar in new if bar.at < end - timedelta(days=1)):
            tail = start
            replace_adjusted = True
            new, invalid = _validate(provider.bars(symbol, timeframe, tail, end), timeframe, sessions, end)
        old_by_time = {bar.at: bar for bar in existing}
        merged = {bar.at: bar for bar in new}
        missing_on_refresh = sum(tail <= at <= end and at not in merged for at in old_by_time)
        if replace_adjusted:
            if not new and existing:
                raise ValueError("Adjusted history refresh returned no bars.")
            old_by_time = {}
        old_by_time.update(merged)
        all_bars = [old_by_time[at] for at in sorted(old_by_time)]
        covered = {bar.session for bar in all_bars}
        completed = sorted(day.isoformat() for day, (_, close) in sessions.items() if close <= end)
        missing = sorted(set(completed) - {day.isoformat() for day in covered})
        quality = {"provider": provider.name, "feed": provider.feed, "adjustment": provider.adjustment,
                   "checked_through": end.isoformat(), "invalid_rows": invalid, "missing_sessions": missing,
                   "latest_completed_session": completed[-1] if completed else None,
                   "latest_bar_session": all_bars[-1].session.isoformat() if all_bars else None,
                   "corporate_actions_gap": action_gap,
                   "retained_bars_missing_on_refresh": missing_on_refresh,
                   "session": "provider daily aggregate" if timeframe == "1Day" else "complete regular-session bars"}
        _replace_window(cursor, key, tail, end, [bar for bar in all_bars if tail <= bar.at <= end], now)
        cursor.execute("DELETE dbo.MarketHistorySync WHERE " + KEY, *key)
        cursor.execute("INSERT dbo.MarketHistorySync (Symbol, Provider, Feed, Adjustment, Timeframe, "
                       "WindowStartUtc, CheckedThroughUtc, Quality) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       *key, _db_time(start), _db_time(end), json.dumps(quality))
        conn.commit()
        return all_bars, quality
