"""Strict JSON Schema validation and failure classification for APEX EventHub events."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from jsonschema import Draft202012Validator, FormatChecker
from pydantic import ValidationError

from app.schemas.events import SUPPORTED_SCHEMA_VERSIONS, EventEnvelope

ISO_TZ_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)

EVENT_ENVELOPE_JSON_SCHEMA: Dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "APEX EventHub EventEnvelope v1.0",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "event_id",
        "device_id",
        "timestamp",
        "sequence_number",
        "payload",
    ],
    "properties": {
        "schema_version": {
            "type": "string",
            "enum": sorted(SUPPORTED_SCHEMA_VERSIONS),
        },
        "event_id": {
            "type": "string",
            "minLength": 8,
            "maxLength": 128,
        },
        "device_id": {
            "type": "string",
            "minLength": 2,
            "maxLength": 64,
            "pattern": "^[a-zA-Z0-9_-]+$",
        },
        "event_type": {
            "type": "string",
            "enum": ["telemetry", "heartbeat", "alert", "diagnostic"],
        },
        "timestamp": {
            "type": "string",
            "format": "date-time",
        },
        "sequence_number": {
            "type": "integer",
            "minimum": 1,
        },
        "payload": {
            "type": "object",
            "additionalProperties": False,
            "minProperties": 1,
            "properties": {
                "temperature_c": {"type": ["number", "null"], "minimum": -100.0, "maximum": 200.0},
                "humidity_pct": {"type": ["number", "null"], "minimum": 0.0, "maximum": 100.0},
                "pressure_hpa": {"type": ["number", "null"], "minimum": 300.0, "maximum": 1100.0},
                "battery_pct": {"type": ["number", "null"], "minimum": 0.0, "maximum": 100.0},
                "status": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
            },
        },
        "metadata": {
            "type": ["object", "null"],
        },
    },
}

_FORMAT_CHECKER = FormatChecker()


@_FORMAT_CHECKER.checks("date-time", ValueError)
def _check_iso_datetime_with_tz(value: object) -> bool:
    if not isinstance(value, str):
        return False
    if not ISO_TZ_RE.match(value):
        return False
    datetime.fromisoformat(value.replace("Z", "+00:00"))
    return True


_VALIDATOR = Draft202012Validator(EVENT_ENVELOPE_JSON_SCHEMA, format_checker=_FORMAT_CHECKER)

FAILURE_CLASSES = (
    "INVALID_JSON",
    "OVERSIZED_PAYLOAD",
    "UNSUPPORTED_SCHEMA_VERSION",
    "MISSING_FIELD",
    "INVALID_TIMESTAMP",
    "INVALID_TYPE",
    "UNEXPECTED_FIELD",
    "INVALID_VALUE_RANGE",
)


def classify_json_schema_error(err: Any) -> str:
    """Map a jsonschema ValidationError to a canonical failure class."""
    path = ".".join(str(p) for p in err.path)
    validator = err.validator

    if validator == "required":
        return "MISSING_FIELD"
    if validator == "additionalProperties":
        return "UNEXPECTED_FIELD"
    if path == "schema_version" and validator in ("enum", "const"):
        return "UNSUPPORTED_SCHEMA_VERSION"
    if path == "timestamp":
        if validator == "format":
            return "INVALID_TIMESTAMP"
        if validator == "type":
            return "INVALID_TIMESTAMP"
    if validator == "type":
        return "INVALID_TYPE"
    if validator in ("minimum", "maximum", "minLength", "maxLength", "minProperties", "pattern", "enum"):
        return "INVALID_VALUE_RANGE"
    return "INVALID_VALUE_RANGE"


def classify_pydantic_error(err: Dict[str, Any]) -> str:
    """Map a Pydantic error dict to a canonical failure class."""
    loc = ".".join(str(p) for p in err.get("loc", ()))
    err_type = str(err.get("type", ""))
    msg = str(err.get("msg", "")).lower()

    if err_type == "missing":
        return "MISSING_FIELD"
    if err_type == "extra_forbidden":
        return "UNEXPECTED_FIELD"
    if loc == "schema_version" and ("unsupported" in msg or "schema_version" in msg):
        return "UNSUPPORTED_SCHEMA_VERSION"
    if loc == "timestamp" or "timezone" in msg:
        return "INVALID_TIMESTAMP"
    if any(tok in err_type for tok in ("_type", "_parsing", "string_", "int_", "float_", "bool_", "dict_", "model_type")):
        if loc == "timestamp":
            return "INVALID_TIMESTAMP"
        return "INVALID_TYPE"
    return "INVALID_VALUE_RANGE"


def _primary_failure_class(categories: List[str]) -> str:
    """Choose the highest-signal primary failure class for reporting."""
    priority = [
        "INVALID_JSON",
        "OVERSIZED_PAYLOAD",
        "UNSUPPORTED_SCHEMA_VERSION",
        "INVALID_TIMESTAMP",
        "MISSING_FIELD",
        "INVALID_TYPE",
        "UNEXPECTED_FIELD",
        "INVALID_VALUE_RANGE",
    ]
    for candidate in priority:
        if candidate in categories:
            return candidate
    return categories[0] if categories else "INVALID_VALUE_RANGE"


def validate_json_schema(raw_body: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Run strict JSON Schema Draft 2020-12 validation and return structured errors."""
    errors: List[Dict[str, Any]] = []
    for err in sorted(_VALIDATOR.iter_errors(raw_body), key=lambda e: list(map(str, e.path))):
        category = classify_json_schema_error(err)
        errors.append(
            {
                "validator": "json_schema",
                "category": category,
                "field": ".".join(str(p) for p in err.path) or "$root",
                "rule": err.validator,
                "message": err.message,
            }
        )
    return errors


def validate_event_payload(
    raw_body: Dict[str, Any],
    max_payload_bytes: Optional[int] = None,
    raw_size_bytes: Optional[int] = None,
) -> Tuple[Optional[EventEnvelope], Optional[Dict[str, Any]]]:
    """
    Validate an incoming event dict using:
      1. Payload size guard (OVERSIZED_PAYLOAD)
      2. Strict JSON Schema Draft 2020-12 validation
      3. Strict Pydantic v2 model validation

    Returns (EventEnvelope, None) when valid, or (None, failure_report) when invalid.
    """
    if max_payload_bytes is not None:
        size = raw_size_bytes
        if size is None:
            size = len(json.dumps(raw_body, default=str).encode("utf-8"))
        if size > max_payload_bytes:
            return None, {
                "failure_class": "OVERSIZED_PAYLOAD",
                "failure_classes": ["OVERSIZED_PAYLOAD"],
                "validator": "size_limit",
                "payload_bytes": size,
                "max_payload_bytes": max_payload_bytes,
                "errors": [
                    {
                        "validator": "size_limit",
                        "category": "OVERSIZED_PAYLOAD",
                        "field": "$root",
                        "rule": "max_bytes",
                        "message": f"Payload size ({size} bytes) exceeds limit ({max_payload_bytes} bytes).",
                    }
                ],
            }

    js_errors = validate_json_schema(raw_body)
    pydantic_errors: List[Dict[str, Any]] = []
    event: Optional[EventEnvelope] = None

    try:
        event = EventEnvelope.model_validate(raw_body)
    except ValidationError as exc:
        for err in json.loads(exc.json(include_url=False)):
            category = classify_pydantic_error(err)
            pydantic_errors.append(
                {
                    "validator": "pydantic",
                    "category": category,
                    "field": ".".join(str(p) for p in err.get("loc", ())) or "$root",
                    "rule": err.get("type", "validation_error"),
                    "message": err.get("msg", "Validation error"),
                }
            )

    all_errors = js_errors + pydantic_errors
    if all_errors or event is None:
        # Deduplicate category list preserving order
        categories: List[str] = []
        for e in all_errors:
            if e["category"] not in categories:
                categories.append(e["category"])
        validators_failed = sorted({e["validator"] for e in all_errors})
        return None, {
            "failure_class": _primary_failure_class(categories),
            "failure_classes": categories,
            "validator": "+".join(validators_failed),
            "errors": all_errors,
            "json_schema_error_count": len(js_errors),
            "pydantic_error_count": len(pydantic_errors),
        }

    return event, None
