from urllib.parse import urlsplit
import os
from dataclasses import dataclass, field
from typing import List, Optional
from dotenv import load_dotenv

load_dotenv()

def _is_safe_local_endpoint(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme == "http" and parts.hostname in {"127.0.0.1", "localhost", "moto", "localstack"} and parts.username is None and parts.port != 0
    except ValueError:
        return False


@dataclass
class Settings:
    """Central application configuration separating local and cloud modes."""

    app_env: str = os.getenv("APP_ENV", "local").lower()
    flask_env: str = os.getenv("FLASK_ENV", "development")
    secret_key: str = os.getenv("SECRET_KEY", "local-dev-secret-change-in-production")
    session_cookie_secure: Optional[bool] = (
        None
        if os.getenv("SESSION_COOKIE_SECURE", "").strip() == ""
        else os.getenv("SESSION_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes")
    )
    log_level: str = os.getenv("LOG_LEVEL", "INFO").upper()
    max_content_length: int = int(os.getenv("MAX_CONTENT_LENGTH", str(1024 * 1024)))

    openweather_api_key: str = field(default_factory=lambda: os.getenv("OPENWEATHER_API_KEY", ""), repr=False)

    # API Security
    edge_api_keys: List[str] = field(
        default_factory=lambda: [
            k.strip()
            for k in os.getenv("EDGE_API_KEYS", "relaygrid-edge-key-01,relaygrid-edge-key-02").split(",")
            if k.strip()
        ]
    )
    admin_api_key: str = os.getenv("ADMIN_API_KEY", "relaygrid-admin-key-local")
    admin_email: str = os.getenv("ADMIN_EMAIL", "")

    # AWS / Moto Configuration
    aws_region: str = os.getenv("AWS_REGION", "us-east-1")
    aws_access_key_id: Optional[str] = os.getenv("AWS_ACCESS_KEY_ID")
    aws_secret_access_key: Optional[str] = os.getenv("AWS_SECRET_ACCESS_KEY")
    aws_endpoint_url: Optional[str] = os.getenv("AWS_ENDPOINT_URL") or None

    # Resource Names
    sqs_queue_name: str = os.getenv("SQS_QUEUE_NAME", "relaygrid-events-queue")
    sqs_dlq_name: str = os.getenv("SQS_DLQ_NAME", "relaygrid-events-dlq")
    s3_bucket_name: str = os.getenv("S3_BUCKET_NAME", "relaygrid-archive")
    sns_topic_arn: Optional[str] = os.getenv("SNS_TOPIC_ARN") or None
    sns_topic_name: str = os.getenv("SNS_TOPIC_NAME", "relaygrid-alerts")
    sns_alert_queue_name: str = os.getenv("SNS_ALERT_QUEUE_NAME", "relaygrid-alerts-inbox")

    ddb_events_table: str = os.getenv("DDB_EVENTS_TABLE", "relaygrid-events")
    ddb_device_state_table: str = os.getenv("DDB_DEVICE_STATE_TABLE", "relaygrid-device-state")
    ddb_attempts_table: str = os.getenv("DDB_ATTEMPTS_TABLE", "relaygrid-processing-attempts")
    ddb_reconciliations_table: str = os.getenv("DDB_RECONCILIATIONS_TABLE", "relaygrid-reconciliations")
    ddb_audit_table: str = os.getenv("DDB_AUDIT_TABLE", "relaygrid-audit-logs")
    local_accounts_db: Optional[str] = os.getenv("RELAYGRID_LOCAL_ACCOUNTS_DB")
    ddb_users_table: str = os.getenv("DDB_USERS_TABLE", "relaygrid-users")
    ddb_notifications_table: str = os.getenv("DDB_NOTIFICATIONS_TABLE", "relaygrid-notifications")

    # Optional outbound email used by account recovery.
    smtp_host: Optional[str] = os.getenv("SMTP_HOST") or None
    smtp_port: int = int(os.getenv("SMTP_PORT", "587"))
    smtp_username: Optional[str] = os.getenv("SMTP_USERNAME") or None
    smtp_password: Optional[str] = os.getenv("SMTP_PASSWORD") or None
    smtp_sender: Optional[str] = os.getenv("SMTP_SENDER") or None
    support_email: Optional[str] = os.getenv("SUPPORT_EMAIL") or None

    # Worker & Reconciliation Tuning
    delay_threshold_seconds: int = int(os.getenv("DELAY_THRESHOLD_SECONDS", "30"))
    reconciliation_window_seconds: int = int(os.getenv("RECONCILIATION_WINDOW_SECONDS", "300"))
    max_event_payload_bytes: int = int(os.getenv("MAX_EVENT_PAYLOAD_BYTES", "65536"))
    worker_poll_wait_seconds: int = int(os.getenv("WORKER_POLL_WAIT_SECONDS", "5"))
    worker_batch_size: int = int(os.getenv("WORKER_BATCH_SIZE", "10"))
    worker_poll_interval_seconds: float = float(os.getenv("WORKER_POLL_INTERVAL_SECONDS", "0.5"))
    sns_throttle_seconds: int = int(os.getenv("SNS_THROTTLE_SECONDS", "60"))

    api_host: str = os.getenv("API_HOST", "127.0.0.1")
    api_port: int = int(os.getenv("API_PORT", "8000"))

    @property
    def is_local(self) -> bool:
        return self.app_env == "local"

    def validate_safety(self) -> None:
        """Prevent accidental calls to real AWS in local mode or dummy creds in cloud mode."""
        if self.is_local:
            if not self.aws_endpoint_url:
                raise RuntimeError(
                    "SAFETY GUARD: APP_ENV=local requires AWS_ENDPOINT_URL to point to a local emulator."
                )
            if not _is_safe_local_endpoint(self.aws_endpoint_url):
                raise RuntimeError(
                    f"SAFETY GUARD: Unsafe local endpoint URL '{self.aws_endpoint_url}'."
                )
            if self.aws_access_key_id not in ("test", "mock", "local", "dummy", None):
                raise RuntimeError(
                    "SAFETY GUARD: Non-dummy AWS_ACCESS_KEY_ID detected in local mode."
                )
        else:
            if self.aws_access_key_id == "test" or self.aws_secret_access_key == "test":
                raise RuntimeError(
                    "SAFETY GUARD: Dummy credentials cannot be used when APP_ENV != local."
                )
            if self.secret_key == "local-dev-secret-change-in-production" or self.admin_api_key == "relaygrid-admin-key-local":
                raise RuntimeError(
                    "SAFETY GUARD: Cloud mode requires custom SECRET_KEY and ADMIN_API_KEY values."
                )
            if any(k in ("relaygrid-edge-key-01", "relaygrid-edge-key-02") for k in self.edge_api_keys):
                raise  RuntimeError("SAFETY GUARD: Cloud mode cannot use default EDGE_API_KEYS.")


def get_settings() -> Settings:
    settings = Settings()
    settings.validate_safety()
    return settings
