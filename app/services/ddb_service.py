from decimal import Decimal
from typing import Any, Dict, List, Optional
import uuid
from datetime import datetime, timezone

from app.config import Settings
from app.services.aws_clients import AWSClientBundle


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
    """Data access repository for APEX EventHub DynamoDB tables."""

    def __init__(self, clients: AWSClientBundle, settings: Settings) -> None:
        self.settings = settings
        self.events_table = clients.dynamodb.Table(settings.ddb_events_table)
        self.device_table = clients.dynamodb.Table(settings.ddb_device_state_table)
        self.attempts_table = clients.dynamodb.Table(settings.ddb_attempts_table)
        self.reconciliations_table = clients.dynamodb.Table(settings.ddb_reconciliations_table)
        self.audit_table = clients.dynamodb.Table(settings.ddb_audit_table)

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
                "event_id": event_id,
                "device_id": device_id,
                "details": details or {},
            }
        )
        self.audit_table.put_item(Item=item)
        return audit_id

    def get_event(self, event_id: str) -> Optional[Dict[str, Any]]:
        resp = self.events_table.get_item(Key={"event_id": event_id})
        item = resp.get("Item")
        return from_ddb(item) if item else None

    def list_events(self, limit: int = 100) -> List[Dict[str, Any]]:
        resp = self.events_table.scan(Limit=limit)
        items = [from_ddb(i) for i in resp.get("Items", [])]
        items.sort(key=lambda x: x.get("processed_at", x.get("timestamp", "")), reverse=True)
        return items

    def get_device(self, device_id: str) -> Optional[Dict[str, Any]]:
        resp = self.device_table.get_item(Key={"device_id": device_id})
        item = resp.get("Item")
        return from_ddb(item) if item else None

    def list_devices(self) -> List[Dict[str, Any]]:
        resp = self.device_table.scan()
        items = [from_ddb(i) for i in resp.get("Items", [])]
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
            resp = self.attempts_table.scan(Limit=limit)
            items = [from_ddb(i) for i in resp.get("Items", [])]
        items.sort(key=lambda x: x.get("attempted_at", ""), reverse=True)
        return items

    def list_reconciliations(self, limit: int = 200) -> List[Dict[str, Any]]:
        resp = self.reconciliations_table.scan(Limit=limit)
        items = [from_ddb(i) for i in resp.get("Items", [])]
        items.sort(key=lambda x: x.get("reconciled_at", ""), reverse=True)
        return items

    def list_audit_logs(self, limit: int = 100) -> List[Dict[str, Any]]:
        resp = self.audit_table.scan(Limit=limit)
        items = [from_ddb(i) for i in resp.get("Items", [])]
        items.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
        return items
