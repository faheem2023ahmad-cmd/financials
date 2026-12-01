"""Replay stored, point-in-time news-review signals against historical daily closes."""
import argparse
import csv
import json
import math
from bisect import bisect_right
from collections import defaultdict
from contextlib import closing
from datetime import date

from dotenv import load_dotenv

from . import store
from .decision_engine import VERSION as HYBRID_VERSION, decide, validate
from .analysis import positive, ticker
from .news_review import POLICY


def read_closes(path):
    by_symbol = defaultdict(dict)
    with open(path, encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            symbol, session, close = ticker(row["symbol"]), date.fromisoformat(row["date"]), float(row["close"])
            if not positive(close) or session in by_symbol[symbol]:
                raise ValueError(f"Invalid or duplicate close for {symbol} on {session}.")
            by_symbol[symbol][session] = close
    return {symbol: sorted(closes.items()) for symbol, closes in by_symbol.items()}


def measure(signals, closes, horizon, benchmark=None, cost_bps=0):
    """Use the first close dated after publication, then hold for horizon sessions."""
    days = {symbol: [day for day, _ in series] for symbol, series in closes.items()}
    entries, exits, first_entries, counts = {}, {}, {}, defaultdict(int)
    equities, peaks, drawdowns, equity_paths = {}, {}, {}, defaultdict(dict)
    signal_returns = defaultdict(list)
    excess, passive, coverage, last_actions = [], [], [], {}
    benchmark_prices = dict(closes.get(benchmark, []))
    per_trade = cost_bps / 10000
    for published, symbol, action in sorted(signals):
        counts["recorded"] += 1
        if symbol in last_actions:
            counts["comparable_transitions"] += 1
            counts["changed"] += action != last_actions[symbol]
        last_actions[symbol] = action
        if action not in {"buy", "sell"}:
            counts["non_directional"] += 1
            continue
        series = closes.get(symbol, [])
        entry = bisect_right(days.get(symbol, []), published.date())
        end = entry + horizon
        if end >= len(series):
            counts["missing_prices"] += 1
            continue
        if entry < exits.get(symbol, 0):
            counts["overlapping"] += 1
            continue
        exits[symbol] = end
        first_entries.setdefault(symbol, entry)
        initial = series[entry][1]
        stock_return = series[end][1] / initial - 1
        net = series[end][1] * (1 - per_trade) / (initial * (1 + per_trade)) - 1
        signal_returns[action].append(net if action == "buy" else stock_return)
        correct = stock_return > 0 if action == "buy" else stock_return < 0
        counts["correct"] += correct
        counts[f"false_{action}"] += not correct
        if action == "sell":
            continue
        entry_day, exit_day = series[entry][0], series[end][0]
        passive.append(stock_return)
        if entry_day in benchmark_prices and exit_day in benchmark_prices:
            benchmark_return = benchmark_prices[exit_day] / benchmark_prices[entry_day] - 1
            excess.append(net - benchmark_return)
        starting_equity = equities.get(symbol, 1.0)
        peak = peaks.get(symbol, 1.0)
        drawdown = drawdowns.get(symbol, 0.0)
        for index in range(entry, end + 1):
            close = series[index][1] * (1 - per_trade if index == end else 1)
            value = starting_equity * close / (initial * (1 + per_trade))
            equity_paths[symbol][series[index][0]] = value
            peak = max(peak, value)
            drawdown = max(drawdown, 1 - value / peak)
        equities[symbol], peaks[symbol], drawdowns[symbol] = value, peak, drawdown
        entries[symbol] = entries.get(symbol, 0) + 1

    scored = sum(map(len, signal_returns.values()))
    false_signals = scored - counts["correct"]
    portfolio = _portfolio(equity_paths, sorted(last_actions))
    baseline = {symbol: _baselines(closes[symbol], first_entry, exits[symbol], per_trade)
                for symbol, first_entry in first_entries.items()}
    return {
        "recorded_assessments": counts["recorded"],
        "non_directional_assessments": counts["non_directional"],
        "skipped_for_insufficient_prices": counts["missing_prices"],
        "skipped_overlapping_signals": counts["overlapping"],
        "scored_signals": scored,
        "directional_accuracy": counts["correct"] / scored if scored else None,
        "false_signals": false_signals,
        "false_buy_signals": counts["false_buy"],
        "false_sell_signals": counts["false_sell"],
        "recommendation_stability": (1 - counts["changed"] / counts["comparable_transitions"]
                                     if counts["comparable_transitions"] else None),
        "directional_price_coverage": scored / (scored + counts["missing_prices"])
        if scored + counts["missing_prices"] else None,
        "false_signal_rate": false_signals / scored if scored else None,
        "mean_buy_return": mean_or_none(signal_returns["buy"]),
        "mean_buy_gross_return": mean_or_none(passive),
        "mean_benchmark_excess_net_return": mean_or_none(excess),
        "mean_sell_loss_avoided": mean_or_none([-value for value in signal_returns["sell"]]),
        "equal_weight_portfolio": portfolio,
        "reference_strategies": baseline,
        "long_only_by_symbol": {
            symbol: {"buy_trades": entries[symbol], "compounded_return": equity - 1, "max_drawdown": drawdowns[symbol]}
            for symbol, equity in sorted(equities.items())
        },
    }


def mean_or_none(values):
    return sum(values) / len(values) if values else None


def _equity_metrics(path):
    peak, drawdown = 1, 0
    for equity in path:
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
    return {"compounded_return": path[-1] - 1, "max_drawdown": drawdown}


def _portfolio(paths, symbols):
    if not paths or not symbols:
        return None
    dates = sorted({day for series in paths.values() for day in series})
    cash_carry = dict.fromkeys(symbols, 1)
    values = []
    for day in dates:
        for symbol, path in paths.items():
            if day in path:
                cash_carry[symbol] = path[day]
        values.append(sum(cash_carry.values()) / len(symbols))
    return _equity_metrics(values)


def _baselines(series, entry, end, cost):
    closes = [close for _, close in series]
    hold = [close / (closes[entry] * (1 + cost)) for close in closes[entry:end + 1]]
    hold[-1] *= 1 - cost
    cash, shares, trend = 1, 0, []
    for index in range(entry, end + 1):
        price = closes[index]
        # The signal uses only prior closes and fills at the next observed close.
        buy = index < end and index >= 20 and closes[index - 1] > sum(closes[index - 20:index]) / 20
        if buy and not shares:
            shares, cash = cash / (price * (1 + cost)), 0
        elif not buy and shares:
            shares, cash = 0, shares * price * (1 - cost)
        trend.append(cash + shares * price)
    return {"buy_and_hold": _equity_metrics(hold), "sma20": _equity_metrics(trend) if entry >= 20 else None}


def _rescore(evidence, replacement, disabled):
    material = json.loads(evidence).get("assessment", {}).get("material_inputs", {})
    if material.get("engine") != HYBRID_VERSION:
        return None
    original = material["configuration"]
    if replacement:
        if set(replacement) - {"weights", "buy_threshold", "sell_threshold", "minimum_coverage"}:
            raise ValueError("Only weights, directional thresholds and minimum coverage can be replayed.")
        revised = {**original, **replacement}
        validate(revised)
        material["configuration"] = revised
    for factor in disabled:
        material["factors"][factor]["score"] = None
    return decide(material)["decision"]


def _folds(signals, closes, horizons, benchmark, cost_bps, months):
    if not signals:
        return []
    first_month = min(row[0].date() for row in signals).replace(day=1)
    last_day = max(row[0].date() for row in signals)
    reports = []
    while first_month <= last_day:
        offset = first_month.year * 12 + first_month.month - 1 + months
        next_month = date(offset // 12, offset % 12 + 1, 1)
        subset = [row for row in signals if first_month <= row[0].date() < next_month]
        known = {symbol: [(day, close) for day, close in series if day < next_month]
                 for symbol, series in closes.items()}
        if subset:
            reports.append({"start": first_month.isoformat(), "end_exclusive": next_month.isoformat(),
                            "metrics": {str(h): measure(subset, known, h, benchmark, cost_bps) for h in horizons}})
        first_month = next_month
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user-id", type=int, required=True)
    parser.add_argument("--prices", required=True, help="CSV with symbol,date,close columns")
    parser.add_argument("--horizon", type=int, action="append", help="Trading sessions after entry. Repeat for multiple horizons.")
    parser.add_argument("--policy", default=POLICY, help="Value in the stored run's Model column")
    parser.add_argument("--strategy", choices=("short", "medium", "long"))
    parser.add_argument("--symbol", type=ticker, action="append", help="Repeat for a ticker set")
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat, help="Exclusive UTC date")
    parser.add_argument("--benchmark", type=ticker, default="SPY")
    parser.add_argument("--cost-bps", type=float, default=0, help="Fees and slippage per side in basis points")
    parser.add_argument("--save", action="store_true", help="Store results in Azure SQL")
    parser.add_argument("--config-json", help="Replay compatible hybrid snapshots using new thresholds and weights")
    parser.add_argument("--disable-factor", action="append",
                        choices=("technical", "fundamental", "relative", "catalysts", "earnings", "macro", "options"))
    parser.add_argument("--evaluation-window-months", type=int, default=0,
                        help="Also report chronological non-overlapping windows with outcomes bounded by each window")
    args = parser.parse_args()
    horizons = list(dict.fromkeys(args.horizon or [5, 20, 60]))
    if min(horizons) < 1 or not math.isfinite(args.cost_bps) or not 0 <= args.cost_bps < 10000:
        parser.error("Horizons must be positive and per-side costs must be between 0 and 10000 bps.")
    if args.start and args.end and args.start >= args.end:
        parser.error("--start must be before --end.")
    if args.evaluation_window_months < 0:
        parser.error("--evaluation-window-months cannot be negative.")
    if (args.config_json or args.disable_factor) and args.policy != HYBRID_VERSION:
        parser.error("Factor replay requires --policy hybrid-v1.")
    replacement = None
    if args.config_json:
        with open(args.config_json, encoding="utf-8") as source:
            replacement = json.load(source)
    load_dotenv()
    closes = read_closes(args.prices)
    with closing(store.connection()) as conn:
        filters, params = [], [args.user_id, args.policy]
        if args.start:
            filters.append("r.CompletedAtUtc >= ?")
            params.append(args.start)
        if args.end:
            filters.append("r.CompletedAtUtc < ?")
            params.append(args.end)
        if args.strategy:
            filters.append("JSON_VALUE(d.Evidence, '$.assessment.material_inputs.configuration.strategy') = ?")
            params.append(args.strategy)
        if args.symbol:
            filters.append("d.Symbol IN (" + ",".join("?" for _ in args.symbol) + ")")
            params.extend(args.symbol)
        query = ("SELECT r.CompletedAtUtc, d.Symbol, d.Decision, d.Evidence FROM dbo.UserNewsReviewRun r "
            "JOIN dbo.UserNewsReviewDecision d ON d.UserId = r.UserId AND d.ScheduledAtUtc = r.ScheduledAtUtc "
            "WHERE r.UserId = ? AND r.Model = ? AND d.Status = 'completed' "
            "AND JSON_VALUE(d.Evidence, '$.assessment.material_inputs.market_mode') = 'connected'")
        signals = []
        for at, symbol, decision, evidence in conn.execute(query + "".join(" AND " + clause for clause in filters), *params):
            if replacement or args.disable_factor:
                decision = _rescore(evidence, replacement, args.disable_factor or [])
            if decision:
                signals.append((at, symbol, decision))
        config = {"policy": args.policy, "strategy": args.strategy, "symbols": args.symbol, "benchmark": args.benchmark,
                  "start": str(args.start) if args.start else None, "end": str(args.end) if args.end else None,
                  "cost_bps_per_side": args.cost_bps, "strategy_override": replacement,
                  "disabled_factors": args.disable_factor, "evaluation_window_months": args.evaluation_window_months}
        results = {str(horizon): measure(signals, closes, horizon, args.benchmark, args.cost_bps) for horizon in horizons}
        folds = (_folds(signals, closes, horizons, args.benchmark, args.cost_bps, args.evaluation_window_months)
                 if args.evaluation_window_months else [])
        if args.save:
            conn.execute("INSERT dbo.BacktestResult (UserId, Configuration, Metrics) VALUES (?, ?, ?)",
                         args.user_id, json.dumps(config), json.dumps({"holding_sessions": results, "evaluation_windows": folds},
                                                                      allow_nan=False))
            conn.commit()
    print(json.dumps({"configuration": config, "holding_sessions": results, "evaluation_windows": folds},
                     indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
