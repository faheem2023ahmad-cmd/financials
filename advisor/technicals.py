"""Deterministic technical indicators from ordered, validated OHLCV bars."""

import hashlib
import json
import math
from collections import defaultdict
from contextlib import closing
from statistics import correlation, mean, pstdev, stdev, variance, covariance

from . import store
from .history import _db_time

VERSION = "technical-v1"
HORIZONS = (5, 20, 60, 90, 252)


def _average(values, length):
    return mean(values[-length:]) if len(values) >= length else None


def _smooth(values, length, coefficient=None):
    if len(values) < length:
        return []
    weight = coefficient if coefficient is not None else 2 / (length + 1)
    result = [mean(values[:length])]
    for value in values[length:]:
        result.append(result[-1] + weight * (value - result[-1]))
    return result


def _last(values):
    return values[-1] if values else None


def _returns(values):
    return [current / previous - 1 for previous, current in zip(values, values[1:])]


def _drawdown(values):
    peak, drawdown = values[0], 0
    for value in values:
        peak = max(peak, value)
        drawdown = max(drawdown, (peak - value) / peak)
    return drawdown


def _wilder(bars, closes):
    tr, plus, minus = [], [], []
    for previous, current in zip(bars, bars[1:]):
        tr.append(max(current.high - current.low, abs(current.high - previous.close), abs(current.low - previous.close)))
        up, down = current.high - previous.high, previous.low - current.low
        plus.append(up if up > max(down, 0) else 0)
        minus.append(down if down > max(up, 0) else 0)
    atr, pos, neg = (_smooth(values, 14, 1 / 14) for values in (tr, plus, minus))
    dx = [100 * abs(p - n) / (p + n) if p + n else 0 for p, n in zip(pos, neg)]
    changes = [right - left for left, right in zip(closes, closes[1:])]
    gain = _last(_smooth([max(0, value) for value in changes], 14, 1 / 14))
    loss = _last(_smooth([max(0, -value) for value in changes], 14, 1 / 14))
    rsi = None if gain is None else (100 * gain / (gain + loss) if gain + loss else 50)
    return _last(atr), _last(_smooth(dx, 14, 1 / 14)), rsi


def indicators(bars, timeframe):
    if not bars:
        return {}
    closes = [bar.close for bar in bars]
    latest = bars[-1]
    sma = {n: _average(closes, n) for n in (20, 50, 200)}
    ema = {n: _last(_smooth(closes, n)) for n in (9, 21, 50)}
    fast, slow = _smooth(closes, 12), _smooth(closes, 26)
    macd = [left - right for left, right in zip(fast[14:], slow)]
    signal = _last(_smooth(macd, 9))
    atr, adx, rsi = _wilder(bars, closes)
    stochastic = []
    for index in range(max(13, len(bars) - 3), len(bars)):
        window = bars[index - 13:index + 1]
        high, low = max(bar.high for bar in window), min(bar.low for bar in window)
        stochastic.append(100 * (bars[index].close - low) / (high - low) if high > low else None)
    bands = None
    if sma[20] is not None:
        spread = 2 * pstdev(closes[-20:])
        bands = {"upper": sma[20] + spread, "middle": sma[20], "lower": sma[20] - spread}
    daily = timeframe == "1Day"
    by_session = defaultdict(list)
    for bar in bars:
        by_session[bar.session].append(bar)
    session = by_session[latest.session]
    volume = sum(bar.volume for bar in session)
    valid_vwap = volume and all(bar.vwap is not None for bar in session if bar.volume)
    vwap = (sum(bar.vwap * bar.volume for bar in session if bar.volume) / volume
            if not daily and valid_vwap else None)
    support = min(bar.low for bar in bars[-21:-1]) if len(bars) >= 21 else None
    resistance = max(bar.high for bar in bars[-21:-1]) if len(bars) >= 21 else None
    avg_volume = _average([bar.volume for bar in bars[:-1]], 20) if daily else None
    daily_returns = _returns(closes[-21:])
    return {
        "sma": sma, "ema": ema, "macd": {"line": _last(macd), "signal": signal,
                                        "histogram": macd[-1] - signal if signal is not None else None},
        "adx14": adx, "rsi14": rsi, "atr14": atr,
        "stochastic": {"k": _last(stochastic), "d": mean(stochastic) if len(stochastic) == 3
                       and None not in stochastic else None},
        "roc12_pct": 100 * (latest.close / closes[-13] - 1) if len(closes) >= 13 else None,
        "bollinger20": bands,
        "historical_volatility20_annualized_pct": (100 * stdev(daily_returns) * math.sqrt(252)
                                                   if daily and len(daily_returns) == 20 else None),
        "max_drawdown_pct": 100 * _drawdown(closes) if len(closes) >= 2 else None,
        "average_daily_volume20": avg_volume, "relative_daily_volume20": latest.volume / avg_volume if avg_volume else None,
        "obv": sum(bar.volume * ((bar.close > previous.close) - (bar.close < previous.close))
                   for previous, bar in zip(bars, bars[1:])) if len(bars) >= 2 else None,
        "session_vwap": vwap, "support20": support, "resistance20": resistance,
        "breakout": latest.close > resistance if resistance is not None else None,
        "breakdown": latest.close < support if support is not None else None,
        "high52week": max(bar.high for bar in bars[-252:]) if daily and len(bars) >= 252 else None,
        "low52week": min(bar.low for bar in bars[-252:]) if daily and len(bars) >= 252 else None,
        "distance_from_sma_pct": {n: 100 * (latest.close / value - 1) if value else None for n, value in sma.items()},
        "gap_pct": 100 * (latest.open / closes[-2] - 1) if daily and len(closes) >= 2 else None,
        "session_returns_pct": {n: 100 * (latest.close / closes[-n - 1] - 1)
                                if daily and len(closes) > n else None for n in HORIZONS},
    }


def comparative(stock, benchmark):
    own = {bar.session: bar.close for bar in stock}
    other = {bar.session: bar.close for bar in benchmark}
    dates = sorted(own.keys() & other.keys())
    result = {}
    for n in HORIZONS:
        if len(dates) <= n:
            result[n] = None
            continue
        window = dates[-n - 1:]
        a, b = [own[day] for day in window], [other[day] for day in window]
        own_return, other_return = 100 * (a[-1] / a[0] - 1), 100 * (b[-1] / b[0] - 1)
        x, y = _returns(a), _returns(b)
        market_variance = variance(y)
        beta = covariance(x, y) / market_variance if market_variance else None
        result[n] = {
            "through": window[-1].isoformat(), "stock_return_pct": own_return, "benchmark_return_pct": other_return,
            "relative_return_points": own_return - other_return, "beta": beta,
            "correlation": correlation(x, y) if variance(x) and market_variance else None,
            "latest_residual_return_pct": 100 * (x[-1] - beta * y[-1]) if beta is not None else None,
        }
    return result


def persist(symbol, timeframe, bars, provenance, values):
    if not bars:
        return
    payload = [(bar.at.isoformat(), bar.open, bar.high, bar.low, bar.close, bar.volume, bar.vwap) for bar in bars]
    digest = hashlib.sha256(json.dumps(payload, allow_nan=False, separators=(",", ":")).encode()).hexdigest()
    key = (symbol, provenance["provider"], provenance["feed"], provenance["adjustment"], timeframe, VERSION, digest)
    with closing(store.connection()) as conn:
        conn.execute(
            "INSERT dbo.TechnicalSnapshot (Symbol, Provider, Feed, Adjustment, Timeframe, Version, InputHash, BarAtUtc, Indicators) "
            "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM dbo.TechnicalSnapshot WITH (UPDLOCK, HOLDLOCK) "
            "WHERE Symbol=? AND Provider=? AND Feed=? AND Adjustment=? AND Timeframe=? AND Version=? AND InputHash=?)",
            *key, _db_time(bars[-1].at), json.dumps(values, allow_nan=False), *key,
        )
        conn.commit()
