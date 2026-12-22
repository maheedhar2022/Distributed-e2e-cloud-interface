from functools import wraps
import hashlib
import hmac
from flask import current_app, jsonify, request


def require_edge_api_key(fn):
    """Validate X-API-Key header for simulated edge device ingestion endpoints."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        api_key = request.headers.get("X-API-Key", "").strip()
        ctx = current_app.extensions["relaygrid"]
        valid_keys = ctx["settings"].edge_api_keys
        payload = request.get_json(silent=True)
        raw_device_id = payload.get("device_id") if isinstance(payload, dict) else None
        device_id = raw_device_id.strip() if isinstance(raw_device_id, str) else None
        device = ctx["repo"].get_device_for_edge_auth(device_id) if device_id else None
        owner_id = None
        if device and device.get("owner_user_id"):
            supplied_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
            owner = ctx["repo"].get_user_by_id(device["owner_user_id"])
            allowed = (
                bool(api_key)
                and device.get("status") == "active"
                and owner is not None
                and owner.get("status") == "active"
                and hmac.compare_digest(supplied_hash.encode("utf-8"), device.get("device_api_key_hash", "").encode("utf-8"))
            )
            owner_id = device["owner_user_id"]
        else:
            supplied_bytes = api_key.encode("utf-8")
            allowed = bool(api_key) and any(
                hmac.compare_digest(supplied_bytes, k.encode("utf-8")) for k in valid_keys
            )
        if not allowed:
            return (
                jsonify(
                    {
                        "error": "Unauthorized",
                        "message": "Missing or invalid X-API-Key header.",
                    }
                ),
                401,
            )
        from flask import g
        g.edge_owner_user_id = owner_id
        g.edge_device = device
        return fn(*args, **kwargs)

    return wrapper
