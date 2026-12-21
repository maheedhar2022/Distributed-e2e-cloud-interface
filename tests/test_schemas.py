from datetime import timezone
import pytest
from pydantic import ValidationError

from app.schemas.events import EventEnvelope
from app.schemas.examples import INVALID_EXAMPLES, VALID_EVENT_EXAMPLE


def test_valid_event_envelope_parses_and_normalizes_utc():
    event = EventEnvelope.model_validate(VALID_EVENT_EXAMPLE)
    assert event.schema_version == "1.0"
    assert event.device_id == "edge-us-east-01"
    assert event.sequence_number == 1
    assert event.timestamp.tzinfo == timezone.utc
    assert event.payload.temperature_c == 23.4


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


def test_extra_unknown_fields_are_rejected():
    bad = {**VALID_EVENT_EXAMPLE, "unexpected_field": "malicious"}
    with pytest.raises(ValidationError):
        EventEnvelope.model_validate(bad)
