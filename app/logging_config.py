import json
import logging
import sys
from datetime import datetime, timezone
from flask import has_request_context, g


class JsonFormatter(logging.Formatter):
    """Structured JSON log formatter with UTC timestamps and request_id correlation."""

    def format(self, record: logging.LogRecord) -> str:
        log_entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if has_request_context() and hasattr(g, "request_id"):
            log_entry["request_id"] = g.request_id

        # Include extra structured fields if passed
        for key in ("event_id", "device_id", "outcome", "status_code", "latency_ms"):
            if hasattr(record, key):
                log_entry[key] = getattr(record, key)

        if record.exc_info:
            log_entry["exception"] = self.formatException(record.exc_info)

        return json.dumps(log_entry)


def configure_logging(level: str = "INFO") -> None:
    # OpenWeather uses a query-string credential. Do not log HTTP request URLs.
    logging.getLogger("urllib3.connectionpool").setLevel(logging.WARNING)
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.handlers = [handler]
