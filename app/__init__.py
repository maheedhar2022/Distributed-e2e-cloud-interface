import logging
import hmac
import time
import uuid
from datetime import timedelta
from flask import Flask, g, jsonify, redirect, render_template, request, session, url_for

from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.routes.api import SCENARIOS, api_bp
from app.routes.accounts import account_bp
from app.routes.weather import weather_bp
from app.services.weather import WeatherClient
from app.routes.operations import operations_bp
from app.services.aws_clients import AWSClientBundle
from app.services.ddb_service import DynamoDBRepository
from app.services.s3_service import S3ArchiveService
from app.services.sns_service import SNSAlertService

logger = logging.getLogger(__name__)


def _safe_key_equal(supplied: str, expected: str) -> bool:
    if not supplied or not expected:
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


def create_app(settings: Settings | None = None) -> Flask:
    """Application factory for RelayGrid."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    app = Flask(
        __name__,
        template_folder="../templates",
        static_folder="../static",
    )
    app.config["SECRET_KEY"] = settings.secret_key
    app.config["MAX_CONTENT_LENGTH"] = settings.max_content_length
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = (
        (not settings.is_local) if settings.session_cookie_secure is None else settings.session_cookie_secure
    )
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=12)

    clients = AWSClientBundle(settings)
    app.extensions["relaygrid"] = {
        "settings": settings,
        "weather": WeatherClient(settings.openweather_api_key),
        "clients": clients,
        "repo": DynamoDBRepository(clients, settings),
        "s3": S3ArchiveService(clients, settings),
        "sns": SNSAlertService(clients, settings),
    }

    @app.before_request
    def _before_request():
        g.request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        g.start_time = time.perf_counter()
        if session.get("user_id") and session.get("user_id") != "admin-api-key" and (request.path == "/dashboard" or request.path.startswith("/api/v1/")):
            user = app.extensions["relaygrid"]["repo"].get_user(session.get("user_email", ""))
            if not user or user.get("status") != "active" or user.get("user_id") != session.get("user_id"):
                session.clear()
            else:
                session["user_role"] = user.get("role", "user")
        if request.path == "/dashboard":
            if session.get("user_role") == "admin":
                return None
            supplied_key = request.headers.get("X-Admin-API-Key", "")
            if _safe_key_equal(supplied_key, settings.admin_api_key):
                return None
            return redirect(url_for("accounts.login_page", next="/dashboard"))

        if request.path.startswith("/api/v1/auth/") or request.path == "/api/v1/health" or (request.path in {"/api/v1/events", "/api/v1/edge/check", "/api/v1/portal/devices/discovered/sync"} and request.method == "POST") or (request.path == "/api/v1/portal/devices/discovered/scan-request" and request.method == "GET"):
            return None
        if request.path.startswith("/api/v1/"):
            if request.path.startswith("/api/v1/admin/"):
                if session.get("user_role") == "admin":
                    return None
                supplied_key = request.headers.get("X-Admin-API-Key", "")
                if _safe_key_equal(supplied_key, settings.admin_api_key):
                    return None
                return jsonify({"error": "Forbidden", "message": "Administrator access is required."}), 403
            if session.get("user_id"):
                return None
            supplied_key = request.headers.get("X-Admin-API-Key", "")
            if _safe_key_equal(supplied_key, settings.admin_api_key):
                return None
            return jsonify({"error": "Unauthorized", "message": "Sign in to access this endpoint."}), 401

    @app.after_request
    def _after_request(response):
        if request.method == "POST" and request.endpoint in {
            "accounts.portal_devices_api", "accounts.rotate_device_key_api"
        }:
            response.headers["Cache-Control"] = "no-store"
        if request.endpoint == "api.health_check":
            response.headers["Cache-Control"] = "no-store"
        elif request.endpoint == "static" or response.mimetype == "text/html":
            response.headers.setdefault("Cache-Control", "no-cache")
        response.headers["X-Request-ID"] = getattr(g, "request_id", "")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        elapsed_ms = round((time.perf_counter() - getattr(g, "start_time", time.perf_counter())) * 1000.0, 2)
        if request.path.startswith("/api/"):
            logger.info(
                "%s %s -> %s",
                request.method,
                request.path,
                response.status_code,
                extra={"status_code": response.status_code, "latency_ms": elapsed_ms},
            )
        return response

    @app.errorhandler(413)
    def _payload_too_large(_err):
        if request.path == "/api/v1/events":
            rejection_id = f"rej-{uuid.uuid4()}"
            ext = app.extensions["relaygrid"]
            payload_bytes = request.content_length
            max_bytes = settings.max_content_length
            msg = f"Request exceeds size limit ({max_bytes} bytes)."
            s3_uri = None
            try:
                s3_uri = ext["s3"].archive_rejected_event(
                    rejection_id,
                    {"content_length": payload_bytes, "truncated": True},
                    f"OVERSIZED_PAYLOAD: {msg}",
                )
            except Exception:
                logger.warning("Failed to archive oversized payload to S3", exc_info=True)
            try:
                ext["repo"].record_rejection(
                    rejection_id=rejection_id,
                    failure_class="OVERSIZED_PAYLOAD",
                    message=msg,
                    http_status=413,
                    s3_uri=s3_uri,
                    validator="http_content_length",
                    errors=[
                        {
                            "validator": "http_content_length",
                            "category": "OVERSIZED_PAYLOAD",
                            "field": "$root",
                            "rule": "max_content_length",
                            "message": msg,
                        }
                    ],
                    payload_bytes=payload_bytes,
                )
            except Exception:
                logger.warning("Failed to persist oversized payload rejection audit", exc_info=True)
            return (
                jsonify(
                    {
                        "error": "Payload Too Large",
                        "failure_class": "OVERSIZED_PAYLOAD",
                        "rejection_id": rejection_id,
                        "message": msg,
                        "max_bytes": max_bytes,
                    }
                ),
                413,
            )
        return jsonify({"error": "Payload Too Large", "message": "Request exceeds size limit."}), 413

    @app.errorhandler(400)
    def _bad_request(err):
        return jsonify({"error": "Bad Request", "message": getattr(err, "description", "Invalid request.")}), 400

    @app.errorhandler(404)
    def _not_found(_err):
        return jsonify({"error": "Not Found", "message": "Resource not found."}), 404

    @app.errorhandler(500)
    def _internal_error(err):
        logger.exception("Unhandled server error: %s", err)
        return jsonify({"error": "Internal Server Error", "message": "An unexpected error occurred."}), 500

    app.register_blueprint(api_bp)
    app.register_blueprint(account_bp)
    app.register_blueprint(weather_bp)
    app.register_blueprint(operations_bp)

    @app.route("/", methods=["GET"])
    def home():
        return render_template("home.html", app_env=settings.app_env)

    @app.route("/dashboard", methods=["GET"])
    def dashboard():
        return render_template("index.html", app_env=settings.app_env, scenarios=SCENARIOS)

    return app
