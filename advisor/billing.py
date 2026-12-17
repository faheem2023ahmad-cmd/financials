"""Estimate prepaid credit from a verified balance and organization-wide spend."""
import os
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import httpx


def balance():
    key = os.getenv("OPENAI_ADMIN_KEY", "").strip()
    baseline = os.getenv("OPENAI_CREDIT_USD", "").strip()
    since = os.getenv("OPENAI_CREDIT_AS_OF", "").strip()
    result = {"usd": None, "status": "Set OPENAI_CREDIT_USD and OPENAI_CREDIT_AS_OF on the server."}
    if not baseline:
        return result
    try:
        amount = Decimal(baseline)
        if not amount.is_finite() or not 0 <= amount <= 10**12:
            raise ValueError()
        result.update(usd=float(amount), status="Manual snapshot only. Set OPENAI_CREDIT_AS_OF to track spending."
                      if key else "Manual snapshot only. Set a timestamp and admin key to track spending.")
        if not since:
            return result
        start = datetime.fromisoformat(since)
        now = datetime.now(timezone.utc)
        if start.tzinfo is None or start >= now:
            raise ValueError()
    except (ValueError, InvalidOperation):
        return {"usd": None, "status": "Check the balance and timestamp in server settings."}
    result["status"] = f"Snapshot at {since}. Set OPENAI_ADMIN_KEY to track spending."
    if not key:
        return result
    params = {"start_time": int(start.timestamp()), "end_time": int(now.timestamp()), "limit": 180}
    spent = Decimal(0)
    try:
        with httpx.Client(timeout=10, headers={"Authorization": f"Bearer {key}"}) as client:
            for _ in range(30):
                response = client.get("https://api.openai.com/v1/organization/costs", params=params)
                response.raise_for_status()
                page = response.json()
                for bucket in page["data"]:
                    for entry in bucket["results"]:
                        cost = entry["amount"]
                        if cost["currency"] != "usd":
                            raise ValueError()
                        spent += Decimal(str(cost["value"]))
                if not page["has_more"]:
                    if not spent.is_finite():
                        raise ValueError()
                    return {"usd": float(max(Decimal(0), amount - spent)),
                            "status": f"Estimate from {since} snapshot. Reported spending since then: ${spent:.4f}. Reporting can lag. Reconcile after top-ups or expiry."}
                params["page"] = page["next_page"]
    except (httpx.HTTPError, ValueError, TypeError, KeyError, InvalidOperation):
        pass
    result["status"] = f"Snapshot at {since}. Cost sync failed. Check the organization admin key."
    return result
