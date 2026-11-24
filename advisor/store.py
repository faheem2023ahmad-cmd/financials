import json
import os
from contextlib import closing
from datetime import date, datetime, timezone


class StoreError(Exception):
    pass


class Conflict(Exception):
    pass


def connection():
    import pyodbc

    value = os.getenv("AZURE_SQL_CONNECTION_STRING")
    if not value:
        raise StoreError("Set AZURE_SQL_CONNECTION_STRING and apply the schema.")
    return pyodbc.connect(value, timeout=8)


# Each entry defines a table, its key width, and its stored columns in order.
TABLES = (
    ("PortfolioHolding", 1, "symbol shares cost updated_at"),
    ("PortfolioCash", 1, "id amount"),
    ("WatchlistTicker", 1, "symbol ordinal"),
    ("TradingPlan", 2, "symbol horizon thesis invalidation entry exit earnings_after review_date monitor updated_at"),
    ("PaperPosition", 1, "symbol shares"),
    ("DecisionJournal", 1, "id ordinal symbol horizon action reason shares fill at mode snapshot checks plan"),
    ("RuleAlert", 1, "id ordinal symbol horizon as_of at rule"),
    ("RuleMonitorRun", 1, "id at"),
    ("RuleMonitorPlanStatus", 1, "plan_key status"),
)
COLLECTIONS = ("holdings", "cash", "watchlist", "plans", "paper", "journal", "alerts", "alert_status")
JSON_COLUMNS = {"snapshot", "checks", "plan", "rule"}
TIMESTAMP_COLUMNS = {"at", "updated_at"}
DATE_COLUMNS = {"as_of", "earnings_after", "review_date"}


def _encode(column, value):
    if value is None:
        return None
    if column in JSON_COLUMNS:
        return json.dumps(value, allow_nan=False, sort_keys=True)
    if column in TIMESTAMP_COLUMNS:
        return datetime.fromisoformat(value).astimezone(timezone.utc).replace(tzinfo=None)
    if column in DATE_COLUMNS:
        return date.fromisoformat(value)
    return value


def _decode(column, value):
    if value is None:
        return None
    if column in JSON_COLUMNS:
        return json.loads(value)
    if column in TIMESTAMP_COLUMNS:
        return value.replace(tzinfo=timezone.utc).isoformat()
    if column in DATE_COLUMNS:
        return value.isoformat()
    return value


def _state_records(state):
    if state.keys() - set(COLLECTIONS):
        raise StoreError("Unsupported workspace fields. Review them before migrating.")
    monitor = state.get("alert_status")
    if monitor and set(monitor) != {"at", "plans"}:
        raise StoreError("Unsupported rule monitor fields.")
    plans = state.get("plans", {})
    if any(key != f"{plan['symbol']}:{plan['horizon']}" for key, plan in plans.items()):
        raise StoreError("Invalid workspace plan key.")
    cash = state.get("cash")
    collections = (
        [{"symbol": symbol, **item} for symbol, item in state.get("holdings", {}).items()],
        [{"id": 1, "amount": cash}] if cash is not None else [],
        [{"symbol": symbol, "ordinal": index} for index, symbol in enumerate(state.get("watchlist", []))],
        list(plans.values()),
        [{"symbol": symbol, "shares": shares} for symbol, shares in state.get("paper", {}).items()],
        [{"ordinal": index, **item} for index, item in enumerate(state.get("journal", []))],
        [{"id": key, "ordinal": index, **item} for index, (key, item) in enumerate(state.get("alerts", {}).items())],
        [{"id": 1, "at": monitor["at"]}] if monitor else [],
        [{"plan_key": key, "status": status} for key, status in monitor["plans"].items()] if monitor else [],
    )
    records = {}
    for (table, key_width, field_names), items in zip(TABLES, collections):
        fields = field_names.split()
        rows = {}
        for item in items:
            if item.keys() - set(fields):
                raise StoreError(f"Unsupported fields for {table}.")
            row = tuple(_encode(field, item.get(field)) for field in fields)
            key = row[:key_width]
            if key in rows:
                raise StoreError(f"Duplicate key for {table}.")
            rows[key] = row
        records[table] = rows
    return records


def _read_records(cursor):
    records = {}
    for table, key_width, field_names in TABLES:
        columns = ", ".join(f"[{name}]" for name in field_names.split())
        records[table] = {
            tuple(row[:key_width]): tuple(row)
            for row in cursor.execute(f"SELECT {columns} FROM dbo.{table}")
        }
    return records


def _to_state(records):
    decoded = {}
    for table, _, field_names in TABLES:
        rows = [dict(zip(field_names.split(), row)) for row in records[table].values()]
        for row in rows:
            for field, value in row.items():
                row[field] = _decode(field, value)
        if "ordinal" in field_names.split():
            rows.sort(key=lambda row: row.pop("ordinal"))
        decoded[table] = rows
    return {
        "holdings": {row.pop("symbol"): row for row in decoded["PortfolioHolding"]},
        "cash": decoded["PortfolioCash"][0]["amount"] if decoded["PortfolioCash"] else None,
        "watchlist": [row["symbol"] for row in decoded["WatchlistTicker"]],
        "plans": {f"{row['symbol']}:{row['horizon']}": row for row in decoded["TradingPlan"]},
        "paper": {row["symbol"]: row["shares"] for row in decoded["PaperPosition"]},
        "journal": decoded["DecisionJournal"],
        "alerts": {row.pop("id"): row for row in decoded["RuleAlert"]},
        **({"alert_status": {"at": decoded["RuleMonitorRun"][0]["at"],
                             "plans": {row["plan_key"]: row["status"] for row in decoded["RuleMonitorPlanStatus"]}}}
           if decoded["RuleMonitorRun"] else {}),
    }


def _save_records(cursor, before, after):
    # Remove child rows before parent rows to respect the monitor foreign key.
    for table, key_width, field_names in reversed(TABLES):
        fields = field_names.split()
        where = " AND ".join(f"[{field}] = ?" for field in fields[:key_width])
        for key in before[table].keys() - after[table].keys():
            cursor.execute(f"DELETE FROM dbo.{table} WHERE {where}", *key)
    for table, key_width, field_names in TABLES:
        fields = field_names.split()
        columns = ", ".join(f"[{field}]" for field in fields)
        placeholders = ", ".join("?" for _ in fields)
        where = " AND ".join(f"[{field}] = ?" for field in fields[:key_width])
        assignments = ", ".join(f"[{field}] = ?" for field in fields[key_width:])
        for key, row in after[table].items():
            previous = before[table].get(key)
            if previous is None:
                cursor.execute(f"INSERT dbo.{table} ({columns}) VALUES ({placeholders})", *row)
            elif row != previous:
                cursor.execute(f"UPDATE dbo.{table} SET {assignments} WHERE {where}", *row[key_width:], *key)


def read():
    try:
        with closing(connection()) as conn:
            conn.timeout = 10
            cursor = conn.cursor()
            row = cursor.execute("SELECT Revision FROM dbo.AdvisorStateVersion WITH (HOLDLOCK) WHERE Id = 1").fetchone()
            if row is None:
                raise StoreError("Run the storage migration before starting the app.")
            state = _to_state(_read_records(cursor))
            conn.commit()
            return state, row[0]
    except Exception as exc:
        raise StoreError("Workspace unavailable. Check Azure SQL settings, schema and grants.") from exc


def write(state, revision):
    try:
        with closing(connection()) as conn:
            conn.timeout = 10
            cursor = conn.execute(
                "UPDATE dbo.AdvisorStateVersion SET Revision = Revision + 1 WHERE Id = 1 AND Revision = ?",
                revision,
            )
            if cursor.rowcount != 1:
                raise Conflict("Workspace changed. Reload and try again.")
            _save_records(cursor, _read_records(cursor), _state_records(state))
            conn.commit()
    except Conflict:
        raise
    except Exception as exc:
        raise StoreError("Workspace could not be saved to Azure SQL.") from exc
