import json
import os
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timezone


class StoreError(Exception):
    pass


class Conflict(Exception):
    pass


_owner = ContextVar("portfolio_owner")


def owner_id():
    return _owner.get()


@contextmanager
def for_user(user_id):
    token = _owner.set(user_id)
    try:
        yield
    finally:
        _owner.reset(token)


def active_users():
    with closing(connection()) as conn:
        return [row[0] for row in conn.execute(
            "SELECT UserId FROM dbo.AdvisorUser WHERE IsEnabled=1 AND VerifiedAt IS NOT NULL AND MustChangePassword=0"
        )]


def connection():
    import pyodbc

    value = os.getenv("AZURE_SQL_CONNECTION_STRING")
    if not value:
        raise StoreError("Set AZURE_SQL_CONNECTION_STRING and apply the schema.")
    try:
        return pyodbc.connect(value, timeout=8)
    except pyodbc.Error as exc:
        raise StoreError("Cannot connect to the database. Please retry or check Azure SQL connectivity.") from exc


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


def _read_records(cursor, user_id=None):
    records = {}
    for table, key_width, field_names in TABLES:
        columns = ", ".join(f"[{name}]" for name in field_names.split())
        query = f"SELECT {columns} FROM dbo.{table}" if user_id is None else f"SELECT {columns} FROM dbo.User{table} WHERE UserId = ?"
        params = () if user_id is None else (user_id,)
        records[table] = {
            tuple(row[:key_width]): tuple(row)
            for row in cursor.execute(query, *params)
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


def _save_records(cursor, before, after, user_id=None):
    # Remove child rows before parent rows to respect the monitor foreign key.
    for table, key_width, field_names in reversed(TABLES):
        fields = field_names.split()
        where = " AND ".join(f"[{field}] = ?" for field in fields[:key_width])
        target = table if user_id is None else f"User{table}"
        scope = "" if user_id is None else " AND UserId = ?"
        owner = () if user_id is None else (user_id,)
        for key in before[table].keys() - after[table].keys():
            cursor.execute(f"DELETE FROM dbo.{target} WHERE {where}{scope}", *key, *owner)
    for table, key_width, field_names in TABLES:
        fields = field_names.split()
        columns = ", ".join(f"[{field}]" for field in fields)
        placeholders = ", ".join("?" for _ in fields)
        where = " AND ".join(f"[{field}] = ?" for field in fields[:key_width])
        assignments = ", ".join(f"[{field}] = ?" for field in fields[key_width:])
        target = table if user_id is None else f"User{table}"
        scope = "" if user_id is None else " AND UserId = ?"
        owner = () if user_id is None else (user_id,)
        if owner:
            columns += ", UserId"
            placeholders += ", ?"
        for key, row in after[table].items():
            previous = before[table].get(key)
            if previous is None:
                cursor.execute(f"INSERT dbo.{target} ({columns}) VALUES ({placeholders})", *row, *owner)
            elif row != previous:
                cursor.execute(f"UPDATE dbo.{target} SET {assignments} WHERE {where}{scope}", *row[key_width:], *key, *owner)


def read():
    try:
        with closing(connection()) as conn:
            conn.timeout = 10
            cursor = conn.cursor()
            user_id = owner_id()
            row = cursor.execute("SELECT Revision FROM dbo.UserStateVersion WITH (HOLDLOCK) WHERE UserId = ?", user_id).fetchone()
            if row is None:
                raise StoreError("Run the storage migration before starting the app.")
            state = _to_state(_read_records(cursor, user_id))
            conn.commit()
            return state, row[0]
    except Exception as exc:
        raise StoreError("Workspace unavailable. Check Azure SQL settings, schema and grants.") from exc


def transaction_history(before=None):
    with closing(connection()) as conn:
        user = owner_id()
        query = ("SELECT TOP (26) Id, RecordedAtUtc, Symbol, Side, Shares, Price, Total, "
                 "CashBefore, CashAfter, RealizedPnL FROM dbo.UserPortfolioTransaction WHERE UserId=?")
        params = [user]
        if before is not None:
            query += " AND Id < ?"
            params.append(before)
        rows = conn.execute(query + " ORDER BY Id DESC", *params).fetchall()
        total = conn.execute("SELECT COALESCE(SUM(RealizedPnL),0) FROM dbo.UserPortfolioTransaction "
                             "WHERE UserId=?", user).fetchval()
        return {"transactions": [
            {"id": row[0], "time": row[1].replace(tzinfo=timezone.utc), "symbol": row[2], "side": row[3],
             "shares": row[4], "price": row[5], "total": row[6], "cash_before": row[7],
             "cash_after": row[8], "realized": row[9]} for row in rows[:25]],
            "has_more": len(rows) > 25, "realized": total}


def write(state, revision, *, trade=None):
    try:
        with closing(connection()) as conn:
            conn.timeout = 10
            user_id = owner_id()
            cursor = conn.execute(
                "UPDATE dbo.UserStateVersion SET Revision = Revision + 1 WHERE UserId = ? AND Revision = ?",
                user_id, revision,
            )
            if cursor.rowcount != 1:
                raise Conflict("Workspace changed. Reload and try again.")
            _save_records(cursor, _read_records(cursor, user_id), _state_records(state), user_id)
            if trade is not None:
                cursor.execute(
                    "INSERT dbo.UserPortfolioTransaction "
                    "(UserId, Revision, Symbol, Side, Shares, Price, Total, CashBefore, CashAfter, RealizedPnL) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)", user_id, revision + 1, trade["symbol"], trade["side"],
                    trade["shares"], trade["price"], trade["total"], trade["cash_before"],
                    trade["cash_after"], trade["realized"],
                )
            conn.commit()
    except Conflict:
        raise
    except Exception as exc:
        raise StoreError("Workspace could not be saved to Azure SQL.") from exc
