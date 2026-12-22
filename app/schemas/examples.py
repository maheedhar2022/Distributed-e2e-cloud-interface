from typing import Any, Dict

VALID_EVENT_EXAMPLE = {
    "schema_version": "1.0",
    "event_id": "evt-00112233-4455-6677-8899-aabbccddeeff",
    "device_id": "edge-us-east-01",
    "event_type": "telemetry",
    "timestamp": "2026-12-21T05:30:00Z",
    "sequence_number": 1,
    "payload": {
        "temperature_c": 23.4,
        "humidity_pct": 48.2,
        "pressure_hpa": 1013.2,
        "battery_pct": 94.0,
        "status": "OK",
    },
    "metadata": {
        "region": "us-east",
        "firmware": "1.4.2",
    },
}

INVALID_EXAMPLES = {
    "unsupported_schema_version": {
        **VALID_EVENT_EXAMPLE,
        "schema_version": "2.5",
    },
    "missing_timezone": {
        **VALID_EVENT_EXAMPLE,
        "timestamp": "2026-12-21T05:30:00",
    },
    "invalid_timestamp_format": {
        **VALID_EVENT_EXAMPLE,
        "timestamp": "not-a-timestamp",
    },
    "missing_device_id": {
        k: v for k, v in VALID_EVENT_EXAMPLE.items() if k != "device_id"
    },
    "wrong_type_sequence": {
        **VALID_EVENT_EXAMPLE,
        "sequence_number": "one",
    },
    "wrong_type_temperature": {
        **VALID_EVENT_EXAMPLE,
        "payload": {"temperature_c": "hot"},
    },
    "negative_sequence": {
        **VALID_EVENT_EXAMPLE,
        "sequence_number": 0,
    },
    "invalid_device_id": {
        **VALID_EVENT_EXAMPLE,
        "device_id": "bad device!",
    },
    "empty_payload": {
        **VALID_EVENT_EXAMPLE,
        "payload": {},
    },
    "out_of_range_temperature": {
        **VALID_EVENT_EXAMPLE,
        "payload": {"temperature_c": 999.9},
    },
    "unexpected_field": {
        **VALID_EVENT_EXAMPLE,
        "unexpected_field": "malicious",
    },
}


def build_oversized_event_example(size_bytes: int = 70000) -> Dict[str, Any]:
    """Build a syntactically valid event envelope whose metadata exceeds max_event_payload_bytes."""
    return {
        **VALID_EVENT_EXAMPLE,
        "metadata": {
            "region": "us-east",
            "firmware": "1.4.2",
            "blob": "x" * max(1, size_bytes),
        },
    }
