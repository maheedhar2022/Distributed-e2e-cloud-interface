"""Admin operations protected by the application /api/v1/admin/ access gate."""
import json
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request, session
from pydantic import ValidationError

from app.schemas.events import EventEnvelope

operations_bp = Blueprint("operations", __name__, url_prefix="/api/v1/admin")


def _queue(ctx, name):
    return ctx["clients"].sqs.get_queue_url(QueueName=name)["QueueUrl"]


def _inspect(message):
    item = {"id": message["MessageId"], "receives": message.get("Attributes", {}).get("ApproximateReceiveCount")}
    try:
        event = EventEnvelope.model_validate_json(message["Body"])
    except ValidationError as error:
        item.update(valid=False, problems=[
            {"field": ".".join(map(str, e["loc"])), "reason": e["type"]} for e in error.errors()[:8]
        ])
    else:
        item.update(valid=True, event_id=event.event_id, device_id=event.device_id,
                    sequence=event.sequence_number, event_type=event.event_type)
    return item


@operations_bp.get("/dead-letters")
def inspect_dead_letters():
    ctx = current_app.extensions["relaygrid"]
    url = _queue(ctx, ctx["settings"].sqs_dlq_name)
    messages = ctx["clients"].sqs.receive_message(
        QueueUrl=url, MaxNumberOfMessages=10, VisibilityTimeout=0,
        AttributeNames=["ApproximateReceiveCount"]
    ).get("Messages", [])
    return jsonify(items=[_inspect(m) for m in messages])


@operations_bp.post("/dead-letters/replay")
def replay():
    body = request.get_json()
    if not isinstance(body, dict) or not isinstance(body.get("id"), str) or not body["id"]:
        return jsonify(message="Select a message."), 400
    ctx = current_app.extensions["relaygrid"]
    settings = ctx["settings"]
    sqs = ctx["clients"].sqs
    dlq = _queue(ctx, settings.sqs_dlq_name)
    main = _queue(ctx, settings.sqs_queue_name)
    if main == dlq:
        return jsonify(message="Configure separate queues before replay."), 409
    # Obtain the receipt from SQS, never trust a client-supplied event or receipt.
    messages = sqs.receive_message(QueueUrl=dlq, MaxNumberOfMessages=10,
                                   VisibilityTimeout=60).get("Messages", [])
    release = [m for m in messages if m["MessageId"] != body["id"]]
    if release:
        sqs.change_message_visibility_batch(QueueUrl=dlq, Entries=[
            {"Id": str(i), "ReceiptHandle": m["ReceiptHandle"], "VisibilityTimeout": 0}
            for i, m in enumerate(release)
        ])
    selected = next((m for m in messages if m["MessageId"] == body["id"]), None)
    if not selected:
        return jsonify(message="Message unavailable in this batch. Inspect the queue again."), 409
    item = _inspect(selected)
    if not item["valid"]:
        sqs.change_message_visibility(QueueUrl=dlq, ReceiptHandle=selected["ReceiptHandle"], VisibilityTimeout=0)
        return jsonify(message="Invalid event retained for investigation."), 422
    result = sqs.send_message(QueueUrl=main, MessageBody=selected["Body"])
    ctx["repo"].record_audit_log(
        "QUEUE", "DLQ_REPLAY", "Dead letter returned to processing", event_id=item["event_id"],
        device_id=item["device_id"], details={"source_id": item["id"], "new_id": result["MessageId"],
                                              "actor": session.get("user_id", "admin-key")})
    sqs.delete_message(QueueUrl=dlq, ReceiptHandle=selected["ReceiptHandle"])
    return jsonify(status="queued", event_id=item["event_id"]), 202


@operations_bp.get("/benchmark-report")
def benchmark_report():
    ctx = current_app.extensions["relaygrid"]
    settings = ctx["settings"]
    if settings.is_local:
        path = Path(current_app.root_path).parent / "benchmarks/results/benchmark_summary.json"
        if not path.is_file():
            return jsonify(message="No local benchmark report yet."), 404
        return jsonify(json.loads(path.read_text(encoding="utf-8")))
    s3 = ctx["clients"].s3
    try:
        obj = s3.get_object(Bucket=settings.s3_bucket_name, Key="benchmarks/locust_local_run.json")
    except s3.exceptions.NoSuchKey:
        return jsonify(message="No benchmark report in S3."), 404
    return jsonify(json.loads(obj["Body"].read()))
