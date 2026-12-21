from functools import wraps
from flask import current_app, jsonify, request


def require_edge_api_key(fn):
    """Validate X-API-Key header for simulated edge device ingestion endpoints."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        api_key = request.headers.get("X-API-Key", "").strip()
        valid_keys = current_app.extensions["apex"]["settings"].edge_api_keys
        if not api_key or api_key not in valid_keys:
            return (
                jsonify(
                    {
                        "error": "Unauthorized",
                        "message": "Missing or invalid X-API-Key header.",
                    }
                ),
                401,
            )
        return fn(*args, **kwargs)

    return wrapper
