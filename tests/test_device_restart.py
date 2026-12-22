"""Local persistence tests using disposable tables and an on-disk SQLite database."""
import tempfile
import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from runpy import run_path

LocalAccounts = run_path(str(Path(__file__).parents[1] / "app/services/local_accounts.py"))["LocalAccounts"]


class Table(dict):
    def get_item(self, Key, ConsistentRead):
        return {"Item": deepcopy(self.get(next(iter(Key.values()))))}

    def put_item(self, Item, ConditionExpression):
        key = Item.get("device_id", Item.get("email"))
        assert key not in self
        self[key] = deepcopy(Item)


class DeviceRestartTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "accounts.sqlite3"
        self.store = LocalAccounts(self.path)
        self.store.save(dict(email="owner@example.test", user_id="u1", name="Owner",
                             password_hash="hash", role="user", status="active", created_at="now"))
        self.devices = Table(sensor=dict(device_id="sensor", owner_user_id="u1", device_name="Lab",
                                         status="active", device_api_key_hash="key-hash", last_sequence=0))

    def test_registration_then_worker_and_status_updates(self):
        self.store.save_device(self.devices, "sensor")
        users, devices = Table(), Table()
        LocalAccounts(self.path).restore(users, devices)
        self.assertEqual(devices, self.devices)
        devices["sensor"].update(status="inactive", last_sequence=Decimal(7),
                                  missing_sequences=[3], latest_payload={"temperature_c": Decimal("23.8")})
        LocalAccounts(self.path).save_device(devices, "sensor")
        restored = Table()
        LocalAccounts(self.path).restore(Table(), restored)
        self.assertEqual(restored, devices)
        restored["sensor"]["last_sequence"] = 8
        LocalAccounts(self.path).restore(users, restored)
        self.assertEqual(restored["sensor"]["last_sequence"], 8)

    def test_never_reassign_devices_to_new_account_or_restore_unowned_simulators(self):
        self.store.save_device(self.devices, "sensor")
        self.devices["edge"] = {"device_id": "edge"}
        self.store.save_device(self.devices, "edge")
        devices = Table()
        self.store.restore(Table({"owner@example.test": {"user_id": "other"}}), devices)
        self.assertFalse(devices)
        self.store.restore(Table(), devices)
        self.assertEqual(list(devices), ["sensor"])
