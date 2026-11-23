import json
import os
from contextlib import closing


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


def read():
    try:
        with closing(connection()) as conn:
            conn.timeout = 10
            row = conn.execute(
                "SELECT Payload, Revision FROM dbo.FinancialAdvisorWorkspace WHERE Id = 1"
            ).fetchone()
            if row is None:
                raise StoreError("Workspace row missing. Check the schema setup.")
            return json.loads(row[0]), row[1]
    except Exception as exc:
        raise StoreError("Workspace unavailable. Check Azure SQL settings, schema and grants.") from exc


def write(state, revision):
    try:
        with closing(connection()) as conn:
            conn.timeout = 10
            cursor = conn.execute(
                """UPDATE dbo.FinancialAdvisorWorkspace
                   SET Payload = ?, Revision = Revision + 1, ModifiedUtc = SYSUTCDATETIME()
                   WHERE Id = 1 AND Revision = ?""",
                json.dumps(state, allow_nan=False), revision,
            )
            if cursor.rowcount != 1:
                raise Conflict("Workspace changed. Reload and try again.")
            conn.commit()
    except Conflict:
        raise
    except Exception as exc:
        raise StoreError("Workspace could not be saved to Azure SQL.") from exc
