import json
import hashlib
import hmac
import logging
import secrets
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any, Dict

from botocore.exceptions import ClientError
from flask import Blueprint, current_app, jsonify, redirect, render_template, request, session, url_for
from boto3.dynamodb.conditions import Attr

from app.auth.accounts import (
    new_user,
    password_hash,
    public_user,
    reset_expiry,
    send_reset_email,
    token_digest,
    validate_email,
    validate_password,
    verify_password,
)
from app.schemas.events import EventEnvelope
from app.services.alert_delivery import (
    dispatch_user_alert,
    is_safe_webhook_url,
    normalize_alert_preferences,
    send_email_alert,
    send_webhook_alert,
)
from app.services.alert_rules import (
    MAX_RULES_PER_USER,
    SUPPORTED_METRICS,
    SUPPORTED_OPERATORS,
    SUPPORTED_SEVERITIES,
    validate_rule_input,
)

logger = logging.getLogger(__name__)
account_bp = Blueprint("accounts", __name__)


def _ctx() -> Dict[str, Any]:
    return current_app.extensions["relaygrid"]


def _repo():
    return _ctx()["repo"]


def _current_user():
    email = session.get("user_email")
    user_id = session.get("user_id")
    if not email or not user_id:
        return None
    user = _repo().get_user(email)
    return user if user and user.get("status") == "active" and user.get("user_id") == user_id else None


def _error(message: str, status: int = 400):
    return jsonify({"error": "Bad Request" if status < 500 else "Server Error", "message": message}), status


def _json_dict() -> Dict[str, Any]:
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


@account_bp.route("/api/v1/auth/register", methods=["POST"])
def api_register():
    body = _json_dict()
    try:
        user = new_user(str(body.get("name", "")), str(body.get("email", "")), str(body.get("password", "")))
        _repo().create_user(user)
    except ValueError as exc:
        return _error(str(exc))
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return _error("An account with that email already exists.", 409)
        raise
    _repo().record_audit_log("ACCOUNT", "REGISTERED", "User account created", details={"user_id": user["user_id"]})
    return jsonify({"user": public_user(user)}), 201


@account_bp.route("/api/v1/auth/login", methods=["POST"])
def api_login():
    body = _json_dict()
    try:
        email = validate_email(str(body.get("email", "")))
    except ValueError:
        email = ""
    user = _repo().get_user(email) if email else None
    if not user or user.get("status") != "active" or not verify_password(user.get("password_hash", ""), str(body.get("password", ""))):
        return jsonify({"error": "Unauthorized", "message": "Email or password was not accepted."}), 401
    session.clear()
    session.update(user_id=user["user_id"], user_role=user.get("role", "user"), user_email=user["email"])
    session.permanent = True
    _repo().record_audit_log("ACCOUNT", "LOGIN", "User signed in", details={"user_id": user["user_id"]})
    return jsonify({"user": public_user(user)}), 200


@account_bp.route("/api/v1/auth/logout", methods=["POST"])
def api_logout():
    user_id = session.get("user_id")
    if user_id:
        _repo().record_audit_log("ACCOUNT", "LOGOUT", "User signed out", details={"user_id": user_id})
    session.clear()
    return jsonify({"status": "signed_out"})


@account_bp.route("/api/v1/auth/me", methods=["GET"])
def api_me():
    user = _current_user()
    return (jsonify({"user": public_user(user)}), 200) if user else (jsonify({"error": "Unauthorized"}), 401)


@account_bp.route("/api/v1/auth/forgot-password", methods=["POST"])
def forgot_password_api():
    body = _json_dict()
    try:
        email = validate_email(str(body.get("email", "")))
    except ValueError:
        email = ""
    user = _repo().get_user(email) if email else None
    sent = False
    if user and user.get("status") == "active":
        token = secrets.token_urlsafe(32)
        repo = _repo()
        repo.update_user(email, reset_token_hash=token_digest(token), reset_expires_at=reset_expiry())
        reset_url = url_for("accounts.reset_password_page", token=token, _external=True)
        settings = _ctx()["settings"]
        try:
            sent = send_reset_email(settings, email, reset_url)
        except Exception:
            logger.exception("Password reset email could not be sent")
        if not sent:
            repo.update_user(email, reset_token_hash="", reset_expires_at="")
    return jsonify({"message": "If the account exists and email delivery is configured, password reset instructions will arrive shortly."})


def _consume_reset_token(token: str, password: str):
    try:
        new_password = validate_password(password)
    except ValueError as exc:
        return str(exc), 400
    user = _repo().get_user_by_reset_token(token_digest(token)) if token else None
    if not user:
        return "This reset link is invalid or expired.", 400
    try:
        expiry = datetime.fromisoformat(user.get("reset_expires_at", ""))
    except ValueError:
        expiry = datetime.fromtimestamp(0, tz=timezone.utc)
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    if expiry < datetime.now(timezone.utc):
        return "This reset link is invalid or expired.", 400
    repo = _repo()
    try:
        repo.consume_password_reset(user["email"], token_digest(token), password_hash(new_password), datetime.now(timezone.utc).isoformat())
    except ClientError:
        return "This reset link is invalid or expired.", 400
    repo.record_audit_log("ACCOUNT", "PASSWORD_RESET", "Password reset completed", details={"user_id": user["user_id"]})
    return None, 200


@account_bp.route("/api/v1/auth/reset-password", methods=["POST"])
def reset_password_api():
    body = request.get_json(silent=True) or {}
    error, status = _consume_reset_token(str(body.get("token", "")), str(body.get("password", "")))
    if error:
        return jsonify({"error": "Bad Request", "message": error}), status
    return jsonify({"status": "password_updated"})


@account_bp.route("/reset-password", methods=["GET"])
def reset_password_page():
    return render_template("reset_password.html", token=request.args.get("token", ""))


@account_bp.route("/api/v1/portal/profile", methods=["GET", "PATCH"])
def profile_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if request.method == "GET":
        return jsonify({"user": public_user(user)})
    body = request.get_json(silent=True) or {}
    name = " ".join(str(body.get("name", "")).strip().split())
    if not 2 <= len(name) <= 80:
        return _error("Name must be between 2 and 80 characters.")
    _repo().update_user(user["email"], name=name)
    _repo().record_audit_log("ACCOUNT", "PROFILE_UPDATED", "Profile updated", details={"user_id": user["user_id"]})
    return jsonify({"user": {**public_user(user), "name": name}})


@account_bp.route("/api/v1/portal/password", methods=["POST"])
def change_password_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.get_json(silent=True) or {}
    if not verify_password(user.get("password_hash", ""), str(body.get("current_password", ""))):
        return jsonify({"error": "Unauthorized", "message": "Current password was not accepted."}), 401
    try:
        new_password = validate_password(str(body.get("new_password", "")))
    except ValueError as exc:
        return _error(str(exc))
    _repo().update_user(user["email"], password_hash=password_hash(new_password))
    _repo().record_audit_log("ACCOUNT", "PASSWORD_CHANGED", "Password changed", details={"user_id": user["user_id"]})
    return jsonify({"status": "password_updated"})


@account_bp.route("/api/v1/portal/activity", methods=["GET"])
def account_activity_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    items = _repo().list_user_activity(user["user_id"], limit=100)
    return jsonify({"items": items})


@account_bp.route("/api/v1/portal/devices", methods=["GET", "POST"])
def portal_devices_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    repo = _repo()
    if request.method == "GET":
        return jsonify({"items": repo.list_devices(owner_id=user["user_id"])})
    body = request.get_json(silent=True) or {}
    name = " ".join(str(body.get("name", "")).strip().split())
    if not 2 <= len(name) <= 80:
        return _error("Device name must be between 2 and 80 characters.")
    device_id = f"dev-{secrets.token_urlsafe(12).replace('-', '').replace('_', '')}"
    device_api_key = secrets.token_urlsafe(32)
    device = {"device_id": device_id, "owner_user_id": user["user_id"], "device_name": name, "device_api_key_hash": hashlib.sha256(device_api_key.encode("utf-8")).hexdigest(), "status": "active", "last_sequence": 0, "missing_sequences": [], "registered_at": datetime.now(timezone.utc).isoformat()}
    repo.device_table.put_item(Item=device, ConditionExpression="attribute_not_exists(device_id)")
    repo.save_local_device(device_id)
    repo.record_audit_log("DEVICE", "REGISTERED", "Device registered", device_id=device_id, details={"user_id": user["user_id"]})
    safe_device = {key: value for key, value in device.items() if key != "device_api_key_hash"}
    return jsonify({"device": safe_device, "device_api_key": device_api_key, "api_key_notice": "Copy this key now. It will not be shown again."}), 201


@account_bp.route("/api/v1/portal/devices/<device_id>", methods=["PATCH"])
def update_portal_device_api(device_id: str):
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    repo = _repo()
    device = repo.get_device(device_id)
    if not device or device.get("owner_user_id") != user["user_id"]:
        return jsonify({"error": "Not Found"}), 404
    body = _json_dict()
    updates = []
    expr_names: Dict[str, str] = {}
    expr_values: Dict[str, Any] = {":uid": user["user_id"]}
    result: Dict[str, Any] = {"device_id": device_id}

    if "status" in body:
        status = body.get("status")
        if status not in {"active", "inactive"}:
            return _error("status must be active or inactive.")
        updates.append("#s = :s")
        expr_names["#s"] = "status"
        expr_values[":s"] = status
        result["status"] = status

    if "name" in body:
        clean_name = " ".join(str(body.get("name", "")).strip().split())
        if not 2 <= len(clean_name) <= 80:
            return _error("Device name must be between 2 and 80 characters.")
        updates.append("#n = :n")
        expr_names["#n"] = "device_name"
        expr_values[":n"] = clean_name
        result["device_name"] = clean_name

    if not updates:
        return _error("Provide status and/or name to update.")

    repo.device_table.update_item(
        Key={"device_id": device_id},
        UpdateExpression="SET " + ", ".join(updates),
        ConditionExpression="owner_user_id = :uid",
        ExpressionAttributeNames=expr_names,
        ExpressionAttributeValues=expr_values,
    )
    repo.save_local_device(device_id)
    if "device_name" in result:
        repo.record_audit_log("DEVICE", "RENAMED", f"Device renamed to {result['device_name']}", device_id=device_id, details={"user_id": user["user_id"]})
    return jsonify(result)


@account_bp.route("/api/v1/portal/devices/<device_id>/rotate-key", methods=["POST"])
def rotate_device_key_api(device_id: str):
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    repo = _repo()
    device = repo.get_device(device_id)
    if not device or device.get("owner_user_id") != user["user_id"]:
        return jsonify({"error": "Not Found"}), 404
    new_key = secrets.token_urlsafe(32)
    new_hash = hashlib.sha256(new_key.encode("utf-8")).hexdigest()
    repo.device_table.update_item(
        Key={"device_id": device_id},
        UpdateExpression="SET device_api_key_hash = :h, key_rotated_at = :t",
        ConditionExpression="owner_user_id = :uid",
        ExpressionAttributeValues={
            ":h": new_hash,
            ":t": datetime.now(timezone.utc).isoformat(),
            ":uid": user["user_id"],
        },
    )
    repo.save_local_device(device_id)
    repo.record_audit_log("DEVICE", "KEY_ROTATED", "Device API key rotated", device_id=device_id, details={"user_id": user["user_id"]})
    return jsonify({
        "device_id": device_id,
        "device_api_key": new_key,
        "api_key_notice": "Copy this new key now. Your previous key is no longer valid.",
    }), 200


@account_bp.route("/api/v1/portal/devices/<device_id>/events", methods=["GET"])
def device_history_api(device_id: str):
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    device = _repo().get_device(device_id)
    if not device or device.get("owner_user_id") != user["user_id"]:
        return jsonify({"error": "Not Found"}), 404
    return jsonify({"items": _repo().list_events(limit=500, owner_id=user["user_id"], device_id=device_id)})


@account_bp.route("/api/v1/portal/discovery/token", methods=["POST"])
def create_discovery_token_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    token = f"disc-{secrets.token_urlsafe(24)}"
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    _repo().update_user(user["email"], discovery_token_hash=token_hash)
    _repo().record_audit_log("DEVICE", "DISCOVERY_TOKEN_CREATED", "Local Wi-Fi discovery token generated", details={"user_id": user["user_id"]})
    return jsonify({
        "discovery_token": token,
        "notice": "Copy this token now. Use it with simulators/wifi_discovery.py on your local Wi-Fi.",
    }), 201


DISCOVERY_MAX_AGE = timedelta(minutes=5)


def _discovery_is_current(user):
    """Only server-timestamped snapshots can be listed or approved."""
    try:
        synced_at = datetime.fromisoformat(user.get("discovery_synced_at", ""))
        age = datetime.now(timezone.utc) - synced_at
    except (TypeError, ValueError):
        return False
    return timedelta(0) <= age < DISCOVERY_MAX_AGE


def _discovery_agent_online(user, max_age=45):
    try:
        seen = datetime.fromisoformat(user.get("discovery_agent_seen_at", ""))
        age = datetime.now(timezone.utc) - seen
    except (TypeError, ValueError):
        return False
    return timedelta(0) <= age <= timedelta(seconds=max_age)

@account_bp.route("/api/v1/portal/devices/discovered", methods=["GET"])
def list_discovered_devices_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    current = _discovery_is_current(user)
    discovered = (user.get("discovered_devices") or {}) if current else {}
    items = sorted(discovered.values(), key=lambda x: x.get("last_seen", ""), reverse=True)
    synced_at = user.get("discovery_synced_at")
    response = jsonify(items=items, synced_at=synced_at, expired=bool(synced_at and not current),
                       scan_status=user.get("discovery_scan_status", "idle"), scan_request_id=user.get("discovery_scan_request_id"), scan_requested_at=user.get("discovery_scan_requested_at"), agent_online=_discovery_agent_online(user))
    response.headers["Cache-Control"] = "no-store"
    return response


@account_bp.route("/api/v1/portal/devices/discovered/request-scan", methods=["POST"])
def request_discovery_scan_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    if not user.get("discovery_token_hash"):
        return jsonify({"error": "Generate a discovery token and connect an agent first."}), 409
    now = datetime.now(timezone.utc)
    previous = user.get("discovery_scan_requested_at")
    try:
        if previous and now - datetime.fromisoformat(previous) < timedelta(seconds=30):
            return jsonify({"error": "Please wait before requesting another scan."}), 429
    except (TypeError, ValueError):
        pass
    request_id = f"scan-{secrets.token_urlsafe(12)}"
    _repo().update_user(user["email"], discovery_scan_request_id=request_id,
                        discovery_scan_requested_at=now.isoformat(), discovery_scan_status="pending")
    return jsonify(status="pending", request_id=request_id), 202


@account_bp.route("/api/v1/portal/devices/discovered/scan-request", methods=["GET"])
def poll_discovery_scan_api():
    supplied = request.headers.get("X-Discovery-Token", "").strip()
    if not supplied:
        return jsonify({"error": "Unauthorized"}), 401
    token_hash = hashlib.sha256(supplied.encode("utf-8")).hexdigest()
    user = _repo().get_user_by_discovery_token(token_hash)
    if not user or user.get("status") != "active" or not hmac.compare_digest(token_hash, str(user.get("discovery_token_hash", ""))):
        return jsonify({"error": "Unauthorized"}), 401
    if not _discovery_agent_online(user, 20):
        _repo().update_user(user["email"], discovery_agent_seen_at=datetime.now(timezone.utc).isoformat())
    request_id = user.get("discovery_scan_request_id")
    if user.get("discovery_scan_status") != "pending" or not request_id:
        return jsonify(status="idle"), 200
    return jsonify(status="pending", request_id=request_id), 200


@account_bp.route("/api/v1/portal/devices/discovered/sync", methods=["POST"])
def sync_discovered_devices_api():
    repo = _repo()
    user = _current_user()
    if not user:
        supplied = request.headers.get("X-Discovery-Token", "").strip()
        if not supplied:
            return jsonify({"error": "Unauthorized", "message": "Missing X-Discovery-Token header."}), 401
        supplied_hash = hashlib.sha256(supplied.encode("utf-8")).hexdigest()
        candidate = repo.get_user_by_discovery_token(supplied_hash)
        if not candidate or candidate.get("status") != "active" or not hmac.compare_digest(
            supplied_hash.encode("utf-8"), str(candidate.get("discovery_token_hash", "")).encode("utf-8")
        ):
            return jsonify({"error": "Unauthorized", "message": "Invalid discovery token."}), 401
        user = candidate

    body = _json_dict()
    raw_devices = body.get("devices")
    if not isinstance(raw_devices, list):
        return _error("devices must be a list.")

    # The agent sends one complete snapshot, including an empty list on an empty scan.
    discovered = {}
    now_iso = datetime.now(timezone.utc).isoformat()
    for item in raw_devices[:50]:
        if not isinstance(item, dict):
            continue
        fp = str(item.get("fingerprint") or "").strip()[:64]
        if not fp:
            continue
        name = " ".join(str(item.get("name") or fp).strip().split())[:80] or fp
        discovered[fp] = {
            "fingerprint": fp,
            "name": name,
            "ip_address": str(item.get("ip_address", ""))[:45],
            "mac_address": str(item.get("mac_address", ""))[:32],
            "method": str(item.get("method", "lan_arp"))[:32],
            "device_type": str(item.get("device_type", "wifi_lan_host"))[:40],
            "last_seen": str(item.get("last_seen") or now_iso)[:40],
        }
    if raw_devices and not discovered:
        return _error("No valid device fingerprints supplied.")

    update = {"discovered_devices": discovered, "discovery_synced_at": now_iso}
    request_id = body.get("request_id")
    if request_id and request_id == user.get("discovery_scan_request_id"):
        update["discovery_scan_status"] = "completed"
    repo.update_user(user["email"], **update)
    return jsonify({"synced": len(discovered), "total_discovered": len(discovered)}), 200


@account_bp.route("/api/v1/portal/devices/discovered/<fingerprint>/approve", methods=["POST"])
def approve_discovered_device_api(fingerprint: str):
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    repo = _repo()
    entry = (user.get("discovered_devices") or {}).get(fingerprint)
    if not entry or not _discovery_is_current(user):
        return jsonify({"error": "Not Found"}), 404

    name = " ".join(str(entry.get("name") or fingerprint).strip().split())[:80]
    if len(name) < 2:
        name = f"wifi-{fingerprint}"[:80]
    device_id = f"dev-{secrets.token_urlsafe(12).replace('-', '').replace('_', '')}"
    device_api_key = secrets.token_urlsafe(32)
    device = {
        "device_id": device_id,
        "owner_user_id": user["user_id"],
        "device_name": name,
        "device_api_key_hash": hashlib.sha256(device_api_key.encode("utf-8")).hexdigest(),
        "status": "active",
        "last_sequence": 0,
        "missing_sequences": [],
        "registered_at": datetime.now(timezone.utc).isoformat(),
        "discovered_ip": entry.get("ip_address", ""),
        "discovered_mac": entry.get("mac_address", ""),
    }
    repo.device_table.put_item(Item=device, ConditionExpression="attribute_not_exists(device_id)")
    repo.save_local_device(device_id)
    repo.remove_discovery(user["email"], fingerprint, user["discovery_synced_at"])
    repo.record_audit_log("DEVICE", "DISCOVERED_APPROVED", f"Approved Wi-Fi device {name}", device_id=device_id, details={"user_id": user["user_id"], "fingerprint": fingerprint})
    safe_device = {k: v for k, v in device.items() if k != "device_api_key_hash"}
    return jsonify({"device": safe_device, "device_api_key": device_api_key, "api_key_notice": "Copy this key now. It will not be shown again."}), 201


@account_bp.route("/api/v1/portal/devices/discovered/<fingerprint>", methods=["DELETE"])
def dismiss_discovered_device_api(fingerprint: str):
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    repo = _repo()
    if not _discovery_is_current(user) or fingerprint not in (user.get("discovered_devices") or {}):
        return jsonify({"error": "Not Found"}), 404
    if not repo.remove_discovery(user["email"], fingerprint, user["discovery_synced_at"]):
        return _error("The list changed. Refresh and try again.", 409)
    return jsonify({"dismissed": fingerprint})


@account_bp.route("/api/v1/portal/events", methods=["POST"])
def portal_submit_event_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _error("Event body must be a JSON object.")
    repo = _repo()
    device_id = str(body.get("device_id", ""))
    device = repo.get_device(device_id)
    if not device or device.get("owner_user_id") != user["user_id"] or device.get("status") != "active":
        return jsonify({"error": "Forbidden", "message": "Choose one of your active devices."}), 403
    envelope = dict(body)
    if envelope.get("metadata") is not None and not isinstance(envelope["metadata"], dict):
        return _error("metadata must be a JSON object.")
    metadata = dict(envelope.get("metadata") or {})
    metadata.update({"_owner_user_id": user["user_id"], "source": "web_simulated"})
    envelope["metadata"] = metadata
    try:
        event = EventEnvelope.model_validate(envelope)
    except Exception as exc:
        return jsonify({"error": "Validation Error", "message": "Event payload failed schema validation.", "details": json.loads(exc.json(include_url=False)) if hasattr(exc, "json") else str(exc)}), 422
    settings = _ctx()["settings"]
    sqs = _ctx()["clients"].sqs
    queue_url = sqs.get_queue_url(QueueName=settings.sqs_queue_name)["QueueUrl"]
    message = event.model_dump(mode="json")
    message["metadata"]["_ingested_at"] = datetime.now(timezone.utc).isoformat()
    sqs.send_message(QueueUrl=queue_url, MessageBody=json.dumps(message))
    repo.record_audit_log("INGESTION", "USER_EVENT_SUBMITTED", "Simulated event accepted into async pipeline", event_id=event.event_id, device_id=device_id, details={"user_id": user["user_id"]})
    return jsonify({"status": "accepted", "event_id": event.event_id, "device_id": device_id, "simulated": True}), 202


@account_bp.route("/api/v1/portal/events", methods=["GET"])
def portal_events_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    try:
        page = max(1, min(10000, int(request.args.get("page", "1"))))
        page_size = max(1, min(100, int(request.args.get("page_size", "25"))))
    except ValueError:
        return _error("page and page_size must be integers.")
    device_id = request.args.get("device_id", "").strip() or None
    status = request.args.get("status", "").strip().upper()
    events = _repo().list_events(limit=500, owner_id=user["user_id"], device_id=device_id)
    if status:
        events = [item for item in events if (item.get("reconciliation_outcome") or item.get("status", "")).upper() == status]
    start = (page - 1) * page_size
    return jsonify({"items": events[start:start + page_size], "total": len(events), "page": page, "page_size": page_size})


@account_bp.route("/api/v1/portal/events/simulate", methods=["POST"])
def simulate_portal_event_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _error("Simulation body must be a JSON object.")
    scenario = body.get("scenario", "normal")
    valid_scenarios = {"normal", "duplicates", "delayed", "out_of_order", "invalid"}
    if not isinstance(scenario, str) or scenario not in valid_scenarios:
        return _error("scenario must be normal, duplicates, delayed, out_of_order, or invalid.")
    repo = _repo()
    device_id = str(body.get("device_id", ""))
    device = repo.get_device(device_id)
    if not device or device.get("owner_user_id") != user["user_id"] or device.get("status") != "active":
        return jsonify({"error": "Forbidden", "message": "Choose one of your active devices."}), 403
    last_sequence = int(device.get("last_sequence", 0))
    sequence = last_sequence + (2 if scenario == "out_of_order" else 1)
    now = datetime.now(timezone.utc)
    if scenario == "delayed":
        from datetime import timedelta
        delay = body.get("delay_seconds", 300)
        if type(delay) is not int or not 1 <= delay <= 86400:
            return _error("delay_seconds must be an integer between 1 and 86400.")
        now -= timedelta(seconds=delay)
    event_id = f"evt-web-{secrets.token_urlsafe(10)}"
    payload: Dict[str, Any] = {"temperature_c": 21.5, "humidity_pct": 42.0, "battery_pct": 95.0, "status": "simulated"}
    if "payload" in body:
        payload = body["payload"]
    if scenario == "invalid":
        payload = {"temperature_c": 9999}
    envelope = {
        "schema_version": "1.0",
        "event_id": event_id,
        "device_id": device_id,
        "event_type": "telemetry",
        "timestamp": now.isoformat(),
        "sequence_number": sequence,
        "payload": payload,
        "metadata": {"source": "web_simulated", "_owner_user_id": user["user_id"]},
    }
    if scenario == "invalid":
        rejection_id = f"rej-{secrets.token_urlsafe(12)}"
        try:
            EventEnvelope.model_validate(envelope)
        except Exception as exc:
            detail = json.loads(exc.json(include_url=False)) if hasattr(exc, "json") else str(exc)
            _ctx()["s3"].archive_rejected_event(rejection_id, envelope, json.dumps(detail))
            repo.record_audit_log("INGESTION", "REJECTED_MALFORMED", "Simulated invalid event rejected", event_id=event_id, device_id=device_id, details={"user_id": user["user_id"], "rejection_id": rejection_id})
            repo.record_notification(user["user_id"], "event_rejected", f"Invalid simulated event {event_id} was rejected by schema validation.", event_id=event_id)
            return jsonify({"error": "Validation Error", "message": "Event payload failed schema validation.", "rejection_id": rejection_id, "simulated": True}), 422
    try:
        event = EventEnvelope.model_validate(envelope)
    except Exception as exc:
        return _error("Event payload failed schema validation.", 422)
    message = event.model_dump(mode="json")
    message["metadata"]["_ingested_at"] = datetime.now(timezone.utc).isoformat()
    settings = _ctx()["settings"]
    sqs = _ctx()["clients"].sqs
    queue_url = sqs.get_queue_url(QueueName=settings.sqs_queue_name)["QueueUrl"]
    messages = [message]
    if scenario == "duplicates":
        messages.append(message)
    elif scenario == "out_of_order":
        # Send the missing predecessor second, even for a newly registered device.
        messages.append({**message, "event_id": f"evt-web-{secrets.token_urlsafe(10)}",
                         "sequence_number": last_sequence + 1})
    count = len(messages)
    for delivery in messages:
        sqs.send_message(QueueUrl=queue_url, MessageBody=json.dumps(delivery))
    repo.record_audit_log("INGESTION", "USER_EVENT_SIMULATED", f"{scenario} event sent to async pipeline", event_id=event_id, device_id=device_id, details={"user_id": user["user_id"], "scenario": scenario})
    return jsonify({"status": "accepted", "event_id": event_id, "device_id": device_id, "scenario": scenario, "simulated": True, "messages_enqueued": count,
                    "deliveries": [{"event_id": m["event_id"], "sequence_number": m["sequence_number"],
                                    "timestamp": m["timestamp"]} for m in messages]}), 202


@account_bp.route("/api/v1/portal/notifications", methods=["GET"])
def portal_notifications_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    return jsonify({"items": _repo().list_notifications(user["user_id"], limit=100)})


@account_bp.route("/api/v1/portal/notifications/<notification_id>/read", methods=["POST"])
def mark_notification_read_api(notification_id: str):
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    updated = _repo().mark_notification_read(user["user_id"], notification_id)
    if not updated:
        return jsonify({"error": "Not Found"}), 404
    return jsonify({"notification_id": notification_id, "read": True})


@account_bp.route("/api/v1/portal/notifications/read-all", methods=["POST"])
def mark_all_notifications_read_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    count = _repo().mark_all_notifications_read(user["user_id"])
    return jsonify({"updated": count})


@account_bp.route("/api/v1/portal/alerts/settings", methods=["GET", "PATCH"])
def alert_settings_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    settings = _ctx()["settings"]
    repo = _repo()

    if request.method == "GET":
        prefs = normalize_alert_preferences(user)
        sns_status = "unknown"
        try:
            topic_arn = _ctx()["sns"].get_topic_arn()
            subs = _ctx()["clients"].sns.list_subscriptions_by_topic(TopicArn=topic_arn).get("Subscriptions", [])
            match = next(
                (s for s in subs if s.get("Protocol") == "email" and s.get("Endpoint", "").lower() == prefs["email_address"].lower()),
                None,
            )
            if match:
                sub_arn = match.get("SubscriptionArn", "")
                sns_status = "pending_confirmation" if sub_arn == "PendingConfirmation" else "confirmed"
            else:
                sns_status = "not_subscribed"
        except Exception:
            sns_status = "unavailable"
        return jsonify({
            "preferences": prefs,
            "capabilities": {
                "smtp_configured": bool(settings.smtp_host and settings.smtp_sender),
                "sns_configured": bool(settings.sns_topic_arn or settings.sns_topic_name),
            },
            "sns_email_status": sns_status,
        })

    body = _json_dict()
    current = normalize_alert_preferences(user)
    email_enabled = bool(body.get("email_enabled", current["email_enabled"]))
    webhook_enabled = bool(body.get("webhook_enabled", current["webhook_enabled"]))
    raw_email = str(body.get("email_address", current["email_address"])).strip()
    try:
        email_address = validate_email(raw_email) if raw_email else ""
    except ValueError as exc:
        return _error(str(exc))
    if email_enabled and not email_address:
        return _error("Enter a valid email address to enable email alerts.")

    webhook_url = str(body.get("webhook_url", current["webhook_url"])).strip()
    if webhook_url:
        safe, reason = is_safe_webhook_url(webhook_url, is_local=settings.is_local)
        if not safe:
            return _error(reason)
    if webhook_enabled and not webhook_url:
        return _error("Enter a valid webhook URL to enable webhook alerts.")

    raw_triggers = body.get("triggers") if isinstance(body.get("triggers"), dict) else {}
    triggers = {
        "event_rejected": bool(raw_triggers.get("event_rejected", current["triggers"]["event_rejected"])),
        "reconciliation_warning": bool(raw_triggers.get("reconciliation_warning", current["triggers"]["reconciliation_warning"])),
        "event_completed": bool(raw_triggers.get("event_completed", current["triggers"]["event_completed"])),
    }
    prefs = {
        "email_enabled": email_enabled,
        "email_address": email_address,
        "webhook_enabled": webhook_enabled,
        "webhook_url": webhook_url,
        "triggers": triggers,
    }
    repo.update_user(user["email"], alert_preferences=prefs)
    repo.record_audit_log("ALERTS", "SETTINGS_UPDATED", "Alert preferences updated", details={"user_id": user["user_id"]})
    return jsonify({"preferences": prefs})


@account_bp.route("/api/v1/portal/alerts/sns-subscribe", methods=["POST"])
def sns_subscribe_email_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    body = _json_dict()
    prefs = normalize_alert_preferences(user)
    raw_email = str(body.get("email") or prefs["email_address"] or user["email"]).strip()
    try:
        email = validate_email(raw_email)
    except ValueError as exc:
        return _error(str(exc))

    sns_service = _ctx()["sns"]
    sns_client = _ctx()["clients"].sns
    topic_arn = sns_service.get_topic_arn()
    filter_policy = json.dumps({"owner_user_id": [user["user_id"]]})
    try:
        resp = sns_client.subscribe(
            TopicArn=topic_arn,
            Protocol="email",
            Endpoint=email,
            Attributes={"FilterPolicy": filter_policy},
        )
    except Exception:
        logger.exception("SNS email subscription failed")
        return _error("Could not create SNS email subscription right now.", 502)

    prefs["email_enabled"] = True
    prefs["email_address"] = email
    _repo().update_user(user["email"], alert_preferences=prefs)
    _repo().record_audit_log("ALERTS", "SNS_SUBSCRIBED", f"SNS email alert subscription requested for {email}", details={"user_id": user["user_id"]})
    sub_arn = resp.get("SubscriptionArn", "")
    return jsonify({
        "email": email,
        "status": "pending_confirmation" if sub_arn.lower().startswith("pending") else "confirmed",
        "message": "Check your inbox and click 'Confirm subscription' from AWS Notifications to start receiving email alerts.",
    }), 201


@account_bp.route("/api/v1/portal/alerts/test", methods=["POST"])
def test_alert_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    settings = _ctx()["settings"]
    repo = _repo()
    prefs = normalize_alert_preferences(user)
    now_iso = datetime.now(timezone.utc).isoformat()
    subject = "Test alert from APEX EventHub"
    message = f"This is a test alert sent from your APEX EventHub portal at {now_iso}."

    results: Dict[str, Any] = {
        "in_app": {
            "status": "sent",
            "notification_id": repo.record_notification(user["user_id"], "test_alert", message),
        }
    }
    if prefs["email_enabled"] and prefs["email_address"]:
        results["email"] = send_email_alert(settings, prefs["email_address"], subject, message)
    if prefs["webhook_enabled"] and prefs["webhook_url"]:
        results["webhook"] = send_webhook_alert(
            prefs["webhook_url"],
            {"source": "APEX EventHub", "category": "test_alert", "subject": subject, "message": message, "timestamp": now_iso},
            is_local=settings.is_local,
        )
    try:
        sns_resp = _ctx()["sns"].publish_alert(
            alert_type="TEST_ALERT",
            subject=subject,
            message=message,
            details={"user_id": user["user_id"]},
            dedupe_key=f"test:{user['user_id']}:{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}",
            owner_user_id=user["user_id"],
        )
        results["sns"] = {"status": "sent" if sns_resp.get("published") else "throttled"}
    except Exception:
        logger.warning("SNS test alert failed", exc_info=True)
        results["sns"] = {"status": "error", "message": "SNS publish failed."}

    repo.record_audit_log("ALERTS", "TEST_SENT", "Test alert dispatched", details={"user_id": user["user_id"], "results": results})
    return jsonify({"results": results}), 200


@account_bp.route("/api/v1/portal/alerts/rules", methods=["GET", "POST"])
def alert_rules_api():
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    repo = _repo()
    rules = list(user.get("alert_rules") or [])

    if request.method == "GET":
        return jsonify({
            "items": rules,
            "meta": {
                "metrics": SUPPORTED_METRICS,
                "operators": SUPPORTED_OPERATORS,
                "severities": list(SUPPORTED_SEVERITIES),
                "max_rules": MAX_RULES_PER_USER,
            },
        })

    if len(rules) >= MAX_RULES_PER_USER:
        return _error(f"You can create up to {MAX_RULES_PER_USER} alert rules.", 400)
    rule, err = validate_rule_input(_json_dict())
    if err or rule is None:
        return _error(err or "Invalid alert rule.")
    rules.append(rule)
    repo.update_user(user["email"], alert_rules=rules)
    repo.record_audit_log("ALERT_RULE", "CREATED", f"Alert rule '{rule['name']}' created", details={"user_id": user["user_id"], "rule_id": rule["rule_id"]})
    return jsonify({"rule": rule}), 201


@account_bp.route("/api/v1/portal/alerts/rules/<rule_id>", methods=["PATCH", "DELETE"])
def alert_rule_detail_api(rule_id: str):
    user = _current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    repo = _repo()
    rules = list(user.get("alert_rules") or [])
    idx = next((i for i, r in enumerate(rules) if r.get("rule_id") == rule_id), None)
    if idx is None:
        return jsonify({"error": "Not Found"}), 404

    if request.method == "DELETE":
        removed = rules.pop(idx)
        repo.update_user(user["email"], alert_rules=rules)
        repo.record_audit_log("ALERT_RULE", "DELETED", f"Alert rule '{removed.get('name', rule_id)}' deleted", details={"user_id": user["user_id"], "rule_id": rule_id})
        return jsonify({"deleted": rule_id})

    merged = {**rules[idx], **_json_dict()}
    updated, err = validate_rule_input(merged, existing_rule_id=rule_id)
    if err or updated is None:
        return _error(err or "Invalid alert rule.")
    rules[idx] = updated
    repo.update_user(user["email"], alert_rules=rules)
    return jsonify({"rule": updated})


@account_bp.route("/api/v1/admin/users", methods=["GET"])
def admin_users_api():
    if session.get("user_role") != "admin":
        return jsonify({"error": "Forbidden"}), 403
    users = [public_user(item) for item in _repo().list_users()]
    return jsonify({"items": users})


@account_bp.route("/api/v1/admin/users/<user_id>/status", methods=["PATCH"])
def admin_user_status_api(user_id: str):
    if session.get("user_role") != "admin":
        return jsonify({"error": "Forbidden"}), 403
    body = request.get_json(silent=True) or {}
    status = body.get("status")
    if status not in {"active", "disabled"}:
        return _error("status must be active or disabled.")
    user = _repo().get_user_by_id(user_id)
    if not user:
        return jsonify({"error": "Not Found"}), 404
    if user_id == session.get("user_id") and status == "disabled":
        return _error("You cannot disable your own active administrator account.", 403)
    _repo().update_user(user["email"], status=status)
    _repo().record_audit_log("ADMIN", "USER_STATUS_UPDATED", "User account status changed", details={"user_id": user_id, "status": status})
    return jsonify({"user_id": user_id, "status": status})


@account_bp.route("/register", methods=["GET", "POST"])
def register_page():
    if request.method == "GET":
        return render_template("register.html", error=None)
    if request.form.get("password", "") != request.form.get("confirm_password", ""):
        return render_template("register.html", error="Passwords do not match."), 400
    try:
        user = new_user(request.form.get("name", ""), request.form.get("email", ""), request.form.get("password", ""))
        _repo().create_user(user)
    except ValueError as exc:
        return render_template("register.html", error=str(exc)), 400
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return render_template("register.html", error="An account with that email already exists."), 409
        raise
    session.clear()
    session.update(user_id=user["user_id"], user_role="user", user_email=user["email"])
    session.permanent = True
    _repo().record_audit_log("ACCOUNT", "REGISTERED", "User account created", details={"user_id": user["user_id"]})
    return redirect(url_for("accounts.user_portal_page"))


@account_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password_page():
    message = None
    if request.method == "POST":
        email = request.form.get("email", "")
        try:
            email = validate_email(email)
        except ValueError:
            email = ""
        user = _repo().get_user(email) if email else None
        if user:
            token = secrets.token_urlsafe(32)
            _repo().update_user(email, reset_token_hash=token_digest(token), reset_expires_at=reset_expiry())
            try:
                sent = send_reset_email(_ctx()["settings"], email, url_for("accounts.reset_password_page", token=token, _external=True))
            except Exception:
                logger.exception("Password reset email could not be sent")
                sent = False
            if not sent:
                _repo().update_user(email, reset_token_hash="", reset_expires_at="")
        message = "If the account exists and email delivery is configured, password reset instructions will arrive shortly."
    return render_template("forgot_password.html", message=message)


@account_bp.route("/reset-password", methods=["POST"])
def reset_password_page_post():
    error, status = _consume_reset_token(request.form.get("token", ""), request.form.get("password", ""))
    if error:
        return render_template("reset_password.html", token=request.form.get("token", ""), error=error), status
    return redirect(url_for("accounts.login_page", reset="success"))


@account_bp.route("/login", methods=["GET", "POST"])
def login_page():
    if session.get("user_id") == "admin-api-key" and session.get("user_role") == "admin":
        return redirect(url_for("dashboard"))
    if session.get("user_id"):
        existing_user = _current_user()
        if existing_user:
            return redirect(url_for("dashboard" if existing_user.get("role") == "admin" else "accounts.user_portal_page"))
        session.clear()
    error = None
    success = request.args.get("reset") == "success"
    if request.method == "POST":
        admin_key = request.form.get("admin_key", "") if "email" not in request.form and "password" not in request.form else ""
        if admin_key and hmac.compare_digest(admin_key.encode(), _ctx()["settings"].admin_api_key.encode()):
            session.clear()
            session.update(user_id="admin-api-key", user_role="admin", user_email="")
            session.permanent = True
            _repo().record_audit_log("ADMIN", "LOGIN", "Administrator signed in with configured admin key")
            return redirect(url_for("dashboard"))
        email = request.form.get("email", "")
        password = request.form.get("password", "")
        try:
            email = validate_email(email)
        except ValueError:
            email = ""
        user = _repo().get_user(email) if email else None
        if user and user.get("status") == "active" and verify_password(user.get("password_hash", ""), password):
            session.clear()
            session.update(user_id=user["user_id"], user_role=user.get("role", "user"), user_email=user["email"])
            session.permanent = True
            _repo().record_audit_log("ACCOUNT", "LOGIN", "User signed in", details={"user_id": user["user_id"]})
            return redirect(url_for("dashboard" if user.get("role") == "admin" else "accounts.user_portal_page"))
        error = "Administrator key was not accepted." if admin_key else "Email or password was not accepted."
    return render_template("login.html", error=error, reset_success=success)


@account_bp.route("/logout", methods=["POST"])
def logout_page():
    user_id = session.get("user_id")
    if user_id and user_id != "admin-api-key":
        _repo().record_audit_log("ACCOUNT", "LOGOUT", "User signed out", details={"user_id": user_id})
    session.clear()
    return redirect(url_for("accounts.login_page"))


@account_bp.route("/portal", methods=["GET"])
def user_portal_page():
    user = _current_user()
    if not user:
        return redirect(url_for("accounts.login_page", next="/portal"))
    if user.get("role") == "admin":
        return redirect(url_for("dashboard"))
    return render_template("portal.html", user=public_user(user))


@account_bp.route("/<page>", methods=["GET", "POST"])
def public_info_page(page: str):
    pages = {
        "about": ("About RelayGrid", "RelayGrid makes distributed edge telemetry easier to trust and operate.", ["The platform accepts versioned sensor events through an asynchronous API, validates each payload, and queues accepted events for background reconciliation.", "It preserves event history and processing attempts in DynamoDB, archives raw and rejected payloads in S3, and sends operational alerts through SNS."]),
        "features": ("Features and architecture", "A schema-enforced path from remote producers to auditable cloud outcomes.", ["Producers submit versioned event envelopes. The API validates the contract and acknowledges only after an SQS enqueue.", "A background worker performs idempotent DynamoDB writes, protects device state from old sequences, detects gaps, archives payloads, and alerts on anomalies.", "Users manage their own devices and can simulate normal, duplicate, delayed, out-of-order, and malformed traffic from the portal."]),
        "how-it-works": ("How it works", "Every accepted event moves through the same durable asynchronous processing path.", ["1. A registered device sends telemetry over HTTPS with its device API key, or a user creates a clearly marked demonstration event in the portal.", "2. The API validates the v1.0 event schema and sends valid payloads to SQS. Invalid payloads are rejected and audited.", "3. The worker reconciles duplicate and sequence behavior, writes outcomes to DynamoDB, archives event payloads to S3, and publishes relevant SNS alerts.", "4. The owner portal shows each user's devices, event history, and notifications. Administrators use a separate global operations dashboard."]),
        "contact": ("Contact and support", "Send a support request to the RelayGrid team.", ["Support messages are delivered only when SMTP_HOST, SMTP_SENDER and SUPPORT_EMAIL are configured. For local development, contact the project maintainer through your normal team channel."]),
    }
    if page not in pages:
        return jsonify({"error": "Not Found"}), 404
    if page == "contact" and request.method == "POST":
        name = " ".join(request.form.get("name", "").split())
        try:
            email = validate_email(request.form.get("email", ""))
        except ValueError:
            email = ""
        message_text = request.form.get("message", "").strip()
        if not 2 <= len(name) <= 80 or not email or not 1 <= len(message_text) <= 4000:
            return render_template("info.html", title=pages[page][0], lead=pages[page][1], paragraphs=pages[page][2], sent=False, error="Enter your name, a valid email address, and a message under 4000 characters."), 400
        settings = _ctx()["settings"]
        sent = False
        if settings.smtp_host and settings.smtp_sender and settings.support_email:
            email_message = EmailMessage()
            email_message["Subject"] = "RelayGrid support request"
            email_message["From"] = settings.smtp_sender
            email_message["To"] = settings.support_email
            email_message["Reply-To"] = email
            email_message.set_content(f"From: {name} <{email}>\n\n{message_text}")
            try:
                with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
                    smtp.starttls()
                    if settings.smtp_username:
                        smtp.login(settings.smtp_username, settings.smtp_password or "")
                    smtp.send_message(email_message)
                sent = True
            except Exception:
                logger.exception("Support email could not be sent")
        return render_template("info.html", title=pages[page][0], lead=pages[page][1], paragraphs=pages[page][2], sent=sent, error=None if sent else "Support email is not available right now. Please contact the project maintainer."), 200 if sent else 503
    return render_template("info.html", title=pages[page][0], lead=pages[page][1], paragraphs=pages[page][2], sent=False, error=None)
