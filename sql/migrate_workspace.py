"""Initialize normalized storage and copy the legacy workspace once."""

import json
from contextlib import closing
from pathlib import Path

from dotenv import load_dotenv

from advisor import store


def migrate():
    load_dotenv()
    schema = Path(__file__).with_name("01_schema.sql").read_text(encoding="utf-8")
    with closing(store.connection()) as conn:
        conn.timeout = 60
        cursor = conn.cursor()
        cursor.execute(schema)
        marker = cursor.execute(
            "SELECT Revision FROM dbo.AdvisorStateVersion WITH (UPDLOCK, HOLDLOCK) WHERE Id = 1"
        ).fetchone()
        if marker:
            conn.commit()
            print("Normalized storage is already initialized.")
            return

        source = {}
        revision = 0
        if cursor.execute("SELECT OBJECT_ID(N'dbo.FinancialAdvisorWorkspace', N'U')").fetchval():
            legacy = cursor.execute(
                "SELECT Payload, Revision FROM dbo.FinancialAdvisorWorkspace WITH (HOLDLOCK) WHERE Id = 1"
            ).fetchone()
            if legacy is None:
                raise store.StoreError("Legacy workspace table exists but its data row is missing.")
            source, revision = json.loads(legacy[0]), legacy[1]
        expected = store._state_records(source)
        before = store._read_records(cursor)
        if any(before.values()):
            raise store.StoreError("Normalized tables contain data without a migration marker.")
        store._save_records(cursor, before, expected)
        copied = store._read_records(cursor)
        if copied != expected:
            raise store.StoreError("Copied rows differ from the source. Migration rolled back.")
        cursor.execute("INSERT dbo.AdvisorStateVersion (Id, Revision) VALUES (1, ?)", revision)
        conn.commit()
        for table, rows in copied.items():
            print(f"{table}: {len(rows)}")


if __name__ == "__main__":
    migrate()
