import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.config import Settings
from app.services.aws_clients import AWSClientBundle

logger = logging.getLogger(__name__)


class SNSAlertService:
    """Publishes operational alerts to SNS with per-key throttling/deduplication."""

    def __init__(self, clients: AWSClientBundle, settings: Settings) -> None:
        self.sns = clients.sns
        self.settings = settings
        self.throttle_seconds = settings.sns_throttle_seconds
        self._last_sent: Dict[str, float] = {}
        self._topic_arn: Optional[str] = settings.sns_topic_arn

    def get_topic_arn(self) -> str:
        if self._topic_arn:
            return self._topic_arn
        resp = self.sns.create_topic(Name=self.settings.sns_topic_name)
        self._topic_arn = resp["TopicArn"]
        return self._topic_arn

    def publish_alert(
        self,
        alert_type: str,
        subject: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
        dedupe_key: Optional[str] = None,
        owner_user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        key = dedupe_key or f"{alert_type}:{subject}"
        now = time.monotonic()
        last = self._last_sent.get(key)
        if last is not None and (now - last) < self.throttle_seconds:
            return {"published": False, "throttled": True, "dedupe_key": key}

        now_iso = datetime.now(timezone.utc).isoformat()
        payload = {
            "alert_type": alert_type,
            "subject": subject,
            "message": message,
            "timestamp": now_iso,
            "details": details or {},
        }
        email_lines = [
            "APEX EventHub Alert",
            "-------------------",
            f"Summary : {subject}",
            f"Type    : {alert_type}",
            f"Time    : {now_iso}",
            "",
            message,
        ]
        if details:
            email_lines.append("")
            email_lines.append("Details:")
            for k, v in details.items():
                if k in ("subject", "message"):
                    continue
                email_lines.append(f"  - {k}: {v}")
        email_body = "\n".join(email_lines)
        json_payload = json.dumps(payload, ensure_ascii=False)
        sns_message = json.dumps(
            {
                "default": json_payload,
                "sqs": json_payload,
                "email": email_body,
            },
            ensure_ascii=False,
        )
        topic_arn = self.get_topic_arn()
        publish_kwargs: Dict[str, Any] = {
            "TopicArn": topic_arn,
            "Subject": subject[:100],
            "MessageStructure": "json",
            "Message": sns_message,
        }
        if owner_user_id:
            publish_kwargs["MessageAttributes"] = {
                "owner_user_id": {"DataType": "String", "StringValue": owner_user_id}
            }
        resp = self.sns.publish(**publish_kwargs)
        self._last_sent[key] = now
        logger.warning("SNS alert published: %s", subject, extra={"outcome": alert_type})
        return {
            "published": True,
            "throttled": False,
            "message_id": resp.get("MessageId"),
            "topic_arn": topic_arn,
        }
