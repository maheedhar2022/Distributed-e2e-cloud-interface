from decimal import Decimal
from typing import Any, Dict, List, Optional
import uuid
from datetime import datetime, timezone

from app.config import Settings
from app.services.local_accounts import LocalAccounts
from app.services.aws_clients import AWSClientBundle
from boto3.dynamodb.conditions import Attr, Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError


def to_ddb(obj: Any) -> Any:
    """Recursively convert floats to Decimal for DynamoDB compatibility."""
    if isinstance(obj, float):
        return Decimal(str(obj))
    if isinstance(obj, dict):
        return {k: to_ddb(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [to_ddb(v) for v in obj]
    return obj


def from_ddb(obj: Any) -> Any:
    """Recursively convert Decimal back to float/int for JSON serialization."""
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    if isinstance(obj, dict):
        return {k: from_ddb(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [from_ddb(v) for v in obj]
    return obj


class DynamoDBRepository:
    """Data access repository for RelayGrid DynamoDB tables."""

    def __init__(self, clients: AWSClientBundle, settings: Settings) -> None:
        self.settings = settings
        self.ddb_client = clients.dynamodb_client
        self.events_table = clients.dynamodb.Table(settings.ddb_events_table)
        self.device_table = clients.dynamodb.Table(settings.ddb_device_state_table)
        self.attempts_table = clients.dynamodb.Table(settings.ddb_attempts_table)
        self.reconciliations_table = clients.dynamodb.Table(settings.ddb_reconciliations_table)
        self.audit_table = clients.dynamodb.Table(settings.ddb_audit_table)
        self.users_table = clients.dynamodb.Table(settings.ddb_users_table)
        self.notifications_table = clients.dynamodb.Table(settings.ddb_notifications_table)

        self.local_accounts = (
            LocalAccounts(settings.local_accounts_db)
            if settings.is_local and settings.local_accounts_db else None
        )

    def _save_local_account(self, email: str) -> None:
        if self.local_accounts:
            self.local_accounts.save(self.get_user(email))

    def get_user(self, email: str) -> Optional[Dict[str, Any]]:
        item = self.users_table.get_item(Key={"email": email.lower()}, ConsistentRead=True).get("Item")
        return from_ddb(item) if item else None

    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        scan_kwargs: Dict[str, Any] = {"FilterExpression": Attr("user_id").eq(user_id), "ConsistentRead": True}
        while True:
            resp = self.users_table.scan(**scan_kwargs)
            items = resp.get("Items", [])
            if items:
                return from_ddb(items[0])
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                return None
            scan_kwargs["ExclusiveStartKey"] = last_key

    def get_user_by_reset_token(self, token_hash: str) -> Optional[Dict[str, Any]]:
        if not token_hash:
            return None
        scan_kwargs: Dict[str, Any] = {"FilterExpression": Attr("reset_token_hash").eq(token_hash)}
        while True:
            resp = self.users_table.scan(**scan_kwargs)
            items = resp.get("Items", [])
            if items:
                return from_ddb(items[0])
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                return None
            scan_kwargs["ExclusiveStartKey"] = last_key

    def get_user_by_discovery_token(self, token_hash: str) -> Optional[Dict[str, Any]]:
        if not token_hash:
            return None
        scan_kwargs: Dict[str, Any] = {"FilterExpression": Attr("discovery_token_hash").eq(token_hash)}
        while True:
            resp = self.users_table.scan(**scan_kwargs)
            items = resp.get("Items", [])
            if items:
                return from_ddb(items[0])
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                return None
            scan_kwargs["ExclusiveStartKey"] = last_key

    def remove_discovery(self, email: str, fingerprint: str, synced_at: str) -> bool:
        """A late approval or dismissal must never restore an older network snapshot."""
        try:
            self.users_table.update_item(
                Key={"email": email.lower()},
                UpdateExpression="REMOVE discovered_devices.#fp",
                ConditionExpression="discovery_synced_at = :stamp AND attribute_exists(discovered_devices.#fp)",
                ExpressionAttributeNames={"#fp": fingerprint},
                ExpressionAttributeValues={":stamp": synced_at},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        self._save_local_account(email)
        return True

    def create_user(self, user: Dict[str, Any]) -> None:
        self.users_table.put_item(Item=to_ddb(user), ConditionExpression="attribute_not_exists(email)")

        self._save_local_account(user["email"])

    def update_user(self, email: str, **fields: Any) -> None:
        names = {f"#f{i}": key for i, key in enumerate(fields)}
        values = {f":v{i}": to_ddb(value) for i, value in enumerate(fields.values())}
        clauses = [f"#f{i} = :v{i}" for i in range(len(fields))]
        self.users_table.update_item(
            Key={"email": email.lower()},
            UpdateExpression="SET " + ", ".join(clauses),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )

        self._save_local_account(email)

    def consume_password_reset(self, email: str, token_hash: str, new_hash: str, now_iso: str) -> None:
        self.users_table.update_item(
            Key={"email": email.lower()},
            UpdateExpression="SET password_hash = :password REMOVE reset_token_hash, reset_expires_at",
            ConditionExpression="reset_token_hash = :token AND reset_expires_at >= :now",
            ExpressionAttributeValues={":password": new_hash, ":token": token_hash, ":now": now_iso},
        )

        self._save_local_account(email)

    def list_users(self, limit: int = 500) -> List[Dict[str, Any]]:
        resp = self.users_table.scan(Limit=limit)
        items = [from_ddb(item) for item in resp.get("Items", [])]
        return sorted(items, key=lambda item: item.get("created_at", ""), reverse=True)

    def record_notification(self, user_id: str, category: str, message: str, event_id: Optional[str] = None) -> str:
        notification_id = f"ntf-{uuid.uuid4()}"
        self.notifications_table.put_item(Item=to_ddb({
            "notification_id": notification_id,
            "user_id": user_id,
            "category": category,
            "message": message,
            "event_id": event_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "read": False,
        }))
        return notification_id

    def list_notifications(self, user_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        resp = self.notifications_table.query(
            IndexName="OwnerNotificationsIndex",
            KeyConditionExpression=Key("user_id").eq(user_id),
            ScanIndexForward=False,
            Limit=limit,
        )
        return [from_ddb(item) for item in resp.get("Items", [])]

    def _scan_all(
        self,
        table: Any,
        max_items: Optional[int] = None,
        filter_expression: Any = None,
    ) -> List[Dict[str, Any]]:
        """Paginate through a DynamoDB table scan so FilterExpression/1MB pages do not truncate results."""
        items: List[Dict[str, Any]] = []
        scan_kwargs: Dict[str, Any] = {}
        if filter_expression is not None:
            scan_kwargs["FilterExpression"] = filter_expression
        while True:
            resp = table.scan(**scan_kwargs)
            items.extend(from_ddb(i) for i in resp.get("Items", []))
            last_key = resp.get("LastEvaluatedKey")
            if not last_key or (max_items is not None and len(items) >= max_items):
                break
            scan_kwargs["ExclusiveStartKey"] = last_key
        return items

    def mark_notification_read(self, user_id: str, notification_id: str) -> bool:
        try:
            self.notifications_table.update_item(
                Key={"notification_id": notification_id},
                UpdateExpression="SET #r = :read",
                ConditionExpression="user_id = :uid",
                ExpressionAttributeNames={"#r": "read"},
                ExpressionAttributeValues={":read": True, ":uid": user_id},
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def mark_all_notifications_read(self, user_id: str) -> int:
        updated = 0
        for item in self.list_notifications(user_id, limit=200):
            if not item.get("read"):
                if self.mark_notification_read(user_id, item["notification_id"]):
                    updated += 1
        return updated

    def record_audit_log(
        self,
        category: str,
        action: str,
        message: str,
        event_id: Optional[str] = None,
        device_id: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> str:
        audit_id = f"aud-{uuid.uuid4()}"
        item = to_ddb(
            {
                "audit_id": audit_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "category": category,
                "action": action,
                "message": message,
                "owner_user_id": (details or {}).get("user_id"),
                "event_id": event_id,
                "device_id": device_id,
                "details": details or {},
            }
        )
        self.audit_table.put_item(Item=item)
        return audit_id

    def record_rejection(
        self,
        rejection_id: str,
        failure_class: str,
        message: str,
        http_status: int,
        s3_uri: Optional[str] = None,
        event_id: Optional[str] = None,
        device_id: Optional[str] = None,
        failure_classes: Optional[List[str]] = None,
        validator: str = "json_schema+pydantic",
        errors: Optional[List[Dict[str, Any]]] = None,
        payload_bytes: Optional[int] = None,
        owner_user_id: Optional[str] = None,
    ) -> str:
        """Persist a classified payload rejection record in the existing relaygrid-audit-logs table."""
        details: Dict[str, Any] = {
            "rejection_id": rejection_id,
            "failure_class": failure_class,
            "failure_classes": failure_classes or [failure_class],
            "validator": validator,
            "http_status": http_status,
            "errors": errors or [],
            "payload_bytes": payload_bytes,
            "s3_uri": s3_uri,
            "user_id": owner_user_id,
        }
        return self.record_audit_log(
            category="INGESTION",
            action="REJECTED_MALFORMED",
            message=message,
            event_id=event_id,
            device_id=device_id,
            details=details,
        )

    def list_rejections(self, limit: int = 200) -> List[Dict[str, Any]]:
        """List persisted payload rejection records newest-first."""
        items = self._scan_all(
            self.audit_table,
            filter_expression=Attr("action").eq("REJECTED_MALFORMED"),
        )
        items.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
        return items[:limit]

    def commit_reconciliation(self, event_id, outcome, device_update, attempt, reconciliation):
        """Finalize once. A cancelled transaction must leave the claim resumable."""
        serializer = TypeSerializer()

        def attributes(fields):
            return {name: serializer.serialize(value) for name, value in to_ddb(fields).items()}

        names = {f"#f{i}": name for i, name in enumerate(outcome)}
        values = {f":v{i}": value for i, value in enumerate(outcome.values())}
        clauses = [f"#f{i} = :v{i}" for i in range(len(names))]
        self.ddb_client.transact_write_items(TransactItems=[
            {"Update": {
                "TableName": self.events_table.name,
                "Key": attributes({"event_id": event_id}),
                "ConditionExpression": "#state = :processing",
                "UpdateExpression": "SET " + ", ".join(clauses),
                "ExpressionAttributeNames": {**names, "#state": "status"},
                "ExpressionAttributeValues": attributes({**values, ":processing": "PROCESSING"}),
            }},
            {"Update": {
                **device_update,
                "TableName": self.device_table.name,
                "Key": attributes(device_update["Key"]),
                "ExpressionAttributeValues": attributes(device_update["ExpressionAttributeValues"]),
            }},
            {"Put": {"TableName": self.attempts_table.name, "Item": attributes(attempt)}},
            {"Put": {"TableName": self.reconciliations_table.name, "Item": attributes(reconciliation)}},
        ])

    def get_event(self, event_id: str, owner_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        resp = self.events_table.get_item(Key={"event_id": event_id})
        item = resp.get("Item")
        if not item:
            return None
        item = from_ddb(item)
        if owner_id and item.get("owner_user_id") != owner_id:
            return None
        return item

    def list_events(self, limit: int = 100, owner_id: Optional[str] = None, device_id: Optional[str] = None) -> List[Dict[str, Any]]:
        if owner_id:
            args: Dict[str, Any] = {
                "IndexName": "OwnerEventsIndex",
                "KeyConditionExpression": Key("owner_user_id").eq(owner_id),
                "ScanIndexForward": False,
                "Limit": limit,
            }
            if device_id:
                args["FilterExpression"] = Attr("device_id").eq(device_id)
            resp = self.events_table.query(**args)
            return [from_ddb(item) for item in resp.get("Items", [])]
        filters = []
        if device_id:
            filters.append(Attr("device_id").eq(device_id))
        filter_expression = filters[0] if filters else None
        for expression in filters[1:]:
            filter_expression = filter_expression & expression
        items = self._scan_all(self.events_table, filter_expression=filter_expression)
        items.sort(key=lambda x: x.get("processed_at", x.get("timestamp", "")), reverse=True)
        return items[:limit]

    def save_local_device(self, device_id: str) -> None:
        if self.local_accounts:
            self.local_accounts.save_device(self.device_table, device_id)

    def get_device(self, device_id: str) -> Optional[Dict[str, Any]]:
        resp = self.device_table.get_item(Key={"device_id": device_id})
        item = resp.get("Item")
        if not item:
            return None
        result = from_ddb(item)
        result.pop("device_api_key_hash", None)
        return result

    def get_device_for_edge_auth(self, device_id: str) -> Optional[Dict[str, Any]]:
        resp = self.device_table.get_item(Key={"device_id": device_id}, ConsistentRead=True)
        item = resp.get("Item")
        return from_ddb(item) if item else None

    def list_devices(self, owner_id: Optional[str] = None) -> List[Dict[str, Any]]:
        if owner_id:
            resp = self.device_table.query(
                IndexName="OwnerDevicesIndex",
                KeyConditionExpression=Key("owner_user_id").eq(owner_id),
                Limit=500,
            )
        else:
            resp = self.device_table.scan()
        items = [from_ddb(i) for i in resp.get("Items", [])]
        for item in items:
            item.pop("device_api_key_hash", None)
        items.sort(key=lambda x: x.get("device_id", ""))
        return items

    def list_attempts(self, event_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        if event_id:
            resp = self.attempts_table.query(
                KeyConditionExpression="event_id = :eid",
                ExpressionAttributeValues={":eid": event_id},
            )
            items = [from_ddb(i) for i in resp.get("Items", [])]
        else:
            items = self._scan_all(self.attempts_table)
        items.sort(key=lambda x: x.get("attempted_at", ""), reverse=True)
        return items[:limit]

    def list_reconciliations(self, limit: int = 200) -> List[Dict[str, Any]]:
        items = self._scan_all(self.reconciliations_table)
        items.sort(key=lambda x: x.get("reconciled_at", ""), reverse=True)
        return items[:limit]

    def list_audit_logs(self, limit: int = 100) -> List[Dict[str, Any]]:
        items = self._scan_all(self.audit_table)
        items.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
        return items[:limit]

    def list_user_activity(self, user_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        resp = self.audit_table.scan(
            FilterExpression=Attr("details.user_id").eq(user_id),
            Limit=limit,
        )
        items = [from_ddb(item) for item in resp.get("Items", [])]
        return sorted(items, key=lambda item: item.get("timestamp", ""), reverse=True)
