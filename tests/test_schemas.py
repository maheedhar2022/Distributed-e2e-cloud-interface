from datetime import timezone
import pytest
from pydantic import ValidationError

from app.schemas.events import EventEnvelope
from app.schemas.examples import INVALID_EXAMPLES, VALID_EVENT_EXAMPLE, build_oversized_event_example
from app.schemas.json_schema import validate_event_payload, validate_json_schema


def test_valid_event_envelope_parses_and_normalizes_utc():
    event = EventEnvelope.model_validate(VALID_EVENT_EXAMPLE)
    assert event.schema_version == "1.0"
    assert event.device_id == "edge-us-east-01"
    assert event.sequence_number == 1
    assert event.timestamp.tzinfo == timezone.utc
    assert event.payload.temperature_c == 23.4

    js_errors = validate_json_schema(VALID_EVENT_EXAMPLE)
    assert js_errors == []
    validated, report = validate_event_payload(VALID_EVENT_EXAMPLE, max_payload_bytes=65536)
    assert report is None
    assert validated is not None


def test_valid_event_with_offset_normalizes_to_utc():
    payload = {
        **VALID_EVENT_EXAMPLE,
        "timestamp": "2026-12-21T11:00:00+05:30",
    }
    event = EventEnvelope.model_validate(payload)
    assert event.timestamp.tzinfo == timezone.utc
    assert event.timestamp.hour == 5
    assert event.timestamp.minute == 30


@pytest.mark.parametrize("case_name,bad_payload", list(INVALID_EXAMPLES.items()))
def test_invalid_examples_raise_validation_error(case_name, bad_payload):
    with pytest.raises(ValidationError):
        EventEnvelope.model_validate(bad_payload)
    event, report = validate_event_payload(bad_payload)
    assert event is None
    assert report is not None
    assert report["failure_class"]
    assert report["errors"]


@pytest.mark.parametrize(
    "case_name,expected_class",
    [
        ("unsupported_schema_version", "UNSUPPORTED_SCHEMA_VERSION"),
        ("missing_timezone", "INVALID_TIMESTAMP"),
        ("invalid_timestamp_format", "INVALID_TIMESTAMP"),
        ("missing_device_id", "MISSING_FIELD"),
        ("wrong_type_sequence", "INVALID_TYPE"),
        ("wrong_type_temperature", "INVALID_TYPE"),
        ("unexpected_field", "UNEXPECTED_FIELD"),
        ("out_of_range_temperature", "INVALID_VALUE_RANGE"),
        ("empty_payload", "INVALID_VALUE_RANGE"),
    ],
)
def test_failure_classification_categories(case_name, expected_class):
    event, report = validate_event_payload(INVALID_EXAMPLES[case_name])
    assert event is None
    assert report["failure_class"] == expected_class


def test_oversized_payload_classified():
    huge = build_oversized_event_example(size_bytes=70000)
    event, report = validate_event_payload(huge, max_payload_bytes=65536)
    assert event is None
    assert report["failure_class"] == "OVERSIZED_PAYLOAD"


def test_extra_unknown_fields_are_rejected():
    bad = {**VALID_EVENT_EXAMPLE, "unexpected_field": "malicious"}
    with pytest.raises(ValidationError):
        EventEnvelope.model_validate(bad)
