import json
from datetime import datetime, timedelta, timezone

from app import create_app
from app.auth.accounts import new_user
from app.reconciliation.engine import ReconciliationEngine
from app.schemas.examples import VALID_EVENT_EXAMPLE, build_oversized_event_example
from app.services.ddb_service import DynamoDBRepository
from app.services.s3_service import S3ArchiveService
from app.services.sns_service import SNSAlertService


def test_health_endpoint(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "healthy"}

    denied = client.get("/api/v1/admin/health")
    assert denied.status_code == 403

    detailed = client.get(
        "/api/v1/admin/health",
        headers={"X-Admin-API-Key": aws_env["settings"].admin_api_key},
    )
    assert detailed.status_code == 200
    checks = detailed.get_json()["checks"]
    assert checks["sqs"] == "ok"
    assert checks["dynamodb"] == "ok"
    assert checks["s3"] == "ok"


def test_ingest_requires_valid_api_key(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    resp = client.post("/api/v1/events", json=VALID_EVENT_EXAMPLE)
    assert resp.status_code == 401

    resp_bad = client.post(
        "/api/v1/events",
        json=VALID_EVENT_EXAMPLE,
        headers={"X-API-Key": "wrong-key"},
    )
    assert resp_bad.status_code == 401


def test_ingest_valid_event_returns_202_and_enqueues_sqs(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    resp = client.post(
        "/api/v1/events",
        json=VALID_EVENT_EXAMPLE,
        headers={"X-API-Key": "relaygrid-edge-key-01"},
    )
    assert resp.status_code == 202
    assert "X-Request-ID" in resp.headers
    data = resp.get_json()
    assert data["status"] == "accepted"
    assert data["event_id"] == VALID_EVENT_EXAMPLE["event_id"]
    assert data["sqs_message_id"]

    # Verify message is actually in SQS
    sqs = aws_env["clients"].sqs
    msgs = sqs.receive_message(QueueUrl=aws_env["queues"]["main_queue_url"], MaxNumberOfMessages=1).get("Messages", [])
    assert len(msgs) == 1


def test_ingest_malformed_event_returns_422_and_archives_to_s3(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    bad_payload = {**VALID_EVENT_EXAMPLE, "schema_version": "9.9"}
    resp = client.post(
        "/api/v1/events",
        json=bad_payload,
        headers={"X-API-Key": "relaygrid-edge-key-01"},
    )
    assert resp.status_code == 422
    data = resp.get_json()
    assert data["rejection_id"].startswith("rej-")
    assert data["failure_class"] == "UNSUPPORTED_SCHEMA_VERSION"
    assert "json_schema" in data["validator"]

    # Verify rejected payload archived in S3
    s3 = aws_env["clients"].s3
    objs = s3.list_objects_v2(Bucket=aws_env["settings"].s3_bucket_name, Prefix="rejected/").get("Contents", [])
    assert len(objs) == 1


def test_ingest_classifies_invalid_json_and_oversized_payloads(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    headers = {"X-API-Key": "relaygrid-edge-key-01", "Content-Type": "application/json"}

    # Broken JSON syntax
    r_json = client.post("/api/v1/events", data='{"event_id": "broken', headers=headers)
    assert r_json.status_code == 400
    assert r_json.get_json()["failure_class"] == "INVALID_JSON"

    # Oversized envelope (> max_event_payload_bytes, < max_content_length)
    r_big = client.post(
        "/api/v1/events",
        json=build_oversized_event_example(size_bytes=70000),
        headers={"X-API-Key": "relaygrid-edge-key-01"},
    )
    assert r_big.status_code == 413
    assert r_big.get_json()["failure_class"] == "OVERSIZED_PAYLOAD"

    # Missing required field
    missing = {k: v for k, v in VALID_EVENT_EXAMPLE.items() if k != "timestamp"}
    r_missing = client.post("/api/v1/events", json=missing, headers={"X-API-Key": "relaygrid-edge-key-01"})
    assert r_missing.status_code == 422
    assert r_missing.get_json()["failure_class"] == "MISSING_FIELD"

    # Verify rejections endpoint & stats breakdown
    admin_headers = {"X-Admin-API-Key": aws_env["settings"].admin_api_key}
    rej = client.get("/api/v1/rejections", headers=admin_headers).get_json()
    assert rej["total"] == 3
    classes = {item["details"]["failure_class"] for item in rej["items"]}
    assert classes == {"INVALID_JSON", "OVERSIZED_PAYLOAD", "MISSING_FIELD"}

    filtered = client.get("/api/v1/rejections?failure_class=INVALID_JSON", headers=admin_headers).get_json()
    assert filtered["total"] == 1

    stats = client.get("/api/v1/stats", headers=admin_headers).get_json()
    assert stats["malformed"]["total_rejected"] == 3
    assert stats["malformed"]["by_failure_class"]["OVERSIZED_PAYLOAD"] == 1


def test_dashboard_and_stats_endpoints(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    assert client.get("/").status_code == 200
    assert client.get("/dashboard").status_code == 302
    assert client.head("/api/v1/stats").status_code == 401
    assert client.post("/api/v1/simulate", json={}).status_code == 401
    admin = new_user("Test Admin", "test-admin@example.test", "StrongPassword123", role="admin")
    app.extensions["relaygrid"]["repo"].create_user(admin)
    assert client.post("/login", data={"email": admin["email"], "password": "StrongPassword123"}).status_code == 302
    dashboard = client.get("/dashboard")
    assert dashboard.status_code == 200
    assert b"Event activity" in dashboard.data
    assert b"Repeated readings" in dashboard.data
    assert b"Late or missing readings" in dashboard.data
    assert b"Invalid readings" in dashboard.data
    assert b"Welcome to your event dashboard" in dashboard.data
    assert b"Everything is working" not in dashboard.data
    assert b"Rejections" in dashboard.data
    assert b"Users" in dashboard.data
    assert b"Run simulation" not in dashboard.data
    stats_resp = client.get("/api/v1/stats")
    assert stats_resp.status_code == 200
    stats = stats_resp.get_json()
    assert "duplicates" in stats
    assert "delay_and_ordering" in stats
    assert "malformed" in stats
    assert client.get("/api/v1/devices").status_code == 200
    assert client.get("/api/v1/queues").status_code == 200
    assert client.get("/api/v1/audit-logs").status_code == 200
    assert client.get("/api/v1/reconciliations").status_code == 200
    assert client.get("/api/v1/rejections").status_code == 200


def test_events_filter_and_stats_cover_duplicates_and_gaps(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    settings = aws_env["settings"]
    clients = aws_env["clients"]
    engine = ReconciliationEngine(
        DynamoDBRepository(clients, settings),
        S3ArchiveService(clients, settings),
        SNSAlertService(clients, settings),
        settings,
    )
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    late_iso = (datetime.now(timezone.utc) - timedelta(seconds=600)).isoformat().replace("+00:00", "Z")

    e1 = {**VALID_EVENT_EXAMPLE, "event_id": "evt-stats-0001", "device_id": "edge-stats-01", "sequence_number": 1, "timestamp": now_iso}
    e3 = {**VALID_EVENT_EXAMPLE, "event_id": "evt-stats-0003", "device_id": "edge-stats-01", "sequence_number": 3, "timestamp": now_iso}
    e2_expired = {**VALID_EVENT_EXAMPLE, "event_id": "evt-stats-0002", "device_id": "edge-stats-01", "sequence_number": 2, "timestamp": late_iso}

    engine.process_event(e1)
    engine.process_event({**e1, "payload": {**e1["payload"], "temperature_c": 88.0}})
    engine.process_event(e3)
    engine.process_event(e2_expired)

    admin_headers = {"X-Admin-API-Key": settings.admin_api_key}
    dup_events = client.get("/api/v1/events?outcome=DUPLICATE", headers=admin_headers).get_json()
    assert dup_events["total"] == 1
    assert dup_events["items"][0]["duplicate_count"] == 1

    stats = client.get("/api/v1/stats", headers=admin_headers).get_json()
    assert stats["duplicates"]["total_duplicates"] == 1
    assert stats["duplicates"]["payload_drifts_prevented"] == 1
    assert stats["delay_and_ordering"]["gaps_filled"] == 1
    assert stats["delay_and_ordering"]["outside_window"] == 1
    assert stats["delay_and_ordering"]["open_sequence_gaps"] == 0


def test_registered_device_probe_does_not_enqueue(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    assert client.get("/api/v1/portal/ping").status_code == 401
    user = new_user("Producer", "producer@example.test", "StrongPassword123")
    app.extensions["relaygrid"]["repo"].create_user(user)
    client.post("/login", data={"email": user["email"], "password": "StrongPassword123"})
    assert client.get("/api/v1/portal/ping").json["status"] == "online"
    registration = client.post("/api/v1/portal/devices", json={"name": "Test sensor"}).json
    device_id = registration["device"]["device_id"]
    producer = app.test_client()
    path = "/api/v1/edge/check"
    body = {"device_id": device_id}
    headers = {"X-API-Key": registration["device_api_key"]}
    assert producer.post(path, json=body).status_code == 401
    check = producer.post(path, json=body, headers=headers)
    assert check.status_code == 200
    assert check.json["last_sequence"] == 0
    assert registration["device_api_key"] not in check.get_data(as_text=True)
    assert not aws_env["clients"].sqs.receive_message(QueueUrl=aws_env["queues"]["main_queue_url"]).get("Messages")
    client.patch("/api/v1/portal/devices/" + device_id, json={"status": "inactive"})
    assert producer.post(path, json=body, headers=headers).status_code == 401


def test_dashboard_try_it_enqueues_one_normal_sample_for_admin_only(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    denied = client.post("/api/v1/admin/demo-event")
    assert denied.status_code == 403

    admin = new_user("Dashboard Admin", "dashboard-admin@example.test", "StrongPassword123", role="admin")
    app.extensions["relaygrid"]["repo"].create_user(admin)
    signed_in = client.post("/login", data={"email": admin["email"], "password": "StrongPassword123"})
    assert signed_in.status_code == 302

    response = client.post("/api/v1/admin/demo-event")
    assert response.status_code == 202
    assert response.json["status"] == "accepted"
    message = aws_env["clients"].sqs.receive_message(
        QueueUrl=aws_env["queues"]["main_queue_url"], MaxNumberOfMessages=1
    )["Messages"][0]
    event = json.loads(message["Body"])
    assert event["metadata"]["source"] == "dashboard_demo"
    assert event["sequence_number"] == 1
