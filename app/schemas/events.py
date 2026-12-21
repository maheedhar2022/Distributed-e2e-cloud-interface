from datetime import datetime, timezone
from typing import Any, Dict, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SUPPORTED_SCHEMA_VERSIONS = {"1.0"}


class SensorPayload(BaseModel):
    """Typed telemetry payload emitted by edge IoT devices."""

    model_config = ConfigDict(extra="forbid")

    temperature_c: Optional[float] = Field(default=None, ge=-100.0, le=200.0)
    humidity_pct: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    pressure_hpa: Optional[float] = Field(default=None, ge=300.0, le=1100.0)
    battery_pct: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    status: Optional[str] = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def validate_non_empty_payload(self) -> "SensorPayload":
        if (
            self.temperature_c is None
            and self.humidity_pct is None
            and self.pressure_hpa is None
            and self.battery_pct is None
            and self.status is None
        ):
            raise ValueError("SensorPayload must contain at least one telemetry field or status.")
        return self


class EventEnvelope(BaseModel):
    """Standardized versioned event contract (v1.0) for APEX EventHub."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(default="1.0", description="Contract schema version")
    event_id: str = Field(..., min_length=8, max_length=128, description="Unique event UUID/ID")
    device_id: str = Field(
        ...,
        min_length=2,
        max_length=64,
        pattern=r"^[a-zA-Z0-9_-]+$",
        description="Unique edge device identifier",
    )
    event_type: Literal["telemetry", "heartbeat", "alert", "diagnostic"] = Field(
        default="telemetry"
    )
    timestamp: datetime = Field(..., description="Event generation UTC timestamp (ISO-8601)")
    sequence_number: int = Field(..., ge=1, description="Monotonic per-device sequence number")
    payload: SensorPayload
    metadata: Optional[Dict[str, Any]] = Field(default=None)

    @field_validator("schema_version")
    @classmethod
    def validate_schema_version(cls, value: str) -> str:
        if value not in SUPPORTED_SCHEMA_VERSIONS:
            raise ValueError(
                f"Unsupported schema_version '{value}'. Supported versions: {sorted(SUPPORTED_SCHEMA_VERSIONS)}"
            )
        return value

    @field_validator("event_id")
    @classmethod
    def validate_event_id(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped or len(stripped) < 8:
            raise ValueError("event_id must be a non-empty identifier of at least 8 characters.")
        return stripped

    @field_validator("timestamp")
    @classmethod
    def validate_and_normalize_utc_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("timestamp must include timezone information (UTC ISO-8601 required).")
        return value.astimezone(timezone.utc)
