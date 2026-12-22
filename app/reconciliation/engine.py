import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from botocore.exceptions import ClientError

from app.config import Settings
from app.schemas.events import EventEnvelope
from app.services.ddb_service import DynamoDBRepository, from_ddb, to_ddb
from app.services.s3_service import S3ArchiveService
from app.services.sns_service import SNSAlertService

logger = logging.getLogger(__name__)


class ReconciliationEngine:
    """
    Idempotent event processing & reconciliation engine.
    - Guarantees duplicate deliveries never overwrite original event records.
    - Prevents out-of-order events from overwriting newer device state.
    - Detects delayed events, out-of-order delivery, and sequence gaps.
    """

    def __init__(
        self,
        repo: DynamoDBRepository,
        s3_service: S3ArchiveService,
        sns_service: SNSAlertService,
        settings: Settings,
    ) -> None:
        self.repo = repo
        self.s3 = s3_service
        self.sns = sns_service
        self.settings = settings

    def process_event(
        self,
        raw_message: Dict[str, Any],
        receive_count: int = 1,
        simulate_crash_before_commit: bool = False,
        simulate_crash_after_commit: bool = False,
    ) -> Dict[str, Any]:
        attempt_id = f"att-{uuid.uuid4()}"
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()

        # 1. Validate contract
        event = EventEnvelope.model_validate(raw_message)
        ingested_at_str = (raw_message.get("metadata") or {}).get("_ingested_at")
        ingested_at = (
            datetime.fromisoformat(ingested_at_str) if ingested_at_str else now
        )
        latency_ms = max(0.0, (now - ingested_at).total_seconds() * 1000.0)
        delay_seconds = max(0.0, (ingested_at - event.timestamp).total_seconds())
        is_delayed = delay_seconds > self.settings.delay_threshold_seconds
        owner_user_id = (event.metadata or {}).get("_owner_user_id")

        # 2. Deterministic S3 raw archival (safe under retries)
        s3_uri = self.s3.archive_raw_event(
            event.device_id, event.event_id, event.model_dump(mode="json")
        )

        if simulate_crash_before_commit:
            self._record_attempt(event.event_id, attempt_id, receive_count, "FAILED_CRASH_BEFORE_COMMIT", now_iso, latency_ms, owner_user_id)
            raise RuntimeError("Simulated worker crash before DynamoDB commit")

        # 3. Conditional insert into apex-events (idempotency gate)
        event_record = to_ddb(
            {
                "event_id": event.event_id,
                "owner_user_id": (event.metadata or {}).get("_owner_user_id"),
                "schema_version": event.schema_version,
                "device_id": event.device_id,
                "event_type": event.event_type,
                "timestamp": event.timestamp.isoformat(),
                "sequence_number": event.sequence_number,
                "payload": event.payload.model_dump(),
                "metadata": event.metadata or {},
                "s3_uri": s3_uri,
                "ingested_at": ingested_at.isoformat(),
                "processed_at": now_iso,
                "processing_latency_ms": round(latency_ms, 2),
                "delay_seconds": round(delay_seconds, 2),
                "is_delayed": is_delayed,
                "status": "PROCESSED",
            }
        )

        try:
            self.repo.events_table.put_item(
                Item=event_record,
                ConditionExpression="attribute_not_exists(event_id)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                # Duplicate delivery â€” preserve original record, log separate attempt & reconciliation
                self._record_attempt(
                    event.event_id, attempt_id, receive_count, "DUPLICATE", now_iso, latency_ms, owner_user_id
                )
                self._record_reconciliation(
                    event=event,
                    outcome="DUPLICATE",
                    anomalies=["DUPLICATE"],
                    is_delayed=is_delayed,
                    delay_seconds=delay_seconds,
                    reconciled_at=now_iso,
                    owner_user_id=owner_user_id,
                )
                self.repo.record_audit_log(
                    category="RECONCILIATION",
                    action="DUPLICATE_DETECTED",
                    message=f"Duplicate delivery ignored for event {event.event_id}",
                    event_id=event.event_id,
                    device_id=event.device_id,
                )
                return {
                    "event_id": event.event_id,
                    "device_id": event.device_id,
                    "outcome": "DUPLICATE",
                    "anomalies": ["DUPLICATE"],
                    "latency_ms": round(latency_ms, 2),
                }
            raise

        if simulate_crash_after_commit:
            self._record_attempt(event.event_id, attempt_id, receive_count, "CRASHED_AFTER_COMMIT", now_iso, latency_ms, owner_user_id)
            raise RuntimeError("Simulated worker crash after DynamoDB commit (before SQS delete)")

        # 4. Reconcile sequence & update device state safely
        anomalies: List[str] = []
        if is_delayed:
            anomalies.append("DELAYED")

        seq_outcome, missing_found = self._reconcile_device_state(event, now_iso)
        if owner_user_id:
            self.repo.save_local_device(event.device_id)
        if seq_outcome != "IN_ORDER":
            anomalies.append(seq_outcome)

        primary_outcome = "PROCESSED"
        if seq_outcome == "OUT_OF_ORDER":
            primary_outcome = "OUT_OF_ORDER"
        elif is_delayed:
            primary_outcome = "DELAYED"

        # Update event record with final reconciliation outcome
        self.repo.events_table.update_item(
            Key={"event_id": event.event_id},
            UpdateExpression="SET reconciliation_outcome = :ro, anomalies = :an",
            ExpressionAttributeValues={
                ":ro": primary_outcome,
                ":an": anomalies,
            },
        )

        self._record_attempt(event.event_id, attempt_id, receive_count, primary_outcome, now_iso, latency_ms, owner_user_id)
        self._record_reconciliation(
            event=event,
            outcome=primary_outcome,
            anomalies=anomalies,
            is_delayed=is_delayed,
            delay_seconds=delay_seconds,
            reconciled_at=now_iso,
            missing_sequences=missing_found,
            owner_user_id=owner_user_id,
        )

        if seq_outcome in ("GAP_DETECTED", "OUT_OF_ORDER"):
            self.sns.publish_alert(
                alert_type="RECONCILIATION_ANOMALY",
                subject=f"Sequence anomaly ({seq_outcome}) on {event.device_id}",
                message=f"Device {event.device_id} seq={event.sequence_number} triggered {seq_outcome}",
                details={"event_id": event.event_id, "missing_sequences": missing_found},
                dedupe_key=f"{seq_outcome}:{event.device_id}",
            )

        if owner_user_id:
            self.repo.record_notification(
                owner_user_id,
                "reconciliation_warning" if seq_outcome in ("GAP_DETECTED", "OUT_OF_ORDER") else "event_completed",
                f"Event {event.event_id} completed with outcome {primary_outcome}.",
                event_id=event.event_id,
            )

        return {
            "event_id": event.event_id,
            "device_id": event.device_id,
            "outcome": primary_outcome,
            "anomalies": anomalies,
            "missing_sequences": missing_found,
            "latency_ms": round(latency_ms, 2),
        }

    def _reconcile_device_state(
        self, event: EventEnvelope, now_iso: str
    ) -> tuple[str, List[int]]:
        current = self.repo.get_device(event.device_id)
        seq = event.sequence_number

        if not current:
            initial_missing = list(range(1, min(seq, 101)))
            new_state = to_ddb(
                {
                    "device_id": event.device_id,
                    "last_sequence": seq,
                    "last_event_id": event.event_id,
                    "last_event_timestamp": event.timestamp.isoformat(),
                    "last_activity": now_iso,
                    "latest_payload": event.payload.model_dump(),
                    "missing_sequences": initial_missing,
                    "total_events": 1,
                }
            )
            try:
                self.repo.device_table.put_item(
                    Item=new_state,
                    ConditionExpression="attribute_not_exists(device_id)",
                )
                return ("IN_ORDER" if seq == 1 else "GAP_DETECTED"), initial_missing
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
                current = self.repo.get_device(event.device_id)

        last_seq = int(current.get("last_sequence", 0))
        existing_missing = [int(x) for x in current.get("missing_sequences", [])]

        if seq == last_seq + 1:
            seq_outcome = "IN_ORDER"
            new_missing: List[int] = []
        elif seq > last_seq + 1:
            seq_outcome = "GAP_DETECTED"
            new_missing = list(range(last_seq + 1, min(seq, last_seq + 101)))
        else:
            seq_outcome = "OUT_OF_ORDER"
            new_missing = []

        merged_missing = sorted(set(existing_missing + new_missing) - {seq})

        if seq > last_seq:
            # Conditional update ensures older events never overwrite newer state
            try:
                self.repo.device_table.update_item(
                    Key={"device_id": event.device_id},
                    UpdateExpression=(
                        "SET last_sequence = :seq, last_event_id = :eid, "
                        "last_event_timestamp = :ets, last_activity = :act, "
                        "latest_payload = :pay, missing_sequences = :miss, "
                        "total_events = if_not_exists(total_events, :zero) + :one"
                    ),
                    ConditionExpression="attribute_not_exists(last_sequence) OR last_sequence < :seq",
                    ExpressionAttributeValues=to_ddb(
                        {
                            ":seq": seq,
                            ":eid": event.event_id,
                            ":ets": event.timestamp.isoformat(),
                            ":act": now_iso,
                            ":pay": event.payload.model_dump(),
                            ":miss": merged_missing,
                            ":zero": 0,
                            ":one": 1,
                        }
                    ),
                )
            except ClientError as exc:
                if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    seq_outcome = "OUT_OF_ORDER"
                else:
                    raise
        else:
            # Out-of-order: only update missing_sequences & total_events, NEVER overwrite last_sequence/latest_payload
            self.repo.device_table.update_item(
                Key={"device_id": event.device_id},
                UpdateExpression=(
                    "SET missing_sequences = :miss, "
                    "total_events = if_not_exists(total_events, :zero) + :one"
                ),
                ExpressionAttributeValues=to_ddb(
                    {":miss": merged_missing, ":zero": 0, ":one": 1}
                ),
            )

        return seq_outcome, new_missing

    def _record_attempt(
        self,
        event_id: str,
        attempt_id: str,
        receive_count: int,
        status: str,
        attempted_at: str,
        latency_ms: float,
        owner_user_id: Optional[str] = None,
    ) -> None:
        self.repo.attempts_table.put_item(
            Item=to_ddb(
                {
                    "event_id": event_id,
                    "owner_user_id": owner_user_id,
                    "attempt_id": attempt_id,
                    "receive_count": receive_count,
                    "status": status,
                    "attempted_at": attempted_at,
                    "latency_ms": round(latency_ms, 2),
                }
            )
        )

    def _record_reconciliation(
        self,
        event: EventEnvelope,
        outcome: str,
        anomalies: List[str],
        is_delayed: bool,
        delay_seconds: float,
        reconciled_at: str,
        missing_sequences: Optional[List[int]] = None,
        owner_user_id: Optional[str] = None,
    ) -> None:
        self.repo.reconciliations_table.put_item(
            Item=to_ddb(
                {
                    "reconciliation_id": f"rec-{uuid.uuid4()}",
                    "event_id": event.event_id,
                    "owner_user_id": owner_user_id,
                    "device_id": event.device_id,
                    "sequence_number": event.sequence_number,
                    "outcome": outcome,
                    "anomalies": anomalies,
                    "is_delayed": is_delayed,
                    "delay_seconds": round(delay_seconds, 2),
                    "missing_sequences": missing_sequences or [],
                    "reconciled_at": datetime.now(timezone.utc).isoformat(),
                    "worker_started_at": reconciled_at,
                }
            )
        )
