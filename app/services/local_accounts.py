"""Keep local accounts and registered devices across restarts of the in-memory Moto server."""
import json
import sqlite3
from decimal import Decimal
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

            db.execute("""CREATE TABLE IF NOT EXISTS devices (
                device_id TEXT PRIMARY KEY, owner_user_id TEXT NOT NULL, record TEXT NOT NULL
            )""")

    def save_device(self, table, device_id):
        # API and worker run in separate processes. Serialize their reads and
        # writes so an older device snapshot cannot overwrite a newer one.
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            item = table.get_item(Key={"device_id": device_id}, ConsistentRead=True).get("Item")
            if not item or not item.get("owner_user_id"):
                return
            # Preserve the credential hash, never the one-time registration key.
            item.pop("device_api_key", None)
            db.execute("""INSERT OR REPLACE INTO devices (device_id, owner_user_id, record)
                          VALUES (?, ?, ?)""",
                       (device_id, item["owner_user_id"], json.dumps(item, default=float)))

    def save(self, user):
        # Persist only account fields. Reset links expire with the emulator.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""INSERT OR REPLACE INTO accounts
                (email, user_id, name, password_hash, role, status, created_at)
                VALUES (:email, :user_id, :name, :password_hash, :role, :status, :created_at)""", user)

    def restore(self, table, device_table=None):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            for row in db.execute("SELECT * FROM accounts"):
                if not table.get_item(Key={"email": row["email"]}, ConsistentRead=True).get("Item"):
                    table.put_item(Item=dict(row), ConditionExpression="attribute_not_exists(email)")
            if device_table is None:
                return
            # Only restore devices whose original owner still exists.
            for row in db.execute('''SELECT d.device_id, d.record, a.email, a.user_id
                                     FROM devices d JOIN accounts a ON d.owner_user_id = a.user_id'''):
                owner = table.get_item(Key={"email": row["email"]}, ConsistentRead=True).get("Item")
                if not owner or owner["user_id"] != row["user_id"]:
                    continue
                key = {"device_id": row["device_id"]}
                if not device_table.get_item(Key=key, ConsistentRead=True).get("Item"):
                    device_table.put_item(Item=json.loads(row["record"], parse_float=Decimal),
                                          ConditionExpression="attribute_not_exists(device_id)")
