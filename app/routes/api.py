import json
import logging
import math
from contextlib import closing
from pathlib import Path
from threading import Lock
import uuid
import hmac
from functools import wraps
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List

from flask import Blueprint, current_app, g, jsonify, request, session
from pydantic import ValidationError
from werkzeug.exceptions import BadRequest

from app.auth.api_key import require_edge_api_key
from app.schemas.events import EventEnvelope

SCENARIOS = ("mixed", "normal", "duplicates", "malformed", "delayed", "out_of_order", "network_outage")

logger = logging.getLogger(__name__)
api_bp = Blueprint("api", __name__, url_prefix="/api/v1")


def _ctx() -> Dict[str, Any]:
    return current_app.extensions["apex"]


def _admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        settings = _ctx()["settings"]
        supplied_key = request.headers.get("X-Admin-API-Key", "")
        key_ok = bool(supplied_key) and hmac.compare_digest(
            supplied_key.encode("utf-8"), settings.admin_api_key.encode("utf-8")
        )
        if session.get("user_role") != "admin" and not key_ok:
            return jsonify({"error": "Forbidden", "message": "Administrator access is required."}), 403
        return fn(*args, **kwargs)
    return wrapper


def _owner_id() -> str | None:
    return None if session.get("user_role") == "admin" else session.get("user_id")


def _percentile(sorted_vals: List[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return round(sorted_vals[int(k)], 2)
    return round(sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f), 2)


def _int_arg(name: str, default: int, minimum: int, maximum: int) -> int:
    """Parse and clamp an integer query parameter, returning a client error on bad input."""
    raw = request.args.get(name, str(default))
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise BadRequest(f"'{name}' must be an integer.") from exc
    return min(maximum, max(minimum, value))


@api_bp.route("/health", methods=["GET"])
def health_check():
    ctx = _ctx()
    settings = ctx["settings"]
    clients = ctx["clients"]
    checks = {"sqs": "unknown", "dynamodb": "unknown", "s3": "unknown"}
    healthy = True
    try:
        clients.sqs.get_queue_url(QueueName=settings.sqs_queue_name)
        checks["sqs"] = "ok"
    except Exception:
        logger.warning("Health check failed for SQS", exc_info=True)
        checks["sqs"] = "error"
        healthy = False
    try:
        clients.dynamodb_client.describe_table(TableName=settings.ddb_events_table)
        checks["dynamodb"] = "ok"
    except Exception:
        logger.warning("Health check failed for DynamoDB", exc_info=True)
        checks["dynamodb"] = "error"
        healthy = False
    try:
        clients.s3.head_bucket(Bucket=settings.s3_bucket_name)
        checks["s3"] = "ok"
    except Exception:
        logger.warning("Health check failed for S3", exc_info=True)
        checks["s3"] = "error"
        healthy = False

    status_code = 200 if healthy else 503
    return jsonify(
        {
            "status": "healthy" if healthy else "degraded",
            "environment": settings.app_env,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "checks": checks,
        }
    ), status_code


@api_bp.get("/portal/ping")
def portal_ping():
    """Check the signed-in API session without scanning event or queue tables."""
    response = jsonify(status="online", timestamp=datetime.now(timezone.utc).isoformat())
    response.headers["Cache-Control"] = "no-store"
    return response


@api_bp.post("/edge/check")
@require_edge_api_key
def check_edge_connection():
    """Authenticate a registered producer without enqueueing a message."""
    if not g.edge_owner_user_id:
        return jsonify(message="Use a registered device ID and its device key."), 403
    return jsonify(status="connected", device_id=g.edge_device["device_id"],
                   last_sequence=int(g.edge_device.get("last_sequence", 0)),
                   schema_version="1.0", request_id=g.request_id)


@api_bp.route("/events", methods=["POST"])
@require_edge_api_key
def ingest_event():
    ctx = _ctx()
    settings = ctx["settings"]
    s3 = ctx["s3"]
    repo = ctx["repo"]
    sqs = ctx["clients"].sqs

    raw_body = request.get_json(silent=True)
    if not isinstance(raw_body, dict):
        rejection_id = f"rej-{uuid.uuid4()}"
        s3.archive_rejected_event(
            rejection_id,
            request.get_data(as_text=True),
            "Invalid or non-object JSON payload",
        )
        repo.record_audit_log(
            category="INGESTION",
            action="REJECTED_MALFORMED",
            message="Invalid JSON payload rejected",
            details={"rejection_id": rejection_id},
        )
        return jsonify({"error": "Bad Request", "message": "Request body must be a JSON object."}), 400

    try:
        event = EventEnvelope.model_validate(raw_body)
    except ValidationError as exc:
        rejection_id = f"rej-{uuid.uuid4()}"
        err_details = json.loads(exc.json(include_url=False))
        s3.archive_rejected_event(rejection_id, raw_body, json.dumps(err_details))
        repo.record_audit_log(
            category="INGESTION",
            action="REJECTED_MALFORMED",
            message="Schema validation failed",
            event_id=str(raw_body.get("event_id", "")) or None,
            device_id=str(raw_body.get("device_id", "")) or None,
            details={"rejection_id": rejection_id, "errors": err_details, "user_id": getattr(g, "edge_owner_user_id", None)},
        )
        edge_owner_id = getattr(g, "edge_owner_user_id", None)
        if edge_owner_id:
            repo.record_notification(edge_owner_id, "event_rejected", f"Event {raw_body.get('event_id', 'unknown')} was rejected by schema validation.", event_id=str(raw_body.get("event_id", "")) or None)
        return (
            jsonify(
                {
                    "error": "Validation Error",
                    "message": "Event payload failed schema validation.",
                    "rejection_id": rejection_id,
                    "details": err_details,
                }
            ),
            422,
        )

    # Enrich with ingestion timestamp for end-to-end latency calculation
    envelope_dict = event.model_dump(mode="json")
    envelope_dict["metadata"] = dict(envelope_dict.get("metadata") or {})
    envelope_dict["metadata"].pop("_owner_user_id", None)
    envelope_dict["metadata"]["source"] = "edge"
    edge_owner_id = getattr(g, "edge_owner_user_id", None)
    if edge_owner_id:
        envelope_dict["metadata"]["_owner_user_id"] = edge_owner_id
    envelope_dict["metadata"]["_ingested_at"] = datetime.now(timezone.utc).isoformat()
    envelope_dict["metadata"]["_request_id"] = getattr(g, "request_id", None)

    queue_url = sqs.get_queue_url(QueueName=settings.sqs_queue_name)["QueueUrl"]
    send_resp = sqs.send_message(
        QueueUrl=queue_url,
        MessageBody=json.dumps(envelope_dict),
    )

    logger.info(
        "Event enqueued to SQS",
        extra={"event_id": event.event_id, "device_id": event.device_id, "status_code": 202},
    )
    return (
        jsonify(
            {
                "status": "accepted",
                "event_id": event.event_id,
                "device_id": event.device_id,
                "sequence_number": event.sequence_number,
                "sqs_message_id": send_resp.get("MessageId"),
                "request_id": getattr(g, "request_id", None),
            }
        ),
        202,
    )


@api_bp.route("/events", methods=["GET"])
def list_events():
    repo = _ctx()["repo"]
    device_id = request.args.get("device_id", "").strip()
    outcome = request.args.get("outcome", "").strip().upper()
    query = request.args.get("q", "").strip().lower()
    page = _int_arg("page", 1, 1, 2**31 - 1)
    page_size = _int_arg("page_size", 25, 1, 100)

    events = repo.list_events(limit=500, owner_id=_owner_id())
    if device_id:
        events = [e for e in events if e.get("device_id") == device_id]
    if outcome:
        events = [
            e
            for e in events
            if (e.get("reconciliation_outcome") or e.get("status", "")).upper() == outcome
            or outcome in [a.upper() for a in e.get("anomalies", [])]
        ]
    if query:
        events = [
            e
            for e in events
            if query in e.get("event_id", "").lower() or query in e.get("device_id", "").lower()
        ]

    total = len(events)
    start = (page - 1) * page_size
    return jsonify(
        {
            "items": events[start : start + page_size],
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    )


@api_bp.route("/events/<event_id>", methods=["GET"])
def get_event_detail(event_id: str):
    repo = _ctx()["repo"]
    event = repo.get_event(event_id, owner_id=_owner_id())
    if not event:
        return jsonify({"error": "Not Found", "message": f"Event {event_id} not found."}), 404
    attempts = repo.list_attempts(event_id=event_id)
    owner = _owner_id()
    if owner:
        attempts = [a for a in attempts if a.get("owner_user_id") == owner]
    return jsonify({"event": event, "attempts": attempts})


@api_bp.route("/devices", methods=["GET"])
def list_devices():
    repo = _ctx()["repo"]
    return jsonify({"items": repo.list_devices(owner_id=_owner_id())})


@api_bp.route("/devices/<device_id>", methods=["GET"])
def get_device_detail(device_id: str):
    repo = _ctx()["repo"]
    device = repo.get_device(device_id)
    owner_id = _owner_id()
    if device and owner_id and device.get("owner_user_id") != owner_id:
        device = None
    if not device:
        return jsonify({"error": "Not Found", "message": f"Device {device_id} not found."}), 404
    events = repo.list_events(limit=500, owner_id=owner_id, device_id=device_id)
    return jsonify({"device": device, "events": events[:50]})


@api_bp.route("/reconciliations", methods=["GET"])
@_admin_required
def list_reconciliations():
    repo = _ctx()["repo"]
    limit = _int_arg("limit", 100, 1, 500)
    return jsonify({"items": repo.list_reconciliations(limit=limit)})


@api_bp.route("/audit-logs", methods=["GET"])
@_admin_required
def list_audit_logs():
    repo = _ctx()["repo"]
    limit = _int_arg("limit", 100, 1, 200)
    return jsonify(
        {
            "audit_logs": repo.list_audit_logs(limit=limit),
            "attempts": repo.list_attempts(limit=limit),
        }
    )


@api_bp.route("/queues", methods=["GET"])
@_admin_required
def get_queue_metrics():
    ctx = _ctx()
    settings = ctx["settings"]
    sqs = ctx["clients"].sqs

    def _attrs(queue_name: str) -> Dict[str, Any]:
        url = sqs.get_queue_url(QueueName=queue_name)["QueueUrl"]
        raw = sqs.get_queue_attributes(
            QueueUrl=url,
            AttributeNames=[
                "ApproximateNumberOfMessages",
                "ApproximateNumberOfMessagesNotVisible",
                "ApproximateNumberOfMessagesDelayed",
            ],
        ).get("Attributes", {})
        return {
            "queue_name": queue_name,
            "queue_url": url,
            "visible": int(raw.get("ApproximateNumberOfMessages", 0)),
            "in_flight": int(raw.get("ApproximateNumberOfMessagesNotVisible", 0)),
            "delayed": int(raw.get("ApproximateNumberOfMessagesDelayed", 0)),
        }

    # Peek alert inbox without deleting so dashboard can display notification history
    alert_url = sqs.get_queue_url(QueueName=settings.sns_alert_queue_name)["QueueUrl"]
    alert_msgs = sqs.receive_message(
        QueueUrl=alert_url, MaxNumberOfMessages=10, VisibilityTimeout=0
    ).get("Messages", [])
    parsed_alerts = []
    for m in alert_msgs:
        try:
            body = json.loads(m["Body"])
            inner = json.loads(body["Message"]) if "Message" in body else body
            parsed_alerts.append(inner)
        except Exception:
            parsed_alerts.append({"raw": m.get("Body")})

    return jsonify(
        {
            "main_queue": _attrs(settings.sqs_queue_name),
            "dlq": _attrs(settings.sqs_dlq_name),
            "alerts_inbox": _attrs(settings.sns_alert_queue_name),
            "recent_alerts": parsed_alerts,
        }
    )


@api_bp.route("/stats", methods=["GET"])
@_admin_required
def get_stats():
    ctx = _ctx()
    repo = ctx["repo"]
    settings = ctx["settings"]
    sqs = ctx["clients"].sqs

    events = repo.list_events(limit=1000)
    reconciliations = repo.list_reconciliations(limit=1000)
    devices = repo.list_devices()
    audits = repo.list_audit_logs(limit=1000)
    attempts = repo.list_attempts(limit=1000)

    # Mutually exclusive primary reconciliation outcomes
    primary_counts = Counter(r.get("outcome", "PROCESSED") for r in reconciliations)
    # Anomaly flags (can overlap on a single event, reported separately)
    anomaly_counts = Counter()
    for r in reconciliations:
        for a in r.get("anomalies", []):
            anomaly_counts[a] += 1

    malformed_count = sum(1 for a in audits if a.get("action") == "REJECTED_MALFORMED")
    failed_attempts = sum(
        1 for att in attempts if "FAIL" in att.get("status", "") or "CRASH" in att.get("status", "")
    )

    latencies = sorted(
        float(e["processing_latency_ms"])
        for e in events
        if e.get("processing_latency_ms") is not None
    )

    # Queue backlog
    queue_backlog = None
    dlq_backlog = None
    try:
        q_url = sqs.get_queue_url(QueueName=settings.sqs_queue_name)["QueueUrl"]
        q_attrs = sqs.get_queue_attributes(
            QueueUrl=q_url, AttributeNames=["ApproximateNumberOfMessages"]
        ).get("Attributes", {})
        queue_backlog = int(q_attrs.get("ApproximateNumberOfMessages", 0))

        dlq_url = sqs.get_queue_url(QueueName=settings.sqs_dlq_name)["QueueUrl"]
        dlq_attrs = sqs.get_queue_attributes(
            QueueUrl=dlq_url, AttributeNames=["ApproximateNumberOfMessages"]
        ).get("Attributes", {})
        dlq_backlog = int(dlq_attrs.get("ApproximateNumberOfMessages", 0))
    except Exception:
        logger.warning("Queue metrics unavailable", exc_info=True)

    # Time series grouped by minute (HH:MM UTC)
    bucket_ingested: Dict[str, int] = defaultdict(int)
    bucket_processed: Dict[str, int] = defaultdict(int)
    for e in events:
        ing_min = (e.get("ingested_at") or e.get("timestamp") or "")[:16]
        proc_min = (e.get("processed_at") or "")[:16]
        if ing_min:
            bucket_ingested[ing_min] += 1
        if proc_min:
            bucket_processed[proc_min] += 1

    all_mins = sorted(set(bucket_ingested.keys()) | set(bucket_processed.keys()))[-15:]
    time_series = [
        {
            "bucket": m,
            "ingested": bucket_ingested[m],
            "processed": bucket_processed[m],
        }
        for m in all_mins
    ]

    total_unique_events = len(events)
    total_reconciliations = len(reconciliations)

    return jsonify(
        {
            "summary": {
                "total_received": total_reconciliations + malformed_count,
                "unique_events_stored": total_unique_events,
                "processed_in_order": primary_counts.get("PROCESSED", 0),
                "duplicates": primary_counts.get("DUPLICATE", 0),
                "malformed": malformed_count,
                "delayed": anomaly_counts.get("DELAYED", 0),
                "out_of_order": anomaly_counts.get("OUT_OF_ORDER", 0),
                "gaps_detected": anomaly_counts.get("GAP_DETECTED", 0),
                "processing_failures": failed_attempts,
                "queue_backlog": queue_backlog,
                "dlq_backlog": dlq_backlog,
                "active_devices": len(devices),
            },
            "latency_ms": {
                "avg": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
                "p50": _percentile(latencies, 50),
                "p95": _percentile(latencies, 95),
                "p99": _percentile(latencies, 99),
            },
            "outcome_distribution": {
                "PROCESSED": primary_counts.get("PROCESSED", 0),
                "DUPLICATE": primary_counts.get("DUPLICATE", 0),
                "DELAYED": primary_counts.get("DELAYED", 0),
                "OUT_OF_ORDER": primary_counts.get("OUT_OF_ORDER", 0),
                "MALFORMED": malformed_count,
            },
            "time_series": time_series,
        }
    )


@api_bp.route("/benchmarks", methods=["GET"])
@_admin_required
def list_benchmarks():
    s3 = _ctx()["s3"]
    reports = s3.list_reports(prefix="benchmarks/")
    return jsonify({"items": reports})


_simulation_lock = Lock()


def _local_simulator(settings, **options):
    from simulators.edge_simulator import EdgeDeviceSimulator, SimulatorConfig

    cfg = SimulatorConfig(
        api_url=f"http://127.0.0.1:{settings.api_port}/api/v1/events",
        api_key=settings.edge_api_keys[0],
        buffer_db_path=str(Path(current_app.root_path).parent / ".local" / "admin-simulator.db"),
        rate_per_sec=0, max_retries=1, **options,
    )
    return EdgeDeviceSimulator(cfg, sleep_fn=lambda _: None)


@api_bp.route("/simulate", methods=["POST"])
@api_bp.route("/simulate/buffer", methods=["GET", "POST"])
@_admin_required
def trigger_local_simulation():
    """Admin-only, local simulation and retry. Never accept client URLs or keys."""
    settings = _ctx()["settings"]
    if not settings.is_local:
        return jsonify(message="Simulation endpoint is local-only.", error="Forbidden"), 403
    if not settings.edge_api_keys:
        return jsonify(message="Configure a local edge key first."), 503
    buffer_action = request.path.endswith("/buffer")
    if request.method in ("GET", "HEAD"):
        with closing(_local_simulator(settings)) as simulator:
            return jsonify(remaining=simulator.buffer.count())
    body = request.get_json(silent=True) if request.get_data() else {}
    if not isinstance(body, dict):
        return jsonify(error="Bad Request", message="Request body must be a JSON object."), 400
    if buffer_action and body != {"action": "flush"}:
        return jsonify(message="Specify the flush action."), 400
    scenario = body.get("scenario", "mixed")
    if scenario not in SCENARIOS:
        return jsonify(error="Bad Request", message="Unsupported simulation scenario."), 400
    devices = body.get("devices", 3)
    events = body.get("events_per_device", 5)
    if type(devices) is not int or not 1 <= devices <= 10 or type(events) is not int or not 1 <= events <= 25:
        return jsonify(message="Choose 1-10 devices and 1-25 events per device."), 400
    if not _simulation_lock.acquire(blocking=False):
        return jsonify(message="A simulation is already running."), 409
    sim = None
    try:
        sim = _local_simulator(settings, devices=devices, events_per_device=events,
                               scenario="normal" if scenario == "network_outage" else scenario)
        if buffer_action:
            return jsonify(sim.flush_buffer())
        for device_id in sim.device_ids():
            device = _ctx()["repo"].get_device(device_id) or {}
            sim.sequences[device_id] = int(device.get("last_sequence", 0))
        result = sim.run(simulate_outage=scenario == "network_outage")
        return jsonify(scenario=scenario, result=result)
    finally:
        _simulation_lock.release()
        if sim is not None:
            sim.close()
