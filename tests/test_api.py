from app import create_app
from app.auth.accounts import new_user
from app.schemas.examples import VALID_EVENT_EXAMPLE


def test_health_endpoint(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "healthy"
    assert data["checks"]["sqs"] == "ok"
    assert data["checks"]["dynamodb"] == "ok"
    assert data["checks"]["s3"] == "ok"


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
        headers={"X-API-Key": "apex-edge-key-01"},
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
        headers={"X-API-Key": "apex-edge-key-01"},
    )
    assert resp.status_code == 422
    data = resp.get_json()
    assert data["rejection_id"].startswith("rej-")

    # Verify rejected payload archived in S3
    s3 = aws_env["clients"].s3
    objs = s3.list_objects_v2(Bucket=aws_env["settings"].s3_bucket_name, Prefix="rejected/").get("Contents", [])
    assert len(objs) == 1


def test_dashboard_and_stats_endpoints(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    assert client.get("/").status_code == 200
    assert client.get("/dashboard").status_code == 302
    assert client.head("/api/v1/stats").status_code == 401
    assert client.post("/api/v1/simulate", json={}).status_code == 401
    admin = new_user("Test Admin", "test-admin@example.test", "StrongPassword123", role="admin")
    app.extensions["apex"]["repo"].create_user(admin)
    assert client.post("/login", data={"email": admin["email"], "password": "StrongPassword123"}).status_code == 302
    dashboard = client.get("/dashboard")
    assert dashboard.status_code == 200
    assert b"Event activity" in dashboard.data
    assert b"Users" in dashboard.data
    assert b"Run simulation" not in dashboard.data
    assert client.get("/api/v1/stats").status_code == 200
    assert client.get("/api/v1/devices").status_code == 200
    assert client.get("/api/v1/queues").status_code == 200
    assert client.get("/api/v1/audit-logs").status_code == 200
    assert client.get("/api/v1/reconciliations").status_code == 200


def test_registered_device_probe_does_not_enqueue(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    assert client.get("/api/v1/portal/ping").status_code == 401
    user = new_user("Producer", "producer@example.test", "StrongPassword123")
    app.extensions["apex"]["repo"].create_user(user)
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
