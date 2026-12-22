from datetime import datetime, timezone

from app import create_app
from app.reconciliation.engine import ReconciliationEngine
from app.services.alert_rules import evaluate_rules, validate_rule_input
from app.services.ddb_service import DynamoDBRepository
from app.services.s3_service import S3ArchiveService
from app.services.sns_service import SNSAlertService


def _register_and_login(app, email="rules@example.test", password="StrongPassword123"):
    client = app.test_client()
    resp = client.post(
        "/register",
        data={
            "name": "Rules User",
            "email": email,
            "password": password,
            "confirm_password": password,
        },
    )
    assert resp.status_code == 302
    return client


def test_rule_validation_and_evaluation_with_cooldown():
    assert validate_rule_input({"name": "Bad", "metric": "cpu", "operator": "gt", "threshold": 50})[1] is not None
    assert validate_rule_input({"name": "Bad", "metric": "temperature_c", "operator": "neq", "threshold": 30})[1] is not None
    assert validate_rule_input({"name": "Bad", "metric": "temperature_c", "operator": "gt", "threshold": "hot"})[1] is not None

    rule, err = validate_rule_input({
        "name": "Overheat",
        "metric": "temperature_c",
        "operator": "gt",
        "threshold": 35,
        "severity": "CRITICAL",
        "device_id": "dev-1",
        "cooldown_seconds": 300,
    })
    assert err is None
    rules = [rule]

    # Wrong device scope -> does not trigger
    assert evaluate_rules(rules, {"temperature_c": 42}, "dev-2", 0.0) == []
    # Matching device & threshold -> triggers
    hits = evaluate_rules(rules, {"temperature_c": 42}, "dev-1", 0.0)
    assert len(hits) == 1
    assert hits[0]["severity"] == "CRITICAL"
    assert rule["trigger_count"] == 1
    # Immediate second event -> suppressed by cooldown
    assert evaluate_rules(rules, {"temperature_c": 45}, "dev-1", 0.0) == []


def test_alert_rules_crud_api(aws_env):
    app = create_app(aws_env["settings"])
    client = _register_and_login(app)

    created = client.post("/api/v1/portal/alerts/rules", json={
        "name": "Low Battery",
        "metric": "battery_pct",
        "operator": "lt",
        "threshold": 20,
        "severity": "WARNING",
        "device_id": "*",
        "cooldown_seconds": 60,
    })
    assert created.status_code == 201
    rule_id = created.get_json()["rule"]["rule_id"]

    listed = client.get("/api/v1/portal/alerts/rules").get_json()
    assert len(listed["items"]) == 1
    assert listed["items"][0]["name"] == "Low Battery"

    patched = client.patch(f"/api/v1/portal/alerts/rules/{rule_id}", json={"enabled": False, "severity": "CRITICAL"})
    assert patched.status_code == 200
    assert patched.get_json()["rule"]["enabled"] is False
    assert patched.get_json()["rule"]["severity"] == "CRITICAL"

    deleted = client.delete(f"/api/v1/portal/alerts/rules/{rule_id}")
    assert deleted.status_code == 200
    assert client.get("/api/v1/portal/alerts/rules").get_json()["items"] == []


def test_worker_triggers_custom_rule_and_respects_cooldown(aws_env):
    app = create_app(aws_env["settings"])
    client = _register_and_login(app, email="enginerules@example.test")
    repo = DynamoDBRepository(aws_env["clients"], aws_env["settings"])
    user = repo.get_user("enginerules@example.test")

    dev = client.post("/api/v1/portal/devices", json={"name": "Boiler Sensor"}).get_json()["device"]
    assert client.post("/api/v1/portal/alerts/rules", json={
        "name": "Boiler Overheat",
        "metric": "temperature_c",
        "operator": "gte",
        "threshold": 80,
        "severity": "CRITICAL",
        "device_id": dev["device_id"],
        "cooldown_seconds": 300,
    }).status_code == 201

    engine = ReconciliationEngine(
        repo,
        S3ArchiveService(aws_env["clients"], aws_env["settings"]),
        SNSAlertService(aws_env["clients"], aws_env["settings"]),
        aws_env["settings"],
    )
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    engine.process_event({
        "schema_version": "1.0",
        "event_id": "evt-rule-fire-01",
        "device_id": dev["device_id"],
        "event_type": "telemetry",
        "timestamp": now_iso,
        "sequence_number": 1,
        "payload": {"temperature_c": 88.5, "battery_pct": 90.0},
        "metadata": {"_owner_user_id": user["user_id"]},
    })
    # Second hot event within 300s cooldown
    engine.process_event({
        "schema_version": "1.0",
        "event_id": "evt-rule-fire-02",
        "device_id": dev["device_id"],
        "event_type": "telemetry",
        "timestamp": now_iso,
        "sequence_number": 2,
        "payload": {"temperature_c": 91.0, "battery_pct": 89.0},
        "metadata": {"_owner_user_id": user["user_id"]},
    })

    notices = client.get("/api/v1/portal/notifications").get_json()["items"]
    rule_notices = [n for n in notices if "Boiler Overheat" in n["message"]]
    assert len(rule_notices) == 1
    assert "[CRITICAL]" in rule_notices[0]["message"]
