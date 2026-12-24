import json

from app import create_app
from app.auth.accounts import new_user, reset_expiry, token_digest
from app.schemas.examples import VALID_EVENT_EXAMPLE
from app.reconciliation.engine import ReconciliationEngine
from app.services.ddb_service import DynamoDBRepository
from app.services.s3_service import S3ArchiveService
from app.services.sns_service import SNSAlertService


def _login(client, email, password="StrongPassword123"):
    return client.post("/login", data={"email": email, "password": password})


def test_registration_hashes_password_and_logs_user_in(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    response = client.post("/register", data={
        "name": "Edge User",
        "email": "edge-user@example.test",
        "password": "StrongPassword123",
        "confirm_password": "StrongPassword123",
    })
    assert response.status_code == 302
    user = app.extensions["relaygrid"]["repo"].get_user("edge-user@example.test")
    assert user["role"] == "user"
    assert user["password_hash"] != "StrongPassword123"
    assert user["password_hash"].startswith("scrypt:")
    assert client.get("/portal").status_code == 200


def test_user_device_and_event_data_are_isolated(aws_env):
    app = create_app(aws_env["settings"])
    repo = app.extensions["relaygrid"]["repo"]
    first = new_user("First User", "first@example.test", "StrongPassword123")
    second = new_user("Second User", "second@example.test", "StrongPassword123")
    repo.create_user(first)
    repo.create_user(second)

    first_client = app.test_client()
    assert _login(first_client, first["email"]).status_code == 302
    device_resp = first_client.post("/api/v1/portal/devices", json={"name": "First sensor"})
    assert device_resp.status_code == 201
    device = device_resp.get_json()["device"]
    device_key = device_resp.get_json()["device_api_key"]
    assert "device_api_key_hash" not in device

    event_payload = {
        **VALID_EVENT_EXAMPLE,
        "event_id": "evt-owner-isolation-001",
        "device_id": device["device_id"],
        "sequence_number": 1,
    }
    ingest = first_client.post("/api/v1/events", json=event_payload, headers={"X-API-Key": device_key})
    assert ingest.status_code == 202
    queued = aws_env["clients"].sqs.receive_message(
        QueueUrl=aws_env["queues"]["main_queue_url"], MaxNumberOfMessages=1
    )["Messages"][0]
    assert json.loads(queued["Body"])["metadata"]["_owner_user_id"] == first["user_id"]

    engine = ReconciliationEngine(
        DynamoDBRepository(aws_env["clients"], aws_env["settings"]),
        S3ArchiveService(aws_env["clients"], aws_env["settings"]),
        SNSAlertService(aws_env["clients"], aws_env["settings"]),
        aws_env["settings"],
    )
    engine.process_event(json.loads(queued["Body"]))

    assert first_client.get("/api/v1/events").get_json()["total"] == 1
    assert first_client.get(f"/api/v1/events/{event_payload['event_id']}").status_code == 200

    second_client = app.test_client()
    assert _login(second_client, second["email"]).status_code == 302
    assert second_client.get("/api/v1/devices").get_json()["items"] == []
    assert second_client.get("/api/v1/events").get_json()["total"] == 0
    assert second_client.get(f"/api/v1/events/{event_payload['event_id']}").status_code == 404
    assert second_client.get("/api/v1/stats").status_code == 403


def test_admin_role_requires_controlled_account_and_can_manage_users(aws_env):
    app = create_app(aws_env["settings"])
    repo = app.extensions["relaygrid"]["repo"]
    regular = new_user("Regular Person", "regular@example.test", "StrongPassword123")
    admin = new_user("Admin Person", "admin@example.test", "StrongPassword123", role="admin")
    repo.create_user(regular)
    repo.create_user(admin)
    regular_client = app.test_client()
    assert _login(regular_client, regular["email"]).status_code == 302
    assert regular_client.get("/api/v1/admin/users").status_code == 403

    admin_client = app.test_client()
    assert _login(admin_client, admin["email"]).status_code == 302
    users = admin_client.get("/api/v1/admin/users").get_json()["items"]
    assert {user["email"] for user in users} >= {regular["email"], admin["email"]}
    assert "password_hash" not in users[0]


def test_admin_key_sign_in_opens_dashboard_and_logout_clears_session(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    denied = client.post("/login", data={"admin_key": "wrong-key"})
    assert denied.status_code == 200
    assert b"Administrator key was not accepted" in denied.data

    signed_in = client.post("/login", data={"admin_key": aws_env["settings"].admin_api_key})
    assert signed_in.status_code == 302
    assert signed_in.headers["Location"].endswith("/dashboard")
    assert client.get("/dashboard").status_code == 200

    signed_out = client.post("/logout")
    assert signed_out.status_code == 302
    assert signed_out.headers["Location"].endswith("/login")
    assert client.get("/dashboard").status_code == 302


def test_login_clears_stale_session_instead_of_redirecting_forever(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    with client.session_transaction() as browser_session:
        browser_session.update(user_id="removed-user", user_role="user", user_email="removed@example.test")

    response = client.get("/login?next=/portal")
    assert response.status_code == 200
    assert b"Sign in to RelayGrid" in response.data
    with client.session_transaction() as browser_session:
        assert "user_id" not in browser_session


def test_portal_simulation_uses_queue_and_audits_invalid_payload(aws_env):
    app = create_app(aws_env["settings"])
    repo = app.extensions["relaygrid"]["repo"]
    user = new_user("Simulator User", "simulator@example.test", "StrongPassword123")
    repo.create_user(user)
    client = app.test_client()
    assert _login(client, user["email"]).status_code == 302
    device = client.post("/api/v1/portal/devices", json={"name": "Demo sensor"}).get_json()["device"]

    invalid = client.post("/api/v1/portal/events/simulate", json={"device_id": device["device_id"], "scenario": "invalid"})
    assert invalid.status_code == 422
    assert invalid.get_json()["simulated"] is True

    duplicate = client.post("/api/v1/portal/events/simulate", json={"device_id": device["device_id"], "scenario": "duplicates"})
    assert duplicate.status_code == 202
    assert duplicate.get_json()["messages_enqueued"] == 2
    queued = aws_env["clients"].sqs.receive_message(QueueUrl=aws_env["queues"]["main_queue_url"], MaxNumberOfMessages=10)["Messages"]
    assert len(queued) == 2
    assert all(json.loads(message["Body"])["metadata"]["source"] == "web_simulated" for message in queued)
    notices = client.get("/api/v1/portal/notifications").get_json()["items"]
    assert any(item["category"] == "event_rejected" for item in notices)


def test_password_reset_token_is_hashed_single_use_and_password_is_replaced(aws_env):
    app = create_app(aws_env["settings"])
    repo = app.extensions["relaygrid"]["repo"]
    user = new_user("Reset User", "reset@example.test", "StrongPassword123")
    repo.create_user(user)
    token = "one-time-reset-token"
    repo.update_user(user["email"], reset_token_hash=token_digest(token), reset_expires_at=reset_expiry())
    client = app.test_client()
    response = client.post("/api/v1/auth/reset-password", json={"token": token, "password": "NewStrongPassword123"})
    assert response.status_code == 200
    assert client.post("/api/v1/auth/reset-password", json={"token": token, "password": "AnotherStrongPassword123"}).status_code == 400
    stored = repo.get_user(user["email"])
    assert stored["password_hash"] != "NewStrongPassword123"
    assert "reset_token_hash" not in stored
    assert client.post("/api/v1/auth/login", json={"email": user["email"], "password": "NewStrongPassword123"}).status_code == 200


def test_local_login_after_emulator_restart(aws_env, tmp_path):
    from app.services.local_accounts import LocalAccounts

    app = create_app(aws_env["settings"])
    repo = app.extensions["relaygrid"]["repo"]
    path = tmp_path / "accounts.sqlite3"
    repo.local_accounts = LocalAccounts(path)
    email = "restart@example.test"
    password = "ExamplePassword123"
    response = app.test_client().post("/register", data={
        "name": "Restart Test", "email": email,
        "password": password, "confirm_password": password,
    })
    assert response.status_code == 302
    original = repo.get_user(email)
    repo.users_table.delete_item(Key={"email": email})
    assert repo.get_user(email) is None

    restarted = create_app(aws_env["settings"])
    restored = restarted.extensions["relaygrid"]["repo"]
    LocalAccounts(path).restore(restored.users_table)
    assert restored.get_user(email)["user_id"] == original["user_id"]
    client = restarted.test_client()
    assert b"not accepted" in _login(client, email, "wrong").data
    assert _login(client, email.upper(), password).location.endswith("/portal")


def test_custom_simulation_validation_and_delivery_ids(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    password = "StrongPassword123"
    assert client.post("/register", data={"name": "Demo User", "email": "demo@example.test",
        "password": password, "confirm_password": password}).status_code == 302
    device = client.post("/api/v1/portal/devices", json={"name": "Lab sensor"}).json["device"]
    path = "/api/v1/portal/events/simulate"
    body = {"device_id": device["device_id"], "scenario": "duplicates", "payload": {"temperature_c": 33}}
    assert client.post(path, json=["bad"]).status_code == 400
    assert client.post(path, json={**body, "scenario": []}).status_code == 400
    assert client.post(path, json={**body, "payload": {"humidity_pct": 101}}).status_code == 422
    assert client.post(path, json={**body, "scenario": "delayed", "delay_seconds": -1}).status_code == 400
    response = client.post(path, json=body)
    assert response.status_code == 202
    first, second = response.json["deliveries"]
    assert first == second
    assert client.get("/api/v1/simulate/buffer").status_code == 403


def test_device_rename_and_rotate_key(aws_env):
    app = create_app(aws_env["settings"])
    client = app.test_client()
    assert client.post("/register", data={
        "name": "Owner One", "email": "owner1@example.test",
        "password": "StrongPassword123", "confirm_password": "StrongPassword123",
    }).status_code == 302
    reg = client.post("/api/v1/portal/devices", json={"name": "Old Name"}).get_json()
    device_id = reg["device"]["device_id"]
    old_key = reg["device_api_key"]

    renamed = client.patch(f"/api/v1/portal/devices/{device_id}", json={"name": "New Sensor Name"})
    assert renamed.status_code == 200
    assert renamed.get_json()["device_name"] == "New Sensor Name"

    rotated = client.post(f"/api/v1/portal/devices/{device_id}/rotate-key")
    assert rotated.status_code == 200
    new_key = rotated.get_json()["device_api_key"]
    assert new_key != old_key

    sample = {
        "schema_version": "1.0",
        "event_id": "evt-rotate-check-1",
        "device_id": device_id,
        "event_type": "telemetry",
        "timestamp": "2026-12-22T05:00:00Z",
        "sequence_number": 1,
        "payload": {"temperature_c": 22.0},
    }
    assert client.post("/api/v1/events", json=sample, headers={"X-API-Key": old_key}).status_code == 401
    assert client.post("/api/v1/events", json=sample, headers={"X-API-Key": new_key}).status_code == 202


def test_mark_notifications_read_and_isolated(aws_env):
    app = create_app(aws_env["settings"])
    repo = app.extensions["relaygrid"]["repo"]
    u1 = new_user("Alert User One", "alert1@example.test", "StrongPassword123")
    u2 = new_user("Alert User Two", "alert2@example.test", "StrongPassword123")
    repo.create_user(u1)
    repo.create_user(u2)
    n1 = repo.record_notification(u1["user_id"], "event_completed", "First alert")
    n2 = repo.record_notification(u1["user_id"], "event_completed", "Second alert")
    n_other = repo.record_notification(u2["user_id"], "event_completed", "Other user alert")

    c1 = app.test_client()
    assert _login(c1, u1["email"]).status_code == 302
    assert c1.post(f"/api/v1/portal/notifications/{n_other}/read").status_code == 404
    assert c1.post(f"/api/v1/portal/notifications/{n1}/read").status_code == 200
    items = c1.get("/api/v1/portal/notifications").get_json()["items"]
    by_id = {item["notification_id"]: item["read"] for item in items}
    assert by_id[n1] is True
    assert by_id[n2] is False

    res = c1.post("/api/v1/portal/notifications/read-all")
    assert res.status_code == 200
    assert res.get_json()["updated"] == 1
    assert all(item["read"] for item in c1.get("/api/v1/portal/notifications").get_json()["items"])

def test_contact_errors_preserve_escaped_input(aws_env):
    settings = aws_env["settings"]
    settings.smtp_host = ""
    client = create_app(settings).test_client()
    payload = {"name": "Alice", "email": "alice@example.com", "message": "<help>"}
    response = client.post("/contact", data={**payload, "name": "A"})
    assert response.status_code == 400
    html = response.get_data(as_text=True)
    assert 'value="A"' in html
    assert 'value="alice@example.com"' in html
    assert "&lt;help&gt;" in html
    response = client.post("/contact", data=payload)
    assert response.status_code == 503
    html = response.get_data(as_text=True)
    assert 'value="Alice"' in html
    assert 'value="alice@example.com"' in html
    assert "&lt;help&gt;" in html
    assert "Your support request was sent." not in html
