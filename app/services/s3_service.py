import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from botocore.exceptions import ClientError

from app.config import Settings
from app.services.aws_clients import AWSClientBundle


class S3ArchiveService:
    """Handles deterministic S3 archival for raw, rejected, failed events and benchmark reports."""

    def __init__(self, clients: AWSClientBundle, settings: Settings) -> None:
        self.s3 = clients.s3
        self.bucket = settings.s3_bucket_name

    def _put_json(self, key: str, data: Dict[str, Any], **conditions: str) -> str:
        self.s3.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=json.dumps(data, default=str).encode("utf-8"),
            ContentType="application/json",
            **conditions,
        )
        return f"s3://{self.bucket}/{key}"

    def archive_raw_event(self, device_id: str, event_id: str, event_data: Dict[str, Any]) -> str:
        key = f"raw/{device_id}/{event_id}.json"
        # A retry after an interrupted finalization may find the original already archived.
        try:
            return self._put_json(key, event_data, IfNoneMatch="*")
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in {"PreconditionFailed", "412"}:
                raise
            return f"s3://{self.bucket}/{key}"

    def archive_rejected_event(
        self, rejection_id: str, raw_payload: Any, reason: str
    ) -> str:
        date_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        key = f"rejected/{date_prefix}/{rejection_id}.json"
        return self._put_json(
            key,
            {
                "rejection_id": rejection_id,
                "rejected_at": datetime.now(timezone.utc).isoformat(),
                "reason": reason,
                "raw_payload": raw_payload,
            },
        )

    def archive_failed_event(
        self, event_id: str, payload: Dict[str, Any], error: str
    ) -> str:
        key = f"failed/{event_id}.json"
        return self._put_json(
            key,
            {
                "event_id": event_id,
                "failed_at": datetime.now(timezone.utc).isoformat(),
                "error": error,
                "payload": payload,
            },
        )

    def export_benchmark_report(self, report_name: str, report_data: Dict[str, Any]) -> str:
        key = f"benchmarks/{report_name}.json"
        return self._put_json(key, report_data)

    def list_reports(self, prefix: str = "benchmarks/") -> List[Dict[str, Any]]:
        resp = self.s3.list_objects_v2(Bucket=self.bucket, Prefix=prefix)
        items = []
        for obj in resp.get("Contents", []):
            items.append(
                {
                    "key": obj["Key"],
                    "size": obj["Size"],
                    "last_modified": obj["LastModified"].isoformat(),
                }
            )
        return items

    def get_json(self, key: str) -> Optional[Dict[str, Any]]:
        try:
            resp = self.s3.get_object(Bucket=self.bucket, Key=key)
            return json.loads(resp["Body"].read().decode("utf-8"))
        except Exception:
            return None
