"""SEC company facts normalized by reported period, unit and filing date."""

import math
import time
from collections import defaultdict
from datetime import date, timedelta

from .market_sources import _filing_url, _sec_company, _sec_json

FLOWS = {
    "revenue": ("USD", "RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"),
    "eps": ("USD/shares", "EarningsPerShareDiluted", "EarningsPerShareBasic"),
    "gross_profit": ("USD", "GrossProfit"),
    "operating_income": ("USD", "OperatingIncomeLoss"),
    "net_income": ("USD", "NetIncomeLoss", "ProfitLoss"),
    "operating_cash_flow": ("USD", "NetCashProvidedByUsedInOperatingActivities"),
    "capex": ("USD", "PaymentsToAcquirePropertyPlantAndEquipment"),
    "depreciation_amortization": ("USD", "DepreciationDepletionAndAmortization", "DepreciationDepletionAndAmortizationPropertyPlantAndEquipment"),
    "repurchases": ("USD", "PaymentsForRepurchaseOfCommonStock"),
}
BALANCES = {
    "cash": ("USD", "CashAndCashEquivalentsAtCarryingValue"),
    "inventory": ("USD", "InventoryNet"),
    "equity": ("USD", "StockholdersEquity"),
    "current_debt": ("USD", "LongTermDebtCurrent", "LongTermDebtAndFinanceLeaseObligationsCurrent"),
    "noncurrent_debt": ("USD", "LongTermDebtNoncurrent", "LongTermDebtAndFinanceLeaseObligationsNoncurrent"),
    "short_term_borrowings": ("USD", "ShortTermBorrowings"),
    "total_debt": ("USD", "LongTermDebtAndFinanceLeaseObligations", "LongTermDebt"),
    "shares": ("shares", "CommonStockSharesOutstanding", "EntityCommonStockSharesOutstanding"),
}
FORMS = {"10-K", "10-Q", "20-F", "40-F", "6-K"}


def ratio(numerator, denominator):
    return numerator / denominator if numerator is not None and denominator is not None and denominator > 0 else None


def _series(data, definitions, as_of, instant):
    namespaces = data.get("facts", {})
    rows = defaultdict(dict)
    for metric, (unit, *tags) in definitions.items():
        for rank, tag in enumerate(tags):
            series = namespaces.get("us-gaap", {}).get(tag) or namespaces.get("dei", {}).get(tag, {})
            for fact in series.get("units", {}).get(unit, []):
                try:
                    form = fact["form"].removesuffix("/A")
                    filed, end = date.fromisoformat(fact["filed"]), date.fromisoformat(fact["end"])
                    start = date.fromisoformat(fact["start"]) if not instant else None
                    value = fact["val"]
                    accession = fact["accn"]
                    if form not in FORMS or not end <= filed <= as_of or type(value) not in {int, float} or not math.isfinite(value):
                        continue
                    if start is not None and (end - start).days not in range(65, 390):
                        continue
                except (KeyError, ValueError, TypeError, AttributeError):
                    continue
                key = (start, end)
                priority = (filed, accession, -rank)
                existing = rows[key].get(metric)
                if existing is None or priority > existing[0]:
                    rows[key][metric] = (priority, value, tag)
    return rows


def _period(start, end, values, balances, cik):
    selected = {**values, **balances}
    metrics = {name: entry[1] for name, entry in selected.items()}
    revenue = metrics.get("revenue")
    metrics["gross_margin"] = ratio(metrics.get("gross_profit"), revenue)
    metrics["operating_margin"] = ratio(metrics.get("operating_income"), revenue)
    if {"operating_cash_flow", "capex"} <= metrics.keys():
        metrics["free_cash_flow"] = metrics["operating_cash_flow"] - metrics["capex"]
    if {"current_debt", "noncurrent_debt"} <= metrics.keys():
        metrics["total_debt"] = metrics["current_debt"] + metrics["noncurrent_debt"] + metrics.get("short_term_borrowings", 0)
    return {"start": start.isoformat(), "end": end.isoformat(), "metrics": metrics,
            "sources": {name: {"filed": entry[0][0].isoformat(), "url": _filing_url(cik, entry[0][1]), "tag": entry[2]}
                        for name, entry in selected.items()}}


def _derive(quarters, flows, balances, cik):
    # Cash-flow and repurchase facts are often reported only on a fiscal YTD basis.
    for (start, end), values in sorted(flows.items()):
        duration = (end - start).days
        if not 135 <= duration <= 380:
            continue
        previous = [(prior_end, prior) for (prior_start, prior_end), prior in flows.items()
                    if prior_start == start and 65 <= (end - prior_end).days <= 110]
        if not previous:
            continue
        prior_end, prior = max(previous)
        start_quarter = prior_end + timedelta(days=1)
        existing = quarters.get(end, {}).get("metrics", {})
        derived = {}
        for name in ("operating_cash_flow", "capex", "repurchases", "revenue", "gross_profit", "operating_income", "net_income", "depreciation_amortization"):
            if name in values and name in prior and name not in existing:
                derived[name] = (max(values[name][0], prior[name][0]), values[name][1] - prior[name][1], "fiscal YTD difference")
        if derived:
            added = _period(start_quarter, end, derived, balances.get((None, end), {}), cik)
            for name in derived:
                added["sources"][name]["inputs"] = [
                    _filing_url(cik, source[0][1]) for source in (values[name], prior[name])
                ]
            record = quarters.setdefault(end, added)
            record["metrics"].update({key: value for key, value in added["metrics"].items()
                                      if value is not None and key not in record["metrics"]})
            record["sources"].update(added["sources"])


def company_facts(data, cik, as_of):
    flows = _series(data, FLOWS, as_of, False)
    balances = _series(data, BALANCES, as_of, True)
    quarters, annual = {}, {}
    for (start, end), values in sorted(flows.items()):
        days = (end - start).days
        if 65 <= days <= 110:
            quarters[end] = _period(start, end, values, balances.get((None, end), {}), cik)
        elif 330 <= days <= 380:
            annual[end] = _period(start, end, values, balances.get((None, end), {}), cik)
    _derive(quarters, flows, balances, cik)
    for periods in (quarters, annual):
        for end, row in periods.items():
            metrics = row["metrics"]
            metrics["gross_margin"] = ratio(metrics.get("gross_profit"), metrics.get("revenue"))
            metrics["operating_margin"] = ratio(metrics.get("operating_income"), metrics.get("revenue"))
            if {"operating_cash_flow", "capex"} <= metrics.keys():
                metrics["free_cash_flow"] = metrics["operating_cash_flow"] - metrics["capex"]
            prior_year = [day for day in periods if 355 <= (end - day).days <= 375]
            prior = periods[max(prior_year)]["metrics"] if prior_year else {}
            for metric in ("revenue", "eps", "shares"):
                change = ratio(metrics.get(metric), prior.get(metric))
                metrics[f"{metric}_yoy_pct"] = (change - 1) * 100 if change is not None else None
    return {"quarters": [quarters[end] for end in sorted(quarters, reverse=True)[:12]],
            "annual": [annual[end] for end in sorted(annual, reverse=True)[:5]]}


def valuation_metrics(history, price, forward_eps=None, expected_eps_growth_pct=None):
    quarters, annual = history["quarters"][:4], history["annual"]
    latest = quarters[0]["metrics"] if quarters else annual[0]["metrics"] if annual else {}
    contiguous = len(quarters) == 4 and all(
        65 <= (date.fromisoformat(left["end"]) - date.fromisoformat(right["end"])).days <= 110
        for left, right in zip(quarters, quarters[1:])
    )

    def trailing(metric):
        values = [row["metrics"].get(metric) for row in quarters]
        if contiguous and None not in values:
            return sum(values)
        if annual and (not quarters or annual[0]["end"] == quarters[0]["end"]):
            return annual[0]["metrics"].get(metric)
        return None

    shares, equity, debt, cash = (latest.get(key) for key in ("shares", "equity", "total_debt", "cash"))
    cap = price * shares if price is not None and shares and shares > 0 else None
    enterprise = cap + debt - cash if None not in (cap, debt, cash) else None
    operating, depreciation = trailing("operating_income"), trailing("depreciation_amortization")
    ebitda = operating + depreciation if None not in (operating, depreciation) else None
    prior_equity = next((row["metrics"].get("equity") for row in history["quarters"][1:]
                         if 355 <= (date.fromisoformat(history["quarters"][0]["end"]) -
                                    date.fromisoformat(row["end"])).days <= 375), None)
    average_equity = (equity + prior_equity) / 2 if None not in (equity, prior_equity) else None
    forward_pe = ratio(price, forward_eps)
    return {"pe": ratio(price, trailing("eps")), "forward_pe": forward_pe,
            "peg": ratio(forward_pe, expected_eps_growth_pct), "price_to_sales": ratio(cap, trailing("revenue")),
            "price_to_book": ratio(cap, equity), "ev_to_ebitda": ratio(enterprise, ebitda),
            "debt_to_equity": ratio(debt, equity), "return_on_equity": ratio(trailing("net_income"), average_equity),
            "free_cash_flow_yield": ratio(trailing("free_cash_flow"), cap)}


def sec_payload(symbol):
    cik, user_agent = _sec_company(symbol)
    bucket = int(time.time()) // 3600
    facts = _sec_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json", user_agent, bucket)
    submissions = _sec_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", user_agent, bucket)
    return cik, facts, submissions
