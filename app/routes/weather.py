"""Preview and enqueue weather observations using the signed-in user's own device."""
import hashlib
from datetime import datetime, timezone

from flask import Blueprint, current_app, jsonify, request

from app.routes.accounts import _current_user
from app.schemas.events import EventEnvelope
from app.services.weather import WeatherError

weather_bp = Blueprint("weather", __name__, url_prefix="/api/v1/portal/weather")


@weather_bp.post("/preview")
@weather_bp.post("/import")
def weather():
    user = _current_user()
    if not user:
        return jsonify(message="Sign in to access weather."), 401
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(message="Send a JSON object."), 400
    city = body.get("city")
    if not isinstance(city, str) or not 2 <= len(city.strip()) <= 80 or not all(
        ch.isalpha() or ch in " .,-'" for ch in city
    ):
        return jsonify(message="Enter a city, optionally followed by a country code."), 400
    ctx = current_app.extensions["relaygrid"]
    repo = ctx["repo"]
    importing = request.path.endswith("/import")
    if importing:
        device_id = body.get("device_id")
        device = repo.get_device(device_id) if isinstance(device_id, str) and device_id else None
        if not device or device.get("owner_user_id") != user["user_id"] or device.get("status") != "active":
            return jsonify(message="Choose one of your active devices."), 403
    try:
        reading = ctx["weather"].read(city.strip())
    except WeatherError as exc:
        return jsonify(message=str(exc)), exc.status
    if not importing:
        return jsonify(reading)
    if body.get("observation_id") != reading["observation_id"]:
        return jsonify(message="The reading has changed. Preview the city again."), 409

    # Repeated imports of one observation share an ID, including across retries.
    identity = device_id + ":" + reading["observation_id"]
    event_id = "evt-weather-" + hashlib.sha256(identity.encode()).hexdigest()[:32]
    if repo.get_event(event_id, owner_id=user["user_id"]):
        return jsonify(status="already stored", event_id=event_id)
    event = EventEnvelope(
        schema_version="1.0", event_id=event_id, device_id=device_id, event_type="telemetry",
        sequence_number=int(device.get("last_sequence", 0)) + 1,
        timestamp=reading["observed_at"], payload=reading["payload"],
        metadata={"source": "openweather", "location": reading["location"],
                  "_owner_user_id": user["user_id"], "_ingested_at": datetime.now(timezone.utc).isoformat()},
    )
    sqs = ctx["clients"].sqs
    url = sqs.get_queue_url(QueueName=ctx["settings"].sqs_queue_name)["QueueUrl"]
    sqs.send_message(QueueUrl=url, MessageBody=event.model_dump_json())
    repo.record_audit_log("INGESTION", "WEATHER_IMPORTED", "OpenWeather observation queued",
                          event_id=event_id, device_id=device_id, details={"user_id": user["user_id"]})
    return jsonify(status="queued", event_id=event_id), 202
