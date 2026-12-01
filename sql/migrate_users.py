"""Copy the single-user workspace into user-scoped tables, retaining every source row."""

import os
import secrets
from contextlib import closing
from pathlib import Path

from dotenv import load_dotenv

from advisor import store
from advisor.accounts import hash_password


def migrate():
    load_dotenv()
    profile = [os.environ[key] for key in ("BOOTSTRAP_ADMIN_EMAIL", "BOOTSTRAP_ADMIN_LAST_NAME", "BOOTSTRAP_ADMIN_PHONE")]
    credentials = Path(".venv/faheem-local-login.txt")
    with closing(store.connection()) as conn:
        cursor = conn.cursor()
        conn.timeout = 60
        cursor.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        cursor.execute(Path(__file__).with_name("05_user_accounts.sql").read_text(encoding="utf-8"))
        existing = cursor.execute("SELECT UserId FROM dbo.AdvisorUser WITH (UPDLOCK, HOLDLOCK) WHERE Username = 'faheem'").fetchone()
        if existing:
            conn.commit()
            print("Multiuser storage is already initialized.")
            return
        password = secrets.token_urlsafe(24)
        user_id = cursor.execute(
            "INSERT dbo.AdvisorUser (Username, Email, LastName, Phone, PasswordHash, IsAdmin, MustChangePassword) "
            "OUTPUT INSERTED.UserId VALUES ('faheem', ?, ?, ?, ?, 1, 1)", *profile, hash_password(password)
        ).fetchval()
        revision = cursor.execute("SELECT Revision FROM dbo.AdvisorStateVersion WITH (HOLDLOCK) WHERE Id = 1").fetchval()
        cursor.execute("INSERT dbo.UserStateVersion (UserId, Revision) VALUES (?, ?)", user_id, revision)
        tables = list(store.TABLES) + [
            ("NewsReviewRun", 1, "ScheduledAtUtc CompletedAtUtc Model Status Description PortfolioSummary ModelResponse TriggerType"),
            ("NewsReviewDecision", 2, "ScheduledAtUtc Symbol OnWatchlist HeldShares Price PriceDate Status Decision SuggestedShares Description Evidence"),
        ]
        for table, width, fields in tables:
            target = f"User{table}"
            if table == "RuleMonitorPlanStatus":
                fields += " run_id"
            columns = ", ".join(f"[{field}]" for field in fields.split())
            keys = ", ".join(f"[{field}]" for field in fields.split()[:width])
            cursor.execute(f"SELECT CONVERT(int, ?) AS UserId, {columns} INTO dbo.{target} FROM dbo.{table} WITH (HOLDLOCK)", user_id)
            cursor.execute(f"ALTER TABLE dbo.{target} ALTER COLUMN UserId int NOT NULL")
            cursor.execute(f"ALTER TABLE dbo.{target} ADD PRIMARY KEY (UserId, {keys}), "
                           "FOREIGN KEY (UserId) REFERENCES dbo.AdvisorUser(UserId)")
            diff = cursor.execute(f"SELECT COUNT(*) FROM (SELECT {columns} FROM dbo.{table} EXCEPT "
                                  f"SELECT {columns} FROM dbo.{target} WHERE UserId = ?) AS missing", user_id).fetchval()
            assert diff == 0, f"Copy missing rows from {table}"
            print(f"{table}: {cursor.execute(f'SELECT COUNT(*) FROM dbo.{target}').fetchval()}")
        cursor.execute("ALTER TABLE dbo.UserRuleMonitorPlanStatus ADD DEFAULT 1 FOR run_id, "
                       "FOREIGN KEY (UserId, run_id) REFERENCES dbo.UserRuleMonitorRun(UserId, id)")
        cursor.execute("ALTER TABLE dbo.UserNewsReviewDecision ADD FOREIGN KEY (UserId, ScheduledAtUtc) "
                       "REFERENCES dbo.UserNewsReviewRun(UserId, ScheduledAtUtc)")
        cursor.execute("ALTER TABLE dbo.UserNewsReviewRun ADD DEFAULT SYSUTCDATETIME() FOR CompletedAtUtc")
        credentials.write_text(f"Username=faheem\nTemporary password={password}\n", encoding="utf-8")
        conn.commit()
        print("Copied existing records to faheem. Administrator email verification is required.")


if __name__ == "__main__":
    migrate()
