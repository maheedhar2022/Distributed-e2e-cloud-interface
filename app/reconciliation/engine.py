import logging
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from botocore.exceptions import ClientError

from app.config import Settings
from app.schemas.events import EventEnvelope
from app.schemas.json_schema import validate_event_payload
from app.services.alert_delivery import dispatch_user_alert
from app.services.alert_rules import evaluate_rules
from app.services.ddb_service import DynamoDBRepository, to_ddb
from app.services.s3_service import S3ArchiveService
from app.services.sns_service import SNSAlertService

logger = logging.getLogger(__name__)


class PayloadValidationError(ValueError):
    """Raised when an SQS message fails strict JSON Schema or Pydantic validation."""

    def __init__(self, failure_report: Dict[str, Any]) -> None:
        self.failure_report = failure_report
        super().__init__(
            f"Validation failed ({failure_report.get('failure_class', 'INVALID_VALUE_RANGE')}): "
            f"{len(failure_report.get('errors', []))} error(s)"
        )


class ReconciliationEngine:
    """
    Idempotent event processing & reconciliation engine.
    - Guarantees duplicate deliveries never overwrite original event records.
    - Tracks duplicate counts, payload drift on retries, and full audit trail.
    - Tracks event timestamp vs ingestion timestamp and configurable reconciliation windows.
    - Prevents out-of-order events from overwriting newer device state.
    - Detects delayed events, out-of-order delivery, sequence gaps, and gap closures.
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
        self._idempotency_lock = threading.RLock()

    def _window_status(self, delay_seconds: float) -> tuple[bool, str]:
        is_delayed = delay_seconds > self.settings.delay_threshold_seconds
        window_sec = max(self.settings.delay_threshold_seconds, self.settings.reconciliation_window_seconds)
        if delay_seconds > window_sec:
            return True, "EXPIRED_WINDOW"
        if is_delayed:
            return True, "LATE_WITHIN_WINDOW"
        return False, "ON_TIME"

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

        # 1. Strict dual validation (size guard + JSON Schema Draft 2020-12 + Pydantic v2)
        event, failure_report = validate_event_payload(
            raw_message,
            max_payload_bytes=self.settings.max_event_payload_bytes,
        )
        if failure_report is not None or event is None:
            raise PayloadValidationError(failure_report or {"failure_class": "INVALID_VALUE_RANGE", "errors": []})

        ingested_at_str = (raw_message.get("metadata") or {}).get("_ingested_at")
        ingested_at = datetime.fromisoformat(ingested_at_str.replace("Z", "+00:00")) if ingested_at_str else now
        if ingested_at.tzinfo is None:
            ingested_at = ingested_at.replace(tzinfo=timezone.utc)
        else:
            ingested_at = ingested_at.astimezone(timezone.utc)

        latency_ms = max(0.0, (now - ingested_at).total_seconds() * 1000.0)
        signed_skew = (event.timestamp - ingested_at).total_seconds()
        clock_skew_seconds = round(signed_skew, 2)
        delay_seconds = max(0.0, (ingested_at - event.timestamp).total_seconds())
        is_delayed, window_status = self._window_status(delay_seconds)
        window_seconds = max(self.settings.delay_threshold_seconds, self.settings.reconciliation_window_seconds)
        owner_user_id = (event.metadata or {}).get("_owner_user_id")
        metadata = event.metadata or {}

        # 2. Deterministic S3 raw archival (safe under retries)
        s3_uri = self.s3.archive_raw_event(
            event.device_id, event.event_id, event.model_dump(mode="json")
        )

        if simulate_crash_before_commit:
            self._record_attempt(event.event_id, attempt_id, receive_count, "FAILED_CRASH_BEFORE_COMMIT", now_iso, latency_ms, owner_user_id)
            raise RuntimeError("Simulated worker crash before DynamoDB commit")

        # 3. Conditional insert into relaygrid-events (atomic idempotency gate)
        # Lock prevents Moto's in-memory DynamoDB backend from racing during copy.deepcopy().
        event_record = to_ddb(
            {
                "event_id": event.event_id,
                "owner_user_id": owner_user_id,
                "schema_version": event.schema_version,
                "device_id": event.device_id,
                "event_type": event.event_type,
                "timestamp": event.timestamp.isoformat(),
                "event_timestamp": event.timestamp.isoformat(),
                "sequence_number": event.sequence_number,
                "payload": event.payload.model_dump(),
                "metadata": metadata,
                "s3_uri": s3_uri,
                "ingested_at": ingested_at.isoformat(),
                "processed_at": now_iso,
                "processing_latency_ms": round(latency_ms, 2),
                "delay_seconds": round(delay_seconds, 2),
                "clock_skew_seconds": clock_skew_seconds,
                "reconciliation_window_seconds": window_seconds,
                "window_status": window_status,
                "is_delayed": is_delayed,
                "duplicate_count": 0,
                # Keep the idempotency record visibly incomplete until all
                # reconciliation work below has finished. A redelivery can then
                # resume this event instead of treating it as a completed duplicate.
                "status": "PROCESSING",
                "processing_started_at": now_iso,
            }
        )

        with self._idempotency_lock:
            return self._commit_event(
                event=event,
                event_record=event_record,
                attempt_id=attempt_id,
                receive_count=receive_count,
                now_iso=now_iso,
                ingested_at=ingested_at,
                latency_ms=latency_ms,
                is_delayed=is_delayed,
                delay_seconds=delay_seconds,
                clock_skew_seconds=clock_skew_seconds,
                window_status=window_status,
                window_seconds=window_seconds,
                owner_user_id=owner_user_id,
                simulate_crash_after_commit=simulate_crash_after_commit,
            )

    def _commit_event(
        self,
        event: EventEnvelope,
        event_record: Dict[str, Any],
        attempt_id: str,
        receive_count: int,
        now_iso: str,
        ingested_at: datetime,
        latency_ms: float,
        is_delayed: bool,
        delay_seconds: float,
        clock_skew_seconds: float,
        window_status: str,
        window_seconds: int,
        owner_user_id: Optional[str],
        simulate_crash_after_commit: bool,
    ) -> Dict[str, Any]:
        inserted = False
        try:
            self.repo.events_table.put_item(
                Item=event_record,
                ConditionExpression="attribute_not_exists(event_id)",
            )
            inserted = True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                existing = self.repo.events_table.get_item(
                    Key={"event_id": event.event_id},
                    ConsistentRead=True,
                ).get("Item") or {}
                same_event = (
                    existing.get("schema_version") == event.schema_version
                    and existing.get("device_id") == event.device_id
                    and existing.get("event_type") == event.event_type
                    and existing.get("event_timestamp", existing.get("timestamp")) == event.timestamp.isoformat()
                    and int(existing.get("sequence_number", -1)) == event.sequence_number
                    and existing.get("payload") == event.payload.model_dump()
                )
                if existing.get("status") != "PROCESSING" or not same_event:
                    return self._handle_duplicate(
                        event=event,
                        attempt_id=attempt_id,
                        receive_count=receive_count,
                        now_iso=now_iso,
                        ingested_at_iso=ingested_at.isoformat(),
                        latency_ms=latency_ms,
                        is_delayed=is_delayed,
                        delay_seconds=delay_seconds,
                        clock_skew_seconds=clock_skew_seconds,
                        window_status=window_status,
                        window_seconds=window_seconds,
                        owner_user_id=owner_user_id,
                    )
                logger.info(
                    "Resuming incomplete event processing",
                    extra={"event_id": event.event_id, "device_id": event.device_id},
                )
            else:
                raise

        if inserted and simulate_crash_after_commit:
            self._record_attempt(event.event_id, attempt_id, receive_count, "CRASHED_AFTER_COMMIT", now_iso, latency_ms, owner_user_id)
            raise RuntimeError("Simulated worker crash after DynamoDB commit (before SQS delete)")

        # 4. Reconcile sequence & update device state safely
        anomalies: List[str] = []
        if is_delayed:
            anomalies.append("DELAYED")
        if window_status == "EXPIRED_WINDOW":
            anomalies.append("WINDOW_EXPIRED")
        if clock_skew_seconds > 5.0:
            anomalies.append("CLOCK_SKEW")

        seq_outcome, missing_found, filled_gap, open_gaps_count = self._reconcile_device_state(
            event=event,
            now_iso=now_iso,
            ingested_at_iso=ingested_at.isoformat(),
            is_delayed=is_delayed,
            window_status=window_status,
        )
        if owner_user_id:
            self.repo.save_local_device(event.device_id)
        if seq_outcome != "IN_ORDER":
            anomalies.append(seq_outcome)
        if filled_gap:
            anomalies.append("GAP_FILLED")

        primary_outcome = "PROCESSED"
        if seq_outcome == "OUT_OF_ORDER":
            primary_outcome = "OUT_OF_ORDER"
        elif is_delayed:
            primary_outcome = "DELAYED"

        if window_status == "EXPIRED_WINDOW":
            reconciliation_status = "EXPIRED_WINDOW"
        elif filled_gap:
            reconciliation_status = "GAP_FILLED"
        elif seq_outcome == "GAP_DETECTED":
            reconciliation_status = "GAP_OPEN"
        elif is_delayed or seq_outcome == "OUT_OF_ORDER":
            reconciliation_status = "RECONCILED_LATE"
        else:
            reconciliation_status = "RECONCILED"

        # Update event record with final reconciliation outcome
        self.repo.events_table.update_item(
            Key={"event_id": event.event_id},
            UpdateExpression=(
                "SET #status = :status, reconciliation_outcome = :ro, reconciliation_status = :rs, "
                "anomalies = :an, filled_gap = :fg, open_gaps_after = :og"
            ),
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues=to_ddb(
                {
                    ":status": primary_outcome,
                    ":ro": primary_outcome,
                    ":rs": reconciliation_status,
                    ":an": anomalies,
                    ":fg": filled_gap,
                    ":og": open_gaps_count,
                }
            ),
        )

        self._record_attempt(event.event_id, attempt_id, receive_count, primary_outcome, now_iso, latency_ms, owner_user_id)
        self._record_reconciliation(
            event=event,
            outcome=primary_outcome,
            reconciliation_status=reconciliation_status,
            anomalies=anomalies,
            is_delayed=is_delayed,
            delay_seconds=delay_seconds,
            clock_skew_seconds=clock_skew_seconds,
            window_status=window_status,
            window_seconds=window_seconds,
            ingested_at_iso=ingested_at.isoformat(),
            reconciled_at=now_iso,
            missing_sequences=missing_found,
            filled_gap=filled_gap,
            open_gaps_after=open_gaps_count,
            owner_user_id=owner_user_id,
        )

        if filled_gap:
            self.repo.record_audit_log(
                category="RECONCILIATION",
                action="SEQUENCE_GAP_FILLED",
                message=f"Late event {event.event_id} filled sequence gap {event.sequence_number} on {event.device_id}",
                event_id=event.event_id,
                device_id=event.device_id,
                details={
                    "sequence_number": event.sequence_number,
                    "delay_seconds": round(delay_seconds, 2),
                    "window_status": window_status,
                    "open_gaps_remaining": open_gaps_count,
                    "user_id": owner_user_id,
                },
            )

        if window_status == "EXPIRED_WINDOW":
            self.repo.record_audit_log(
                category="RECONCILIATION",
                action="LATE_EVENT_OUTSIDE_WINDOW",
                message=(
                    f"Event {event.event_id} arrived {round(delay_seconds, 2)}s late "
                    f"(window {window_seconds}s) and was preserved"
                ),
                event_id=event.event_id,
                device_id=event.device_id,
                details={
                    "delay_seconds": round(delay_seconds, 2),
                    "reconciliation_window_seconds": window_seconds,
                    "event_timestamp": event.timestamp.isoformat(),
                    "ingested_at": ingested_at.isoformat(),
                    "user_id": owner_user_id,
                },
            )

        if seq_outcome in ("GAP_DETECTED", "OUT_OF_ORDER"):
            self.sns.publish_alert(
                alert_type="RECONCILIATION_ANOMALY",
                subject=f"Sequence anomaly ({seq_outcome}) on {event.device_id}",
                message=f"Device {event.device_id} seq={event.sequence_number} triggered {seq_outcome}",
                details={
                    "event_id": event.event_id,
                    "missing_sequences": missing_found,
                    "filled_gap": filled_gap,
                    "window_status": window_status,
                },
                dedupe_key=f"{seq_outcome}:{event.device_id}",
                owner_user_id=owner_user_id,
            )

        if owner_user_id:
            category = "reconciliation_warning" if seq_outcome in ("GAP_DETECTED", "OUT_OF_ORDER") else "event_completed"
            dispatch_user_alert(
                self.repo,
                self.settings,
                owner_user_id,
                category,
                f"Event {primary_outcome} on {event.device_id}",
                f"Event {event.event_id} completed with outcome {primary_outcome}.",
                event_id=event.event_id,
            )
            self._evaluate_user_alert_rules(owner_user_id, event, delay_seconds)

        return {
            "event_id": event.event_id,
            "device_id": event.device_id,
            "outcome": primary_outcome,
            "reconciliation_status": reconciliation_status,
            "window_status": window_status,
            "anomalies": anomalies,
            "missing_sequences": missing_found,
            "filled_gap": filled_gap,
            "open_gaps_after": open_gaps_count,
            "delay_seconds": round(delay_seconds, 2),
            "latency_ms": round(latency_ms, 2),
        }

    def _evaluate_user_alert_rules(
        self, owner_user_id: str, event: EventEnvelope, delay_seconds: float
    ) -> None:
        user = self.repo.get_user_by_id(owner_user_id)
        if not user:
            return
        rules = list(user.get("alert_rules") or [])
        if not rules:
            return
        hits = evaluate_rules(
            rules,
            event.payload.model_dump(),
            event.device_id,
            delay_seconds,
        )
        if not hits:
            return
        self.repo.update_user(user["email"], alert_rules=rules)
        for hit in hits:
            self.repo.record_audit_log(
                category="ALERT_RULE",
                action="ALERT_RULE_TRIGGERED",
                message=hit["message"],
                event_id=event.event_id,
                device_id=event.device_id,
                details={**hit, "user_id": owner_user_id},
            )
            dispatch_user_alert(
                self.repo,
                self.settings,
                owner_user_id,
                "reconciliation_warning",
                hit["subject"],
                hit["message"],
                event_id=event.event_id,
            )
            if hit["severity"] in ("WARNING", "CRITICAL"):
                self.sns.publish_alert(
                    alert_type=f"RULE_{hit['severity']}",
                    subject=hit["subject"],
                    message=hit["message"],
                    details=hit,
                    dedupe_key=f"rule:{hit['rule_id']}:{event.device_id}",
                    owner_user_id=owner_user_id,
                )

    def _handle_duplicate(
        self,
        event: EventEnvelope,
        attempt_id: str,
        receive_count: int,
        now_iso: str,
        ingested_at_iso: str,
        latency_ms: float,
        is_delayed: bool,
        delay_seconds: float,
        clock_skew_seconds: float,
        window_status: str,
        window_seconds: int,
        owner_user_id: Optional[str],
    ) -> Dict[str, Any]:
        """Handle duplicate delivery idempotently without overwriting the original event."""
        original = self.repo.get_event(event.event_id)
        incoming_payload = event.payload.model_dump()
        original_payload = (original or {}).get("payload")
        payload_changed = original_payload is not None and original_payload != incoming_payload

        # Atomically increment duplicate counter on the original event record only.
        dup_resp = self.repo.events_table.update_item(
            Key={"event_id": event.event_id},
            UpdateExpression="SET last_duplicate_at = :ts ADD duplicate_count :one",
            ExpressionAttributeValues=to_ddb({":ts": now_iso, ":one": 1}),
            ReturnValues="UPDATED_NEW",
        )
        duplicate_number = int(dup_resp.get("Attributes", {}).get("duplicate_count", 1))

        # Best-effort atomic increment on device state duplicate counter (without altering sequence/payload).
        try:
            self.repo.device_table.update_item(
                Key={"device_id": event.device_id},
                UpdateExpression="ADD duplicate_count :one",
                ConditionExpression="attribute_exists(device_id)",
                ExpressionAttributeValues=to_ddb({":one": 1}),
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

        metadata = event.metadata or {}
        self._record_attempt(
            event.event_id,
            attempt_id,
            receive_count,
            "DUPLICATE",
            now_iso,
            latency_ms,
            owner_user_id,
            extra={"duplicate_number": duplicate_number, "payload_changed": payload_changed},
        )
        self._record_reconciliation(
            event=event,
            outcome="DUPLICATE",
            reconciliation_status="DUPLICATE_IGNORED",
            anomalies=["DUPLICATE"],
            is_delayed=is_delayed,
            delay_seconds=delay_seconds,
            clock_skew_seconds=clock_skew_seconds,
            window_status=window_status,
            window_seconds=window_seconds,
            ingested_at_iso=ingested_at_iso,
            reconciled_at=now_iso,
            duplicate_number=duplicate_number,
            payload_changed=payload_changed,
            owner_user_id=owner_user_id,
        )
        self.repo.record_audit_log(
            category="RECONCILIATION",
            action="DUPLICATE_DETECTED",
            message=(
                f"Duplicate #{duplicate_number} ignored for event {event.event_id}"
                + (" (payload drift prevented)" if payload_changed else "")
            ),
            event_id=event.event_id,
            device_id=event.device_id,
            details={
                "duplicate_number": duplicate_number,
                "receive_count": receive_count,
                "payload_changed": payload_changed,
                "source": metadata.get("source", "edge"),
                "client_id": metadata.get("client_id"),
                "event_timestamp": event.timestamp.isoformat(),
                "ingested_at": ingested_at_iso,
                "user_id": owner_user_id,
            },
        )
        return {
            "event_id": event.event_id,
            "device_id": event.device_id,
            "outcome": "DUPLICATE",
            "reconciliation_status": "DUPLICATE_IGNORED",
            "duplicate_number": duplicate_number,
            "payload_changed": payload_changed,
            "anomalies": ["DUPLICATE"],
            "latency_ms": round(latency_ms, 2),
        }

    def _reconcile_device_state(
        self,
        event: EventEnvelope,
        now_iso: str,
        ingested_at_iso: Optional[str] = None,
        is_delayed: bool = False,
        window_status: str = "ON_TIME",
    ) -> tuple[str, List[int], bool, int]:
        seq = event.sequence_number
        window_seconds = max(self.settings.delay_threshold_seconds, self.settings.reconciliation_window_seconds)

        for _ in range(5):
            current = self.repo.get_device(event.device_id)
            if not current:
                initial_missing = list(range(1, min(seq, 101)))
                seq_outcome = "IN_ORDER" if seq == 1 else "GAP_DETECTED"
                reconciliation_status = (
                    "GAP_OPEN" if initial_missing else ("RECONCILED_LATE" if is_delayed else "HEALTHY")
                )
                new_state = to_ddb(
                    {
                        "device_id": event.device_id,
                        "last_sequence": seq,
                        "last_event_id": event.event_id,
                        "last_event_timestamp": event.timestamp.isoformat(),
                        "last_event_ingested_at": ingested_at_iso or now_iso,
                        "last_activity": now_iso,
                        "latest_payload": event.payload.model_dump(),
                        "missing_sequences": initial_missing,
                        "open_gaps_count": len(initial_missing),
                        "total_events": 1,
                        "duplicate_count": 0,
                        "delayed_events_count": 1 if is_delayed else 0,
                        "out_of_order_count": 0,
                        "gaps_detected_count": 1 if initial_missing else 0,
                        "gaps_filled_count": 0,
                        "reconciliation_status": reconciliation_status,
                        "reconciliation_window_seconds": window_seconds,
                    }
                )
                try:
                    self.repo.device_table.put_item(
                        Item=new_state,
                        ConditionExpression="attribute_not_exists(device_id)",
                    )
                    return seq_outcome, initial_missing, False, len(initial_missing)
                except ClientError as exc:
                    if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                        raise
                    continue

            last_seq = int(current.get("last_sequence", 0))
            existing_missing = [int(x) for x in current.get("missing_sequences", [])]
            filled_gap = seq in existing_missing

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
            open_gaps_count = len(merged_missing)

            if open_gaps_count > 0:
                device_recon_status = "GAP_OPEN"
            elif window_status == "EXPIRED_WINDOW" or is_delayed or seq_outcome == "OUT_OF_ORDER" or filled_gap:
                device_recon_status = "RECONCILED_LATE"
            else:
                device_recon_status = "HEALTHY"

            delayed_inc = 1 if is_delayed else 0
            ooo_inc = 1 if seq_outcome == "OUT_OF_ORDER" else 0
            gap_det_inc = 1 if seq_outcome == "GAP_DETECTED" else 0
            gap_fill_inc = 1 if filled_gap else 0

            if seq > last_seq:
                try:
                    self.repo.device_table.update_item(
                        Key={"device_id": event.device_id},
                        UpdateExpression=(
                            "SET last_sequence = :seq, last_event_id = :eid, "
                            "last_event_timestamp = :ets, last_event_ingested_at = :ing, "
                            "last_activity = :act, latest_payload = :pay, "
                            "missing_sequences = :miss, open_gaps_count = :og, "
                            "reconciliation_status = :rs, reconciliation_window_seconds = :ws "
                            "ADD total_events :one, delayed_events_count :di, "
                            "out_of_order_count :oi, gaps_detected_count :gdi, gaps_filled_count :gfi"
                        ),
                        ConditionExpression="last_sequence = :expected_last",
                        ExpressionAttributeValues=to_ddb(
                            {
                                ":seq": seq,
                                ":expected_last": last_seq,
                                ":eid": event.event_id,
                                ":ets": event.timestamp.isoformat(),
                                ":ing": ingested_at_iso or now_iso,
                                ":act": now_iso,
                                ":pay": event.payload.model_dump(),
                                ":miss": merged_missing,
                                ":og": open_gaps_count,
                                ":rs": device_recon_status,
                                ":ws": window_seconds,
                                ":one": 1,
                                ":di": delayed_inc,
                                ":oi": ooo_inc,
                                ":gdi": gap_det_inc,
                                ":gfi": gap_fill_inc,
                            }
                        ),
                    )
                    return seq_outcome, new_missing, filled_gap, open_gaps_count
                except ClientError as exc:
                    if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                        continue
                    raise
            else:
                # Out-of-order: only update missing_sequences & counters, NEVER overwrite last_sequence/latest_payload
                try:
                    self.repo.device_table.update_item(
                        Key={"device_id": event.device_id},
                        UpdateExpression=(
                            "SET missing_sequences = :miss, open_gaps_count = :og, "
                            "reconciliation_status = :rs, reconciliation_window_seconds = :ws "
                            "ADD total_events :one, delayed_events_count :di, "
                            "out_of_order_count :oi, gaps_filled_count :gfi"
                        ),
                        ConditionExpression="last_sequence = :expected_last",
                        ExpressionAttributeValues=to_ddb(
                            {
                                ":expected_last": last_seq,
                                ":miss": merged_missing,
                                ":og": open_gaps_count,
                                ":rs": device_recon_status,
                                ":ws": window_seconds,
                                ":one": 1,
                                ":di": delayed_inc,
                                ":oi": ooo_inc,
                                ":gfi": gap_fill_inc,
                            }
                        ),
                    )
                    return seq_outcome, new_missing, filled_gap, open_gaps_count
                except ClientError as exc:
                    if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                        continue
                    raise

        # Final fallback if contention persisted across all retries
        raise RuntimeError(f"Could not reconcile device state for {event.device_id} due to contention")

    def _record_attempt(
        self,
        event_id: str,
        attempt_id: str,
        receive_count: int,
        status: str,
        attempted_at: str,
        latency_ms: float,
        owner_user_id: Optional[str] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        item = {
            "event_id": event_id,
            "owner_user_id": owner_user_id,
            "attempt_id": attempt_id,
            "receive_count": receive_count,
            "status": status,
            "attempted_at": attempted_at,
            "latency_ms": round(latency_ms, 2),
        }
        if extra:
            item.update(extra)
        self.repo.attempts_table.put_item(Item=to_ddb(item))

    def _record_reconciliation(
        self,
        event: EventEnvelope,
        outcome: str,
        reconciliation_status: str,
        anomalies: List[str],
        is_delayed: bool,
        delay_seconds: float,
        clock_skew_seconds: float,
        window_status: str,
        window_seconds: int,
        ingested_at_iso: str,
        reconciled_at: str,
        missing_sequences: Optional[List[int]] = None,
        filled_gap: bool = False,
        open_gaps_after: int = 0,
        duplicate_number: Optional[int] = None,
        payload_changed: Optional[bool] = None,
        owner_user_id: Optional[str] = None,
    ) -> None:
        item: Dict[str, Any] = {
            "reconciliation_id": f"rec-{uuid.uuid4()}",
            "event_id": event.event_id,
            "owner_user_id": owner_user_id,
            "device_id": event.device_id,
            "sequence_number": event.sequence_number,
            "outcome": outcome,
            "reconciliation_status": reconciliation_status,
            "anomalies": anomalies,
            "event_timestamp": event.timestamp.isoformat(),
            "ingested_at": ingested_at_iso,
            "is_delayed": is_delayed,
            "delay_seconds": round(delay_seconds, 2),
            "clock_skew_seconds": clock_skew_seconds,
            "reconciliation_window_seconds": window_seconds,
            "window_status": window_status,
            "missing_sequences": missing_sequences or [],
            "filled_gap": filled_gap,
            "open_gaps_after": open_gaps_after,
            "reconciled_at": datetime.now(timezone.utc).isoformat(),
            "worker_started_at": reconciled_at,
        }
        if duplicate_number is not None:
            item["duplicate_number"] = duplicate_number
        if payload_changed is not None:
            item["payload_changed"] = payload_changed
        self.repo.reconciliations_table.put_item(Item=to_ddb(item))
