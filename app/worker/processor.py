import json
import logging
import signal
import time
from typing import Any, Dict, Optional

from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.reconciliation.engine import PayloadValidationError, ReconciliationEngine
from app.services.aws_clients import AWSClientBundle
from app.services.ddb_service import DynamoDBRepository
from app.services.s3_service import S3ArchiveService
from app.services.sns_service import SNSAlertService

logger = logging.getLogger(__name__)


class SQSWorker:
    """Long-polling SQS worker that invokes ReconciliationEngine and deletes only on durable commit."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self.clients = AWSClientBundle(self.settings)
        self.repo = DynamoDBRepository(self.clients, self.settings)
        self.s3 = S3ArchiveService(self.clients, self.settings)
        self.sns = SNSAlertService(self.clients, self.settings)
        self.engine = ReconciliationEngine(self.repo, self.s3, self.sns, self.settings)
        self._running = True
        self._queue_url: Optional[str] = None
        self._dlq_url: Optional[str] = None

    def get_queue_url(self) -> str:
        if not self._queue_url:
            self._queue_url = self.clients.sqs.get_queue_url(
                QueueName=self.settings.sqs_queue_name
            )["QueueUrl"]
        return self._queue_url

    def get_dlq_url(self) -> str:
        if not self._dlq_url:
            self._dlq_url = self.clients.sqs.get_queue_url(
                QueueName=self.settings.sqs_dlq_name
            )["QueueUrl"]
        return self._dlq_url

    def poll_once(self) -> int:
        """Poll up to worker_batch_size messages and process them. Returns count processed."""
        queue_url = self.get_queue_url()
        resp = self.clients.sqs.receive_message(
            QueueUrl=queue_url,
            MaxNumberOfMessages=self.settings.worker_batch_size,
            WaitTimeSeconds=self.settings.worker_poll_wait_seconds,
            AttributeNames=["ApproximateReceiveCount"],
        )
        messages = resp.get("Messages", [])
        processed = 0

        for msg in messages:
            receipt = msg["ReceiptHandle"]
            receive_count = int(msg.get("Attributes", {}).get("ApproximateReceiveCount", "1"))
            body_dict: Dict[str, Any] = {}
            try:
                decoded = json.loads(msg["Body"])
                if not isinstance(decoded, dict):
                    raise ValueError("SQS event must be a JSON object")
                body_dict = decoded
                result = self.engine.process_event(body_dict, receive_count=receive_count)
                # Delete ONLY after durable DynamoDB + S3 operations succeed
                self.clients.sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=receipt)
                processed += 1
                metadata = body_dict.get("metadata")
                owner_user_id = metadata.get("_owner_user_id") if isinstance(metadata, dict) else None
                if owner_user_id and result.get("outcome") == "DUPLICATE":
                    self.repo.record_notification(
                        owner_user_id,
                        "event_completed",
                        f"Duplicate event {result['event_id']} was safely ignored.",
                        event_id=result["event_id"],
                    )
                logger.info(
                    "Processed event %s -> %s",
                    result["event_id"],
                    result["outcome"],
                    extra={
                        "event_id": result["event_id"],
                        "device_id": result["device_id"],
                        "outcome": result["outcome"],
                        "latency_ms": result["latency_ms"],
                    },
                )
            except Exception as exc:
                event_id = body_dict.get("event_id", msg.get("MessageId", "unknown"))
                logger.exception("Failed processing SQS message %s: %s", event_id, exc)
                try:
                    self.s3.archive_failed_event(event_id, body_dict or {"raw": msg["Body"]}, str(exc))
                except Exception:
                    logger.exception("Failed to archive failed event %s", event_id)
                metadata = body_dict.get("metadata")
                owner_user_id = metadata.get("_owner_user_id") if isinstance(metadata, dict) else None
                if owner_user_id:
                    self.repo.record_notification(
                        owner_user_id,
                        "event_failed",
                        f"Event {event_id} failed processing and will be retried or moved to the DLQ.",
                        event_id=event_id,
                    )
                self.repo.record_audit_log(
                    category="WORKER_ERROR",
                    action="PROCESSING_FAILED",
                    message=str(exc),
                    event_id=event_id,
                    details={
                        "receive_count": receive_count,
                        **(
                            {"failure_class": exc.failure_report.get("failure_class"), "errors": exc.failure_report.get("errors")}
                            if isinstance(exc, PayloadValidationError)
                            else {}
                        ),
                    },
                )
                if receive_count >= 2:
                    self.sns.publish_alert(
                        alert_type="PROCESSING_FAILURE",
                        subject=f"Repeated processing failure for {event_id}",
                        message=str(exc),
                        details={"event_id": event_id, "receive_count": receive_count},
                        dedupe_key=f"fail:{event_id}",
                    )
                # Do NOT delete message: let SQS redeliver or move to DLQ after maxReceiveCount

        self._check_dlq_alert()
        return processed

    def _check_dlq_alert(self) -> None:
        try:
            dlq_url = self.get_dlq_url()
            attrs = self.clients.sqs.get_queue_attributes(
                QueueUrl=dlq_url, AttributeNames=["ApproximateNumberOfMessages"]
            ).get("Attributes", {})
            dlq_count = int(attrs.get("ApproximateNumberOfMessages", "0"))
            if dlq_count > 0:
                self.sns.publish_alert(
                    alert_type="DLQ_NON_EMPTY",
                    subject=f"DLQ contains {dlq_count} failed message(s)",
                    message=f"Dead Letter Queue {self.settings.sqs_dlq_name} has {dlq_count} message(s).",
                    details={"dlq_count": dlq_count},
                    dedupe_key="dlq:non_empty",
                )
        except Exception:
            logger.exception("Failed to check DLQ alerts")

    def run_forever(self) -> None:
        def _stop(signum, frame):
            self._running = False

        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)
        logger.info("RelayGrid SQS Worker started")
        while self._running:
            try:
                self.poll_once()
            except Exception as exc:
                logger.exception("Worker poll loop error: %s", exc)
            time.sleep(self.settings.worker_poll_interval_seconds)


if __name__ == "__main__":
    settings = get_settings()
    configure_logging(settings.log_level)
    SQSWorker(settings).run_forever()
