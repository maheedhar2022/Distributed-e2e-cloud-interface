from app import create_app
from app.services.alert_delivery import is_safe_webhook_url


def _register_and_login(app, email="alerts@example.test", password="StrongPassword123"):
    client = app.test_client()
    resp = client.post(
        "/register",
        data={
            "name": "Alert Owner",
            "email": email,
            "password": password,
            "confirm_password": password,
        },
    )
    assert resp.status_code == 302
    return client


def test_webhook_ssrf_protection():
    assert is_safe_webhook_url("http://169.254.169.254/latest/meta-data/", is_local=False)[0] is False
    assert is_safe_webhook_url("http://169.254.169.254/latest/meta-data/", is_local=True)[0] is False
    assert is_safe_webhook_url("http://127.0.0.1:8000/hook", is_local=False)[0] is False
    assert is_safe_webhook_url("http://example.com/hook", is_local=False)[0] is False
    assert is_safe_webhook_url("https://example.com/webhook", is_local=False)[0] is True


def test_alert_settings_save_load_and_test_dispatch(aws_env):
    app = create_app(aws_env["settings"])
    client = _register_and_login(app)

    initial = client.get("/api/v1/portal/alerts/settings")
    assert initial.status_code == 200
    assert initial.get_json()["preferences"]["email_address"] == "alerts@example.test"

    # Reject metadata SSRF URL
    bad = client.patch(
        "/api/v1/portal/alerts/settings",
        json={"webhook_enabled": True, "webhook_url": "https://169.254.169.254/hook"},
    )
    assert bad.status_code == 400

    saved = client.patch(
        "/api/v1/portal/alerts/settings",
        json={
            "email_enabled": True,
            "email_address": "alerts@example.test",
            "webhook_enabled": False,
            "webhook_url": "",
            "triggers": {
                "event_rejected": True,
                "reconciliation_warning": True,
                "event_completed": True,
            },
        },
    )
    assert saved.status_code == 200
    assert saved.get_json()["preferences"]["email_enabled"] is True

    test_resp = client.post("/api/v1/portal/alerts/test")
    assert test_resp.status_code == 200
    results = test_resp.get_json()["results"]
    assert results["in_app"]["status"] == "sent"
    assert results["email"]["status"] == "not_configured"
    assert results["sns"]["status"] == "sent"

    notices = client.get("/api/v1/portal/notifications").get_json()["items"]
    assert any(n["category"] == "test_alert" for n in notices)


def test_sns_email_subscribe_creates_subscription(aws_env):
    app = create_app(aws_env["settings"])
    client = _register_and_login(app, email="snssub@example.test")

    sub = client.post("/api/v1/portal/alerts/sns-subscribe", json={"email": "snssub@example.test"})
    assert sub.status_code == 201
    assert sub.get_json()["email"] == "snssub@example.test"
    assert sub.get_json()["status"] in ("pending_confirmation", "confirmed")
