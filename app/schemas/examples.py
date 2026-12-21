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
}
