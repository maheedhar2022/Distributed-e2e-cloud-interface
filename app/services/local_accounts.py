"""Keep local account records across restarts of the in-memory Moto server."""
import sqlite3
from contextlib import closing
from pathlib import Path


class LocalAccounts:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS accounts (
                email TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL,
                password_hash TEXT NOT NULL, role TEXT NOT NULL, status TEXT NOT NULL,
                created_at TEXT NOT NULL
            )""")

    def save(self, user):
        # Persist only account fields. Reset links expire with the emulator.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""INSERT OR REPLACE INTO accounts
                (email, user_id, name, password_hash, role, status, created_at)
                VALUES (:email, :user_id, :name, :password_hash, :role, :status, :created_at)""", user)

    def restore(self, table):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            for row in db.execute("SELECT * FROM accounts"):
                if not table.get_item(Key={"email": row["email"]}, ConsistentRead=True).get("Item"):
                    table.put_item(Item=dict(row), ConditionExpression="attribute_not_exists(email)")
